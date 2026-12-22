"""Priority score for a booking, with human-readable reasons. No LLM, no I/O.

Two bands: unaccompanied minors and medical urgency are critical. Each critical weight is
larger than the most all other factors can add up to, so nothing else can lift a booking
above a critical case.
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.models import Booking, Disruption, LoyaltyTier

_TIER_ORDER = (LoyaltyTier.NONE, LoyaltyTier.SILVER, LoyaltyTier.GOLD, LoyaltyTier.PLATINUM)


class PriorityWeights(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    base: int = Field(default=10, gt=0)
    unaccompanied_minor: int = 1000
    medical_urgent: int = 1000
    wheelchair: int = 60
    tight_connection: int = 40
    young_children: int = 30
    loyalty_silver: int = 5
    loyalty_gold: int = 10
    loyalty_platinum: int = 20
    tight_connection_hours: int = 6
    young_child_max_age: int = 5  # children under 6

    @model_validator(mode="after")
    def _critical_band_is_out_of_reach(self) -> "PriorityWeights":
        normal_max = (
            self.wheelchair
            + self.tight_connection
            + self.young_children
            + max(self.loyalty_silver, self.loyalty_gold, self.loyalty_platinum)
        )
        if min(self.unaccompanied_minor, self.medical_urgent) <= normal_max:
            raise ValueError(
                f"critical weights must exceed {normal_max}, the most other factors can add"
            )
        if self.wheelchair <= max(self.loyalty_silver, self.loyalty_gold, self.loyalty_platinum):
            raise ValueError("wheelchair must outweigh every loyalty tier")
        return self

    def loyalty(self, tier: LoyaltyTier) -> int:
        return {
            LoyaltyTier.NONE: 0,
            LoyaltyTier.SILVER: self.loyalty_silver,
            LoyaltyTier.GOLD: self.loyalty_gold,
            LoyaltyTier.PLATINUM: self.loyalty_platinum,
        }[tier]


class Reason(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    text: str
    points: int


class PriorityResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    score: int
    reasons: tuple[Reason, ...]


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _minor(booking: Booking, w: PriorityWeights) -> Reason | None:
    minors = [p for p in booking.passengers if p.unaccompanied_minor]
    if not minors:
        return None
    ages = ", ".join(str(p.age) for p in minors)
    return Reason(
        code="unaccompanied_minor",
        text=f"Unaccompanied minor, age {ages}",
        points=w.unaccompanied_minor,
    )


def _medical(booking: Booking, w: PriorityWeights) -> Reason | None:
    if not booking.medical_urgent:
        return None
    return Reason(
        code="medical_urgent", text="Medical urgency noted on the booking", points=w.medical_urgent
    )


def _wheelchair(booking: Booking, w: PriorityWeights) -> Reason | None:
    count = booking.wheelchair_count
    if count == 0:
        return None
    text = "Wheelchair user" if count == 1 else f"{count} wheelchair users"
    return Reason(code="wheelchair", text=text, points=w.wheelchair)


def _tight_connection(
    booking: Booking, d: Disruption, w: PriorityWeights, *, reachable: bool
) -> Reason | None:
    onward = booking.onward
    if onward is None:
        return None
    if not reachable:
        # Rushing the passenger no longer saves the connection, so it earns no priority.
        return Reason(
            code="connection_unreachable",
            text=f"Onward flight {onward.flight_no} to {onward.destination} cannot be "
            "reached on any available flight",
            points=0,
        )
    minutes = int((onward.departs_at - d.original_arrival).total_seconds() // 60)
    if minutes > w.tight_connection_hours * 60:
        return None
    hours, mins = divmod(max(minutes, 0), 60)
    return Reason(
        code="tight_connection",
        text=f"Onward flight {onward.flight_no} to {onward.destination} departs "
        f"{hours} h {mins} min after the original arrival",
        points=w.tight_connection,
    )


def _young_children(booking: Booking, w: PriorityWeights) -> Reason | None:
    count = sum(p.age <= w.young_child_max_age for p in booking.passengers)
    if count == 0:
        return None
    under = w.young_child_max_age + 1
    return Reason(
        code="young_children",
        text=f"Travelling with {_plural(count, 'child', 'children')} under {under}",
        points=w.young_children,
    )


def _loyalty(booking: Booking, w: PriorityWeights) -> Reason | None:
    tier = max((p.loyalty_tier for p in booking.passengers), key=_TIER_ORDER.index)
    if tier is LoyaltyTier.NONE:
        return None
    return Reason(
        code="loyalty", text=f"{tier.value.capitalize()} loyalty member", points=w.loyalty(tier)
    )


def _flexible(booking: Booking) -> Reason | None:
    if not booking.flexible:
        return None
    return Reason(code="flexible", text="Happy to fly later, such as the next day", points=0)


def score_booking(
    booking: Booking,
    disruption: Disruption,
    weights: PriorityWeights,
    *,
    connection_reachable: bool = True,
) -> PriorityResult:
    """Score one booking. The allocator says whether any allowed flight still makes the
    onward connection; on its own the booking cannot know."""
    found = (
        _minor(booking, weights),
        _medical(booking, weights),
        _wheelchair(booking, weights),
        _tight_connection(booking, disruption, weights, reachable=connection_reachable),
        _young_children(booking, weights),
        _loyalty(booking, weights),
        _flexible(booking),
    )
    reasons = tuple(r for r in found if r is not None)
    return PriorityResult(score=weights.base + sum(r.points for r in reasons), reasons=reasons)
