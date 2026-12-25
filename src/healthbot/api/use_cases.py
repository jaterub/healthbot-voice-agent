"""Use case tab of the console: the catalogue, the diagram and test runs.

Test runs use a scripted model and a clinic in memory, so they never touch real slots, patients or cases.
Only the codes of the run are saved, next to those of the chat.
"""

import asyncio
import contextlib
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from healthbot.access import StaffUser, current_user
from healthbot.contracts import ToolResult
from healthbot.orchestration.cases import CASES, run_case
from healthbot.orchestration.flow import GRAPH_VERSION, describe


def engineering(user: Annotated[StaffUser, Depends(current_user)]) -> None:
    if "engineering" not in user.roles:
        raise HTTPException(403, "Not allowed for this role")


router = APIRouter(prefix="/api/console/use-cases", tags=["use cases"], dependencies=[Depends(engineering)])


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


@router.get("/runs")
async def list_runs(request: Request) -> ToolResult:
    return await request.app.state.run_log.list_runs()


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, request: Request) -> ToolResult:
    return await request.app.state.run_log.get_run(run_id)


@router.post("/{case_id}/runs", status_code=201)
async def run(case_id: str, request: Request) -> dict:
    if case_id not in CASES:
        raise HTTPException(404, "Unknown use case")
    run_log = request.app.state.run_log
    result = await run_case(case_id, run_log)
    # So that the run is already in the history. Without a database the result is shown all the same.
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(2):
            await run_log.flush()
    return {**asdict(result), "graph_version": GRAPH_VERSION}
