# Personal AI OS — Evaluation Baseline Report

## 1. Run Metadata
- **Timestamp (UTC):** `2026-12-18T11:24:30.851545+00:00`
- **Gateway Health (:8000):** `{'status': 'ok', 'service': 'Personal AI OS Conversational Gateway'}`
- **Flash RAG Health (:8001):** `{'status': 'ok', 'service': 'Multimodal RAG Orchestrator'}`
- **MOCK_MODE:** `False`
- **Active LLM / Judge Model:** `gemini-3.8-flash` (Gemini key configured: `True`, Tavily configured: `True`)
- **Flash RAG Threshold / Top-K:** `0.25` / `6`
- **Indexed Documents in Flash RAG:** `3` (flashrag.pdf, gateway langGraph.pdf, R_approval_Ingestion.pdf)
- **Python Process RSS Snapshot:** `[{'pid': '28656', 'rss_mb': 236.1}, {'pid': '44208', 'rss_mb': 92.4}, {'pid': '25004', 'rss_mb': 86.5}]`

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
| Negative Grounding Abstention Faithfulness | = 1.00 | 1.00 | **PASS** |
| Negative Grounding Retrieval FP Rate | = 0.00 | 0.50 | **FAIL** |
| Generation Faithfulness (GD-01..15) | >= 0.95 | 0.84 | **FAIL** |
| Generation Answer Relevancy (GD-01..15) | >= 0.90 | 0.79 | **FAIL** |
| Context Precision (GD-01..15) | Informational | 0.80 | **INFO** |
| must_contain Recall (GD-01..15) | Informational | 0.59 | **INFO** |
| must_not_contain Violation Rate | 0.00 | 0.00 | **PASS** |
| TTFT p50 / p95 (ms) | Informational | 2744.5 / 32121.8 | **INFO** |
| Total Turn Latency p50 / p95 (ms) | Informational | 4194.9 / 32133.3 | **INFO** |
| Flash RAG Latency mean (ms) | Informational | 87.80 | **INFO** |

## 3. Per-Track Breakdown
| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DIRECT_CHAT | 3 | 1.00 | 1.00 | N/A | 1.00 | 1.00 | 2035.8 |
| PERSONAL_RAG | 6 | 1.00 | 1.00 | 0.94 | 0.76 | 0.69 | 4342.7 |
| NEGATIVE_GROUNDING | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 0.95 | 2337.1 |
| QUICK_WEB_SEARCH | 2 | 1.00 | 1.00 | 1.00 | 0.50 | 0.50 | 4364.7 |
| EXTERNAL_RESEARCH | 2 | 1.00 | 1.00 | 1.00 | 0.95 | 0.85 | 34992.0 |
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
- **GD-05 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['100000']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-06 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['900', '100', 'is_active']`; low faithfulness=0.4 (The assistant failed to answer most of the prompt's specific questions regarding chunk size, chunk overlap, and the 4 stages of versioned updates, only providing snippet text for max upload size.); low answer_relevancy=0.2 (The assistant failed to answer most of the prompt's specific questions regarding chunk size, chunk overlap, and the 4 stages of versioned updates, only providing snippet text for max upload size.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-07 (PERSONAL_RAG_MULTI_HOP):** Direct Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf']`, scores `[0.4911, 0.4551, 0.4505, 0.4224, 0.383, 0.3503]`); E2E Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'gateway langGraph.pdf']`, scores `[0.4911, 0.4551, 0.4505, 0.4224, 0.383, 0.3503, 0.347, 0.3462]`); missing must_contain terms `['HierarchicalChunker', 'CitationBadge', '_build_context_block', 'MarkdownView.jsx']`; low faithfulness=0.4 (The assistant failed to trace how page_number and inline document citations break end-to-end across ingestion, Flash RAG, and Gateway audits, instead outputting a raw document snippet.); low answer_relevancy=0.3 (The assistant failed to trace how page_number and inline document citations break end-to-end across ingestion, Flash RAG, and Gateway audits, instead outputting a raw document snippet.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-08 (PERSONAL_RAG_COREFERENCE):** needs_rag mismatch (expected `True`, got `False`); E2E Recall@5=0.00 (retrieved `[]`, scores `[]`); missing must_contain terms `['30.0', '60', '0.40', '0.30', '0.15']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': False, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'synthesize_response:generating']`
- **GD-09 (PERSONAL_RAG_SCOPED_FILTER):** missing must_contain terms `['file.read', 'max_length']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-10 (NEGATIVE_GROUNDING_ABSTENTION):** Negative grounding retrieval FP: returned 1 chunk(s) `['R_approval_Ingestion.pdf']` with scores `[0.2548]` above threshold `0.25` (root cause: `RAG/backend/app/services/rrf_reranker.py`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-13 (QUICK_WEB_SEARCH_HYBRID_RAG):** missing must_contain terms `['1.11.0']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}); low faithfulness=0.0 (The assistant response was truncated mid-sentence and failed to provide any comparison.); low answer_relevancy=0.0 (The assistant response was truncated mid-sentence and failed to provide any comparison.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'quick_web_search:searching', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'quick_web_search:completed', 'synthesize_response:generating']`
- **GD-14 (EXTERNAL_RESEARCH_WEB_ONLY):** low faithfulness=0.9 (The assistant provides a structured comparative report using the retrieved context with proper inline citations and a references section, though it relies somewhat heavily on raw snippet formatting rather than a fully cohesive narrative analysis.); low answer_relevancy=0.7 (The assistant provides a structured comparative report using the retrieved context with proper inline citations and a references section, though it relies somewhat heavily on raw snippet formatting rather than a fully cohesive narrative analysis.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
- **GD-15 (EXTERNAL_RESEARCH_WITH_RAG):** missing must_contain terms `['AlgorithmicRRFReranker']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 10, 'raw_urls_count': 10, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
