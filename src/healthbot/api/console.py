from typing import Annotated

from fastapi import APIRouter, Depends, Request

from healthbot.access import DEMO_USERS, StaffUser, current_user

router = APIRouter(prefix="/api/console", tags=["console"])


@router.get("/demo-users")
def demo_users(request: Request) -> dict[str, StaffUser]:
    """Feeds the "view as" selector: X-Demo-User value and who it is. Empty unless demo access is on."""
    return DEMO_USERS if request.app.state.settings.demo_access else {}


@router.get("/me")
def me(user: Annotated[StaffUser, Depends(current_user)]) -> StaffUser:
    return user
