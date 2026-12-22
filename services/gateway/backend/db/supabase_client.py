import threading
from typing import Optional

import httpx
from supabase import Client, ClientOptions, create_client

from backend.config import settings

_shared_httpx_lock = threading.Lock()
_shared_httpx_client: Optional[httpx.Client] = None


def _get_shared_httpx_client() -> httpx.Client:
    """Returns a process-wide pooled httpx.Client to reuse SSL contexts and keep-alive sockets."""
    global _shared_httpx_client
    if _shared_httpx_client is None or _shared_httpx_client.is_closed:
        with _shared_httpx_lock:
            if _shared_httpx_client is None or _shared_httpx_client.is_closed:
                _shared_httpx_client = httpx.Client(
                    timeout=httpx.Timeout(15.0, connect=5.0),
                    limits=httpx.Limits(
                        max_keepalive_connections=20,
                        max_connections=50,
                        keepalive_expiry=30.0,
                    ),
                )
    return _shared_httpx_client


def close_supabase_clients() -> None:
    """Closes the pooled HTTPX client cleanly during FastAPI shutdown."""
    global _shared_httpx_client
    with _shared_httpx_lock:
        if _shared_httpx_client is not None and not _shared_httpx_client.is_closed:
            _shared_httpx_client.close()
            _shared_httpx_client = None


def is_supabase_configured() -> bool:
    return bool(settings.SUPABASE_URL.strip() and settings.SUPABASE_ANON_KEY.strip())


def supabase_db_active() -> bool:
    return bool(settings.USE_SUPABASE_DB and is_supabase_configured())


def get_supabase_client(access_token: Optional[str] = None) -> Client:
    """
    Instantiates a fresh, request-scoped Supabase client configured via ClientOptions.
    Shares the underlying pooled httpx.Client transport without mutating global headers.
    """
    url = settings.SUPABASE_URL.strip()
    anon_key = settings.SUPABASE_ANON_KEY.strip()
    if not url or not anon_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_ANON_KEY must be configured.")

    headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
    options = ClientOptions(
        headers=headers,
        auto_refresh_token=False,
        persist_session=False,
        httpx_client=_get_shared_httpx_client(),
    )
    return create_client(url, anon_key, options=options)


def get_supabase_admin_client() -> Optional[Client]:
    """Returns a fresh service-role client solely for background startup tasks if configured."""
    url = settings.SUPABASE_URL.strip()
    service_key = settings.SUPABASE_SERVICE_ROLE_KEY.strip()
    if not url or not service_key:
        return None
    options = ClientOptions(
        auto_refresh_token=False,
        persist_session=False,
        httpx_client=_get_shared_httpx_client(),
    )
    return create_client(url, service_key, options=options)
