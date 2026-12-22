from typing import Optional

from backend.config import settings
from backend.services.search.base import SearchProvider
from backend.services.search.extractor import SafePageExtractor
from backend.services.search.mock_provider import MockSearchProvider
from backend.services.search.tavily_provider import TavilySearchProvider

_tavily_instance: Optional[TavilySearchProvider] = None
_mock_instance: Optional[MockSearchProvider] = None


def get_search_provider() -> SearchProvider:
    """Returns configured SearchProvider (Tavily primary, MockSearchProvider in MOCK_MODE)."""
    global _tavily_instance, _mock_instance
    provider_name = (settings.SEARCH_PROVIDER or "tavily").strip().lower()

    if settings.MOCK_MODE or provider_name == "mock":
        if _mock_instance is None:
            _mock_instance = MockSearchProvider()
        return _mock_instance

    if provider_name == "tavily":
        if _tavily_instance is None:
            _tavily_instance = TavilySearchProvider()
        return _tavily_instance

    raise ValueError(f"Unsupported SEARCH_PROVIDER '{settings.SEARCH_PROVIDER}'. Phase 3 supports 'tavily' (or 'mock').")


async def close_search_clients() -> None:
    if _tavily_instance is not None:
        await _tavily_instance.close()
    await SafePageExtractor.close()
