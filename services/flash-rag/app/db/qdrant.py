import logging
from typing import List, Optional, Literal
from qdrant_client import AsyncQdrantClient, models
from app.core.config import settings

logger = logging.getLogger(__name__)


class QdrantManager:
    _client: Optional[AsyncQdrantClient] = None

    @classmethod
    async def get_client(cls) -> AsyncQdrantClient:
        if cls._client is None:
            qdrant_url = (settings.QDRANT_URL or "").strip()
            qdrant_api_key = (settings.QDRANT_API_KEY or "").strip() or None
            qdrant_timeout = float(getattr(settings, "QDRANT_TIMEOUT", 15.0))

            if qdrant_url:
                if "cloud.qdrant.io" in qdrant_url.lower() and not qdrant_api_key:
                    raise RuntimeError(
                        "QDRANT_API_KEY is required when connecting to Qdrant Cloud."
                    )
                try:
                    candidate_client = AsyncQdrantClient(
                        url=qdrant_url,
                        api_key=qdrant_api_key,
                        timeout=qdrant_timeout,
                    )
                    await candidate_client.get_collections()
                    cls._client = candidate_client
                    logger.info(
                        "Connected to Qdrant at %s (timeout=%.1fs)",
                        qdrant_url,
                        qdrant_timeout,
                    )
                except Exception as e:
                    logger.error(
                        "Failed to connect to Qdrant at %s: %s",
                        qdrant_url,
                        e,
                    )
                    raise RuntimeError(
                        f"Could not connect to configured Qdrant endpoint '{qdrant_url}': {e}"
                    ) from e
            else:
                logger.info(
                    "QDRANT_URL not set; using embedded local Qdrant storage at '%s'.",
                    settings.QDRANT_LOCAL_PATH,
                )
                cls._client = AsyncQdrantClient(path=settings.QDRANT_LOCAL_PATH)
        return cls._client

    @classmethod
    async def ensure_payload_indexes(cls, client: AsyncQdrantClient, collection_name: str) -> None:
        """Creates payload indexes idempotently for document, scope, category, and version filtering."""
        index_specs = [
            ("metadata.document_id", models.PayloadSchemaType.KEYWORD),
            ("metadata.file_hash", models.PayloadSchemaType.KEYWORD),
            ("metadata.knowledge_scope", models.PayloadSchemaType.KEYWORD),
            ("metadata.category", models.PayloadSchemaType.KEYWORD),
            ("metadata.is_active", models.PayloadSchemaType.BOOL),
            ("metadata.version", models.PayloadSchemaType.INTEGER),
        ]
        for field_name, field_schema in index_specs:
            try:
                await client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field_name,
                    field_schema=field_schema,
                )
            except Exception as idx_err:
                logger.debug("Payload index '%s' note: %s", field_name, idx_err)

    @classmethod
    async def init_collection(cls):
        """Initializes the collection with dense (HNSW) and sparse (BM25) vector indices."""
        client = await cls.get_client()
        collection_name = settings.QDRANT_COLLECTION_NAME

        collections_res = await client.get_collections()
        existing_names = [col.name for col in collections_res.collections]

        if collection_name not in existing_names:
            logger.info("Creating Qdrant collection: %s", collection_name)
            await client.create_collection(
                collection_name=collection_name,
                vectors_config={
                    "dense": models.VectorParams(
                        size=settings.effective_dense_dim,
                        distance=models.Distance.COSINE,
                    )
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(
                        index=models.SparseIndexParams(on_disk=False),
                        modifier=models.Modifier.IDF,
                    )
                },
            )
            await cls.ensure_payload_indexes(client, collection_name)
            logger.info("Collection %s created successfully with hybrid indices.", collection_name)
        else:
            await cls.ensure_payload_indexes(client, collection_name)
            logger.info("Collection %s already exists.", collection_name)

    @classmethod
    async def check_hash_exists(
        cls,
        file_hash: str,
        knowledge_scope: Optional[str] = None,
    ) -> Optional[str]:
        """Checks if an active document with the given hash is already indexed. Returns document_id if found."""
        client = await cls.get_client()
        must_conditions = [
            models.FieldCondition(
                key="metadata.file_hash",
                match=models.MatchValue(value=file_hash),
            )
        ]
        if knowledge_scope:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.knowledge_scope",
                    match=models.MatchValue(value=knowledge_scope),
                )
            )

        result, _ = await client.scroll(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            scroll_filter=models.Filter(
                must=must_conditions,
                must_not=[
                    models.FieldCondition(
                        key="metadata.is_active",
                        match=models.MatchValue(value=False),
                    )
                ],
            ),
            limit=1,
            with_payload=True,
            with_vectors=False,
        )
        if result:
            payload = result[0].payload or {}
            return payload.get("metadata", {}).get("document_id")
        return None

    @classmethod
    async def get_document_points(
        cls,
        document_id: str,
        knowledge_scope: Optional[str] = None,
        active_only: bool = True,
    ) -> List[models.Record]:
        """Fetches all points belonging to a document_id via paginated scroll."""
        client = await cls.get_client()
        must_conditions = [
            models.FieldCondition(
                key="metadata.document_id",
                match=models.MatchValue(value=document_id),
            )
        ]
        if knowledge_scope:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.knowledge_scope",
                    match=models.MatchValue(value=knowledge_scope),
                )
            )

        must_not = (
            [
                models.FieldCondition(
                    key="metadata.is_active",
                    match=models.MatchValue(value=False),
                )
            ]
            if active_only
            else None
        )

        scroll_filter = models.Filter(must=must_conditions, must_not=must_not)
        all_records: List[models.Record] = []
        next_offset = None

        while True:
            records, next_offset = await client.scroll(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                scroll_filter=scroll_filter,
                limit=500,
                offset=next_offset,
                with_payload=True,
                with_vectors=False,
            )
            all_records.extend(records)
            if next_offset is None:
                break

        all_records.sort(
            key=lambda r: (
                int(((r.payload or {}).get("metadata") or {}).get("page_number", 1)),
                int(((r.payload or {}).get("metadata") or {}).get("chunk_index", 0)),
            )
        )
        return all_records

    @classmethod
    def _version_filter(
        cls,
        document_id: str,
        version: Optional[int] = None,
        op: Literal["eq", "lte"] = "eq",
        is_active: Optional[bool] = None,
        knowledge_scope: Optional[str] = None,
    ) -> models.Filter:
        must_conditions: List[models.Condition] = [
            models.FieldCondition(
                key="metadata.document_id",
                match=models.MatchValue(value=document_id),
            )
        ]
        if knowledge_scope:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.knowledge_scope",
                    match=models.MatchValue(value=knowledge_scope),
                )
            )
        if version is not None:
            if op == "eq":
                must_conditions.append(
                    models.FieldCondition(
                        key="metadata.version",
                        match=models.MatchValue(value=version),
                    )
                )
            elif op == "lte":
                must_conditions.append(
                    models.FieldCondition(
                        key="metadata.version",
                        range=models.Range(lte=version),
                    )
                )
        if is_active is not None:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.is_active",
                    match=models.MatchValue(value=is_active),
                )
            )
        return models.Filter(must=must_conditions)

    @classmethod
    async def set_document_version_active(
        cls,
        document_id: str,
        version: int,
        is_active: bool,
        op: Literal["eq", "lte"] = "eq",
    ) -> None:
        """Toggles metadata.is_active for a specific document version (or <= version)."""
        client = await cls.get_client()
        flt = cls._version_filter(document_id=document_id, version=version, op=op)
        await client.set_payload(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            payload={"is_active": is_active},
            key="metadata",
            points=models.FilterSelector(filter=flt),
            wait=True,
        )

    @classmethod
    async def count_document_version_points(
        cls,
        document_id: str,
        version: int,
        is_active: Optional[bool] = None,
    ) -> int:
        client = await cls.get_client()
        flt = cls._version_filter(document_id=document_id, version=version, op="eq", is_active=is_active)
        res = await client.count(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            count_filter=flt,
            exact=True,
        )
        return int(res.count)

    @classmethod
    async def delete_document_points(
        cls,
        document_id: str,
        version: Optional[int] = None,
        op: Literal["eq", "lte"] = "eq",
        knowledge_scope: Optional[str] = None,
    ) -> int:
        """Deletes points matching document_id (and optional version/scope filter). Returns count before delete."""
        client = await cls.get_client()
        flt = cls._version_filter(
            document_id=document_id,
            version=version,
            op=op,
            knowledge_scope=knowledge_scope,
        )
        count_res = await client.count(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            count_filter=flt,
            exact=True,
        )
        if count_res.count > 0:
            await client.delete(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                points_selector=models.FilterSelector(filter=flt),
                wait=True,
            )
        return int(count_res.count)

    @classmethod
    async def close(cls):
        if cls._client is not None:
            await cls._client.close()
            cls._client = None
