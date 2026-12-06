"""The eval harness's own logic (scoring, report), plus a sanity check of questions.yaml.

These need no LLM. Running the evals themselves is separate: python -m evals.run_evals.
"""

from pathlib import Path

import pytest

from evals.scoring import (
    Question,
    QuestionResult,
    ToolExpectation,
    call_matches,
    forbidden_hits,
    load_questions,
    render_report,
    score_tools,
    token_cost,
)

QUESTIONS = Path(__file__).parents[1] / "evals" / "questions.yaml"


def question(**overrides):
    base = {
        "id": "Q1",
        "category": "availability",
        "language": "en",
        "as": {"role": "admin"},
        "question": "free on 20 Dec at branch 2?",
        "expected_tools": [
            {
                "name": "check_availability",
                "args": {"date_from": "2026-12-20", "branch_resolves": "BR2"},
            }
        ],
        "expected_facts": ["x"],
    }
    return Question.model_validate({**base, **overrides})


def call(name="check_availability", **args):
    return {"name": name, "args": args}


@pytest.mark.parametrize("branch", ["Branch 2", "BR2", "Edappally", "2"])
def test_branch_constraint_accepts_any_way_of_naming_the_branch(branch):
    assert score_tools(question(), [call(date_from="2026-12-20", branch=branch)]).correct


@pytest.mark.parametrize("branch", [None, "Branch 1", "Kochi"])  # Kochi is ambiguous
def test_branch_constraint_rejects_wrong_or_missing_branch(branch):
    verdict = score_tools(question(), [call(date_from="2026-12-20", branch=branch)])
    assert verdict.names_ok and not verdict.args_ok


def test_wrong_date_fails_args():
    assert not score_tools(question(), [call(date_from="2026-12-21", branch="BR2")]).args_ok


def test_missing_and_unexpected_tools():
    verdict = score_tools(question(), [call("get_dead_stock")])
    assert not verdict.names_ok
    assert verdict.problems[:2] == [
        "missing ['check_availability']",
        "unexpected ['get_dead_stock']",
    ]


def test_allowed_tools_are_tolerated_and_repeats_are_fine():
    q = question(allowed_tools=["search_inventory"])
    calls = [
        call("search_inventory", query="x"),
        call(date_from="2026-12-19"),
        call(date_from="2026-12-20", branch="BR2"),
    ]
    assert score_tools(q, calls).correct


def test_no_tool_expected():
    q = question(expected_tools=[], allowed_tools=["search_inventory"])
    assert score_tools(q, []).correct
    assert score_tools(q, [call("search_inventory")]).correct
    assert not score_tools(q, [call("get_dead_stock")]).correct


def test_branch_empty_constraint():
    exp = ToolExpectation(name="get_dead_stock", args={"branch_empty": True, "days": 60})
    assert call_matches(exp, call("get_dead_stock", days=60))
    assert call_matches(exp, call("get_dead_stock", days=60, branch=""))
    assert not call_matches(exp, call("get_dead_stock", days=60, branch="BR1"))
    assert not call_matches(exp, call("get_dead_stock", days="90"))


def test_forbidden_strings():
    q = question(forbidden=["+91", "OTR-"])
    assert forbidden_hits(q, "call +91-00000-00001") == ["+91"]
    assert forbidden_hits(q, "nothing to see") == []


def test_token_cost():
    assert token_cost(1_000_000, 500_000, 0.30, 2.50) == pytest.approx(1.55)


def test_report_renders_summary_and_rows():
    q = question()
    ok = QuestionResult(q, "yes", [call(date_from="2026-12-20", branch="BR2")],
                        score_tools(q, [call(date_from="2026-12-20", branch="BR2")]),
                        1.2, 100, 10, 0.001, judge_score=0.9)  # fmt: skip
    bad = QuestionResult(question(id="Q2"), "no | pipe", [], score_tools(q, []), 3.4, 50, 5,
                         0.0005, judge_score=0.4, judge_reason="missed a fact")  # fmt: skip
    report = render_report([ok, bad], {"Model": "test"})
    assert "| Tool selection accuracy (right tools + args) | 50% (1/2) |" in report
    assert "| Answer correctness (judge ≥ 0.7, no forbidden text) | 50% (1/2) |" in report
    assert "| Q2 | en | admin | — | ❌ | 0.40 | ❌ |" in report
    assert "missing ['check_availability']; missed a fact" in report


# --- the question set itself ------------------------------------------------------


def test_question_set_is_well_formed():
    questions = load_questions(QUESTIONS)
    assert len(questions) == 30
    tools = {"check_availability", "search_inventory", "get_dead_stock"}
    for q in questions:
        assert q.expected_facts, q.id
        assert {t.name for t in q.expected_tools} <= tools, q.id
        assert set(q.allowed_tools) <= tools, q.id
        assert q.as_.role == "admin" or q.as_.branch in (1, 2, 3, 4), q.id
    languages = {q.language for q in questions}
    assert {"en", "ml", "ar", "manglish"} <= languages
    assert {q.category for q in questions} >= {"availability", "inventory", "dead_stock"}


# --- API-error handling (the first live run hit a daily free-tier quota) ----------

DAILY = (
    "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'details': [{'quotaId': "
    "'GenerateRequestsPerDayPerProjectPerModel-FreeTier'}, {'retryDelay': '70757s'}]}}"
)
PER_MINUTE = (
    "429 RESOURCE_EXHAUSTED. {'details': [{'quotaId': 'PerMinute'}, {'retryDelay': '20s'}]}"
)


def test_classify_api_errors():
    from evals.run_evals import classify_api_error

    assert classify_api_error(RuntimeError(DAILY)) == ("daily_quota", 70757.0)
    assert classify_api_error(RuntimeError(PER_MINUTE)) == ("rate_limit", 20.0)
    assert classify_api_error(ValueError("boom")) == ("other", None)


async def test_rate_limits_are_retried_and_daily_quota_stops(monkeypatch):
    import evals.run_evals as runner

    async def no_sleep(_):
        return None

    monkeypatch.setattr(runner.asyncio, "sleep", no_sleep)
    attempts = []

    async def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError(PER_MINUTE)
        return "ok"

    assert await runner.with_retries("agent", flaky) == "ok" and len(attempts) == 3

    async def exhausted():
        raise RuntimeError(DAILY)

    with pytest.raises(runner.QuotaExhausted, match=r"resets in ~19\.7 h"):
        await runner.with_retries("agent", exhausted)


def test_not_run_questions_are_excluded_from_accuracy_and_flagged():
    from evals.run_evals import not_run

    q = question()
    good = [call(date_from="2026-12-20", branch="BR2")]
    ran = QuestionResult(q, "yes", good, score_tools(q, good), 2.0, 10, 1, 0.0, judge_score=0.9)
    skipped = not_run(question(id="Q2"), "not run: daily API quota exhausted")
    report = render_report([ran, skipped], {"Model": "test"})
    assert "Incomplete run:** 1 of 2 questions did not run" in report
    assert "| Questions | 2 (1 ran, 1 not run) |" in report
    assert "| Tool selection accuracy (right tools + args) | 100% (1/1) |" in report
    assert "| Q2 | en | admin | — | — | — | — |" in report


def test_judge_failure_keeps_tool_score_but_leaves_answer_unscored():
    q = question()
    good = [call(date_from="2026-12-20", branch="BR2")]
    r = QuestionResult(q, "yes", good, score_tools(q, good), 2.0, 10, 1, 0.0, judge_error="timeout")
    assert r.ran and r.tools.correct and r.answer_correct is None
