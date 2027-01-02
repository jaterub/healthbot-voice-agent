"""Calls over the graph, and the work that teams do on them: reviews, issues and messages."""
import re
from uuid import UUID

from healthbot.access import StaffUser
from healthbot.contracts import ToolResult
from healthbot.data.operations import ok
from healthbot.data.outages import guarded
from healthbot.db import Database

PAGE = 50
HIDDEN = "•••••"
WITHHELD = "[hidden until the patient's details are known]"
NUMBERS = re.compile(r"\+?\d[\d\s().-]{2,}\d|\b[0-9A-F]{8}\b")  # phones, zip codes, years and confirmation numbers
YEAR = re.compile(r"\b(?:19|20)\d\d\b")
CONTACT = re.compile(r"(?:\d[\s().-]{0,2}){9}\d|\S+@\S+\.\S+")

CALL = """
    select r.run_id, r.call_ref, r.started_at, r.ended_at, r.status, r.graph_version, r.incomplete,
      coalesce(v.language, 'en') as language,
      case when r.status = 'running' then 'live'
           when exists (select 1 from hb.appointment a where a.call_ref = r.call_ref and a.provisional) then 'provisional'
           when exists (select 1 from hb.appointment a where a.call_ref = r.call_ref) then 'booked'
           else coalesce(r.result, 'abandoned') end as outcome,
      (select k.reason from hb.staff_case k where k.call_ref = r.call_ref order by k.created_at limit 1) as reason,
      exists (select 1 from hb.review w where w.call_ref = r.call_ref and w.verdict = 'problem') as has_problem,
      (select count(*) from hb.issue i where i.call_ref = r.call_ref and i.state = 'open') as open_issues
    from hb.run r left join hb.conversation v using (call_ref)
    where r.origin = 'chat'
"""
ISSUE = """
    select i.*, c.display_name as created_by_name, a.display_name as assigned_name, r.display_name as resolved_by_name,
      (select count(*) from hb.team_message m where m.issue_id = i.issue_id) as messages
    from hb.issue i join hb.staff c on c.staff_id = i.created_by
    left join hb.staff a on a.staff_id = i.assigned_to
    left join hb.staff r on r.staff_id = i.resolved_by
"""
THREAD = """
    select m.team_message_id, m.node, m.body, m.at, s.display_name as by
    from hb.team_message m join hb.staff s using (staff_id)
"""
# Nodes in the order each call first reached them, without repeating any.
FIRST_VISITS = """
    with visit as (
      select s.run_id, s.node, min(s.seq) as seq from hb.run_step s join hb.run r using (run_id)
      where r.origin = 'chat' and r.started_at > now() - %(days)s * interval '1 day' group by 1, 2
    )
"""


def hide(text: str, private: list[str], patient: bool = False) -> str:
    if patient and YEAR.search(text):
        return HIDDEN  # a birth date, written in whatever way
    for value in sorted(private, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", HIDDEN, text, flags=re.IGNORECASE)
    return NUMBERS.sub(HIDDEN, text)


class Calls:
    def __init__(self, db: Database):
        self._db = db

    async def _read(self, query) -> ToolResult:
        async def run() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                return await query(c)

        return await guarded(run, writes=False)

    async def _write(self, change) -> ToolResult:
        async def run() -> ToolResult:
            async with self._db.transaction("hb_console") as c:
                return await change(c)

        return await guarded(run, writes=True)

    # Calls --------------------------------------------------------------------

    async def list_calls(self, outcome: str | None, before: str | None) -> ToolResult:
        async def query(c) -> ToolResult:
            rows = await (await c.execute(
                f"select * from ({CALL}) x where (%(outcome)s::text is null or outcome = %(outcome)s) "
                "and (%(before)s::timestamptz is null or started_at < %(before)s) "
                "order by started_at desc limit %(limit)s",
                {"outcome": outcome, "before": before, "limit": PAGE + 1},
            )).fetchall()
            more = rows[PAGE - 1]["started_at"] if len(rows) > PAGE else None
            return ok("found" if rows else "none", calls=rows[:PAGE], next_before=more)

        return await self._read(query)

    async def get_call(self, user: StaffUser, call_ref: UUID) -> ToolResult:
        """Only support reads what the patient wrote as it is, and that leaves a trace."""
        ref, support = str(call_ref), "support" in user.roles

        async def query(c) -> ToolResult:
            async def rows(sql: str) -> list[dict]:
                return await (await c.execute(sql, (ref,))).fetchall()

            found = await rows(f"{CALL} and r.call_ref = %s order by r.started_at desc limit 1")
            if not found:
                return ok("not_found")
            [call] = found
            call["steps"] = await (await c.execute(
                "select * from hb.run_step where run_id = %s order by seq", (call["run_id"],))).fetchall()
            call["messages"] = await rows(
                "select turn, author, body, at from hb.message where call_ref = %s order by message_id")
            call["reviews"] = await rows(
                "select node, verdict, display_name as by, reviewed_at from hb.review "
                "join hb.staff on staff_id = reviewed_by where call_ref = %s")
            call["issues"] = await rows(f"{ISSUE} where i.call_ref = %s order by i.issue_id desc")
            call["threads"] = await rows(f"{THREAD} where m.call_ref = %s order by m.team_message_id")
            call["text_hidden"] = not support
            if support:
                # The page reads a live call again every few seconds: one trace every ten minutes is enough.
                await c.execute(
                    "insert into hb.access_log (staff_id, role, action, call_ref, result) "
                    "select %(staff)s, %(role)s, 'get_call', %(ref)s, 'found' where not exists "
                    "(select 1 from hb.access_log where staff_id = %(staff)s and call_ref = %(ref)s "
                    " and at > now() - interval '10 minutes')",
                    {"staff": user.staff_id, "role": ",".join(sorted(user.roles)), "ref": ref})
            else:
                private = [row["value"] for row in await rows(
                    "select value from hb.private_value where call_ref = %s")]
                for message in call["messages"]:
                    # Until the details are known there is nothing to look for, so nothing is shown.
                    withheld = not private and message["author"] == "patient"
                    message["body"] = WITHHELD if withheld else hide(
                        message["body"], private, message["author"] == "patient")
            return ok("found", call=call)

        return await self._read(query)

    async def traffic(self, days: int) -> ToolResult:
        async def query(c) -> ToolResult:
            async def rows(sql: str) -> list[dict]:
                return await (await c.execute(sql, {"days": days})).fetchall()

            recent = "r.origin = 'chat' and r.started_at > now() - %(days)s * interval '1 day'"
            return ok(
                "found",
                outcomes=await rows(
                    f"select outcome, count(*) as calls from ({CALL}) x "
                    "where started_at > now() - %(days)s * interval '1 day' group by 1 order by 2 desc"),
                phases=await rows(
                    "select phase_to as phase, count(distinct s.run_id) as calls from hb.run_step s "
                    f"join hb.run r using (run_id) where {recent} group by 1"),
                nodes=await rows(
                    "select node, count(distinct s.run_id) as calls, "
                    "percentile_cont(0.5) within group (order by duration_ms) as p50_ms, "
                    "percentile_cont(0.95) within group (order by duration_ms) as p95_ms "
                    f"from hb.run_step s join hb.run r using (run_id) where {recent} group by 1"),
                results=await rows(
                    "select node, coalesce(business_result, technical_status) as result, "
                    "count(distinct s.run_id) as calls from hb.run_step s join hb.run r using (run_id) "
                    f"where {recent} group by 1, 2 order by 3 desc"),
                edges=await rows(
                    FIRST_VISITS + "select source, target, count(*) as calls from (select "
                    "lag(node) over (partition by run_id order by seq) as source, node as target from visit) e "
                    "where source is not null group by 1, 2"),
            )

        return await self._read(query)

    # Work between teams -------------------------------------------------------

    @staticmethod
    async def _has_patient_data(c, text: str) -> bool:
        """A help, not a guarantee: it knows phones, emails and the patients on record."""
        if CONTACT.search(text):
            return True
        row = await (await c.execute(
            "select exists (select 1 from hb.patient where "
            "  strpos(hb.norm(%(text)s), hb.norm(first_name || ' ' || last_name)) > 0) "
            "or exists (select 1 from hb.staff_case where contact_name ~ '\\S\\s+\\S' "
            "  and strpos(hb.norm(%(text)s), hb.norm(contact_name)) > 0) "
            "or exists (select 1 from hb.policy where length(member_id) > 3 "
            "  and strpos(upper(%(text)s), member_id) > 0) as found", {"text": text})).fetchone()
        return row["found"]

    @staticmethod
    async def _passed(c, call_ref: str, node: str) -> bool:
        return await (await c.execute(
            "select 1 from hb.run_step join hb.run r using (run_id) "
            "where r.origin = 'chat' and r.call_ref = %s and node = %s limit 1", (call_ref, node))).fetchone() is not None

    async def review(self, user: StaffUser, call_ref: UUID, node: str, verdict: str) -> ToolResult:
        async def change(c) -> ToolResult:
            if not await self._passed(c, str(call_ref), node):
                return ok("not_found")
            await c.execute(
                "insert into hb.review (call_ref, node, verdict, reviewed_by) values (%s, %s, %s, %s) "
                "on conflict (call_ref, node) do update set verdict = excluded.verdict, "
                "reviewed_by = excluded.reviewed_by, reviewed_at = now()", (str(call_ref), node, verdict, user.staff_id))
            return ok("saved")

        return await self._write(change)

    async def write_on_node(self, user: StaffUser, call_ref: UUID, node: str, body: str) -> ToolResult:
        async def change(c) -> ToolResult:
            if not await self._passed(c, str(call_ref), node):
                return ok("not_found")
            if await self._has_patient_data(c, body):
                return ok("blocked_personal_data")
            await c.execute(
                "insert into hb.team_message (call_ref, node, staff_id, body) values (%s, %s, %s, %s)",
                (str(call_ref), node, user.staff_id, body))
            return ok("posted")

        return await self._write(change)

    async def list_issues(self, state: str) -> ToolResult:
        async def query(c) -> ToolResult:
            rows = await (await c.execute(
                f"{ISSUE} where i.state = %s order by (i.priority = 'high') desc, i.issue_id desc limit 200",
                (state,))).fetchall()
            return ok("found" if rows else "none", issues=rows)

        return await self._read(query)

    async def get_issue(self, issue_id: int) -> ToolResult:
        async def query(c) -> ToolResult:
            issue = await (await c.execute(f"{ISSUE} where i.issue_id = %s", (issue_id,))).fetchone()
            if issue is None:
                return ok("not_found")
            issue["thread"] = await (await c.execute(
                f"{THREAD} where m.issue_id = %s order by m.team_message_id", (issue_id,))).fetchall()
            return ok("found", issue=issue)

        return await self._read(query)

    async def create_issue(
        self, user: StaffUser, kind: str, title: str, priority: str, call_ref: UUID | None, node: str | None,
    ) -> ToolResult:
        async def change(c) -> ToolResult:
            if call_ref and not (node and await self._passed(c, str(call_ref), node)):
                return ok("not_found")
            if await self._has_patient_data(c, title):
                return ok("blocked_personal_data")
            row = await (await c.execute(
                "insert into hb.issue (kind, title, priority, call_ref, node, created_by) "
                "values (%s, %s, %s, %s, %s, %s) returning issue_id",
                (kind, title, priority, call_ref and str(call_ref), node, user.staff_id))).fetchone()
            return ok("created", issue_id=row["issue_id"])

        return await self._write(change)

    async def write_on_issue(self, user: StaffUser, issue_id: int, body: str) -> ToolResult:
        async def change(c) -> ToolResult:
            if not await (await c.execute("select 1 from hb.issue where issue_id = %s", (issue_id,))).fetchone():
                return ok("not_found")
            if await self._has_patient_data(c, body):
                return ok("blocked_personal_data")
            await c.execute("insert into hb.team_message (issue_id, staff_id, body) values (%s, %s, %s)",
                            (issue_id, user.staff_id, body))
            return ok("posted")

        return await self._write(change)

    async def _change_issue(self, issue_id: int, decide) -> ToolResult:
        async def change(c) -> ToolResult:
            row = await (await c.execute(
                "select state, assigned_to::text from hb.issue where issue_id = %s for update", (issue_id,))).fetchone()
            if row is None:
                return ok("not_found")
            return ok("already_resolved" if row["state"] == "resolved" else await decide(c, row["assigned_to"]))

        return await self._write(change)

    async def claim_issue(self, user: StaffUser, issue_id: int) -> ToolResult:
        async def decide(c, owner) -> str:
            if owner:
                return "claimed" if owner == user.staff_id else "already_claimed"
            await c.execute("update hb.issue set assigned_to = %s where issue_id = %s", (user.staff_id, issue_id))
            return "claimed"

        return await self._change_issue(issue_id, decide)

    async def release_issue(self, user: StaffUser, issue_id: int) -> ToolResult:
        async def decide(c, owner) -> str:
            await c.execute("update hb.issue set assigned_to = null where issue_id = %s", (issue_id,))
            return "released"

        return await self._change_issue(issue_id, decide)

    async def resolve_issue(self, user: StaffUser, issue_id: int, outcome: str) -> ToolResult:
        async def decide(c, owner) -> str:
            if owner not in (None, user.staff_id):
                return "already_claimed"
            await c.execute(
                "update hb.issue set state = 'resolved', outcome = %s, resolved_by = %s, resolved_at = now() "
                "where issue_id = %s", (outcome, user.staff_id, issue_id))
            return "resolved"

        return await self._change_issue(issue_id, decide)
