import asyncio
from app.models.retrieval import RetrievedChunk
from app.models.rerank import RankedChunk
from app.rag.reranker_node import CrossEncoderReranker
from app.services.rrf_reranker import AlgorithmicRRFReranker


def test_empty_candidates():
    result = asyncio.run(
        CrossEncoderReranker.rerank(
            query="What are the terms?",
            candidate_chunks=[],
            top_n=5,
            score_threshold=0.35,
        )
    )
    assert result == []


def test_reranker_threshold_filtering_and_ranking():
    candidates = [
        RetrievedChunk(
            chunk_id="1",
            document_id="doc1",
            text="Unrelated boilerplate paragraph with zero overlap.",
            section_header="Appendix",
        ),
        RetrievedChunk(
            chunk_id="2",
            document_id="doc1",
            text="Appointment cancellation policy requires 24 hours notice to avoid a fee.",
            section_header="Cancellation Policy",
        ),
        RetrievedChunk(
            chunk_id="3",
            document_id="doc1",
            text="Cancellation policy details are covered under clinic rules.",
            section_header="General",
        ),
    ]

    result = asyncio.run(
        CrossEncoderReranker.rerank(
            query="cancellation policy fee",
            candidate_chunks=candidates,
            top_n=2,
            score_threshold=0.45,
        )
    )

    assert len(result) <= 2
    assert all(isinstance(item, RankedChunk) for item in result)
    assert result[0].chunk_id == "2"
    assert all(0.20 <= item.relevance_score <= 0.99 for item in result)
    assert all(item.relevance_score >= 0.45 for item in result)


def test_algorithmic_reranker_heading_boost():
    c_no_heading = RetrievedChunk(
        chunk_id="a",
        document_id="doc1",
        text="Clinic hours are Monday to Friday.",
        section_header="General",
    )
    c_with_heading = RetrievedChunk(
        chunk_id="b",
        document_id="doc1",
        text="Clinic hours are Monday to Friday.",
        section_header="Clinic Operating Hours",
    )

    ranked = AlgorithmicRRFReranker.rerank(
        query="clinic operating hours",
        candidate_chunks=[c_no_heading, c_with_heading],
        top_n=2,
        score_threshold=0.20,
    )
    assert ranked[0].chunk_id == "b"
    assert ranked[0].relevance_score > ranked[1].relevance_score


def test_default_threshold_filters_zero_overlap_noise():
    unrelated = RetrievedChunk(
        chunk_id="noise",
        document_id="doc1",
        text="Completely unrelated paragraph about gardening tools and soil.",
        section_header="Hobbies",
    )
    relevant = RetrievedChunk(
        chunk_id="hit",
        document_id="doc1",
        text="FastAPI gateway proxies authenticated requests to Qdrant retrieval.",
        section_header="Architecture",
    )

    ranked = AlgorithmicRRFReranker.rerank(
        query="Qdrant gateway authentication",
        candidate_chunks=[unrelated, relevant],
        top_n=5,
        score_threshold=0.20,
    )
    assert [c.chunk_id for c in ranked] == ["hit"]


def test_generic_doc_meta_words_do_not_inflate_negative_grounding_scores():
    meta_noise = RetrievedChunk(
        chunk_id="meta-noise",
        document_id="doc1",
        text="Personal AI OS audit document summary and file ingestion report retrieved_date 2026-12-18.",
        section_header="Personal Audit Documents",
    )
    ranked = AlgorithmicRRFReranker.rerank(
        query="What is my blood group and passport expiry date in my personal documents?",
        candidate_chunks=[meta_noise],
        top_n=5,
        score_threshold=0.25,
    )
    assert ranked == []


def test_scoped_broad_query_preserves_top_candidates_when_threshold_drops_all():
    candidates = [
        RetrievedChunk(
            chunk_id="c1",
            document_id="scoped-doc",
            text="FastAPI gateway exposes SSE endpoints for chat streaming and session persistence.",
            section_header="Gateway",
        ),
        RetrievedChunk(
            chunk_id="c2",
            document_id="scoped-doc",
            text="Qdrant hybrid search pairs BGE dense vectors with BM25 sparse hashing.",
            section_header="Retrieval",
        ),
        RetrievedChunk(
            chunk_id="c3",
            document_id="scoped-doc",
            text="HITL research drafts transition to INGESTING with SHA-256 snapshot locking.",
            section_header="Approval",
        ),
    ]

    ranked = AlgorithmicRRFReranker.rerank(
        query="what is in the uploaded documents summarize selected document",
        candidate_chunks=candidates,
        top_n=2,
        score_threshold=0.25,
        allow_threshold_fallback=True,
    )
    assert [c.chunk_id for c in ranked] == ["c1", "c2"]


def test_reranker_and_sparse_encoder_preserve_percentages():
    from app.services.sparse_encoder import fast_sparse_encoder

    # Short percentage tokens must produce non-empty sparse vectors
    sparse = fast_sparse_encoder.encode(["5% growth and 12.5% margin"])
    assert len(sparse[0]["indices"]) > 0

    candidates = [
        RetrievedChunk(
            chunk_id="wrong",
            document_id="doc1",
            text="Quarterly revenue growth reached 40% while gross margin stayed flat.",
            section_header="Results",
        ),
        RetrievedChunk(
            chunk_id="right",
            document_id="doc1",
            text="Quarterly revenue growth reached 5% while operating margin hit 12.5%.",
            section_header="Results",
        ),
    ]
    ranked = AlgorithmicRRFReranker.rerank(
        query="5% growth 12.5% margin",
        candidate_chunks=candidates,
        top_n=2,
        score_threshold=0.20,
    )
    assert ranked[0].chunk_id == "right"


def test_chunker_assigns_per_chunk_section_headers():
    from app.ingestion.chunker import HierarchicalChunker
    from app.ingestion.layout_parser import ParsedPage

    summary_block = "PROFESSIONAL SUMMARY"
    summary_body = "Applied AI Engineer. " * 25
    exp_block = "WORK EXPERIENCE"
    exp_body = "Capgemini A4 Analyst building RAG and LangGraph systems. " * 20

    blocks = [
        {"bbox": (0, 0, 100, 10), "text": summary_block, "is_header": True},
        {"bbox": (0, 20, 100, 200), "text": summary_body.strip(), "is_header": False},
        {"bbox": (0, 220, 100, 230), "text": exp_block, "is_header": True},
        {"bbox": (0, 240, 100, 420), "text": exp_body.strip(), "is_header": False},
    ]
    page_text = "\n\n".join(b["text"] for b in blocks)
    page = ParsedPage(
        page_number=1,
        text=page_text,
        blocks=blocks,
        has_images=False,
        has_tables=False,
    )

    chunker = HierarchicalChunker(chunk_size=700, chunk_overlap=50)
    chunks = chunker.chunk_document(
        document_id="cv-doc",
        filename="cv.pdf",
        file_hash="abc123",
        pages=[page],
    )
    headers = [c.metadata.section_header for c in chunks]
    assert "PROFESSIONAL SUMMARY" in headers
    assert "WORK EXPERIENCE" in headers


def test_scoped_query_returns_full_top_n_even_when_one_chunk_passes_threshold():
    summary_chunk = RetrievedChunk(
        chunk_id="summary",
        document_id="cv-doc",
        text="Applied AI Engineer with experience building LLM apps and RAG systems.",
        section_header="PROFESSIONAL SUMMARY",
    )
    exp_chunk = RetrievedChunk(
        chunk_id="experience",
        document_id="cv-doc",
        text="Capgemini A4 Analyst September 2024 to July 2026 building ChromaDB pipelines.",
        section_header="WORK EXPERIENCE",
    )
    ranked = AlgorithmicRRFReranker.rerank(
        query="explain about the work experience this guy has",
        candidate_chunks=[summary_chunk, exp_chunk],
        top_n=2,
        score_threshold=0.20,
        allow_threshold_fallback=True,
    )
    assert [c.chunk_id for c in ranked] == ["summary", "experience"] or set(
        c.chunk_id for c in ranked
    ) == {"summary", "experience"}


def test_qdrant_native_bm25_sparse_encoder_stemming_and_stopwords():
    from app.services.sparse_encoder import fast_sparse_encoder

    # Stopwords alone produce an empty sparse vector
    assert fast_sparse_encoder.encode(["the and for is of to in"]) == [{"indices": [], "values": []}]

    # Snowball stemming maps "working" and "worked" to the same BM25 index as "work"
    q_work = fast_sparse_encoder.encode_queries(["work"])[0]["indices"]
    q_working = fast_sparse_encoder.encode_queries(["working"])[0]["indices"]
    assert q_work == q_working

    # Short focused doc must assign a higher BM25 weight to "capgemini" than a long padded doc
    short_doc = "capgemini analyst"
    long_doc = "capgemini " + " ".join(f"filler{i}" for i in range(250))
    enc = fast_sparse_encoder.encode([short_doc, long_doc])
    cap_idx = fast_sparse_encoder.encode_queries(["capgemini"])[0]["indices"][0]

    short_score = dict(zip(enc[0]["indices"], enc[0]["values"]))[cap_idx]
    long_score = dict(zip(enc[1]["indices"], enc[1]["values"]))[cap_idx]
    assert short_score > long_score
