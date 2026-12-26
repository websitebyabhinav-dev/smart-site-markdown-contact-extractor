import pytest

from charging import ChargeLimitReached, ChargingGuard


class MemoryStore:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value):
        self.values[key] = value


@pytest.mark.asyncio
async def test_charge_only_saved_meaningful_work_and_deduplicate():
    store = MemoryStore()
    charges = []

    async def charge(event_name, count):
        charges.append((event_name, count))

    guard = ChargingGuard(charge, store.get, store.set, enabled=True)
    assert not await guard.charge_saved("page-extracted", "empty", saved=True, meaningful=False)
    assert not await guard.charge_saved("page-extracted", "unsaved", saved=False, meaningful=True)
    assert await guard.charge_saved("page-extracted", "page:1", saved=True, meaningful=True)
    await guard.load()
    assert not await guard.charge_saved("page-extracted", "page:1", saved=True, meaningful=True)
    assert charges == [("page-extracted", 1)]


@pytest.mark.asyncio
async def test_charge_limit_is_reported_for_clean_shutdown():
    store = MemoryStore()

    async def charge(_event_name, _count):
        raise RuntimeError("pay per event charge limit reached")

    guard = ChargingGuard(charge, store.get, store.set, enabled=True)
    with pytest.raises(ChargeLimitReached):
        await guard.charge_saved("page-extracted", "page:1", saved=True, meaningful=True)
    assert guard.limit_reached


@pytest.mark.asyncio
async def test_sdk_charge_result_stops_after_last_allowed_event():
    store = MemoryStore()

    class Result:
        charged_count = 1
        event_charge_limit_reached = True

    async def charge(_event_name, _count):
        return Result()

    guard = ChargingGuard(charge, store.get, store.set, enabled=True)
    with pytest.raises(ChargeLimitReached):
        await guard.charge_saved("page-extracted", "page:1", saved=True, meaningful=True)
    assert guard.limit_reached
    assert "page:1" in store.values["CHARGED_EVENTS"]


@pytest.mark.asyncio
async def test_non_ppe_charge_result_does_not_stop_or_fail_run():
    store = MemoryStore()

    class Result:
        charged_count = 0
        event_charge_limit_reached = False

    async def charge(_event_name, _count):
        return Result()

    guard = ChargingGuard(charge, store.get, store.set, enabled=True)
    assert not await guard.charge_saved("contact-bundle-found", "contacts:1", saved=True, meaningful=True)
    assert not guard.limit_reached
    assert "CHARGED_EVENTS" not in store.values
