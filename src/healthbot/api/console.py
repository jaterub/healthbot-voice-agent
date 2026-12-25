from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from healthbot.access import DEMO_USERS, StaffUser, current_user
from healthbot.contracts import ToolResult
from healthbot.data.console import Filter, SearchType

router = APIRouter(prefix="/api/console", tags=["console"])


@router.get("/demo-users")
def demo_users(request: Request) -> dict[str, StaffUser]:
    """Feeds the "view as" selector: X-Demo-User value and who it is."""
    return DEMO_USERS if request.app.state.settings.demo_access else {}


@router.get("/me")
def me(user: Annotated[StaffUser, Depends(current_user)]) -> StaffUser:
    return user


def support(action: str):
    """Only support sees people and cases. A refused attempt is recorded too."""

    async def check(
        request: Request, user: Annotated[StaffUser, Depends(current_user)]
    ) -> StaffUser:
        if "support" not in user.roles:
            await request.app.state.console.log_denied(user, action)
            raise HTTPException(403, "Not allowed for this role")
        return user

    return Depends(check)


@router.get("/cases")
async def list_cases(
    request: Request,
    user: Annotated[StaffUser, support("list_cases")],
    type: Literal["callback", "handoff", "provisional", "correction"] | None = None,
    state: Literal["open", "resolved"] = "open",
) -> ToolResult:
    return await request.app.state.console.list_cases(user, type, state)


@router.post("/cases/{case_id}/claim")
async def claim_case(
    case_id: UUID, request: Request, user: Annotated[StaffUser, support("claim_case")]
) -> ToolResult:
    return await request.app.state.console.claim_case(user, case_id)


@router.post("/cases/{case_id}/release")
async def release_case(
    case_id: UUID, request: Request, user: Annotated[StaffUser, support("release_case")]
) -> ToolResult:
    return await request.app.state.console.release_case(user, case_id)


class Resolution(BaseModel):
    outcome: str = Field(max_length=40)


@router.post("/cases/{case_id}/resolve")
async def resolve_case(
    case_id: UUID, body: Resolution, request: Request,
    user: Annotated[StaffUser, support("resolve_case")],
) -> ToolResult:
    return await request.app.state.console.resolve_case(user, case_id, body.outcome)


class PatientSearch(BaseModel):
    query_type: SearchType | None = None
    query: str | None = Field(None, min_length=1, max_length=100)
    filter: Filter | None = None
    cursor: int = Field(0, ge=0)

    @model_validator(mode="after")
    def both_or_none(self):
        if (self.query_type is None) != (self.query is None):
            raise ValueError("query and query_type go together")
        return self


# POST, so that a name or a phone number never ends up in an address or a server log.
@router.post("/patients/search")
async def list_patients(
    body: PatientSearch, request: Request,
    user: Annotated[StaffUser, support("list_patients")],
) -> ToolResult:
    return await request.app.state.console.list_patients(
        user, body.query_type, body.query, body.filter, body.cursor
    )


@router.get("/patients/{patient_id}")
async def get_patient(
    patient_id: UUID, request: Request, user: Annotated[StaffUser, support("get_patient")]
) -> ToolResult:
    return await request.app.state.console.get_patient(user, patient_id)
