"""One entry point for running the agent: used by the CLI, the evals and (week 2) the API."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from copilot.agent.deps import CopilotDeps, describe_scope, make_config
from copilot.agent.graph import build_graph
from copilot.agent.tools import read_tools
from copilot.config import business_today
from copilot.context import TenantContext
from copilot.db import ReadOnlyDB

log = logging.getLogger(__name__)

GAVE_UP = (
    "Sorry, I couldn't finish that one: it needed too many lookups. "
    "Try a narrower question (one item, branch or date range)."
)


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    error: str | None = None


@dataclass
class AgentResult:
    answer: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0


@dataclass(frozen=True)
class StreamEvent:
    """`kind` is "token" (answer text), "tool_call" or "tool_result"."""

    kind: str
    text: str = ""
    tool: ToolCall | None = None


class Copilot:
    """A compiled agent plus its database. Conversations are kept per thread id.

    Week 1 keeps conversation memory in-process (InMemorySaver); week 2 swaps
    in a Postgres checkpointer in the copilot's own database.
    """

    def __init__(self, llm: BaseChatModel, db: ReadOnlyDB) -> None:
        self.db = db
        self.graph = build_graph(llm, read_tools(), checkpointer=InMemorySaver())

    async def deps_for(self, ctx: TenantContext, today: date | None = None) -> CopilotDeps:
        return CopilotDeps(
            db=self.db,
            ctx=ctx,
            today=today or business_today(),
            scope_label=await describe_scope(self.db, ctx),
        )

    async def ask(
        self, question: str, deps: CopilotDeps, thread_id: str | None = None
    ) -> AgentResult:
        """Run one turn to completion and collect the answer, tool calls and token usage."""
        config = make_config(deps, thread_id or str(uuid.uuid4()))
        started = time.perf_counter()
        before = await self._message_count(config)
        try:
            state = await self.graph.ainvoke({"messages": [HumanMessage(question)]}, config)
            new = state["messages"][before + 1 :]  # this turn only
            answer = _final_text(new)
        except GraphRecursionError:
            new, answer = [], GAVE_UP
        result = AgentResult(answer=answer, latency_s=time.perf_counter() - started)
        _collect(new, result)
        log.info(
            "turn done: tools=%s tokens=%d/%d latency=%.2fs",
            [c.name for c in result.tool_calls],
            result.input_tokens,
            result.output_tokens,
            result.latency_s,
        )
        return result

    async def stream(
        self, question: str, deps: CopilotDeps, thread_id: str
    ) -> AsyncIterator[StreamEvent]:
        """Yield answer tokens and tool activity as they happen (for the CLI / SSE)."""
        config = make_config(deps, thread_id)
        try:
            # "messages" gives answer tokens as they are generated; "updates"
            # gives each node's complete messages, so tool calls arrive whole
            # (token chunks would carry half-parsed arguments).
            stream: AsyncIterator[Any] = self.graph.astream(
                {"messages": [HumanMessage(question)]},
                config,
                stream_mode=["messages", "updates"],
            )
            async for mode, payload in stream:
                if mode == "messages":
                    chunk, meta = payload
                    is_agent = meta.get("langgraph_node") == "agent"
                    # AIMessage, not only AIMessageChunk: a non-streaming model emits
                    # one complete message here instead of chunks.
                    if isinstance(chunk, AIMessage) and is_agent and chunk.text:
                        yield StreamEvent("token", text=chunk.text)
                    continue
                for update in payload.values():
                    for message in (update or {}).get("messages", []):
                        for event in _tool_events(message):
                            yield event
        except GraphRecursionError:
            yield StreamEvent("token", text=GAVE_UP)

    async def _message_count(self, config: Any) -> int:
        snapshot = await self.graph.aget_state(config)
        return len(snapshot.values.get("messages", [])) if snapshot.values else 0


def _tool_events(message: Any) -> list[StreamEvent]:
    if isinstance(message, AIMessage):
        return [
            StreamEvent("tool_call", tool=ToolCall(call["name"], call["args"]))
            for call in message.tool_calls
        ]
    if isinstance(message, ToolMessage):
        return [StreamEvent("tool_result", tool=ToolCall(message.name or "", {}, _err(message)))]
    return []


def _final_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            return message.text
    return ""


def _err(message: ToolMessage) -> str | None:
    text = message.text
    if text.startswith('{"error"'):
        return text
    return None


def _collect(messages: list[Any], result: AgentResult) -> None:
    errors = {m.tool_call_id: _err(m) for m in messages if isinstance(m, ToolMessage)}
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        for call in message.tool_calls:
            error = errors.get(call["id"] or "")
            result.tool_calls.append(ToolCall(call["name"], call["args"], error))
        if message.usage_metadata:
            result.input_tokens += message.usage_metadata["input_tokens"]
            result.output_tokens += message.usage_metadata["output_tokens"]
