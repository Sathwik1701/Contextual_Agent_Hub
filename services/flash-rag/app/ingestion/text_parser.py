import re
from typing import List, Dict, Any
from app.ingestion.layout_parser import ParsedPage, TABLE_PATTERN

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


class TextLayoutParser:
    """
    Lightweight layout-aware parser for plain text (.txt) and Markdown (.md) files.
    Preserves Markdown section headings as section_header metadata and detects pipe tables.
    """

    @staticmethod
    def parse_text(text_content: str) -> List[ParsedPage]:
        normalized = text_content.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            return []

        lines = normalized.split("\n")
        sections: List[Dict[str, Any]] = []
        current_header: str | None = None
        current_lines: List[str] = []

        for line in lines:
            match = HEADING_RE.match(line)
            if match:
                if current_lines or current_header is not None:
                    body = "\n".join(current_lines).strip()
                    if body or current_header:
                        sections.append({"header": current_header, "body": body})
                current_header = match.group(2).strip()
                current_lines = [line]
            else:
                current_lines.append(line)

        if current_lines or current_header is not None:
            body = "\n".join(current_lines).strip()
            if body or current_header:
                sections.append({"header": current_header, "body": body})

        if not sections:
            sections = [{"header": None, "body": normalized}]

        parsed_pages: List[ParsedPage] = []
        for idx, section in enumerate(sections, start=1):
            body_text = section["body"].strip()
            if not body_text:
                continue

            blocks: List[Dict[str, Any]] = []
            if section["header"]:
                blocks.append({
                    "bbox": (0, 0, 0, 0),
                    "text": section["header"],
                    "is_header": True,
                })
            blocks.append({
                "bbox": (0, 0, 0, 0),
                "text": body_text,
                "is_header": False,
            })

            has_tables = bool(TABLE_PATTERN.search(body_text))
            parsed_pages.append(
                ParsedPage(
                    page_number=idx,
                    text=body_text,
                    blocks=blocks,
                    has_images=False,
                    has_tables=has_tables,
                )
            )

        return parsed_pages
