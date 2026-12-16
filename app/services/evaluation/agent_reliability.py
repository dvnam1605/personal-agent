"""Reliability numbers for agent evaluations, and regression cases from rejected approvals.

One pass of a scenario says little about an LLM agent: the same request can succeed
once and fail the next time. τ-bench therefore reports pass^k, the share of
scenarios that pass in *every* one of k repeated runs, next to the usual average
(pass@1); the gap between the two is the agent's inconsistency.

A rejected approval is the cheapest labelled failure there is: the user read a
proposed write and said no. ``rejection_cases`` turns those rows into candidate
scenarios (the request, the kind of write that was proposed, the user's reason) for
a person to review and add to the gold set, so the same mistake is caught next time.
The proposal's argument *values* are left out on purpose: they can hold mail,
calendar or Drive content, and Google's AI Tools Addendum forbids using Workspace
user data to build evaluation datasets. Only the argument names are kept.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any


def reliability(runs: Mapping[str, Sequence[bool]]) -> dict[str, Any]:
    """pass@1 (mean pass rate) and pass^k (all k runs passed) over scenarios."""
    scenarios = {name: list(results) for name, results in runs.items() if results}
    if not scenarios:
        return {"k": 0, "scenarios": 0, "pass_at_1": 0.0, "pass_hat_k": 0.0, "flaky": []}
    k = min(len(results) for results in scenarios.values())
    pass_at_1 = sum(sum(r) / len(r) for r in scenarios.values()) / len(scenarios)
    always = sum(all(r[:k]) for r in scenarios.values())
    return {
        "k": k,
        "scenarios": len(scenarios),
        "pass_at_1": round(pass_at_1, 3),
        "pass_hat_k": round(always / len(scenarios), 3),
        "flaky": sorted(name for name, r in scenarios.items() if any(r) and not all(r)),
    }


def rejection_cases(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Candidate gold-set items from rejected approvals; each still needs a human's expectation.

    Each row carries ``request`` (what the user asked), ``tool_name``, ``parameters``
    and the optional rejection ``reason``. Parameter values are dropped (see the module
    docstring). The reviewer writes the right expectation for each case.
    """
    cases: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        request = str(row.get("request") or "").strip()
        if not request:
            continue
        cases.append(
            {
                "id": f"rejected-{index:03d}",
                "category": "hitl",
                "turns": [request],
                "rejected_proposal": {
                    "tool_name": row.get("tool_name"),
                    "parameter_names": sorted(dict(row.get("parameters") or {})),
                    "reason": row.get("reason"),
                },
                "expect": {"needs_review": True},
            }
        )
    return cases


__all__ = ["rejection_cases", "reliability"]
