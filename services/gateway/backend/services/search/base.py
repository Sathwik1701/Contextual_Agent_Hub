import asyncio
import inspect
import ipaddress
import re
import socket
from typing import List, Optional, Protocol, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "ref",
}

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}

CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_external_text(text: str, max_chars: int = 2000) -> str:
    """Strips control characters and bounds external text length."""
    cleaned = CONTROL_CHAR_RE.sub(" ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "..."
    return cleaned


def canonicalize_url(raw_url: str) -> str:
    """Normalizes scheme/host casing, strips fragments and tracking query params."""
    parts = urlsplit((raw_url or "").strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    query = urlencode(sorted(filtered_qs))
    return urlunsplit((scheme, netloc, path, query, ""))


def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_reserved
        and not ip_obj.is_multicast
        and not ip_obj.is_unspecified
    )


async def validate_public_url(url: str, resolve_dns: bool = True) -> Tuple[bool, str]:
    """
    Validates that a URL targets a public HTTP(S) host and does not resolve
    to localhost, private networks, link-local / cloud metadata, or internal addresses.
    Returns (True, "") if safe, or (False, reason) — differentiating 'ssrf' vs 'dns_unreachable'.
    """
    try:
        parts = urlsplit((url or "").strip())
    except Exception:
        return False, "ssrf:malformed_url"

    if parts.scheme.lower() not in ("http", "https"):
        return False, f"ssrf:unsupported_scheme:{parts.scheme}"

    if parts.username or parts.password:
        return False, "ssrf:userinfo_forbidden"

    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False, "ssrf:missing_hostname"

    if (
        hostname in BLOCKED_HOSTNAMES
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
        or hostname.endswith(".localdomain")
    ):
        return False, f"ssrf:blocked_hostname:{hostname}"

    try:
        ip_literal = ipaddress.ip_address(hostname)
        if not _is_public_ip(ip_literal):
            return False, f"ssrf:non_public_ip:{hostname}"
        return True, ""
    except ValueError:
        pass

    if not resolve_dns:
        return True, ""

    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    loop = asyncio.get_running_loop()
    try:
        addr_infos = await loop.run_in_executor(
            None,
            lambda: socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM),
        )
    except socket.gaierror:
        return False, f"dns_unreachable:{hostname}"
    except Exception as exc:
        return False, f"dns_error:{exc}"

    if not addr_infos:
        return False, f"dns_unreachable:{hostname}"

    for info in addr_infos:
        ip_str = info[4][0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, f"ssrf:invalid_resolved_ip:{ip_str}"
        if not _is_public_ip(resolved_ip):
            return False, f"ssrf:resolved_non_public_ip:{ip_str}"

    return True, ""


class SearchResultItem(BaseModel):
    title: str
    url: str
    canonical_url: str
    domain: str
    snippet: str = ""
    raw_content: Optional[str] = None
    published_date: Optional[str] = None
    score: float = 0.0
    subquery: str = ""


class SearchResponse(BaseModel):
    ok: bool = True
    provider: str
    query: str
    results: List[SearchResultItem] = Field(default_factory=list)
    error: Optional[str] = None
    error_code: Optional[str] = None
    latency_ms: float = 0.0


class SearchProvider(Protocol):
    name: str

    async def search(
        self,
        query: str,
        max_results: int = 5,
        *,
        search_depth: str = "advanced",
        topic: Optional[str] = None,
        time_range: Optional[str] = None,
        days: Optional[int] = None,
    ) -> SearchResponse:
        ...

    async def close(self) -> None:
        ...


async def invoke_search_provider(
    provider: SearchProvider,
    query: str,
    *,
    max_results: int = 5,
    search_depth: str = "advanced",
    topic: Optional[str] = None,
    time_range: Optional[str] = None,
    days: Optional[int] = None,
) -> SearchResponse:
    """Invokes provider.search, forwarding optional Tavily filters only when supported by the provider."""
    try:
        params = inspect.signature(provider.search).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        accepts_kwargs = False

    extra_kwargs = {}
    if accepts_kwargs or "search_depth" in params:
        extra_kwargs["search_depth"] = search_depth
    if accepts_kwargs or "topic" in params:
        extra_kwargs["topic"] = topic
    if accepts_kwargs or "time_range" in params:
        extra_kwargs["time_range"] = time_range
    if accepts_kwargs or "days" in params:
        extra_kwargs["days"] = days

    return await provider.search(query, max_results=max_results, **extra_kwargs)
