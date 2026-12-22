import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient, models

from app.core.config import Settings
from app.db.reindex_sparse import reindex_sparse_vectors
from app.ingestion.validation import validate_file_size, validate_pdf_file
from app.services.sparse_encoder import FastBM25SparseEncoder
from main import app


BACKEND_ROOT = Path(__file__).resolve().parent.parent


def test_sparse_encoder_deterministic_across_processes():
    """Verify sparse indices are identical across distinct PYTHONHASHSEED processes."""
    sample = "ClinicFlow appointment cancellation policy 24 hours 25 dollars"
    code = (
        "import json; "
        "from app.services.sparse_encoder import FastBM25SparseEncoder; "
        f"print(json.dumps(FastBM25SparseEncoder().encode([{sample!r}])[0]))"
    )

    outputs = []
    for seed in ("111", "999999"):
        env = os.environ.copy()
        env["PYTHONHASHSEED"] = seed
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(BACKEND_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.append(json.loads(proc.stdout.strip()))

    assert outputs[0] == outputs[1]
    assert len(outputs[0]["indices"]) > 0
    assert FastBM25SparseEncoder().encode([""])[0] == {"indices": [], "values": []}


def test_embedding_configuration_settings():
    """Verify DENSE_EMBEDDING_MODEL and effective_dense_dim handle huggingface vs openai."""
    hf_settings = Settings(EMBEDDING_PROVIDER="huggingface", OPENAI_API_KEY="")
    assert hf_settings.DENSE_EMBEDDING_MODEL == "text-embedding-3-small"
    assert hf_settings.effective_dense_dim == 384

    openai_no_key = Settings(EMBEDDING_PROVIDER="openai", OPENAI_API_KEY="")
    assert openai_no_key.effective_dense_dim == 384

    openai_settings = Settings(EMBEDDING_PROVIDER="openai", OPENAI_API_KEY="sk-test-key")
    assert openai_settings.effective_dense_dim == 1536


def test_upload_size_validation_and_http_413(monkeypatch):
    """Verify oversized uploads are rejected with HTTP 413 before parsing."""
    ok, _ = validate_file_size(b"%PDF-1.4\nhello", max_bytes=1024)
    assert ok is True

    empty_ok, _ = validate_file_size(b"", max_bytes=1024)
    assert empty_ok is False

    oversized_ok, msg = validate_pdf_file(
        "big.pdf",
        "application/pdf",
        b"%PDF-1.4" + b"a" * 200,
        max_bytes=64,
    )
    assert oversized_ok is False
    assert "exceeds maximum" in msg

    from app.api import documents as docs_api
    from app.core import auth as auth_mod

    monkeypatch.setattr(docs_api.settings, "MAX_UPLOAD_SIZE_MB", 1)
    monkeypatch.setattr(auth_mod.settings, "INTERNAL_API_KEY", "stage1-test-token")
    client = TestClient(app)
    oversized_payload = b"%PDF-1.4\n" + (b"x" * (1024 * 1024 + 32))
    res = client.post(
        "/api/documents/upload",
        headers={"X-Service-Token": "stage1-test-token"},
        files={"file": ("oversized.pdf", oversized_payload, "application/pdf")},
    )
    assert res.status_code == 413
    assert "exceeds maximum" in res.json()["detail"]


def test_list_documents_pagination(monkeypatch):
    """Verify GET /api/documents paginates Qdrant scroll until next_offset is None."""
    page_1 = [
        SimpleNamespace(
            payload={
                "metadata": {
                    "document_id": "doc-1",
                    "filename": "alpha.pdf",
                    "file_hash": "hash1",
                    "page_number": 1,
                }
            }
        ),
        SimpleNamespace(
            payload={
                "metadata": {
                    "document_id": "doc-1",
                    "filename": "alpha.pdf",
                    "file_hash": "hash1",
                    "page_number": 2,
                }
            }
        ),
    ]
    page_2 = [
        SimpleNamespace(
            payload={
                "metadata": {
                    "document_id": "doc-2",
                    "filename": "beta.pdf",
                    "file_hash": "hash2",
                    "page_number": 4,
                }
            }
        ),
    ]

    scroll_calls = []

    class FakeQdrantClient:
        async def scroll(self, collection_name, limit, offset=None, with_payload=True, with_vectors=False):
            scroll_calls.append(offset)
            if offset is None:
                return page_1, "cursor-page-2"
            return page_2, None

    from app.api import documents as docs_api
    from app.core import auth as auth_mod

    async def fake_get_client():
        return FakeQdrantClient()

    monkeypatch.setattr(docs_api.QdrantManager, "get_client", fake_get_client)
    monkeypatch.setattr(auth_mod.settings, "INTERNAL_API_KEY", "stage1-list-token")

    client = TestClient(app)
    res = client.get("/api/documents", headers={"X-Service-Token": "stage1-list-token"})
    assert res.status_code == 200
    body = res.json()
    assert scroll_calls == [None, "cursor-page-2"]
    assert len(body) == 2
    by_id = {d["document_id"]: d for d in body}
    assert by_id["doc-1"]["total_chunks"] == 2
    assert by_id["doc-1"]["total_pages"] == 2
    assert by_id["doc-2"]["total_chunks"] == 1
    assert by_id["doc-2"]["total_pages"] == 4


def test_reindex_sparse_vectors_preserves_dense_and_payload(tmp_path):
    """Verify sparse re-indexing updates sparse vectors across points and preserves dense/payload."""

    async def _run():
        client = AsyncQdrantClient(path=str(tmp_path))
        try:
            col_name = "test_sparse_reindex"
            await client.create_collection(
                collection_name=col_name,
                vectors_config={"dense": models.VectorParams(size=4, distance=models.Distance.COSINE)},
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(index=models.SparseIndexParams(on_disk=False))
                },
            )

            sample_text = "Pediatric appointments with Dr. Rajiv Patel"
            await client.upsert(
                collection_name=col_name,
                points=[
                    models.PointStruct(
                        id="11111111-1111-1111-1111-111111111111",
                        vector={
                            "dense": [0.1, 0.2, 0.3, 0.4],
                            "sparse": models.SparseVector(indices=[99999], values=[0.1]),
                        },
                        payload={"text": sample_text, "metadata": {"document_id": "doc-x"}},
                    )
                ],
                wait=True,
            )

            updated = await reindex_sparse_vectors(client=client, collection_name=col_name, batch_size=1)
            assert updated == 1

            records, _ = await client.scroll(
                collection_name=col_name,
                limit=10,
                with_payload=True,
                with_vectors=True,
            )
            assert len(records) == 1
            point = records[0]
            expected_sparse = FastBM25SparseEncoder().encode([sample_text])[0]
            assert point.payload["text"] == sample_text
            assert point.payload["metadata"]["document_id"] == "doc-x"
            assert len(point.vector["dense"]) == 4
            assert point.vector["sparse"].indices == expected_sparse["indices"]
            assert point.vector["sparse"].values == expected_sparse["values"]
        finally:
            await client.close()

    asyncio.run(_run())


def test_sanitize_filename_strips_traversal_and_control_chars():
    from app.ingestion.validation import sanitize_filename, validate_pdf_file, validate_text_file

    assert sanitize_filename("../../etc/passwd.txt") == "passwd.txt"
    assert sanitize_filename("C:\\Users\\alice\\..\\notes\x00\n.md") == "notes.md"
    assert sanitize_filename("../../") == "document"
    assert sanitize_filename("   \x07  ") == "document"
    assert sanitize_filename(None) == "document"

    ok_txt, _ = validate_text_file("../sub\\doc.md", "text/markdown", b"# Hello\nValid markdown content.")
    assert ok_txt is True

    ok_pdf, _ = validate_pdf_file("..\\dir/report\x1b.pdf", "application/pdf", b"%PDF-1.4\n...")
    assert ok_pdf is True


def test_embedding_service_warmup_local_vs_openai(monkeypatch):
    from app.services import embedding as emb_mod

    svc = emb_mod.EmbeddingService()
    load_calls = {"n": 0}
    to_thread_calls = {"n": 0}

    class FakeTextEmbedding:
        def __init__(self, model_name, threads=4):
            load_calls["n"] += 1
            self.model_name = model_name
            self.threads = threads

    orig_to_thread = asyncio.to_thread

    async def spy_to_thread(func, /, *args, **kwargs):
        to_thread_calls["n"] += 1
        return await orig_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(emb_mod, "TextEmbedding", FakeTextEmbedding)
    monkeypatch.setattr(emb_mod.asyncio, "to_thread", spy_to_thread)

    # 1. OpenAI mode -> warmup is a no-op
    monkeypatch.setattr(emb_mod.settings, "EMBEDDING_PROVIDER", "openai")
    asyncio.run(svc.warmup())
    assert load_calls["n"] == 0
    assert to_thread_calls["n"] == 0

    # 2. Local huggingface mode -> warmup pre-loads local_dense_model via asyncio.to_thread
    monkeypatch.setattr(emb_mod.settings, "EMBEDDING_PROVIDER", "huggingface")
    asyncio.run(svc.warmup())
    assert load_calls["n"] == 1
    assert to_thread_calls["n"] == 1

    # 3. Sparse async encoding also offloads via asyncio.to_thread
    sparse = asyncio.run(svc.get_sparse_embeddings_async(["FastEmbed ONNX warmup verification"]))
    assert len(sparse) == 1
    assert to_thread_calls["n"] == 2


def test_pdf_parser_and_chunker_reject_multiline_directory_tree_headers():
    import pymupdf
    from app.ingestion.chunker import HierarchicalChunker, _sanitize_section_header
    from app.ingestion.layout_parser import ParsedPage, PDFLayoutParser

    doc = pymupdf.open()
    page = doc.new_page()
    tree_block = "text\nRAG/\n├── .env.example\n└── backend/\n    └── main.py"
    page.insert_text((72, 72), tree_block)
    page.insert_text((72, 220), "1.1 System Overview")
    page.insert_text((72, 260), "Personal AI OS uses Qdrant hybrid search for grounded document answers.")
    pdf_bytes = doc.tobytes()
    doc.close()

    parsed = PDFLayoutParser.parse_pdf(pdf_bytes)
    assert len(parsed) == 1
    headers = [b["text"] for b in parsed[0].blocks if b.get("is_header")]
    assert all("├──" not in h and "└──" not in h and "\n" not in h for h in headers)

    chunker = HierarchicalChunker(chunk_size=900, chunk_overlap=100)
    synthetic = ParsedPage(
        page_number=1,
        text="Personal AI OS uses Qdrant hybrid search for grounded document answers across sessions.",
        blocks=[
            {"bbox": (0, 0, 0, 0), "text": "A" * 120 + "\nSecond line", "is_header": True},
        ],
        has_images=False,
        has_tables=False,
    )
    chunks = chunker.chunk_document(
        document_id="doc-tree-check",
        filename="flashrag.pdf",
        file_hash="abc123",
        pages=[synthetic],
    )
    assert len(chunks) == 1
    assert chunks[0].metadata.section_header == "A" * 80
    assert _sanitize_section_header("line1\nline2") == "line1"
