"""In-memory clinic for use cases and tests. It never touches the database."""

from datetime import date
from typing import Any

from healthbot.contracts import InvalidArguments, ToolResult

INSURERS = {"Demo Health": True, "Sample Care": True, "Test Mutual": False}  # name -> accepted
MEMBERS = {"DH1001": "active", "SC1002": "active", "DH1003": "inactive", "SC1004": "multiple", "DH1005": "unavailable"}
SLOTS = [
    {"slot_id": "s1", "start": "2027-01-11T09:20:00-05:00", "provider": "Dr. Demo"},
    {"slot_id": "s2", "start": "2027-01-12T15:20:00-05:00", "provider": "Dr. Sample"},
]


def ok(result: str, **data: Any) -> ToolResult:
    return ToolResult(technical_status="ok", business_result=result, data=data)


class DemoClinic:
    def __init__(self) -> None:
        self.consent: dict[str, bool] = {}
        self.coverage: dict[str, str] = {}
        self.emergencies: set[str] = set()
        self.appointments: dict[str, tuple[str, str]] = {}  # slot -> (conversation, confirmation number)
        self.cases: list[dict[str, Any]] = []

    async def call(self, name: str, args: dict[str, Any], call_ref: str) -> ToolResult:
        if call_ref in self.emergencies and name in ("enroll_patient", "book_appointment"):
            return ok("emergency_blocked")
        return getattr(self, name)(args, call_ref)

    def record_consent(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        self.consent[call_ref] = args["granted"]
        return ok("saved")

    def flag_emergency(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        self.emergencies.add(call_ref)
        return ok("flagged")

    def enroll_patient(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        if not self.consent.get(call_ref):
            return ok("no_consent")
        try:
            date.fromisoformat(args["dob"])
        except ValueError:
            raise InvalidArguments("dob") from None
        if args["payer"] not in INSURERS:
            return ok("needs_review")
        if not INSURERS[args["payer"]]:
            return ok("payer_not_accepted")
        result = MEMBERS.get(args["member_id"], "not_found")
        self.coverage[call_ref] = result
        if result == "unavailable":
            return ToolResult(technical_status="unavailable", data={"coverage": "pending"})
        return ok(result)

    def find_slots(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        free = [slot for slot in SLOTS if slot["slot_id"] not in self.appointments]
        return ok("found", slots=free) if free else ok("none")

    def book_appointment(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        coverage = self.coverage.get(call_ref)
        if coverage not in ("active", "unavailable"):
            return ok("coverage_not_ok")
        slot = next(slot for slot in SLOTS if slot["slot_id"] == args["slot_id"])
        number = f"DEMO{len(self.appointments) + 1:04d}"
        owner, number = self.appointments.setdefault(slot["slot_id"], (call_ref, number))
        if owner != call_ref:
            return ok("slot_taken")
        return ok("booked", confirmation_number=number, start=slot["start"], provider=slot["provider"],
                  provisional=coverage == "unavailable")

    def request_callback(self, args: dict[str, Any], call_ref: str) -> ToolResult:
        if not args["permission"]:
            return ok("no_permission")
        if empty := [field for field in ("name", "phone") if not args[field]]:
            raise InvalidArguments(*empty)
        self.cases.append({**args, "call_ref": call_ref})
        return ok("saved")
