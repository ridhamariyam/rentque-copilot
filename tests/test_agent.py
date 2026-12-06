"""Agent wiring, tested offline with a scripted model (no API key, deterministic).

Proves the plumbing around the LLM: tool routing, server-side context
injection, error relaying, scope safety, memory, streaming, the loop guard
and token accounting. How well a *real* model picks tools is measured by
the evals, not here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from copilot.agent.deps import CopilotDeps, make_config
from copilot.agent.graph import render_system_prompt
from copilot.agent.runtime import GAVE_UP, Copilot
from copilot.agent.tools import as_tool
from copilot.context import Role
from copilot.demo.identities import demo_context
from copilot.tools.schemas import SearchInventoryInput

TODAY = date(2026, 12, 5)
Step = AIMessage | Callable[[list[BaseMessage]], AIMessage]


class ScriptedModel(BaseChatModel):
    """Replies with the next scripted message; records what it was shown."""

    script: list[Any]
    seen: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:  # type: ignore[override]
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kw: Any):
        self.seen.append(messages)
        step = self.script.pop(0) if self.script else AIMessage("(script exhausted)")
        message = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=message)])


def call(name: str, call_id: str = "c1", **args: Any) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


def answer(text: str) -> AIMessage:
    return AIMessage(
        text, usage_metadata={"input_tokens": 200, "output_tokens": 20, "total_tokens": 220}
    )


def last_tool_result(messages: list[BaseMessage]) -> dict[str, Any]:
    tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
    return json.loads(tool_messages[-1].text)


async def make(ro_db, script: list[Step], role=Role.ADMIN, branch=None):
    model = ScriptedModel(script=script)
    copilot = Copilot(model, ro_db)
    deps = await copilot.deps_for(demo_context(role, branch), today=TODAY)
    return copilot, deps, model


async def test_tool_call_runs_with_injected_scope_and_answers(ro_db, seeded):
    copilot, deps, _model = await make(
        ro_db,
        [
            call(
                "check_availability",
                item_or_category="royal maroon lehenga",
                date_from="2026-12-20",
                date_to="2026-12-20",
                branch="Branch 2",
            ),
            lambda msgs: answer(
                "Booked: " + ", ".join(last_tool_result(msgs)["items"][0]["conflicting_bookings"])
            ),
        ],
    )
    result = await copilot.ask("Is the Royal Maroon lehenga free on 20 Dec at Branch 2?", deps)
    assert result.answer == f"Booked: {seeded['numbers']['royal_maroon']}"
    assert [c.name for c in result.tool_calls] == ["check_availability"]
    assert result.tool_calls[0].error is None
    assert (result.input_tokens, result.output_tokens) == (300, 30)
    assert result.latency_s > 0


async def test_model_cannot_pass_tenant_ids(ro_db, seeded):
    # Tool schemas have no shop/outlet field and forbid extras, so an injected
    # argument is rejected instead of silently widening scope.
    copilot, deps, _model = await make(
        ro_db,
        [
            call(
                "search_inventory", query="lehenga", shop_id="00000000-0000-0000-0000-000000000001"
            ),
            lambda msgs: answer(last_tool_result(msgs)["error"]),
        ],
    )
    result = await copilot.ask("list lehengas", deps)
    assert result.answer == "invalid_request"


async def test_forbidden_branch_is_relayed_not_bypassed(ro_db, seeded):
    copilot, deps, _ = await make(
        ro_db,
        [
            call("get_dead_stock", days=60, branch="Branch 2"),
            lambda msgs: answer(last_tool_result(msgs)["error"]),
        ],
        role=Role.STAFF,
        branch=1,
    )
    result = await copilot.ask("dead stock at branch 2?", deps)
    assert result.answer == "forbidden"
    assert result.tool_calls[0].error and '"forbidden"' in result.tool_calls[0].error


async def test_staff_results_stay_in_their_branch(ro_db, seeded):
    copilot, deps, _ = await make(
        ro_db,
        [
            call("search_inventory", query="", limit=100),
            lambda msgs: answer(
                ",".join(sorted({i["branch"] for i in last_tool_result(msgs)["items"]}))
            ),
        ],
        role=Role.MANAGER,
        branch=3,
    )
    assert (await copilot.ask("list everything", deps)).answer == "Round North, Thrissur"


async def test_ambiguous_branch_returns_options(ro_db, seeded):
    copilot, deps, _ = await make(
        ro_db,
        [
            call("search_inventory", query="saree", branch="Kochi"),
            lambda msgs: answer(str(len(last_tool_result(msgs)["options"]))),
        ],
    )
    assert (await copilot.ask("sarees in Kochi?", deps)).answer == "2"


async def test_system_prompt_is_built_server_side_and_not_stored(ro_db, seeded):
    copilot, deps, model = await make(ro_db, [answer("hi")], role=Role.MANAGER, branch=2)
    await copilot.ask("hello", deps, thread_id="t-prompt")
    system = model.seen[0][0]
    assert isinstance(system, SystemMessage)
    assert "2026-12-05 (Saturday)" in system.text
    assert "**manager**" in system.text and "Edappally, Kochi (BR2) only" in system.text
    state = await copilot.graph.aget_state(make_config(deps, "t-prompt"))
    assert not any(isinstance(m, SystemMessage) for m in state.values["messages"])


async def test_memory_across_turns_and_per_turn_results(ro_db, seeded):
    copilot, deps, model = await make(
        ro_db,
        [call("get_dead_stock", days=60), answer("first"), answer("second")],
    )
    first = await copilot.ask("dead stock?", deps, thread_id="t-mem")
    second = await copilot.ask("thanks", deps, thread_id="t-mem")
    assert (first.answer, second.answer) == ("first", "second")
    assert second.tool_calls == []  # only this turn's calls
    assert any("dead stock?" in m.text for m in model.seen[-1])  # history was sent


async def test_runaway_tool_loop_is_cut_off(ro_db, seeded):
    loop = [call("search_inventory", call_id=f"c{i}", query="x") for i in range(50)]
    copilot, deps, _ = await make(ro_db, loop)
    result = await copilot.ask("loop forever", deps)
    assert result.answer == GAVE_UP


async def test_stream_emits_tool_activity_and_tokens(ro_db, seeded):
    copilot, deps, _ = await make(
        ro_db, [call("get_dead_stock", days=30, branch="BR9"), answer("No such branch.")]
    )
    events = [e async for e in copilot.stream("dead stock at BR9", deps, "t-stream")]
    kinds = [e.kind for e in events]
    assert kinds.index("tool_call") < kinds.index("tool_result") < kinds.index("token")
    result = next(e for e in events if e.kind == "tool_result")
    assert result.tool and result.tool.error and '"not_found"' in result.tool.error
    assert "".join(e.text for e in events if e.kind == "token") == "No such branch."


async def test_unexpected_tool_failure_is_generic(ro_db):
    async def broken(db, ctx, inp):
        raise RuntimeError("db exploded near customer +91 98470 12345")

    tool = as_tool("search_inventory", broken, SearchInventoryInput)
    deps = CopilotDeps(db=ro_db, ctx=demo_context(), today=TODAY, scope_label="all branches")
    out = await tool.ainvoke({"query": "x"}, make_config(deps, "t"))
    assert json.loads(out)["error"] == "internal"
    assert "98470" not in out and "exploded" not in out


async def test_tools_refuse_to_run_without_server_context(ro_db):
    tool = as_tool("search_inventory", lambda *a: None, SearchInventoryInput)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="tenant context"):
        await tool.ainvoke({"query": "x"}, {"configurable": {}})


def test_system_prompt_template_has_no_unfilled_placeholders():
    deps = CopilotDeps(db=None, ctx=demo_context(), today=TODAY, scope_label="all branches")  # type: ignore[arg-type]
    prompt = render_system_prompt(deps)
    assert "$" not in prompt and "all branches" in prompt
