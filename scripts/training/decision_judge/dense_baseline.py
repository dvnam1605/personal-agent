"""Rank sections for every evaluation query with the production first stage.

Runs dense and hybrid (dense + sparse, RRF) retrieval over CHILD chunks, then
maps chunks to their PARENT sections in rank order, which is the list the
navigator is compared against and later merged with. Reads the queries as JSON
on stdin and writes ``{query_id: {"dense": [...], "hybrid": [...]}}`` (section
ids, best first) on stdout, so it runs inside the backend container:

    cat data/eval/decision_judge/queries.json | wsl -e docker exec -i assistant_backend \\
        sh -c "cat > /tmp/q.json && python - /tmp/q.json" < scripts/training/decision_judge/dense_baseline.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from typing import Any

from app.domain.models.retrieval import RetrievalQuery, RetrievedChunk
from app.services.retrieval.factory import get_shared_embedding_service
from app.services.retrieval.provider import SqlAlchemyRowProvider
from app.services.retrieval.search.dense import DenseRetrievalService
from app.services.retrieval.search.hybrid import HybridRetrievalService
from app.services.retrieval.search.sparse import SparseRetrievalService

TOP_K = 100


def parent_ranking(chunks: Sequence[RetrievedChunk]) -> list[str]:
    """Section ids in the order their first child appears."""
    return list(dict.fromkeys(c.parent_id or c.chunk_id for c in chunks))


async def rank_all(queries: list[dict[str, Any]]) -> dict[str, dict[str, list[str]]]:
    provider = SqlAlchemyRowProvider()
    dense = DenseRetrievalService(get_shared_embedding_service(), provider=provider)
    hybrid = HybridRetrievalService(dense, SparseRetrievalService(provider=provider))
    out: dict[str, dict[str, list[str]]] = {}
    for item in queries:
        query = RetrievalQuery(
            original_query=item["query"],
            search_query=item["query"],
            top_k_dense=TOP_K,
            top_k_sparse=TOP_K,
            limit=TOP_K,
        )
        out[item["id"]] = {
            "dense": parent_ranking(await dense.retrieve(query)),
            "hybrid": parent_ranking(await hybrid.retrieve(query)),
        }
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    with open(sys.argv[1], encoding="utf-8") as fh:
        queries = json.load(fh)
    json.dump(asyncio.run(rank_all(queries)), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
