"""A spending limit per run, checked before each request is sent."""

import asyncio
from decimal import Decimal


class BudgetExceededError(RuntimeError):
    """The next request could cost more than the run has left."""


class RunBudget:
    """Reserve the worst case, send, then settle with the real cost.

    When a reservation does not fit because of requests still running, it waits for them:
    they usually cost far less than their reservation. Once one request is refused, the run
    stops spending for good, so the outcome does not depend on which small call still fits.
    """

    def __init__(self, limit: Decimal, spent: Decimal) -> None:
        self.limit = limit
        self.spent = spent
        self._reserved = Decimal(0)
        self._stopped = False
        self._changed = asyncio.Condition()

    async def reserve(self, amount: Decimal) -> None:
        async with self._changed:
            while True:
                if self._stopped or self.spent + amount > self.limit:
                    self._stopped = True
                    self._changed.notify_all()
                    raise BudgetExceededError(
                        f"budget of ${self.limit} reached (${self.spent:.4f} spent)"
                    )
                if self.spent + self._reserved + amount <= self.limit:
                    self._reserved += amount
                    return
                await self._changed.wait()

    async def settle(self, *, reserved: Decimal, actual: Decimal) -> None:
        async with self._changed:
            self._reserved -= reserved
            self.spent += actual
            self._changed.notify_all()
