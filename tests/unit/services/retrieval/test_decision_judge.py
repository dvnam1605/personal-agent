"""Decision judges (Jev adapter, local logprob judge) and DecisionRAG navigation, without network."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence

import httpx
import pytest

from app.services.retrieval.search.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionJudgeError,
    JevDecisionJudge,
    LocalDecisionJudge,
    NavNode,
    NoulAnswer,
    NoulQuestion,
    Question,
    ScoreAnswer,
    ScoreQuestion,
    State,
    navigate,
)
from app.services.retrieval.search.decision.local import label_distribution
from app.services.retrieval.search.decision.types import Answer, concentration


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_jev_sends_contract_and_parses_answers() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "jev-1.14.0",
                "answers": {
                    "rel": {"type": "noul", "noul": 0.9},
                    "team": {
                        "type": "choice",
                        "choice": "a",
                        "probabilities": {"a": 0.7, "b": 0.3},
                        "confidence": 0.2,
                    },
                },
            },
        )

    judge = JevDecisionJudge("k", client=_client(handler))
    answers = await judge.decide(
        "state",
        {
            "rel": NoulQuestion(instructions="relevant?"),
            "team": ChoiceQuestion(instructions="which?", criteria={"a": None, "b": "B"}),
        },
    )

    assert seen["url"].endswith("/v1/systemone")
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["model"] == "jev-1.14.0"
    assert seen["body"]["questions"]["rel"] == {"type": "noul", "instructions": "relevant?"}
    assert answers["rel"] == NoulAnswer(noul=0.9)
    assert isinstance(answers["team"], ChoiceAnswer) and answers["team"].choice == "a"


@pytest.mark.parametrize(
    "response", [httpx.Response(529), httpx.Response(200, json={"answers": {}})]
)
async def test_jev_failures_raise_judge_error(response: httpx.Response) -> None:
    judge = JevDecisionJudge("k", client=_client(lambda _r: response))
    with pytest.raises(DecisionJudgeError):
        await judge.decide("s", {"q": NoulQuestion(instructions="?")})


def test_label_distribution_merges_variants_and_floors_missing() -> None:
    probs = label_distribution(
        {" Yes": math.log(0.3), "yes": math.log(0.3), "No": math.log(0.2)}, ["Yes", "No"], 1.0
    )
    assert probs[0] == pytest.approx(0.75)

    floored = label_distribution({"A": 0.0}, ["A", "B"], 1.0)
    assert floored[0] > 0.999

    flatter = label_distribution({"Yes": math.log(0.8), "No": math.log(0.2)}, ["Yes", "No"], 2.0)
    assert 0.5 < flatter[0] < 0.8


def test_concentration_bounds() -> None:
    assert concentration([1.0, 0.0]) == pytest.approx(1.0)
    assert concentration([0.5, 0.5]) == pytest.approx(0.0)


def _local_handler(token_logprobs: dict[str, float]):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["max_tokens"] == 1 and body["logprobs"] is True
        assert body["messages"][1]["content"].startswith("State:")
        top = [{"token": t, "logprob": lp} for t, lp in token_logprobs.items()]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"logprobs": {"content": [{"token": "x", "logprob": 0.0, "top_logprobs": top}]}}
                ]
            },
        )

    return handler


async def test_local_judge_answers_each_question_type() -> None:
    logprobs = {"Yes": math.log(0.6), "No": math.log(0.2), "B": math.log(0.1), "1": math.log(0.05)}
    judge = LocalDecisionJudge("http://vllm/v1", "qwen", client=_client(_local_handler(logprobs)))
    answers = await judge.decide(
        {"query": "q"},
        {
            "n": NoulQuestion(instructions="?"),
            "c": ChoiceQuestion(instructions="?", criteria={"x": None, "y": None}),
            "s": ScoreQuestion(instructions="?", criteria=["low", "mid", "high"]),
        },
    )
    assert isinstance(answers["n"], NoulAnswer) and answers["n"].noul == pytest.approx(0.75)
    assert isinstance(answers["c"], ChoiceAnswer) and answers["c"].choice == "y"
    assert isinstance(answers["s"], ScoreAnswer) and answers["s"].score == pytest.approx(
        1.0, abs=1e-6
    )


async def test_local_judge_rejects_too_many_options() -> None:
    judge = LocalDecisionJudge("http://vllm/v1", "qwen", client=_client(_local_handler({})))
    question = ChoiceQuestion(instructions="?", criteria={f"o{i}": None for i in range(60)})
    with pytest.raises(DecisionJudgeError):
        await judge.decide("s", {"c": question})


class _KeywordJudge:
    """Scores a candidate 1.0 when its description contains the keyword."""

    model_name = "fake"

    def __init__(self, keyword: str) -> None:
        self.keyword = keyword
        self.calls = 0

    async def decide(self, state: State, questions: dict[str, Question]) -> dict[str, Answer]:
        self.calls += 1
        assert isinstance(state, dict)
        candidates: list[str] = state["candidates"]
        return {
            f"c{i}": NoulAnswer(noul=1.0 if self.keyword in text else 0.1)
            for i, text in enumerate(candidates)
        }


async def test_navigate_prunes_and_expands_only_kept_nodes() -> None:
    children = {
        "doc-tax": [NavNode("s1", "tax deadline section"), NavNode("s2", "tax forms")],
        "doc-hr": [NavNode("s3", "leave policy")],
    }
    expanded: list[str] = []

    async def expand(nodes: Sequence[NavNode]) -> list[NavNode]:
        expanded.extend(n.node_id for n in nodes)
        return [child for n in nodes for child in children[n.node_id]]

    judge = _KeywordJudge("tax")
    result = await navigate(
        judge,
        "when is the tax deadline",
        [NavNode("doc-tax", "tax guide"), NavNode("doc-hr", "hr handbook")],
        [expand],
        [1, 2],
        group_size=1,
    )

    assert expanded == ["doc-tax"]
    assert [r.node.node_id for r in result] == ["s1", "s2"]
    assert all(r.depth == 1 for r in result)
    assert judge.calls == 4


async def test_navigate_validates_levels() -> None:
    async def expand(_nodes: Sequence[NavNode]) -> list[NavNode]:
        return []

    with pytest.raises(ValueError):
        await navigate(_KeywordJudge("x"), "q", [], [expand], [1])


async def test_local_judge_retries_one_server_error_and_reuses_its_client() -> None:
    inner = _local_handler({"Yes": math.log(0.9), "No": math.log(0.1)})
    statuses: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        response = httpx.Response(503) if not statuses else inner(request)
        statuses.append(response.status_code)
        return response

    client = _client(handler)
    judge = LocalDecisionJudge("http://vllm/v1", "qwen", client=client)
    answers = await judge.decide("s", {"q": NoulQuestion(instructions="?")})
    assert isinstance(answers["q"], NoulAnswer) and statuses == [503, 200]
    assert judge._shared_client() is client

    await judge.aclose()
    assert judge._shared_client() is not client
    await judge.aclose()


async def test_local_judge_does_not_retry_a_timeout() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow", request=request)

    judge = LocalDecisionJudge("http://vllm/v1", "qwen", client=_client(handler))
    with pytest.raises(DecisionJudgeError):
        await judge.decide("s", {"q": NoulQuestion(instructions="?")})
    assert calls == 1
