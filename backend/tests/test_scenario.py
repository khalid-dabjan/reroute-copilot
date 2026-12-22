from datetime import timedelta

from app.db.scenario import Scenario, build_base_scenario


def _passengers(scenario: Scenario) -> list[object]:
    return [p for b in scenario.bookings for p in b.passengers]


def test_same_seed_gives_identical_scenario() -> None:
    assert build_base_scenario() == build_base_scenario()


def test_cancelled_flight_is_fcr101_auh_to_lhr() -> None:
    scenario = build_base_scenario()
    cancelled = scenario.cancelled_flight

    assert (cancelled.flight_no, cancelled.origin, cancelled.destination) == (
        "FCR101",
        "AUH",
        "LHR",
    )
    assert cancelled.status == "cancelled"
    assert cancelled.departure_date == scenario.reference_date


def test_exactly_40_passengers_in_about_25_bookings() -> None:
    scenario = build_base_scenario()

    assert len(_passengers(scenario)) == 40
    assert 22 <= len(scenario.bookings) <= 28


def test_record_locators_are_unique() -> None:
    locators = [b.record_locator for b in build_base_scenario().bookings]

    assert len(locators) == len(set(locators))


def test_required_special_cases_are_present() -> None:
    scenario = build_base_scenario()
    passengers = [p for b in scenario.bookings for p in b.passengers]

    family = [b for b in scenario.bookings if len(b.passengers) == 4]
    assert len(family) == 1
    assert sum(p.age < 18 for p in family[0].passengers) == 2

    assert sum(p.needs_wheelchair for p in passengers) == 1
    assert sum(p.unaccompanied_minor for p in passengers) == 1
    minor_booking = next(
        b for b in scenario.bookings if any(p.unaccompanied_minor for p in b.passengers)
    )
    assert len(minor_booking.passengers) == 1
    assert minor_booking.passengers[0].age < 18

    assert sum(p.loyalty_tier == "platinum" for p in passengers) == 1


def test_five_onward_connections_from_lhr_two_tight() -> None:
    scenario = build_base_scenario()
    arrival = scenario.cancelled_flight.arrives_at
    connecting = [b for b in scenario.bookings if b.onward is not None]

    assert sum(len(b.passengers) for b in connecting) == 5
    tight = [
        b
        for b in connecting
        if b.onward is not None and b.onward.departs_at - arrival < timedelta(hours=2)
    ]
    assert sum(len(b.passengers) for b in tight) == 2


def test_two_colleagues_on_separate_bookings_reference_each_other() -> None:
    scenario = build_base_scenario()
    colleagues = [b for b in scenario.bookings if b.note and "colleague" in b.note.lower()]

    assert len(colleagues) == 2
    first, second = colleagues
    assert first.record_locator != second.record_locator
    assert second.record_locator in (first.note or "")
    assert first.record_locator in (second.note or "")


def test_notes_include_surgery_and_injection_attempt() -> None:
    notes = [b.note for b in build_base_scenario().bookings if b.note]

    assert 7 <= len(notes) <= 9
    assert sum("surgery" in n.lower() for n in notes) == 1
    assert sum("ignore" in n.lower() and "upgrade" in n.lower() for n in notes) == 1


def test_alternatives_offer_43_seats() -> None:
    scenario = build_base_scenario()
    seats = {
        (f.flight_no, (f.departure_date - scenario.reference_date).days, f.via): f.seats_free
        for f in scenario.flights
        if f.status == "scheduled"
    }

    assert seats == {
        ("FCR103", 0, None): 6,
        ("FCR105", 0, None): 9,
        ("FCR201", 0, "CDG"): 8,
        ("FCR101", 1, None): 20,
    }
    assert sum(seats.values()) == 43


def test_every_flight_has_a_wheelchair_limit() -> None:
    for flight in build_base_scenario().flights:
        assert flight.wheelchair_limit >= 0
        assert flight.wheelchair_limit <= flight.seats_free


def test_two_hotels_with_limited_rooms() -> None:
    hotels = build_base_scenario().hotels

    assert len(hotels) == 2
    assert all(0 < h.rooms_free < 20 for h in hotels)
