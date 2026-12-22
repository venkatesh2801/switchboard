"""Who may call what: clients use an issued key, the admin uses ADMIN_TOKEN."""

import hmac

from fastapi import Request

from app.errors import INVALID, GatewayError


def bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


async def require_api_key(request: Request) -> None:
    key = await request.app.state.keys.verify(bearer_token(request))
    if key is None:
        # The same answer for missing, wrong and revoked, so it gives no hints.
        raise GatewayError(401, "Missing or invalid API key", INVALID, "invalid_api_key")
    request.state.api_key = key
    request.state.record.api_key_id = key.id


async def require_admin(request: Request) -> None:
    expected = request.app.state.settings.admin_token.get_secret_value()
    if not hmac.compare_digest(bearer_token(request).encode(), expected.encode()):
        raise GatewayError(401, "Missing or invalid admin token", INVALID, "invalid_admin_token")
