"""Run the eval set against the real model and the seeded demo database.

    python -m evals.run_evals                     # all 30, with the LLM judge
    python -m evals.run_evals --ids AV01,DS03     # a subset
    python -m evals.run_evals --no-judge          # tool selection, latency and cost only

Writes evals/reports/<UTC timestamp>.md and prints the summary. Needs the demo
database seeded with COPILOT_TODAY=2026-12-05 (the facts in questions.yaml
assume that date) and an LLM key in .env.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

# DeepEval sends anonymous telemetry by default; questions and answers stay local.
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
os.environ.setdefault("DEEPEVAL_UPDATE_WARNING_OPT_IN", "NO")

from copilot.agent.runtime import Copilot
from copilot.config import LLMProvider, Settings, get_settings
from copilot.db import ReadOnlyDB
from copilot.demo.identities import demo_context
from copilot.llm import build_chat_model, model_name
from copilot.pii import configure_logging, redact
from evals.scoring import (
    PASS_THRESHOLD,
    Question,
    QuestionResult,
    ToolVerdict,
    forbidden_hits,
    load_questions,
    render_report,
    score_tools,
    token_cost,
)

EVALS_DIR = Path(__file__).parent
EVAL_TODAY = date(2026, 12, 5)

JUDGE_STEPS = [
    "Read the expected facts. Each one is a claim a correct answer must convey (any wording, "
    "any language; numbers, names, dates and booking numbers must match).",
    "Check the actual output against each expected fact. A fact stating the answer's language "
    "means the actual output must be written in that language.",
    "Penalise heavily any number, item, date or booking number in the actual output that "
    "contradicts the expected facts or is not supported by them (hallucinated detail).",
    "Do not penalise extra correct context, formatting, or politely offered follow-ups.",
    "Score 1.0 only if every expected fact is conveyed and nothing contradicts them.",
]


def build_judge(settings: Settings) -> Any:
    """DeepEval GEval with Gemini as the judge (same key as the agent)."""
    from deepeval.metrics import GEval
    from deepeval.models import GeminiModel
    from deepeval.test_case import SingleTurnParams

    if settings.resolved_provider() is not LLMProvider.GEMINI or settings.gemini_api_key is None:
        raise SystemExit(
            "The judge is configured for Gemini: set GEMINI_API_KEY (or use --no-judge)."
        )
    judge_model = GeminiModel(
        model=os.environ.get("JUDGE_MODEL") or model_name(settings),
        api_key=settings.gemini_api_key.get_secret_value(),
        temperature=0,
        cost_per_input_token=settings.llm_price_input_per_mtok / 1_000_000,
        cost_per_output_token=settings.llm_price_output_per_mtok / 1_000_000,
    )
    return lambda: GEval(
        name="Answer correctness",
        evaluation_steps=JUDGE_STEPS,
        evaluation_params=[
            SingleTurnParams.INPUT,
            SingleTurnParams.ACTUAL_OUTPUT,
            SingleTurnParams.EXPECTED_OUTPUT,
        ],
        model=judge_model,
        threshold=PASS_THRESHOLD,
        async_mode=True,
    )


async def judge_answer(
    make_metric: Any, question: Question, answer: str
) -> tuple[float, str, float]:
    from deepeval.test_case import LLMTestCase

    metric = make_metric()  # fresh metric per question: it stores its last result
    case = LLMTestCase(
        input=question.question,
        actual_output=answer or "(no answer)",
        expected_output="\n".join(f"- {fact}" for fact in question.expected_facts),
    )
    await metric.a_measure(case, _show_indicator=False)
    return (
        float(metric.score or 0.0),
        str(metric.reason or ""),
        float(metric.evaluation_cost or 0.0),
    )


JUDGE_TIMEOUT_S = 120
#: Per-minute rate limits are retried after the delay the API asks for, up to
#: this long; a daily quota ends the run (see `classify_api_error`).
MAX_RETRY_WAIT_S = 90
MAX_RETRIES = 3


class QuotaExhausted(Exception):
    """A daily (or otherwise long) quota is used up: stop, don't burn the rest."""


def classify_api_error(err: BaseException) -> tuple[str, float | None]:
    """("daily_quota" | "rate_limit" | "other", seconds to wait before a retry or None)."""
    text = str(err)
    if "RESOURCE_EXHAUSTED" not in text and "429" not in text:
        return "other", None
    match = re.search(r"retryDelay'?:\s*'?(\d+(?:\.\d+)?)s", text)
    wait = float(match.group(1)) if match else None
    if "PerDay" in text or (wait is not None and wait > MAX_RETRY_WAIT_S):
        return "daily_quota", wait
    return "rate_limit", wait or 30.0


async def with_retries[T](label: str, make_call: Callable[[], Awaitable[T]]) -> T:
    """Run `make_call`, waiting out short rate limits; raise QuotaExhausted on daily limits."""
    for attempt in range(MAX_RETRIES + 1):
        try:
            return await make_call()
        except Exception as err:
            kind, wait = classify_api_error(err)
            if kind == "daily_quota":
                hours = f" (resets in ~{wait / 3600:.1f} h)" if wait else ""
                raise QuotaExhausted(f"{label}: daily API quota exhausted{hours}") from err
            if kind != "rate_limit" or attempt == MAX_RETRIES:
                raise
            print(f"    {label}: rate limited, retrying in {wait:.0f}s", flush=True)
            await asyncio.sleep(wait or 30.0)
    raise AssertionError("unreachable")


def _brief(err: BaseException) -> str:
    return redact(f"{type(err).__name__}: {' '.join(str(err).split())[:160]}")


async def run_one(
    copilot: Copilot, question: Question, settings: Settings, make_metric: Any | None
) -> QuestionResult:
    deps = await copilot.deps_for(
        demo_context(question.as_.role, question.as_.branch), today=EVAL_TODAY
    )
    started = time.perf_counter()
    try:
        result = await with_retries(
            "agent",
            lambda: copilot.ask(question.question, deps, thread_id=str(uuid.uuid4())),
        )
    except QuotaExhausted:
        raise
    except Exception as err:  # one failed question must not abort the run
        return not_run(question, f"agent failed: {_brief(err)}", time.perf_counter() - started)
    calls = [{"name": c.name, "args": c.args} for c in result.tool_calls]
    out = QuestionResult(
        question=question,
        answer=result.answer,
        calls=calls,
        tools=score_tools(question, calls),
        latency_s=result.latency_s,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        agent_cost_usd=token_cost(
            result.input_tokens,
            result.output_tokens,
            settings.llm_price_input_per_mtok,
            settings.llm_price_output_per_mtok,
        ),
        forbidden=forbidden_hits(question, result.answer),
    )
    if make_metric is not None:
        try:
            out.judge_score, out.judge_reason, out.judge_cost_usd = await with_retries(
                "judge",
                lambda: asyncio.wait_for(
                    judge_answer(make_metric, question, result.answer), JUDGE_TIMEOUT_S
                ),
            )
        except QuotaExhausted as err:
            out.judge_error = str(err)
            raise _JudgeQuota(out) from err
        except Exception as err:
            out.judge_error = f"judge failed: {_brief(err)}"
    return out


class _JudgeQuota(QuotaExhausted):
    """The judge hit a daily quota after the agent answered: keep that answer."""

    def __init__(self, partial: QuestionResult) -> None:
        super().__init__(partial.judge_error or "judge quota exhausted")
        self.partial = partial


def not_run(question: Question, reason: str, latency_s: float = 0.0) -> QuestionResult:
    return QuestionResult(
        question=question, answer="", calls=[], tools=ToolVerdict(False, False, []),
        latency_s=latency_s, input_tokens=0, output_tokens=0, agent_cost_usd=0.0,
        agent_error=reason,
    )  # fmt: skip


def write_details(path: Path, results: list[QuestionResult]) -> None:
    """Full answers, tool calls and judge reasons (the report truncates them).

    Answers only ever contain the fake demo business's data.
    """
    with path.open("w", encoding="utf-8") as fh:
        for r in results:
            row = {
                "id": r.question.id,
                "question": r.question.question,
                "answer": r.answer,
                "calls": r.calls,
                "tool_problems": r.tools.problems,
                "judge_score": r.judge_score,
                "judge_reason": r.judge_reason,
                "forbidden_hits": r.forbidden,
                "agent_error": r.agent_error,
                "judge_error": r.judge_error,
                "latency_s": round(r.latency_s, 2),
                "tokens": [r.input_tokens, r.output_tokens],
            }
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


async def main_async(args: argparse.Namespace) -> Path:
    settings = get_settings()
    configure_logging("WARNING")
    if settings.copilot_today not in (None, EVAL_TODAY):
        raise SystemExit(f"Evals assume today={EVAL_TODAY}; unset COPILOT_TODAY or set it to that.")
    questions = load_questions(EVALS_DIR / "questions.yaml")
    if args.ids:
        wanted = set(args.ids.split(","))
        questions = [q for q in questions if q.id in wanted]
    questions = questions[: args.limit] if args.limit else questions
    make_metric = None if args.no_judge else build_judge(settings)

    db = await ReadOnlyDB.connect(settings.ro_database_url())
    results: list[QuestionResult] = []
    stopped: str | None = None
    try:
        copilot = Copilot(build_chat_model(settings), db)
        for n, question in enumerate(questions, start=1):
            if stopped:
                results.append(not_run(question, f"not run: {stopped}"))
                continue
            try:
                result = await run_one(copilot, question, settings, make_metric)
            except _JudgeQuota as quota:
                result, stopped = quota.partial, str(quota)
            except QuotaExhausted as quota:
                stopped = str(quota)
                result = not_run(question, f"not run: {stopped}")
            results.append(result)
            verdict = {True: "pass", False: "FAIL", None: "-"}[result.answer_correct]
            tools = ("ok " if result.tools.correct else "BAD") if result.ran else "-  "
            print(
                f"[{n:2}/{len(questions)}] {question.id:5} tools={tools} answer={verdict:4} "
                f"{result.latency_s:5.1f}s {result.agent_error or result.judge_error or ''}",
                flush=True,
            )
            if stopped:
                print(f"Stopping: {stopped}. Remaining questions are marked not run.", flush=True)
            elif args.delay:
                await asyncio.sleep(args.delay)  # stay under per-minute rate limits
    finally:
        await db.close()

    meta = {
        "Run": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "Model": f"{settings.resolved_provider().value}/{model_name(settings)}",
        "Judge": "none"
        if args.no_judge
        else f"DeepEval GEval / gemini ({os.environ.get('JUDGE_MODEL') or model_name(settings)})",
        "Data": f"seeded demo, today={EVAL_TODAY}",
    }
    report = render_report(results, meta)
    out_path = (
        Path(args.out)
        if args.out
        else (EVALS_DIR / "reports" / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.md")
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, "utf-8")
    write_details(out_path.with_suffix(".jsonl"), results)
    print("\n" + report.split("## By category")[0].strip())
    print(f"\nReport: {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals.run_evals", description=__doc__)
    parser.add_argument("--ids", help="comma-separated question ids")
    parser.add_argument("--limit", type=int, help="run only the first N questions")
    parser.add_argument("--no-judge", action="store_true", help="skip the LLM judge")
    parser.add_argument("--delay", type=float, default=0.0, help="seconds between questions")
    parser.add_argument("--out", help="report path (default evals/reports/<timestamp>.md)")
    asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    main()
