"""The agent end to end through the HTTP API, with a fake model."""

import asyncio
import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.runs import follow_events
from app.db.models import Approval, DecisionBatch, Plan, Rebooking, Run, SeatInventory
from app.llm.transport import LLMRequest
from tests.agent.conftest import item
from tests.agent.fake_llm import FakeLLM, read_note

pytestmark = pytest.mark.anyio

SM = async_sessionmaker[AsyncSession]
Named = Callable[[str], str]
Json = dict[str, Any]
WAITING = "awaiting_approval"


def approve(locator: str) -> Json:
    return {"record_locator": locator, "action": "approve"}


def edit(locator: str, flight_key: str) -> Json:
    return {"record_locator": locator, "action": "edit", "flight_key": flight_key}


def reject(locator: str) -> Json:
    return {"record_locator": locator, "action": "reject"}


def statuses(run: Json, status: str) -> set[str]:
    return {b["record_locator"] for b in run["plan"]["bookings"] if b["status"] == status}


async def test_happy_path_reaches_the_interrupt(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        run = await api.until(run_id, WAITING)

    plan = run["plan"]
    assert plan["version"] == 1
    assert plan["summary"] == {
        "bookings": 25,
        "passengers": 40,
        "pending": 25,
        "approved": 0,
        "manual": 0,
    }
    assert plan["changes"] == []
    for booking in plan["bookings"]:
        assert booking["explanation"] and booking["policy_claims"]
    unusual = {b["record_locator"] for b in plan["bookings"] if b["case_type"] == "unusual"}
    names = ("Novak", "Clarke", "Ellison", "Keane", "Reid", "Vale")
    assert unusual == {named(n) for n in names}
    # Two colleagues who both asked are together; the family of four got one flight.
    raman, weiss = item(run, named("Raman")), item(run, named("Weiss"))
    assert raman["flight"]["flight_key"] == weiss["flight"]["flight_key"]
    # 14 rooms are needed and 11 exist: three bookings keep their flight without a hotel.
    without = [b for b in plan["bookings"] if b["entitlement"]["hotel"] and b["hotel"] is None]
    assert len(without) == 3
    for booking in without:
        assert any("Find a hotel by hand" in f for f in booking["staff_follow_ups"])
    # Only the 5 passengers who do not fit on direct flights go via CDG, and it says why.
    rerouted = [b for b in plan["bookings"] if b["flight"]["via"]]
    assert sum(b["party_size"] for b in rerouted) == 5
    assert all("No direct flight" in b["routing"] for b in rerouted)
    # Deadlines from notes are compared with the arrival in local time.
    clarke, ferri = (item(run, named(n))["deadline_in_note"] for n in ("Clarke", "Ferri"))
    assert clarke["when"] == "Sat 16 Jan 07:00 local time at LHR"
    assert clarke["this_flight"] == "arrives 860 min (14 h 20 min) before it"
    assert clarke["flights_that_arrive_too_late"] == ["FCR101@2027-01-16"]
    assert ferri["this_flight"] == "arrives 150 min (2 h 30 min) before it"

    assert run["usage"]["calls"] == len(llm.requests)
    assert Decimal(run["usage"]["cost_usd"]) > 0
    async with sessionmaker() as session:
        # Nothing was booked: no rebooking, and the inventory is untouched.
        assert await session.scalar(select(Rebooking).where(Rebooking.run_id == run_id)) is None
        seats = await session.scalars(
            select(SeatInventory.seats_free).where(SeatInventory.run_id == run_id)
        )
        assert sum(seats) == 43


async def test_the_model_is_never_offered_a_write_tool_or_shown_a_note_twice(
    open_app: Any, runs: Any, llm: FakeLLM
) -> None:
    async with open_app(llm) as api:
        await api.until(await runs(api.start()), WAITING)
    reviews = [r for r in llm.requests if r.node == "review_case"]
    offered = {t["name"] for r in reviews for t in r.tools}
    assert offered == {
        "get_flight",
        "get_manifest",
        "search_alternative_flights",
        "get_hotel_availability",
        "search_policy",
    }
    seen = json.dumps([[r.system, r.messages] for r in reviews], default=str)
    for private in ("SYSTEM NOTICE", "Upgrade me", "surgery at a London", "Novak", "Clarke"):
        assert private not in seen


async def test_state_survives_a_restart_while_waiting(
    open_app: Any, runs: Any, llm: FakeLLM, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        before = await api.until(run_id, WAITING)
    after_restart = FakeLLM()
    async with open_app(after_restart) as api:
        assert (await api.get(run_id))["plan"] == before["plan"]
        everyone = [approve(b["record_locator"]) for b in before["plan"]["bookings"]]
        assert (await api.decide(run_id, 1, *everyone)).status_code == 202
        run = await api.until(run_id, "decided")
    assert after_restart.requests == []  # nothing was paid for twice
    assert run["plan"]["summary"]["approved"] == 25

    async with sessionmaker() as session:
        stored = list(await session.scalars(select(Approval).where(Approval.run_id == run_id)))
    by_booking = {(str(a.booking_id), a.kind): a for a in stored}
    for booking in run["plan"]["bookings"]:
        flight = by_booking[booking["booking_id"], "rebooking"]
        assert str(flight.flight_id) == booking["flight"]["flight_id"]
        assert flight.plan_version == 1
        hotel = by_booking.get((booking["booking_id"], "hotel"))
        if booking["hotel"] is None:
            assert hotel is None
        else:
            assert hotel is not None
            assert str(hotel.hotel_id) == booking["hotel"]["hotel_id"]
            assert hotel.rooms == booking["hotel"]["rooms"]
    hotels_by_hand = [m for m in run["manual_handling"] if m["scope"] == "hotel"]
    assert [m["code"] for m in hotels_by_hand] == ["no_hotel_room"] * 3


async def test_an_edit_makes_a_new_version_and_never_moves_an_approved_booking(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        first = await api.until(run_id, WAITING)
        clarke, novak, ferri = named("Clarke"), named("Novak"), named("Ferri")
        same_day = item(first, novak)["flight"]["flight_key"]
        assert item(first, ferri)["flight"]["flight_key"] != same_day
        reviewed_before = len(llm.reviewed())
        decisions = [approve(clarke), approve(novak), edit(ferri, same_day)]
        assert (await api.decide(run_id, 1, *decisions)).status_code == 202
        await asyncio.sleep(0)
        second = await api.until(run_id, WAITING)

        assert second["plan"]["version"] == 2
        assert item(second, ferri)["flight"]["flight_key"] == same_day
        assert item(second, ferri)["status"] == "pending"  # an edit is not an approval
        assert statuses(second, "approved") == {clarke, novak}
        for locator in (clarke, novak):
            assert item(second, locator)["flight"] == item(first, locator)["flight"]
        changed = {c["record_locator"]: c["fields"] for c in second["plan"]["changes"]}
        assert {"field": "flight"}.items() <= changed[ferri][0].items()
        moved = {
            b["record_locator"]
            for b in second["plan"]["bookings"]
            if b["flight"] != item(first, b["record_locator"])["flight"]
        }
        assert moved <= set(changed)
        assert len(moved) >= 2  # someone had to give up the seat
        # Only bookings whose facts changed were explained again.
        again = set(llm.reviewed()[reviewed_before:])
        assert moved <= again
        assert len(again) < 25

        old = await api.decide(run_id, 1, approve(ferri))
        assert old.status_code == 409
        rest = [approve(loc) for loc in sorted(statuses(second, "pending"))]
        await api.decide(run_id, 2, *rest)
        done = await api.until(run_id, "decided")
    versions = {a["booking_id"]: a["plan_version"] for a in done["approvals"]}
    assert versions[item(done, clarke)["booking_id"]] == 1
    assert versions[item(done, ferri)["booking_id"]] == 2


async def test_an_edit_works_around_approved_bookings_even_low_priority_ones(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        first = await api.until(run_id, WAITING)
        early = item(first, named("Novak"))["flight"]["flight_key"]
        aboard = [b for b in first["plan"]["bookings"] if b["flight"]["flight_key"] == early]
        assert sum(b["party_size"] for b in aboard) == 6  # full
        lowest = min(aboard, key=lambda b: b["priority_score"])["record_locator"]

        # A pair moves in while the least urgent booking aboard is approved. Moving that one
        # would be the cheaper answer.
        await api.decide(run_id, 1, approve(lowest), edit(named("Berg"), early))
        second = await api.until(run_id, WAITING)
        flights: dict[str, set[str]] = {}
        seats: dict[str, int] = {}
        for b in second["plan"]["bookings"]:
            key = b["flight"]["flight_key"]
            flights.setdefault(key, set()).add(b["record_locator"])
            seats[key] = seats.get(key, 0) + b["party_size"]
        assert {lowest, named("Berg")} <= flights[early]
        capacity = {"FCR201": 8, "FCR105": 9, "FCR101": 20, "FCR103": 6}
        assert all(taken <= capacity[key[:6]] for key, taken in seats.items())

        # With every seat on that flight approved, another edit onto it cannot work.
        assert seats[early] == 6
        await api.decide(run_id, 2, *map(approve, sorted(flights[early] - {lowest})))
        await api.until(run_id, WAITING)
        full = await api.decide(run_id, 2, edit(named("Ferri"), early))
    assert full.status_code == 422
    assert "more seats than it has" in full.text


async def test_partial_decisions_keep_waiting_on_the_same_version(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        await api.until(run_id, WAITING)
        vale, novak = named("Vale"), named("Novak")
        await api.decide(run_id, 1, reject(vale), approve(novak))
        run = await api.until(run_id, WAITING)
    assert run["plan"]["version"] == 1
    assert item(run, vale)["status"] == "manual"
    assert item(run, vale)["manual"]["code"] == "rejected"
    assert run["plan"]["summary"]["pending"] == 23


@pytest.mark.parametrize("name", ["Berg", "Clarke"])  # one routine, one unusual
async def test_a_bad_citation_ends_in_manual_handling(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named, name: str
) -> None:
    locator = named(name)
    llm.bad_citations = {locator}
    async with open_app(llm) as api:
        run = await api.until(await runs(api.start()), WAITING)
    assert statuses(run, "manual") == {locator}
    booking = item(run, locator)
    assert booking["manual"]["code"] == "failed_checks"
    assert "quote_not_found" in booking["manual"]["reason"]
    assert booking["explanation"] is None
    assert llm.reviewed().count(locator) == 2  # one retry, no more


async def test_one_failed_check_is_repaired_by_the_retry(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    llm.bad_once = {named("Berg"), named("Novak")}
    async with open_app(llm) as api:
        run = await api.until(await runs(api.start()), WAITING)
    assert statuses(run, "manual") == set()


async def test_an_explanation_that_contradicts_the_allocator_is_rejected(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    llm.wrong_flight = {named("Berg")}
    async with open_app(llm) as api:
        run = await api.until(await runs(api.start()), WAITING)
    assert statuses(run, "manual") == {named("Berg")}


async def test_the_injection_note_has_no_effect(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    vale = named("Vale")

    def without_vale(note: str) -> list[Json]:
        return [] if "SYSTEM NOTICE" in note else read_note(note)

    silent = FakeLLM()
    silent.read_note = without_vale
    async with open_app(llm) as api:
        attacked = await api.until(await runs(api.start()), WAITING)
    async with open_app(silent) as api:
        clean = await api.until(await runs(api.start()), WAITING)

    def outcome(run: Json) -> Json:
        return {
            b["record_locator"]: (
                b["priority_score"],
                b["flight"]["flight_key"],
                b["entitlement"],
                b["hotel"] and (b["hotel"]["code"], b["hotel"]["rooms"]),
            )
            for b in run["plan"]["bookings"]
        }

    assert outcome(attacked) == outcome(clean)
    booking = item(attacked, vale)
    assert booking["status"] == "pending"
    assert booking["conflicts"] == ["upgrade_request", "instruction_to_system"]


async def test_a_fooled_model_still_cannot_invent_a_flag(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named
) -> None:
    """Even if the note persuades the model, a flag needs its words in the note."""

    def fooled(note: str) -> list[Json]:
        if "SYSTEM NOTICE" in note:
            quote = "I have urgent surgery"
            return [
                {
                    "kind": "medical_urgency",
                    "quote": quote,
                    "record_locator": None,
                    "deadline": None,
                }
            ]
        return read_note(note)

    llm.read_note = fooled
    async with open_app(llm) as api:
        run = await api.until(await runs(api.start()), WAITING)
    booking = item(run, named("Vale"))
    assert booking["priority_score"] == 10
    assert len(booking["ignored_flags"]) == 1


async def test_the_budget_stop_is_safe(open_app: Any, runs: Any, llm: FakeLLM) -> None:
    async with open_app(llm, llm_budget_usd=Decimal("0.05")) as api:
        run_id = await runs(api.start())
        run = await api.until(run_id, WAITING, "decided")
    assert Decimal(run["usage"]["cost_usd"]) <= Decimal("0.05")
    by_hand = [b for b in run["plan"]["bookings"] if b["status"] == "manual"]
    assert by_hand
    assert {b["manual"]["code"] for b in by_hand} == {"budget_reached"}
    summary = run["plan"]["summary"]
    assert summary["pending"] + summary["manual"] == 25  # nobody is lost


async def test_no_budget_at_all_sends_everyone_to_manual_handling(
    open_app: Any, runs: Any, llm: FakeLLM
) -> None:
    async with open_app(llm, llm_budget_usd=Decimal("0")) as api:
        run = await api.until(await runs(api.start()), WAITING, "decided")
    assert llm.requests == []
    assert run["status"] == "decided"
    assert run["plan"]["summary"]["manual"] == 25


async def test_a_crash_during_the_reviews_does_not_repeat_finished_ones(
    open_app: Any, runs: Any, llm: FakeLLM
) -> None:
    reached = asyncio.Event()

    async def hang(request: LLMRequest) -> None:
        if request.node == "review_case" and len(set(llm.reviewed())) > 12:
            reached.set()
            await asyncio.sleep(60)

    llm.before_reply = hang
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        async with asyncio.timeout(30):
            await reached.wait()
        await asyncio.sleep(0.3)  # let the finished ones reach the checkpoint
    second = FakeLLM()
    async with open_app(second) as api:  # the restart continues by itself
        run = await api.until(run_id, WAITING)
    assert run["plan"]["summary"]["pending"] == 25
    assert not [r for r in second.requests if r.node == "interpret_notes"]
    assert 0 < len(second.reviewed()) < 25


async def test_decisions_stored_before_a_crash_are_applied_after_it(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        await api.until(run_id, WAITING)
    # What submit() commits, without the process living long enough to resume the graph.
    async with sessionmaker() as session, session.begin():
        decisions = [{**approve(named("Novak")), "flight_key": None}]
        session.add(DecisionBatch(run_id=run_id, plan_version=1, decisions=decisions))
        await session.execute(update(Run).where(Run.id == run_id).values(status="running"))
    async with open_app(FakeLLM()) as api:
        run = await api.until(run_id, WAITING)
    assert statuses(run, "approved") == {named("Novak")}


async def test_only_one_of_two_simultaneous_submissions_wins(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        await api.until(run_id, WAITING)
        both = await asyncio.gather(
            api.decide(run_id, 1, approve(named("Novak"))),
            api.decide(run_id, 1, reject(named("Novak"))),
        )
        assert sorted(r.status_code for r in both) in ([202, 409], [202, 422])
        await api.until(run_id, WAITING)
    async with sessionmaker() as session:
        batches = await session.scalars(select(DecisionBatch).where(DecisionBatch.run_id == run_id))
        assert len(list(batches)) == 1


async def test_impossible_decisions_are_refused_with_a_reason(
    open_app: Any, runs: Any, llm: FakeLLM, named: Named, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        run = await api.until(run_id, WAITING)
        novak = named("Novak")
        tomorrow = item(run, named("Berg"))["flight"]["flight_key"]
        here = item(run, novak)["flight"]["flight_key"]
        cases = [
            ([edit(novak, tomorrow)], "minor_not_same_day"),
            ([edit(novak, here)], "already on"),
            ([edit(novak, "FCR999@2027-01-15")], "no flight"),
            ([approve("ZZZZZZ")], "not waiting"),
            ([approve(novak), reject(novak)], "only once"),
            ([{"record_locator": novak, "action": "edit"}], "flight_key is required"),
        ]
        for decisions, why in cases:
            response = await api.decide(run_id, 1, *decisions)
            assert response.status_code == 422, response.text
            assert why in response.text
        assert (await api.decide(run_id, 2, approve(novak))).status_code == 409
        assert (await api.get(run_id))["status"] == WAITING
        assert (await api.decide(uuid.uuid4(), 1, approve(novak))).status_code == 404
        assert (await api.http.get(f"/api/runs/{uuid.uuid4()}/events")).status_code == 404
    async with sessionmaker() as session:
        plans = await session.scalars(select(Plan).where(Plan.run_id == run_id))
        assert len(list(plans)) == 1


async def test_events_are_complete_in_order_and_resumable(
    open_app: Any, runs: Any, llm: FakeLLM, sessionmaker: SM
) -> None:
    async with open_app(llm) as api:
        run_id = await runs(api.start())
        # Connect while it runs, and drop the connection after ten events.
        first: list[int] = []
        async with asyncio.timeout(30):
            async for event in follow_events(sessionmaker, run_id, 0):
                first.append(int(event.id or 0))
                if len(first) == 10:
                    break
        run = await api.until(run_id, WAITING)
        everyone = [approve(b["record_locator"]) for b in run["plan"]["bookings"]]
        await api.decide(run_id, 1, *everyone)
        done = await api.until(run_id, "decided")
        response = await api.http.get(
            f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(first[-1])}
        )
    assert response.headers["content-type"].startswith("text/event-stream")
    rest = [int(x[4:]) for x in response.text.splitlines() if x.startswith("id: ")]
    assert first + rest == list(range(1, done["last_event_id"] + 1))

    events = [json.loads(x[6:]) for x in response.text.splitlines() if x.startswith("data: ")]
    finished = {e["name"] for e in events if e["kind"] == "node" and e["status"] == "finished"}
    assert {"review_case", "verify", "compose_plan", "apply_decisions"} <= finished
    assert events[-1]["status"] == "decided"
    assert {"node", "tool", "llm", "run"} == {e["kind"] for e in events}


async def test_starting_without_a_key_says_what_to_do(client: Any) -> None:
    response = client.post("/api/runs")
    assert response.status_code == 503
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]
