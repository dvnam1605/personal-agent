"""Decision-judge reranking of first-stage candidates and its wiring into the knowledge route."""

from __future__ import annotations

import asyncio

import pytest

from app.core.config import DecisionJudgeSettings, Settings
from app.domain.models.retrieval import RetrievedChunk
from app.services.retrieval.factory import build_decision_reranker, build_retrieval_pipeline
from app.services.retrieval.search.decision import DecisionJudgeError, NoulAnswer, Question, State
from app.services.retrieval.search.decision.rerank import DecisionReranker, chunk_description
from app.services.retrieval.search.dense import DenseRetrievalService


def _chunk(i: int, text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=f"c{i}",
        parent_id=f"p{i}",
        document_id="d",
        content_raw=text,
        score=0.1 * i,
        retrieval_type="dense",
        metadata={"document_title": "Quy chế", "heading_path": ["Điều 2"]},
    )


class _KeywordJudge:
    """P(yes) = 0.9 when the candidate text contains the keyword, else 0.1."""

    model_name = "kw"

    def __init__(self, keyword: str) -> None:
        self.keyword = keyword
        self.states: list[dict] = []

    async def decide(self, state: State, questions: dict[str, Question]) -> dict:
        assert isinstance(state, dict)
        self.states.append(state)
        out = {}
        for key, q in questions.items():
            index = int(q.instructions.split("[", 1)[1].split("]", 1)[0])
            hit = self.keyword in state["candidates"][index]
            out[key] = NoulAnswer(noul=0.9 if hit else 0.1)
        return out


class _BrokenJudge:
    model_name = "broken"

    async def decide(self, state: State, questions: dict[str, Question]) -> dict:
        raise DecisionJudgeError("down")


async def test_rerank_orders_judged_pool_and_keeps_tail() -> None:
    chunks = [_chunk(i, "khác") for i in range(5)]
    chunks[3] = _chunk(3, "thời hạn lưu trữ")
    judge = _KeywordJudge("lưu trữ")
    out = await DecisionReranker(judge, group_size=2, depth=4).rerank("q", chunks, top_k=5)

    assert [c.chunk_id for c in out][:1] == ["c3"]
    assert out[-1].chunk_id == "c4" and out[-1].rerank_score is None
    assert out[0].rerank_score == pytest.approx(0.9) and out[0].pre_rerank_rank == 4
    assert [c.rerank_rank for c in out] == [1, 2, 3, 4, 5]
    assert max(len(s["candidates"]) for s in judge.states) == 2
    assert "Quy chế — Điều 2: thời hạn lưu trữ" in judge.states[1]["candidates"][1]


async def test_rerank_keeps_first_stage_order_when_judge_fails() -> None:
    chunks = [_chunk(i, "x") for i in range(3)]
    out = await DecisionReranker(_BrokenJudge()).rerank("q", chunks, top_k=2)
    assert [c.chunk_id for c in out] == ["c0", "c1"]


async def test_rerank_edge_cases() -> None:
    reranker = DecisionReranker(_BrokenJudge())
    assert await reranker.rerank("q", [], top_k=3) == []
    assert await reranker.rerank("q", [_chunk(0, "x")], top_k=0) == []
    with pytest.raises(ValueError):
        DecisionReranker(_BrokenJudge(), depth=0)


def test_chunk_description_prefers_profile_title() -> None:
    chunk = _chunk(0, "nội dung")
    chunk = chunk.model_copy(update={"metadata": {**chunk.metadata, "profile_title": "QĐ 56"}})
    assert chunk_description(chunk) == "QĐ 56 — Điều 2: nội dung"


def test_factory_builds_decision_reranker_and_dense_first_stage() -> None:
    cfg = Settings(
        decision_judge=DecisionJudgeSettings(enabled=True, rerank_depth=12, group_size=6)
    )
    reranker = build_decision_reranker(cfg)
    assert (
        isinstance(reranker, DecisionReranker) and reranker.model_name == "decision:decision-judge"
    )

    class _Embedding:
        async def embed_query(self, text: str) -> list[float]:
            return [0.0]

    pipeline = build_retrieval_pipeline(
        cfg,
        embedding_service=_Embedding(),  # type: ignore[arg-type]
        reranker=reranker,
        first_stage="dense",
    )
    assert isinstance(pipeline._hybrid, DenseRetrievalService)


class _CountingBrokenJudge(_BrokenJudge):
    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, state: State, questions: dict[str, Question]) -> dict:
        self.calls += 1
        return await super().decide(state, questions)


async def test_breaker_skips_a_failing_judge_until_the_cooldown_ends() -> None:
    now = [0.0]
    judge = _CountingBrokenJudge()
    reranker = DecisionReranker(
        judge, breaker_failures=2, breaker_cooldown_seconds=60.0, clock=lambda: now[0]
    )
    chunks = [_chunk(i, "x") for i in range(3)]

    for _ in range(4):
        out = await reranker.rerank("q", chunks, top_k=2)
        assert [c.chunk_id for c in out] == ["c0", "c1"]
    assert judge.calls == 2

    now[0] = 61.0
    await reranker.rerank("q", chunks, top_k=2)
    assert judge.calls == 3


async def test_rerank_gives_up_at_the_deadline() -> None:
    class _SlowJudge:
        model_name = "slow"

        async def decide(self, state: State, questions: dict[str, Question]) -> dict:
            await asyncio.sleep(5)
            return {}

    chunks = [_chunk(i, "x") for i in range(3)]
    out = await DecisionReranker(_SlowJudge(), deadline_seconds=0.01).rerank("q", chunks, top_k=2)
    assert [c.chunk_id for c in out] == ["c0", "c1"]
    assert out[0].rerank_score is None


async def test_min_score_drops_low_candidates_and_the_unjudged_tail() -> None:
    chunks = [_chunk(i, "khác") for i in range(5)]
    chunks[2] = _chunk(2, "thời hạn lưu trữ")
    reranker = DecisionReranker(_KeywordJudge("lưu trữ"), depth=4, min_score=0.5)
    out = await reranker.rerank("q", chunks, top_k=5)
    assert [c.chunk_id for c in out] == ["c2"]

    nothing_relevant = DecisionReranker(_KeywordJudge("không có"), depth=4, min_score=0.5)
    kept = await nothing_relevant.rerank("q", chunks, top_k=5)
    assert len(kept) == 1 and kept[0].rerank_score == pytest.approx(0.1)


def test_factory_passes_breaker_deadline_and_score_cut() -> None:
    cfg = Settings(
        decision_judge=DecisionJudgeSettings(
            timeout_seconds=7.0, breaker_failures=3, breaker_cooldown_seconds=5.0, min_score=0.4
        )
    )
    reranker = build_decision_reranker(cfg)
    assert isinstance(reranker, DecisionReranker)
    assert reranker._deadline == pytest.approx(14.0)
    assert (reranker._breaker_failures, reranker._breaker_cooldown) == (3, 5.0)
    assert reranker._min_score == pytest.approx(0.4)


@pytest.mark.parametrize("enabled", [False, True])
def test_knowledge_pipeline_follows_the_judge_switch(
    enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.retrieval import factory
    from app.services.retrieval.search.rerank import IdentityReranker

    monkeypatch.setattr(factory, "get_shared_embedding_service", lambda _cfg: object())
    cfg = Settings(decision_judge=DecisionJudgeSettings(enabled=enabled))
    pipeline = factory.build_knowledge_pipeline(cfg)
    assert isinstance(pipeline._hybrid, DenseRetrievalService)
    assert isinstance(pipeline._reranker, DecisionReranker if enabled else IdentityReranker)
    assert pipeline._retry_policy.retry_on_partial is False


def test_knowledge_pipeline_can_use_viranker_when_the_judge_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.settings.knowledge import RetrievalSettings
    from app.services.retrieval import factory

    built: list[object] = []

    class _FakeViRanker:
        @classmethod
        def from_settings(cls, _cfg: object) -> object:
            built.append(cls)
            return cls()

    monkeypatch.setattr(factory, "get_shared_embedding_service", lambda _cfg: object())
    monkeypatch.setattr(factory, "ViRankerReranker", _FakeViRanker)
    cfg = Settings(retrieval=RetrievalSettings(knowledge_reranker="viranker"))
    pipeline = factory.build_knowledge_pipeline(cfg)
    assert isinstance(pipeline._reranker, _FakeViRanker)
    assert built == [_FakeViRanker]

    judged = Settings(
        retrieval=RetrievalSettings(knowledge_reranker="viranker"),
        decision_judge=DecisionJudgeSettings(enabled=True),
    )
    assert isinstance(factory.build_knowledge_pipeline(judged)._reranker, DecisionReranker)


def test_a_dense_knowledge_pipeline_gates_on_the_cosine_floor() -> None:
    class _Embedding:
        async def embed_query(self, text: str) -> list[float]:
            return [0.0]

    cfg = Settings()
    dense = build_retrieval_pipeline(
        cfg,
        embedding_service=_Embedding(),  # type: ignore[arg-type]
        use_viranker=False,
        first_stage="dense",
    )
    hybrid = build_retrieval_pipeline(
        cfg,
        embedding_service=_Embedding(),  # type: ignore[arg-type]
        use_viranker=False,
    )
    assert dense._sufficiency._min_score == cfg.retrieval.dense_min_score == 0.30
    assert hybrid._sufficiency._min_score == 0.0


def test_the_dense_floor_applies_to_corpus_search_only() -> None:
    from app.domain.models.retrieval import RetrievalMode, RetrievalQuery
    from app.domain.models.retrieval.sufficiency import SufficiencyStatus
    from app.services.retrieval.evidence.sufficiency import SufficiencyChecker
    from tests.unit.services.retrieval._policy_factories import make_bundle, make_evidence

    checker = SufficiencyChecker(
        min_score_threshold=0.30, score_floor_modes=frozenset({RetrievalMode.CORPUS_SEARCH})
    )
    weak = make_evidence(eid="a" * 32, content="x")
    bundle = make_bundle([weak.model_copy(update={"score": 0.2})])
    corpus = RetrievalQuery(original_query="q", search_query="q")
    scoped = corpus.model_copy(
        update={"mode": RetrievalMode.DOCUMENT_SEARCH, "document_ids": [weak.document_id]}
    )
    assert checker.check(bundle, corpus).status is SufficiencyStatus.INSUFFICIENT
    assert checker.check(bundle, scoped).status is SufficiencyStatus.SUFFICIENT
