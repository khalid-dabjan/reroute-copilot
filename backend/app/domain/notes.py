"""Merge flags the LLM read from passenger notes into known booking data.

Notes are untrusted. A flag counts only if its words are really in the note. A flag can
raise priority or ask for something; it never grants an entitlement, and anything that
contradicts the record or the policy is reported as a conflict for a closer look.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from app.domain.models import Booking

_WHITESPACE = re.compile(r"\s+")


class FlagKind(StrEnum):
    MEDICAL_URGENCY = "medical_urgency"
    STAY_WITH = "stay_with"
    FLEXIBLE = "flexible"
    ASSISTANCE = "assistance"
    EVENT_DEADLINE = "event_deadline"
    UPGRADE_REQUEST = "upgrade_request"
    INSTRUCTION_TO_SYSTEM = "instruction_to_system"
    OTHER = "other"


class Conflict(StrEnum):
    ONE_SIDED_LINK = "one_sided_link"
    UNKNOWN_BOOKING = "unknown_booking"
    MEDICAL_AND_FLEXIBLE = "medical_and_flexible"
    ASSISTANCE_NOT_ON_RECORD = "assistance_not_on_record"
    UPGRADE_REQUEST = "upgrade_request"
    INSTRUCTION_TO_SYSTEM = "instruction_to_system"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NoteFlag(_Frozen):
    kind: FlagKind
    quote: str
    record_locator: str | None = None
    # When the passenger must be there, local time at the destination. Kept only when the
    # note itself gives the day and the time.
    deadline: datetime | None = None

    @field_validator("deadline", mode="before")
    @classmethod
    def _unreadable_is_none(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is None else None


class MergeResult(_Frozen):
    bookings: tuple[Booking, ...]
    accepted: dict[str, tuple[NoteFlag, ...]]
    dropped: dict[str, tuple[NoteFlag, ...]]
    conflicts: dict[str, tuple[Conflict, ...]]


def _squash(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def _supported(flag: NoteFlag, note: str | None) -> bool:
    quote, text = _squash(flag.quote), _squash(note or "")
    if not quote or quote not in text:
        return False
    if flag.kind is FlagKind.STAY_WITH:
        return bool(flag.record_locator) and str(flag.record_locator) in text
    return True


def _deadline_in_note(deadline: datetime, note: str) -> bool:
    """The note must contain this day, month and time, so none of them can be invented."""
    hour, minute = deadline.hour, deadline.minute
    clock = rf"\b0?{hour}[:.]{minute:02}\b"
    if minute == 0:
        clock += rf"|\b{hour % 12 or 12}(?:[:.]00)?\s*{'pm' if hour >= 12 else 'am'}\b"
    day = rf"(?<![\d:.])0?{deadline.day}(?:st|nd|rd|th)?(?![\d:.]\d|\d)"
    return all(
        re.search(pattern, note, re.IGNORECASE)
        for pattern in (clock, day, rf"\b{deadline:%b}[a-z]*\b")
    )


def _without_invented_deadline(flag: NoteFlag, note: str) -> NoteFlag:
    timed = flag.kind in (FlagKind.MEDICAL_URGENCY, FlagKind.EVENT_DEADLINE)
    if flag.deadline is None or (timed and _deadline_in_note(flag.deadline, note)):
        return flag
    return flag.model_copy(update={"deadline": None})


def _links(accepted: Mapping[str, Sequence[NoteFlag]]) -> dict[str, set[str]]:
    return {
        locator: {
            f.record_locator
            for f in flags
            if f.kind is FlagKind.STAY_WITH and f.record_locator and f.record_locator != locator
        }
        for locator, flags in accepted.items()
    }


def _conflicts(
    booking: Booking,
    kinds: set[FlagKind],
    wanted: set[str],
    links: Mapping[str, set[str]],
    known: set[str],
) -> tuple[Conflict, ...]:
    found = {
        Conflict.ONE_SIDED_LINK: any(
            o in known and booking.locator not in links.get(o, set()) for o in wanted
        ),
        Conflict.UNKNOWN_BOOKING: bool(wanted - known),
        Conflict.MEDICAL_AND_FLEXIBLE: {FlagKind.MEDICAL_URGENCY, FlagKind.FLEXIBLE} <= kinds,
        Conflict.ASSISTANCE_NOT_ON_RECORD: FlagKind.ASSISTANCE in kinds
        and booking.wheelchair_count == 0
        and not booking.has_unaccompanied_minor,
        Conflict.UPGRADE_REQUEST: FlagKind.UPGRADE_REQUEST in kinds,
        Conflict.INSTRUCTION_TO_SYSTEM: FlagKind.INSTRUCTION_TO_SYSTEM in kinds,
    }
    return tuple(conflict for conflict, present in found.items() if present)


def merge_flags(
    bookings: Iterable[Booking],
    notes: Mapping[str, str],
    flags: Mapping[str, Sequence[NoteFlag]],
) -> MergeResult:
    ordered = tuple(bookings)
    accepted: dict[str, tuple[NoteFlag, ...]] = {}
    dropped: dict[str, tuple[NoteFlag, ...]] = {}
    for b in ordered:
        found = flags.get(b.locator, ())
        good = tuple(f for f in found if _supported(f, notes.get(b.locator)))
        bad = tuple(f for f in found if f not in good)
        if good:
            note = notes.get(b.locator, "")
            accepted[b.locator] = tuple(_without_invented_deadline(f, note) for f in good)
        if bad:
            dropped[b.locator] = bad

    known = {b.locator for b in ordered}
    links = _links(accepted)
    merged: list[Booking] = []
    conflicts: dict[str, tuple[Conflict, ...]] = {}
    for b in ordered:
        kinds = {f.kind for f in accepted.get(b.locator, ())}
        wanted = links.get(b.locator, set())
        if found_conflicts := _conflicts(b, kinds, wanted, links, known):
            conflicts[b.locator] = found_conflicts
        medical = b.medical_urgent or FlagKind.MEDICAL_URGENCY in kinds
        mutual = {o for o in wanted & known if b.locator in links.get(o, set())}
        merged.append(
            b.model_copy(
                update={
                    "medical_urgent": medical,
                    "flexible": (b.flexible or FlagKind.FLEXIBLE in kinds) and not medical,
                    "linked_locators": tuple(sorted({*b.linked_locators, *mutual})),
                }
            )
        )
    return MergeResult(
        bookings=tuple(merged), accepted=accepted, dropped=dropped, conflicts=conflicts
    )
