from contextvars import ContextVar, Token
from functools import lru_cache
import hashlib
import logging
import threading
import time
from typing import Dict, Optional, Tuple

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from backend.config import settings

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer(auto_error=False)
_ASYMMETRIC_ALGS = frozenset({"ES256", "RS256", "EdDSA"})
_TOKEN_CACHE_TTL_SEC = 60.0
_TOKEN_CACHE_MAX_SIZE = 512
_token_cache_lock = threading.Lock()
_token_cache: Dict[Tuple[str, str, str], Tuple[float, "AuthenticatedUser"]] = {}


class AuthenticatedUser(BaseModel):
    """Verified Supabase user identity extracted from the request's Bearer JWT."""

    user_id: str
    access_token: str
    email: Optional[str] = None


_request_auth_ctx: ContextVar[Optional[AuthenticatedUser]] = ContextVar("request_auth_ctx", default=None)


def set_request_auth_context(user: Optional[AuthenticatedUser]) -> Token:
    return _request_auth_ctx.set(user)


def reset_request_auth_context(token: Token) -> None:
    _request_auth_ctx.reset(token)


def get_request_auth_context() -> Optional[AuthenticatedUser]:
    return _request_auth_ctx.get()


@lru_cache(maxsize=4)
def _get_jwk_client(jwks_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600, timeout=10)


def _decode_with_jwks(token: str, alg: str) -> dict:
    supabase_url = (settings.SUPABASE_URL or "").strip().rstrip("/")
    if not supabase_url:
        logger.error("SUPABASE_URL is not configured; cannot fetch JWKS for %s JWT verification.", alg)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Supabase URL is not configured for JWT verification.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
    jwk_client = _get_jwk_client(jwks_url)
    signing_key = jwk_client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=[alg],
        audience="authenticated",
        leeway=30,
    )


def _decode_with_hs256(token: str) -> dict:
    jwt_secret = (settings.SUPABASE_JWT_SECRET or "").strip()
    if not jwt_secret:
        logger.error("SUPABASE_JWT_SECRET is not configured; rejecting HS256 authenticated request.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is not configured on the server.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return jwt.decode(
        token,
        jwt_secret,
        algorithms=["HS256"],
        audience="authenticated",
        leeway=30,
    )


def _verify_supabase_jwt_with_exp(token: str) -> Tuple[AuthenticatedUser, Optional[float]]:
    """
    Verifies a Supabase access token against either asymmetric JWKS (ES256/RS256/EdDSA,
    default on modern Supabase projects) or HS256 SUPABASE_JWT_SECRET, enforcing aud='authenticated'.
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        logger.warning("Supabase JWT header parse failed (%s): %s", type(exc).__name__, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid authentication token ({type(exc).__name__}).",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    alg = str(header.get("alg") or "").strip()
    if alg != "HS256" and alg not in _ASYMMETRIC_ALGS:
        logger.warning("Unsupported Supabase JWT algorithm '%s'.", alg)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Unsupported authentication token algorithm '{alg}'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        if alg in _ASYMMETRIC_ALGS:
            payload = _decode_with_jwks(token, alg)
        else:
            payload = _decode_with_hs256(token)
    except jwt.ExpiredSignatureError as exc:
        logger.warning("Supabase JWT expired (alg=%s): %s", alg, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (jwt.PyJWKClientError, jwt.InvalidTokenError) as exc:
        logger.warning("Supabase JWT verification failed (%s, alg=%s): %s", type(exc).__name__, alg, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid authentication token ({type(exc).__name__}: {exc}).",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = str(payload.get("sub") or "").strip()
    if not user_id:
        logger.warning("Supabase JWT missing 'sub' claim.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token missing 'sub' claim.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    email = payload.get("email")
    exp_raw = payload.get("exp")
    exp_ts: Optional[float] = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
    user = AuthenticatedUser(
        user_id=user_id,
        access_token=token,
        email=str(email) if email else None,
    )
    return user, exp_ts


def verify_supabase_jwt(token: str) -> AuthenticatedUser:
    """
    Verifies a Supabase access token against either asymmetric JWKS (ES256/RS256/EdDSA,
    default on modern Supabase projects) or HS256 SUPABASE_JWT_SECRET, enforcing aud='authenticated'.
    """
    user, _ = _verify_supabase_jwt_with_exp(token)
    return user


def _verify_cached_user(token: str) -> AuthenticatedUser:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (
        token_hash,
        (settings.SUPABASE_JWT_SECRET or "").strip(),
        (settings.SUPABASE_URL or "").strip().rstrip("/"),
    )
    now = time.time()
    with _token_cache_lock:
        entry = _token_cache.get(cache_key)
        if entry is not None:
            expires_at, cached_user = entry
            if now < expires_at:
                return cached_user
            _token_cache.pop(cache_key, None)

    user, exp_ts = _verify_supabase_jwt_with_exp(token)
    cache_until = now + _TOKEN_CACHE_TTL_SEC
    if exp_ts is not None:
        cache_until = min(cache_until, exp_ts - 1.0)
    if cache_until > now:
        with _token_cache_lock:
            if len(_token_cache) >= _TOKEN_CACHE_MAX_SIZE:
                expired_keys = [k for k, (ts, _) in _token_cache.items() if ts <= now]
                for k in expired_keys:
                    _token_cache.pop(k, None)
                if len(_token_cache) >= _TOKEN_CACHE_MAX_SIZE:
                    _token_cache.clear()
            _token_cache[cache_key] = (cache_until, user)
    return user


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> AuthenticatedUser:
    """FastAPI dependency enforcing valid Supabase Bearer JWT authentication."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _verify_cached_user(credentials.credentials.strip())
