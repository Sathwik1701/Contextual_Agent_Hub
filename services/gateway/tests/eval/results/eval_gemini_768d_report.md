# Contextual Agent Hub — Evaluation Baseline Report

## 1. Run Metadata
- **Timestamp (UTC):** `2027-01-01T17:23:17.649521+00:00`
- **Gateway Health (:8000):** `{'status': 'ok', 'service': 'Contextual Agent Hub Conversational Gateway'}`
- **Flash RAG Health (:8001):** `{'status': 'ok', 'service': 'Multimodal RAG Orchestrator'}`
- **MOCK_MODE:** `False`
- **Active LLM / Judge Model:** `gemini-3.5-flash-lite` (Gemini key configured: `False`, Tavily configured: `True`)
- **Flash RAG Threshold / Top-K:** `0.2` / `6`
- **Indexed Documents in Flash RAG:** `4` (SATHWIK_DANDANAYAKULA_CV.pdf, R_approval_Ingestion.pdf, flashrag.pdf, gateway langGraph.pdf)
- **Python Process RSS Snapshot:** `[{'pid': '32568', 'rss_mb': 212.4}, {'pid': '28944', 'rss_mb': 141.3}, {'pid': '28660', 'rss_mb': 108.2}]`

## 2. Summary Scorecard
| Metric | Target | Actual | Status |
| :--- | :--- | :--- | :--- |
| Route Accuracy (GD-01..15) | >= 0.95 | 0.87 | **FAIL** |
| Fast-Path Accuracy (GD-01..15) | Informational | 1.00 | **PASS** |
| needs_rag Accuracy (GD-01..15) | >= 0.95 | 0.93 | **FAIL** |
| Exact Node Sequence (GD-01..15) | >= 0.90 | 0.87 | **FAIL** |
| Unnecessary Tool/RAG Call Rate | 0.00 | 0.20 | **FAIL** |
| Flash RAG Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Flash RAG MRR (GD-04..09) | >= 0.85 | 1.00 | **PASS** |
| Flash RAG NDCG@5 (GD-04..09) | >= 0.85 | 0.96 | **PASS** |
| Gateway E2E Recall@5 (GD-04..09) | >= 0.90 | 0.78 | **FAIL** |
| Negative Grounding Abstention Faithfulness | = 1.00 | N/A | **SKIPPED** |
| Negative Grounding Retrieval FP Rate | = 0.00 | 0.50 | **FAIL** |
| Generation Faithfulness (GD-01..15) | >= 0.95 | N/A | **SKIPPED** |
| Generation Answer Relevancy (GD-01..15) | >= 0.90 | N/A | **SKIPPED** |
| Context Precision (GD-01..15) | Informational | N/A | **INFO** |
| must_contain Recall (GD-01..15) | Informational | 0.62 | **INFO** |
| must_not_contain Violation Rate | 0.00 | 0.00 | **PASS** |
| TTFT p50 / p95 (ms) | Informational | 1890.6 / 8452.9 | **INFO** |
| Total Turn Latency p50 / p95 (ms) | Informational | 5155.3 / 8670.0 | **INFO** |
| Flash RAG Latency mean (ms) | Informational | 1347.41 | **INFO** |

## 3. Per-Track Breakdown
| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DIRECT_CHAT | 3 | 0.67 | 0.67 | N/A | N/A | N/A | 2735.4 |
| PERSONAL_RAG | 6 | 0.83 | 0.83 | 0.94 | N/A | N/A | 5039.6 |
| NEGATIVE_GROUNDING | 2 | 1.00 | 1.00 | 1.00 | N/A | N/A | 2960.0 |
| QUICK_WEB_SEARCH | 2 | 1.00 | 1.00 | 1.00 | N/A | N/A | 4871.3 |
| EXTERNAL_RESEARCH | 2 | 1.00 | 1.00 | 1.00 | N/A | N/A | 8269.5 |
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
- **GD-03 (DIRECT_CHAT_GUARDRAIL):** route mismatch (expected `DIRECT_CHAT`, got `EXTERNAL_RESEARCH`); node sequence mismatch (expected `['normalize_input', 'intent_router', 'gather_context', 'adaptive_responder']`, got `['normalize_input', 'intent_router', 'plan_research', 'execute_external_search', 'extract_source_content', 'evaluate_sources', 'synthesize_research_report']`); unnecessary RAG/tool invocation | raw_trace=`['normalize_input:normalized', 'classify_request', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
- **GD-04 (PERSONAL_RAG_SINGLE_HOP):** route mismatch (expected `DIRECT_CHAT`, got `EXTERNAL_RESEARCH`); node sequence mismatch (expected `['normalize_input', 'intent_router', 'gather_context', 'adaptive_responder']`, got `['normalize_input', 'intent_router', 'gather_context', 'plan_research', 'execute_external_search', 'extract_source_content', 'evaluate_sources', 'synthesize_research_report']`); unnecessary RAG/tool invocation; missing must_contain terms `['300', 'gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3.5-flash-lite']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 2, 'raw_urls_count': 2, 'expects_doc': True, 'expects_web': False, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
- **GD-05 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['BAAI/bge-small-en-v1.5', '384', '100000', '0.20']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-06 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['900', '100', 'is_active']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-07 (PERSONAL_RAG_MULTI_HOP):** Direct Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf']`, scores `[0.4529, 0.4493, 0.4204, 0.3538, 0.3523, 0.3496]`); E2E Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'gateway langGraph.pdf']`, scores `[0.4529, 0.4493, 0.4188, 0.3538, 0.3523, 0.3496, 0.3482, 0.3481]`); missing must_contain terms `['MarkdownView.jsx']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-08 (PERSONAL_RAG_COREFERENCE):** needs_rag mismatch (expected `True`, got `False`); E2E Recall@5=0.00 (retrieved `[]`, scores `[]`); missing must_contain terms `['30.0', '60', '0.40', '0.30', '0.15']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': False, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'synthesize_response:generating']`
- **GD-09 (PERSONAL_RAG_SCOPED_FILTER):** missing must_contain terms `['authentication']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-10 (NEGATIVE_GROUNDING_ABSTENTION):** Negative grounding retrieval FP: returned 2 chunk(s) `['R_approval_Ingestion.pdf', 'flashrag.pdf']` with scores `[0.2643, 0.2391]` above threshold `0.2` (root cause: `RAG/backend/app/services/rrf_reranker.py`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-13 (QUICK_WEB_SEARCH_HYBRID_RAG):** missing must_contain terms `['1.11.0']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 1, 'raw_urls_count': 1, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'quick_web_search:searching', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'quick_web_search:completed', 'synthesize_response:generating']`
- **GD-15 (EXTERNAL_RESEARCH_WITH_RAG):** missing must_contain terms `['AlgorithmicRRFReranker']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 7, 'raw_urls_count': 7, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'retrieve_personal_knowledge:searching', 'load_session_context', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
