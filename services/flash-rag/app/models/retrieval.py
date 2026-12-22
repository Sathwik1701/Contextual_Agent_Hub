from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field
from app.models.document import DocumentCategory
from app.models.generation import CitationBadge
from app.models.intent import ContentTypeFilter

class RetrievedChunk(BaseModel):
    chunk_id: str = Field(description="Unique Qdrant point identifier.")
    document_id: str = Field(description="Document ID originating the chunk.")
    text: str = Field(description="Raw text content of the retrieved passage.")
    page_number: int = Field(default=1, description="Page number where the chunk is located.")
    chunk_index: int = Field(default=0, description="Ordinal index of the chunk in the document.")
    section_header: Optional[str] = Field(default=None, description="Upstream section/clause heading.")
    has_table: bool = Field(default=False, description="Flag indicating if chunk contains tabular data.")
    has_image: bool = Field(default=False, description="Flag indicating if chunk is associated with an image.")
    score: float = Field(default=0.0, description="RRF or hybrid similarity score.")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Complete raw metadata payload.")


class RetrieveFiltersInput(BaseModel):
    document_ids: List[str] = Field(default_factory=list)
    categories: List[DocumentCategory] = Field(default_factory=list)
    content_type: ContentTypeFilter = Field(default=ContentTypeFilter.ANY)
    knowledge_scope: Optional[str] = Field(
        default=None,
        description="Optional scope assertion; rejected with 403 if it mismatches authenticated service scope."
    )


class RetrieveRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    chat_history: List[Dict[str, str]] = Field(default_factory=list)
    filters: RetrieveFiltersInput = Field(default_factory=RetrieveFiltersInput)
    top_k_candidates: int = Field(default=20, ge=1, le=50)
    top_n: int = Field(default=5, ge=1, le=20)
    score_threshold: float = Field(default=0.20, ge=0.0, le=1.0)
    resolve_coreferences: bool = Field(default=True)


class RetrieveChunkItem(BaseModel):
    chunk_id: str
    document_id: str
    filename: str
    category: str = "general"
    version: int = 1
    page_number: int = 1
    chunk_index: int = 0
    section_header: Optional[str] = None
    text: str
    relevance_score: float
    has_table: bool = False
    has_image: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RetrieveTimings(BaseModel):
    intent_ms: float
    retrieval_ms: float
    rerank_ms: float
    total_ms: float


class RetrieveResponse(BaseModel):
    standalone_query: str
    knowledge_scope: str
    chunks: List[RetrieveChunkItem] = Field(default_factory=list)
    citations: List[CitationBadge] = Field(default_factory=list)
    timings_ms: RetrieveTimings
