# Differential security review: room kept in memory (#120)

**Date:** 2026-11-29 · **Scope:** `feat/room-in-memory` vs `main` · **Strategy:** DEEP (moves the step that retires a seat's join id: mandatory review per `CLAUDE.md`)

## Change

- `DurableObjectRoomStore` keeps the last saved room in memory. `load()` hands it over, `save()` and `delete()` drop it first, and only a completed save brings it back.
- `RoomStore` gains `peek()`, used by `exists()` and `deadline()`.
- The block that records "this seat has its token" moves from `handle` to `_load_for`, which loads the room again after saving it.

## Risk classification

| File | Risk | Why |
|---|---|---|
| `src/naval/worker/do_store.py` | HIGH | Every rule is enforced against the room it returns: a wrong room means wrong seats, tokens or turns |
| `src/naval/rooms/service.py` | HIGH | Seat authentication (join id) and the only caller of the store |
| Tests, specification | LOW | No production code |

## History

The moved block comes from e44dee9 (#48, "a join whose reply was lost gets its seat back"). Its three conditions (a seat, a seated player, a join id still set) and its separate save are preserved.

## Blast radius

`RoomStore` has one consumer, `RoomService` (12 call sites: four `load`, two `peek`, five `save` and one `delete`), and one production construction, `GameRoom.__init__`: one store per Durable Object instance, so a room can never be served to another room.

## Findings

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | INFO | A player sends an action that is refused halfway, hoping that the unsaved change stays in memory. | Handled: `load()` gave the room away and nothing was saved, so the next event reads storage. Tested for refusals, exceptions and failed saves, including after the first seated message, which saves before the action runs. |
| 2 | INFO | Two events interleave around a save and the older room replaces the newer one in memory. | Handled: the write counter discards a room whose save was overtaken by a save or a delete. Input gates already block events during storage calls; the counter covers the gap until the Python coroutine resumes. |
| 3 | INFO | Two events that both read storage before either saves can still lose an update. | Unchanged by this PR: it needs both reads to miss memory, which is what every event did before. Between a load from memory and its save there is no suspension point, so the window is smaller than before. |
| 4 | INFO | A write that is acknowledged but not flushed leaves memory ahead of storage. | Handled by the platform: if the write fails, the output gate discards the outgoing messages and the object restarts, which drops the memory. |
| 5 | INFO | A failed save of the "token arrived" step is logged without the room code. | Accepted: the traceback is still logged, and neither version logs the message. |

No HIGH, MEDIUM or LOW findings.

## Evidence

- `tests/worker/test_do_store.py` and `tests/rooms/test_service.py`; the service fixture runs its tests over both stores.
- Mutation checks: not handing the room over, not dropping it on a write, not dropping it on a delete, ignoring an overtaken save, not loading again after the token save, and reading the deadline with `load()` each make a test fail.
- 36 integration tests against `pywrangler dev`; Semgrep clean.

## Coverage limits

- Hibernation is simulated with a new store over the same storage; the runtime's own eviction is not driven by a test.
- CPU time in production has to be measured after the deploy.
