import hmac
from dataclasses import dataclass

from fastapi import Header, HTTPException, status

from app.core.config import settings


@dataclass(frozen=True)
class Principal:
    """Server-resolved authenticated operator principal."""

    actor_id: str
    role: str
    actor_type: str = "human_operator"


def require_operator_principal(
    authorization: str | None = Header(default=None),
) -> Principal:
    """Authenticate a local single-operator request using FORGE_OPERATOR_TOKEN."""
    configured_token = settings.forge_operator_token
    if not configured_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Operator authentication is not configured (FORGE_OPERATOR_TOKEN).",
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer authorization header.",
        )
    provided_token = authorization.removeprefix("Bearer ").strip()
    if not provided_token or not hmac.compare_digest(provided_token, configured_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid operator token.",
        )
    return Principal(actor_id="local-operator", role="operator", actor_type="human_operator")
