"""Pure scoring and reporting for the eval harness (no LLM, no DB: unit-tested)."""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from copilot.demo.identities import DEMO_OUTLETS
from copilot.tools._scope import match_outlets

#: An answer passes when the judge scores at least this (0-1) and no forbidden string appears.
PASS_THRESHOLD = 0.7


class ToolExpectation(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class Identity(BaseModel):
    role: str = "admin"
    branch: int | None = None

    def label(self) -> str:
        return self.role if self.branch is None else f"{self.role}@BR{self.branch}"


class Question(BaseModel):
    id: str
    category: str
    language: str
    as_: Identity = Field(alias="as")
    question: str
    expected_tools: list[ToolExpectation]
    allowed_tools: list[str] = Field(default_factory=list)
    expected_facts: list[str]
    forbidden: list[str] = Field(default_factory=list)


def load_questions(path: Path) -> list[Question]:
    questions = [Question.model_validate(q) for q in yaml.safe_load(path.read_text("utf-8"))]
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate question ids")
    return questions


# --- tool selection ------------------------------------------------------------

_OUTLET_ROWS = [{"code": code, "name": name} for code, name in DEMO_OUTLETS.items()]


def _arg_matches(key: str, expected: Any, args: dict[str, Any]) -> bool:
    if key == "branch_resolves":
        branch = args.get("branch")
        if not branch:
            return False
        matches = match_outlets(str(branch), _OUTLET_ROWS)
        return len(matches) == 1 and matches[0]["code"] == expected
    if key == "branch_empty":
        return not args.get("branch") if expected else bool(args.get("branch"))
    return str(args.get(key)) == str(expected)


def call_matches(expectation: ToolExpectation, call: dict[str, Any]) -> bool:
    """Does one actual call (`{"name", "args"}`) satisfy an expected tool + arg constraints?"""
    if call["name"] != expectation.name:
        return False
    return all(_arg_matches(k, v, call["args"]) for k, v in expectation.args.items())


@dataclass
class ToolVerdict:
    names_ok: bool
    args_ok: bool
    problems: list[str] = field(default_factory=list)

    @property
    def correct(self) -> bool:
        return self.names_ok and self.args_ok


def score_tools(question: Question, calls: list[dict[str, Any]]) -> ToolVerdict:
    """Tool selection: every required tool called with the right arguments, nothing unexpected.

    A required tool may be called more than once and may be accompanied by
    any `allowed_tools`; any other tool makes the selection wrong.
    """
    required = {t.name for t in question.expected_tools}
    called = {c["name"] for c in calls}
    problems = []
    missing = required - called
    unexpected = called - required - set(question.allowed_tools)
    if missing:
        problems.append(f"missing {sorted(missing)}")
    if unexpected:
        problems.append(f"unexpected {sorted(unexpected)}")
    args_ok = True
    for expectation in question.expected_tools:
        if expectation.name in called and not any(call_matches(expectation, c) for c in calls):
            args_ok = False
            problems.append(f"{expectation.name} args != {expectation.args}")
    return ToolVerdict(names_ok=not missing and not unexpected, args_ok=args_ok, problems=problems)


def forbidden_hits(question: Question, answer: str) -> list[str]:
    return [s for s in question.forbidden if s in answer]


# --- results & report -----------------------------------------------------------


@dataclass
class QuestionResult:
    question: Question
    answer: str
    calls: list[dict[str, Any]]
    tools: ToolVerdict
    latency_s: float
    input_tokens: int
    output_tokens: int
    agent_cost_usd: float
    judge_score: float | None = None
    judge_reason: str = ""
    judge_cost_usd: float = 0.0
    forbidden: list[str] = field(default_factory=list)
    #: The agent never produced an answer (API quota, network...). The question
    #: is reported as "not run" and kept out of every accuracy number: an
    #: outage is not a wrong answer.
    agent_error: str | None = None
    #: The agent answered but the judge failed: tool selection still counts,
    #: answer correctness is unknown.
    judge_error: str | None = None

    @property
    def ran(self) -> bool:
        return self.agent_error is None

    @property
    def answer_correct(self) -> bool | None:
        """True/False when judged; None when not run or not judged."""
        if not self.ran or self.judge_error or self.judge_score is None:
            return None
        return self.judge_score >= PASS_THRESHOLD and not self.forbidden


def token_cost(
    input_tokens: int, output_tokens: int, in_per_mtok: float, out_per_mtok: float
) -> float:
    return (input_tokens * in_per_mtok + output_tokens * out_per_mtok) / 1_000_000


def _pct(values: list[bool]) -> str:
    return (
        f"{100 * sum(values) / len(values):.0f}% ({sum(values)}/{len(values)})" if values else "n/a"
    )


def _cell(text: str, limit: int = 90) -> str:
    text = " ".join(text.split()).replace("|", "\\|")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _breakdown(results: list[QuestionResult], key: str) -> list[str]:
    groups: dict[str, list[QuestionResult]] = defaultdict(list)
    for r in results:
        groups[getattr(r.question, key)].append(r)
    rows = [f"| {key.title()} | n | Tool selection | Answer correct |", "|---|---|---|---|"]
    for name, items in sorted(groups.items()):
        judged = [r.answer_correct for r in items if r.answer_correct is not None]
        ran = [r.tools.correct for r in items if r.ran]
        rows.append(f"| {name} | {len(items)} | {_pct(ran)} | {_pct([bool(j) for j in judged])} |")
    return rows


def render_report(results: list[QuestionResult], meta: dict[str, str]) -> str:
    """Markdown: summary, breakdowns by category and language, then one row per question."""
    ran = [r for r in results if r.ran]
    not_run = len(results) - len(ran)
    latencies = sorted(r.latency_s for r in ran)
    judged = [r for r in results if r.answer_correct is not None]
    scores = [r.judge_score for r in judged if r.judge_score is not None]
    agent_cost = sum(r.agent_cost_usd for r in results)
    judge_cost = sum(r.judge_cost_usd for r in results)
    p95 = latencies[min(len(latencies) - 1, round(0.95 * (len(latencies) - 1)))] if latencies else 0
    per_question = agent_cost / max(1, len(ran))
    p50 = statistics.median(latencies) if latencies else 0.0
    summary = [
        ("Questions", f"{len(results)} ({len(ran)} ran, {not_run} not run)"),
        ("Tool selection accuracy (right tools + args)", _pct([r.tools.correct for r in ran])),
        ("— right tools only", _pct([r.tools.names_ok for r in ran])),
        (
            f"Answer correctness (judge ≥ {PASS_THRESHOLD}, no forbidden text)",
            _pct([bool(r.answer_correct) for r in judged]),
        ),
        ("Mean judge score", f"{statistics.mean(scores):.2f}" if scores else "n/a"),
        ("Latency p50 / p95", f"{p50:.1f}s / {p95:.1f}s"),
        ("Agent cost total / per question", f"${agent_cost:.4f} / ${per_question:.5f}"),
        ("Judge cost total", f"${judge_cost:.4f}"),
        ("Judge errors (answer not scored)", str(sum(1 for r in results if r.judge_error))),
    ]
    warning = (
        [
            f"> ⚠️ **Incomplete run:** {not_run} of {len(results)} questions did not run "
            "(API errors, see notes). The numbers below cover only the questions that ran.",
            "",
        ]
        if not_run
        else []
    )
    lines = [
        "# Rentque Copilot — eval report",
        "",
        " · ".join(f"**{k}:** {v}" for k, v in meta.items()),
        "",
        "## Summary",
        "",
        *warning,
        "| Metric | Value |",
        "|---|---|",
        *(f"| {label} | {value} |" for label, value in summary),
        "",
        "## By category",
        "",
        *_breakdown(results, "category"),
        "",
        "## By language",
        "",
        *_breakdown(results, "language"),
        "",
        "## Per question",
        "",
        "| ID | Lang | As | Tools called | Tools | Judge | Pass | Latency | Cost | Notes |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]  # fmt: skip
    for r in results:
        called = ", ".join(c["name"] for c in r.calls) or "—"
        notes = r.agent_error or "; ".join(
            [
                *r.tools.problems,
                *(f"forbidden: {s}" for s in r.forbidden),
                r.judge_error or r.judge_reason,
            ]
        )
        tools_cell = ("✅" if r.tools.correct else "❌") if r.ran else "—"
        judge = f"{r.judge_score:.2f}" if r.judge_score is not None else "—"
        passed = {True: "✅", False: "❌", None: "—"}[r.answer_correct]
        lines.append(
            f"| {r.question.id} | {r.question.language} | {r.question.as_.label()} | {called} | "
            f"{tools_cell} | {judge} | {passed} | {r.latency_s:.1f}s | "
            f"${r.agent_cost_usd + r.judge_cost_usd:.5f} | {_cell(notes)} |"
        )
    return "\n".join(lines) + "\n"
