"""Who is calling: a short-lived token signed by Rentque's server.

Rentque authenticates the user with its own session, then signs an HS256 JWT
with the user's shop, id, role and branch, valid for at most 5 minutes. This
service verifies it and builds the `TenantContext` from it. The browser
never supplies a shop or branch, and cannot forge one without the shared
secret (see docs/decisions.md D13).
"""

from __future__ import annotations

import jwt
from pydantic import ValidationError

from copilot.context import TenantContext

TOKEN_ISSUER = "rentque"
TOKEN_AUDIENCE = "rentque-copilot"
#: Upper bound on a token's lifetime, whatever the signer claims.
MAX_TOKEN_TTL_S = 300
_REQUIRED = ["exp", "iat", "iss", "aud", "shop_id", "user_id", "role"]


class InvalidToken(Exception):
    """The request is not authenticated. The message is safe to log, not shown to users."""


def verify_token(token: str, secret: str) -> TenantContext:
    """Verify signature, issuer, audience and expiry; return the caller's context."""
    options = {"require": _REQUIRED}
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],  # pinned: never trust the token's own `alg`
            issuer=TOKEN_ISSUER,
            audience=TOKEN_AUDIENCE,
            options=options,  # type: ignore[arg-type]
            leeway=10,
        )
    except jwt.PyJWTError as err:
        raise InvalidToken(f"bad token: {type(err).__name__}") from err
    if int(claims["exp"]) - int(claims["iat"]) > MAX_TOKEN_TTL_S:
        raise InvalidToken("token lifetime exceeds the maximum")
    try:
        return TenantContext.from_claims(claims)
    except ValidationError as err:
        raise InvalidToken("token claims are not a tenant user") from err
