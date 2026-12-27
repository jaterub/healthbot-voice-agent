"""Operations of the data contracts (v2) that the first release needs."""
import logging
import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.errors import ExclusionViolation, UniqueViolation
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from healthbot.contracts import InvalidArguments, ToolResult
from healthbot.data.insurer import Insurer
from healthbot.data.outages import guarded
from healthbot.data.outbox import Outbox, case_id
from healthbot.db import Database

log = logging.getLogger(__name__)
CLINIC_TIME = ZoneInfo("America/New_York")
ADULT_AGE = 18
# Rule of the clinic: from 2 hours to 60 days ahead.
BOOKABLE = "lower(during) between now() + interval '2 hours' and now() + interval '60 days'"

Reason = Literal[
    "no_insurance", "third_party", "minor", "payer_not_accepted", "coverage_inactive",
    "coverage_not_found", "coverage_multiple", "coverage_unavailable", "possible_duplicate",
    "identity_failed", "person_requested", "clinical_question", "distress",
    "possible_emergency", "tool_down", "other",
]
TRIED = {"identity", "enrollment", "coverage", "booking", "change", "cancellation",
         "correction", "clinic_question", "none"}
MISSING = {"identity", "coverage", "appointment", "correction", "answer", "contact_only"}


def _phone(value: Any) -> Any:
    digits = re.sub(r"\D", "", str(value))
    return "+1" + digits.removeprefix("1") if len(digits) in (10, 11) else value


def _known(allowed: set[str]) -> BeforeValidator:
    return BeforeValidator(lambda values: sorted(allowed.intersection(values or ())))


Phone = Annotated[str, BeforeValidator(_phone), Field(pattern=r"^\+1\d{10}$")]
Language = Literal["en", "es"]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")]
Key = Annotated[str, Field(min_length=1, max_length=100)]


# Up to 4 times per day, spread over the day, in the first 5 days with openings.
SLOTS = f"""
    with free as (
      select distinct on (lower(during)) slot_id, lower(during) as start, name as provider,
        (lower(during) at time zone %(zone)s)::date as day
      from hb.slot s join hb.provider using (provider_id)
      where visit_type = %(type)s and {BOOKABLE}
        and (lower(during) at time zone %(zone)s)::date between %(first)s and %(last)s
        and not exists (select 1 from hb.appointment a where a.status = 'booked'
          and a.provider_id = s.provider_id and a.during && s.during)
      order by lower(during), provider_id
    ), parts as (
      select *, dense_rank() over (order by day) as day_number,
        ntile(4) over (partition by day order by start) as part
      from free
    )
    select distinct on (day, part) slot_id, start, provider
    from parts where day_number <= 5 order by day, part, start
"""


class Args(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class NoArgs(Args):
    pass


class RecordConsent(Args):
    kind: Literal["data_use", "sms"]
    granted: bool


class EnrollPatient(Args):
    first_name: Name
    last_name: Name
    dob: date
    zip: str = Field(pattern=r"^\d{5}$")
    phone: Phone
    language: Language
    payer: Name
    member_id: Annotated[
        str,
        BeforeValidator(lambda v: re.sub(r"[\s-]", "", str(v)).upper()),
        Field(pattern=r"^[A-Z0-9]{1,40}$"),
    ]
    key: Key


class DateRange(Args):
    from_: date | None = Field(None, alias="from")
    to: date | None = None


class FindSlots(Args):
    range: DateRange = DateRange()
    visit_type: Literal["first", "follow_up"]


class BookAppointment(Args):
    slot_id: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    key: Key


class RequestCallback(Args):
    permission: bool
    reason: Reason
    language: Language
    name: Name | None = None
    phone: Phone | None = None
    # Unknown values are dropped, not saved or logged, and the callback goes ahead.
    tried: Annotated[list[str], _known(TRIED)] = []
    missing: Annotated[list[str], _known(MISSING)] = []

    @model_validator(mode="before")
    @classmethod
    def no_contact_without_permission(cls, args: dict) -> dict:
        """Nothing about a patient who refused is even looked at."""
        if args.get("permission") is not True:
            return {k: v for k, v in args.items() if k not in ("name", "phone")}
        # Without a phone nobody can call. "" fails the check of each field.
        return {"name": "", "phone": ""} | args


def ok(result: str, **data) -> ToolResult:
    return ToolResult(technical_status="ok", business_result=result, data=data)


UNAVAILABLE = ToolResult(technical_status="unavailable")
UNCONFIRMED = ToolResult(technical_status="unconfirmed")


class PostgresTools:
    """The ToolPort that conversations use."""

    def __init__(self, db: Database, outbox: Outbox, insurer: Insurer):
        self._db, self._outbox, self._insurer = db, outbox, insurer
        # name: (arguments, method, blocked by an emergency)
        self._in_order = {
            "record_consent": (RecordConsent, self._record_consent, False),
            "find_slots": (FindSlots, self._find_slots, False),
            "enroll_patient": (EnrollPatient, self._enroll_patient, True),
            "book_appointment": (BookAppointment, self._book_appointment, True),
        }
        # These two work without the database and never wait for another operation.
        self._always = {
            "flag_emergency": (NoArgs, self._flag_emergency),
            "request_callback": (RequestCallback, self._request_callback),
        }

    async def call(self, name: str, args: dict[str, Any], call_ref: str) -> ToolResult:
        if name in self._always:
            model, method = self._always[name]
            return await method(self._parse(model, args), call_ref)

        model, method, blockable = self._in_order[name]
        parsed = self._parse(model, args)

        async def in_order() -> ToolResult:
            async with self._db.call_lock(call_ref):
                return await method(parsed, call_ref)

        if not blockable:
            return await guarded(in_order, writes=name != "find_slots")

        # An emergency can arrive at any moment: look before writing and again before
        # answering. Without being able to look, nothing is written or confirmed.
        if (marked := await self._marked(call_ref)) is None:
            return UNAVAILABLE
        if marked:
            return ok("emergency_blocked")
        result = await guarded(in_order, writes=True)
        if (marked := await self._marked(call_ref)) is None:
            return UNCONFIRMED
        return ok("emergency_blocked") if marked else result

    @staticmethod
    def _parse(model: type[Args], args: dict[str, Any]) -> Args:
        try:
            return model.model_validate(args)
        except ValidationError as error:
            fields = {str(e["loc"][0]) for e in error.errors() if e["loc"]}
        raise InvalidArguments(*sorted(fields))

    async def _marked(self, call_ref: str) -> bool | None:
        try:
            return await self._outbox.has_emergency(call_ref)
        except (sqlite3.Error, TimeoutError):
            log.error("outbox unavailable call_ref=%s", call_ref)
            return None

    # Conversation -----------------------------------------------------------

    @staticmethod
    async def _conversation(c: AsyncConnection, call_ref: str) -> dict:
        """Creates the row if needed and locks it, so an emergency mark that arrives
        during a write waits for it and then finds what was written."""
        await c.execute(
            "insert into hb.conversation (call_ref) values (%s) on conflict do nothing",
            (call_ref,),
        )
        return await (await c.execute(
            "select patient_id, emergency_at from hb.conversation "
            "where call_ref = %s for update", (call_ref,),
        )).fetchone()

    async def _record_consent(self, args: RecordConsent, call_ref: str) -> ToolResult:
        async with self._db.transaction("hb_agent") as c:
            await self._conversation(c, call_ref)
            await c.execute(
                "insert into hb.consent (call_ref, kind, granted) values (%s, %s, %s) "
                "on conflict (call_ref, kind) "
                "do update set granted = excluded.granted, recorded_at = now()",
                (call_ref, args.kind, args.granted),
            )
        return ok("saved")

    async def _flag_emergency(self, _: NoArgs, call_ref: str) -> ToolResult:
        marked = False
        try:
            await self._outbox.mark_emergency(call_ref)
            marked = True
        except (sqlite3.Error, TimeoutError):
            log.error("emergency mark not in outbox call_ref=%s", call_ref)
        saved = await guarded(lambda: self._save_emergency(call_ref), writes=True)
        if saved.technical_status == "ok":
            if marked:
                await self._quietly(self._outbox.emergency_copied(call_ref))
            return saved
        log.error("emergency mark not in database call_ref=%s", call_ref)
        return ok("flagged") if marked else UNAVAILABLE

    async def _save_emergency(self, call_ref: str) -> ToolResult:
        async with self._db.transaction("hb_agent") as c:
            conversation = await self._conversation(c, call_ref)
            await c.execute(
                "update hb.conversation set emergency_at = coalesce(emergency_at, now()), "
                "outcome = 'emergency' where call_ref = %s", (call_ref,),
            )
            await self._open_case(
                c, call_ref, "handoff", "possible_emergency", conversation["patient_id"]
            )
        return ok("flagged")

    @staticmethod
    async def _open_case(
        c: AsyncConnection, call_ref: str, type_: str, reason: str, patient_id=None,
        *, name=None, phone=None, language=None, appointment_id=None, tried=(), missing=(),
        created_at=None,
    ) -> None:
        # A verified patient's own details win over what somebody typed.
        await c.execute(
            """
            insert into hb.staff_case (case_id, type, reason, call_ref, patient_id,
              appointment_id, language, contact_name, phone, verified, tried, missing, created_at)
            select %(id)s, %(type)s, %(reason)s, v.call_ref, %(patient)s, %(appointment)s,
              coalesce(p.language, %(language)s, v.language),
              coalesce(p.first_name || ' ' || p.last_name, %(name)s), coalesce(p.phone, %(phone)s),
              p.patient_id is not null, %(tried)s, %(missing)s,
              coalesce(%(created_at)s::timestamptz, now())
            from hb.conversation v left join hb.patient p on p.patient_id = %(patient)s
            where v.call_ref = %(call_ref)s
            on conflict do nothing
            """,
            {
                "id": case_id(call_ref, type_, reason, appointment_id or phone), "type": type_, "reason": reason,
                "patient": patient_id, "appointment": appointment_id, "language": language,
                "name": name, "phone": phone, "tried": list(tried), "missing": list(missing),
                "created_at": created_at, "call_ref": call_ref,
            },
        )

    # New patients -----------------------------------------------------------

    async def _enroll_patient(self, args: EnrollPatient, call_ref: str) -> ToolResult:
        """Opens no case: the callback needs its own permission, so the graph asks for it.
        `data.reason` is for that callback. The patient must not hear "possible_duplicate"."""
        async with self._db.transaction("hb_agent") as c:
            early, payer_id = await self._before_insurer(c, args, call_ref)
        if early:
            return early
        # The insurer can be slow: no transaction stays open while it answers.
        coverage = await self._insurer.check(payer_id, args.member_id, args.last_name, args.dob)

        async with self._db.transaction("hb_agent") as c:
            if (await self._conversation(c, call_ref))["emergency_at"]:
                return ok("emergency_blocked")
            if coverage not in ("active", "unavailable"):
                return await self._enrolled(c, args, call_ref, coverage)
            try:
                async with c.transaction():
                    patient_id = await self._save_patient(c, args, call_ref, payer_id, coverage)
            except UniqueViolation:  # someone else enrolled them, or owns that policy
                return ok("needs_review", reason="possible_duplicate")
            result = "active" if coverage == "active" else "coverage_pending"
            return await self._enrolled(c, args, call_ref, result, patient_id)

    async def _before_insurer(
        self, c: AsyncConnection, args: EnrollPatient, call_ref: str
    ) -> tuple[ToolResult | None, str | None]:
        conversation = await self._conversation(c, call_ref)
        if conversation["emergency_at"]:
            return ok("emergency_blocked"), None
        consent = await (await c.execute(
            "select granted from hb.consent where call_ref = %s and kind = 'data_use'",
            (call_ref,),
        )).fetchone()
        if not (consent and consent["granted"]):
            return ok("no_consent"), None

        previous = await (await c.execute(
            "select result, call_ref from hb.enrollment where key = %s", (args.key,)
        )).fetchone()
        if previous:
            if previous["call_ref"] != call_ref:
                raise InvalidArguments("key")
            return self._enrollment_result(previous["result"]), None

        today = datetime.now(CLINIC_TIME).date()
        if args.dob > today:
            raise InvalidArguments("dob")
        age = today.year - args.dob.year - (
            (today.month, today.day) < (args.dob.month, args.dob.day)
        )
        if age < ADULT_AGE:
            return ok("needs_review", reason="minor"), None
        payer = await (await c.execute(
            "select payer_id, accepted from hb.payer "
            "where hb.norm(name) = hb.norm(%(payer)s) or payer_id = %(payer)s",
            {"payer": args.payer},
        )).fetchone()
        if payer is None:  # perhaps misheard: a person looks at it
            return ok("needs_review", reason="other"), None
        if not payer["accepted"]:
            return await self._enrolled(c, args, call_ref, "payer_not_accepted"), None
        duplicate = await (await c.execute(
            "select 1 from hb.patient where hb.norm(first_name) = hb.norm(%s) "
            "and hb.norm(last_name) = hb.norm(%s) and dob = %s",
            (args.first_name, args.last_name, args.dob),
        )).fetchone()
        if duplicate:
            return ok("needs_review", reason="possible_duplicate"), None
        return None, payer["payer_id"]

    async def _save_patient(self, c, args: EnrollPatient, call_ref, payer_id, coverage):
        patient_id = (await (await c.execute(
            "insert into hb.patient (first_name, last_name, dob, zip, phone, language) "
            "values (%s, %s, %s, %s, %s, %s) returning patient_id",
            (args.first_name, args.last_name, args.dob, args.zip, args.phone, args.language),
        )).fetchone())["patient_id"]
        policy_id = (await (await c.execute(
            "insert into hb.policy (patient_id, payer_id, member_id) values (%s, %s, %s) "
            "returning policy_id", (patient_id, payer_id, args.member_id),
        )).fetchone())["policy_id"]
        await c.execute(
            "insert into hb.coverage_check (policy_id, call_ref, result, source) "
            "values (%s, %s, %s, %s)", (policy_id, call_ref, coverage, self._insurer.source),
        )
        await c.execute(
            "update hb.conversation set patient_id = %s, language = %s where call_ref = %s",
            (patient_id, args.language, call_ref),
        )
        return patient_id

    async def _enrolled(self, c, args, call_ref, result, patient_id=None) -> ToolResult:
        await c.execute(
            "insert into hb.enrollment (key, call_ref, result, patient_id) "
            "values (%s, %s, %s, %s)", (args.key, call_ref, result, patient_id),
        )
        return self._enrollment_result(result)

    @staticmethod
    def _enrollment_result(result: str) -> ToolResult:
        if result == "coverage_pending":  # enrolled, but the insurer did not answer
            return ToolResult(technical_status="unavailable", data={"coverage": "pending"})
        reason = {"active": None, "payer_not_accepted": result}.get(result, f"coverage_{result}")
        return ok(result, **({"reason": reason} if reason else {}))

    # Appointments -----------------------------------------------------------

    async def _find_slots(self, args: FindSlots, call_ref: str) -> ToolResult:
        first = args.range.from_ or datetime.now(CLINIC_TIME).date()
        last = args.range.to or first + timedelta(days=14)
        async with self._db.transaction("hb_agent") as c:
            rows = await (await c.execute(
                SLOTS, {"zone": CLINIC_TIME.key, "type": args.visit_type, "first": first, "last": last}
            )).fetchall()
        slots = [
            {"slot_id": str(r["slot_id"]), "start": _local(r["start"]), "provider": r["provider"]}
            for r in rows
        ]
        return ok("found", slots=slots) if slots else ok("none")

    async def _book_appointment(self, args: BookAppointment, call_ref: str) -> ToolResult:
        async with self._db.transaction("hb_agent") as c:
            conversation = await self._conversation(c, call_ref)
            if conversation["emergency_at"]:
                return ok("emergency_blocked")
            previous = await (await c.execute(
                "select call_ref, slot_id, status from hb.appointment where key = %s", (args.key,)
            )).fetchone()
            if previous:
                same = (
                    previous["call_ref"] == call_ref and str(previous["slot_id"]) == args.slot_id
                    and previous["status"] == "booked"
                )
                return await self._booked(c, args.key) if same else ok("key_conflict")

            patient_id = conversation["patient_id"]
            if patient_id is None:
                return ok("not_verified")
            coverage = await (await c.execute(
                "select k.result, y.accepted from hb.policy p join hb.payer y using (payer_id) "
                "left join lateral (select result from hb.coverage_check "
                "  where policy_id = p.policy_id and call_ref = %s "
                "  order by checked_at desc limit 1) k on true "
                "where p.patient_id = %s and p.is_primary", (call_ref, patient_id),
            )).fetchone()
            if coverage and not coverage["accepted"]:
                return ok("payer_not_accepted")
            if not coverage or coverage["result"] not in ("active", "unavailable"):
                return ok("coverage_not_ok")
            provisional = coverage["result"] == "unavailable"

            slot = await (await c.execute(
                f"select provider_id from hb.slot where slot_id = %s and {BOOKABLE}",
                (args.slot_id,),
            )).fetchone()
            if slot is None:
                return ok("slot_taken")
            # One booking at a time per provider: two at once could end in a deadlock.
            await c.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 1))", (slot["provider_id"],)
            )
            try:
                async with c.transaction():
                    appointment = await (await c.execute(
                        "insert into hb.appointment (patient_id, slot_id, provider_id, "
                        "  visit_type, during, provisional, call_ref, key) "
                        "select %s, slot_id, provider_id, visit_type, during, %s, %s, %s "
                        "from hb.slot where slot_id = %s returning appointment_id",
                        (patient_id, provisional, call_ref, args.key, args.slot_id),
                    )).fetchone()
            except ExclusionViolation:
                return ok("slot_taken")
            except UniqueViolation:
                return ok("key_conflict")
            if provisional:
                await self._open_case(
                    c, call_ref, "provisional", "coverage_unavailable", patient_id,
                    appointment_id=appointment["appointment_id"], missing=["coverage"],
                )
            await c.execute(
                "update hb.conversation set outcome = 'resolved' "
                "where call_ref = %s and outcome = 'abandoned'", (call_ref,),
            )
            return await self._booked(c, args.key)

    @staticmethod
    async def _booked(c: AsyncConnection, key: str) -> ToolResult:
        row = await (await c.execute(
            "select confirmation_number, lower(during) as start, name as provider, provisional "
            "from hb.appointment join hb.provider using (provider_id) where key = %s", (key,)
        )).fetchone()
        return ok("booked", **row | {"start": _local(row["start"])})

    # Callbacks --------------------------------------------------------------

    async def _request_callback(self, args: RequestCallback, call_ref: str) -> ToolResult:
        if not args.permission:
            return ok("no_permission")
        if await self._marked(call_ref):  # the form does not know it, and support must see it first
            args.reason = "possible_emergency"
        callback = args.model_dump(exclude={"permission"}) | {
            "case_id": case_id(call_ref, "callback", args.reason, args.phone), "call_ref": call_ref,
        }
        try:
            await self._outbox.add_callback(callback)
        except (sqlite3.Error, TimeoutError):
            log.error("callback not in outbox call_ref=%s", call_ref)
            # Last chance: straight to the database, or no promise is made.
            return await guarded(lambda: self._save_callback(callback), writes=True)
        await self._copy_callback(callback)
        return ok("saved")

    async def _save_callback(self, callback: dict) -> ToolResult:
        async with self._db.transaction("hb_agent") as c:
            conversation = await self._conversation(c, callback["call_ref"])
            await self._open_case(
                c, callback["call_ref"], "callback", callback["reason"],
                conversation["patient_id"], name=callback["name"], phone=callback["phone"],
                language=callback["language"], tried=callback["tried"],
                missing=callback["missing"], created_at=callback.get("created_at"),
            )
            await c.execute(
                "update hb.conversation set outcome = 'callback' "
                "where call_ref = %s and outcome in ('abandoned', 'resolved')",
                (callback["call_ref"],),
            )
        return ok("saved")

    async def _copy_callback(self, callback: dict) -> bool:
        saved = await guarded(lambda: self._save_callback(callback), writes=True)
        if saved.technical_status != "ok":
            return False
        await self._quietly(self._outbox.callback_copied(callback["case_id"]))
        return True

    async def copy_pending(self) -> None:
        """Brings to the database what was kept outside it. Repeating it is safe."""
        for call_ref, _ in await self._outbox.pending_emergencies():
            if (await self._flag_emergency(NoArgs(), call_ref)).technical_status != "ok":
                return
        for callback in await self._outbox.callbacks():
            await self._copy_callback(callback)  # one that fails must not hold back the rest

    @staticmethod
    async def _quietly(step) -> None:
        """For housekeeping that `copy_pending` will repeat if it fails."""
        try:
            await step
        except (sqlite3.Error, TimeoutError):
            log.error("outbox unavailable")


def _local(moment: datetime) -> str:
    return moment.astimezone(CLINIC_TIME).isoformat()
