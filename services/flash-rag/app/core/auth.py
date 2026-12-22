import hmac
from typing import Optional
from fastapi import Header, HTTPException, status
from pydantic import BaseModel
from app.core.config import settings


class ServiceAuthContext(BaseModel):
    """Authenticated caller context derived on the backend (never from request body)."""
    service_id: str
    authorized_scope: str


def require_service_auth(
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
) -> ServiceAuthContext:
    """
    Validates internal service-to-service requests using X-Service-Token.
    Fails closed if INTERNAL_API_KEY is unconfigured, header is missing, or token mismatches.
    """
    expected_token = settings.INTERNAL_API_KEY.strip()
    if not expected_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Service authentication is not configured on server.",
        )

    if not x_service_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Service-Token header.",
        )

    if not hmac.compare_digest(x_service_token.strip(), expected_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid X-Service-Token.",
        )

    return ServiceAuthContext(
        service_id="internal-service",
        authorized_scope=settings.DEFAULT_KNOWLEDGE_SCOPE,
    )


def require_document_write_auth(
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
) -> ServiceAuthContext:
    """
    Enforces X-Service-Token on document write/delete endpoints when
    REQUIRE_AUTH_FOR_DOCUMENT_WRITES is enabled (True by default).
    """
    if not settings.REQUIRE_AUTH_FOR_DOCUMENT_WRITES:
        return ServiceAuthContext(
            service_id="local-dev-bypass",
            authorized_scope=settings.DEFAULT_KNOWLEDGE_SCOPE,
        )
    return require_service_auth(x_service_token=x_service_token)
