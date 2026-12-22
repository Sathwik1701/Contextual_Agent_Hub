import re
from typing import Any, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator

ResearchDomain = Literal["technical", "comparison", "career", "general_interest"]


def _coerce_str_list(val: Any) -> List[str]:
    """Coerces None, str (including multiline/numbered), or iterables into List[str] without char-splitting."""
    if val is None:
        return []
    if isinstance(val, str):
        lines = [line.strip() for line in val.replace("\r\n", "\n").splitlines() if line.strip()]
        if len(lines) <= 1 and lines:
            split_num = [s.strip() for s in re.split(r"(?=\b\d+\.\s+)", lines[0]) if s.strip()]
            if len(split_num) > 1:
                lines = split_num
        out: List[str] = []
        for item in lines:
            cleaned = re.sub(r"^(?:[-*•]|\d+\.)\s+", "", item).strip()
            if cleaned:
                out.append(cleaned)
        return out
    if isinstance(val, (list, tuple, set)):
        return [str(item).strip() for item in val if str(item or "").strip()]
    text = str(val).strip()
    return [text] if text else []


class ResearchPlan(BaseModel):
    topic: str
    domain: ResearchDomain = "general_interest"
    objectives: List[str] = Field(default_factory=list)
    subqueries: List[str] = Field(default_factory=list)
    time_sensitive: bool = False

    @field_validator("objectives", "subqueries", mode="before")
    @classmethod
    def _validate_list_fields(cls, v: Any) -> List[str]:
        return _coerce_str_list(v)


class EvaluatedSource(BaseModel):
    id: int
    title: str
    url: str
    canonical_url: str
    domain: str
    source_type: Literal[
        "official_docs",
        "research_paper",
        "academic",
        "journalism",
        "community",
        "general_web",
    ] = "general_web"
    published_date: Optional[str] = None
    retrieved_date: str
    content_depth: Literal["full_extracted", "snippet_only"] = "snippet_only"
    extraction_status: str = "snippet_fallback"
    snippet: str = ""
    extracted_content: str = ""
    relevance_score: float = 0.0
    reliability_score: float = 0.5
    evidence_excerpts: List[str] = Field(default_factory=list)


class KeyFinding(BaseModel):
    finding: str
    recency: Literal["current", "historical_or_undated"] = "historical_or_undated"
    evidence_basis: Literal["full_extracted", "snippet_only", "mixed"] = "snippet_only"
    supporting_urls: List[str] = Field(default_factory=list)

    @field_validator("supporting_urls", mode="before")
    @classmethod
    def _validate_urls(cls, v: Any) -> List[str]:
        return _coerce_str_list(v)


class TechnologyComparisonRow(BaseModel):
    name: str
    strengths: str
    limitations: str
    best_for: str


class ConflictingFinding(BaseModel):
    topic: str
    positions: List[str] = Field(default_factory=list)
    source_urls: List[str] = Field(default_factory=list)

    @field_validator("positions", "source_urls", mode="before")
    @classmethod
    def _validate_conflict_lists(cls, v: Any) -> List[str]:
        return _coerce_str_list(v)


class AdvantagesAndLimitations(BaseModel):
    advantages: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)

    @field_validator("advantages", "limitations", mode="before")
    @classmethod
    def _validate_adv_lists(cls, v: Any) -> List[str]:
        return _coerce_str_list(v)


class ResearchReference(BaseModel):
    id: int
    title: str
    url: str
    domain: str
    source_type: str
    published_date: Optional[str] = None
    retrieved_date: str
    content_depth: str
    relevance_score: float


class ResearchReport(BaseModel):
    draft_id: Optional[str] = None
    topic: str
    domain: ResearchDomain = "general_interest"
    generated_at: str
    partial_failure: bool = False
    warnings: List[str] = Field(default_factory=list)
    executive_summary: str = ""
    spoken_summary: str = ""
    adaptive_markdown: Optional[str] = None
    research_questions: List[str] = Field(default_factory=list)
    key_findings: List[KeyFinding] = Field(default_factory=list)
    technology_comparison: List[TechnologyComparisonRow] = Field(default_factory=list)
    advantages_and_limitations: AdvantagesAndLimitations = Field(default_factory=AdvantagesAndLimitations)
    conflicting_findings: List[ConflictingFinding] = Field(default_factory=list)
    practical_applications: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    references: List[ResearchReference] = Field(default_factory=list)

    @field_validator("warnings", "research_questions", "practical_applications", "recommendations", mode="before")
    @classmethod
    def _validate_report_lists(cls, v: Any) -> List[str]:
        return _coerce_str_list(v)
