import asyncio
from typing import Dict, List, Optional

from backend.services.search.base import SearchResponse, SearchResultItem, canonicalize_url


class MockSearchProvider:
    """Deterministic multi-domain mock SearchProvider for MOCK_MODE=true and unit tests."""

    name = "mock"

    async def close(self) -> None:
        return None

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
        await asyncio.sleep(0.01)
        q = query.lower()

        if "carnatic" in q or "raga" in q or "music" in q:
            raw_items = [
                {
                    "title": "Evolution of the Melakarta Raga System in Carnatic Music",
                    "url": "https://musicacademy.example.org/carnatic-melakarta?utm_source=test",
                    "snippet": "Venkatamakhin codified the 72 Melakarta system in Chaturdandi Prakasika, structuring Carnatic raga grammar.",
                    "published_date": "2024-05-12",
                    "score": 0.94,
                },
                {
                    "title": "Gamaka Ornamentation and Manodharma Improvisation",
                    "url": "https://sangeetnatak.example.gov.in/gamaka-traditions",
                    "snippet": "Manodharma formats such as Alapana, Neraval, and Kalpanaswara distinguish live Carnatic improvisation.",
                    "published_date": None,
                    "score": 0.88,
                },
            ]
        elif "crewai" in q or "compare" in q or "versus" in q:
            raw_items = [
                {
                    "title": "LangGraph Official StateGraph Documentation",
                    "url": "https://langchain-ai.github.io/langgraph/concepts/",
                    "snippet": "LangGraph uses explicit typed StateGraph nodes, conditional edges, and durable checkpointing for cyclic workflows.",
                    "published_date": "2026-02-15",
                    "score": 0.95,
                },
                {
                    "title": "CrewAI Role-Based Multi-Agent Architecture",
                    "url": "https://docs.crewai.com/concepts/agents",
                    "snippet": "CrewAI emphasizes role-playing Crews and Flows with declarative YAML task delegation.",
                    "published_date": "2026-01-20",
                    "score": 0.91,
                },
            ]
        elif "psychology" in q or "decision" in q:
            raw_items = [
                {
                    "title": "Dual-Process Theory and Cognitive Biases",
                    "url": "https://plato.stanford.edu/entries/bounded-rationality/",
                    "snippet": "Bounded rationality and System 1/System 2 heuristics explain systematic deviations from utility maximization.",
                    "published_date": "2023-11-04",
                    "score": 0.92,
                },
            ]
        else:
            raw_items = [
                {
                    "title": "Agentic AI Orchestration Patterns in Production",
                    "url": "https://arxiv.org/abs/2501.00001?utm_medium=feed",
                    "snippet": "Production agent systems pair deterministic state graphs with bounded tool retries and human-in-the-loop checkpoints.",
                    "published_date": "2026-03-01",
                    "score": 0.93,
                },
                {
                    "title": "Tool Calling and Structured Outputs Guide",
                    "url": "https://docs.python.org/3/library/asyncio.html",
                    "snippet": "Bounded concurrency with asyncio semaphores prevents upstream rate-limit exhaustion during multi-query search.",
                    "published_date": None,
                    "score": 0.85,
                },
            ]

        items: List[SearchResultItem] = []
        for entry in raw_items[:max_results]:
            canon = canonicalize_url(entry["url"])
            domain = canon.split("/")[2].lower() if "://" in canon else ""
            items.append(
                SearchResultItem(
                    title=entry["title"],
                    url=entry["url"],
                    canonical_url=canon,
                    domain=domain,
                    snippet=entry["snippet"],
                    published_date=entry["published_date"],
                    score=entry["score"],
                    subquery=query,
                )
            )

        return SearchResponse(ok=True, provider=self.name, query=query, results=items, latency_ms=10.0)
