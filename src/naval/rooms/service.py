import random
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from naval.domain.coordinates import Coordinate
from naval.domain.cpu import choose_shot, random_fleet
from naval.domain.errors import GameError
from naval.domain.game import Phase, other
from naval.protocol.messages import (
    ChooseFlagMessage,
    ClientMessage,
    FireMessage,
    JoinMessage,
    LeaveMessage,
    PlaceFleetMessage,
    RematchMessage,
)
from naval.protocol.views import (
    Message,
    PlayerView,
    error_message,
    joined_message,
    shot_message,
    state_message,
)
from naval.rooms.codec import room_from_json, room_to_json
from naval.rooms.room import Room


class RoomStore(Protocol):
    """Holds the room. A saved room belongs to the store: load it again before changing it."""

    async def load(self) -> Room | None:
        """The room, to change and then save."""
        ...

    async def peek(self) -> Room | None:
        """The room, only to read."""
        ...

    async def save(self, room: Room) -> None: ...
    async def delete(self) -> None: ...


class Clock(Protocol):
    def now(self) -> float: ...


class AlreadyJoined(GameError):
    code = "already_joined"


class NotJoined(GameError):
    code = "not_joined"


class RoomClosed(GameError):
    code = "room_closed"


_INTERNAL_ERROR = "internal_error"
# The CPU's fleet and shots are drawn from here; unpredictable, so a player cannot foresee them.
_SYSTEM_RANDOM = random.SystemRandom()


class InMemoryRoomStore:
    """Keeps the serialised form, so tests exercise the same codec as production."""

    def __init__(self) -> None:
        self._data: str | None = None

    async def load(self) -> Room | None:
        return None if self._data is None else room_from_json(self._data)

    async def peek(self) -> Room | None:
        return await self.load()

    async def save(self, room: Room) -> None:
        self._data = room_to_json(room)

    async def delete(self) -> None:
        self._data = None


@dataclass
class Delivery:
    """What the transport must send after an event, and to whom."""

    to_requester: list[Message] = field(default_factory=list)
    to_seats: dict[int, list[Message]] = field(default_factory=dict)
    bind_seat: int | None = None
    close_requester: bool = False
    close_all: bool = False


class RoomService:
    def __init__(
        self,
        store: RoomStore,
        clock: Clock,
        coin_flip: Callable[[], int],
        *,
        rng: random.Random = _SYSTEM_RANDOM,
    ) -> None:
        self._store = store
        self._clock = clock
        self._coin_flip = coin_flip
        self._rng = rng

    async def create(self, code: str, *, cpu: bool = False) -> bool:
        if await self.exists():
            return False
        room = Room(code, created_at=self._clock.now())
        if cpu:
            room.seat_cpu()
        await self._store.save(room)
        return True

    async def exists(self) -> bool:
        return await self._store.peek() is not None

    async def deadline(self) -> float | None:
        room = await self._store.peek()
        return None if room is None else room.next_deadline()

    async def handle(self, seat: int | None, message: ClientMessage) -> Delivery:
        room: Room | None = None
        delivery = Delivery()
        try:
            room = await self._load_for(seat)
            if room is None:
                return Delivery(to_requester=[error_message(RoomClosed.code)], close_requester=True)
            self._apply(room, seat, message, delivery)
            self._play_cpu(room, delivery)
            await self._store.save(room)
        except GameError as error:
            return self._refusal(error.code, seat, message)
        except Exception:
            # The save did not complete, so the action did not happen: say so rather than leave the
            # player waiting. Log the traceback, never the message: a join carries the seat token.
            where = room.code if room is not None else "a room that failed to load"
            print(
                f"internal error in {where}, seat {seat}, handling {message.type}:\n"
                f"{traceback.format_exc()}"
            )
            return self._refusal(_INTERNAL_ERROR, seat, message)
        self._broadcast_state(room, delivery)
        return delivery

    async def disconnected(self, seat: int) -> Delivery:
        """Call only when no open connection is bound to `seat` any more.

        The transport owns connection identity: it must unbind a connection before closing
        it after a reconnect or a leave, so that a late close event cannot mark the seat's
        new occupant as disconnected.
        """
        room = await self._store.load()
        if room is None or room.players[seat] is None:
            return Delivery()
        room.disconnect(seat, self._clock.now())
        await self._store.save(room)
        delivery = Delivery()
        self._broadcast_state(room, delivery)
        return delivery

    async def alarm(self) -> Delivery:
        room = await self._store.load()
        if room is None:
            return Delivery()
        now = self._clock.now()
        if room.is_idle(now):
            await self._store.delete()
            closed = [error_message(RoomClosed.code)]
            return Delivery(
                to_seats={s: list(closed) for s in room.connected_seats()}, close_all=True
            )
        delivery = Delivery()
        expired = room.expire(now)
        played = self._play_cpu(room, delivery)
        if expired or played:
            await self._store.save(room)
            self._broadcast_state(room, delivery)
        return delivery

    async def _load_for(self, seat: int | None) -> Room | None:
        """The room, once it is recorded that the sender in `seat` has their token.

        Messages arrive in order, so a seated message means "joined" (and its token) arrived.
        Saved on its own, so it holds even when the action itself is refused.
        """
        room = await self._store.load()
        if room is None or seat is None or room.players[seat] is None:
            return room
        if not room.token_delivered(seat):
            return room
        await self._store.save(room)
        return await self._store.load()

    def _apply(
        self, room: Room, seat: int | None, message: ClientMessage, delivery: Delivery
    ) -> None:
        now = self._clock.now()
        if isinstance(message, JoinMessage):
            if seat is not None:
                raise AlreadyJoined("this connection already has a seat")
            new_seat, token = room.join(
                message.nickname,
                message.token,
                now,
                self._coin_flip(),
                flag=message.flag,
                join_id=message.join_id,
            )
            delivery.bind_seat = new_seat
            delivery.to_requester.append(joined_message(new_seat, room.code, token))
            return
        if seat is None:
            raise NotJoined("send join first")
        if isinstance(message, ChooseFlagMessage):
            room.choose_flag(seat, message.flag, now)
        elif isinstance(message, PlaceFleetMessage):
            room.place_fleet(seat, [ship.to_placement() for ship in message.ships], now)
        elif isinstance(message, FireMessage):
            self._fire(room, seat, Coordinate(message.row, message.col), now, delivery)
        elif isinstance(message, RematchMessage):
            room.request_rematch(seat, self._coin_flip(), now)
        elif isinstance(message, LeaveMessage):
            room.leave(seat, now)
            delivery.close_requester = True

    def _play_cpu(self, room: Room, delivery: Delivery) -> bool:
        """Lets the CPU act if it can: place its fleet, or take a turn that is due."""
        seat = room.cpu_seat
        if seat is None or room.players[other(seat)] is None:
            return False
        game, now = room.game, self._clock.now()
        if game.phase is Phase.PLACING and game.boards[seat] is None:
            room.place_fleet(seat, random_fleet(self._rng), now)
            return True
        due, target_board = room.cpu_turn_at(), game.boards[other(seat)]
        if due is None or now < due or target_board is None:
            return False
        target = choose_shot(target_board.shots_received, target_board.sunk_ships, self._rng)
        self._fire(room, seat, target, now, delivery)
        return True

    @staticmethod
    def _fire(room: Room, seat: int, target: Coordinate, now: float, delivery: Delivery) -> None:
        shot = shot_message(seat, target, room.fire(seat, target, now))
        for s in room.connected_seats():
            delivery.to_seats.setdefault(s, []).append(shot)

    @staticmethod
    def _refusal(code: str, seat: int | None, message: ClientMessage) -> Delivery:
        # A connection whose join failed holds no seat and must not linger.
        failed_join = seat is None and isinstance(message, JoinMessage)
        return Delivery(to_requester=[error_message(code)], close_requester=failed_join)

    @staticmethod
    def _broadcast_state(room: Room, delivery: Delivery) -> None:
        players = [
            None
            if p is None
            else PlayerView(p.nickname, p.flag, p.connected, p.wants_rematch or p.cpu)
            for p in room.players
        ]
        for seat in room.connected_seats():
            state = state_message(room.code, seat, room.game, players)
            delivery.to_seats.setdefault(seat, []).append(state)
