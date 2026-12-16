# Proposal: one request identity, `(session, seq)` (SEL-02)

**Status:** revision 2, 2026-12-16, for the user's approval. Nothing here is built. The identity
`(SessionIdentity, Sequence)` is approved (2026-12-16, six conditions); this is its construction.
Checked against Formal 0.1.2 at `entelia-formal` `306f678` (SEL7.3 I0–I4, SEL-16;
`UserExecutor.RecordMonotone`, `retired`, `acknowledged`, `acknowledges`). It replaces the identity
part of [`ingress-record-release.md`](ingress-record-release.md).

## 1. Today's defect

- `U` deduplicates by the client's `key` but retires by `seq < watermark`: one `seq` can hold
  several entries, and a retired key can come back under a new `seq` or none.
- Requests without `seq` are never retired, so the record grows without limit.
- The release is not recorded. Formal I0 retires a key only in a commit that records an authorized
  acknowledgement, so `U` has no committed ground for it.
- The checker `ingress` finds none of these.

## 2. Rules

**State of `U`** (replaces `watermark`; `requests` and `conflicts` are keyed by `seq`):

```
next_seq : ℕ                                    the first number never handed out
lanes    : lane id → {owner, from, low, to, by, over}  from ≤ low ≤ to; by: who released last
requests : seq → entry                          every seq lies in [low, to) of a lane
```

One definition carries the design:

> **`seq` is retired** iff `seq < next_seq` and no lane has `low ≤ seq < to`.

**R1. Identity.** A request is `(session, seq)`. `key` is an optional label, stored and never read by
any rule. JSON object keys are strings: the record's key is the decimal form of `seq`, and wherever
`U` picks "the first" request it picks the numerically lowest (`"10" < "9"` as strings).

**R2. Reserve.** `reserve {lane}` gives a lane of 1 024 numbers: `[next_seq, next_seq + 1024)`, owned
by the authenticated user. The client draws the lane id (128 random bits), so repeating a reserve
returns the same lane. An id held by someone else is refused. An owner has at most 16 lanes.

**R3. Request.** `{lane, seq, op, …}` is taken only if the lane exists, the requester owns it and
`low ≤ seq < to`. Otherwise nothing is recorded but the `refused` count.
- Same `seq`, equal request: a retry; nothing is written.
- Same `seq`, different request: a conflict; the entry is unchanged and `seq` is marked.
- "Equal" compares every field except `assertion`, `key` and `generation`.

**R4. Release.** `release {lane, below}` sets `low := below` and `by := u`, and drops the lane's
entries and conflict marks under `below`. It is admitted only if:
- `u` is the lane's owner or the session's principal;
- `low < below ≤ to` (at or under `low` it was already done: nothing changes);
- every entry of the lane under `below` is `done` and named by no outstanding call of `U`.

Otherwise nothing changes. `below` is never lowered for the client. A release carries no `seq` and
makes no entry; repeating it changes nothing.

**R5. Finished lanes.** A lane with `low = to` is finished. It holds no number, but `by` and `low`
are the recorded acknowledgement, so it must survive the commit that finished it. Two transitions
remove it: the first marks finished lanes `over`, the second drops lanes marked `over`. A commit
takes at most one transition, after its inputs (`entelia.program.translate`), so the drop is always
in a later commit. Until then the lane counts toward the 16.

**R6. Unsequenced requests** are refused by the gateway (`400 seq_required`, nothing submitted) and
by `U` (count only). `reserve` and `release` are the only inputs without `seq`.

**R7. Delegates.** A delegation of any operation also covers `reserve`, and `release` of the
delegate's own lanes. This is part of "covers", used by `admitted` and by the checker; nothing is
added to the recorded scope. `Allow` must grant `session:reserve` and `session:release`, so the
reference and test policies change.

**R8. Delegating.** The `delegate` request adds its delegation at intake, with its `seq`, but its
entry is `accepted`; a transition makes it `done`. `admitted` ignores a delegation whose entry is
still `accepted`. Both halves are needed, because one commit can take several inputs:
- I4 wants the entry present at the end of the commit that adds the delegation. Were it `done` at
  intake, as today, a release taken in the same commit would remove it.
- I0 authorizes by the delegations of the commit's **view**. Today a delegate's request taken in the
  same commit already uses the new delegation.

## 3. Why it is built this way

- **Server-side ranges.** If clients chose numbers, two clients sending the same text under the same
  `seq` would look like a retry, and one request would be lost silently.
- **One bound per lane, not per user.** Two tabs of one user hold two lanes. With a bound per user,
  one tab's release would retire the other's unread answers and unused numbers.
- **A release is not a numbered request.**
  - `U` ends itself only when `requests` is empty (`session_over`). A release kept as an entry would
    never be released itself, and no session would end.
  - A user whose clients lost their lanes could not release for want of a number.
- **`below ≤ to`.** A bound beyond the numbers handed out would retire later lanes at birth, with no
  new acknowledgement (I0).
- **A release is refused, not lowered.** The recorded acknowledgement then states exactly what it
  retired, and two successive ones always differ (I0: the acknowledgement is new to the view).

**Bound.** `U`'s ingress state is at most 16 lanes per user plus the entries not yet released, at
most 16 384 per user. Limits on their bytes (a `file` request may carry 1 MiB) are F.6's.

## 4. User API

| Call | Answer |
|---|---|
| `PUT /v1/sessions/{id}/lanes/{lane}` | `200 {lane, from, low, to, generation}` once committed; `202` if not yet (repeat the call); `409 lane` another's id; `429 lanes` at 16 |
| `GET /v1/sessions/{id}/lanes` | the caller's lanes (the principal: all), each with `owner`, `from`, `low`, `to` and `next` (one past its highest recorded `seq`, or `low`) |
| `POST …/requests` `{lane, seq, generation, op, …}` | `202 {seq}`; `400 seq_required`; `409 lane`; `409 released`; `409 generation_changed {generation}` |
| `POST …/requests` `{op: "release", lane, below, generation}` | `202`; `200` if already done; `400` past `to`; `409 unsettled`; `409 lane`; `409 generation_changed` |
| `GET …/lanes/{lane}/requests/{seq}` | `{status: accepted\|dispatched\|done\|retired\|unknown, result?, conflict?, generation, journal_length}` |
| `POST …/prompts/{iota}` `{lane, seq, generation, answer}` | as a request |

- Neither `retired` nor `unknown` means "not executed". `unknown` is the answer whenever the lane
  does not exist (any more), does not hold `seq`, or is not visible to the caller.
- A read names its lane because a restore can hand the same numbers to another client's lane: by
  `seq` alone, a client could read another's result as its own.
- A `task`'s answer also names its `conversation`, so its client can find the transcript.
- `conflict: true` is added to the entry's status. Today a conflict hides the first request's result.
- The gateway's checks only answer early; `U` decides. A `202` can still end in a refusal, which the
  client sees as a `seq` that stays `unknown`, or a lane whose `low` does not move.

**Lost clients.** A new client reserves its own lane and leaves the others alone: `GET …/lanes`
cannot tell a lost lane from another open tab's. Only at the 16 limit does it show the user the
lanes, and only by the user's choice does it:
- release a lane up to `to`. Requests of that lane still on their way are then refused, and its
  unread answers are gone;
- or, if an unsettled request prevents that, take the lane over and send from `next` on, for example
  `stop` or `end`. Two clients using one lane at once could merge equal requests.

## 5. Restore

A restore puts back `U`'s lanes, entries, `low` and `next_seq`. An input taken by a removed record is
**not** offered again (Engine api.md §4, `rolled_back`), so a request whose record was removed exists
only if its client sends it again. Its effect may already have happened.

- **The hazard.** A lane reserved before the restore point survives. Request 7, run after that point,
  is absent again. A client that retries 7 automatically would run it twice.
- **The rule.** Each request and release carries the `generation` its client last saw. If it is not
  the current one, the gateway answers `409 generation_changed` and submits nothing.
- **The client** reads its requests again. One now `unknown` has an **unknown outcome**. Sending it
  again under the new generation is the user's decision, never automatic.
- **Residual, stated in the User API:** `U` cannot see the generation, and the gateway reads it
  before it submits. A request that was on its way while the restore ran, sent or not yet taken, can
  be taken afterwards even if another copy ran before. Closing this needs a guarded submit in the
  Engine; it is not claimed.

A reserve repeated after a restore may get the same numbers under the same id; the generation check
covers those too.

**Workspace paths.** A conversation's id becomes the name of its Agent's channel, which is never
allocated twice, restores included (§6, item 3). An archived transcript is never overwritten.

## 6. Audit of every `key` use (approval condition 3)

| # | Where | Change |
|---|---|---|
| 1 | `user.py` `requests`, `take_input`, `release` | R1–R6 |
| 2 | `user.py` `conflicts` | marks by `seq`, dropped by the release |
| 3 | `user.py` `conversations`, `open` | id = the channel name allocated by the `open` dispatch, as `prompt_id`; the answer is `{conversation: <name>}`. A one-shot `task` records the same name in its entry |
| 4 | Workspace transcript paths (`user.py`, the Agent harness) | use the id of item 3 |
| 5 | `user.py` `Caller.send(…, request=key)` (8 sites), `first` | `request=seq`; numeric order |
| 6 | `gateway.py` requests, prompts, release; new lane calls | §4 |
| 7 | `checks.py` `ingress`, `_dispatch` | §7. The check that a conversation comes from its `open` request looks the request up by the conversation id; it must match the request's recorded answer instead. `_agent` compares the Agent's `home` with the request's key: now with the recorded conversation |
| 8 | Interaction service | unchanged: its keys are SEL3 call keys. Its T0 is SEL-01 |
| 9 | Core `admin.py` operator ingress | not the User API. It also keeps `results` forever: F.6 |
| 10 | Clients: `tests/deployment.py`, `deploy/reference/scenarios.py`, about 130 calls in 16 test files | one helper that reserves, numbers, carries `generation` and releases |
| 11 | Policies: `deploy/reference/launch.py`, `tests/deployment.py`, `tests/test_backends.py` | R7 |
| 12 | `docs/spec/user-api.md` §3 | rewritten to §4 and §5 |

Found by the audit, for F.6 and not SEL-02: `conversations`, `prompts` and `delegations` only grow.

A session written by the old program is not migrated: there are no users and no release. Its state
does not decode, so it does not start.

## 7. Checker

`ingress` decides from committed states only. It imports nothing from `user.py`. Between two
successive states of `U` it requires:
1. `next_seq` never falls. The new lanes exactly cover `[old next_seq, new next_seq)`, 1 024 numbers
   each, without overlap: a gap would be numbers retired without an acknowledgement.
2. A lane keeps `owner`, `from` and `to`; `low` never falls. If `low` rose, `by` is the owner or the
   principal and `Allow` (with R7) holds for `release`. A new lane counts as having had `low = from`.
3. A new lane's owner is the principal or a delegate, with `Allow` for `reserve`. An owner has at
   most 16 lanes.
4. A lane disappears only if it was finished in the **earlier** state.
5. Every `seq` is in `[low, to)` of a lane whose owner is the entry's `by`.
6. An entry disappears only if its lane's `low` rose past it and it was `done` in the earlier state,
   or its reply was waiting there unread (a commit can read the reply and then the release).
7. The existing I1, I2 and I4 checks, by `seq`; authorization by the **earlier** state's delegations.

## 8. Tests (approval condition 5)

**The Phase 1 tests must change before the construction is built.** They send `seq` without a lane.
The construction refuses that, so several would still fail after a correct fix. Marked `xfail`, they
would then count as expected failures, and the suite would stay green without testing anything.

1. Rewrite the SEL-02 and ACK tests and their guards to this design, with a lane in every setup and
   `lanes` and `low` in place of `watermark`.
2. Each must fail today because of its defect. A test that only lacks a feature (no lanes yet) is a
   construction test and is not counted as a defect test. Set up by sending `reserve` as an input,
   never by building `lanes` into the state; assert on entries.
3. Remove each marker in the commit that fixes its defect. Phase 3 ends with no `xfail` in the file.

| Area | Tests, on the program |
|---|---|
| Identity | retry; conflict; the same `key` on two numbers is two requests; 100 retries make one entry; numeric order past 9 |
| Lanes | a repeated reserve returns the same lane; unknown lane, another's lane, number outside it; the 16 limit; 16 lost lanes recovered through `GET` and release |
| Release | by a stranger; by a delegate on another's lane; past `to`; over an unsettled entry; repeated; one lane's release leaves the same user's other lane alone |
| One commit, several inputs | delegate and its release; delegate and the delegate's first request; a reply and the release of its request; reserve, request and release; two releases of one lane by owner and principal |
| Finished lanes | finished and kept in that commit; dropped by a later reserve; a late request for it is refused |
| Session end | after `end` and the last release the session ends itself |
| Restore | an old `generation` is refused; a lane from after the restore point is refused; the old transcript is not overwritten; a lane from before the restore reads nothing of the lane that now holds its numbers |
| Restart | duplicates are still found after a Worker and an Engine restart |

On the checker, one hand-made history for each way to break each of the seven rules of §7, and one
valid history that uses them all and passes.

## 9. Formal correspondence

| Formal (`306f678`) | Here |
|---|---|
| key κ | `seq` |
| `record`: `accepted`, `dispatched` | the entry; later states refine them |
| `retired` | the definition in §2 |
| `acknowledged` (in data) | for each lane with `low > from`: the release `(lane, from, below = low, by)` |
| `acknowledges` | that release, for every `seq` with `from ≤ seq < below` |
| a newly retired key has a new, authorized acknowledgement | R4 is the only rule that retires a number, and it raises `low` |
| a retired key stays retired | `low` and `next_seq` never fall; a new lane takes only numbers from `next_seq` on; R5 drops a lane that holds none |
| a retired key is never dispatched | it has no entry and takes none |

- **`RetireBound` is not used.** It states that the retired keys are those under one number. Here
  they are not, so `retireBound_monotone` does not apply; the row above gives the argument. The
  contract itself (`RecordMonotone`) is general, so `UserExecutor.Contract` needs no change.
- **The commit that finishes a lane** still holds the acknowledgement at its end, by R5.
- **Open in Formal: `ResultsGrounded`.** Beside the contract, it says that a recorded task result is
  kept in every later state. Any release of an answered request breaks that, today's included, and
  so does any other realization of I0's retirement. Formal 0.1.2 should allow a result to go with
  its retired key. It is the user's decision; until then this contract is not met, and the contract
  table says so.
