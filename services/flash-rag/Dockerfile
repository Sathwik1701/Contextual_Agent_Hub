# ==============================================================================
# Multi-stage production Dockerfile for Flash RAG Hybrid Search Microservice
# Memory-conscious for Render (512 MB–1 GB instances): pre-caches ONNX model,
# runs a single Uvicorn worker, binds dynamically to $PORT.
# ==============================================================================

FROM python:3.11-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed_cache

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --prefix=/install --no-cache-dir -r requirements.txt

# Pre-download & cache BAAI/bge-small-en-v1.5 ONNX weights + Qdrant/bm25 assets at build time
RUN PYTHONPATH=/install/lib/python3.11/site-packages \
    python -c "from fastembed import TextEmbedding, SparseTextEmbedding; TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir='/opt/fastembed_cache'); SparseTextEmbedding(model_name='Qdrant/bm25', cache_dir='/opt/fastembed_cache')"

FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed_cache \
    PORT=8001

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /install /usr/local
COPY --from=builder /opt/fastembed_cache /opt/fastembed_cache
COPY main.py ./
COPY app ./app

EXPOSE 8001

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8001} --workers 1 --timeout-keep-alive 65"]
