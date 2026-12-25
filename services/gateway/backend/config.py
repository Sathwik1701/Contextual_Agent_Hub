from pathlib import Path
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict

_GATEWAY_ENV_FILE = str(Path(__file__).resolve().parents[1] / ".env")


class Settings(BaseSettings):
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.8-flash"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"
    GEMINI_TIMEOUT: float = 60.0
    INTENT_LOGPROB_THRESHOLD: float = -0.15
    GROQ_API_KEY: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_EVAL_MODEL: str = "qwen/qwen3.8-27b"
    GROQ_TIMEOUT: float = 12.0
    GROQ_MAX_CONCURRENCY: int = 3
    CHAT_HISTORY_WINDOW: int = 6
    DATABASE_URL: str = "sqlite:///./personal_ai_os.db"
    MOCK_MODE: bool = True

    # Flash RAG Personal Knowledge Engine
    FLASH_RAG_BASE_URL: str = "http://127.0.0.1:8001"
    FLASH_RAG_API_KEY: str = ""
    FLASH_RAG_TIMEOUT: float = 10.0
    FLASH_RAG_TOP_K: int = 20
    FLASH_RAG_TOP_N: int = 8
    FLASH_RAG_SCORE_THRESHOLD: float = 0.20
    RAG_MIN_RELEVANCE_SCORE: float = 0.0
    MAX_RAG_CONTEXT_CHARS: int = 12000
    INGESTING_RECOVERY_STALE_SECONDS: int = 0

    # External Research & Tavily Configuration (Phase 3)
    SEARCH_PROVIDER: str = "tavily"
    TAVILY_API_KEY: str = ""
    TAVILY_BASE_URL: str = "https://api.tavily.com"
    SEARCH_TIMEOUT_SEC: float = 8.0
    SEARCH_MAX_RETRIES: int = 1
    RESEARCH_MAX_SUBQUERIES: int = 5
    RESEARCH_MAX_RESULTS_PER_QUERY: int = 5
    RESEARCH_MAX_EXTRACTED_PAGES: int = 5
    RESEARCH_MAX_CONCURRENT_FETCHES: int = 5
    RESEARCH_EXTRACT_TIMEOUT_SEC: float = 6.0
    RESEARCH_MAX_PAGE_BYTES: int = 524288
    RESEARCH_MAX_REPORT_CHARS: int = 24000
    RESEARCH_RATE_LIMIT_PER_SESSION: int = 5
    RESEARCH_RATE_WINDOW_SEC: int = 300

    # Server & CORS
    CORS_ORIGINS: List[str] = ["http://127.0.0.1:5173", "http://localhost:5173"]

    # Supabase Auth & PostgreSQL Session Storage
    SUPABASE_URL: str = ""
    SUPABASE_ANON_KEY: str = ""
    SUPABASE_JWT_SECRET: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    USE_SUPABASE_DB: bool = True

    model_config = SettingsConfigDict(
        env_file=_GATEWAY_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
