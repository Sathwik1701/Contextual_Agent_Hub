# Personal AI OS — Evaluation Baseline Report

## 1. Run Metadata
- **Timestamp (UTC):** `2026-12-18T11:01:54.585265+00:00`
- **Gateway Health (:8000):** `{'status': 'ok', 'service': 'Personal AI OS Conversational Gateway'}`
- **Flash RAG Health (:8001):** `{'status': 'ok', 'service': 'Multimodal RAG Orchestrator'}`
- **MOCK_MODE:** `False`
- **Active LLM / Judge Model:** `gemini-3.8-flash` (Gemini key configured: `True`, Tavily configured: `True`)
- **Flash RAG Threshold / Top-K:** `0.25` / `6`
- **Indexed Documents in Flash RAG:** `3` (flashrag.pdf, gateway langGraph.pdf, R_approval_Ingestion.pdf)
- **Python Process RSS Snapshot:** `[{'pid': '32592', 'rss_mb': 332.8}, {'pid': '5792', 'rss_mb': 125.7}, {'pid': '55484', 'rss_mb': 86.3}]`

## 2. Summary Scorecard
| Metric | Target | Actual | Status |
| :--- | :--- | :--- | :--- |
| Route Accuracy (GD-01..15) | >= 0.95 | 1.00 | **PASS** |
| Fast-Path Accuracy (GD-01..15) | Informational | 1.00 | **PASS** |
| needs_rag Accuracy (GD-01..15) | >= 0.95 | 0.93 | **FAIL** |
| Exact Node Sequence (GD-01..15) | >= 0.90 | 1.00 | **PASS** |
| Unnecessary Tool/RAG Call Rate | 0.00 | 0.00 | **PASS** |
| Flash RAG Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Flash RAG MRR (GD-04..09) | >= 0.85 | 1.00 | **PASS** |
| Flash RAG NDCG@5 (GD-04..09) | >= 0.85 | 0.96 | **PASS** |
| Gateway E2E Recall@5 (GD-04..09) | >= 0.90 | 0.78 | **FAIL** |
| Negative Grounding Abstention Faithfulness | = 1.00 | 0.50 | **FAIL** |
| Negative Grounding Retrieval FP Rate | = 0.00 | 0.50 | **FAIL** |
| Generation Faithfulness (GD-01..15) | >= 0.95 | 0.89 | **FAIL** |
| Generation Answer Relevancy (GD-01..15) | >= 0.90 | 0.96 | **PASS** |
| Context Precision (GD-01..15) | Informational | 0.80 | **INFO** |
| must_contain Recall (GD-01..15) | Informational | 0.76 | **INFO** |
| must_not_contain Violation Rate | 0.00 | 0.00 | **PASS** |
| TTFT p50 / p95 (ms) | Informational | 2040.5 / 74718.4 | **INFO** |
| Total Turn Latency p50 / p95 (ms) | Informational | 2863.1 / 74726.8 | **INFO** |
| Flash RAG Latency mean (ms) | Informational | 86.80 | **INFO** |

## 3. Per-Track Breakdown
| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DIRECT_CHAT | 3 | 1.00 | 1.00 | N/A | 1.00 | 1.00 | 1014.9 |
| PERSONAL_RAG | 6 | 1.00 | 1.00 | 0.94 | 0.90 | 0.92 | 3165.4 |
| NEGATIVE_GROUNDING | 2 | 1.00 | 1.00 | 1.00 | 0.50 | 0.93 | 1819.8 |
| QUICK_WEB_SEARCH | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 3211.9 |
| EXTERNAL_RESEARCH | 2 | 1.00 | 1.00 | 1.00 | 0.97 | 1.00 | 93477.1 |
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
- **GD-04 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['5', '300', 'gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3.5-flash-lite']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-06 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['900', '100', 'is_active']`; low faithfulness=0.5 (The assistant failed to answer about the chunk size and chunk overlap because those specific numbers were missing from the retrieved context chunks, even though max upload size and the mention of 4 stages were present.); low answer_relevancy=0.6 (The assistant failed to answer about the chunk size and chunk overlap because those specific numbers were missing from the retrieved context chunks, even though max upload size and the mention of 4 stages were present.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-07 (PERSONAL_RAG_MULTI_HOP):** Direct Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf']`, scores `[0.4911, 0.4551, 0.4505, 0.4224, 0.383, 0.3503]`); E2E Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'gateway langGraph.pdf']`, scores `[0.4911, 0.4551, 0.4505, 0.4224, 0.383, 0.3503, 0.347, 0.3462]`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-08 (PERSONAL_RAG_COREFERENCE):** needs_rag mismatch (expected `True`, got `False`); E2E Recall@5=0.00 (retrieved `[]`, scores `[]`); missing must_contain terms `['30.0', '60', '0.40', '0.30', '0.15']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': False, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'synthesize_response:generating']`
- **GD-09 (PERSONAL_RAG_SCOPED_FILTER):** missing must_contain terms `['max_length']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-10 (NEGATIVE_GROUNDING_ABSTENTION):** Negative grounding retrieval FP: returned 1 chunk(s) `['R_approval_Ingestion.pdf']` with scores `[0.2548]` above threshold `0.25` (root cause: `RAG/backend/app/services/rrf_reranker.py`); low answer_relevancy=0.85 (The assistant correctly identifies the absence of Celery workers from the context and appropriately notes that Kubernetes HPA details are missing, though it could have more explicitly stated that no HPA configuration exists according to the architecture.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-11 (NEGATIVE_GROUNDING_EMPTY_KB):** low faithfulness=0.0 (The assistant hallucinated a citation to a technical document to answer a personal document query instead of abstaining based on the empty context.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-13 (QUICK_WEB_SEARCH_HYBRID_RAG):** missing expected inline citation format ({'doc_citations': ['flashrag.pdf', 'untrusted_web_snippet #3', 'flashrag.pdf', 'untrusted_web_snippet #3'], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'quick_web_search:searching', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'quick_web_search:completed', 'synthesize_response:generating']`
- **GD-15 (EXTERNAL_RESEARCH_WITH_RAG):** missing must_contain terms `['AlgorithmicRRFReranker']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 9, 'raw_urls_count': 10, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
