from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from pydantic import BaseModel


class StaffUser(BaseModel):
    staff_id: str
    display_name: str
    roles: frozenset[str]
    is_test: bool


# Local demo only. Real sign-in will replace `current_user`, not the role checks.
DEMO_USERS = {
    user.staff_id: user
    for user in (
        StaffUser(staff_id="demo-support", display_name="Demo · Atención",
                  roles={"support"}, is_test=True),
        StaffUser(staff_id="demo-engineering", display_name="Demo · Ingeniería",
                  roles={"engineering"}, is_test=True),
        StaffUser(staff_id="demo-business", display_name="Demo · Negocio",
                  roles={"business"}, is_test=True),
    )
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
