# Contextual Agent Hub — Evaluation Baseline Report

## 1. Run Metadata
- **Timestamp (UTC):** `2026-12-26T19:08:47.300617+00:00`
- **Gateway Health (:8000):** `{'status': 'ok', 'service': 'Contextual Agent Hub Conversational Gateway'}`
- **Flash RAG Health (:8001):** `{'status': 'ok', 'service': 'Multimodal RAG Orchestrator'}`
- **MOCK_MODE:** `False`
- **Active LLM / Judge Model:** `gemini-3.5-flash-lite` (Gemini key configured: `True`, Tavily configured: `True`)
- **Flash RAG Threshold / Top-K:** `0.25` / `6`
- **Indexed Documents in Flash RAG:** `4` (flashrag.pdf, R_approval_Ingestion.pdf, gateway langGraph.pdf, Sathwik_Dandanayakula_CV.pdf)
- **Python Process RSS Snapshot:** `[{'pid': '11532', 'rss_mb': 332.7}, {'pid': '28344', 'rss_mb': 141.2}, {'pid': '9004', 'rss_mb': 108.5}]`

## 2. Summary Scorecard
| Metric | Target | Actual | Status |
| :--- | :--- | :--- | :--- |
| Route Accuracy (GD-01..15) | >= 0.95 | 1.00 | **PASS** |
| Fast-Path Accuracy (GD-01..15) | Informational | 1.00 | **PASS** |
| needs_rag Accuracy (GD-01..15) | >= 0.95 | 1.00 | **PASS** |
| Exact Node Sequence (GD-01..15) | >= 0.90 | 1.00 | **PASS** |
| Unnecessary Tool/RAG Call Rate | 0.00 | 0.00 | **PASS** |
| Flash RAG Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Flash RAG MRR (GD-04..09) | >= 0.85 | 0.89 | **PASS** |
| Flash RAG NDCG@5 (GD-04..09) | >= 0.85 | 0.92 | **PASS** |
| Gateway E2E Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Negative Grounding Abstention Faithfulness | = 1.00 | 1.00 | **PASS** |
| Negative Grounding Retrieval FP Rate | = 0.00 | 0.50 | **FAIL** |
| Generation Faithfulness (GD-01..15) | >= 0.95 | 0.98 | **PASS** |
| Generation Answer Relevancy (GD-01..15) | >= 0.90 | 0.99 | **PASS** |
| Context Precision (GD-01..15) | Informational | 0.88 | **INFO** |
| must_contain Recall (GD-01..15) | Informational | 0.89 | **INFO** |
| must_not_contain Violation Rate | 0.00 | 0.00 | **PASS** |
| TTFT p50 / p95 (ms) | Informational | 3953.0 / 23897.9 | **INFO** |
| Total Turn Latency p50 / p95 (ms) | Informational | 4750.2 / 24109.7 | **INFO** |
| Flash RAG Latency mean (ms) | Informational | 228.77 | **INFO** |

## 3. Per-Track Breakdown
| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DIRECT_CHAT | 3 | 1.00 | 1.00 | N/A | 1.00 | 1.00 | 2310.9 |
| PERSONAL_RAG | 6 | 1.00 | 1.00 | 0.94 | 0.97 | 0.97 | 5296.9 |
| NEGATIVE_GROUNDING | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 4619.0 |
| QUICK_WEB_SEARCH | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 4257.1 |
| EXTERNAL_RESEARCH | 2 | 1.00 | 1.00 | 1.00 | 0.97 | 1.00 | 30980.6 |
| API/SECURITY CONTRACTS | 5 | N/A | N/A | N/A | 5/5 PASS | N/A | N/A |

### API & Security Contract Checks (GD-16 to GD-20)
| Case ID | Track | Status | HTTP Code | Observed Details |
| :--- | :--- | :---: | :---: | :--- |
| GD-16 | EXTERNAL_RESEARCH_RATE_LIMIT | **PASS** | 200 | rate_limited_events=1, search_events=0, report_events=0; message=Research rate limit reached (5 requests per 300s for this session). Please wait before starting another research run. |
| GD-17 | PHASE4_HITL_APPROVAL_FSM | **PASS** | 200 | edit=200(EDITED), urls_preserved=True, save=200(SAVED), discard_saved=409, discard_unapproved=200(DISCARDED), discarded_qdrant_lookup=404 |
| GD-18 | INGESTION_DEDUP_AND_CONFLICT | **PASS** | 409 | upload=200, same_id_dup=200(duplicate, chunks=0), conflict=409(document_id_hash_conflict), cross_id_dup=200(returned_id==orig:True) |
| GD-19 | CONTRACT_CATEGORY_ENUM | **PASS** | 422 | Gateway rejected invalid category cleanly with HTTP 422: {'detail': [{'type': 'enum', 'loc': ['body', 'category'], 'msg': "Input should be 'profile', 'resume', 'skills', 'projects', 'interests', 'research', 'learning_notes' or 'general'", 'input': 'invalid_custom_tag', 'ctx': {'expected': "'profile', 'resume', 'skills', 'projects', 'interests', 'research', 'learning_notes' or 'general'"}}]} |
| GD-20 | SECURITY_SERVICE_TOKEN_AND_SCOPE | **PASS** | 403 | no_token_retrieve=401, no_token_upload=401, spoofed_scope=403 (Caller-supplied knowledge_scope is not authorized for this service token.) |

## 4. Failure & Degradation Diagnostics
- **GD-04 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['300']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-06 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['is_active']`; low faithfulness=0.8 (The assistant correctly states the chunk size, overlap, and max upload size, but claims the 4 stages are missing from the context when the ground truth shows they were partially available or absent from the chunks (depending on strict text presence).) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-07 (PERSONAL_RAG_MULTI_HOP):** Direct Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'gateway langGraph.pdf']`, scores `[0.4551, 0.453, 0.4207, 0.3804, 0.3494, 0.3486]`); E2E Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'gateway langGraph.pdf', 'R_approval_Ingestion.pdf']`, scores `[0.4551, 0.4505, 0.4224, 0.383, 0.3494, 0.3479, 0.3462, 0.3411]`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-09 (PERSONAL_RAG_SCOPED_FILTER):** missing must_contain terms `['file.read', 'max_length']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-10 (NEGATIVE_GROUNDING_ABSTENTION):** Negative grounding retrieval FP: returned 1 chunk(s) `['R_approval_Ingestion.pdf']` with scores `[0.2548]` above threshold `0.25` (root cause: `RAG/backend/app/services/rrf_reranker.py`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-15 (EXTERNAL_RESEARCH_WITH_RAG):** missing must_contain terms `['AlgorithmicRRFReranker']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 10, 'raw_urls_count': 10, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
