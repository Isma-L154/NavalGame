import pytest

from naval.rooms.room import Room
from naval.worker.do_store import DurableObjectRoomStore
from tests.worker.fakes import FakeStorage


class InterleavingStorage(FakeStorage):
    """Lets another event save the room while the first save is still waiting for storage."""

    store: DurableObjectRoomStore
    newer: Room | None = None

    async def put(self, key: str, value: str) -> None:
        await super().put(key, value)
        newer, self.newer = self.newer, None
        if newer is not None:
            await self.store.save(newer)


async def test_room_round_trips_through_storage() -> None:
    storage = FakeStorage()
    store = DurableObjectRoomStore(storage)
    assert await store.load() is None
    room = Room("ABCDEF", created_at=1.0)
    room.join("Ana", None, now=2.0, first_shooter=0)
    await store.save(room)
    # A new store, as after hibernation.
    loaded = await DurableObjectRoomStore(storage).load()
    assert loaded is not None
    assert loaded.players == room.players


async def test_delete_clears_all_storage() -> None:
    storage = FakeStorage()
    store = DurableObjectRoomStore(storage)
    await store.save(Room("ABCDEF", created_at=1.0))
    await store.delete()
    assert storage.cleared
    assert await store.peek() is None
    assert await store.load() is None


async def test_a_saved_room_is_not_read_from_storage_again() -> None:
    storage = FakeStorage()
    store = DurableObjectRoomStore(storage)
    room = Room("ABCDEF", created_at=1.0)
    await store.save(room)
    assert await store.peek() is room
    assert await store.peek() is room
    assert await store.load() is room
    assert storage.reads == 0


async def test_a_loaded_room_that_is_never_saved_is_forgotten() -> None:
    store = DurableObjectRoomStore(FakeStorage())
    await store.save(Room("ABCDEF", created_at=1.0))
    changed = await store.load()
    assert changed is not None
    changed.last_activity = 99.0
    for unchanged in (await store.peek(), await store.load()):
        assert unchanged is not None
        assert unchanged.last_activity == 1.0


async def test_a_room_whose_save_failed_is_forgotten() -> None:
    storage = FakeStorage()
    store = DurableObjectRoomStore(storage)
    await store.save(Room("ABCDEF", created_at=1.0))
    storage.failing = True
    with pytest.raises(RuntimeError):
        await store.save(Room("ABCDEF", created_at=2.0))
    stored = await store.load()
    assert stored is not None
    assert stored.created_at == 1.0


async def test_an_overtaken_save_does_not_replace_the_newer_room() -> None:
    storage = InterleavingStorage()
    store = storage.store = DurableObjectRoomStore(storage)
    storage.newer = Room("ABCDEF", created_at=2.0)
    await store.save(Room("ABCDEF", created_at=1.0))
    current = await store.peek()
    assert current is not None
    assert current.created_at == 2.0


async def test_a_room_deleted_during_a_save_stays_deleted() -> None:
    storage = FakeStorage()
    store = DurableObjectRoomStore(storage)
    put = storage.put

    async def put_then_delete(key: str, value: str) -> None:
        await put(key, value)
        await store.delete()

    storage.put = put_then_delete  # type: ignore[method-assign]
    await store.save(Room("ABCDEF", created_at=1.0))
    assert await store.peek() is None
    assert await store.load() is None
