from contextlib import asynccontextmanager
from pathlib import Path
import logging
import time
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.config import settings
import backend.database as db_mod
from backend.database import Base
from backend.db.supabase_client import close_supabase_clients, supabase_db_active
from backend.routers import chat, knowledge, rag, research, sessions
from backend.services.flash_rag_client import FlashRAGClient
from backend.services.gemini_client import GeminiClient
from backend.services.groq_client import GroqClient
from backend.services.research_approval import recover_stale_ingesting_drafts
from backend.services.search.factory import close_search_clients

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("backend").setLevel(logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if supabase_db_active():
        recovered = await recover_stale_ingesting_drafts(None)
        if recovered:
            logger.info("Startup recovery reconciled %d stale INGESTING draft(s).", len(recovered))
    else:
        # 1. Ensure SQLite database tables and Phase 4 columns exist upon startup
        Base.metadata.create_all(bind=db_mod.engine)
        db_mod.ensure_schema_migrations(db_mod.engine)
        # 2. Recover stale INGESTING records stranded by an ungraceful gateway crash
        with db_mod.SessionLocal() as db:
            recovered = await recover_stale_ingesting_drafts(db)
            if recovered:
                logger.info("Startup recovery reconciled %d stale INGESTING draft(s).", len(recovered))
    yield
    # 2. Close persistent HTTPX client pools cleanly
    await FlashRAGClient.close()
    await GeminiClient.close()
    await GroqClient.close()
    await close_search_clients()
    close_supabase_clients()


app = FastAPI(
    title="Contextual Agent Hub — Gateway",
    description="Unified Conversational Gateway backed by LangGraph Orchestration and Flash RAG Personal Knowledge Engine",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials="*" not in settings.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_api_requests(request: Request, call_next):
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    logger.info(
        "[HTTP] %s %s status=%d elapsed_ms=%.1f",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
    )
    return response

app.include_router(sessions.router, prefix="/api/sessions", tags=["Sessions"])
app.include_router(chat.router, prefix="/api/chat", tags=["Chat"])
app.include_router(rag.router, prefix="/api/rag", tags=["RAG"])
app.include_router(research.router, prefix="/api/research", tags=["Research"])
app.include_router(knowledge.router, prefix="/api/knowledge", tags=["Knowledge"])


@app.get("/api/health", tags=["Health"])
def health_check():
    return {"status": "ok", "service": "Contextual Agent Hub Conversational Gateway"}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    from fastapi.responses import Response
    return Response(status_code=204)


_MAIN_PARENTS = Path(__file__).resolve().parents
FRONTEND_DIST = (_MAIN_PARENTS[3] / "frontend" / "dist") if len(_MAIN_PARENTS) > 3 else None

if FRONTEND_DIST and FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
else:
    @app.get("/")
    def root_api():
        return {
            "service": "Contextual Agent Hub Conversational Gateway API",
            "status": "online",
            "frontend_dev_url": "http://127.0.0.1:5173",
            "docs_url": "http://127.0.0.1:8000/docs",
        }
