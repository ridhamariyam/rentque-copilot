"""Chat with the copilot as one of the demo business's users.

    python -m copilot.cli                        # as the owner (all branches)
    python -m copilot.cli --as manager --branch 2
    python -m copilot.cli --as staff --branch 1 --ask "show dead stock"

Dev tool only: the identity comes from the seeded demo users. The API
(week 2) takes identity from a token signed by Rentque's server instead.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid

from copilot.agent.deps import CopilotDeps
from copilot.agent.runtime import Copilot
from copilot.config import get_settings
from copilot.context import Role
from copilot.db import ReadOnlyDB
from copilot.demo.identities import DEMO_SHOP_NAME, demo_context
from copilot.llm import build_chat_model, model_name
from copilot.pii import configure_logging

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m copilot.cli", description=__doc__)
    parser.add_argument("--as", dest="role", choices=[r.value for r in Role], default="admin")
    parser.add_argument("--branch", type=int, help="branch number (1-4) for manager/staff")
    parser.add_argument("--ask", help="ask one question and exit")
    parser.add_argument("--hide-tools", action="store_true", help="don't print tool activity")
    return parser.parse_args(argv)


async def chat(args: argparse.Namespace) -> None:
    settings = get_settings()
    configure_logging("WARNING")  # keep the chat readable; logs are redacted regardless
    ctx = demo_context(args.role, args.branch)
    db = await ReadOnlyDB.connect(settings.ro_database_url())
    try:
        copilot = Copilot(build_chat_model(settings), db)
        deps = await copilot.deps_for(ctx)
        thread = str(uuid.uuid4())
        print(
            f"{BOLD}Rentque Copilot{RESET} · {DEMO_SHOP_NAME} · {args.role}, {deps.scope_label} · "
            f"today {deps.today} · {settings.resolved_provider().value}/{model_name(settings)}"
        )
        show_tools = not args.hide_tools
        if args.ask:
            await _answer(copilot, deps, thread, args.ask, show_tools)
            return
        print(f"{DIM}Ask in English, Malayalam or Arabic. 'exit' to quit.{RESET}")
        while (question := _prompt()) is not None:
            await _answer(copilot, deps, thread, question, show_tools)
    finally:
        await db.close()


def _prompt() -> str | None:
    try:
        text = input(f"\n{BOLD}you>{RESET} ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return None if text.lower() in {"exit", "quit", ":q"} else text


async def _answer(
    copilot: Copilot, deps: CopilotDeps, thread: str, question: str, show_tools: bool
) -> None:
    if not question:
        return
    sys.stdout.write(f"{BOLD}copilot>{RESET} ")
    async for event in copilot.stream(question, deps, thread):
        if event.kind == "token":
            sys.stdout.write(event.text)
        elif show_tools and event.tool and event.kind == "tool_call":
            sys.stdout.write(f"\n{DIM}  → {event.tool.name}({_short(event.tool.args)}){RESET}\n")
        elif show_tools and event.tool and event.tool.error:
            sys.stdout.write(f"{DIM}  ← {event.tool.error[:160]}{RESET}\n")
        sys.stdout.flush()
    print()


def _short(args: dict[str, object]) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in args.items() if v not in (None, ""))


def main() -> None:
    asyncio.run(chat(parse_args()))


if __name__ == "__main__":
    main()
