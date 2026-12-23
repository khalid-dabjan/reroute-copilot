"""What the model must return. Every field is required, so a missing value is an error."""

from typing import Literal

from pydantic import BaseModel, Field

from app.domain.facts import ConnectionStatus
from app.domain.notes import FlagKind


class ReadFlag(BaseModel):
    kind: FlagKind
    quote: str = Field(description="The exact words from the note, copied character by character.")
    record_locator: str | None = Field(
        description="For stay_with only: the other booking's locator as written in the note."
    )
    deadline: str | None = Field(
        description="For medical_urgency and event_deadline only, and only when the note gives "
        "both a day and a time: when they must be there, as YYYY-MM-DDTHH:MM. Otherwise null."
    )


class NoteReading(BaseModel):
    flags: list[ReadFlag] = Field(description="Empty when the note asks for nothing.")


class PolicyClaim(BaseModel):
    kind: Literal["supports", "concern"] = Field(
        description="supports: the policy backs the plan. concern: the manager should weigh this."
    )
    claim: str = Field(description="One sentence saying what the policy means for this booking.")
    section_id: str = Field(description="For example REBOOK-v3#2.")
    quote: str = Field(description="Exact words copied from that section.")


class CaseReview(BaseModel):
    flight_key: str
    delay_minutes: int
    connection: ConnectionStatus
    hotel: bool
    rooms: int
    meal_voucher_total_aed: int
    meets_deadline: bool | None = Field(
        description="From deadline_in_note in the facts. Null when there is no deadline."
    )
    explanation: str = Field(description="Two to four plain sentences for the duty manager.")
    claims: list[PolicyClaim] = Field(min_length=1)
