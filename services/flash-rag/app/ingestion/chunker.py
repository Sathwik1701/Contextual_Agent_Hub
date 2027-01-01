from datetime import datetime, timezone
from typing import List, Optional
from langchain_text_splitters import RecursiveCharacterTextSplitter
from app.ingestion.layout_parser import ParsedPage
from app.models.document import ChunkMetadata, ChunkPayload, DocumentCategory

def _sanitize_section_header(raw_header: Optional[str], max_len: int = 80) -> Optional[str]:
    """Normalizes section header metadata to a single compact line capped at max_len chars."""
    if not raw_header:
        return None
    for raw_line in str(raw_header).splitlines():
        clean_line = " ".join(raw_line.split()).strip()
        if clean_line:
            return clean_line[:max_len].rstrip()
    return None


class HierarchicalChunker:
    """
    Optimized structure-aware hierarchical chunking engine.
    Targets 1200 character windows (~250-300 tokens) with 10% overlap to produce
    optimal density and maintain sub-5s vectorization speed across 100-150 pages.
    """

    def __init__(
        self,
        chunk_size: int = 1200,
        chunk_overlap: int = 120
    ):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            separators=["\n\n", "\n", ". ", " ", ""]
        )

    def chunk_document(
        self,
        document_id: str,
        filename: str,
        file_hash: str,
        pages: List[ParsedPage],
        knowledge_scope: str = "personal",
        category: DocumentCategory = DocumentCategory.GENERAL,
        version: int = 1,
        is_active: bool = True,
        created_at: Optional[str] = None,
        updated_at: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
    ) -> List[ChunkPayload]:
        chunks: List[ChunkPayload] = []
        global_chunk_idx = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        effective_created_at = created_at or now_iso
        effective_updated_at = updated_at or now_iso
        effective_sources = list(source_urls or [])

        for page in pages:
            page_text = page.text.strip()
            if not page_text:
                continue

            header_positions: List[tuple[int, str]] = []
            cursor = 0
            for block in page.blocks:
                block_text = (block.get("text") or "").strip()
                if not block_text:
                    continue
                if block.get("is_header"):
                    clean_hdr = _sanitize_section_header(block_text)
                    if clean_hdr:
                        header_positions.append((cursor, clean_hdr))
                cursor += len(block_text) + 2  # matches "\n\n" join in PDFLayoutParser

            raw_splits = self.text_splitter.split_text(page_text)
            search_from = 0

            for split_text in raw_splits:
                clean_text = split_text.strip()
                if len(clean_text) < 15:
                    continue

                # Find nearest header at or before this chunk (fall back to last seen if overlap rewinds)
                split_pos = page_text.find(clean_text[:80], search_from)
                if split_pos == -1:
                    split_pos = page_text.find(clean_text[:80])
                if split_pos != -1:
                    search_from = max(search_from, split_pos + 1)

                current_section_header: Optional[str] = None
                if header_positions and split_pos != -1:
                    for hdr_pos, hdr_text in header_positions:
                        if hdr_pos <= split_pos:
                            current_section_header = hdr_text
                        else:
                            break
                elif header_positions:
                    current_section_header = header_positions[0][1]

                # Also check if a header starts directly inside this chunk when none preceded it
                if not current_section_header and header_positions:
                    current_section_header = header_positions[0][1]

                metadata = ChunkMetadata(
                    document_id=document_id,
                    filename=filename,
                    file_hash=file_hash,
                    page_number=page.page_number,
                    chunk_index=global_chunk_idx,
                    section_header=current_section_header,
                    has_table=page.has_tables,
                    has_image=page.has_images,
                    knowledge_scope=knowledge_scope,
                    category=category,
                    version=version,
                    is_active=is_active,
                    created_at=effective_created_at,
                    updated_at=effective_updated_at,
                    source_urls=effective_sources,
                    extra={"char_count": len(clean_text)}
                )

                chunks.append(
                    ChunkPayload(
                        text=clean_text,
                        metadata=metadata
                    )
                )
                global_chunk_idx += 1

        return chunks
