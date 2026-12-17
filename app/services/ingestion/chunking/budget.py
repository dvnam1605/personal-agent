"""Upper bound on the tokens of one embedding input, to check against the model window.

An embedding input is a child's text behind a ``Section: …`` prefix and, when
``CHUNKING__DOCUMENT_HEADER`` is on, a one-line document header. Anything past
``EMBEDDING__MAX_LENGTH`` is silently truncated by the tokenizer, so the bound
below must stay within it; a unit test and the ingestion CLI both check that.
The bound is in real tokens: the project's estimator plus headroom.
"""

from __future__ import annotations

import math

from app.core.config import ChunkingSettings
from app.services.ingestion.chunking.document_header import MAX_HEADER_CHARS

# The estimator lands within ~3% of the real tokenizer on the corpus; 25% covers unseen layouts.
ESTIMATOR_HEADROOM = 1.25
# The longest heading prefix measured on the corpus is 110 real tokens.
SECTION_PREFIX_ALLOWANCE = 192
# A 300-character header measures ~77 tokens on real profiles and ~150 on degenerate text.
DOCUMENT_HEADER_ALLOWANCE = MAX_HEADER_CHARS // 2
SPECIAL_TOKENS = 2


def embedding_input_budget(chunking: ChunkingSettings) -> int:
    """Largest number of real tokens one child's embedding input may need."""
    header = DOCUMENT_HEADER_ALLOWANCE if chunking.document_header else 0
    child = math.ceil(chunking.child_hard_max_tokens * ESTIMATOR_HEADROOM)
    return child + SECTION_PREFIX_ALLOWANCE + header + SPECIAL_TOKENS
