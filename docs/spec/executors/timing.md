# Timing: `std.wait` and the helpers of `entelia_std.timing`

**Status: SEL v0.1 design.** Timing is an **optional implementation utility**, not part of SEL's architecture (README
§0). It builds on README §8a (implementation standard), §8b (timed duties) and §8c (late answers). Formal, the Engine
and the SDK are unchanged; nothing of it is in the SDK. It has two pieces:
- `std.wait`, an executor that sends one notice to the executor that spawned it, after a time (Part I; Part II);
- pure helpers (§III.1).

**Places:** helpers `std/src/entelia_std/timing.py`; executor `packages/core/src/entelia_core/wait.py`. An executor
uses them only where it has a timed duty, in one of two patterns (§III.2); no executor is restructured around them. No
code exists yet: every row is `[change n]` (§II.4).

---

# Part I: public contract (`std.wait`)

- **Creation.** The caller spawns it (`ctx.spawn("std.wait", {until_ms, id})`) and keeps the parent end. `until_ms`:
  ms since the epoch, ≥ 0. `id`: an integer or a text of at most 128 characters. A malformed initial state is refused
  by the SDK; nothing runs. The end is never passed: a Wait notifies the executor that made it.
- **Its messages:** it sends the notice `woke {id}` (`P.Woke`, `std/src/entelia_std/protocol.py`). It has no
  operations and accepts one message, **`earlier {until_ms}`** (`P.Earlier`, revision 5), from its parent: `until_ms`
  an integer ≥ 0. It reads it at the start of its next slice (as it notices a cancel), so at most one slice (60 s by default, §III.3)
  after it arrives, and moves its `until_ms` to it if that is earlier; a later or equal one, or a malformed one, is
  read and dropped: `until_ms` never moves later. Anything else it receives is read and dropped.
- **Promise.** It **never** sends `woke` before its `until_ms` by its Worker's clock (the creation's, or an earlier
  one it has read). It sends `woke` **once**, after that time, when it is given a chance to run. It never sends after
  it has seen its cancel. A Wait told `earlier` while it sends may still deliver its `woke` for its former time; the
  caller re-checks its due (rule B4).
- **No latency bound.** How late `woke` comes depends on Worker slots, a lost Worker's lease and clock skew; scheduler
  fairness is not a deadline. Lateness is an operational metric, never a contract term.
- **Cancel:** the caller gives the parent end back (a transfer over the Wait's own channel). A Wait cancelled while it
  sends may still deliver its `woke`; the caller drops a `woke` that matches no Wait it tracks (rule B4).
- **A wake is not proof.** `woke` never shows that something did not happen: the caller re-checks its own duty.
- **End.** After `woke` it gives its end back and terminates; cancelled, it closes the channel and terminates.
- **No outside effect;** nothing to settle. It holds one Worker activation slot while it sleeps (README §7).

---

# Part II: reference implementation (`entelia_core.wait.Wait`)

## II.1 Handler and state

Two handlers: `Wait.on_earlier` [change 4]: a valid `earlier {until_ms}` below `until_ms` → `until_ms` set to it;
any other `earlier` → `strays += 1`; `Wait.on_any` [change 1]: any other message → `strays += 1`, consumed. A handler
runs at the start of an activation, before `SLEEP`: what it read is committed with `enter(ANSWER)`, and read again at
the next slice if the slice ends with `RetryLater(0)` (no commit between slices).

`WaitState`, format 2 [change 1, 4]: `step` (`SLEEP | ANSWER | ENDED`); `until_ms` (from creation; only ever lower,
by `earlier`); `id` (from creation, never changes); `slice_ms` (`60_000`; `0 < slice_ms ≤ 60_000`); `strays` (only
grows).

## II.2 State functions

| State | One responsibility | Outside calls | Commits | Next | Recovery | Code function |
|---|---|---|---|---|---|---|
| `SLEEP` [change 1] | hold the slot until `until_ms` | none | none while sleeping; `enter(ANSWER)` at the time; `enter(ENDED)` if cancelled | `ANSWER`; `ENDED`; else `RetryLater(0)` after one slice | lost mid-sleep: the lease expires, `SLEEP` runs again for the time left | `Wait.sleep` |
| `ANSWER` [change 1] | send `woke` once, give the end back | `woke {id}`; its end over itself | one: both and `enter(ENDED)`; if cancelled, only `enter(ENDED)` | `ENDED` | lost before: sent in the next activation; after: sent once | `Wait.answer` |
| `ENDED` [change 1] | close and terminate | `close` if it holds both ends | the close; then `terminate` | — | the same step again | `Wait.ended` |

**Cancelled** = its view holds both ends of its channel, or the channel is closed. `SLEEP` and `ANSWER` check it at the
start of each activation, so a cancel is noticed at the next slice at the latest.

**`SLEEP`** is `entelia_std.timing.wait_until`: it naps `min(until_ms − now, slice_ms, deadline_left_ms − 10_000)`
(`entelia.worker.current().deadline_left_ms`; the class declares `budget = Budget(stall_ms=90_000)`, above the slice),
in steps of at most 1 s, calling `current().check_live()` after each (`ActivationOver` if the right was lost or the
Worker stops). The Worker's heartbeats renew the right. At the end of the nap: `now ≥ until_ms` → `ctx.enter(ANSWER)`;
otherwise `RetryLater(0)`, released with hint 0 and offered again at once, with no commit between slices.

## II.3 Replaceability

An independent Wait honours Part I: never early, once, nothing after the cancel, ends by itself.

## II.4 Changes from `d0172a4`

1. **New program `std.wait`** (`packages/core/src/entelia_core/wait.py`: `Wait`, `WaitState`, `on_any`, `sleep`,
   `answer`, `ended`). Tests (`packages/core/tests/test_wait.py`): sleeps shorter and longer than `slice_ms` (hint 0
   between slices, no commit between them); a lowered Worker `stall_ms` shortens the nap, never reclaimed; Worker
   lost mid-sleep (one `woke`); Worker stop mid-sleep (taken by another Worker); cancelled while sleeping (no `woke`,
   channel closed, terminated); cancelled between `enter(ANSWER)` and `ANSWER` (no `woke`); `until_ms` past (`woke`
   at once).
2. **`entelia_std.timing`** (`std/src/entelia_std/timing.py`: `Deadline`, `clock`, `expired`, `remaining`,
   `wait_until`, `wait_plan`, `WaitRec`) and `P.Woke` in `protocol.py`; `std/src/entelia_std/timed.py` deleted.
   Tests (`std/tests/test_timing.py`): each helper on its edges (`expired` at the due; `remaining` never negative;
   `wait_until` false at a slice end, true at the due, never commits; `wait_plan`: no due, an earlier due at the
   bound, a due already covered, a second spawn within one slice refused, no due left with tracked Waits).
3. **Package and formats:** `packages/core/src/entelia_core/entelia.yaml` gets `{type: std.wait, entrypoint:
   "entelia_core.wait:Wait", state: {version: 1, accepts: [1, 1]}, provides: []}`; `docs/operations/formats.md` a row
   for `std.wait` 1; `tests/state_versions.json` `"std.wait": {"1": <digest>}`. Test: `tests/test_state_formats.py`.
4. **An earlier due moves the tracked Wait (revision 5, P0).** Within a slice, B3 refused a second Wait and the
   tracked one only answered at its own `until_ms`: at 10:00 a Wait for 11:00, at 10:00:05 a due at 10:00:15, and the
   executor was woken at 11:00. Now `P.Earlier {until_ms}` (`protocol.py`, `is_earlier`); `Wait.on_earlier`; `WaitState`
   format 1 → 2 (`until_ms` may only decrease; `Wait.check`); `timing.wait_plan` returns a third action, the tracked
   Wait to move earlier, and `timing.retimed` the records with it moved; every caller sends `earlier` and keeps the
   moved `WaitRec.until_ms` in the same commit (`Tool.adopting`, `Mcp.adopting`, `Model.keep_wait`,
   `Workspace.keep_waits`, `Sandbox.keep_waits`, `Auth.keep_waits`, `UserInteraction.waking`,
   `ConfiguredProvider.wake_below`, `Agent.arm_wait`, with `ToolService.retime`); `Agent.waits_kept` allows a move
   earlier in `ARM_WAIT` only. `entelia.yaml` `std.wait` `{version: 2, accepts: [2, 2]}`, `formats.md`,
   `state_versions.json`. Tests: `std/tests/test_timing.py::test_wait_plan_the_owners_scenario_moves_the_long_wait_and_spawns_none`,
   `test_wait_plan_moves_the_newest_tracked_wait_earlier_and_never_later`,
   `test_wait_plan_a_second_spawn_within_one_slice_is_refused_and_moves_the_tracked_wait_instead`;
   `packages/core/tests/test_wait.py::test_earlier_moves_its_time_at_its_next_slice_and_is_never_early`,
   `test_earlier_then_later_keeps_the_earlier_and_a_later_one_is_dropped`, `test_earlier_after_its_time_has_come_changes_nothing`;
   end to end (`inprocess.Timed` reads an `earlier` at the Wait's next slice):
   `tests/test_interaction_executor.py::test_an_earlier_due_within_the_slice_is_met_by_the_long_wait_moved_earlier`
   (the expiry by its due + one slice, one Wait spawned), `test_a_wait_moved_earlier_while_it_answers_for_its_old_time_is_harmless`.
5. **The slice a Worker setting (revision 5).** `timing.slice_ms`, `timing.wait_init`; `wait_plan` takes `slice_ms`;
   every caller spawns with `wait_init` and plans with the slice in force; `AgentState.slice_ms` (format 8 → 9),
   committed with each spawn, gates `ARM_WAIT` and `Agent.waits_kept`. Test deployments set `timing: {slice_ms: 2000}`
   (`tests/deployment.py`), and `tests/test_conversations.py`'s bounds for a given-back Wait go from 90 s to 30 s; the
   in-process benches keep the default 60 s. Tests: `test_the_slice_is_the_workers_setting_or_the_default`,
   `test_wait_plan_gates_spawns_and_give_backs_by_the_slice_it_is_given`;
   `tests/test_interaction_executor.py::test_with_a_short_slice_the_waits_and_their_gate_follow_the_workers_setting`;
   `tests/test_agent_wait.py::test_the_gate_is_the_slice_committed_with_the_last_spawn`.

---

# Part III: helpers and patterns

## III.1 Helpers (`entelia_std.timing`)

Pure functions and records. **A helper never spawns, sends, commits or changes the control state.**

| Helper | What it is |
|---|---|
| `Deadline {due_ms}` | a committed record: when a duty is due, ms since the epoch |
| `slice_ms() -> int`, `wait_init(until_ms, id) -> dict` | the slice in force (the Worker's `timing.slice_ms`, §III.3); a Wait's initial fields with it |
| `clock() -> int` | the Worker's clock, ms since the epoch |
| `expired(d, now)`, `remaining(d, now)` | `now ≥ d.due_ms`; `max(0, d.due_ms − now)` |
| `wait_until(d) -> bool` | sleeps in the current activation until `d.due_ms` or one slice ends (II.2); true at the time. Never commits or raises: the caller does |
| `WaitRec {id, ep, until_ms}` | a committed record of one tracked Wait |
| `wait_plan(dues, waits, max_waits, last_spawn_ms, now) -> (spawn_until \| None, give_back, earlier \| None)` | which Wait to spawn, which to give back, and which tracked Wait to move earlier (`(wait, until_ms)`), by rules B3, B5; `NOTHING = (None, [], None)` |
| `retimed(waits, w, until_ms) -> [WaitRec]` | the records with `w` moved to `until_ms`, for the commit that sends it `earlier` |

## III.2 Patterns

**Pattern A, synchronous:** the executor has nothing else to do until the time.
- A1. A waiting state keeps a `Deadline`, set by the commit that entered it.
- A2. Each activation calls `wait_until(d)`. True: it does the duty and commits. False: `RetryLater(0)`, no commit.
- A3. Its class declares `Budget(stall_ms=…)` above the slice.
- A4. It reacts to nothing meanwhile (a message read in a slice is read again later) and holds a Worker slot.

**Pattern B, asynchronous:** the executor must go on reacting while it waits; it rests with no hint.
- B1. Each timed duty keeps its due time in committed state.
- B2. A **named state** spawns the Wait and records a `WaitRec` (and `last_spawn_ms`) in the same commit. No handler
  or helper spawns.
- B3. It keeps a Wait for the **earliest** due, and spawns a new one only for a due earlier than every tracked Wait.
  **At most one new Wait per slice** (60 s after `last_spawn_ms`) while another Wait is tracked: it then keeps the
  tracked Wait and **moves the newest tracked Wait to the earlier due**: it sends it `earlier {until_ms}` and sets that
  `WaitRec.until_ms` in the same commit (revision 5). The Wait reads it at its next slice, so the due is met late by at
  most one slice, with no new Wait; a due later than a tracked Wait is covered and moves nothing. Its states re-check
  every due on each activation, so any message meanwhile acts on it too. With **no Wait tracked**, a due always gets a
  new Wait at once, whatever `last_spawn_ms` says, so no due is left without a wake.
- B4. Its `woke {id}` handler drops the matching `WaitRec` and marks nothing done; the state that owns the duty
  re-checks `expired(d, clock())`. A `woke` matching no tracked Wait is dropped. A `woke` for a moved Wait's former
  time (it answered before it read `earlier`) is the same: the due is re-checked, and if it has not come a new Wait
  is spawned for it at once (none is tracked then). An `earlier` that reaches the Wait's end after that end came back
  is read by the caller as a stray.
- B5. **Bound:** at most `max_waits` tracked Waits (default 2). At the bound, a newer earlier due gives back the
  tracked Wait with the latest `until_ms` first; with no due left, a Wait is given back only once its slice since `last_spawn_ms` has passed (a due coming in
  meanwhile keeps it; give-backs and spawns cannot alternate faster than one per slice). A cancelled Wait notices
  at its next slice, so **live Waits ≤ `max_waits` + those cancelled within the last slice**. Moving a Wait earlier
  spawns nothing and leaves this bound unchanged.
- B6. **Cancel** = give the end back, in the state that spawns Waits or in the ending state.
- B7. **Ending:** it gives back every tracked Wait before its own ends; a woken Wait's returned channel is closed by
  `upkeep` (README §8a).

## III.3 Deployment

**The slice is a Worker setting (revision 5).** `timing: {slice_ms}` in the Worker's configuration, an integer
`0 < slice_ms ≤ 60_000`, default `60_000` (`timing.SLICE_MS`, also the most); any other value fails the activation
that reads it (`timing.slice_ms()`). Every Worker of a system has the same value. It sets both slices of this file:
- **the Wait's**: a caller spawns with `timing.wait_init(until_ms, id)`, which adds `slice_ms`; the Wait commits it in
  its state at creation (II.1), so its naps and the moment it notices a cancel or an `earlier` never depend on the
  Worker that runs it later;
- **the caller's gate** (B3, B5): `wait_plan(…, slice_ms)` with the slice in force. An executor whose own check
  judges the gate commits the slice with each spawn and gates by the committed one: the Agent's `slice_ms`
  (`agent.md` invariant 27, `AgentState` format 9). The other callers read the setting at each plan; with one value
  per system, the bound of B5 holds with that slice.

A shorter slice wakes sleeping Waits more often (one activation per slice each) and lets a due be met sooner after
an `earlier`; test deployments use 2 s (`tests/deployment.py`), the in-process benches the default.

Some Worker must host `std.wait` wherever a Pattern B executor runs, or no timed duty fires; the Configurator plans
the type with every system (`admin.md` §4.6). Recommended: a Worker of its own (`types: [std.wait]`), with
`max_activations` sized from B5's bound times the executors with timed duties.
