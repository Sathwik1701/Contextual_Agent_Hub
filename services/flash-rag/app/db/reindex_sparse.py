import asyncio
import logging
from typing import Optional
from qdrant_client import AsyncQdrantClient, models
from app.core.config import settings
from app.db.qdrant import QdrantManager
from app.services.sparse_encoder import fast_sparse_encoder

logger = logging.getLogger(__name__)


async def reindex_sparse_vectors(
    client: Optional[AsyncQdrantClient] = None,
    collection_name: Optional[str] = None,
    batch_size: int = 256,
) -> int:
    """
    Recomputes deterministic sparse BM25 vectors from each point's payload text
    and updates only the 'sparse' named vector in Qdrant, preserving dense vectors and payloads.
    Returns the total number of points updated.
    """
    active_client = client or await QdrantManager.get_client()
    target_collection = collection_name or settings.QDRANT_COLLECTION_NAME

    collections_res = await active_client.get_collections()
    existing_names = [col.name for col in collections_res.collections]
    if target_collection not in existing_names:
        logger.warning("Collection '%s' does not exist; skipping sparse re-index.", target_collection)
        return 0

    updated_count = 0
    next_offset = None

    while True:
        records, next_offset = await active_client.scroll(
            collection_name=target_collection,
            limit=batch_size,
            offset=next_offset,
            with_payload=True,
            with_vectors=False,
        )

        if not records:
            break

        texts = [str((record.payload or {}).get("text", "")) for record in records]
        sparse_vecs = fast_sparse_encoder.encode(texts)

        point_updates = []
        for record, sparse_dict in zip(records, sparse_vecs):
            point_updates.append(
                models.PointVectors(
                    id=record.id,
                    vector={
                        "sparse": models.SparseVector(
                            indices=sparse_dict["indices"],
                            values=sparse_dict["values"],
                        )
                    },
                )
            )

        if point_updates:
            await active_client.update_vectors(
                collection_name=target_collection,
                points=point_updates,
                wait=True,
            )
            updated_count += len(point_updates)

        if next_offset is None:
            break

    logger.info("Re-indexed deterministic sparse vectors for %d points in '%s'.", updated_count, target_collection)
    return updated_count


async def _main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        total = await reindex_sparse_vectors()
        print(f"Sparse re-indexing complete. Updated points: {total}")
    finally:
        await QdrantManager.close()


if __name__ == "__main__":
    asyncio.run(_main())
