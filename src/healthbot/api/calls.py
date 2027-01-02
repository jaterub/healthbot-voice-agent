"""Calls, reviews and issues for the console. Every answer uses the same envelope, for any client."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from healthbot.access import StaffUser, current_user
from healthbot.contracts import ToolResult
from healthbot.data.calls import Calls
from healthbot.orchestration.flow import GRAPH_VERSION, describe

TEAM = {"support", "business", "quality", "engineering"}
Node = Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")]


def team(user: Annotated[StaffUser, Depends(current_user)]) -> StaffUser:
    if not user.roles & TEAM:
        raise HTTPException(403, "Not allowed for this role")
    return user


def engineering(user: Annotated[StaffUser, Depends(current_user)]) -> StaffUser:
    """Everyone can raise an issue, but engineering answers for it."""
    if "engineering" not in user.roles:
        raise HTTPException(403, "Not allowed for this role")
    return user


def calls(request: Request) -> Calls:
    return request.app.state.calls


Staff = Annotated[StaffUser, Depends(team)]
Engineer = Annotated[StaffUser, Depends(engineering)]
Data = Annotated[Calls, Depends(calls)]
router = APIRouter(prefix="/api/console", tags=["calls"])


class Body(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Note(Body):
    body: str = Field(min_length=1, max_length=1_000)


class Verdict(Body):
    verdict: Literal["clear", "problem"]


class NewIssue(Body):
    kind: Literal["technical", "communication", "change"]
    title: str = Field(min_length=4, max_length=120)
    priority: Literal["normal", "high"] = "normal"
    call_ref: UUID | None = None
    node: Node | None = None


class IssueResolution(Body):
    outcome: Literal["fixed", "rule_changed", "known_limit", "not_a_problem"]


@router.get("/graph")
def graph(user: Staff) -> dict:
    return {"graph_version": GRAPH_VERSION, **describe()}


@router.get("/traffic")
async def traffic(user: Staff, data: Data, days: Annotated[int, Query(ge=1, le=90)] = 7) -> ToolResult:
    return await data.traffic(days)


@router.get("/calls")
async def list_calls(
    user: Staff, data: Data,
    outcome: Literal["live", "booked", "provisional", "callback", "emergency", "resolved", "abandoned"] | None = None,
    before: datetime | None = None,
) -> ToolResult:
    return await data.list_calls(outcome, before)


@router.get("/calls/{call_ref}")
async def get_call(call_ref: UUID, user: Staff, data: Data) -> ToolResult:
    return await data.get_call(user, call_ref)


@router.put("/calls/{call_ref}/nodes/{node}/review")
async def review(call_ref: UUID, node: Node, body: Verdict, user: Staff, data: Data) -> ToolResult:
    return await data.review(user, call_ref, node, body.verdict)


@router.post("/calls/{call_ref}/nodes/{node}/messages")
async def write_on_node(call_ref: UUID, node: Node, body: Note, user: Staff, data: Data) -> ToolResult:
    return await data.write_on_node(user, call_ref, node, body.body)


@router.get("/issues")
async def list_issues(user: Staff, data: Data, state: Literal["open", "resolved"] = "open") -> ToolResult:
    return await data.list_issues(state)


@router.post("/issues")
async def create_issue(body: NewIssue, user: Staff, data: Data) -> ToolResult:
    return await data.create_issue(user, body.kind, body.title, body.priority, body.call_ref, body.node)


@router.get("/issues/{issue_id}")
async def get_issue(issue_id: int, user: Staff, data: Data) -> ToolResult:
    return await data.get_issue(issue_id)


@router.post("/issues/{issue_id}/messages")
async def write_on_issue(issue_id: int, body: Note, user: Staff, data: Data) -> ToolResult:
    return await data.write_on_issue(user, issue_id, body.body)


@router.post("/issues/{issue_id}/claim")
async def claim_issue(issue_id: int, user: Engineer, data: Data) -> ToolResult:
    return await data.claim_issue(user, issue_id)


@router.post("/issues/{issue_id}/release")
async def release_issue(issue_id: int, user: Engineer, data: Data) -> ToolResult:
    return await data.release_issue(user, issue_id)


@router.post("/issues/{issue_id}/resolve")
async def resolve_issue(issue_id: int, body: IssueResolution, user: Engineer, data: Data) -> ToolResult:
    return await data.resolve_issue(user, issue_id, body.outcome)
