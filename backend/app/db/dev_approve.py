"""Dev only: store one manager approval so a write can be tried in the MCP Inspector.

    python -m app.db.dev_approve --booking ABC123 --flight FCR103
    python -m app.db.dev_approve --booking ABC123 --hotel AUH-AIRPORT --rooms 1

Uses the newest run unless --run is given. Prints the arguments to paste into the
matching write tool. In M5 approvals come from the manager through the API instead.
"""

import argparse
import asyncio
import json
import uuid
from datetime import date

from sqlalchemy import select

from app.config import get_settings
from app.db.approvals import create_approval
from app.db.models import Booking, Flight, Hotel, Run
from app.db.session import create_engine, create_sessionmaker


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--run", type=uuid.UUID, help="run_id (default: newest run)")
    parser.add_argument("--booking", required=True, help="record locator, e.g. ABC123")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--flight", help="flight number, e.g. FCR103")
    target.add_argument("--hotel", help="hotel code, e.g. AUH-AIRPORT")
    parser.add_argument("--date", type=date.fromisoformat, help="flight date (default: run date)")
    parser.add_argument("--rooms", type=int, default=1, help="rooms for a hotel approval")
    return parser.parse_args(argv)


def _require[T](found: T | None, what: str) -> T:
    if found is None:
        raise SystemExit(f"Not found: {what}")
    return found


async def _approve(args: argparse.Namespace) -> dict[str, object]:
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session, session.begin():
            run_query = (
                select(Run).where(Run.id == args.run)
                if args.run
                else select(Run).order_by(Run.created_at.desc()).limit(1)
            )
            run = _require(await session.scalar(run_query), "run (run make seed first)")
            booking = _require(
                await session.scalar(
                    select(Booking).where(
                        Booking.run_id == run.id, Booking.record_locator == args.booking.upper()
                    )
                ),
                f"booking {args.booking} in run {run.id}",
            )
            write: dict[str, object] = {"run_id": str(run.id), "booking_id": str(booking.id)}
            if args.flight:
                flight = _require(
                    await session.scalar(
                        select(Flight).where(
                            Flight.run_id == run.id,
                            Flight.flight_no == args.flight.upper(),
                            Flight.departure_date == (args.date or run.reference_date),
                        )
                    ),
                    f"flight {args.flight}",
                )
                approval = await create_approval(
                    session, run_id=run.id, booking_id=booking.id, flight_id=flight.id
                )
                tool = "create_rebooking"
                write["flight_id"] = str(flight.id)
            else:
                hotel = _require(
                    await session.scalar(
                        select(Hotel).where(
                            Hotel.run_id == run.id, Hotel.code == args.hotel.upper()
                        )
                    ),
                    f"hotel {args.hotel}",
                )
                approval = await create_approval(
                    session,
                    run_id=run.id,
                    booking_id=booking.id,
                    hotel_id=hotel.id,
                    rooms=args.rooms,
                )
                tool = "create_hotel_booking"
                write |= {"hotel_id": str(hotel.id), "rooms": args.rooms}
    finally:
        await engine.dispose()
    write |= {"approval_id": str(approval), "idempotency_key": f"dev-{uuid.uuid4().hex[:12]}"}
    return {"tool": tool, "arguments": write}


def main(argv: list[str] | None = None) -> None:
    print(json.dumps(asyncio.run(_approve(_parse(argv))), indent=2))


if __name__ == "__main__":
    main()
