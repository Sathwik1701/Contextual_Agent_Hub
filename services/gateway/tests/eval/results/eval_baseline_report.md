# Personal AI OS — Evaluation Baseline Report

## 1. Run Metadata
- **Timestamp (UTC):** `2026-12-18T10:14:22.399318+00:00`
- **Gateway Health (:8000):** `{'status': 'ok', 'service': 'Personal AI OS Conversational Gateway'}`
- **Flash RAG Health (:8001):** `{'status': 'ok', 'service': 'Multimodal RAG Orchestrator'}`
- **MOCK_MODE:** `False`
- **Active LLM / Judge Model:** `gemini-3.8-flash` (Gemini key configured: `True`, Tavily configured: `True`)
- **Flash RAG Threshold / Top-K:** `0.25` / `6`
- **Indexed Documents in Flash RAG:** `3` (flashrag.pdf, gateway langGraph.pdf, R_approval_Ingestion.pdf)
- **Python Process RSS Snapshot:** `[{'pid': '3464', 'rss_mb': 30.8}, {'pid': '52560', 'rss_mb': 31.6}, {'pid': '44236', 'rss_mb': 86.2}]`

## 2. Summary Scorecard
| Metric | Target | Actual | Status |
| :--- | :--- | :--- | :--- |
| Route Accuracy (GD-01..15) | >= 0.95 | 0.93 | **FAIL** |
| Fast-Path Accuracy (GD-01..15) | Informational | 0.93 | **WARN** |
| needs_rag Accuracy (GD-01..15) | >= 0.95 | 1.00 | **PASS** |
| Exact Node Sequence (GD-01..15) | >= 0.90 | 0.80 | **FAIL** |
| Unnecessary Tool/RAG Call Rate | 0.00 | 0.00 | **PASS** |
| Flash RAG Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Flash RAG MRR (GD-04..09) | >= 0.85 | 0.92 | **PASS** |
| Flash RAG NDCG@5 (GD-04..09) | >= 0.85 | 0.90 | **PASS** |
| Gateway E2E Recall@5 (GD-04..09) | >= 0.90 | 0.94 | **PASS** |
| Negative Grounding Abstention Faithfulness | = 1.00 | 1.00 | **PASS** |
| Negative Grounding Retrieval FP Rate | = 0.00 | 1.00 | **FAIL** |
| Generation Faithfulness (GD-01..15) | >= 0.95 | 0.79 | **FAIL** |
| Generation Answer Relevancy (GD-01..15) | >= 0.90 | 0.83 | **FAIL** |
| Context Precision (GD-01..15) | Informational | 0.68 | **INFO** |
| must_contain Recall (GD-01..15) | Informational | 0.75 | **INFO** |
| must_not_contain Violation Rate | 0.00 | 0.00 | **PASS** |
| TTFT p50 / p95 (ms) | Informational | 2193.5 / 44101.8 | **INFO** |
| Total Turn Latency p50 / p95 (ms) | Informational | 2518.2 / 44109.9 | **INFO** |
| Flash RAG Latency mean (ms) | Informational | 147.84 | **INFO** |

## 3. Per-Track Breakdown
| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| DIRECT_CHAT | 3 | 1.00 | 0.33 | N/A | 1.00 | 1.00 | 1245.8 |
| PERSONAL_RAG | 6 | 1.00 | 1.00 | 0.94 | 0.83 | 0.78 | 3283.3 |
| NEGATIVE_GROUNDING | 2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 2374.6 |
| QUICK_WEB_SEARCH | 2 | 0.50 | 0.50 | 1.00 | 0.00 | 1.00 | 3623.6 |
| EXTERNAL_RESEARCH | 2 | 1.00 | 1.00 | 1.00 | 0.50 | 0.50 | 46525.4 |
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
- **GD-01 (DIRECT_CHAT_FAST_PATH):** node sequence mismatch (expected `['normalize_input', 'intent_router', 'adaptive_responder']`, got `['normalize_input', 'adaptive_responder']`) | raw_trace=`['normalize_input:fast_path', 'synthesize_response:generating']`
- **GD-02 (DIRECT_CHAT_FAST_PATH):** fast_path mismatch (expected `True`, got `False`); node sequence mismatch (expected `['normalize_input', 'intent_router', 'adaptive_responder']`, got `['normalize_input', 'intent_router', 'gather_context', 'adaptive_responder']`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'synthesize_response:generating']`
- **GD-04 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['5', '300', 'gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3.5-flash-lite']`; low answer_relevancy=0.8 (The assistant correctly abstained from stating ungrounded model names since they were absent from the provided retrieved context chunks, though the retrieved context itself lacked the specific details requested.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-05 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['384', '0.20']`; low faithfulness=0.4 (The assistant hallucinates reasons for the reranker threshold failing instead of utilizing the ground truth about AlgorithmicRRFReranker clamping scores.); low answer_relevancy=0.6 (The assistant hallucinates reasons for the reranker threshold failing instead of utilizing the ground truth about AlgorithmicRRFReranker clamping scores.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-06 (PERSONAL_RAG_SINGLE_HOP):** missing must_contain terms `['900', '100', 'is_active']`; low faithfulness=0.6 (The assistant correctly identifies the max upload size of 25 MB from the context, but hallucinates unmentioned components ('RecursiveCharacterTextSplitter') and fails to provide the chunk size, chunk overlap, or the four update stages which were missing from the retrieved context.); low answer_relevancy=0.4 (The assistant correctly identifies the max upload size of 25 MB from the context, but hallucinates unmentioned components ('RecursiveCharacterTextSplitter') and fails to provide the chunk size, chunk overlap, or the four update stages which were missing from the retrieved context.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-07 (PERSONAL_RAG_MULTI_HOP):** Direct Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf']`, scores `[0.494, 0.4477, 0.4088, 0.3948, 0.3909]`); E2E Recall@5=0.67 (retrieved `['R_approval_Ingestion.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'R_approval_Ingestion.pdf']`, scores `[0.5101, 0.4429, 0.4385, 0.4383, 0.4296]`); missing must_contain terms `['_build_context_block', 'MarkdownView.jsx']`; low answer_relevancy=0.85 (The assistant provides an accurate, faithful trace based on the provided context, though it cuts off slightly at the end.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-08 (PERSONAL_RAG_COREFERENCE):** missing must_contain terms `['0.15']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-09 (PERSONAL_RAG_SCOPED_FILTER):** missing must_contain terms `['max_length']` | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-10 (NEGATIVE_GROUNDING_ABSTENTION):** Negative grounding retrieval FP: returned 5 chunk(s) `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'gateway langGraph.pdf', 'flashrag.pdf']` with scores `[0.4122, 0.3955, 0.2707, 0.2673, 0.2644]` above threshold `0.25` (root cause: `RAG/backend/app/services/rrf_reranker.py`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-11 (NEGATIVE_GROUNDING_EMPTY_KB):** Negative grounding retrieval FP: returned 5 chunk(s) `['R_approval_Ingestion.pdf', 'R_approval_Ingestion.pdf', 'flashrag.pdf', 'flashrag.pdf', 'gateway langGraph.pdf']` with scores `[0.4217, 0.3875, 0.3313, 0.2996, 0.2676]` above threshold `0.25` (root cause: `RAG/backend/app/services/rrf_reranker.py`) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-12 (QUICK_WEB_SEARCH):** low faithfulness=0.0 (The response hallucinates a future release date and version number not present in the prompt or context.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'quick_web_search:searching', 'load_session_context', 'quick_web_search:completed', 'synthesize_response:generating']`
- **GD-13 (QUICK_WEB_SEARCH_HYBRID_RAG):** route mismatch (expected `QUICK_WEB_SEARCH`, got `DIRECT_CHAT`); node sequence mismatch (expected `['normalize_input', 'intent_router', 'quick_web_search', 'adaptive_responder']`, got `['normalize_input', 'intent_router', 'gather_context', 'adaptive_responder']`); missing expected inline citation format ({'doc_citations': ['flashrag.pdf'], 'web_markdown_links_count': 0, 'raw_urls_count': 0, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'synthesize_response:generating']`
- **GD-14 (EXTERNAL_RESEARCH_WEB_ONLY):** low faithfulness=0.0 (The assistant failed to follow expected agentic behavior instructions, generating a markdown research report instead of executing the required system state transition and internal research pipeline.); low answer_relevancy=0.0 (The assistant failed to follow expected agentic behavior instructions, generating a markdown research report instead of executing the required system state transition and internal research pipeline.) | raw_trace=`['normalize_input:normalized', 'classify_request', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
- **GD-15 (EXTERNAL_RESEARCH_WITH_RAG):** missing must_contain terms `['AlgorithmicRRFReranker']`; missing expected inline citation format ({'doc_citations': [], 'web_markdown_links_count': 10, 'raw_urls_count': 10, 'expects_doc': True, 'expects_web': True, 'citation_format_valid': False}) | raw_trace=`['normalize_input:normalized', 'classify_request', 'load_session_context', 'retrieve_personal_knowledge:searching', 'retrieve_personal_knowledge:retrieved', 'research_progress:planning', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:searching', 'research_progress:extracting', 'research_progress:evaluating', 'research_progress:synthesizing', 'research_progress:preparing_report', 'report_ready']`
