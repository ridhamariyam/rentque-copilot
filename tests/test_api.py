"""HTTP API: authentication, rollout allowlist, rate limit and streaming.

The agent behind the API is the real `Copilot` over the seeded test DB, driven
by a scripted model, so tenancy is checked end to end from a signed token.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt
import pytest
from langchain_core.messages import AIMessage

from copilot.agent.runtime import Copilot
from copilot.api.app import QUOTA_MESSAGE, RateLimiter, create_app
from copilot.api.auth import TOKEN_AUDIENCE, TOKEN_ISSUER, InvalidToken, verify_token
from copilot.config import Settings
from copilot.context import Role, TenantContext
from copilot.demo.identities import DEMO_SHOP_ID, OTHER_SHOP_ID, demo_context
from tests.test_agent import ScriptedModel, answer, call

SECRET = "s" * 40


def claims_for(ctx: TenantContext, **overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
        "iat": now,
        "exp": now + 120,
        "shop_id": str(ctx.shop_id),
        "user_id": str(ctx.user_id),
        "role": ctx.role.value,
        "outlet_id": str(ctx.outlet_id) if ctx.outlet_id else None,
    }
    claims.update(overrides)
    return claims


def token(ctx: TenantContext | None = None, secret: str = SECRET, **overrides: Any) -> str:
    ctx = ctx or demo_context(Role.ADMIN)
    return jwt.encode(claims_for(ctx, **overrides), secret, algorithm="HS256")


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "copilot_token_secret": SECRET,
        "copilot_allowed_shop_ids": str(DEMO_SHOP_ID),
        "copilot_user_messages_per_hour": 30,
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


async def post(app, tok: str | None, message: str = "hi", **body: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.post("/v1/chat", json={"message": message, **body}, headers=headers)


def app_with(ro_db, script: list[Any], **overrides: Any):
    model = ScriptedModel(script=script)
    return create_app(settings(**overrides), copilot=Copilot(model, ro_db)), model


# --- token verification ---------------------------------------------------------


def test_valid_token_yields_context():
    ctx = demo_context(Role.STAFF, 1)
    assert verify_token(token(ctx), SECRET) == ctx


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda: token(secret="x" * 40), id="wrong-secret"),
        pytest.param(lambda: token(exp=int(time.time()) - 60), id="expired"),
        pytest.param(lambda: token(aud="someone-else"), id="wrong-audience"),
        pytest.param(lambda: token(iss="someone-else"), id="wrong-issuer"),
        pytest.param(lambda: token(exp=int(time.time()) + 3600), id="lifetime-too-long"),
        pytest.param(lambda: token(role="super_admin"), id="non-tenant-role"),
        pytest.param(lambda: token(role="customer"), id="customer-role"),
        pytest.param(
            lambda: jwt.encode(
                {k: v for k, v in claims_for(demo_context(Role.ADMIN)).items() if k != "iat"},
                SECRET,
                algorithm="HS256",
            ),
            id="missing-iat",
        ),
        pytest.param(
            lambda: jwt.encode(claims_for(demo_context(Role.ADMIN)), None, algorithm="none"),
            id="alg-none",
        ),
        pytest.param(lambda: "not.a.token", id="garbage"),
    ],
)
def test_bad_tokens_are_rejected(bad):
    with pytest.raises(InvalidToken):
        verify_token(bad(), SECRET)


def test_weak_or_missing_secret_refuses_to_start():
    with pytest.raises(RuntimeError, match="at least 32"):
        create_app(settings(copilot_token_secret="short"), copilot=object())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="not set"):
        create_app(settings(copilot_token_secret=""), copilot=object())  # type: ignore[arg-type]


# --- HTTP layer -----------------------------------------------------------------


async def test_missing_or_invalid_token_is_401(ro_db, seeded):
    app, model = app_with(ro_db, [answer("never")])
    assert (await post(app, None)).status_code == 401
    assert (await post(app, token(secret="y" * 40))).status_code == 401
    assert model.seen == []  # the model is never called


async def test_shop_not_in_rollout_allowlist_is_403(ro_db, seeded):
    app, model = app_with(ro_db, [answer("never")])
    other = demo_context(Role.ADMIN).model_copy(update={"shop_id": OTHER_SHOP_ID})
    assert (await post(app, token(other))).status_code == 403
    assert model.seen == []


async def test_client_cannot_send_tenant_fields(ro_db, seeded):
    app, _ = app_with(ro_db, [answer("never")])
    response = await post(app, token(), shop_id=str(OTHER_SHOP_ID))
    # Unknown body fields are ignored; the shop always comes from the token.
    assert response.status_code == 200
    app2, _ = app_with(ro_db, [answer("x")])
    assert (await post(app2, token(), message="")).status_code == 422
    assert (await post(app2, token(), message="x" * 1001)).status_code == 422
    assert (await post(app2, token(), thread_id="../../etc")).status_code == 422


async def test_streams_tool_status_and_answer(ro_db, seeded):
    app, _ = app_with(
        ro_db,
        [call("search_inventory", query="kundan"), answer("Kundan sets: 3 units.")],
    )
    response = await post(app, token(), message="kundan sets?", thread_id="t1")
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert events[0] == ("meta", {"thread_id": "t1"})
    assert ("tool", {"name": "search_inventory", "status": "started"}) in events
    assert "".join(d["text"] for e, d in events if e == "token") == "Kundan sets: 3 units."
    assert events[-1] == ("done", {})
    # Tool arguments and results never go to the browser.
    assert "kundan" not in json.dumps([d for e, d in events if e == "tool"])


async def test_staff_token_cannot_read_another_branch(ro_db, seeded):
    app, model = app_with(
        ro_db,
        [
            call("get_dead_stock", days=60, branch="BR2"),
            lambda msgs: answer("Sorry, you can only see your branch."),
        ],
    )
    events = parse_sse((await post(app, token(demo_context(Role.STAFF, 1)))).text)
    assert ("tool", {"name": "get_dead_stock", "status": "failed"}) in events
    tool_result = model.seen[-1][-1]
    assert json.loads(tool_result.text)["error"] == "forbidden"


async def test_threads_are_private_per_user(ro_db, seeded):
    remember = ScriptedModel(script=[answer("noted: blue"), lambda msgs: AIMessage(str(len(msgs)))])
    app = create_app(settings(), copilot=Copilot(remember, ro_db))
    await post(app, token(demo_context(Role.ADMIN)), "remember blue", thread_id="same")
    staff = demo_context(Role.STAFF, 1)
    events = parse_sse((await post(app, token(staff), "what colour?", thread_id="same")).text)
    # A fresh conversation: system prompt + this message only (the admin's turn is not visible).
    assert "".join(d["text"] for e, d in events if e == "token") == "2"


async def test_quota_error_becomes_friendly_event(ro_db, seeded):
    def boom(_msgs):
        raise RuntimeError("429 RESOURCE_EXHAUSTED quotaId PerDay")

    app, _ = app_with(ro_db, [boom])
    events = parse_sse((await post(app, token())).text)
    assert ("error", {"code": "quota", "message": QUOTA_MESSAGE}) in events
    assert "RESOURCE_EXHAUSTED" not in json.dumps(events)
    assert events[-1] == ("done", {})


async def test_per_user_rate_limit(ro_db, seeded):
    app, model = app_with(ro_db, [answer("a"), answer("b")], copilot_user_messages_per_hour=1)
    await post(app, token())
    events = parse_sse((await post(app, token())).text)
    assert events[1][0] == "error" and events[1][1]["code"] == "rate_limited"
    assert len(model.seen) == 1


def test_rate_limiter_window_rolls():
    limiter = RateLimiter(per_hour=2)
    assert limiter.allow("u", now=0) and limiter.allow("u", now=1)
    assert not limiter.allow("u", now=2)
    assert limiter.allow("other", now=2)
    assert limiter.allow("u", now=3601)


async def test_healthz(ro_db):
    app = create_app(settings(), copilot=Copilot(ScriptedModel(script=[]), ro_db))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (await client.get("/healthz")).json() == {"status": "ok"}
