from enum import Enum
from pydantic import BaseModel, Field
from typing import Optional, Dict, Any, List


class DocumentCategory(str, Enum):
    PROFILE = "profile"
    RESUME = "resume"
    SKILLS = "skills"
    PROJECTS = "projects"
    INTERESTS = "interests"
    RESEARCH = "research"
    LEARNING_NOTES = "learning_notes"
    GENERAL = "general"


class DocumentMetadata(BaseModel):
    document_id: str
    filename: str
    file_hash: str
    file_size_bytes: int
    total_pages: int
    total_chunks: int
    knowledge_scope: str = "personal"
    category: DocumentCategory = DocumentCategory.GENERAL
    version: int = 1


class ChunkMetadata(BaseModel):
    document_id: str
    filename: str
    file_hash: str
    page_number: int = 1
    chunk_index: int
    section_header: Optional[str] = None
    has_table: bool = False
    has_image: bool = False
    knowledge_scope: str = "personal"
    category: DocumentCategory = DocumentCategory.GENERAL
    version: int = 1
    is_active: bool = True
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    source_urls: List[str] = Field(default_factory=list)
    extra: Dict[str, Any] = Field(default_factory=dict)


class ChunkPayload(BaseModel):
    text: str
    metadata: ChunkMetadata


class IngestResponse(BaseModel):
    status: str
    document_id: str
    filename: str
    file_hash: str
    total_pages: int
    total_chunks: int
    message: str
    is_duplicate: bool = False
    knowledge_scope: str = "personal"
    category: DocumentCategory = DocumentCategory.GENERAL
    version: int = 1


class DocumentInfo(BaseModel):
    document_id: str
    filename: str
    file_hash: str
    total_pages: int
    total_chunks: int
    knowledge_scope: str = "personal"
    category: DocumentCategory = DocumentCategory.GENERAL
    version: int = 1
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class DocumentDetailResponse(DocumentInfo):
    content: str
    source_urls: List[str] = Field(default_factory=list)
    chunks: List[Dict[str, Any]] = Field(default_factory=list)


class DocumentUpdateRequest(BaseModel):
    content: str = Field(min_length=1)
    filename: Optional[str] = None
    category: Optional[DocumentCategory] = None
    source_urls: Optional[List[str]] = None


class DocumentDeleteResponse(BaseModel):
    status: str
    document_id: str
    deleted_chunks: int
    message: str
