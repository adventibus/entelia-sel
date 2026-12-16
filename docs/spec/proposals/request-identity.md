# Proposal: one request identity, `(session, seq)` (SEL-02)

**Status:** revision 3, 2026-12-16. Nothing here is built yet.
- The identity `(SessionIdentity, Sequence)` was approved on 2026-12-16, under six conditions.
- The lane construction was approved in principle on 2026-12-16, under eight required revisions.
  Revision 3 makes them; §10 maps each one to where it is handled.
- Checked against Formal 0.1.2, `entelia-formal` `v0.1.2` (`a2ff65c`; same Lean as `6ff47db` but two doc comments) (SEL7.3 I0–I4, SEL-16,
  `ResultsGrounded`; `UserExecutor.RecordMonotone`, `retired`, `acknowledged`, `acknowledges`).
- It needs Engine E-09, generation-fenced inputs (§5). E-09 is generic and knows nothing of SEL.
- It replaces the identity part of [`ingress-record-release.md`](ingress-record-release.md).

## 1. Today's defects

- `U` deduplicates by the client's `key` but retires by `seq < watermark`. One `seq` can therefore
  hold several entries, and a retired key can come back under a new `seq` or under none.
- Requests without `seq` are never retired, so the record grows without limit.
- The release is not recorded. Formal I0 retires a key only in a commit that records an
  authorized acknowledgement, so `U` has no committed ground for it.
- The checker `ingress` finds none of these.

## 2. Rules

**State of `U`.** It replaces `watermark`; `requests` and `conflicts` are keyed by `seq`:

```
next_seq : ℕ                                     the first number never handed out
lanes    : lane id → {owner, from, low, to, by, open, over}
                                                 from ≤ low ≤ to; by: who released last
requests : seq → entry                           every seq lies in [low, to) of a lane
bytes    : ℕ                                     the bytes of the entries kept (R9)
```

One definition carries the design:

> **`seq` is retired** iff `seq < next_seq` and no lane has `low ≤ seq < to`.

**R1. Identity.**
- A request is `(session, seq)`. `key` is an optional label: stored, and never read by any rule.
- JSON object keys are strings, so the record's key is the decimal form of `seq`. Wherever `U`
  picks "the first" request it picks the numerically lowest (`"10" < "9"` as strings).

**R2. Reserve (fenced by `at`).**
- The input is `reserve {lane, at}`. The lane id is 128 random bits, drawn by the client; `at` is
  the `next_seq` the client last read (`GET …/lanes`).
- **Granted:** if no lane has that id and `at = next_seq`, `U` grants `[next_seq, next_seq + 1024)`
  to the authenticated user and sets `next_seq` to its end.
- **Repeated:** if a live lane has that id, the same owner and `from = at`, nothing changes. This
  is the idempotent case.
- **Refused:** in every other case nothing changes:
  - `at ≠ next_seq` and no such live lane: a delayed or stale reserve, including one that comes
    back after its lane was finished and dropped;
  - the id is held by someone else;
  - a limit of R9 is reached.
- So a reserve is idempotent only while its lane lives. A delayed reserve never makes a new lane,
  because `next_seq` has moved past its `at`. No tombstone is needed. A refused client reads again
  and reserves under a new id with the new `at`.

**R3. Request.**
- The input is `{lane, seq, op, …}`. It is taken only if:
  - the lane exists and is `open`;
  - the requester owns it;
  - `low ≤ seq < to`;
  - R9's limits hold.
- Otherwise nothing is recorded except the `refused` count.
- Same `seq` with an equal request: a retry; nothing is written.
- Same `seq` with a different request: a conflict; the entry is unchanged and the `seq` is marked.
- "Equal" compares every field except `assertion`, `key` and `generation`.

**R4. Release.**
- The input is `release {lane, below}`. It sets `low := below` and `by := u`, and drops the lane's
  entries and conflict marks under `below`.
- It is admitted only if all of these hold:
  - `u` is the lane's owner (under R7) or the session's principal;
  - `low < below ≤ to`;
  - every entry of the lane under `below` was `done` **in the commit's view**. A reply read in the
    same commit does not count: its entry becomes `done` in that commit and may be released only
    in a later one, so a result is always committed before its release;
  - no outstanding call of `U` names any of those entries.
- Otherwise nothing changes. A release carries no `seq` and makes no entry. Repeating it changes
  nothing.

**R5. Finished lanes.**
- A lane with `low = to` is finished. It holds no number, but its `by` and `low` are the recorded
  acknowledgement, so it must survive the commit that finished it.
- Two transitions remove it: the first marks finished lanes `over`, the second drops the lanes
  marked `over`.
- A commit takes at most one transition, after its inputs (`entelia.program.translate`), so the
  drop always comes in a later commit.
- Until it is dropped, the lane counts toward the limits.

**R6. Unsequenced requests** are refused by the gateway (`400 seq_required`, nothing submitted)
and by `U` (counted only). `reserve`, `release` and `close` are the only inputs without a `seq`.

**R7. Delegates: explicit, never implied.**
- `reserve`, `release` and `close` are delegable scopes like `task`. A delegation covers them only
  if its scope names them.
- `Allow` must also grant `session:reserve`, `session:release` and `session:close`.
- A delegate may release or close only lanes it owns. The principal may release or close any lane.
- **Owning a lane grants no visibility.** Reading a request's status or result follows `Visible`
  (SEL7.3): the principal, or an observer the observer policy admits for that request. A delegate
  who submitted a request sees its result only if the observer policy admits it.
- **Revoking a delegation.** Today delegations only grow; a revoke operation is an F.6 lifecycle
  item. When it exists, it must, in the commit that revokes:
  - close (R10) every lane the delegate owns;
  - refuse the delegate's later reserve, request, release and close.
  
  Entries already taken still settle, and only the principal can release them.

**R8. Delegating.**
- The `delegate` request adds its delegation at intake, with its `seq`, but its entry is
  `accepted`; a transition makes it `done`.
- Authorization reads the delegations of the commit's **view** (I0), so a delegation added at
  intake authorizes nothing in the commit that adds it.
- I4 also wants the entry present at the end of the commit that adds the delegation, and it is:
  the entry is `accepted`, so no release in that commit can remove it (R4).

**R9. Limits.** Each one is checked at intake; a refusal counts and changes nothing.

| Limit | Default | Scope |
|---|---|---|
| open lanes per owner | 16 | owner |
| lanes per session, open or closed and not yet dropped | 64 | session |
| entries per session (`requests`) | 4 096 | session |
| entry bytes per session (`bytes`: the stored entries, request and result) | 64 MiB | session |
| one request body | 1 MiB | gateway (as today) |

- The defaults are provisional, to be set by the F.6 measurements.
- The worst case is therefore bounded by the session, not by each user. 16 users × 16 lanes ×
  1 024 numbers × 1 MiB is no longer reachable: it is capped at 4 096 entries and 64 MiB.
- Once `end` is admitted, `reserve` and every request except `end` are refused. `release` and
  `close` remain, so that the session can drain and end (`session_over`).

**R10. Close: fencing a lane without taking it over.**
- `close {lane}` sets `open := false`.
- A closed lane takes no request, from anyone. That includes a late request still on its way from
  the client that lost the lane.
- Entries already taken settle as usual, and the lane can still be released. Once released to
  `to`, it is finished (R5).
- A closed lane does not count toward its owner's 16 open lanes, but it does count toward the
  session's 64 lanes.
- **No lane is ever used by two clients.** There is no takeover. A client that needs to send more
  reserves a new lane.

## 3. Why it is built this way

- **Server-side ranges.** If clients chose numbers, two clients sending the same text under the
  same `seq` would look like a retry, and one request would be lost silently.
- **One bound per lane, not per user.** One user's two tabs hold two lanes. With a bound per user,
  one tab's release would retire the other tab's unread answers and unused numbers.
- **A release is not a numbered request.** `U` ends itself only when `requests` is empty. A release
  kept as an entry would never be released, and a user whose clients lost their lanes could not
  release, for want of a number.
- **`below ≤ to`.** A bound past the numbers handed out would retire later lanes at birth, with no
  new acknowledgement (I0).
- **A release is refused, not lowered.** Its recorded acknowledgement then says exactly what it
  retired, and two successive ones always differ (I0: the acknowledgement is new to the view).
- **Close instead of takeover.** Revision 2 let a client take over a lost lane. Two live clients
  could then send different work under one `seq` and have it merged as a retry. Close makes the
  lost client's use end atomically, and new work always goes into a fresh lane.
- **`at` on reserve.** A delayed reserve whose lane is gone cannot create a lane, because `next_seq`
  has moved past it.

## 4. User API

| Call | Answer |
|---|---|
| `GET /v1/sessions/{id}/lanes` | `{next_seq, generation, lanes}`. Each lane has `owner`, `from`, `low`, `to`, `open` and `next` (one past its highest recorded `seq`, or `low`). The caller sees its own lanes; the principal sees all |
| `PUT /v1/sessions/{id}/lanes/{lane}` `{at, generation}` | `200 {lane, from, low, to, generation}` once committed. `202` if not yet: repeat the call. `409 stale` when `at` is old: read again and reserve a new id. `409 lane` for another's id. `429 lanes` at a limit. `409 generation_changed` |
| `POST …/lanes/{lane}/close` `{generation}` | `202`; `409 lane`; `409 generation_changed` |
| `POST …/requests` `{lane, seq, generation, op, …}` | `202 {seq}`; `400 seq_required`; `409 lane`; `409 closed`; `409 released`; `429 quota`; `409 generation_changed {generation}` |
| `POST …/requests` `{op: "release", lane, below, generation}` | `202`; `200` if already done; `400` past `to`; `409 unsettled`; `409 lane`; `409 generation_changed` |
| `GET …/lanes/{lane}/requests/{seq}` | `{status: accepted\|dispatched\|done\|retired\|unknown, result?, conflict?, generation, journal_length}` |
| `POST …/prompts/{iota}` `{lane, seq, generation, answer}` | as a request |

- **Every input is fenced.** The gateway submits every mutating input (reserve, close, request,
  release, respond) with the `generation` the client sent, as E-09's `expected_generation`. The
  Engine refuses it in the transaction that would store it if the generation has changed (§5).
  The gateway's own read of the generation only answers early.
- **Reads carry the generation.** Every read returns `generation` and `journal_length`. A client
  that sees a generation different from the one it sent with a request treats that request's
  `unknown` or `retired` as an **unknown outcome** (§5).
- **What `retired` and `unknown` mean.** Neither means "not executed". `unknown` is the answer
  whenever the lane does not exist (any more), does not hold the `seq`, or the caller may not see
  it.
- **A read names its lane**, because a restore can hand the same numbers to another client's lane.
  With `seq` alone, a client could read another client's result as its own.
- **Other details:**
  - a `task`'s answer names its `conversation`;
  - `conflict: true` is added to the entry's status, and the first request's result stays readable;
  - a `202` can still end in a refusal by `U`, which the client sees as a `seq` that stays
    `unknown`, or a `low` that does not move.

**Recovering at the limit.** A client never touches a lane it did not reserve, except by the user's
explicit choice at the 16-lane limit. The client then shows the user their lanes (`GET …/lanes`),
and the user may:
- **release** a lane up to `to`, if its entries are settled: its unread answers are gone;
- **close** a lane whose entries are not settled. Requests of the lost client still on their way are
  refused, the entries settle, their results stay readable to the principal, and the lane is
  released later.

The session-wide limits (R9) still leave room to do this, because release and close need no lane.

## 5. Restore

A restore puts back `U`'s lanes, entries, `low` and `next_seq`. An input that a removed record took
is **not** offered again (Engine api.md §4, `rolled_back`).

**The hazards** that revision 2 left as a limitation:
1. **Check, then submit.** The gateway reads generation 5, a restore makes it 6, and then the
   gateway submits a retry of request 7. Request 7 had run before the restore, so it runs again.
2. **Submitted, not yet taken.** A retry submitted under generation 5 is still pending when the
   restore runs. Today pending inputs stay pending across a restore and are taken afterwards.

**E-09, generation-fenced inputs (Engine, generic, opt-in).**
- `submit_input(alias, body, expected_generation)`: in the write transaction that would store the
  input, the Engine compares the generation. If it differs, nothing is stored and the answer is
  `409 generation_changed {generation}`. This closes hazard 1.
- **A fenced input belongs to the generation it named.** It is offered (`pending_inputs`) and taken
  only while that generation is current. After a restore it is never taken, and its status becomes
  `fenced {generation}`: never taken, and never to be. This closes hazard 2.
- Inputs submitted without `expected_generation` behave as today.
- **What E-09 knows.** It knows inputs and generations, nothing of SEL. Since generations only
  increase, a fenced-out input is out for good.

**The remaining cases.**
- **A late commit by a pre-restore Worker** is refused: a restore ends every right (D-R1, existing
  Engine tests).
- **A client with an `unknown` after a generation change** never resends on its own. Sending again
  under the new generation is the user's decision, and the client presents it as one.
- **Request identity and external-effect identity are different things:**
  - `(session, seq)` identifies a request **within a retained history**. A restore can hand the
    same numbers out again.
  - An external effect is identified by the SEL3 call that caused it: channel name and key. Channel
    names are allocated from rights and never reused, restores included (CEM G3), so a call made
    after a restore never shares an identity with one made before it.
  - Consequently, a `deduplicated` Tool does **not** deduplicate across a restore.
- **Work restored to before an external call** is SEL-04's case, not this proposal's. Example: an
  Agent whose state goes back to before a Tool call that already ran. SEL-04 must decide it and
  test it (directive F.7 §6.4).
  - Until SEL-04 passes, production restricts live restore of SEL sessions. An operator restore
    with sessions live is refused by the deployment's runbook, or followed by the SEL-04 resolution
    procedure.
  - No automatic re-execution is allowed.

**Workspace paths.** A conversation's id is the name of its Agent's channel, which is never
allocated twice, restores included (§6, item 3). So an archived transcript is never overwritten.

## 6. Audit of every `key` use (approval condition 3)

| # | Where | Change |
|---|---|---|
| 1 | `user.py` `requests`, `take_input`, `release` | R1–R10 |
| 2 | `user.py` `conflicts` | marks by `seq`, dropped by the release |
| 3 | `user.py` `conversations`, `open` | id = the channel name allocated by the `open` dispatch (as `prompt_id`); the answer is `{conversation: <name>}`; a one-shot `task` records the same name |
| 4 | Workspace transcript paths (`user.py`, the Agent harness) | the id of item 3 |
| 5 | `user.py` `Caller.send(…, request=key)` (8 sites), `first` | `request=seq`; numeric order |
| 6 | `gateway.py` requests, prompts, release; new lane calls | §4; every submit fenced (E-09) |
| 7 | `checks.py` `ingress`, `_dispatch`, `_agent` | §7. The conversation and `home` checks use the recorded conversation |
| 8 | Interaction service | unchanged: its keys are SEL3 call keys. Its T0 is SEL-01 |
| 9 | Core `admin.py` operator ingress | not the User API. It also keeps `results` forever: F.6 |
| 10 | Clients: `tests/deployment.py`, `deploy/reference/scenarios.py`, about 130 calls in 16 test files | one helper that reads `next_seq`, reserves, numbers requests, carries `generation` and releases |
| 11 | Policies: `deploy/reference/launch.py`, `tests/deployment.py`, `tests/test_backends.py` | R7 |
| 12 | `docs/spec/user-api.md` §3 | rewritten to §4 and §5 |
| 13 | SDK: `entelia` `client.py` `submit_input` | E-09's `expected_generation` |

Found by the audit, for F.6 and not SEL-02: `conversations`, `prompts` and `delegations` only grow.
R9 bounds requests, not those.

A session written by the old program is not migrated: there are no users and no release. Its state
does not decode, so it does not start.

## 7. Checker

`ingress` imports nothing from `user.py`. It decides from two sources:
- the committed states of `U`;
- **input evidence**: for each commit, the inputs it took. A test deployment records each submitted
  input body without its assertion, with the principal its token was minted for and its Engine
  input id. The Engine's `input_status` maps input ids to records.

**What the evidence can and cannot show.** The assertion itself is never committed, by design.
Whether an input was genuinely authenticated is therefore shown by the negative integration tests
(forged, expired and other-principal tokens are refused), not by this checker. That is the
checker's stated boundary.

Between two successive states of `U` (commit `r`), it requires:

1. **Counter.** `next_seq` never falls. The new lanes exactly cover `[old next_seq, new next_seq)`,
   1 024 numbers each, with no overlap. Each new lane is grounded in a `reserve` input taken by `r`
   whose `at` was the old `next_seq` and whose principal is the owner.
2. **Lanes.** A lane keeps `owner`, `from` and `to`. `low` never falls, and `open` never returns to
   true.
3. **Grounded release.** If `low` rose, `r` took a `release` input for that lane with
   `below = new low` and principal `by`. `by` is the owner (under R7) or the principal, and Allow
   holds, all by the **earlier** state's delegations. Recording `low` and `by` without such an
   input is a violation: the state alone could be forged.
4. **Grounded close.** If `open` fell, `r` took a `close` input for that lane from the owner (R7)
   or the principal.
5. **Reserve authorization.** A new lane's owner is the principal or a delegate with the `reserve`
   scope, and Allow holds. The limits of R9 hold.
6. **Lane removal.** A lane disappears only if it was finished in the earlier state.
7. **Entry placement.** Every entry's `seq` is in `[low, to)` of a lane whose owner is the entry's
   `by`. A new entry's lane was open in the earlier state, and `r` took the request's input.
8. **Entry removal.** An entry disappears only if its lane's `low` rose past it in `r` and it was
   `done` in the **earlier** state. A reply waiting unread does not count (R4).
9. **ResultsGrounded.** A recorded result is kept, or removed together with its entry when its
   `seq` is retired. A result new in `r` is for a `seq` not retired at the end of `r`. A reply that
   arrives late for a retired `seq` records nothing.
10. **Existing checks, by `seq`.** I1, I2 and I4, with authorization by the earlier state's
    delegations.

**Mutation tests.** A hand-made history per way to break each rule (§8) includes the forged
acknowledgement case: `low = to` and `by = principal`, with no release input taken.

## 8. Tests (approval condition 5; revision 3: three classes)

The three classes live in separate files and are counted separately.

| Class | File | Purpose | Marker |
|---|---|---|---|
| **Baseline regression** | `tests/test_baseline_regressions.py` | the defects of the code as it is today, on today's API (no lanes): the Phase 1 evidence, kept unchanged | `xfail(strict=True)` per defect, removed in the commit that fixes it |
| **Construction acceptance** | `tests/test_request_identity.py` | revision 3 built correctly: lanes, R1–R10, the gateway, restore and E-09, restart | `LANES` until built, then none |
| **Contract conformance** | `tests/test_contract_regressions.py` | Formal contract violations found by the implementation **and** by the checker, independently: SEL-01 (T0) and SEL-02/ACK (I0, `ResultsGrounded`) | defect markers |

- A baseline test sends no `reserve` and uses no lane, so it fails today because of the defect
  alone. The tests of revision 2 that sent `reserve` to today's code are construction tests and are
  filed as such.
- Phase 3 ends with no `xfail` in any of the three files.

**Construction acceptance, on the program:**

| Area | Tests |
|---|---|
| Identity | retry; conflict; the same `key` on two numbers is two requests; 100 retries make one entry; numeric order past 9 |
| Reserve | repeated → the same lane; stale `at` → refused; a delayed reserve after its lane was finished and dropped makes no lane; another's id |
| Lanes | an unknown lane, another's lane, a number outside the lane; a closed lane refuses a late request; the limits of R9, per owner and per session, including bytes |
| Release | by a stranger; by a delegate on another's lane; by a delegate without the `release` scope; past `to`; over an entry not `done` in the view; a reply and its release in one commit (refused); repeated; one lane's release leaves the same user's other lane alone |
| Recovery | 16 lost lanes: close and release free the limit without using any lane |
| One commit, several inputs | a delegate and the delegate's first request; reserve, request and release; two releases of one lane, by owner and principal |
| Finished lanes | kept in the commit that finishes them; dropped later; a late request is refused |
| Visibility | a delegate owning a lane does not see a result the observer policy denies |
| Session end | after `end`, reserve is refused; the last release ends the session |
| Restore (E-09) | a submit with an old generation is refused; an input pending at a restore is never taken (`fenced`); a lane from after the restore point is refused; the old transcript is not overwritten; a pre-restore lane reads nothing of the lane now holding its numbers |
| Restart | duplicates are still found after a Worker restart and an Engine restart |

**Engine E-09** (in `entelia`):
- a generation change between the check and the store is refused in the storing transaction;
- a fenced input pending at a restore is not offered, not taken by a commit (`inputs_ignored`), and
  reports `fenced`;
- an unfenced input behaves as before;
- the history checker models fenced inputs;
- the SDK passes `expected_generation`.

## 9. Formal correspondence

| Formal (`v0.1.2`) | Here |
|---|---|
| key κ | `seq` |
| `record`: `accepted`, `dispatched` | the entry; later states refine them |
| `retired` | the definition in §2 |
| `acknowledged` (in data) | for each lane with `low > from`: the release `(lane, from, below = low, by)` |
| `acknowledges` | that release, for every `seq` with `from ≤ seq < below` |
| a newly retired key has a new, authorized acknowledgement | R4 is the only rule that retires a number, and it raises `low`; checker rule 3 grounds it in an input |
| a retired key stays retired | `low` and `next_seq` never fall; new lanes take numbers from `next_seq` on; R5 drops only lanes that hold none |
| a retired key is never dispatched | it has no entry and takes none |
| `ResultsGrounded` | a result goes only with its retired entry (R4); a late reply for a retired `seq` records nothing (checker rule 9) |

`RetireBound` is not used: here the retired keys are not those under one number. The contract,
`RecordMonotone`, is general, so `UserExecutor.Contract` needs no change. This table states the
correspondence. It is not a refinement proof: the checker and the tests stand in for one.

## 10. The required revisions of 2026-12-16, where each is handled

| # | Requirement | Here |
|---|---|---|
| 1 | E-09, fenced submission; pending inputs across restore | §5; Engine, Phase 2 |
| 2 | no unsafe takeover; exclusive, fenced ownership | R10, §3, §4 |
| 3 | reserve idempotency after finished-lane reclamation | R2 (`at`) |
| 4 | the checker: grounding, authorization from the view, reply consumption, ResultsGrounded | §7 rules 3, 8, 9, 10 |
| 5 | generation on every mutating operation; generation-aware reads; request and effect identity | §4, §5 |
| 6 | delegated reserve and release explicitly authorized; ownership grants no visibility | R7 |
| 7 | session-wide limits on lanes, requests and bytes; safe recovery at the limit | R9, §4 |
| 8 | defect evidence kept apart from construction tests; markers removed on the fix | §8 |
