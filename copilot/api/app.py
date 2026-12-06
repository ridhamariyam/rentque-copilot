"""HTTP API: one streaming chat endpoint for Rentque's server to call.

    POST /v1/chat   Authorization: Bearer <token signed by Rentque>
                    {"message": "...", "thread_id": "optional"}
        -> text/event-stream of:
           meta  {"thread_id"}            first, so the client can continue the conversation
           tool  {"name", "status"}       "started" | "failed" (never arguments or results)
           token {"text"}                 answer text as it is generated
           error {"code", "message"}      code: quota | rate_limited | internal
           done  {}
    GET /healthz

Run: uvicorn copilot.api.app:create_app --factory --host :: --port 8000
"""

import json
import logging
import time
import uuid
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from copilot.agent.runtime import Copilot
from copilot.api.auth import InvalidToken, verify_token
from copilot.config import Settings, get_settings
from copilot.context import TenantContext
from copilot.db import ReadOnlyDB
from copilot.llm import build_chat_model
from copilot.pii import configure_logging

log = logging.getLogger(__name__)

QUOTA_MESSAGE = "The assistant has reached its usage limit for today. Please try again tomorrow."
RATE_MESSAGE = "You're sending messages quickly. Please wait a few minutes and try again."
INTERNAL_MESSAGE = "Something went wrong while answering. Please try again."


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    #: Client-chosen conversation id. Namespaced by shop and user on the server,
    #: so one user can never continue another user's conversation.
    thread_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RateLimiter:
    """Messages per user per rolling hour, in memory (one replica)."""

    def __init__(self, per_hour: int) -> None:
        self.per_hour = per_hour
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        hits = self._hits[key]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= self.per_hour:
            return False
        hits.append(now)
        return True


def _sse(event: str, data: dict[str, object]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def _is_quota_error(err: BaseException) -> bool:
    text = str(err)
    return "RESOURCE_EXHAUSTED" in text or "429" in text


def create_app(
    settings: Settings | None = None,
    copilot: Copilot | None = None,
) -> FastAPI:
    """Build the app. Tests inject a `copilot`; in production the lifespan builds one."""
    settings = settings or get_settings()
    limiter = RateLimiter(settings.copilot_user_messages_per_hour)
    allowed_shops = settings.allowed_shop_ids()
    if settings.copilot_token_secret is None:
        raise RuntimeError("COPILOT_TOKEN_SECRET is not set")
    secret = settings.copilot_token_secret.get_secret_value()
    if len(secret) < 32:
        raise RuntimeError("COPILOT_TOKEN_SECRET must be at least 32 characters")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if copilot is not None:
            app.state.copilot = copilot
            yield
            return
        configure_logging(settings.log_level)
        db = await ReadOnlyDB.connect(settings.ro_database_url())
        app.state.copilot = Copilot(build_chat_model(settings), db)
        try:
            yield
        finally:
            await db.close()

    app = FastAPI(title="Rentque Copilot", lifespan=lifespan, docs_url=None, redoc_url=None)
    if copilot is not None:
        app.state.copilot = copilot

    def caller(authorization: Annotated[str | None, Header()] = None) -> TenantContext:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "missing bearer token")
        try:
            ctx = verify_token(authorization.removeprefix("Bearer ").strip(), secret)
        except InvalidToken as err:
            log.warning("rejected request: %s", err)
            raise HTTPException(401, "invalid token") from err
        if str(ctx.shop_id) not in allowed_shops:
            raise HTTPException(403, "copilot is not enabled for this business")
        return ctx

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat")
    async def chat(
        body: ChatRequest,
        request: Request,
        ctx: Annotated[TenantContext, Depends(caller)],
    ) -> StreamingResponse:
        service: Copilot = request.app.state.copilot
        client_thread = body.thread_id or uuid.uuid4().hex
        thread = f"{ctx.shop_id}:{ctx.user_id}:{client_thread}"
        allowed = limiter.allow(f"{ctx.shop_id}:{ctx.user_id}")

        async def events() -> AsyncIterator[bytes]:
            yield _sse("meta", {"thread_id": client_thread})
            if not allowed:
                yield _sse("error", {"code": "rate_limited", "message": RATE_MESSAGE})
                yield _sse("done", {})
                return
            try:
                deps = await service.deps_for(ctx)
                async for event in service.stream(body.message, deps, thread):
                    if event.kind == "token":
                        yield _sse("token", {"text": event.text})
                    elif event.kind == "tool_call" and event.tool:
                        yield _sse("tool", {"name": event.tool.name, "status": "started"})
                    elif event.kind == "tool_result" and event.tool and event.tool.error:
                        yield _sse("tool", {"name": event.tool.name, "status": "failed"})
            except Exception as err:
                quota = _is_quota_error(err)
                log.warning("chat failed (%s): %s", "quota" if quota else "internal", err)
                yield _sse(
                    "error",
                    {"code": "quota", "message": QUOTA_MESSAGE}
                    if quota
                    else {"code": "internal", "message": INTERNAL_MESSAGE},
                )
            yield _sse("done", {})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
