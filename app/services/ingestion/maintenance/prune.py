"""Archive corpus documents whose file is gone (deleted, renamed or moved).

Each document ingested from the local corpus stores its path under the corpus
root as its URI. After a run walks a folder, every active document whose URI is
under that folder but whose file was not seen is stale: its file was deleted,
renamed or moved (a renamed or moved file is ingested again under its new
path). Stale documents are archived through the normal deleted-source policy,
never hard-deleted, and a file that reappears is ingested again.

Documents without a URI, with a URL (``scheme://``) as URI, or outside the
walked folder are never touched.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from app.services.ingestion.persistence import UnitOfWork


@dataclass(frozen=True)
class StoredSource:
    """An active document as the prune step sees it."""

    logical_document_id: str
    uri: str
    title: str | None = None


class SourceIndex(Protocol):
    """What pruning needs from storage: list active sources, archive one."""

    async def active_sources(self) -> list[StoredSource]:
        """Active documents that have a URI (own session)."""
        ...

    async def deactivate_logical_document(self, session: object, logical_document_id: str) -> bool:
        """Archive every version of a logical document; True when rows changed."""
        ...


def uri_under(uri: str, prefix: str) -> bool:
    """Whether a corpus URI is the ``prefix`` file or lies in the ``prefix`` folder ('' = all)."""
    if "://" in uri:
        return False
    if not prefix:
        return True
    return uri == prefix or uri.startswith(prefix.rstrip("/") + "/")


def stale_sources(
    stored: Iterable[StoredSource], *, prefix: str, seen_uris: set[str]
) -> list[StoredSource]:
    """Sources under ``prefix`` whose URI was not seen in this run, sorted by URI."""
    return sorted(
        (s for s in stored if uri_under(s.uri, prefix) and s.uri not in seen_uris),
        key=lambda s: s.uri,
    )


async def prune_unseen(
    index: SourceIndex,
    transaction: UnitOfWork,
    *,
    prefix: str,
    seen_uris: set[str],
    apply: bool,
) -> list[StoredSource]:
    """Find stale sources under ``prefix`` and, when ``apply``, archive them; returns them."""
    stale = stale_sources(await index.active_sources(), prefix=prefix, seen_uris=seen_uris)
    if apply:
        for source in stale:
            async with transaction.transaction() as session:
                await index.deactivate_logical_document(session, source.logical_document_id)
    return stale
