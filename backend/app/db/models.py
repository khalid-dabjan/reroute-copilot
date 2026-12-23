"""Tables for the mock airline systems. Every row belongs to a run (run_id)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

FLIGHT_STATUSES = ("scheduled", "cancelled")
LOYALTY_TIERS = ("none", "silver", "gold", "platinum")
APPROVAL_KINDS = ("rebooking", "hotel")
APPROVAL_STATUSES = ("approved", "revoked")
# seeded: data only, no agent. running: the graph is working. awaiting_approval: waiting for
# the manager. decided: every booking is approved or in manual handling. failed: see error.
RUN_STATUSES = ("seeded", "running", "awaiting_approval", "decided", "failed")
MANUAL_SCOPES = ("booking", "hotel")
TRACE_KINDS = ("run", "node", "tool", "llm")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _run_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=_utcnow, server_default=func.now())


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (CheckConstraint(_in("status", RUN_STATUSES), name="status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scenario: Mapped[str] = mapped_column(String(32))
    reference_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24), default="seeded", server_default="seeded")
    error: Mapped[str | None] = mapped_column(Text)
    budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    # Trace events are numbered per run. Taking the next number locks this row, so events
    # commit in order and a reader that resumes after number N never misses one.
    last_event_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = _created_at()


class Flight(Base):
    __tablename__ = "flights"
    __table_args__ = (
        UniqueConstraint("run_id", "flight_no", "departure_date"),
        CheckConstraint(_in("status", FLIGHT_STATUSES), name="status"),
        CheckConstraint("arrives_at > departs_at", name="times"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    flight_no: Mapped[str] = mapped_column(String(8))
    departure_date: Mapped[date] = mapped_column(Date)
    origin: Mapped[str] = mapped_column(String(3))
    via: Mapped[str | None] = mapped_column(String(3))
    destination: Mapped[str] = mapped_column(String(3))
    departs_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    arrives_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))


class SeatInventory(Base):
    """Free seats on a flight. One cabin class only. Locked with FOR UPDATE on every write."""

    __tablename__ = "seat_inventory"
    __table_args__ = (
        CheckConstraint("seats_free >= 0", name="seats_free"),
        CheckConstraint(
            "wheelchair_used >= 0 AND wheelchair_used <= wheelchair_limit", name="wheelchair"
        ),
    )

    flight_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flights.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[uuid.UUID] = _run_fk()
    seats_free: Mapped[int] = mapped_column(Integer)
    wheelchair_limit: Mapped[int] = mapped_column(Integer)
    wheelchair_used: Mapped[int] = mapped_column(Integer, default=0)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        UniqueConstraint("run_id", "record_locator"),
        CheckConstraint(
            "(onward_flight_no IS NULL) = (onward_destination IS NULL)"
            " AND (onward_flight_no IS NULL) = (onward_departs_at IS NULL)",
            name="onward",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    record_locator: Mapped[str] = mapped_column(String(6))
    flight_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("flights.id"), index=True)
    # Free text written by the passenger. Untrusted data, never instructions.
    note: Mapped[str | None] = mapped_column(Text)
    onward_flight_no: Mapped[str | None] = mapped_column(String(8))
    onward_destination: Mapped[str | None] = mapped_column(String(3))
    onward_departs_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Passenger(Base):
    __tablename__ = "passengers"
    __table_args__ = (
        CheckConstraint("age >= 0", name="age"),
        CheckConstraint(_in("loyalty_tier", LOYALTY_TIERS), name="loyalty_tier"),
        CheckConstraint("NOT unaccompanied_minor OR age < 18", name="minor"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    first_name: Mapped[str] = mapped_column(String(64))
    last_name: Mapped[str] = mapped_column(String(64))
    age: Mapped[int] = mapped_column(Integer)
    loyalty_tier: Mapped[str] = mapped_column(String(16))
    needs_wheelchair: Mapped[bool] = mapped_column(Boolean)
    unaccompanied_minor: Mapped[bool] = mapped_column(Boolean)


class Hotel(Base):
    __tablename__ = "hotels"
    __table_args__ = (
        UniqueConstraint("run_id", "code"),
        CheckConstraint("rooms_free >= 0", name="rooms_free"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    airport: Mapped[str] = mapped_column(String(3))
    rooms_free: Mapped[int] = mapped_column(Integer)


class Approval(Base):
    """A manager's approval for one write: one booking to one flight, or to one hotel."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(_in("kind", APPROVAL_KINDS), name="kind"),
        CheckConstraint(_in("status", APPROVAL_STATUSES), name="status"),
        CheckConstraint(
            "(kind = 'rebooking' AND flight_id IS NOT NULL AND hotel_id IS NULL AND rooms IS NULL)"
            " OR (kind = 'hotel' AND hotel_id IS NOT NULL AND flight_id IS NULL AND rooms > 0)",
            name="target",
        ),
        # One approval per booking, kind and plan version. NULL versions (dev command) are free.
        UniqueConstraint("run_id", "booking_id", "kind", "plan_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    flight_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("flights.id"))
    hotel_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hotels.id"))
    rooms: Mapped[int | None] = mapped_column(Integer)
    plan_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    approved_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class Rebooking(Base):
    __tablename__ = "rebookings"
    __table_args__ = (
        UniqueConstraint("run_id", "idempotency_key"),
        UniqueConstraint("run_id", "booking_id"),
        CheckConstraint("passenger_count > 0", name="passenger_count"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"))
    flight_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("flights.id"))
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approvals.id"))
    passenger_count: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class HotelBooking(Base):
    __tablename__ = "hotel_bookings"
    __table_args__ = (
        UniqueConstraint("run_id", "idempotency_key"),
        UniqueConstraint("run_id", "booking_id"),
        CheckConstraint("rooms > 0", name="rooms"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"))
    hotel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("hotels.id"))
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approvals.id"))
    rooms: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class OutboxMessage(Base):
    """Drafted passenger messages. Never sent anywhere. Written from M6."""

    __tablename__ = "outbox_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class Plan(Base):
    """One immutable plan version. A manager's edit creates the next version."""

    __tablename__ = "plans"
    __table_args__ = (UniqueConstraint("run_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    version: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()


class DecisionBatch(Base):
    """One submission from the manager, stored before the graph resumes, so a crash in
    between cannot lose it."""

    __tablename__ = "decision_batches"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    plan_version: Mapped[int] = mapped_column(Integer)
    decisions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ManualHandling(Base):
    """Work for staff, with a reason: a whole booking, or only its hotel."""

    __tablename__ = "manual_handling"
    __table_args__ = (
        UniqueConstraint("run_id", "booking_id", "scope"),
        CheckConstraint(_in("scope", MANUAL_SCOPES), name="scope"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id"), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    code: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    plan_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()


class LLMCall(Base):
    """One request to the model, for cost and latency. Holds no prompt or output text."""

    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = _run_fk()
    node: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(40))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cache_read_tokens: Mapped[int] = mapped_column(Integer)
    cache_write_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()


class TraceEvent(Base):
    """What happened, in order, with a short summary. Never the model's reasoning."""

    __tablename__ = "trace_events"
    __table_args__ = (CheckConstraint(_in("kind", TRACE_KINDS), name="kind"),)

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24))
    subject: Mapped[str | None] = mapped_column(String(40))
    summary: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()


EMBEDDING_DIMENSIONS = 384

# Section titles weigh more than body text in full-text ranking.
_SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english', doc_title || ' ' || section_title), 'A') || "
    "setweight(to_tsvector('english', body), 'B')"
)


class PolicySection(Base):
    """One numbered section of a policy document. Reference data shared by every run."""

    __tablename__ = "policy_sections"
    __table_args__ = (
        UniqueConstraint("doc_id", "version", "section_number"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from", name="effective_dates"
        ),
        Index("ix_policy_sections_search_vector", "search_vector", postgresql_using="gin"),
    )

    # For example HOTEL-v2#3: document, version and section number.
    section_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    doc_id: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    section_number: Mapped[int] = mapped_column(Integer)
    doc_title: Mapped[str] = mapped_column(String(200))
    section_title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    # sha256 of the embedded text and model name: unchanged hash means no re-embedding.
    content_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float]] = mapped_column(VECTOR(EMBEDDING_DIMENSIONS))
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed(_SEARCH_VECTOR_SQL, persisted=True)
    )
    ingested_at: Mapped[datetime] = _created_at()
