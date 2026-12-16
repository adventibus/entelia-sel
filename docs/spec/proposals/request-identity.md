# Proposal: one request identity, `(session, seq)` (SEL-02)

**Status:** revision 5, 2026-12-16. **Built** and merged into `develop` (PR #1, `ca551de`); see `docs/spec/user-api.md`.
- The identity `(SessionIdentity, Sequence)` was approved on 2026-12-16, under six conditions.
- The lane construction was approved in principle on 2026-12-16, under eight required revisions.
  Revision 3 made them; §10 maps each one to where it is handled.
- Revision 3 was approved in principle on 2026-12-16, with four corrections before SEL-02 is built
  and one for SEL-04. Revision 4 makes them (§11).
- Revision 4's lane construction and R0–R8, R10 were approved on 2026-12-16. Revision 5 corrects R9
  (§12): every control request is its own request, control entries count toward the session's
  limits with a headroom that work cannot use, and the fixtures follow the control-lane limit and
  explicit delegation.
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
lanes    : lane id → {owner, kind, from, low, to, by, open, over}
                                                 kind: work | control (R9)
                                                 from ≤ low ≤ to; by: who released last
requests : seq → entry                           every seq lies in [low, to) of a lane
                                                 full?: the numbers refused for want of room,
                                                 a bit set of constant size (R9)
```

One definition carries the design:

> **`seq` is retired** iff `seq < next_seq` and no lane has `low ≤ seq < to`.

**R0. One commit, several inputs.** A commit may take several inputs (reserves, requests, releases,
lane closes) of one session. `U` applies them in the order of the commit's input list, each against
the state the earlier ones left, with three exceptions that read the commit's **view** (the state
before the commit):
- **authorization**: Allow and the delegations (R7, R8; I0);
- **a release's `done` check** (R4);
- **a lane's use**: a request, release or `lane_close` names a lane that exists in the view. A lane
  granted in a commit takes nothing else until a later one. The client learns a lane only when its
  reserve is committed (§4), so this refuses nothing a correct client sends.

Consequences, each a construction test (§8):
- two reserves with the same `at` in one commit: the first is granted (it moves `next_seq`), the
  second refused as stale (R2). A second reserve whose `at` is the first one's `to` is granted;
- a reserve and a request for its lane in one commit: the reserve is granted, the request refused;
- a request and a release over it in one commit: the release is refused (the entry is not `done` in
  the view);
- a `lane_close` and a later request on that lane in one commit: the request is refused; in the
  other order the request is taken, then the lane closes.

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
- Same `seq` with an equal request: a retry; nothing is written. Numbers are equal by value (`0.5`,
  `5e-1`: programs.md §19).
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
and by `U` (counted only). `reserve`, `release` and `lane_close` are the only inputs without a `seq`.

**Names.** `lane_close {lane}` (R10) fences a lane. It is not the existing `close {conversation}`
request, which closes a conversation and is a numbered control request (R9). They have different
ops, scopes (`session:lane_close`, `session:close`), API routes and checker rules.

**R7. Delegates: explicit, never implied.**
- `reserve`, `release` and `lane_close` are delegable scopes like `task`. A delegation covers them
  only if its scope names them.
- `Allow` must also grant `session:reserve`, `session:release` and `session:lane_close`.
- A delegate may release or `lane_close` only lanes it owns. The principal may release or `lane_close` any lane.
- **Owning a lane grants no visibility.** Reading a request's status or result follows `Visible`
  (SEL7.3): the principal, or an observer the observer policy admits for that request. A delegate
  who submitted a request sees its result only if the observer policy admits it.
- **Revoking a delegation.** Today delegations only grow; a revoke operation is an F.6 lifecycle
  item. When it exists, it must, in the commit that revokes:
  - `lane_close` (R10) every lane the delegate owns;
  - refuse the delegate's later reserve, request, release and `lane_close`.
  
  Entries already taken still settle, and only the principal can release them.

**R8. Delegating.**
- The `delegate` request adds its delegation at intake, with its `seq`, but its entry is
  `accepted`; a transition makes it `done`.
- Authorization reads the delegations of the commit's **view** (I0), so a delegation added at
  intake authorizes nothing in the commit that adds it.
- I4 also wants the entry present at the end of the commit that adds the delegation, and it is:
  the entry is `accepted`, so no release in that commit can remove it (R4).

**R9. Limits.** Each is checked at intake. A refusal counts and changes nothing else.

| Limit | Default | Applies to |
|---|---|---|
| open work lanes per owner | 16 | work reserves |
| work lanes per session, open or closed and not yet dropped | 64 | work reserves |
| open control lanes per owner; closed ones not yet dropped | 1; 4 | control reserves |
| entries per session, work and control | 4 096 | all requests; work stops at 4 096 − 256 |
| bytes of `U`'s state, with the room reserved for answers | 2.7 MiB: what one commit can carry (below) | all requests; work stops one eighth below |
| what one request carries | `file` 1.1 MiB; `task`, `message` 255 KiB; any other 17 KiB | `U`, and the gateway before it accepts |
| one request body | 1 MiB | gateway (as today) |

The counts are provisional (kept on 2026-12-16), to be set by the F.6 measurements. They are
deployment settings (`session_limits` in the runtime configuration), so that tests use small ones.

**Bytes: every commit `U` needs fits in the Engine's limit** (corrected 2026-12-17). The earlier
bound, 64 MiB of entries, was above what the Engine takes: it refuses a commit above
`max_request_bytes` (16 MiB by default, and at most), and a commit carries the whole state several times,
in base64. A session over it could never commit again. The bound now follows from that limit
(`entelia_std.bounds`; programs.md §18), and `session_limits.bytes` can only lower it. A deployment that
lowers the Engine's `server.max_request_bytes` gives its Workers and its gateway the same value as
`max_request_bytes`.

- **What is counted** is the state as it is committed, plus, for every request not answered yet, the
  room its answer may need: 113 KiB for `task`, `message` and `refresh`; 1.1 MiB for a `read` or
  `list` that was dispatched; twice the answer for `respond`; 1 KiB for any other (8 KiB more where a
  conversation is made). A request is admitted only if it fits with all of them.
- **A read waits for its room.** A `file` `read` or `list` is dispatched only when its answer has
  room. It stays `accepted` while another read is still to be answered; with none, the session is full
  of what was not released, and `U` answers `quota` itself.
- **A file's content is held once.** Once a request is dispatched, its entry keeps each text of
  more than 256 characters by its digest and length (`{sha256, chars}`); the text itself is in the
  outstanding call, and nowhere once it is answered. The conflict rule (R3) needs the digest only.
- **An answer above its room is not recorded.** `U` answers `result_too_large` itself (`own: true`).
  The standard services keep their own answers below it.
- **A question** is taken only while it has room (half of the headroom, then the rest once the
  session is ending); until then it stays unread on its channel, and is shown later. Settled
  questions are kept as R5 of interaction-lifecycle.md says, but no more than half the headroom of
  them, always the last one.
- **A refusal is visible.** The gateway answers before it accepts: `413 too_large`,
  `429 quota`, `400 bad_request` for a value no commit can hold (a lone surrogate, `NaN`). When
  only `U` can see it, the status of the request is `{status: "refused", reason: "quota"}`: nothing
  was done, and the same `seq` may be sent again when there is room, or released like a number never
  used. A request `U` can never hold is recorded, without its content, as its own answer
  `too_large` or `bad_request`.
- **Not bounded by `U`:** what a program of somebody else's writes into its own channel. The Engine
  restates everything unread on a channel when one message of it is read, so a peer that fills its own
  channel beyond the limit stops that channel, and only that one.

**Every request is its own request.** A control request (`respond`, `stop`, `close {conversation}`,
`end`) is a numbered request like any other: its `seq` is its identity, R2–R4 decide retries and
conflicts by `seq` alone, and Allow and the delegations authorize it by its own operation. Two
control requests with different `seq`s are two requests, whatever their targets. Each makes its
own entry, and its result says what it did: for example `already_stopped`, `already_answered`, or
`unknown_prompt` for a prompt that does not exist (any longer, e.g. after a restore). No request is
ever answered as another one.

**No target bypasses a limit.** A control entry counts toward the session's entries and bytes like
a work entry, whether its target exists or not. What keeps control possible is headroom, not
exemption: work requests are refused at 256 entries and an eighth of the bytes below the session's limits, so that
room is left for control requests only. A control request that names a nonexistent or arbitrary
target, like any other, can use that room up. Then it is freed by releasing settled entries, and a
release is never refused for a limit.

**What a limit never blocks:**
- **Reclamation.** `release` and `lane_close` name an existing lane, and the transitions that drop
  finished lanes (R5) run whatever the counts. None of them is counted or refused for a limit.
  Control entries settle by the SEL executors' own commits, with no external effect, so a full
  session can always free room by releasing.
- **Getting a lane for control.** Each owner may hold one open control lane, which takes only
  control requests, beyond the work-lane limits. A lost control lane is closed (`lane_close`) and
  replaced; closed control lanes count only toward a cap of 4 per owner, which a release of their
  settled entries frees (R5 then drops them).
- **Ending.** `end` is admitted whatever the counts, once per session: an `end` after an admitted
  one is answered by R2–R4 if it is the same `seq`, and refused (`already_ending`) otherwise.
- **Accepted requests keep their responsibilities.** A refusal never removes, changes or releases
  an entry, a conflict mark or a lane. An entry taken before a limit was reached settles as usual.

**During termination.** Once `end` is admitted, work-lane reserves and new work are refused, and
so are `stop` and `close {conversation}`: the `end` transition closes every open conversation
itself (`close_on_end`), so they have nothing left to do. Control-lane reserves, `respond`,
`release` and `lane_close` remain, so that pending prompts can still be answered and the session
can drain and end (`session_over`).

The assumption under "never blocks": control requests settle by commits of SEL executors (the
Agent, Interaction, `U` itself), with no external effect, so they settle whenever those executors'
Workers run. Work cannot exhaust control: its own limits stop it below the session's limits.

**R10. Lane close: fencing a lane without taking it over.**
- `lane_close {lane}` sets `open := false`.
- A closed lane takes no request, from anyone. That includes a late request still on its way from
  the client that lost the lane.
- Entries already taken settle as usual, and the lane can still be released. Once released to
  `to`, it is finished (R5).
- A closed work lane does not count toward its owner's 16 open lanes, but it does count toward the
  session's 64 lanes. A closed control lane counts toward its owner's 4 (R9).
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
- **`lane_close` instead of takeover.** Revision 2 let a client take over a lost lane. Two live clients
  could then send different work under one `seq` and have it merged as a retry. Close makes the
  lost client's use end atomically, and new work always goes into a fresh lane.
- **`at` on reserve.** A delayed reserve whose lane is gone cannot create a lane, because `next_seq`
  has moved past it.

## 4. User API

| Call | Answer |
|---|---|
| `GET /v1/sessions/{id}/lanes` | `{next_seq, generation, lanes}`. Each lane has `owner`, `from`, `low`, `to`, `open` and `next` (one past its highest recorded `seq`, or `low`). The caller sees its own lanes; the principal sees all |
| `PUT /v1/sessions/{id}/lanes/{lane}` `{at, generation, kind?}` | `kind` is `work` (default) or `control`. `200 {lane, kind, from, low, to, generation}` once committed. `202` if not yet: repeat the call. `409 stale` when `at` is old: read again and reserve a new id. `409 lane` for another's id. `429 lanes` at a limit. `409 generation_changed` |
| `POST …/lanes/{lane}/close` `{generation}` | submits `lane_close`. `202`; `409 lane`; `409 generation_changed` |
| `POST …/requests` `{lane, seq, generation, op, …}` | `202 {seq}`; `400 seq_required`; `409 lane`; `409 closed`; `409 released`; `429 quota`; `409 generation_changed {generation}` |
| `POST …/requests` `{op: "release", lane, below, generation}` | `202`; `200` if already done; `400` past `to`; `409 unsettled`; `409 lane`; `409 generation_changed` |
| `GET …/lanes/{lane}/requests/{seq}` | `{status: accepted\|dispatched\|done\|retired\|unknown, result?, conflict?, generation, journal_length}` |
| `POST …/prompts/{iota}` `{lane, seq, generation, answer}` | a control request (`respond`) on a control lane |
| `POST …/requests` `{op: "stop" \| "close" \| "end", lane, seq, generation, …}` | control requests on a control lane; `close` closes a conversation, never a lane |

- **Every input is fenced.** The gateway submits every mutating input (reserve, `lane_close`, request,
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

**Recovering at the limit.** Approving, stopping and ending need no work lane: they use the control
lane (R9). A client never touches a lane it did not reserve, except by the user's explicit choice at
the 16-lane limit. The client then shows the user their lanes (`GET …/lanes`),
and the user may:
- **release** a lane up to `to`, if its entries are settled: its unread answers are gone;
- **close** (`lane_close`) a lane whose entries are not settled. Requests of the lost client still on their way are
  refused, the entries settle, their results stay readable to the principal, and the lane is
  released later.

The session-wide limits (R9) still leave room to do this, because release and `lane_close` need no
lane and count toward no limit.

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
- **Request identity and external-effect identity are different things, and neither is unique
  across a restore:**
  - `(session, seq)` identifies a request **within a retained history**. A restore can hand the
    same numbers out again.
  - An SEL3 call is identified by its channel and key. A channel created after the restore point is
    gone after the restore, and a new channel never reuses its name (names come from rights, never
    reissued). But **a channel created before the restore point survives it, while its caller's key
    counter goes back with the caller's state**. So a channel/key pair used after the restore point
    can be used again, for another call, in the new generation.
  - The Tool's record of that pair went back too, so the Tool does not know the earlier call. A
    Tool that passes the pair to an external service as an idempotency key can have a *different*
    request answered as the earlier one; a Tool that does not can repeat the effect.
  - Consequently **no deduplication across generations is claimed**, by a `deduplicated` Tool or
    anything else, until SEL-04 states and verifies one (for example an external call identity that
    includes something a restore does not give back). Until then live restore stays restricted
    (below).
- **Work restored to before an external call** is SEL-04's case, not this proposal's. Example: an
  Agent whose state goes back to before a Tool call that already ran. SEL-04 must decide it and
  test it (directive F.7 §6.4).
  - Until SEL-04 passes, production restricts live restore of SEL sessions. An operator restore
    with sessions live is refused by the deployment's runbook, or followed by the SEL-04 resolution
    procedure.
  - No automatic re-execution is allowed.

**Workspace paths.** A conversation's id is the name of its Agent's channel (§6, item 3). A
conversation opened after a restore gets a new name. One opened before the restore point keeps its
name and its path, and its Agent's transcript head goes back; the archive is content-addressed
(each event named by its hash, chained), so later appends never overwrite an archived event.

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

It applies R0: the inputs of `r` in their order, with authorization, the `done` check and lane use
read from the earlier state. Each violation is reported with its rule's tag, `[ingress/<tag>]`, and a
checker test names the tag it expects (§8): a test that fails for another rule does not count.

Between two successive states of `U` (commit `r`), it requires:

1. **Counter.** `[counter]` `next_seq` never falls. The new lanes exactly cover `[old next_seq, new next_seq)`,
   1 024 numbers each, with no overlap. Each new lane is grounded in a `reserve` input taken by `r`
   whose `at` was `next_seq` at its place in `r`'s input order and whose principal is the owner; its
`kind` is the input's.
2. **Lanes.** `[lane]` A lane keeps `owner`, `from` and `to`. `low` never falls, and `open` never returns to
   true.
3. **Grounded release.** `[release]` If `low` rose, `r` took a `release` input for that lane with
   `below = new low` and principal `by`. `by` is the owner (under R7) or the principal, and Allow
   holds, all by the **earlier** state's delegations. Recording `low` and `by` without such an
   input is a violation: the state alone could be forged.
4. **Grounded close.** `[lane-close]` If `open` fell, `r` took a `lane_close` input for that lane
   from the owner (R7) or the principal.
5. **Reserve authorization.** `[reserve]` A new lane's owner is the principal or a delegate with the `reserve`
   scope, and Allow holds. The limits of R9 hold for new work; no limit refuses a release, a
   `lane_close` or a control request (R9), and an entry never goes because a limit was reached.
6. **Lane removal.** `[lane-removed]` A lane disappears only if it was finished in the earlier state.
7. **Entry placement.** `[placement]` Every entry's `seq` is in `[low, to)` of a lane whose owner is the entry's
   `by`. A new entry's lane existed and was open in the earlier state, and `r` took the request's
   input. A control lane holds only control requests, a work lane only work. The record key is the decimal
   form of the entry's `seq`, so one `seq` has at most one entry.
8. **Entry removal.** `[entry-removed]` An entry disappears only if its lane's `low` rose past it in `r` and it was
   `done` in the **earlier** state. A reply waiting unread does not count (R4).
9. **ResultsGrounded.** `[results]` A recorded result is kept, or removed together with its entry when its
   `seq` is retired. A result new in `r` is for a `seq` not retired at the end of `r`. A reply that
   arrives late for a retired `seq` records nothing.
10. **Existing checks, by `seq`.** `[existing]` I1, I2 and I4, with authorization by the earlier state's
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

- **Fixtures follow the rules they are not testing.** An owner never holds two open control lanes
  at once; a user other than the principal acts in the session only through a delegation the
  principal granted in an earlier commit (R7, R8), naming the scopes used.
- **Fixtures.** Each test's Allow grants exactly what its case needs: a test of a refusal for
  authorization has a fixture that would admit the same input from an authorized principal, so the
  refusal is shown to come from authorization and not from a missing scope elsewhere.
- **Checker tests name the rule.** A checker test asserts that the expected `[ingress/<tag>]` is
  reported, not merely that something is.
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
| Limits never block control or reclamation | at every work limit: an approval, a Stop, a conversation close and `end` go through the control lane; release, `lane_close` and the drop of finished lanes still run; entries accepted before the limit settle and keep their results; two control requests for one target under two `seq`s are two entries, each with its own result; control requests for nonexistent targets count and are stopped at the session limit, and a release frees room; `end` passes at every limit; after `end`, a control lane can still be reserved |
| Names | `lane_close` fences the lane and closes no conversation; `close {conversation}` closes the conversation and fences no lane |
| Release | by a stranger; by a delegate on another's lane; by a delegate without the `release` scope; past `to`; over an entry not `done` in the view; a reply and its release in one commit (refused); repeated; one lane's release leaves the same user's other lane alone |
| Recovery | 16 lost lanes: `lane_close` and release free the limit without using any lane |
| One commit, several inputs (R0) | two reserves with one `at`; two chained reserves; reserve and a request for its lane; request and a release over it; `lane_close` before and after a request; a delegate and the delegate's first request; two releases of one lane, by owner and principal |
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

## 11. The corrections of revision 3's approval (2026-12-16)

| Correction | Here |
|---|---|
| multiple reserves, and reserve/request combinations, in one commit: construction and checker agree | R0; checker preamble, rules 1 and 7 |
| lane close distinct from conversation close | `lane_close` (R6 names, R7, R10, §4) |
| limits never prevent approvals, Stop, session end or reclamation; accepted requests keep their responsibilities | R9 (control lanes, what a limit never blocks) |
| test authorization fixtures; checker tests identify the intended violation | §7 tags, §8 fixtures and tags |
| SEL-04: external-effect identity across restore | §5: a surviving channel with a rolled-back key counter can reuse a channel/key pair; no cross-generation deduplication claimed; live restore stays restricted |

## 12. The corrections of revision 4's approval (2026-12-16)

| Correction | Where |
|---|---|
| no request treated as a retry of another because their targets match; operation, payload, authorization and identity stay per request | R9 "Every request is its own request" |
| nonexistent or arbitrary control targets do not bypass the limits; control and recovery stay possible during termination | R9 "No target bypasses a limit", "What a limit never blocks", "During termination" |
| the fixture with a second open control lane; the fixtures where bob acts in alice's session without her delegation | §8 fixture rules; `tests/test_request_identity.py` |

