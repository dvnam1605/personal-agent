"""Export the ingested corpus as a navigation tree: documents, then their sections.

A section is a PARENT chunk (``hierarchy_level = 0``) with its heading path; it is
what retrieval hands to answer generation, so it is the leaf the navigator must
reach. Every node carries the description the judge reads (``describe.py``) and
sections also keep their full text, which the evaluation question writers need.

The output holds the user's document text: keep it under ``data/`` (gitignored).
It reads the database through the backend settings, so run it inside the backend
container and redirect stdout on the host:

    wsl -e docker exec -i assistant_backend python - < \\
        scripts/training/decision_judge/export_tree.py > data/eval/decision_judge/tree.json
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections import defaultdict
from typing import Any

from sqlalchemy import text

from app.infrastructure.db.session import get_session_factory
from app.services.retrieval.search.decision.describe import (
    document_description,
    section_description,
)

DOCUMENTS_SQL = """
SELECT d.id, d.title, d.user_id, p.title AS profile_title, p.subject, p.doc_category,
       p.doc_number, p.doc_date
FROM documents d LEFT JOIN document_profiles p ON p.document_id = d.id
WHERE d.is_active
ORDER BY d.title
"""

SECTIONS_SQL = """
SELECT c.id, c.document_id, c.chunk_index, c.heading_path, c.content_raw
FROM document_chunks c JOIN documents d ON d.id = c.document_id
WHERE d.is_active AND c.hierarchy_level = 0
ORDER BY c.document_id, c.chunk_index
"""


def _heading_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = json.loads(value)
    return [str(h) for h in value or []]


def _deepest_headings(sections: list[dict[str, Any]]) -> list[str]:
    """The most specific heading of each section, in document order."""
    return [s["heading_path"][-1] for s in sections if s["heading_path"]]


async def export_tree() -> dict[str, Any]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        documents = (await session.execute(text(DOCUMENTS_SQL))).mappings().all()
        rows = (await session.execute(text(SECTIONS_SQL))).mappings().all()

    titles = {str(d["id"]): (d["profile_title"] or d["title"]) for d in documents}
    by_document: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        document_id = str(row["document_id"])
        path = _heading_list(row["heading_path"])
        by_document[document_id].append(
            {
                "id": str(row["id"]),
                "chunk_index": row["chunk_index"],
                "heading_path": path,
                "description": section_description(
                    path, row["content_raw"] or "", document_title=titles[document_id]
                ),
                "text": row["content_raw"] or "",
            }
        )

    out: list[dict[str, Any]] = []
    for doc in documents:
        document_id = str(doc["id"])
        sections = by_document.get(document_id, [])
        if not sections:
            continue
        out.append(
            {
                "id": document_id,
                "title": doc["title"],
                "user_id": str(doc["user_id"]) if doc["user_id"] else None,
                "description": document_description(
                    titles[document_id],
                    doc_number=doc["doc_number"],
                    doc_category=doc["doc_category"],
                    doc_date=str(doc["doc_date"]) if doc["doc_date"] else None,
                    subject=doc["subject"],
                    headings=_deepest_headings(sections),
                ),
                "sections": sections,
            }
        )
    return {"documents": out}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    json.dump(asyncio.run(export_tree()), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
