from typing import Any

from naval.rooms.codec import room_from_json, room_to_json
from naval.rooms.room import Room

_ROOM_KEY = "room"


class DurableObjectRoomStore:
    """RoomStore over Durable Object storage (`ctx.storage`).

    Keeps the last saved room in memory, because rebuilding it replays every shot of the game.
    Loading hands that room over, so only a completed save brings it back: changes that were
    refused or failed to save are never seen again.
    """

    def __init__(self, storage: Any) -> None:
        self._storage = storage
        self._saved: Room | None = None
        self._writes = 0

    async def load(self) -> Room | None:
        saved, self._saved = self._saved, None
        return await self._read() if saved is None else saved

    async def peek(self) -> Room | None:
        return await self._read() if self._saved is None else self._saved

    async def save(self, room: Room) -> None:
        data = room_to_json(room)
        write = self._begin_write()
        await self._storage.put(_ROOM_KEY, data)
        # Another event may have written while this one waited for storage.
        if write == self._writes:
            self._saved = room

    async def delete(self) -> None:
        self._begin_write()
        # deleteAll also drops any leftover keys, so an idle room costs nothing afterwards.
        await self._storage.deleteAll()

    async def _read(self) -> Room | None:
        data = await self._storage.get(_ROOM_KEY)
        return None if data is None else room_from_json(str(data))

    def _begin_write(self) -> int:
        self._saved = None
        self._writes += 1
        return self._writes
