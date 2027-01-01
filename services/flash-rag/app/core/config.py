from pathlib import Path
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_ENV_FILE = str(Path(__file__).resolve().parents[2] / ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_BACKEND_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    # API Server
    PORT: int = 8000
    HOST: str = "127.0.0.1"
    CORS_ORIGINS: List[str] = ["*"]

    # LLM Provider: "gemini" (primary) or "openai"
    LLM_PROVIDER: str = "gemini"

    # Gemini Configuration
    GEMINI_API_KEY: str = ""
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    GEMINI_MODEL: str = "gemini-3.8-flash"
    GEMINI_TIMEOUT: float = 20.0

    # OpenAI Keys & Models
    OPENAI_API_KEY: str = ""
    ROUTER_MODEL: str = "gpt-4o-mini"
    GENERATION_MODEL: str = "gpt-4o"

    # Dense Embedding Provider: "gemini", "huggingface", or "openai"
    EMBEDDING_PROVIDER: str = "huggingface"
    GEMINI_EMBED_API_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"
    GEMINI_EMBEDDING_DIM: int = 768
    LOCAL_EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    LOCAL_EMBEDDING_DIM: int = 384
    DENSE_EMBEDDING_MODEL: str = "text-embedding-3-small"
    OPENAI_EMBEDDING_DIM: int = 1536

    # Upload Limits & Text Ingestion
    MAX_UPLOAD_SIZE_MB: int = 25
    DEFAULT_KNOWLEDGE_SCOPE: str = "personal"

    # Internal Service-to-Service Authentication
    INTERNAL_API_KEY: str = ""
    REQUIRE_AUTH_FOR_DOCUMENT_WRITES: bool = True

    @property
    def effective_dense_dim(self) -> int:
        if self.EMBEDDING_PROVIDER == "gemini" and self.GEMINI_API_KEY:
            return self.GEMINI_EMBEDDING_DIM
        if self.EMBEDDING_PROVIDER == "openai" and self.OPENAI_API_KEY:
            return self.OPENAI_EMBEDDING_DIM
        return self.LOCAL_EMBEDDING_DIM

    # Qdrant Vector DB (set QDRANT_URL + QDRANT_API_KEY for Qdrant Cloud)
    QDRANT_URL: str = ""
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION_NAME: str = "rag_multimodal_documents"
    QDRANT_TIMEOUT: float = 15.0
    QDRANT_LOCAL_PATH: str = "./qdrant_local_data"

    # Algorithmic RRF Reranker Configuration (Zero-Memory)
    RERANKER_SCORE_THRESHOLD: float = 0.20
    RERANKER_TOP_K: int = 6

settings = Settings()
