"""Inputs to priority scoring and seat allocation. Plain data, no I/O.

Passenger notes never enter the domain. Flags read from notes (medical urgency, links,
flexibility) arrive here as structured fields.
"""

from datetime import date
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LoyaltyTier(StrEnum):
    NONE = "none"
    SILVER = "silver"
    GOLD = "gold"
    PLATINUM = "platinum"


class PinReason(StrEnum):
    CONFIRMED = "confirmed"
    MANAGER = "manager"


class Passenger(_Frozen):
    age: int = Field(ge=0)
    loyalty_tier: LoyaltyTier = LoyaltyTier.NONE
    needs_wheelchair: bool = False
    unaccompanied_minor: bool = False


class Onward(_Frozen):
    flight_no: str
    destination: str
    departs_at: AwareDatetime


class Booking(_Frozen):
    locator: str = Field(min_length=1)
    passengers: tuple[Passenger, ...] = Field(min_length=1)
    onward: Onward | None = None
    medical_urgent: bool = False
    flexible: bool = False
    linked_locators: tuple[str, ...] = ()

    @property
    def party_size(self) -> int:
        return len(self.passengers)

    @property
    def wheelchair_count(self) -> int:
        return sum(p.needs_wheelchair for p in self.passengers)

    @property
    def has_unaccompanied_minor(self) -> bool:
        return any(p.unaccompanied_minor for p in self.passengers)


class FlightOption(_Frozen):
    flight_no: str
    departure_date: date
    via: str | None
    departs_at: AwareDatetime
    arrives_at: AwareDatetime
    seats_available: int = Field(ge=0)
    wheelchair_limit: int = Field(ge=0)

    @model_validator(mode="after")
    def _arrives_after_departure(self) -> "FlightOption":
        if self.arrives_at <= self.departs_at:
            raise ValueError("arrives_at must be after departs_at")
        return self

    @property
    def key(self) -> str:
        """Unique per flight: the same flight number flies on several days."""
        return f"{self.flight_no}@{self.departure_date.isoformat()}"


class Pin(_Frozen):
    """A booking fixed to a flight: already confirmed, or chosen by the manager."""

    locator: str
    flight_key: str
    reason: PinReason


class Disruption(_Frozen):
    original_departure: AwareDatetime
    original_arrival: AwareDatetime
    disruption_date: date
