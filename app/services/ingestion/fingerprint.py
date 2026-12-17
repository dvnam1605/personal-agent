"""Pure fingerprint computation for ingestion idempotency.

A fingerprint hashes everything that shapes what a document becomes in the
index: its bytes (checksum), the parser, chunker, profile and relation
extractor versions, the chunk budgets, the document-header switch, whether LLM
enrichment ran, and the embedding model, revision, size and max length. File
system metadata (modification time, size) is left out on purpose: the checksum
already decides whether the bytes changed, and a touch or a copy must not
re-run every LLM call.

Only the current version (``fp_v3``) is matched. Older fingerprints do not
cover the enrichment, header or embedding-window inputs, so they cannot prove a
document is unchanged; such a document is re-ingested once and gets ``fp_v3``.
"""

from __future__ import annotations

import hashlib
import json

from app.domain.models.ingestion.documents import DocumentFingerprint, FingerprintInputs

FINGERPRINT_VERSION = "fp_v3"


def _digest(payload: dict[str, object]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _payload(inputs: FingerprintInputs) -> dict[str, object]:
    return {
        "version": FINGERPRINT_VERSION,
        **inputs.model_dump(exclude={"modified_at", "size_bytes"}),
    }


def compute_fingerprint(inputs: FingerprintInputs) -> DocumentFingerprint:
    """Hash the canonical JSON of every identity-relevant input.

    Pure function: same inputs always yield the same 64-hex fingerprint; any
    input change (including a component version bump) yields a new one.
    """
    return DocumentFingerprint(fingerprint=_digest(_payload(inputs)), inputs=inputs)


def fingerprint_matches_stored(stored: str | None, inputs: FingerprintInputs) -> bool:
    """Whether a stored fingerprint proves the source is unchanged.

    Rows without a fingerprint, or with one from an older version, never match;
    the caller treats them as MODIFIED so they re-ingest as a new version.
    """
    return bool(stored) and stored == compute_fingerprint(inputs).fingerprint
