import asyncio
import logging
import re
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel

from backend.config import settings
from backend.services.search.base import sanitize_external_text, validate_public_url

logger = logging.getLogger(__name__)

MAX_REDIRECT_HOPS = 3
ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown")

_BOILERPLATE_ROLE_VALUES = {
    "navigation",
    "banner",
    "contentinfo",
    "menu",
    "menubar",
    "toolbar",
    "search",
    "complementary",
    "dialog",
}

_BOILERPLATE_ATTR_RE = re.compile(
    r"(?:^|[\s_-])(?:navbar|nav-menu|navlist|topnav|site-header|site-footer|"
    r"sidebar|breadcrumb|cookie-banner|cookie-consent|skip-link|skip-to-content|"
    r"mobile-menu|menu-drawer|social-share|newsletter)(?:$|[\s_-])",
    re.IGNORECASE,
)

_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:"
    r"skip\s+to\s+(?:main\s+)?content|"
    r"open\s+main\s+menu|close\s+menu|toggle\s+navigation|"
    r"table\s+of\s+contents|loading\.{0,3}|"
    r"sign\s+in|log\s+in|sign\s+up|get\s+started|"
    r"accept\s+(?:all\s+)?cookies?|cookie\s+policy|privacy\s+policy|terms\s+of\s+service|"
    r"all\s+rights\s+reserved|"
    r"en\s*\|\s*中文|en\s+中文|"
    r"(?:home|about|blog|pricing|contact|docs|learn|compare|theme|services)(?:\s+[|/]\s+(?:home|about|blog|pricing|contact|docs|learn|compare|theme|services|articles|tools))+"
    r")$",
    re.IGNORECASE,
)

_LEADING_CHROME_PHRASES_RE = re.compile(
    r"^(?:(?:Skip\s+to\s+(?:main\s+)?content|Open\s+main\s+menu|Toggle\s+navigation|"
    r"Start\s+learning|Loading\.\.\.|Stay\s+Updated\s+with\s+\S+)\s*)+",
    re.IGNORECASE,
)


def clean_extracted_text(text: str, max_chars: int = 4000) -> str:
    """Strips boilerplate navigation lines and normalizes extracted prose."""
    cleaned_lines: list[str] = []
    seen_lines: set[str] = set()
    for raw_line in (text or "").splitlines():
        line = " ".join(raw_line.split()).strip()
        line = _LEADING_CHROME_PHRASES_RE.sub("", line).strip()
        if not line:
            continue
        if _BOILERPLATE_LINE_RE.match(line):
            continue
        # Drop pure short menu-crumb lines (e.g., "Home Services Pricing") without sentence punctuation
        words = line.split()
        if len(words) <= 6 and "|" in line and len(line) < 60:
            continue
        if len(words) <= 2 and len(line) < 22 and not any(ch in line for ch in ".!?:"):
            continue
        key = line.lower()
        if key in seen_lines and len(line) < 80:
            continue
        seen_lines.add(key)
        cleaned_lines.append(line)

    joined = "\n".join(cleaned_lines)
    return sanitize_external_text(joined, max_chars=max_chars)


class _VisibleTextHTMLParser(HTMLParser):
    """Prunes nav/header/footer/aside/script/style chrome and prioritizes main/article content."""

    _SKIP_TAGS = {
        "script",
        "style",
        "noscript",
        "svg",
        "iframe",
        "nav",
        "header",
        "footer",
        "aside",
        "menu",
        "menuitem",
        "form",
        "button",
        "select",
        "option",
        "textarea",
        "dialog",
        "template",
        "title",
    }
    _BLOCK_TAGS = {
        "p",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
        "div",
        "section",
        "article",
        "main",
        "blockquote",
        "pre",
        "br",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_stack: list[str] = []
        self._main_depth = 0
        self._body_parts: list[str] = []
        self._main_parts: list[str] = []

    def _should_skip_attrs(self, tag: str, attrs_list) -> bool:
        if tag in self._SKIP_TAGS:
            return True
        if tag in ("main", "article"):
            return False
        for attr_name, attr_val in attrs_list:
            name = (attr_name or "").lower()
            val = (attr_val or "").strip()
            if name == "hidden":
                return True
            if name == "aria-hidden" and val.lower() == "true":
                return True
            if name == "role" and val.lower() in _BOILERPLATE_ROLE_VALUES:
                return True
            if name in ("id", "class") and val and _BOILERPLATE_ATTR_RE.search(val):
                return True
        return False

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if self._skip_stack:
            self._skip_stack.append(t)
            return
        if self._should_skip_attrs(t, attrs):
            self._skip_stack.append(t)
            return
        if t in ("main", "article"):
            self._main_depth += 1
        if t in self._BLOCK_TAGS:
            self._body_parts.append("\n")
            if self._main_depth > 0:
                self._main_parts.append("\n")

    def handle_endtag(self, tag):
        t = tag.lower()
        if self._skip_stack:
            self._skip_stack.pop()
            return
        if t in self._BLOCK_TAGS:
            self._body_parts.append("\n")
            if self._main_depth > 0:
                self._main_parts.append("\n")
        if t in ("main", "article") and self._main_depth > 0:
            self._main_depth -= 1

    def handle_data(self, data):
        if not self._skip_stack and data:
            stripped = " ".join(data.split()).strip()
            if stripped:
                self._body_parts.append(stripped + " ")
                if self._main_depth > 0:
                    self._main_parts.append(stripped + " ")

    def get_text(self, max_chars: int = 4000) -> str:
        main_clean = clean_extracted_text("".join(self._main_parts), max_chars=max_chars)
        if len(main_clean) >= 200:
            return main_clean
        return clean_extracted_text("".join(self._body_parts), max_chars=max_chars)


def extract_text_from_html(raw_body: str, content_type: str = "text/html", max_chars: int = 4000) -> str:
    if "html" in content_type.lower():
        parser = _VisibleTextHTMLParser()
        parser.feed(raw_body)
        parser.close()
        return parser.get_text(max_chars=max_chars)
    return clean_extracted_text(raw_body, max_chars=max_chars)


class PageExtractionResult(BaseModel):
    ok: bool = False
    url: str
    final_url: str
    content_depth: str = "snippet_only"  # "full_extracted" | "snippet_only"
    extraction_status: str = "inaccessible"  # "extracted" | "blocked_ssrf" | "inaccessible" | "snippet_fallback"
    extracted_text: str = ""
    error: Optional[str] = None


class SafePageExtractor:
    """
    Bounded SSRF-safe page content fetcher:
    - Validates initial URL and every redirect target against private/loopback/metadata IPs
    - Enforces response byte limit, timeout, and supported text/HTML content types
    """

    _client: Optional[httpx.AsyncClient] = None

    @classmethod
    def get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                follow_redirects=False,
                timeout=httpx.Timeout(settings.RESEARCH_EXTRACT_TIMEOUT_SEC, connect=3.0),
                headers={"User-Agent": "PersonalAIOS-ResearchBot/1.0"},
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            )
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    @classmethod
    async def fetch_and_extract(
        cls,
        url: str,
        resolve_dns: bool = True,
    ) -> PageExtractionResult:
        current_url = url
        client = cls.get_client()

        for _hop in range(MAX_REDIRECT_HOPS + 1):
            is_safe, reason = await validate_public_url(current_url, resolve_dns=resolve_dns)
            if not is_safe:
                if reason.startswith("ssrf:"):
                    logger.warning("Blocked SSRF target %s (%s)", current_url, reason)
                    return PageExtractionResult(
                        ok=False,
                        url=url,
                        final_url=current_url,
                        content_depth="snippet_only",
                        extraction_status="blocked_ssrf",
                        error=f"Blocked unsafe URL ({reason}).",
                    )
                return PageExtractionResult(
                    ok=False,
                    url=url,
                    final_url=current_url,
                    content_depth="snippet_only",
                    extraction_status="inaccessible",
                    error=f"Host unreachable ({reason}).",
                )

            try:
                async with client.stream("GET", current_url) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location")
                        if not location:
                            return PageExtractionResult(
                                ok=False,
                                url=url,
                                final_url=current_url,
                                content_depth="snippet_only",
                                extraction_status="inaccessible",
                                error="Redirect missing Location header.",
                            )
                        current_url = urljoin(current_url, location)
                        continue

                    if resp.status_code >= 400:
                        return PageExtractionResult(
                            ok=False,
                            url=url,
                            final_url=current_url,
                            content_depth="snippet_only",
                            extraction_status="inaccessible",
                            error=f"Page returned HTTP {resp.status_code}.",
                        )

                    ct = (resp.headers.get("content-type") or "text/html").split(";")[0].strip().lower()
                    if not any(ct.startswith(allowed) for allowed in ALLOWED_CONTENT_TYPES):
                        return PageExtractionResult(
                            ok=False,
                            url=url,
                            final_url=current_url,
                            content_depth="snippet_only",
                            extraction_status="inaccessible",
                            error=f"Unsupported content type: {ct}",
                        )

                    max_bytes = int(settings.RESEARCH_MAX_PAGE_BYTES)
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes(chunk_size=16384):
                        buf.extend(chunk)
                        if len(buf) >= max_bytes:
                            buf = buf[:max_bytes]
                            break

                    decoded = bytes(buf).decode("utf-8", errors="ignore")
                    extracted = extract_text_from_html(decoded, content_type=ct, max_chars=4000)
                    if not extracted:
                        return PageExtractionResult(
                            ok=False,
                            url=url,
                            final_url=current_url,
                            content_depth="snippet_only",
                            extraction_status="inaccessible",
                            error="Page contained no extractable text.",
                        )

                    return PageExtractionResult(
                        ok=True,
                        url=url,
                        final_url=current_url,
                        content_depth="full_extracted",
                        extraction_status="extracted",
                        extracted_text=extracted,
                    )
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException:
                return PageExtractionResult(
                    ok=False,
                    url=url,
                    final_url=current_url,
                    content_depth="snippet_only",
                    extraction_status="inaccessible",
                    error="Page fetch timed out.",
                )
            except httpx.RequestError as exc:
                return PageExtractionResult(
                    ok=False,
                    url=url,
                    final_url=current_url,
                    content_depth="snippet_only",
                    extraction_status="inaccessible",
                    error=f"Page fetch failed: {type(exc).__name__}",
                )

        return PageExtractionResult(
            ok=False,
            url=url,
            final_url=current_url,
            content_depth="snippet_only",
            extraction_status="inaccessible",
            error="Exceeded maximum redirect hops.",
        )
