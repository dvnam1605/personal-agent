"""DecisionRAG-style hierarchical navigation on top of any :class:`DecisionJudge`.

Start from the root nodes (documents described by their profile), judge every
candidate of a level against the query in shared context — the candidates sit
together in the state, one yes/no question per candidate — keep the top-k, and
expand only those into children (sections, then passages). Pruning is final for
the query, so callers should merge the result with dense candidates to recover
branches that were cut by mistake. Large levels are split into groups that are
judged concurrently.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.services.retrieval.search.decision.types import (
    DecisionJudge,
    NoulAnswer,
    NoulQuestion,
    Question,
)


@dataclass(frozen=True, slots=True)
class NavNode:
    """A document, section or passage: a stable id plus the short text the judge reads."""

    node_id: str
    description: str


@dataclass(frozen=True, slots=True)
class ScoredNode:
    node: NavNode
    score: float
    depth: int


ExpandFn = Callable[[Sequence[NavNode]], Awaitable[list[NavNode]]]


async def judge_relevance(
    judge: DecisionJudge, query: str, nodes: Sequence[NavNode], *, group_size: int = 50
) -> list[ScoredNode]:
    """P(relevant) for every node; each group is one shared-context request."""
    groups = [list(nodes[i : i + group_size]) for i in range(0, len(nodes), group_size)]
    results = await asyncio.gather(*(_judge_group(judge, query, group) for group in groups))
    return [scored for group in results for scored in group]


def relevance_state(query: str, descriptions: Sequence[str]) -> dict[str, Any]:
    """The shared state for one group; training data must build it the same way."""
    return {"query": query, "candidates": [f"[{i}] {d}" for i, d in enumerate(descriptions)]}


def relevance_question(index: int) -> NoulQuestion:
    """The yes/no question asked about candidate ``index`` of a relevance state."""
    return NoulQuestion(
        instructions=f"Does candidate [{index}] contain or lead to information that answers `query`?"
    )


async def _judge_group(judge: DecisionJudge, query: str, group: list[NavNode]) -> list[ScoredNode]:
    state = relevance_state(query, [node.description for node in group])
    questions: dict[str, Question] = {f"c{i}": relevance_question(i) for i in range(len(group))}
    answers = await judge.decide(state, questions)
    scored: list[ScoredNode] = []
    for i, node in enumerate(group):
        answer = answers[f"c{i}"]
        scored.append(
            ScoredNode(
                node=node, score=answer.noul if isinstance(answer, NoulAnswer) else 0.0, depth=0
            )
        )
    return scored


async def navigate(
    judge: DecisionJudge,
    query: str,
    roots: Sequence[NavNode],
    expanders: Sequence[ExpandFn],
    keep_per_level: Sequence[int],
    *,
    group_size: int = 50,
) -> list[ScoredNode]:
    """Walk ``len(expanders)`` levels below the roots; return the last level, best first.

    ``keep_per_level[i]`` is how many nodes survive level ``i``; it needs one
    entry per level including the final one.
    """
    if len(keep_per_level) != len(expanders) + 1:
        raise ValueError("keep_per_level needs one entry per level, including the final one")
    frontier: Sequence[NavNode] = roots
    kept: list[ScoredNode] = []
    for depth, keep in enumerate(keep_per_level):
        scored = await judge_relevance(judge, query, frontier, group_size=group_size)
        kept = [
            ScoredNode(node=s.node, score=s.score, depth=depth)
            for s in sorted(scored, key=lambda s: s.score, reverse=True)[:keep]
        ]
        if depth < len(expanders):
            frontier = await expanders[depth]([s.node for s in kept])
            if not frontier:
                return []
    return kept
