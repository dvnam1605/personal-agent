"""Export rejected approvals as candidate agent-eval scenarios for review.

Run (backend database reachable):
    uv run python scripts/benchmarks/export_rejected_approvals.py
    uv run python scripts/benchmarks/export_rejected_approvals.py --out data/eval/rejected.json

Every proposal the user rejected becomes one draft scenario: the original request,
the kind of write that was proposed (argument names, not values: those can hold
Workspace data, which must not be used to build evaluation sets) and the user's reason. The file goes under data/ (never
committed, it holds real requests); a person writes the right expectation for each
case before moving it into the gold set.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from app.infrastructure.db.models import ApprovalRequest, AssistantRun  # noqa: E402
from app.infrastructure.db.session import get_session_factory  # noqa: E402
from app.services.evaluation.agent_reliability import rejection_cases  # noqa: E402

DEFAULT_OUT = REPO_ROOT / "data" / "eval" / "rejected_approvals.json"


async def _rows(limit: int) -> list[dict[str, object]]:
    async with get_session_factory()() as session:
        stmt = (
            select(ApprovalRequest, AssistantRun.request)
            .join(AssistantRun, AssistantRun.id == ApprovalRequest.run_id)
            .where(ApprovalRequest.status == "rejected")
            .order_by(ApprovalRequest.created_at.desc())
            .limit(limit)
        )
        return [
            {
                "request": request,
                "tool_name": approval.tool_name,
                "parameters": approval.parameters,
                "reason": approval.reason,
            }
            for approval, request in (await session.execute(stmt)).all()
        ]


def main() -> int:
    """Write the candidate scenarios and print how many there are."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON file")
    parser.add_argument("--limit", type=int, default=200, help="Newest rejections to export")
    args = parser.parse_args()
    cases = rejection_cases(asyncio.run(_rows(args.limit)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"version": 1, "items": cases}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"{len(cases)} rejected approvals written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
