"""Small builders for domain inputs. All times UTC, around one invented disruption."""

from datetime import UTC, date, datetime, timedelta

from app.domain.models import Booking, Disruption, FlightOption, LoyaltyTier, Onward, Passenger

DAY = date(2027, 1, 15)


def at(day_offset: int, hour: int, minute: int = 0) -> datetime:
    day = DAY + timedelta(days=day_offset)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


DISRUPTION = Disruption(
    original_departure=at(0, 4), original_arrival=at(0, 11, 30), disruption_date=DAY
)


def flight(
    flight_no: str,
    *,
    day: int = 0,
    departs: tuple[int, int] = (9, 0),
    arrives: tuple[int, int] = (17, 0),
    seats: int = 10,
    wheelchairs: int = 1,
    via: str | None = None,
) -> FlightOption:
    return FlightOption(
        flight_no=flight_no,
        departure_date=DAY + timedelta(days=day),
        via=via,
        departs_at=at(day, *departs),
        arrives_at=at(day, *arrives),
        seats_available=seats,
        wheelchair_limit=wheelchairs,
    )


def pax(
    age: int = 30,
    *,
    tier: LoyaltyTier = LoyaltyTier.NONE,
    wheelchair: bool = False,
    minor: bool = False,
) -> Passenger:
    return Passenger(
        age=age, loyalty_tier=tier, needs_wheelchair=wheelchair, unaccompanied_minor=minor
    )


def booking(
    locator: str,
    *passengers: Passenger,
    onward: Onward | None = None,
    medical: bool = False,
    flexible: bool = False,
    linked: tuple[str, ...] = (),
) -> Booking:
    return Booking(
        locator=locator,
        passengers=passengers or (pax(),),
        onward=onward,
        medical_urgent=medical,
        flexible=flexible,
        linked_locators=linked,
    )


def onward(departs: datetime, flight_no: str = "FCR731", destination: str = "DUB") -> Onward:
    return Onward(flight_no=flight_no, destination=destination, departs_at=departs)
