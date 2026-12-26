from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


class ChargeLimitReached(Exception):
    """Signals an Apify pay-per-event run limit; the Actor should stop cleanly."""


class ChargingGuard:
    """Serialize and deduplicate billing calls; never bill empty or unsaved work."""

    def __init__(
        self,
        charge: Callable[[str, int], Awaitable[object]],
        get_value: Callable[[str], Awaitable[object]],
        set_value: Callable[[str, object], Awaitable[object]],
        *,
        enabled: bool,
    ) -> None:
        self._charge = charge
        self._get_value = get_value
        self._set_value = set_value
        self._enabled = enabled
        self._lock = asyncio.Lock()
        self.limit_reached = False
        self._charged: set[str] = set()

    async def load(self) -> None:
        keys = await self._get_value("CHARGED_EVENTS")
        if isinstance(keys, list):
            self._charged = set(keys)

    async def charge_saved(
        self,
        event_name: str,
        event_key: str,
        *,
        saved: bool,
        meaningful: bool,
    ) -> bool:
        if not saved or not meaningful or self.limit_reached:
            return False
        async with self._lock:
            if event_key in self._charged:
                return False
            if not self._enabled:
                logger.info("billing_disabled", extra={"event_name": event_name, "event_key": event_key})
                self._charged.add(event_key)
                return False
            try:
                result = await self._charge(event_name, 1)
            except Exception as exc:
                text = f"{type(exc).__name__}: {exc}".lower()
                if "limit" in text and ("charge" in text or "payment" in text or "event" in text):
                    self.limit_reached = True
                    logger.warning("charge_limit_reached", extra={"event_name": event_name})
                    raise ChargeLimitReached(str(exc)) from exc
                # Billing errors are diagnostic, not a reason to discard successful crawl output.
                logger.exception("charge_failed", extra={"event_name": event_name, "event_key": event_key})
                return False
            charged_count = getattr(result, "charged_count", 1)
            limit_reached = getattr(result, "event_charge_limit_reached", False)
            if charged_count < 1 and limit_reached:
                self.limit_reached = True
                logger.warning("charge_limit_reached", extra={"event_name": event_name})
                raise ChargeLimitReached(f"No {event_name} events remain within the run charge limit")
            if charged_count < 1:
                logger.info("event_not_charged", extra={"event_name": event_name})
                return False
            self._charged.add(event_key)
            await self._set_value("CHARGED_EVENTS", sorted(self._charged))
            if limit_reached:
                self.limit_reached = True
                logger.info("charge_limit_reached_after_charge", extra={"event_name": event_name})
                raise ChargeLimitReached(f"Run charge limit reached after {event_name}")
            return True


def billing_enabled(*, is_at_home: bool) -> bool:
    """Enable billing on Apify and the SDK's local test ledger when requested."""
    test_mode = os.getenv("ACTOR_TEST_PAY_PER_EVENT", "").strip().lower() == "true"
    if test_mode and not is_at_home:
        logger.info("pay_per_event_test_mode", extra={"billing": "simulated"})
        return True
    return is_at_home
