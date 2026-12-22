"""Domain errors that tools return as structured results, never as stack traces."""

from typing import Literal

ErrorCode = Literal[
    "NOT_FOUND",
    "NOT_APPROVED",
    "SEAT_UNAVAILABLE",
    "WHEELCHAIR_LIMIT",
    "ROOM_UNAVAILABLE",
    "FLIGHT_CANCELLED",
    "ALREADY_BOOKED",
    "IDEMPOTENCY_CONFLICT",
]


class DomainError(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
