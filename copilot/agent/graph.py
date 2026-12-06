"""The LangGraph agent: a model node and a tool node in a loop.

    START -> agent --(tool calls?)--> tools -> agent ... -> END

Deliberately hand-built rather than `create_react_agent`, because week 2
adds a human-approval interrupt before draft actions, which slots in as
one more node and edge here.
"""

from __future__ import annotations

from importlib.resources import files
from string import Template
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from copilot.agent.deps import CopilotDeps, deps_from_config

_SYSTEM_TEMPLATE = Template(files("copilot.prompts").joinpath("system.md").read_text("utf-8"))


def render_system_prompt(deps: CopilotDeps) -> str:
    return _SYSTEM_TEMPLATE.substitute(
        today=deps.today.isoformat(),
        weekday=deps.today.strftime("%A"),
        role=deps.ctx.role.value,
        scope=deps.scope_label,
    )


def build_graph(
    llm: BaseChatModel,
    tools: list[BaseTool],
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    model = llm.bind_tools(tools)

    async def agent(state: MessagesState, config: RunnableConfig) -> dict[str, Any]:
        # The system prompt is rebuilt every turn from server-side deps and is
        # never stored in the conversation, so it cannot be edited by history.
        system = SystemMessage(render_system_prompt(deps_from_config(config)))
        response = await model.ainvoke([system, *state["messages"]], config)
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=checkpointer)
