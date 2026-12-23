"""Check one explanation in code: citations, structured fields, numbers and seat claims.

The text checks are patterns, not understanding. They catch the mistakes seen in real runs. A
wrong sentence without a number, a flight or a seat claim can still pass.
"""

import json
import re
from collections.abc import Sequence
from typing import Any

from app.agent.schemas import CaseReview
from app.policy.citations import Citation, check_citation
from app.policy.retrieve import RetrievedSection

_FLIGHT = re.compile(r"\bFCR\d+\b")
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")
_MONEY = re.compile(r"\bAED\s*([\d,]*\d)")
_DURATION = re.compile(
    r"\b(\d+(?:\.\d+)?)[\s-]*(?:h|hrs?|hours?)\b(?:\s*(?:and\s+)?(\d+)[\s-]*(?:m|mins?|minutes?)\b)?"
    r"|\b(\d+)[\s-]*(?:m|mins?|minutes?)\b",
    re.IGNORECASE,
)
_WORDS = "one two three four five six seven eight nine ten eleven twelve"
_NUMBER_WORDS = {word: str(n) for n, word in enumerate(_WORDS.split(), start=1)}
_WORD = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", re.IGNORECASE)


_CODE_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")

# Seat claims are read one clause at a time: "FCR105 is used because FCR103 is full".
_CLAUSE = re.compile(
    r"(?<=[.!?;:])\s+|\b(?:because|since|so|but|while|whereas|although|though|which|when|as)\b"
    r"|\band (?=FCR\d+ (?:has|is|goes|via|leaves|departs|arrives)\b)"
    r"|, and (?!FCR\d+ (?:all |both )?(?:have|are|show)\b)"
    r"|(?<=taken) and |(?<=full) and |(?<=room) and |(?<=seats) and ",
    re.IGNORECASE,
)
_NONE_TAKEN = re.compile(r"\bno seats? (?:\w+ )?taken\b", re.IGNORECASE)
_NO_ROOM = re.compile(
    r"\bother bookings\b[^.]*\bseats\b"
    r"|\bno (?:\w+ ){0,2}seats?\b|\bno room\b|\bseats?\b[^.]*\btaken\b|\bsold out\b"
    r"|\b(?:not enough|too few|without) (?:\w+ )?(?:seats|room)\b"
    r"|\bfull\b(?! (?:refund|fare|amount|cost))",
    re.IGNORECASE,
)
_ROOM = re.compile(
    r"\b(?:free|available|spare|empty|open) seats?\b"
    r"|\bseats? (?:\w+ )?(?:free|available|left|open)\b"
    r"|\b(?:has|have|with) (?:\w+ )?(?:seats?|room)\b",
    re.IGNORECASE,
)
_ASKS = re.compile(r"\b(?:check|whether|if seats)\b", re.IGNORECASE)


def _minutes(match: re.Match[str]) -> int:
    hours, extra, only = match.groups()
    return int(only) if only else round(float(hours) * 60) + int(extra or 0)


def _duration_text(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours} h" if hours else "", f"{rest} min" if rest else "") if p)


def _mentions(text: str) -> set[str]:
    """Every flight number, clock time, amount and duration in a text, in one spelling."""
    text = _WORD.sub(lambda m: _NUMBER_WORDS[m.group().lower()], text)
    return {
        *_FLIGHT.findall(text),
        *(c.zfill(5) for c in _CLOCK.findall(text)),
        *(f"AED {amount.replace(',', '')}" for amount in _MONEY.findall(text)),
        *(_duration_text(_minutes(m)) or "0 min" for m in _DURATION.finditer(text)),
    }


def _wrong_fields(review: CaseReview, facts: dict[str, Any]) -> list[str]:
    owed = facts["entitlement"]
    expected = {
        "flight_key": facts["flight"]["flight_key"],
        "delay_minutes": facts["delay_minutes"],
        "connection": facts["connection"]["status"],
        "hotel": owed["hotel"],
        "rooms": owed["rooms"],
        "meal_voucher_total_aed": owed["meal_voucher_total_aed"],
        "meets_deadline": facts["deadline_in_note"]["met"] if facts["deadline_in_note"] else None,
    }
    given = review.model_dump(mode="json")
    return [
        f"{name} must be {value!r} as in the facts, not {given[name]!r}"
        for name, value in expected.items()
        if given[name] != value
    ]


def _says_room(clause: str) -> bool | None:
    """True or False when the clause says flights have room or not, None when it does not."""
    if _NONE_TAKEN.search(clause):
        return True
    if _NO_ROOM.search(clause):
        return False
    return True if _ROOM.search(clause) else None


def _wrong_seat_claims(text: str, facts: dict[str, Any]) -> list[str]:
    room: dict[str, set[bool]] = {}
    for other in facts["other_flights"]:
        room.setdefault(other["flight_no"], set()).add(other["has_room"])
    chosen = facts["flight"]["flight_no"]
    wrong: set[str] = set()
    for clause in _CLAUSE.split(text):
        says = _says_room(clause)
        named = set(_FLIGHT.findall(clause))
        # "FCR105 is the first with free seats after FCR103" is about the chosen flight.
        if says is None or (says and chosen in named):
            continue
        truth = "has no room" if says else "has room"
        wrong |= {
            f"{no} {truth} for this booking, but the text says otherwise"
            for no in named - {chosen}
            if no in room and says not in room[no]
        }
    return sorted(wrong)


def _wrong_about_note(explanation: str, facts: dict[str, Any]) -> list[str]:
    problems = []
    if deadline := facts["deadline_in_note"]:
        given = {c.zfill(5) for c in _CLOCK.findall(explanation)}
        if not given & set(_CLOCK.findall(deadline["when"])):
            problems.append(f"the explanation must give the deadline: {deadline['when']}")
    met = [b["record_locator"] for b in facts["linked_bookings"] if b["same_flight"]]
    for sentence in re.split(r"(?<=[.!?])\s+", explanation):
        if _ASKS.search(sentence):
            problems += [f"{loc} is already on the same flight" for loc in met if loc in sentence]
    return problems


def check_review(
    review: CaseReview, facts: dict[str, Any], retrieved: Sequence[RetrievedSection]
) -> list[str]:
    """Problems in plain words, empty when everything holds. They go back to the model once."""
    problems = _wrong_fields(review, facts)
    for claim in review.claims:
        check = check_citation(Citation(section_id=claim.section_id, quote=claim.quote), retrieved)
        if not check.ok:
            problems.append(f"citation {claim.section_id}: {check.reason}")
    known = _mentions(json.dumps(facts) + "\n" + "\n".join(s.text for s in retrieved))
    text = "\n".join([review.explanation, *(c.claim for c in review.claims)])
    problems += _wrong_seat_claims(text, facts) + _wrong_about_note(review.explanation, facts)
    if names := sorted(set(_CODE_NAME.findall(text))):
        problems.append(f"the text uses internal names: {', '.join(names)}")
    written = _mentions(text)
    if unknown := sorted(written - known):
        problems.append(f"the text mentions values that are not in the facts: {', '.join(unknown)}")
    return problems
