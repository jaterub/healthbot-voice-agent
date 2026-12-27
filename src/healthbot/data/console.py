"""What support staff can do: cases and patient records. Every access leaves a trace."""
import logging
import sqlite3
from typing import Literal
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.errors import CheckViolation

from healthbot.access import StaffUser
from healthbot.contracts import ToolResult
from healthbot.data.operations import ok
from healthbot.data.outages import guarded
from healthbot.data.outbox import Outbox
from healthbot.db import Database

log = logging.getLogger(__name__)
PAGE = 25
SearchType = Literal["last_name", "phone", "confirmation_number"]
Filter = Literal["open_cases", "provisional", "coverage_problem"]

CASES = """
    select k.case_id, k.type, k.state, k.priority, k.reason, k.language, k.contact_name as name,
      k.phone, k.verified, k.tried, k.missing, k.call_ref, k.patient_id, k.created_at,
      k.assigned_to, a.display_name as assigned_name, k.assigned_at,
      k.outcome, r.display_name as resolved_by, k.resolved_at,
      lower(p.during) as appointment_start,
      (select jsonb_agg(jsonb_build_object('action', e.action, 'by', s.display_name,
              'outcome', e.outcome, 'at', e.at) order by e.event_id)
         from hb.case_event e left join hb.staff s using (staff_id)
         where e.case_id = k.case_id) as history
    from hb.staff_case k
    left join hb.staff a on a.staff_id = k.assigned_to
    left join hb.staff r on r.staff_id = k.resolved_by
    left join hb.appointment p using (appointment_id)
"""

# Latest known answer about the main policy of patient p.
COVERAGE = """
    left join hb.policy o on o.patient_id = p.patient_id and o.is_primary
    left join lateral (select result, checked_at from hb.coverage_check
      where policy_id = o.policy_id order by checked_at desc limit 1) c on true
"""


class Console:
    def __init__(self, db: Database, outbox: Outbox):
        self._db, self._outbox = db, outbox

    @staticmethod
    async def _log(c: AsyncConnection, user: StaffUser | None, action: str, result: str, *,
                   patient_id=None, case=None, search_type=None) -> None:
        """Same transaction as the access: if it cannot be recorded, nothing is shown."""
        await c.execute(
            "insert into hb.access_log "
            "(staff_id, role, action, patient_id, case_id, search_type, result) "
            "values (%s, %s, %s, %s, %s, %s, %s)",
            (user and user.staff_id, user and ",".join(sorted(user.roles)), action,
             patient_id, case, search_type, result),
        )

    async def log_denied(self, user: StaffUser | None, action: str) -> None:
        async def save() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                await self._log(c, user, action, "denied")
            return ok("saved")

        if (await guarded(save, writes=True)).technical_status != "ok":
            log.error("denied access not recorded action=%s", action)

    # Cases ------------------------------------------------------------------

    async def list_cases(self, user: StaffUser, type_: str | None, state: str) -> ToolResult:
        async def from_database() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                rows = await (await c.execute(
                    CASES + "where k.state = %s and (%s::text is null or k.type = %s) "
                    "order by k.priority desc, k.created_at limit 200", (state, type_, type_),
                )).fetchall()
                await self._log(c, user, "list_cases", "found" if rows else "none")
            return ok("found", cases=rows)

        saved = await guarded(from_database, writes=False)
        cases = saved.data.get("cases", [])
        sources = {"database": saved.technical_status, "callback_queue": "ok"}
        try:
            waiting = await self._outbox.callbacks()
        except (sqlite3.Error, TimeoutError):
            waiting, sources["callback_queue"] = [], "unavailable"
        if state == "open" and type_ in (None, "callback"):
            known = {str(case["case_id"]) for case in cases}
            extra = [_waiting(callback) for callback in waiting if callback["case_id"] not in known]
            if extra:
                log.info("callbacks shown from the queue staff_id=%s", user.staff_id)
            cases = cases + extra
        if set(sources.values()) == {"unavailable"}:
            return ToolResult(technical_status="unavailable", data={"sources": sources})
        return ok("found" if cases else "none", cases=cases, sources=sources)

    async def _change_case(self, user: StaffUser, action: str, case: UUID, change) -> ToolResult:
        async def run() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                await c.execute(
                    "select set_config('hb.staff_id', %s, true)", (user.staff_id,)
                )
                # The lock decides who comes first when two people act at once.
                row = await (await c.execute(
                    "select state, assigned_to::text, type, appointment_id "
                    "from hb.staff_case where case_id = %s for update", (case,)
                )).fetchone()
                if row is None:
                    result = "not_found"
                elif row["state"] == "resolved":
                    result = "already_resolved"
                else:
                    result = await change(c, row)
                found = None if row is None else case
                await self._log(c, user, action, result, case=found)
                current = await (await c.execute(
                    CASES + "where k.case_id = %s", (case,)
                )).fetchone()
            return ok(result, **({"case": current} if current else {}))

        return await guarded(run, writes=True)

    async def claim_case(self, user: StaffUser, case: UUID) -> ToolResult:
        async def change(c, row) -> str:
            if row["assigned_to"]:
                return "claimed" if row["assigned_to"] == user.staff_id else "already_claimed"
            await c.execute(
                "update hb.staff_case set assigned_to = %s, assigned_at = now() "
                "where case_id = %s", (user.staff_id, case),
            )
            return "claimed"

        return await self._change_case(user, "claim_case", case, change)

    async def release_case(self, user: StaffUser, case: UUID) -> ToolResult:
        # Anyone in support can release it: a case must not stay stuck when someone leaves.
        async def change(c, row) -> str:
            if not row["assigned_to"]:
                return "not_claimed"
            await c.execute(
                "update hb.staff_case set assigned_to = null, assigned_at = null "
                "where case_id = %s", (case,),
            )
            return "released"

        return await self._change_case(user, "release_case", case, change)

    async def resolve_case(self, user: StaffUser, case: UUID, outcome: str) -> ToolResult:
        async def change(c, row) -> str:
            if row["assigned_to"] not in (None, user.staff_id):
                return "already_claimed"
            try:
                async with c.transaction():
                    await c.execute(
                        "update hb.staff_case set state = 'resolved', outcome = %s, "
                        "resolved_by = %s, resolved_at = now() where case_id = %s",
                        (outcome, user.staff_id, case),
                    )
                    if row["type"] == "provisional":
                        if not await self._close_provisional(c, row["appointment_id"], outcome):
                            raise _Conflict
            except CheckViolation:
                return "invalid_outcome"
            except _Conflict:
                return "conflict"
            return "resolved"

        return await self._change_case(user, "resolve_case", case, change)

    @staticmethod
    async def _close_provisional(c: AsyncConnection, appointment_id, outcome: str) -> bool:
        appointment = await (await c.execute(
            "update hb.appointment set provisional = false, "
            "status = case when %s = 'cancelled' then 'cancelled' else status end "
            "where appointment_id = %s and status = 'booked' returning patient_id, call_ref",
            (outcome, appointment_id),
        )).fetchone()
        if appointment and outcome == "confirmed":
            await c.execute(
                "insert into hb.coverage_check (policy_id, call_ref, result, source) "
                "select policy_id, %s, 'active', 'staff' from hb.policy "
                "where patient_id = %s and is_primary",
                (appointment["call_ref"], appointment["patient_id"]),
            )
        return appointment is not None

    # Patients ---------------------------------------------------------------

    async def list_patients(
        self, user: StaffUser, search_type: SearchType | None, query: str | None,
        filter_: Filter | None, cursor: int,
    ) -> ToolResult:
        searches = {
            None: "true",
            "last_name": "starts_with(hb.norm(p.last_name), hb.norm(%(query)s))",
            "phone": "p.phone = '+1' || right(regexp_replace(%(query)s, '\\D', '', 'g'), 10)",
            "confirmation_number": "exists (select 1 from hb.appointment a where "
            "a.patient_id = p.patient_id and a.confirmation_number = upper(btrim(%(query)s)))",
        }
        filters = {
            None: "true",
            "open_cases": "open_cases > 0",
            "provisional": "exists (select 1 from hb.appointment a where "
            "a.patient_id = p.patient_id and a.status = 'booked' and a.provisional)",
            "coverage_problem": "coalesce(c.result, 'not_checked') not in ('active', 'not_checked')",
        }

        async def run() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                rows = await (await c.execute(
                    "select p.patient_id, p.first_name, p.last_name, p.language, "
                    "  coalesce(c.result, 'not_checked') as coverage, open_cases, "
                    "  (select min(lower(during)) from hb.appointment a where "
                    "   a.patient_id = p.patient_id and status = 'booked' and lower(during) > now()"
                    "  ) as next_appointment "
                    f"from hb.patient p {COVERAGE} "
                    "cross join lateral (select count(*) as open_cases from hb.staff_case k "
                    "  where k.patient_id = p.patient_id and k.state = 'open') n "
                    f"where {searches[search_type]} and {filters[filter_]} "
                    "order by hb.norm(p.last_name), hb.norm(p.first_name), p.patient_id "
                    "limit %(limit)s offset %(cursor)s",
                    {"query": query, "limit": PAGE + 1, "cursor": cursor},
                )).fetchall()
                await self._log(c, user, "list_patients", "found" if rows else "none",
                                search_type=search_type)
            if not rows:
                return ok("none")
            following = cursor + PAGE if len(rows) > PAGE else None
            return ok("found", patients=rows[:PAGE], next_cursor=following)

        return await guarded(run, writes=False)

    async def get_patient(self, user: StaffUser, patient_id: UUID) -> ToolResult:
        parts = {
            "policies": "select y.name as payer, y.accepted, o.is_primary, "
            "  case when length(o.member_id) > 4 then right(o.member_id, 4) end as member_id_last4, "
            "  coalesce(c.result, 'not_checked') as coverage, c.checked_at, c.source "
            "from hb.policy o join hb.payer y using (payer_id) left join lateral "
            "  (select result, checked_at, source from hb.coverage_check "
            "   where policy_id = o.policy_id order by checked_at desc limit 1) c on true "
            "where o.patient_id = %s order by o.is_primary desc",
            "appointments": "select confirmation_number, lower(during) as start, visit_type, "
            "  status, provisional, v.name as provider from hb.appointment "
            "join hb.provider v using (provider_id) where patient_id = %s order by during desc",
            "cases": CASES + "where k.patient_id = %s order by k.created_at desc",
            "conversations": "select call_ref, channel, started_at, ended_at, outcome "
            "from hb.conversation where patient_id = %s order by started_at desc",
            "consents": "select kind, granted, recorded_at from hb.consent "
            "join hb.conversation using (call_ref) where patient_id = %s order by recorded_at desc",
        }

        async def run() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                patient = await (await c.execute(
                    "select patient_id, first_name, last_name, dob, zip, phone, language "
                    "from hb.patient where patient_id = %s", (patient_id,),
                )).fetchone()
                if patient:
                    for name, sql in parts.items():
                        patient[name] = await (await c.execute(sql, (patient_id,))).fetchall()
                result = "found" if patient else "not_found"
                await self._log(c, user, "get_patient", result, patient_id=patient_id)
            return ok(result, **({"patient": patient} if patient else {}))

        return await guarded(run, writes=False)


class _Conflict(Exception):
    pass


def _waiting(callback: dict) -> dict:
    """A callback that has not reached the database yet: visible, but not claimable."""
    return {
        **callback, "type": "callback", "state": "open", "verified": False,
        "priority": "urgent" if callback["reason"] == "possible_emergency" else "normal",
        "assigned_to": None, "history": [], "waiting_for_database": True,
    }
