# Contextual Agent Hub

![React](https://img.shields.io/badge/React-18.3.1-61DAFB?logo=react&logoColor=white)
![Vite](https://img.shields.io/badge/Vite-5.4.2-646CFF?logo=vite&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-0.2.30+-1C3C3C)
![Qdrant Cloud](https://img.shields.io/badge/Qdrant_Cloud-Hybrid_Vector_DB-DC244C)
![Groq](https://img.shields.io/badge/Groq_LPU-qwen3.8--27b-F55036)
![Supabase](https://img.shields.io/badge/Supabase-Auth_&_Postgres-3ECF8E?logo=supabase&logoColor=white)
![Gemini](https://img.shields.io/badge/Google_Gemini-REST_SSE-4285F4?logo=google&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Render_Ready-2496ED?logo=docker&logoColor=white)
![Live Demo](https://img.shields.io/badge/Live_Demo-Vercel-000000?logo=vercel&logoColor=white)

**[Live Demo → contextual-agent-hub.vercel.app](https://contextual-agent-hub.vercel.app)** *(One-click Demo User login enabled; Render free-tier backends may take ~30–50s to wake on the first click.)*

A multi-service agentic RAG and external research workspace that unifies personal document retrieval, live web lookup, and human-in-the-loop (HITL) research curation behind a single LangGraph orchestrator. Unlike naive "always-RAG" wrappers, Contextual Agent Hub routes each query through a 3-tier intent classifier, fuses dense and sparse hybrid vectors with algorithmic Reciprocal Rank Fusion (RRF), and gates external research reports through an optimistic-lock approval state machine before ingesting them into Qdrant.

---

## System Architecture & Communication Flow

```mermaid
flowchart LR
    UI["React 18 + Vite SPA<br/>(Chat · Research · Review · Documents)"]
    SBAuth["Supabase Auth<br/>(JWT / ES256 & HS256)"]
    GW["API Gateway Service<br/>(FastAPI + LangGraph Orchestrator)<br/>:8000"]
    SBDB[("Supabase PostgreSQL<br/>(Sessions · Messages · Drafts)")]
    SQLite[("SQLite Fallback<br/>(personal_ai_os.db)")]
    FR["Flash RAG Microservice<br/>(FastAPI + FastEmbed ONNX)<br/>:8001"]
    QD[("Qdrant Cloud<br/>(Dense 384d + Sparse Hybrid)")]
    GEM["Google Gemini REST API<br/>(JSON + SSE Streaming)"]
    GROQ["Groq LPU API<br/>(qwen/qwen3.8-27b Evaluator)"]
    TAV["Tavily Search API<br/>(Live Web & Extraction)"]

    UI -->|"Email/Demo Login"| SBAuth
    UI -->|"REST + SSE (Bearer JWT)"| GW
    GW -->|"JWKS / HS256 Verify"| SBAuth
    GW -->|"Request-Scoped Client"| SBDB
    GW -.->|"USE_SUPABASE_DB=false"| SQLite
    GW -->|"X-Service-Token + REST"| FR
    FR -->|"Hybrid Search / Upsert (TLS)"| QD
    GW -->|"Intent · Chat · Synthesis"| GEM
    GW -->|"Parallel Snippet Scoring"| GROQ
    GW -->|"Quick Search & Research"| TAV
```

### Component Responsibilities

| Component | Path | Responsibility & Protocol |
| :--- | :--- | :--- |
| **Frontend SPA** | `frontend/` | 4-page workspace (`ChatPage`, `ResearchPage`, `ResearchReviewPage`, `DocumentsPage`) plus `AuthPage`. Communicates with Gateway via HTTP REST and SSE streaming (`fetch` + `ReadableStream`), attaching Supabase `Bearer` tokens. |
| **API Gateway & Orchestrator** | `services/gateway/` | Verifies Supabase JWTs (`leeway=30`, local decode/cache), manages sessions/messages/drafts, runs the LangGraph 3-tier state machine, enforces SSRF/rate limits, proxies document CRUD, and streams SSE token/workflow events to the browser. |
| **Flash RAG Microservice** | `services/flash-rag/` | Dedicated retrieval and ingestion engine authenticated via `X-Service-Token`. Performs layout-aware PDF parsing (`PyMuPDF`), section-aware chunking, local ONNX dense embeddings (`BAAI/bge-small-en-v1.5`, 384d) + sparse encoding, Qdrant hybrid search, algorithmic RRF reranking, and 4-stage versioned document updates. |
| **Persistence & External APIs** | Managed / REST | Supabase PostgreSQL stores `sessions`, `messages`, and `research_drafts` (with SQLite fallback via `USE_SUPABASE_DB=false`). Qdrant stores chunk vectors and metadata. Gemini REST API powers routing, streaming responses, and synthesis; Tavily powers live web search. |

---

## Core Features & Engineering Highlights

* **3-Tier LangGraph Orchestration (`services/gateway/backend/orchestration/nodes.py`):**
  * `DIRECT_CHAT` with deterministic fast-path bypass for trivial greetings and local clock/date queries (live time context injected globally).
  * `QUICK_WEB_SEARCH` for single-hop live web lookups and hybrid Personal RAG + web comparisons.
  * `EXTERNAL_RESEARCH` for multi-subquery research planning, concurrent web fetching, extraction, evaluation, and Markdown synthesis.
  * Explicit `document_ids` scoping automatically enforces `needs_rag=True` and skips redundant category retries to eliminate wasted double RAG calls.
* **Resilient Multi-Model Gemini Client (`services/gateway/backend/services/gemini_client.py`):**
  * Model-level circuit breaker with a `60.0s` cooldown (`3` consecutive `HTTP 429`/`503` failures within `60s`), exponential backoff with jitter, and `Retry-After` handling on `429`.
  * Fail-fast streaming timeout (`connect=5.0s, read=15.0s, write=10.0s, pool=5.0s`) and explicit `timeout=10.0s` on `intent_router_node`.
  * Conditional `thinkingBudget` handling (passed only to non-`lite` models) and lenient JSON repair (`_parse_json_lenient`).
  * Mid-stream `finishReason` inspection raises structured `GeminiStreamError` events instead of silently truncating SSE streams.
* **Hybrid Retrieval & Zero-Memory Reranking (`services/flash-rag/`):**
  * Combines local CPU/ONNX dense embeddings (`BAAI/bge-small-en-v1.5`, pre-warmed at FastAPI lifespan startup) with sparse lexical vectors in Qdrant.
  * `AlgorithmicRRFReranker` fuses rankings with threshold gating (`RERANKER_SCORE_THRESHOLD=0.25`, `RERANKER_TOP_K=6`) and scoped-document fallback so broad queries on explicitly selected documents never drop to 0 chunks.
  * Deterministic `uuid5` point IDs, `wait=True` PDF upserts, Stage-2/Stage-3 rollback cleanup, `knowledge_scope` enforcement, and 25 MB bounded uploads with path-traversal sanitization.
* **HITL Research Approval State Machine (`services/gateway/backend/services/research_approval.py`):**
  * Persists generated reports as `ResearchDraft` records before permanent KB ingestion.
  * Supports Edit, Save to Flash RAG/Qdrant, Reconcile, and Discard transitions with strict `DocumentCategory` enum validation, optimistic locking, and rate limiting (`5` requests per `300s` per session).
* **Multi-Tenant Request Isolation & Observability:**
  * Request-scoped Supabase clients prevent cross-request header mutation races under concurrent FastAPI load.
  * Structured `[HTTP]`, `[TURN START/END]`, `[ROUTE]`, `[RAG]`, `[WEB]`, `[GEMINI JSON/STREAM]`, and `[FLASH RAG CLIENT]` latency logs across services.

---

## Evaluation Metrics & Benchmarks

Results are captured by the live reproducible evaluation harness (`services/gateway/tests/eval/run_eval.py`) running `20` golden cases (`GD-01`–`GD-15` live chat/RAG/research turns + `GD-16`–`GD-20` API/security contracts) against live `:8000` and `:8001` with `MOCK_MODE=false`, `gemini-3.5-flash-lite` as primary/judge model, `score_threshold=0.25`, `top_k=6`, and `4` indexed PDFs.

### Summary Scorecard (`eval_qdrant_cloud_report.md` — 2026-12-26, Qdrant Cloud `eu-west-1`, `GD-01..GD-20`)

| Metric | Target | Actual | Status |
| :--- | :---: | :---: | :---: |
| Route Accuracy (`GD-01..15`) | `>= 0.95` | **1.00** | PASS |
| Fast-Path Accuracy (`GD-01..15`) | Informational | **1.00** | PASS |
| `needs_rag` Accuracy (`GD-01..15`) | `>= 0.95` | **1.00** | PASS |
| Exact Node Sequence (`GD-01..15`) | `>= 0.90` | **1.00** | PASS |
| Unnecessary Tool/RAG Call Rate | `0.00` | **0.00** | PASS |
| Flash RAG Recall@5 (`GD-04..09`) | `>= 0.90` | **0.94** | PASS |
| Flash RAG MRR (`GD-04..09`) | `>= 0.85` | **0.89** | PASS |
| Flash RAG NDCG@5 (`GD-04..09`) | `>= 0.85` | **0.92** | PASS |
| Gateway E2E Recall@5 (`GD-04..09`) | `>= 0.90` | **0.94** | PASS |
| Negative Grounding Abstention Faithfulness | `= 1.00` | **1.00** | PASS |
| Negative Grounding Retrieval FP Rate | `= 0.00` | **0.50**\* | FAIL |
| Generation Faithfulness (`GD-01..15`, all 15 scored) | `>= 0.95` | **0.98** | PASS |
| Generation Answer Relevancy (`GD-01..15`, all 15 scored) | `>= 0.90` | **0.99** | PASS |
| Context Precision (`GD-01..15`) | Informational | **0.88** | INFO |
| `must_contain` Recall (`GD-01..15`) | Informational | **0.89** | INFO |
| `must_not_contain` Violation Rate | `0.00` | **0.00** | PASS |
| Groq `qwen/qwen3.8-27b` (`GD-14` + `GD-15`) | Low `429` | **11/12 `200 OK` (`1` graceful `429`)** | PASS |
| TTFT p50 / p95 (ms) — Qdrant Cloud | Informational | **3953.0 / 23897.9** | INFO |
| Total Turn Latency p50 / p95 (ms) — Qdrant Cloud | Informational | **4750.2 / 24109.7** | INFO |
| Flash RAG Mean Latency — Local Qdrant baseline | Informational | **61.53 ms** | INFO |
| Flash RAG Mean Latency — Qdrant Cloud (`eu-west-1`) | Informational | **228.77 ms** | INFO |
| Qdrant Cloud `init_collection` / `get_collections` | Informational | **3804.0 ms (cold) / 156.0 ms (warm)** | INFO |
| API & Security Contracts (`GD-16..20`) | `5/5` | **5/5** | PASS |

> **Per-track mean latencies (Qdrant Cloud, `eval_qdrant_cloud_report.md`):** `DIRECT_CHAT` **`2310.9 ms`** (`F=1.00 / R=1.00`), `PERSONAL_RAG` **`5296.9 ms`** (`F=0.97 / R=0.97`), `NEGATIVE_GROUNDING` **`4619.0 ms`** (`F=1.00 / R=1.00`), `QUICK_WEB_SEARCH` **`4257.1 ms`** (`F=1.00 / R=1.00`), `EXTERNAL_RESEARCH` **`30980.6 ms`** (`F=0.97 / R=1.00`).
>
> \*`GD-10` returned 1 chunk scoring `0.2548` (just above Flash RAG's `0.25` threshold), yet even with Gateway `RAG_MIN_RELEVANCE_SCORE=0.0` the model achieved **`1.00` abstention faithfulness** without fabricating details.

### Per-Track Breakdown & Latency Impact of Fail-Fast Streaming Timeout

| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (Before → After Fix) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `DIRECT_CHAT` | 3 | 1.00 | 1.00 | N/A | 1.00 | 1.00 | `4919.0 ms` → **`2881.1 ms`** |
| `PERSONAL_RAG` | 6 | 1.00 | 1.00 | 0.94 | 0.96 | 0.88 | `12165.9 ms` → **`10963.1 ms`** |
| `NEGATIVE_GROUNDING` | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | `7889.9 ms` → **`6789.5 ms`** |
| `QUICK_WEB_SEARCH` | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | `40321.5 ms` → **`7273.2 ms`** |
| `EXTERNAL_RESEARCH` | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 0.97 | `30253.1 ms` → **`15688.0 ms`** |
| `API/SECURITY CONTRACTS` | 5 | N/A | N/A | N/A | 5/5 PASS | N/A | N/A |

* **API/Security Contracts verified:** `GD-16` session rate limit (`200` + `rate_limited` event), `GD-17` HITL approval FSM (`200` edit/save, `409` discard-saved, `404` discarded Qdrant lookup), `GD-18` ingestion dedup/hash conflict (`200` dup, `409` conflict), `GD-19` `DocumentCategory` enum rejection (`422`), `GD-20` missing `X-Service-Token` (`401`) and spoofed `knowledge_scope` (`403`).
* **Unit Test Suites:** Gateway `75 passed` (`pytest`), Flash RAG `34 passed` (`pytest`).

---

## Tech Stack & Resources Used

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | React `18.3.1`, Vite `5.4.2`, `lucide-react`, `@supabase/supabase-js` `^2.120.1`, custom CSS (`tokens.css` / `global.css`) |
| **Gateway Backend** | Python, FastAPI `>=0.110.0`, Uvicorn, LangGraph `>=0.2.30`, `langchain-core`, Pydantic v2, `pydantic-settings`, SQLAlchemy, `httpx`, `PyJWT`, `supabase` `>=2.0.0` |
| **Flash RAG Backend** | Python `3.11` (Docker), FastAPI `>=0.115.0`, Uvicorn, `qdrant-client` `>=1.11.0`, `fastembed` `>=0.3.6`, `pymupdf` `>=1.24.10`, `langchain-text-splitters`, `openai` (optional fallback) |
| **AI / Embedding Models** | Google Gemini REST API (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-4-hydrogen`, `gemini-3.8-flash`), FastEmbed ONNX (`BAAI/bge-small-en-v1.5`, 384d) + sparse encoder |
| **Databases / Vector Store** | Supabase PostgreSQL (Auth + RLS), SQLite fallback (`personal_ai_os.db`), Qdrant (local path in dev, Qdrant Cloud in prod) |
| **External APIs** | Tavily Search API (`SEARCH_PROVIDER=tavily`), Groq API (`GROQ_EVAL_MODEL=qwen/qwen3.8-27b`) |
| **Deployment & Packaging** | Docker (`services/flash-rag/Dockerfile`, pre-cached ONNX weights, `--workers 1`), Render Blueprint (`render.yaml`), Vercel (frontend split-origin) |

---

## Project Structure

```text
contextual-agent-hub/
├── .github/workflows/ci.yml            # GitHub Actions CI (ruff, pytest, Vite build, docker build)
├── docker-compose.yml                  # Local multi-service stack (connects to Qdrant Cloud)
├── render.yaml                         # Render Blueprint (Flash RAG Docker + Gateway Python)
├── frontend/                           # React 18 + Vite SPA
│   ├── .env.example
│   ├── package.json
│   ├── vercel.json                     # Vercel /api/* -> Render Gateway rewrite proxy
│   ├── vite.config.js
│   └── src/
│       ├── api/                        # chatApi, client, knowledgeApi, researchApi, sessionsApi
│       ├── components/
│       │   ├── layout/                 # AppShell, ContextPanel, Sidebar, TopBar
│       │   └── ui/                     # ErrorBoundary, MarkdownView, Badge, Button, Card, Modal
│       ├── hooks/                      # useAppState, useAuth
│       ├── lib/supabase.js             # Supabase client & token refresh mutex
│       ├── pages/                      # AuthPage, ChatPage, DocumentsPage, ResearchPage, ResearchReviewPage
│       └── styles/                     # tokens.css, global.css
└── services/
    ├── gateway/                        # FastAPI + LangGraph API Gateway (:8000)
    │   ├── .dockerignore
    │   ├── .env.example
    │   ├── Dockerfile                  # Multi-stage python:3.11-slim build
    │   ├── requirements.txt
    │   ├── supabase_schema.sql         # PostgreSQL tables & RLS policies
    │   ├── backend/
    │   │   ├── auth.py                 # Supabase JWT verification (JWKS / HS256, leeway=30)
    │   │   ├── config.py               # Pydantic settings
    │   │   ├── main.py                 # App lifespan, CORS, [HTTP] timing middleware, routers
    │   │   ├── db/                     # supabase_client.py, session_repository.py
    │   │   ├── orchestration/          # graph.py, nodes.py, research_nodes.py, research_schemas.py, state.py, time_context.py
    │   │   ├── routers/                # chat, knowledge, rag, research, sessions
    │   │   └── services/               # flash_rag_client, gemini_client, groq_client, research_approval
    │   └── tests/                      # Unit tests + eval/ harness (run_eval.py, eval_metrics.py, golden_dataset_20.json)
    └── flash-rag/                      # FastAPI + Qdrant Hybrid RAG Service (:8001)
        ├── .dockerignore
        ├── .env.example
        ├── Dockerfile                  # Multi-stage python:3.11-slim + cached FastEmbed ONNX model
        ├── main.py                     # App lifespan (Qdrant init + ONNX warmup)
        ├── requirements.txt
        ├── app/
        │   ├── api/                    # documents.py, query.py
        │   ├── core/                   # auth.py (X-Service-Token), config.py
        │   ├── db/                     # qdrant.py, reindex_sparse.py
        │   ├── ingestion/              # layout_parser, text_parser, chunker, validation, pipeline
        │   ├── models/                 # document, generation, intent, rerank, retrieval, state
        │   ├── rag/                    # intent_node, retrieval_node, reranker_node, generator_node
        │   └── services/               # embedding.py, sparse_encoder.py, rrf_reranker.py
        └── tests/                      # Retrieval, reranker, intent, and stabilization tests
```

---

## Local Setup & Installation

### 1. Clone & Configure Environment Files

```powershell
git clone https://github.com/Sathwik1701/Contextual_Agent_Hub.git
cd Contextual_Agent_Hub
```

Copy each `.env.example` to `.env` and fill in your credentials (never commit `.env` files):

* **Gateway (`services/gateway/.env`):** `GEMINI_API_KEY`, `GEMINI_MODEL` (recommended: `gemini-3.5-flash-lite`), `GROQ_API_KEY`, `GROQ_EVAL_MODEL=qwen/qwen3.8-27b`, `MOCK_MODE=false`, `FLASH_RAG_BASE_URL=http://127.0.0.1:8001`, `FLASH_RAG_API_KEY`, `FLASH_RAG_TIMEOUT=10.0`, `RAG_MIN_RELEVANCE_SCORE=0.0`, `TAVILY_API_KEY`, `CORS_ORIGINS`, `USE_SUPABASE_DB=true`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET`, `SUPABASE_SERVICE_ROLE_KEY` (or `DATABASE_URL` when `USE_SUPABASE_DB=false`).
* **Flash RAG (`services/flash-rag/.env`):** `PORT=8001`, `HOST=127.0.0.1`, `INTERNAL_API_KEY` (must match `FLASH_RAG_API_KEY`), `QDRANT_URL` (your Qdrant Cloud HTTPS endpoint), `QDRANT_API_KEY`, `QDRANT_COLLECTION_NAME=rag_multimodal_documents`, `QDRANT_TIMEOUT=15.0`, `EMBEDDING_PROVIDER=huggingface`, `LOCAL_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5`, `RERANKER_SCORE_THRESHOLD=0.25`, `RERANKER_TOP_K=6`, `MAX_UPLOAD_SIZE_MB=25`, `REQUIRE_AUTH_FOR_DOCUMENT_WRITES=true`. *(Leave `QDRANT_URL` empty only for offline/unit-test embedded storage.)*
* **Frontend (`frontend/.env`):** `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, optional `VITE_API_BASE_URL` (defaults to `/api` via Vite proxy in dev), optional `VITE_DEMO_EMAIL` / `VITE_DEMO_PASSWORD`.

If using Supabase PostgreSQL, run `services/gateway/supabase_schema.sql` in the Supabase SQL Editor.

### Engineering Optimizations & Trade-offs
* **`asyncio.to_thread` Offloading (`services/flash-rag/`):** Offloads `PyMuPDF` PDF parsing, text parsing, `fastembed` ONNX warmup, and sparse BM25 encoding off the FastAPI event loop so large ingestion jobs never stall concurrent reads.
* **Dense (`BAAI/bge-small-en-v1.5`, 384d) + Sparse BM25 Hybrid Search & RRF:** Avoids shipping a heavy PyTorch cross-encoder on 512 MB–1 GB instances while achieving `0.94` Recall@5 and `1.00` MRR. Pre-cached at Docker build time (`--workers 1`).
* **LangGraph 3-Tier Intent Routing + Scoped `document_ids` Support:** Routes trivial greetings/clock queries via deterministic fast-path (`15–25 ms`), reserves multi-subquery research for `EXTERNAL_RESEARCH`, and defaults `RAG_MIN_RELEVANCE_SCORE=0.0` (while bypassing any configured cutoff for explicitly scoped `document_ids`) so relevant chunks always reach synthesis.
* **Streaming SSE with `_looks_truncated` Fallback:** Inspects `finishReason` and incomplete citation/markdown tails (`saw_stop=False`) to automatically fall back to the next Gemini model instead of accepting cut-off answers, paired with a `60s` circuit breaker (`3` consecutive `429`/`503` failures).
* **Fail-Fast Qdrant Cloud Config:** Uses configurable `QDRANT_TIMEOUT=15.0s` over TLS and refuses to silently fall back to ephemeral local disk when `QDRANT_URL` is configured, preventing split-brain data loss.
* **Groq LPU Secondary Evaluator (`Semaphore(3)`, top 6 snippets):** Offloads external research snippet scoring from Gemini to `qwen/qwen3.8-27b` with `12/12` `200 OK` (`0` `429` errors).

### 2. Install & Run Services (3 Terminals)

**Terminal 1 — Flash RAG (`:8001`):**
```powershell
cd services/flash-rag
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8001
```

**Terminal 2 — API Gateway (`:8000`):**
```powershell
cd services/gateway
pip install -r requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

**Terminal 3 — Frontend (`:5173`):**
```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

### 3. Run Tests & Evaluation Harness

```powershell
# Unit tests
pytest services/gateway/tests --ignore=services/gateway/tests/eval
pytest services/flash-rag/tests

# Live end-to-end eval (requires :8000 and :8001 running with required PDFs indexed)
python services/gateway/tests/eval/run_eval.py --report-name=eval_report.md
```

---

## Deployment

### Backend Services (Render Blueprint — `render.yaml`)
1. Push this repository to GitHub and create a **Blueprint** in Render pointing to `render.yaml`.
2. Render provisions two services:
   * **`contextual-agent-hub-flash-rag`** (`env: docker`, `rootDir: services/flash-rag`, `Dockerfile`). Build-time step pre-caches `BAAI/bge-small-en-v1.5` ONNX weights; runs `--workers 1 --timeout-keep-alive 65` to avoid duplicate RAM usage on small instances.
   * **`contextual-agent-hub-gateway`** (`rootDir: services/gateway`, deployed as **Docker** using `services/gateway/Dockerfile`, or `env: python` via `render.yaml`).
3. Set all `sync: false` secrets in the Render dashboard (`INTERNAL_API_KEY`, `QDRANT_URL`, `QDRANT_API_KEY`, `GEMINI_API_KEY`, `TAVILY_API_KEY`, `FLASH_RAG_BASE_URL`, `FLASH_RAG_API_KEY`, `CORS_ORIGINS`, `SUPABASE_*`). Set `GEMINI_MODEL=gemini-3.5-flash-lite` on Gateway.

### Frontend (Vercel)
* Set **Root Directory** to `frontend`, **Build Command** to `npm run build`, **Output Directory** to `dist`.
* Configure `VITE_API_BASE_URL` (e.g., `https://<gateway-render-url>/api`), `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, and optionally `VITE_DEMO_EMAIL` / `VITE_DEMO_PASSWORD`.

---

## Usage / API Endpoints

### Gateway (`:8000`) — Supabase `Bearer` JWT required (except `/api/health`)

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service liveness check |
| `POST` | `/api/chat/message` | Unified LangGraph turn (`stream: true` for SSE token/citation/workflow events) |
| `POST` / `GET` | `/api/sessions` | Create or list user sessions |
| `GET` | `/api/sessions/{session_id}/messages` | Fetch session message history |
| `DELETE` | `/api/sessions/{session_id}` | Delete session and cascade messages |
| `GET` / `POST` | `/api/knowledge/documents` & `/upload` | List or upload documents (25 MB bounded read, proxied to Flash RAG) |
| `GET` / `PUT` / `DELETE` | `/api/knowledge/documents/{document_id}` | Inspect, update, or delete indexed documents |
| `GET` | `/api/research/session/{session_id}` | List research drafts for a session |
| `GET` / `PUT` | `/api/research/{draft_id}` & `/edit` | Fetch or edit a research draft |
| `POST` | `/api/research/{draft_id}/save`, `/reconcile`, `/discard` | HITL draft lifecycle transitions |
| `GET` | `/api/rag/test` | Gateway-to-Flash-RAG connectivity check |

### Flash RAG (`:8001`) — `X-Service-Token` required

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Service liveness check |
| `POST` | `/api/rag/retrieve` | Hybrid dense + sparse search with RRF reranking and citations |
| `POST` | `/api/documents/upload` | Parse, chunk, embed, and upsert PDF/text documents |
| `GET` / `PUT` / `DELETE` | `/api/documents` & `/{document_id}` | List, inspect, version-update, or delete document vectors |

---

## Future Scope / Roadmap

1. **Secondary LLM Provider Fallback:** Add a second provider (e.g., Groq or OpenRouter) behind `GeminiClient` so simultaneous upstream Gemini `429`/`503` spikes never stall routing or synthesis.
2. **Non-Blocking Supabase Pre-Stream Writes:** Move `update_session_title_if_default` (and parallelize `create_message(role="user")`) off the synchronous pre-SSE path in `services/gateway/backend/routers/chat.py` to cut ~300–500 ms from fast-path TTFT.
3. **Inline Citation Consistency on Hybrid Research:** Tighten the synthesis prompt for `EXTERNAL_RESEARCH_WITH_RAG` (`GD-15`) so `[Doc: <filename>]` citations always appear alongside web markdown links when personal chunks are used.
4. **Cross-Encoder / Adaptive Grounding Calibration:** Evaluate a lightweight cross-encoder or query-level score calibration to reduce negative-grounding false positives (`GD-10`) without hurting multi-hop recall (`GD-07`).
5. **Post-Migration Qdrant Cloud Benchmark:** Re-upload the 4 golden PDFs to Qdrant Cloud and record warm cloud retrieval latency in the scorecard (replacing the `[TBD]` placeholder).
