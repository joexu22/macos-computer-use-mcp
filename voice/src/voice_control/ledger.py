"""Action ledger with call-ID deduplication and bounded notes (adapted from Open Voice Cursor)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
import threading


class ActionState(str, Enum):
    QUEUED = "queued"
    SENT = "sent"
    PARTIAL = "partial"
    REFUSED = "refused"
    CANCELLED = "cancelled"
    DRY_RUN = "dry_run"
    VERIFIED = "verified"


_EXECUTED_STATES = frozenset({ActionState.SENT, ActionState.PARTIAL, ActionState.VERIFIED})


@dataclass
class ActionRecord:
    """One tool invocation and its lifecycle state. Stores fixed action name only, never typed text."""

    id: int
    name: str
    call_id: str = ""
    epoch: int = 0
    observation_id: int | None = None
    state: ActionState = ActionState.QUEUED
    reason: str = ""


class ActionLedger:
    """Tracks what was actually sent to macOS vs refused/cancelled, plus bounded task notes."""

    NOTE_LIMIT: int = 600
    NOTES_LIMIT: int = 6000
    NOTES_WARNING: int = 4800

    def __init__(self, *, max_records: int = 200) -> None:
        self._lock = threading.Lock()
        self._next_id = 0
        self._records: deque[ActionRecord] = deque(maxlen=max(10, max_records))
        self._by_id: dict[int, ActionRecord] = {}
        self._by_call_id: dict[str, ActionRecord] = {}
        self._notes: list[str] = []

    def queue(
        self,
        name: str,
        *,
        call_id: str = "",
        epoch: int = 0,
        observation_id: int | None = None,
    ) -> ActionRecord:
        with self._lock:
            self._next_id += 1
            rec = ActionRecord(
                id=self._next_id,
                name=name,
                call_id=call_id,
                epoch=epoch,
                observation_id=observation_id,
                state=ActionState.QUEUED,
            )
            if len(self._records) == self._records.maxlen:
                evicted = self._records.popleft()
                self._by_id.pop(evicted.id, None)
                if evicted.call_id and self._by_call_id.get(evicted.call_id) is evicted:
                    self._by_call_id.pop(evicted.call_id, None)
            self._records.append(rec)
            self._by_id[rec.id] = rec
            if call_id:
                self._by_call_id[call_id] = rec
            return rec

    def settle(self, record_id: int, state: ActionState, *, reason: str = "") -> None:
        with self._lock:
            rec = self._by_id.get(record_id)
            if rec is not None:
                rec.state = state
                if reason:
                    rec.reason = reason

    def already_executed(self, call_id: str) -> ActionRecord | None:
        """Return an existing record if `call_id` already sent/verified input (prevents duplicate replay)."""
        if not call_id:
            return None
        with self._lock:
            rec = self._by_call_id.get(call_id)
            if rec is not None and rec.state in _EXECUTED_STATES:
                return rec
            return None

    def count(self, *states: ActionState) -> int:
        wanted = set(states)
        with self._lock:
            return sum(1 for r in self._records if r.state in wanted)

    @property
    def has_sent(self) -> bool:
        return self.count(ActionState.SENT, ActionState.PARTIAL, ActionState.VERIFIED) > 0

    @property
    def records(self) -> list[ActionRecord]:
        with self._lock:
            return list(self._records)

    @property
    def notes_length(self) -> int:
        with self._lock:
            return sum(len(n) for n in self._notes)

    def note(self, text: str) -> str:
        """Append a bounded note. Returns 'kept', 'cut', or 'full'."""
        cleaned = text.strip()
        kept = cleaned[: self.NOTE_LIMIT]
        with self._lock:
            current_len = sum(len(n) for n in self._notes)
            if current_len + len(kept) > self.NOTES_LIMIT:
                return "full"
            self._notes.append(kept)
            return "cut" if len(kept) < len(cleaned) else "kept"

    def rewrite_notes(self, text: str) -> bool:
        """Replace all notes if within the total cap."""
        cleaned = text.strip()
        if len(cleaned) > self.NOTES_LIMIT:
            return False
        with self._lock:
            self._notes = [cleaned] if cleaned else []
            return True

    def notes_block(self) -> str | None:
        with self._lock:
            if not self._notes:
                return None
            lines = [f"{i}. {n}" for i, n in enumerate(self._notes, start=1)]
            total = sum(len(n) for n in self._notes)
        block = "Notes from earlier screens:\n" + "\n".join(lines)
        if total >= self.NOTES_WARNING:
            block += (
                f"\nNotes are nearly full ({total} of {self.NOTES_LIMIT} chars): "
                "rewrite them shorter before adding more."
            )
        return block

    def summary(self) -> str:
        """Compact summary of sent vs not-done actions (safe to carry across reconnects)."""
        with self._lock:
            recs = list(self._records)

        def _fmt(states: set[ActionState]) -> str:
            items = [
                f"#{r.id} {r.name}{' (partly)' if r.state == ActionState.PARTIAL else ''}"
                for r in recs
                if r.state in states
            ][-20:]
            return ", ".join(items) if items else "nothing"

        sent = _fmt({ActionState.SENT, ActionState.PARTIAL, ActionState.VERIFIED})
        not_done = _fmt({ActionState.QUEUED, ActionState.REFUSED, ActionState.CANCELLED})
        return f"Sent to the Mac: {sent}. Not done: {not_done}."
