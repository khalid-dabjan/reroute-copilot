from datetime import date

import pytest

from app.domain.allocator import allocate
from app.domain.entitlements import (
    HotelStock,
    MealPeriod,
    assign_hotels,
    entitlement_for,
)
from tests.domain.base_scenario import base_inputs, locator_of
from tests.domain.factories import at, booking, flight, pax

# FCR101 leaves AUH at 04:00 UTC, which is 08:00 in Abu Dhabi.
ORIGINAL = at(0, 4)
TODAY = date(2027, 1, 15)
TOMORROW = date(2027, 1, 16)


def test_same_day_wait_gives_meals_and_no_hotel() -> None:
    late = flight("FCR105", departs=(14, 0), arrives=(21, 30))  # 18:00 local, a 10 h wait
    result = entitlement_for(booking("AAAAAA"), ORIGINAL, late, "AUH")
    assert result.wait_minutes == 600
    assert result.hotel is False
    assert result.rooms == 0
    assert [(m.day, m.period) for m in result.meals] == [
        (TODAY, MealPeriod.BREAKFAST),
        (TODAY, MealPeriod.LUNCH),
    ]


def test_overnight_wait_gives_a_hotel_and_every_meal_in_between() -> None:
    next_day = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30))
    result = entitlement_for(booking("AAAAAA", pax(), pax()), ORIGINAL, next_day, "AUH")
    assert result.hotel is True
    assert result.rooms == 1
    assert [(m.day, m.period) for m in result.meals] == [
        (TODAY, MealPeriod.BREAKFAST),
        (TODAY, MealPeriod.LUNCH),
        (TODAY, MealPeriod.DINNER),
        (TOMORROW, MealPeriod.BREAKFAST),
    ]


def test_wait_under_two_hours_gives_nothing() -> None:
    soon = flight("FCR103", departs=(5, 59), arrives=(13, 0))
    result = entitlement_for(booking("AAAAAA"), ORIGINAL, soon, "AUH")
    assert result.meals == ()
    assert result.meal_voucher_total_aed == 0


def test_short_wait_across_midnight_is_not_overnight() -> None:
    # 19:00 UTC is 23:00 local, 23:00 UTC is 03:00 local: crosses midnight, but only 4 hours.
    result = entitlement_for(
        booking("AAAAAA"), at(0, 19), flight("FCR900", departs=(23, 0), arrives=(23, 30)), "AUH"
    )
    assert result.hotel is False


@pytest.mark.parametrize(
    ("ages", "rooms"), [((30,), 1), ((30, 31), 1), ((30, 31, 32), 2), ((41, 38, 9, 5), 1)]
)
def test_rooms_count_adults_and_children_share(ages: tuple[int, ...], rooms: int) -> None:
    next_day = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30))
    result = entitlement_for(booking("AAAAAA", *(pax(a) for a in ages)), ORIGINAL, next_day, "AUH")
    assert result.rooms == rooms


def test_voucher_total_uses_the_child_amount_under_twelve() -> None:
    late = flight("FCR105", departs=(14, 0), arrives=(21, 30))
    result = entitlement_for(booking("AAAAAA", pax(40), pax(11)), ORIGINAL, late, "AUH")
    assert result.meal_voucher_total_aed == 2 * 75 + 2 * 45


def test_unaccompanied_minor_overnight_gets_care_and_never_a_hotel() -> None:
    next_day = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30))
    result = entitlement_for(booking("AAAAAA", pax(11, minor=True)), ORIGINAL, next_day, "AUH")
    assert result.hotel is False
    assert result.rooms == 0
    assert result.supervised_care is True


def test_wheelchair_user_overnight_needs_an_accessible_room() -> None:
    next_day = flight("FCR101", day=1, departs=(4, 0), arrives=(11, 30))
    result = entitlement_for(booking("AAAAAA", pax(wheelchair=True)), ORIGINAL, next_day, "AUH")
    assert result.accessible_room is True


def test_rooms_go_in_the_order_given_and_never_split_a_booking() -> None:
    hotels = [HotelStock(code="B", rooms_free=2), HotelStock(code="A", rooms_free=1)]
    assigned = assign_hotels([("FIRST", 2), ("SECOND", 1), ("THIRD", 1)], hotels)
    assert assigned == {"FIRST": "B", "SECOND": "A", "THIRD": None}


def test_base_scenario_is_three_rooms_short() -> None:
    bookings, flights, _, scenario = base_inputs()
    result = allocate(bookings, flights, base_inputs()[2])
    by_key = {f.key: f for f in flights}
    needs = [
        (
            o.locator,
            entitlement_for(b, scenario.cancelled_flight.departs_at, by_key[o.flight_key], "AUH"),
        )
        for b, o in zip(sorted(bookings, key=lambda b: b.locator), result.outcomes, strict=True)
        if o.flight_key is not None
    ]
    assert sum(e.rooms for _, e in needs) == 14
    assert sum(h.rooms_free for h in scenario.hotels) == 11
    assert dict(needs)[locator_of(scenario, "Novak")].hotel is False
