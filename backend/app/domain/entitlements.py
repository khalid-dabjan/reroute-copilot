"""What a booking is owed while it waits: meals, hotel rooms, care. Plain rules, no LLM.

Follows hotels and meals v2, sections 2 to 4 and 7, special assistance section 5 and
unaccompanied minors section 4. The LLM explains and cites these results; it never sets them.
"""

import math
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.domain.airports import to_local
from app.domain.models import Booking, FlightOption

MEAL_MIN_WAIT = timedelta(hours=2)
HOTEL_MIN_WAIT = timedelta(hours=6)
NIGHT_END = time(5, 0)  # a night is any time between 00:00 and 05:00 local
CHILD_UNDER = 12
ADULT_VOUCHER_AED = 75
CHILD_VOUCHER_AED = 45


class MealPeriod(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"


_MEAL_TIMES = (
    (MealPeriod.BREAKFAST, time(6, 0), time(10, 0)),
    (MealPeriod.LUNCH, time(12, 0), time(15, 0)),
    (MealPeriod.DINNER, time(18, 0), time(22, 0)),
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Meal(_Frozen):
    day: date
    period: MealPeriod


class Entitlement(_Frozen):
    wait_minutes: int
    meals: tuple[Meal, ...]
    meal_voucher_total_aed: int
    overnight: bool
    hotel: bool
    rooms: int
    accessible_room: bool
    supervised_care: bool  # an unaccompanied minor overnight: lounge and escort, never a hotel


class HotelStock(_Frozen):
    code: str
    rooms_free: int = Field(ge=0)


def _days(start: datetime, end: datetime) -> list[date]:
    return [start.date() + timedelta(days=n) for n in range((end.date() - start.date()).days + 1)]


def _overlaps(start: datetime, end: datetime, day: date, opens: time, closes: time) -> bool:
    zone = start.tzinfo
    return start < datetime.combine(day, closes, zone) and end > datetime.combine(day, opens, zone)


def _meals(start: datetime, end: datetime) -> tuple[Meal, ...]:
    """A meal counts when any part of its period falls inside the wait. The policy does not
    say whether part of a period is enough, so this takes the reading that favours the
    passenger."""
    if end - start < MEAL_MIN_WAIT:
        return ()
    return tuple(
        Meal(day=day, period=period)
        for day in _days(start, end)
        for period, opens, closes in _MEAL_TIMES
        if _overlaps(start, end, day, opens, closes)
    )


def _is_overnight(start: datetime, end: datetime) -> bool:
    if end - start < HOTEL_MIN_WAIT:
        return False
    return any(_overlaps(start, end, day, time(0, 0), NIGHT_END) for day in _days(start, end))


def entitlement_for(
    booking: Booking, original_departure: datetime, flight: FlightOption, airport: str
) -> Entitlement:
    """Entitlements at the departure airport between the original and the new departure."""
    start = to_local(original_departure, airport)
    end = to_local(flight.departs_at, airport)
    meals = _meals(start, end)
    overnight = _is_overnight(start, end)
    minor = booking.has_unaccompanied_minor
    hotel = overnight and not minor
    children = sum(p.age < CHILD_UNDER for p in booking.passengers)
    adults = booking.party_size - children
    return Entitlement(
        wait_minutes=max(0, int((end - start).total_seconds() // 60)),
        meals=meals,
        meal_voucher_total_aed=len(meals)
        * (adults * ADULT_VOUCHER_AED + children * CHILD_VOUCHER_AED),
        overnight=overnight,
        hotel=hotel,
        rooms=max(1, math.ceil(adults / 2)) if hotel else 0,
        accessible_room=hotel and booking.wheelchair_count > 0,
        supervised_care=overnight and minor,
    )


def assign_hotels(
    needs: Sequence[tuple[str, int]], hotels: Iterable[HotelStock]
) -> dict[str, str | None]:
    """Give each booking all its rooms in one hotel, in the order given (highest priority
    first). None means no hotel has enough rooms left, which goes to manual handling."""
    free = {h.code: h.rooms_free for h in sorted(hotels, key=lambda h: h.code)}
    assigned: dict[str, str | None] = {}
    for locator, rooms in needs:
        code = next((c for c, left in free.items() if left >= rooms), None)
        if code is not None:
            free[code] -= rooms
        assigned[locator] = code
    return assigned
