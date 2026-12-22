from backend.services.search.base import (
    SearchProvider,
    SearchResultItem,
    SearchResponse,
    canonicalize_url,
    sanitize_external_text,
    validate_public_url,
)
from backend.services.search.factory import close_search_clients, get_search_provider

__all__ = [
    "SearchProvider",
    "SearchResultItem",
    "SearchResponse",
    "canonicalize_url",
    "sanitize_external_text",
    "validate_public_url",
    "get_search_provider",
    "close_search_clients",
]
