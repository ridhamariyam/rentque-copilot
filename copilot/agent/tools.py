"""Expose the typed tool functions to LangGraph as LangChain tools.

The tool functions in copilot/tools/ are plain `async (db, ctx, input) -> output`
functions, unit-tested without any LLM. This adapter:
- uses the function's docstring as the tool description and its Pydantic
  input model as the argument schema (both are what the model reads);
- injects `db` and `ctx` from RunnableConfig, never from model arguments;
- turns expected failures (forbidden, ambiguous, invalid) into a JSON message
  the model relays, and unexpected ones into a generic, PII-free error.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ValidationError

from copilot.agent.deps import deps_from_config
from copilot.errors import AmbiguousError, CopilotError
from copilot.tools.availability import check_availability
from copilot.tools.dead_stock import get_dead_stock
from copilot.tools.inventory import search_inventory
from copilot.tools.schemas import CheckAvailabilityInput, GetDeadStockInput, SearchInventoryInput

log = logging.getLogger(__name__)

ToolFn = Callable[..., Awaitable[BaseModel]]  # (db, ctx, input[, today]) -> output


def _error(kind: str, message: str, **extra: object) -> str:
    return json.dumps({"error": kind, "message": message, **extra}, ensure_ascii=False)


def _validation_message(err: ValidationError) -> str:
    problems = "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in err.errors()
    )
    return _error("invalid_request", f"Invalid tool arguments: {problems}")


def as_tool(name: str, fn: ToolFn, input_model: type[BaseModel]) -> BaseTool:
    """Wrap one typed tool function for the agent."""
    # Date-relative tools get the same "today" the system prompt shows the
    # model, so the two can never disagree.
    wants_today = "today" in inspect.signature(fn).parameters

    async def run(config: RunnableConfig, **kwargs: Any) -> str:
        deps = deps_from_config(config)
        extra = {"today": deps.today} if wants_today else {}
        try:
            inp = input_model.model_validate(kwargs)
            out = await fn(deps.db, deps.ctx, inp, **extra)
        except ValidationError as err:
            return _validation_message(err)
        except AmbiguousError as err:
            return _error(err.kind, err.message, options=err.options)
        except CopilotError as err:
            return _error(err.kind, err.message)
        except Exception:
            # Full detail goes to the (PII-redacted) log, not to the model.
            log.exception("tool %s failed", name)
            return _error("internal", "The lookup failed unexpectedly. Ask the user to try again.")
        return out.model_dump_json()

    return StructuredTool.from_function(
        coroutine=run,
        name=name,
        description=inspect.getdoc(fn) or name,
        args_schema=input_model,
        handle_validation_error=lambda err: _validation_message(err),
    )


def read_tools() -> list[BaseTool]:
    """The week-1 read-only toolset."""
    return [
        as_tool("check_availability", check_availability, CheckAvailabilityInput),
        as_tool("search_inventory", search_inventory, SearchInventoryInput),
        as_tool("get_dead_stock", get_dead_stock, GetDeadStockInput),
    ]
