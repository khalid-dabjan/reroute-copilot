"""Local time at the airports in the demo. Policies are written in local time."""

from datetime import datetime
from zoneinfo import ZoneInfo

_ZONES = {
    "AUH": ZoneInfo("Asia/Dubai"),
    "LHR": ZoneInfo("Europe/London"),
    "CDG": ZoneInfo("Europe/Paris"),
}


def local_time(clock: datetime, airport: str) -> datetime:
    """A time as someone at the airport would write it, without a zone, made exact."""
    return clock.replace(tzinfo=_ZONES[airport])


def to_local(moment: datetime, airport: str) -> datetime:
    return moment.astimezone(_ZONES[airport])
