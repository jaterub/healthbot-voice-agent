"""Use case tab of the console: the catalogue, the diagram and test runs.

Test runs use a scripted model and a clinic in memory, so they never touch real slots, patients or cases.
"""

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException

from healthbot.access import require_role
from healthbot.orchestration.cases import CASES, run_case
from healthbot.orchestration.flow import GRAPH_VERSION, describe

router = APIRouter(
    prefix="/api/console/use-cases", tags=["use cases"], dependencies=[Depends(require_role("engineering"))]
)


@router.get("")
def catalogue() -> dict:
    return {
        "graph_version": GRAPH_VERSION,
        "diagram": describe(),
        "cases": [
            {
                "id": case.id,
                "title": case.title,
                "expected_nodes": case.expected_nodes,
                "expected_outcome": case.expected_outcome,
            }
            for case in CASES.values()
        ],
    }


@router.post("/{case_id}/runs", status_code=201)
async def run(case_id: str) -> dict:
    if case_id not in CASES:
        raise HTTPException(404, "Unknown use case")
    return {**asdict(await run_case(case_id)), "graph_version": GRAPH_VERSION}
