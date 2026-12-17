"""Document pipeline settings: embedding, reranking, parsing, profiling and chunking."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class EmbeddingSettings(BaseModel):
    """Embedding model, its pinned Hub revision and how it is loaded."""

    model: str = Field(
        default="AITeamVN/Vietnamese_Embedding",
        description="Embedding model name (local snapshot by default, ADR 0012)",
    )
    revision: str = Field(
        default="dea33aa1ab339f38d66ae0a40e6c40e0a9249568",
        description="Hub commit the model is pinned to, so a changed upstream repo is never pulled",
    )
    dimensions: int = Field(default=1024, description="Embedding vector dimensions")
    batch_size: int = Field(default=64, description="Embedding generation batch size")
    max_length: int = Field(
        default=2048,
        ge=128,
        le=8192,
        description=(
            "Tokenizer truncation length for embedding inputs (the XLM-R model takes 8192). "
            "Must cover the longest child: hard max + 'Section:' prefix + document header; "
            "the longest real input measured on the corpus is ~0.9k tokens. Changing it "
            "changes the vectors of long chunks, so re-ingest after a change."
        ),
    )
    local_path: str | None = Field(
        default=None,
        description=(
            "Optional local HuggingFace snapshot directory; when set, the offline "
            "model at this path is used instead of a hosted provider."
        ),
    )
    device: str | None = Field(
        default=None,
        description=(
            "Torch device for local embedding inference: 'cuda', 'cpu', or null "
            "to auto-select (cuda when available)."
        ),
    )


class RerankerSettings(BaseModel):
    """Cross-encoder reranker model, its pinned Hub revision and how it is loaded."""

    model: str = Field(
        default="namdp-ptit/ViRanker",
        description="Cross-encoder reranker model (local snapshot by default, ADR 0012)",
    )
    revision: str = Field(
        default="922bd0d698b12e02f37717051374f40a5297e6a9",
        description="Hub commit the model is pinned to, so a changed upstream repo is never pulled",
    )
    top_k: int = Field(default=5, description="Number of reranked candidates to return")
    threshold: float = Field(default=0.3, description="Minimum relevance score threshold")
    local_path: str | None = Field(
        default=None,
        description=(
            "Optional local HuggingFace snapshot directory; when set, the offline "
            "reranker at this path is used instead of downloading from the hub."
        ),
    )
    allow_network_download: bool = Field(
        default=False,
        description=(
            "Air-gapped safety: when False (default), the reranker never contacts the HuggingFace "
            "hub at runtime if the local snapshot is missing, failing loud instead of hanging."
        ),
    )


class RetrievalSettings(BaseModel):
    """Knowledge-route retrieval switches that trade answer latency against recall."""

    llm_query_rewrite: bool = Field(
        default=True,
        description=(
            "Let an LLM rewrite a question in which the rules found no exact phrase "
            "(name, number, year) before it is embedded. Costs one LLM call ahead of "
            "the search; turn off only after re-running the evaluation set."
        ),
    )
    dense_min_score: float = Field(
        default=0.30,
        ge=0.0,
        le=1.0,
        description=(
            "Sufficiency floor on the cosine score of the best dense candidate when the "
            "knowledge route ranks by dense similarity alone: below it the documents are "
            "treated as having nothing on the question (refusal, then the web fallback). "
            "Measured on this corpus: answerable questions scored 0.32-0.64, unrelated "
            "ones 0.26-0.46, so the floor only removes the clearly unrelated; 0 turns it off."
        ),
    )
    knowledge_reranker: Literal["none", "viranker"] = Field(
        default="none",
        description=(
            "Reranker of the knowledge route when the decision judge is off: 'none' keeps "
            "the dense order (the measured default), 'viranker' reorders the dense "
            "candidates with the local cross-encoder in tens of milliseconds. Switch only "
            "after scoring both on the evaluation set (scripts/benchmarks)."
        ),
    )


class DecisionJudgeSettings(BaseModel):
    """Decision-judge reranking (DecisionRAG): a fine-tuned LLM served behind an OpenAI API.

    Off by default: the judge needs its own vLLM server (``vllm serve <merged model>
    --served-model-name decision-judge --enable-prefix-caching --max-logprobs 20``).
    When on, the knowledge route takes the first stage ``first_stage`` deep and lets
    the judge reorder the top ``rerank_depth`` candidates.
    """

    enabled: bool = Field(default=False, description="Rerank RAG candidates with the judge")
    base_url: str = Field(
        default="http://localhost:8001/v1", description="OpenAI-compatible endpoint of the judge"
    )
    model: str = Field(default="decision-judge", description="Served model name")
    api_key: str = Field(
        default="", repr=False, description="Bearer token, if the server needs one"
    )
    temperature: float = Field(
        default=1.0, gt=0.0, description="Calibration temperature from the training metrics.json"
    )
    group_size: int = Field(
        default=8, ge=1, le=50, description="Candidates per shared state (the training regime)"
    )
    rerank_depth: int = Field(default=40, ge=1, le=100, description="First-stage candidates judged")
    first_stage: Literal["hybrid", "dense"] = Field(
        default="dense",
        description="Candidate generator in front of the judge (dense measured best on the corpus)",
    )
    timeout_seconds: float = Field(default=10.0, gt=0.0, description="Per-request timeout")
    max_concurrency: int = Field(default=16, ge=1, description="Concurrent judge requests")
    deadline_seconds: float | None = Field(
        default=None,
        gt=0.0,
        description="Limit for judging one question; unset means twice ``timeout_seconds``",
    )
    breaker_failures: int = Field(
        default=2, ge=1, description="Failed reranks in a row before the judge is skipped"
    )
    breaker_cooldown_seconds: float = Field(
        default=60.0, ge=0.0, description="How long a failing judge is skipped before a retry"
    )
    min_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description=(
            "Drop judged candidates whose P(relevant) is below this; 0 keeps all. "
            "Calibrate on the evaluation set before raising it."
        ),
    )


class ParsingSettings(BaseModel):
    """Parse-quality gating and OCR fallback policy."""

    ocr_fallback_enabled: bool = Field(
        default=False,
        description=(
            "Runtime V1 default OFF: scanned PDFs get typed NEEDS_OCR and are "
            "queued for the offline OCR path instead of inline OCR."
        ),
    )
    min_useful_text_length: int = Field(
        default=64,
        description="Minimum extracted text length considered useful",
    )
    large_source_bytes: int = Field(
        default=200_000,
        description="Sources at or above this size with no useful text need OCR",
    )
    garbage_char_ratio: float = Field(
        default=0.25,
        description="Ratio of replacement/non-printable chars that marks a parse corrupt",
    )
    pdf_engine: str = Field(
        default="auto",
        pattern="^(auto|docling|pymupdf)$",
        description=(
            "PDF parser: 'docling' always; 'pymupdf' for every text-layer PDF; 'auto' "
            "PyMuPDF for long text-layer PDFs (Docling needs GBs of RAM on books), "
            "Docling otherwise. Scanned PDFs always go to Docling (NEEDS_OCR)."
        ),
    )
    pymupdf_min_pages: int = Field(
        default=20,
        ge=1,
        description="In 'auto' mode, text-layer PDFs with at least this many pages use PyMuPDF",
    )


class ProfilingSettings(BaseModel):
    """Document category + metadata profiling at ingest (rules first, LLM if unsure)."""

    llm_enabled: bool = Field(
        default=True,
        description="Allow one LLM extraction call when rule confidence is low",
    )
    llm_threshold: float = Field(
        default=0.6,
        description="Category confidence below which the LLM fallback runs",
    )
    llm_timeout_seconds: float = Field(
        default=30.0,
        description="Wall-clock cap for the profiling LLM call",
    )


class ChunkingSettings(BaseModel):
    """Parent/child chunk budgets and merging policy."""

    parent_target_tokens: int = Field(
        default=1600,
        ge=1,
        description="Target size for PARENT chunks (benchmark start ~1200-2000)",
    )
    parent_hard_max_tokens: int = Field(
        default=2400,
        ge=1,
        description="Hard maximum for PARENT chunks before the split ladder kicks in",
    )
    child_target_tokens: int = Field(
        default=500,
        ge=1,
        description="Target size for CHILD chunks (benchmark start ~350-650)",
    )
    child_hard_max_tokens: int = Field(
        default=800,
        ge=1,
        description="Hard maximum for CHILD chunks; never exceeded by construction",
    )
    merge_small_nodes_below_tokens: int = Field(
        default=40,
        ge=0,
        description="Adjacent tiny paragraphs/lists may merge within one parent",
    )
    document_header: bool = Field(
        default=False,
        description=(
            "Prefix each child's embedding text with the document's profiled identity "
            "(type, number, issuer, date, subject), so a chunk that never names its "
            "document still matches questions about it. Changes the vectors: re-ingest "
            "the corpus with --force after switching, and compare on the evaluation set."
        ),
    )

    @model_validator(mode="after")
    def validate_hard_bounds(self) -> "ChunkingSettings":
        """Reject hard maxima below their corresponding targets."""
        if self.child_hard_max_tokens < self.child_target_tokens:
            raise ValueError(
                "child_hard_max_tokens must be >= child_target_tokens "
                f"({self.child_hard_max_tokens} < {self.child_target_tokens})."
            )
        if self.parent_hard_max_tokens < self.parent_target_tokens:
            raise ValueError(
                "parent_hard_max_tokens must be >= parent_target_tokens "
                f"({self.parent_hard_max_tokens} < {self.parent_target_tokens})."
            )
        if self.merge_small_nodes_below_tokens > self.child_hard_max_tokens:
            raise ValueError(
                "merge_small_nodes_below_tokens must be <= child_hard_max_tokens "
                f"({self.merge_small_nodes_below_tokens} > {self.child_hard_max_tokens})."
            )
        if self.merge_small_nodes_below_tokens > self.parent_hard_max_tokens:
            raise ValueError(
                "merge_small_nodes_below_tokens must be <= parent_hard_max_tokens "
                f"({self.merge_small_nodes_below_tokens} > {self.parent_hard_max_tokens})."
            )
        return self
