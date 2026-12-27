# Timing: `std.wait` and the helpers of `entelia_std.timing`

**Status: SEL v0.1 design, new in this revision, for the owner's review.** It builds on [`README.md`](README.md): the
implementation standard (§8a), timed duties (§8b) and late answers (§8c). Formal, the Engine and the SDK are
unchanged. SEL has no shared Timer service. It gives two small pieces instead:
- `std.wait`, an executor that sleeps until a time and then sends one message to the executor that spawned it
  (Part I, its contract; Part II, its reference implementation);
- pure helpers in `entelia_std.timing` (§III.1).

With them, an executor meets a timed duty in one of two ways (§III.2): it holds its right in a waiting state
(Pattern A), or it spawns a Wait and goes on reacting to messages (Pattern B). No code exists yet: every row below is
`[change n]` (§II.9).

---

# Part I: public contract (`std.wait`)

## 1. Purpose

- **What it does.** Spawned with `until_ms` and an `id`, it waits until its Worker's clock reaches `until_ms`, sends
  `woke {id}` once on its channel, and ends.
- **What it promises.** `woke` never comes before `until_ms` (by the Wait's clock). It comes at most once. It never
  comes after the Wait has seen its channel's other end given back.
- **What it does not do.** It has no request, no answer, no repeat and no scheduling policy. It does not know what
  the time is for. `woke` is a wake, **never proof** that something did not happen: the caller re-checks its own
  duty (README §8b).

## 2. Endpoint

- **Obtained:** the caller spawns the Wait itself (`ctx.spawn`) and keeps the parent end of the new channel. There is
  no other way to get one, and the end is never passed: a Wait wakes the executor that made it.
- **Given back:** giving the parent end back to the Wait (a transfer over the channel itself) **cancels** it.
- **Ends in messages:** none.

## 3. Authority

The parent end carries no operation. Holding it means only that `woke` comes to its holder.

## 4. Operations

None. The Wait takes its whole request at creation, in its initial state: `{until_ms: int, id: int | str}`
(`until_ms` in milliseconds since the epoch, ≥ 0; `id` chosen by the caller, a text of at most 128 characters or an
integer). The one message it sends is the notice `woke {id}` (`P.Woke`, `protocol.py` [change 2]).

## 5. Results

- `woke {id}`: the Wait's clock reached `until_ms`.
- No `woke`: the caller gave its end back first (cancelled), or no Worker hosts `std.wait` (a deployment fault).
- A malformed initial state fails the Wait's initial-state check: the spawn is refused by the SDK, nothing runs.

## 6. Effects

No outside effect. Nothing to settle. A Wait cancelled while it sends may still deliver its `woke`; the caller
ignores a `woke` that matches no live Wait in its state (§III.2, rule B4).

## 7. Concurrency

Waits are independent. Two Waits of one caller wake in the order of their times, give or take the scheduling of
their Workers.

## 8. Lifecycle

- **Creation:** by its caller's spawn, with `until_ms` and `id`.
- **End:** after sending `woke`, it gives its end back and terminates. Cancelled, it closes the channel and terminates
  without sending. It accepts no notice: anything it receives is read and dropped.
- **Lateness.** `woke` comes at `until_ms`, plus the time for a Worker to take the Wait (none while its Worker has a
  free slot), plus one lease if a Worker is lost mid-sleep (30 s by default), plus clock skew between the Wait's and
  the caller's hosts. Specifications state their deadlines as "not before; late by at most that".

## 9. Limits

A Wait holds one activation slot of a Worker for the whole time it sleeps (README §7). Each caller bounds its live
Waits (§III.2, rule B5). The `id` is at most 128 characters.

## 10. Example

A caller that wants to be woken at `due`, written against Part I only:

```python
@state(Step.ARM)
def arm(self, ctx):                                   # spawns: one Wait; goes to: SERVE
    s = ctx.state
    s.wait_seq += 1
    ep = ctx.spawn("std.wait", {"until_ms": s.due, "id": s.wait_seq})
    s.waits.append(WaitRec(id=s.wait_seq, ep=ep, until_ms=s.due))
    ctx.enter(Step.SERVE)

@handle(P.Woke)
def woke(self, ctx, m):                               # digests: drops the Wait; the duty's state re-checks
    s = ctx.state
    s.waits = [w for w in s.waits if not (w.ep == ctx.via and w.id == m.id)]
```

---

# Part II: reference implementation (`entelia_core.wait.Wait`)

## II.1 What it provides

One sleep, then one notice. It is the asynchronous form of "wake me at this time", for any executor: Agent, Model,
Workspace, Sandbox, Auth, Interaction, Provider and outside executors alike (§III.4).

**Required contracts:** none.

## II.2 Message inventory

| In / out | Message | End | Keyed | Answer |
|---|---|---|---|---|
| in | anything | its one end | — | none (stray, counted) |
| out | `woke {id}` | its one end, once | notice | — |
| out | its end, given back over itself after `woke`; `close` of its channel when it holds both ends | — | — | — |

## II.3 Handlers

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| W1 [change 1] | anything | — | `strays += 1`; consumed | `Wait.on_any` |

## II.4 Private state (`WaitState`, format 1) [change 1]

| Field | Type, initial | Meaning | Invariant |
|---|---|---|---|
| `format` | `1` | the state format | constant |
| `step` | `SLEEP \| ANSWER \| ENDED`, `SLEEP` | the control state | — |
| `until_ms` | `int`, from the initial state | the time to wake | ≥ 0; never changes |
| `id` | `int \| str`, from the initial state | the caller's name for this Wait | never changes |
| `slice_ms` | `int`, `300_000` | the longest single activation of `SLEEP` (a policy default, README §8a) | `0 < slice_ms ≤ 300_000` |
| `strays` | `int`, `0` | messages consumed | only grows |

## II.5 State functions

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery | Code function |
|---|---|---|---|---|---|---|---|
| `SLEEP` | hold the Worker slot until `until_ms` | creation | none; heartbeats are the Worker's | none while sleeping; one at the time (`enter(ANSWER)`); one if it finds its parent end given back (`enter(ENDED)`) | `ANSWER` when `now ≥ until_ms`; `ENDED` if cancelled; else the same `SLEEP` after `RetryLater(0)` | lost while sleeping: the right expires with the lease and `SLEEP` runs again from committed state for the time left; lost after the commit: the next state runs | `Wait.sleep` |
| `ANSWER` | send `woke` once and give the end back | `SLEEP` reached the time | `woke {id}`; transfer of its end over itself | one: the notice, the transfer and `enter(ENDED)` together. If it finds its parent end given back: no send, `enter(ENDED)` | `ENDED` | lost before: sent in the next activation; after: sent once | `Wait.answer` |
| `ENDED` | close and terminate | after `ANSWER`, or cancelled | `close` of the channel if it holds both ends | one for the close; then `terminate` in the first commit of an activation with no end left | — | lost anywhere: the same step again | `Wait.ended` |

**Cancelled** means the Wait's view shows it holds both ends of its channel (the caller gave its end back) or the
channel is closed. `SLEEP` and `ANSWER` check this at the start of each activation, so a cancel is noticed at the
next slice at the latest, and `ANSWER`, which runs in its own activation, never sends to a caller that gave up.

**`SLEEP`, exactly how, with the SDK as it is** (`entelia-final` `sdk/python/src/entelia`). It is one activation
that commits nothing until the time:
1. It computes `nap = min(until_ms − now, slice_ms, deadline_left_ms − 10_000)`, with `deadline_left_ms` from
   `entelia.worker.current().deadline_left_ms` (the time before the activation would be reclaimed for its stall
   bound; `None` means no bound). The Wait class declares `budget = Budget(stall_ms=360_000)`, above its slice
   (`entelia.budget`, sdk.md §6.3); a Worker's lower ceiling only shortens the nap through `deadline_left_ms`, so the
   Wait is never reclaimed as a stall.
2. It sleeps in steps of at most 1 s, calling `current().check_live()` after each. In a process slot this is a round
   trip to the parent (`isolation.py`, op `live`); it raises `ActivationOver` if the right was lost or the Worker is
   stopping. The Worker then releases with hint 0 and another Worker takes the Wait at once; a lost right is not
   released and ends by its lease (`worker.py` `_conclude`).
3. During the nap the Worker renews the right with its heartbeats (every `lease_ms / 3`, worker.md §3); the program
   does nothing for it.
4. At the end of the nap: if `now ≥ until_ms`, `ctx.enter(ANSWER)` commits. Otherwise it raises `RetryLater(0)`: the
   Worker releases with exactly hint 0 (`worker.py` `_decide`, class `retry_later`, not paced by `idle_retry_ms`), and
   the Wait is offered again at once, from the same committed state, **with no commit between slices**.

Steps 1 to 4 are `entelia_std.timing.wait_until` (§III.1); `Wait.sleep` calls it. Nothing here needs an SDK change.

## II.6 Ends

Its one end, the child end of the channel its caller spawned it with. Given back over itself in `ANSWER`; the channel
closed in `ENDED` when the caller gave its end back. Never passed or narrowed.

## II.7 Lifecycle, timed behaviour, late answers

- Lifecycle as Part I §8. It has no timed setting of its own and spawns nothing.
- No late answers: it waits for nobody.

## II.8 Replaceability

An independent Wait honours Part I: never early, at most once, nothing after it has seen the cancel, ends by itself.
How it sleeps is its own. An executor may also meet its timed duties without any Wait (Pattern A, §III.2).

## II.9 Changes from `d0172a4`

1. **New program `std.wait`** (`packages/core/src/entelia_core/wait.py`: `Wait`, `WaitState`; handler `on_any`;
   states `sleep`, `answer`, `ended`). Tests (`packages/core/tests/test_wait.py`): a sleep shorter and longer than
   `slice_ms` (released with hint 0 between slices, no commit in the journal between them); a lowered Worker
   `stall_ms` shortens the nap and the Wait is never reclaimed; the Worker lost mid-sleep (the same Wait resumes, one
   `woke`, no replacement); a Worker stop mid-sleep (released at once, taken by another Worker); cancelled while
   sleeping (no `woke`, channel closed, terminated); cancelled between `enter(ANSWER)` and `ANSWER` (no `woke`);
   `until_ms` already past (`woke` at once).
2. **`entelia_std.timing`** (`std/src/entelia_std/timing.py`: `Deadline`, `clock`, `expired`, `remaining`,
   `wait_until`, `wait_plan`, `WaitRec`) and `P.Woke` in `protocol.py`; `std/src/entelia_std/timed.py` deleted.
   Tests (`std/tests/test_timing.py`): each helper on its edges (`expired` at exactly the due; `remaining` never
   negative; `wait_until` returns false at a slice end and true at the due, never commits; `wait_plan` for no due, an
   earlier due at the bound, a due already covered, no due left with live Waits).
3. **Package and formats:** `packages/core/src/entelia_core/entelia.yaml` gets `{type: std.wait, entrypoint:
   "entelia_core.wait:Wait", state: {version: 1, accepts: [1, 1]}, provides: []}`; `docs/operations/formats.md` gets a
   row for `std.wait` 1; `tests/state_versions.json` gets `"std.wait": {"1": <digest>}`. Test:
   `tests/test_state_formats.py`.

---

# Part III: timed duties with these pieces

## III.1 The helpers (`entelia_std.timing`)

Pure functions and one record. **A helper never spawns, sends, commits or changes the control state.** Each state
function that uses one does those things itself, visibly.

| Helper | What it is |
|---|---|
| `Deadline {due_ms: int}` | a committed record: the time a duty is due, in ms since the epoch by the Worker's clock. Kept in private state like any record |
| `clock() -> int` | the Worker's clock, in ms since the epoch |
| `expired(d, now) -> bool` | `now ≥ d.due_ms` |
| `remaining(d, now) -> int` | `max(0, d.due_ms − now)` |
| `wait_until(d) -> bool` | sleeps inside the current activation, as II.5 steps 1 to 3, until `d.due_ms` or the end of one slice, whichever is first; true when the time came. It does not commit and does not raise `RetryLater`: the calling state does |
| `WaitRec {id, ep, until_ms}` | a caller's committed record of one live Wait |
| `wait_plan(dues, waits, max_waits) -> (spawn_until \| None, give_back)` | which Wait to spawn and which ends to give back, by rules B3 and B5 below |

## III.2 The two patterns

**Pattern A, synchronous.** The executor enters a waiting state that holds its right until the time:

- A1. The state keeps a `Deadline` in committed state, set by the commit that entered it.
- A2. Each activation calls `wait_until(d)`. True: it does the duty and commits. False: it raises `RetryLater(0)` with
  no commit, and runs again at once (README §8a rule 7 allows exactly this use).
- A3. Its class declares a `Budget(stall_ms=…)` above its slice, as the Wait does.
- A4. It reacts to nothing meanwhile: a message that arrives stays unread until the waiting state ends (a handler
  that runs in a slice commits nothing, so the message is read again later). It holds a Worker slot all the time.

Use it when the executor has nothing else to do until the time: no extra executor, channel or protocol.

**Pattern B, asynchronous.** The executor spawns a Wait and rests with no hint:

- B1. Each timed duty keeps its due time in committed state (a `Deadline`, or a `*_ms` field of its record).
- B2. A **named state** of the executor spawns the Wait (`ctx.spawn("std.wait", {until_ms, id})`) and records a
  `WaitRec` in the same commit. No handler spawns, and no helper does.
- B3. The executor keeps a Wait for the **earliest** due. It spawns a new one only for a due earlier than every live
  Wait's `until_ms`. When a Wait wakes and dues remain, the next earliest gets a Wait.
- B4. Its handler of `woke {id}` drops the matching `WaitRec`. A `woke` that matches no live Wait (stale, or crossing
  a cancel) is read and dropped. The handler marks nothing as done: the state that owns the duty re-checks
  `expired(d, clock())` (the awaited answer may have come in the same activation).
- B5. **Bounded:** at most `max_waits` live Waits per executor (default 2: one for the earliest due, one for a new
  earlier due). At the bound, a newer earlier due makes the state give back the live Wait with the latest `until_ms`
  first. When no due is left, every live Wait is given back.
- B6. **Cancel = give the end back** (a transfer over the Wait's own channel), in the state that spawns Waits or in
  the ending state. A cancelled Wait sends nothing once it has seen the cancel (Part I §1).
- B7. **Ending:** before its own ends are given back, the executor gives back every live Wait. The channel of a Wait
  that woke comes back to the executor and is closed by `upkeep` (README §8a job 4).

Use it when the executor must go on reacting (answers, inputs, stops) while it waits. Precision is Part I §8's.

## III.3 Reference examples

**Pattern A**: a custom executor that retries a backend call after a pause, with nothing else to do meanwhile.

```python
class Poller(Program):
    budget = Budget(stall_ms=360_000)                 # above the slice (rule A3)

    @state(Step.PAUSE)
    def pause(self, ctx):                             # waits for: s.retry only; goes to: CALL
        if not timing.wait_until(ctx.state.retry):
            raise RetryLater(0)                       # slice over: no commit, offered again at once
        ctx.enter(Step.CALL)

    @state(Step.CALL)
    def call(self, ctx):                              # one backend call; on failure: PAUSE again
        s = ctx.state
        if self.backend.try_once(s.job):
            ctx.enter(Step.DONE)
        else:
            s.retry = timing.Deadline(timing.clock() + 30_000)
            ctx.enter(Step.PAUSE)
```

**Pattern B**: an executor with a deadline on a request it sends elsewhere, which must still read the answer.

```python
@handle(P.Reply)
def answered(self, ctx, m):                           # digests: the answer, in time or late (README §8c)
    if ctx.via == ctx.state.service and m.key == ctx.state.asked:
        ctx.state.answer = m.out

@handle(P.Woke)
def woke(self, ctx, m):                               # digests: drops the Wait (rule B4)
    s = ctx.state
    s.waits = [w for w in s.waits if not (w.ep == ctx.via and w.id == m.id)]

@state(Step.ASK)
def ask(self, ctx):                                   # waits for: the answer or the deadline; goes to: WAKE, DONE
    s = ctx.state
    if s.asked is None:
        s.asked = next_key(s)
        s.deadline = timing.Deadline(timing.clock() + 600_000)
        ctx.send(s.service, P.Call(s.asked, {"op": "work"}))
    if s.answer is not None or timing.expired(s.deadline, timing.clock()):
        ctx.enter(Step.DONE)                          # DONE gives back the Waits left (rule B7)
    elif timing.wait_plan([s.deadline.due_ms], s.waits, 2) != (None, []):
        ctx.enter(Step.WAKE)                          # otherwise: rest with no hint

@state(Step.WAKE)
def wake(self, ctx):                                  # spawns or gives back Waits only; goes to: ASK
    s = ctx.state
    until, give_back = timing.wait_plan([s.deadline.due_ms], s.waits, 2)
    for w in give_back:
        ctx.transfer(w.ep, w.ep)                      # cancel (rule B6)
        s.waits.remove(w)
    if until is not None:
        s.wait_seq += 1
        ep = ctx.spawn("std.wait", {"until_ms": until, "id": s.wait_seq})
        s.waits.append(timing.WaitRec(s.wait_seq, ep, until))
    ctx.enter(Step.ASK)
```

## III.4 Which pattern each executor uses

| Executor | Pattern | Timed duties | Where |
|---|---|---|---|
| Tool base (`ToolService`) | B | adoption of the operator's resolutions; each service's own dues through one hook | `tool.md` §II.5.4 (`WAKE`) |
| Agent | B | call, question and helper deadlines; close and dispose waits; resolver retry | `agent.md` |
| Model | B | retry of a refused or failed backend call | `model.md` |
| MCP | B | adoption only (the Tool base) | `mcp.md` |
| Workspace | B | sweep of staged parts | `workspace.md` |
| Sandbox | B | idle suspend, runtime lifetime, backend and release retries | `sandbox.md` |
| Auth | **B** (chosen) | end-lookup back-off and operator re-check, both after `Stop`. B, not A, because Auth must still read the admin `resolve` and settlement calls while it waits | `auth.md` |
| Interaction | B | question expiry | `interaction.md` |
| Provider | B | `below_wait` on a child's answer | `provider.md` |
| Registry, Session Provider, User Session, Admin User, Configurator | none | — | — |
| A simple custom executor | A | as it needs | §III.3 |

## III.5 Deployment

- **Some Worker must host `std.wait`** wherever an executor of Pattern B runs; otherwise no Wait runs and no timed
  duty fires. The configurator plans `std.wait` with every system (`admin.md`).
- **Recommended: a Worker of its own** (`types: [std.wait]`). A sleeping Wait holds an activation slot for its whole
  sleep; on a shared Worker it takes slots from other executors.
- **Slot use is counted:** at most `max_waits` (2) per Pattern B executor that has a due, so a deployment sizes the
  Wait Worker's `max_activations` by the number of executors with timed duties, times two at most. A Pattern A
  executor holds its own slot while it waits.

## III.6 A shared Timer, later

A shared Timer (one executor that keeps many callers' timers and wakes them with fewer Waits) is possible as a
separate executor built on `std.wait` and composed like any service. It is not part of v0.1, and no SEL executor
depends on one.
