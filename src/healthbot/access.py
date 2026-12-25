from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from pydantic import BaseModel


class StaffUser(BaseModel):
    staff_id: str
    display_name: str
    roles: frozenset[str]
    is_test: bool


def _demo(number: int, name: str, role: str) -> StaffUser:
    return StaffUser(
        staff_id=f"00000000-0000-4000-8000-{number:012}",
        display_name=name, roles={role}, is_test=True,
    )


# Stands in for the sign-in provider, in local only. Same ids as data/demo_data.sql.
# Not read from the database, so support can still see callbacks when it is down.
DEMO_USERS = {
    "demo-support-1": _demo(1, "Support One (demo)", "support"),
    "demo-support-2": _demo(2, "Support Two (demo)", "support"),
    "demo-engineering": _demo(3, "Engineering (demo)", "engineering"),
    "demo-business": _demo(4, "Business (demo)", "business"),
}


def current_user(
    request: Request, x_demo_user: Annotated[str | None, Header()] = None
) -> StaffUser:
    user = DEMO_USERS.get(x_demo_user or "")
    if not request.app.state.settings.demo_access or user is None:
        raise HTTPException(401, "Not signed in")
    return user


def require_role(role: str):
    """Server-side check, on every request. Hiding a tab is not a permission."""

    def check(user: Annotated[StaffUser, Depends(current_user)]) -> StaffUser:
        if role not in user.roles:
            raise HTTPException(403, "Not allowed for this role")
        return user

    return check
