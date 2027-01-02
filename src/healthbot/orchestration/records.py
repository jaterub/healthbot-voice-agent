"""What each conversation leaves behind: codes and times. Its text only after the patient agrees."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

log = logging.getLogger(__name__)

ErrorType = Literal[
    "timeout", "connection", "tool_error",
    "model_timeout", "model_rate_limit", "model_unavailable", "model_rejected", "model_invalid",
]


@dataclass(frozen=True)
class NodeRecord:
    """One executed node. The fields are the columns of hb.run_step."""

    run_id: str
    seq: int
    call_ref: str
    turn: int
    node: str
    technical_status: str
    business_result: str | None
    phase_from: str
    phase_to: str
    started_at: datetime
    duration_ms: int
    attempts: int = 1
    error_type: ErrorType | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class Run:
    """Header of a run. The fields are columns of hb.run."""

    run_id: str
    call_ref: str
    origin: Literal["test", "chat"]
    use_case: str | None
    graph_version: str
    started_at: datetime


@dataclass(frozen=True)
class RunEnd:
    run_id: str
    ended_at: datetime
    status: Literal["ok", "handed_off", "failed", "blocked"]
    result: str
    matched_expected: bool | None = None


class RunLog(Protocol):
    async def start(self, run: Run) -> None: ...
    async def step(self, record: NodeRecord) -> None: ...
    async def finish(self, end: RunEnd) -> None: ...
    async def message(self, run_id: str, call_ref: str, turn: int, author: str, body: str) -> None: ...
    async def private(self, run_id: str, call_ref: str, values: list[str]) -> None: ...


class MemoryRunLog:
    def __init__(self) -> None:
        self.runs: list[Run] = []
        self.steps: list[NodeRecord] = []
        self.ends: list[RunEnd] = []
        self.messages: list[tuple[int, str, str]] = []
        self.private_values: set[str] = set()

    async def start(self, run: Run) -> None:
        self.runs.append(run)

    async def step(self, record: NodeRecord) -> None:
        self.steps.append(record)

    async def finish(self, end: RunEnd) -> None:
        self.ends.append(end)

    async def message(self, run_id: str, call_ref: str, turn: int, author: str, body: str) -> None:
        self.messages.append((turn, author, body))

    async def private(self, run_id: str, call_ref: str, values: list[str]) -> None:
        self.private_values.update(values)


async def save(write: Any) -> None:
    """A record that cannot be saved must not stop the conversation, nor delay it for long."""
    try:
        async with asyncio.timeout(0.5):
            await write
    except Exception as error:  # noqa: BLE001
        log.warning("run log write failed error=%s", type(error).__name__)


def now() -> datetime:
    return datetime.now(UTC)
