# Tool: the shared contract for executors with outside effects

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) (the shared
contract) and follows its §8 and §8a. **[now]** is the code at `entelia-sel` `2534320` (its `file:line` references are in Part II
§II.9); **[new]** is proposed. Formal and the Engine are not changed.

"Tool" here is not a class. It is any executor whose operations reach something outside Entelia: a file store, a
model API, an MCP server, a container runtime, a credential store. Part I says what such an executor's answers mean
and how an unknown outcome is settled. Any implementation may meet it. Part II describes the shared code in
`entelia_std` (`ToolService` on `Recorded` on `Service`, and the effect ledger) as **one** implementation that meets
it. Nobody is required to use that code, and nobody needs Part II to call a Tool. An executor that reuses the code
still states its own handler rows and state functions in its own specification (README §8a).

---

# Part I: public contract

## 1. Purpose

- **What it fixes.** For every executor with outside effects:
  - what `ok`, `refused` and `uncertain` promise (README §2);
  - what a repeated call does, per effect class;
  - how an unknown outcome is observed and settled, and by whom;
  - what is kept, for how long, and the bounds.
- **Two layers, the second optional.**
  - **The call contract** (§4.1) applies to every Tool. A normal call is a request and an answer. Nothing more.
  - **The settlement contract** (§4.2) applies only to a Tool whose effect class is not `read`, and is used only
    after an answer `uncertain`. A caller that never receives `uncertain` never meets it.
- **What it does not fix.**
  - The meaning of each operation: that is the executor's own specification (`model.md`, `mcp.md`, `workspace.md`…).
  - How a Tool is built: no shared class, state layout or helper is required.
  - How an operator settles effects outside Entelia (the ledger tools): that is operations, not this contract.
  - Exactly-once execution and outside rollback: not promised by anyone (§6).

## 2. Endpoint

| End | How it is obtained | Passed, duplicated, given back |
|---|---|---|
| **calling end** | any end of the Tool's channel: lent by a Registry `lookup`, a Provider, the Tool's creator, or another executor | as the executor's own specification says |
| **resolver end** | the `ok` of `resolver` (§4.2), asked through a calling end or another resolver; the end comes with that answer | passed on (the right moves) or duplicated (the right is shared; the first decision still wins, §7) |

- **A resolver goes back by itself** once every call it names is settled: the Tool transfers its own end over the
  resolver channel, and the holder, now holding both ends, closes it [now].
- **A calling end with unsettled calls stays open at the Tool** [now]. The caller may still give its
  end back; the unsettled calls stay, and only a resolver made earlier or the operator can settle them then.
- **A caller that ends with unsettled calls it still owns** transfers their resolvers first to the one it answers, or
  to its creator (README §5, question 5).
- Refusals and `uncertain` carry no end (README §5) [now, `docs/spec/programs.md` §2.1].

## 3. Authority

- **A call belongs to the end it was sent through.** Its identity is the end, the key and the request [now]. The right to observe and settle an unknown outcome is held by that end,
  and by the resolvers made from it.
- **A calling end** carries the right to send calls. Which operations succeed is the executor's own contract (scope,
  principal, policy).
- **A duplicate of a calling end is another end.** Its own calls are other calls. It cannot observe or settle the
  calls of the original: they are `unknown_call` through it [now]. To share that right, make
  a resolver and pass it on.
- **A resolver end** carries only `check` and/or `settle` on the calls it names. It never widens: a resolver made
  through a resolver names a subset of its calls and of its rights [now].
  Through a resolver, any operation other than the settlement operations is `not_permitted`, and any call not named
  is `unknown_call` [now].
- **The operator** can settle an effect in the ledger, outside Entelia. The Tool adopts that decision for a call
  whose calling end is gone [now]. This is not an end and grants nothing inside Entelia.

## 4. Operations

### 4.1 The call contract (every Tool, every operation)

**Envelope [now].** `call {key, req}` through a calling end, `req.op` naming the operation; answer
`reply {key, req, out}` on the same channel, `out` exactly one of `{"ok": result}`, `{"refused": why}`,
`{"uncertain": null | {"call_id": str}}`. `key` is an integer, or a
text of 1 to 128 characters. `release {below}` (a notice, no answer) says which integer keys
the caller will not use again on that end.

### 4.2 The settlement contract (Tools of class other than `read`)

Served through the calling end that made the call, or through a resolver with the right named. They invoke nothing
outside except `reconcile`. A `read` Tool refuses them: `unknown_op` or `unknown_call` [now].

| Operation | Request | `ok` result |
|---|---|---|
| `check_effect` (observe) | `{op, call_id: str, disposition: "happened" \| "not_happened" \| "superseded", by?: str, evidence?: str (≤ 1024)}`; `by` only, and always, with `superseded` | `{allowed: true, basis: str, fenced: str \| null, at: int, result?: object}` or `{allowed: false, why: str, fenced: str \| null, at: int, resolution?: object}` |
| `record_resolution` (decide) | `{op, call_id: str, resolution: Resolution}`, at most 16 KiB | `{recorded: resolution_id}` |
| `resolver` (delegate) | `{op, calls: [str] (≥ 1, distinct), rights: ["check" \| "settle"] (≥ 1, distinct)}` | `{ep: Ref}` |
| `reconcile` [new] (let the Tool find out) | `{op, call_id: str}`; offered only where `describe` says `reconcile: true` | `{disposition: "happened" \| "not_happened" \| "unknown"}` |
| `unsettled` [new] (what is still open) | `{op, limit?: int (1..64, default 64), cursor?: str}` (README §7) | `{calls: [{call_id: str, key, op: str, since: int}], next?: str}`, oldest first |

`Resolution` is `{resolution_id: str, call_id: str, disposition, by: str, under?: any, at: int, evidence?: str (≤ 1024),
note?: str (≤ 1024), basis: str, retry: "none" | "new_call_allowed"}`; [new] `disposition` may
be `superseded`, with `superseded_by: call_id` and `retry: "none"`. `at` is milliseconds since the epoch.

### 4.3 What `describe` adds [new]

A Tool that offers `describe` includes:
- `effects`: `{class: str, repeat_safe: [op], effect_free: [op], supersedable: [op], fences: [str], dedup_ttl_ms?: int,
  effect_deadline_ms?: int, reconcile: bool, unresolved_limit: 64, retain_results: bool}`.
  - `repeat_safe`: operations safe to send again under a new key, given the backend's guarantees **and concurrent
    callers** (README §5, fact 3: a plain overwrite is not, where another caller may write in between; a change
    conditional on a version is). An `idempotent` class does not make every operation repeat-safe.
  - `effect_free`: operations with no outside effect at all (MCP `list`). An operation that writes back anything,
    even on a first read (Sandbox `poll`), is not effect-free.
  - `supersedable`: operations whose specification states that superseding is safe, each with the rule for which
    results show the effect achieved (§6). Empty unless a specification says so.
  - `fences`: which fences of §6 this Tool can establish, each permanent.
  - A value the backend does not guarantee is absent, never guessed. Values that change what an answer means
    (`effect_deadline_ms`, `dedup_ttl_ms`) are fixed when the executor is made and are the same on every Worker
    (decision F1).
- `ops[op].revision`: a string, a digest of what the operation takes and does (its input schema and the Tool's class).
  It changes exactly when that changes. An approval binds to it (README §6). An executor whose operations come from
  elsewhere gives the revision per tool where it lists them (MCP: each listed tool's `digest`, `mcp.md` §4.1).
- **What may differ by backend:** the class (an executor may be stricter than its type, never weaker than its backend
  needs), the deadline, the key memory, whether `reconcile` and each fence exist.

## 5. Results

**Refusals any Tool may give, whatever the operation** (nothing changed outside):

| `why` | When |
|---|---|
| `unknown_op` | `req.op` is not one of its operations |
| `too_large` | the request and the room for its answer exceed what one message or the state may hold |
| `released` | the key is below what the caller released on this end |
| `conflict` | the same end and key were used with another request |
| `unresolved_effects` | this end has 64 unsettled calls (§9); only for a new call that may have an effect |
| `bad_request` [new, as a rule] | the request does not match the operation's typed schema |

Every executor's specification adds its own reasons per operation.

**`check_effect`.**
- `fenced` [new] names the fence that holds (§6), or `null`. `result` is what the Tool kept of the outside result, cut
  to 8 KiB, only for `happened` with basis `statement` [now].
- `basis` when allowed:

| `basis` | Allows | Means |
|---|---|---|
| `reconciled` | the disposition the backend gave | the backend answered about this call: a lookup by `call_id`, a deduplication record, a version written with the call's id [now] |
| `statement` | `happened` | the caller accepts that it happened. A decision, not evidence; always allowed, and it never permits a new call [now] |
| `never_started` | `not_happened` | the call was closed before any attempt: nothing was sent [now] |
| `no_effect` [new] | `not_happened` | the operation is `effect_free` (§4.3): it has no outside effect at all |
| `inspected` [new] | `not_happened`, with `evidence`, **only while fenced** | the caller looked at everything the call could have changed, and its evidence decides the call's contractual effect (the operation's specification says what decides it: not merely that a file looks unchanged, when a write of the same bytes or a later change could hide the call); the fence keeps it so. Without a fence it is never allowed (decision A1 of 27 December) |
| `superseded` [new] | `superseded` | every condition of "Closings" (§6) holds |

- A passed deadline or a gone process is a fence only: alone it never allows `not_happened` [new]. [now] both do.
- `why` when not allowed: `already_resolved` (with the `resolution`), `not_uncertain` (the call is not unsettled),
  `contradicted` (the backend says the other disposition), `evidence_required`, `may_still_complete` (not fenced) [now];
  `not_superseding` [new] (`by` is not a call of this end to the same resource and scope, or its result does not show
  the effect achieved, or the operation is not in `supersedable`).
- Refused: `unknown_call` (no such call through this end, or not named by this resolver), `not_permitted` (a resolver
  without `check`), `bad_request` [new] (no valid `disposition`, or `by` missing or extra).

**`record_resolution`.**
- Refused: `unknown_call`; `not_permitted` (a resolver without `settle`); `bad_request` (no `resolution_id`, a
  disposition outside the three, or too large); `already_resolved` (another `resolution_id` was recorded first: the
  first decision is final [now]); [new] `disallowed: <why>` when
  `check_effect` would not allow the same disposition now (not `not_allowed`, which README §6 keeps for a policy).
- After it: the call itself, asked again under its key, is answered `ok {resolved: "happened"}` or
  `refused("resolved: not_happened")` [now], or [new] `ok {resolved: "superseded", by}`. The call
  is no longer unsettled, and no longer counts against the bound. The decision is the caller's; the Tool only records
  it. Making `resolution_id` from the caller's own request identity makes every retry the same.

**`resolver`.** Refused: `bad_request`; `unknown_call` (a call that is not unsettled and of this end, or not in the
asking resolver); `not_permitted` (more rights than the asking resolver has); `already_given` (the same asker already
has a resolver covering these calls and rights); `too_many_resolvers` (256 live).

**`reconcile` [new].** On a definite answer the Tool records the resolution itself, with basis `reconciled` and `by`
the Tool, together with the answer. `unknown` is the answer when the backend cannot be read, never a guess. Refused:
`unknown_call`, `not_permitted` (needs `settle`), `unsupported` (the backend cannot tell). [now] a reconcile hook exists,
used only inside `check_effect`; no standard executor implements it.

**`unsettled` [new].** The unsettled calls of this end (through a resolver: the calls it names that are still
unsettled). `next` is there if and only if the list was cut; send it as `cursor`. A cursor stays valid while the calls
before it are unsettled; a settled call is simply not listed again. Why: a caller that lost a `call_id` can find it
again, settle it, and get below the bound. Today such a caller is stuck for good (README §5).

**What the caller does with each answer:**

| Answer | What the caller does |
|---|---|
| `ok` | Use the result. A failure the tool reported is inside it (an exit code, `error: true`) and is the caller's to judge |
| `refused(why)` | Nothing happened outside. It may change the request, or send again under a **new** key |
| `uncertain {call_id}` | It **owns the duty** to settle the call, until it hands it over (§6). It keeps `call_id` in its state |
| `uncertain` with no `call_id` | Only from a Tool of class `read` or from an executor that keeps no record of outside calls (Interaction). Nothing can be settled: treat as unknown and decide alone |
| no answer yet | Wait. A Tool never answers by a timeout of the caller. To stop waiting, the caller withdraws on its own side; the call may still complete |

## 6. Effects

**The effect class.** A Tool has one class, the most demanding any of its operations needs (Formal SEL4). It says
what a call may do if it is sent again, and so what the Tool does after losing its Worker:

| Class | A repeat of the outside call… | After a lost Worker | `uncertain` from it means |
|---|---|---|---|
| `read` | has no outside effect (it may cost again, and may answer otherwise) | the call is made again | [new] never answered; a read that cannot be done is `refused(unavailable)` |
| `idempotent` | leaves the same effect as once | made again | [new] the attempts failed in an unknown way. Whether a new call is safe is the operation's `repeat_safe` (§4.3), not the class |
| `deduplicated` | is made once by the backend, while it remembers the call's key | made again with the same key while the backend remembers it; then `uncertain` | the backend's memory of the key has passed, or the attempts failed in an unknown way |
| `nonrepeatable` | may do it twice | never made again: `uncertain` | the call may have run once, or not at all. It never runs again by itself |

A caller does not need to know the class to use a Tool correctly; it only must handle the three answers as §5 says.
There is no per-operation class: an executor may publish per-operation `repeat_safe` and `effect_free` (§4.3), which
never change its class (README §4).

**Guarantees.**
- **No `refused` hides an effect** (README §2, rule 3).
- **`uncertain` is said only of a call whose intent was recorded first** (Formal; README §4). The Tool never turns it
  into `refused`, and never makes the call again by itself.
- **Not promised:** exactly once; the same result from a repeated `read`; rollback (restoring Entelia state never
  undoes an outside effect).

**Three facts, kept apart (README §5):** what happened to this call (`happened` or `not_happened`, only on evidence
about *this call's* effect); whether it is fenced (below); whether its operation is repeat-safe (§4.3). A later call's
success is never evidence about an earlier one.

**Fences [new as a separate fact]:** `deadline` (the backend refuses a request older than `effect_deadline_ms`, and
that has passed since the last attempt ended), `process_gone` (every local process of the call is proven ended and was
the only path to the effect), `version` (the call's version condition no longer holds at the backend). Each Tool
states in `describe.effects.fences` which it can establish. **A fence must be permanent** (decision A3 of
27 December). A `version` fence is permanent only where the backend's versions never recur (a generation number, an
object version id). Where a version can come back (a filesystem's inode, size and modification time), the condition
may hold again later and the first call could still land, so such a Tool does not list `version` in `fences`.

**Closings.** An unsettled call is closed by one of three [new: `superseded`; the other two now]:
`happened` (nothing may follow), `not_happened` (a new call under a new key is allowed), or `superseded {by: call_id}` (decision A2 of 27 December), allowed only when
**all** of these hold:
- the call is fenced;
- `by` is a later call **of the same end** (never of another end, nor of a duplicate), to the same resource and scope;
- `by`'s recorded result shows the requested effect achieved, by the rule the operation's specification gives (an `ok`
  alone is not enough: a failed command, a tool's `error: true` or a partial sync can be `ok`);
- the operation's specification states that superseding is safe for it, published in `describe.effects.supersedable`.
  An operation not listed there is never superseded.

`superseded` records that the effect is covered, **not** that the first call did not happen; nothing may follow it. A
holder of only a resolver cannot make the later call, so it cannot supersede; it settles by the other closings.

**Settling an `uncertain` call, in order:**
1. If `describe` says `reconcile: true`, ask `reconcile`. A definite answer ends it.
2. Otherwise close it as allowed above: `check_effect` with the closing, then commit the decision in the caller's own
   state, then `record_resolution` until it is `ok`. `happened` by `statement` is always possible.
3. Or hand the duty to whoever the caller answers: ask a `resolver`, and pass it in an `ok` answer of its own in
   README §5's one shape (`unknown`, `resolvers`, `more?`), with the end transferred along with that answer. A caller
   that passes the resolver on keeps no duty for it.
4. A caller that wants the effect again sends under a new key only (a) after `not_happened`; (b) for a `repeat_safe`
   operation whose first call is fenced or whose late landing is harmless: the first call **stays unsettled** until
   decided, or closed `superseded {by}` where allowed; or (c) when it accepts that the effect may happen twice.
   A call neither decided nor fenced stays, counts against the bound and is listed by `unsettled`.

**A composite** (an executor whose request is served by several calls) answers as README §2 rule 5 says, naming
unknown steps as in step 3.

## 7. Concurrency

- **Order:** answers come in any order (README §1).
- **Repeat [now]** (README §1): the same end, key and request gets the recorded answer, and nothing is done again. The same key with another request is `conflict`. [new] A repeat that
  arrives while the first call's outcome is not yet recorded waits for it, and gets the one recorded answer then; it
  never gets a reply of its own before that.
- **`check_effect`:** repeat harmless; its class is `read` in meaning; served as a local operation of the Tool.
- **`record_resolution`:** the same `resolution_id` again is `ok {recorded}`, harmless; a different one after the
  first is `already_resolved`. Duplicated resolvers race; the first decision wins.
- **`resolver`:** the recorded answer under the same key; the same request under a new key is `already_given`, so one
  asker cannot pile up ends.
- **Other ends** are never affected by one end's unsettled calls or bound.

## 8. Lifecycle

- **Ending words (README §6):** this contract adds none. A Tool is ended by its creator's lifecycle; each executor's
  specification says which of `stop`, `Stop`, `close`, `dispose` it accepts. A notice a Tool does not accept is read
  and has no effect; it never blocks its channel [new].
- **An unsettled call is never forgotten.** Releasing its key does not drop it; the caller giving its end back does
  not drop it [now]. It ends only by a resolution: through the calling end, a
  resolver, `reconcile` [new], or the operator.
- **Lifetime and clean-up.** A recorded answer leaves when its key is released or its calling end is given back [now]; a resolver goes back once its calls are settled (§2); a settled ledger row
  is removed by the operator's `prune`, only once no history or backup could execute it again [now]. An unsettled call, a call read and not yet answered, and an owed answer never leave by
  clean-up.

## 9. Limits

- **64 unsettled calls per calling end.** At the bound, every new call through that end that may have an effect is
  `refused(unresolved_effects)`; settlement operations and `unsettled` are still served; other ends are not affected.
  [now] counted for `nonrepeatable` Tools only; [new] for every class but `read`.
- **256 live resolvers per Tool** [now].
- **Sizes:** a `Resolution` at most 16 KiB; `evidence` and `note` at most 1024 characters; a kept `result` cut to
  8 KiB; `unsettled` at most 64 per answer.
- **A Tool that cannot record safely does not answer.** If its record of outside calls is unusable, calls wait unread
  or unanswered; they are not refused or guessed. Operations that only read may still be served.
- **Trust boundary.** The record, the bound and the fences are kept by the Tool's own Worker code. A fence
  `deadline` is only as good as the backend's refusal of late requests; a Tool claims it only where the backend
  enforces it on every path.

## 10. Examples

An executor that sends a message through an MCP Tool and passes an unknown outcome on, written against Part I only:

```python
def answered(self, ctx, key, call, out):              # handler: digests into state only
    s = ctx.state
    if call.purpose == "send" and "uncertain" in out:
        s.unknown[call.about] = P.uncertain_call(out)   # the call_id: the duty is ours now
        s.to_hand_over.append(call.about)
    elif call.purpose == "resolver":
        job, cid = s.open.pop(call.about), s.unknown.pop(call.about)
        self.answer_later(ctx, job, P.ok({"status": "unknown",   # recorded; sent by the state function
            "unknown": [{"call_id": cid, "what": {"tool": "mcp", "op": "invoke"}}],
            "resolvers": [{"ep": out["ok"]["ep"], "calls": [cid]}]}))  # the end moves with the answer: no duty left
    ...

@state
def serve(self, ctx):                                  # state function: sends
    s = ctx.state
    while s.to_hand_over:
        name = s.to_hand_over.pop(0)
        self.call(ctx, s.mcp, {"op": "resolver", "calls": [s.unknown[name]], "rights": ["check", "settle"]},
                  "resolver", name)
    self.tend(ctx)
```

The executor never learns how the Tool records calls. If its caller does not take the resolver, it keeps the entry,
lists it with `unsettled`-like output of its own, and refuses new effectful requests at its own stated bound.

---

# Part II: reference implementation (`entelia_std`: `ToolService`, `Recorded`, `Service`, the effect ledger)

`ToolService` (`std/src/entelia_std/tool.py`) on `Recorded` (`record.py`) on `Service` (`keyed.py`), with the effect
ledger (`effects.py`). Workspace, Auth, MCP, Model, Sandbox and Interaction use it today. This Part states the shared
rows and the shared states `SERVE`, `RECOVER`, `ADOPT` (§II.5); each of those executors restates the rows and steps that are its own (README §8a).
Another implementation may keep entirely different state, provided Part I holds.

## II.1 Contracts

- **Provided:** Part I (call contract §4.1, settlement contract §4.2, `describe.effects` §4.3), plus the subclass's own
  operations (`OPS`), its `LOCAL` operations and its `READS`.
- **Required (other executors' Part I):** none. `ToolService` makes no call of its own; `calls` and `links` are used only
  by a subclass that calls another executor.
- **Required outside Entelia:** the effect ledger (a SQLite file per Tool pool, `effects.py`) for every class but
  `read`; the subclass's backend through the hooks of §II.6.

## II.2 Message inventory

**Received, on a calling end** (any end of the Tool's channel that is not a resolver end):

| Kind | Variants |
|---|---|
| `call {key, req}` | well-formed with a known op; unknown op; not a well-formed call; too large; key below `low`; a repeat of a recorded call (same request, or another request: `conflict`); a repeat while the same `(end, key)` waits in `work`; a later key while an earlier one of the same end is unread and room is short; any call while there is no room (temporarily untakable) |
| `release {below}` | well-formed; malformed; while a lower key of the same end still waits in `work` (temporarily untakable) |
| `reply {key, req, out}` | an answer to one of its own calls (only a subclass that calls); an uncorrelated or late answer |
| notices with no handler here | `withdraw`, `Stop`, `env`, `member`, `leave`, `offer`, `consent`, `moved`, `prompt`, `respond`, `resolved`, `not_admitted` (`protocol.py:52-141`) |
| uninterpretable | bytes that are no message of the standard protocol |

**Received, on a resolver end:** the same kinds; a `call` other than a settlement operation, or naming a call the
resolver lacks, is refused (`not_permitted`, `unknown_call`).

**Received on an end whose dual the Tool also holds** (a channel given back): any message, read and dropped.

**Sent:** `reply` on the end of the call; a resolver end, transferred with the `ok` of `resolver`; a resolver end given
back over itself (§2); `close` of a channel given back; `release {below}` and `call` only by a subclass that calls.

## II.3 State schema

Columns: type and initial value; the fact; changed by; created and removed; invariant and maximum.

**`ServiceState`** (`keyed.py:53-60`)

| Field | Type, initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|
| `format` | `int`, the type's | layout of this state | never by the program | at creation | constant |
| `next_key` | `int`, 0 | next key of its own calls | `call` (subclass) | — | only grows |
| `calls` | `dict[int, Pending]`, `{}` | own calls not yet answered: `Pending {to, req, purpose, about}` | `call` adds; `on_reply` removes | at send / at the matching reply | empty for a Tool that calls nobody |
| `links` | `dict[Endpoint, Link]`, `{}` | per callee end: `Link {low, next, owed}` for releases | `call`, `settled`, `release_keys`, `closed` | first call to an end / end gone with no open call | one per callee end |
| `answers` | `list[Answer]`, `[]` | answers decided by a handler, not yet sent: `Answer {job, out}` | handlers append; `send_answers` empties | handler / sent | counts in `waiting`, ≤ 32 with `work` |
| `strays` | `int`, 0 | messages read and dropped: malformed, uncorrelated, [new] notices with no handler | handlers | — | counter only |

**`RecordState`** (`record.py:37-41`) adds:

| Field | Type, initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|
| `work` | `list[Job]`, `[]` | calls read and not served; `Job {via, key, req}` | `asked` appends; `SERVE` removes | handler / served | `len(answers) + len(work) < 32` before a new call is read (`record.py:55-56`) |
| `record` | `list[Kept]`, `[]` | every served call still kept | `SERVE` (append, settle), `RECOVER`, `ADOPT`, resolution, K3, K6 | served / released and told (`DONE` only) | one per `(via, key)`; state with owed room ≤ `bounds.state()` |
| `low` | `dict[Endpoint, int]`, `{}` | per calling end, keys below it are released | `on_release`, `closed` | first release / channel closed | only grows per end |

**`Kept`** (`record.py:28-34`): `job: Job`; `st: St` (`INTENT` → `UNCERTAIN` → `DONE`, or `INTENT` → `DONE`;
`record.py:22-25`); `out: dict | None` (the answer sent); `call_id: str | None` (its ledger name); `made: list`
(`[right, commit number]` of its intent); `given: dict` (what `prepare` put aside). Formal's `intent(q)` is `INTENT` or
`UNCERTAIN`; `UNCERTAIN` only adds that the caller was told.

**`ToolState`** (`tool.py:61-65`) adds:

| Field | Type, initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|
| `resolvers` | `dict[Endpoint, Resolver]`, `{}` | by the Tool's own end: `Resolver {of, by, calls: [str], rights: [str]}` | `make_resolver` adds; a resolution removes from `calls`; `end_resolvers` gives back; `closed` drops | `ok` of `resolver` / given back or channel closed | ≤ 256; `calls` ⊆ unsettled `call_id`s of `of`; rights never wider than the asker's |
| `ledger_id` | `str`, `""` | the ledger it is bound to | first reservation | — | set once |
| `ledger_seq` | `int`, 0 | highest reservation committed | each reservation | — | only grows; a ledger ending below it is stale |
| `step` [new] | `SERVE \| RECOVER \| ADOPT \| <the executor's own>`, `SERVE` | the control state (§II.5) | `ctx.enter` in state functions; an executor's own handler rows where its Part II says so | creation | `RECOVER` only while an `INTENT` entry exists |
| `adopt_next` [new] | `int` (ms, Worker clock), 0 | earliest time `ADOPT` reads the ledger again for orphans | `ADOPT` | — | — |
| `adopt_wait_ms` [new] | `int`, 60 000 | the adoption interval, a policy default committed at creation (README §8a) | creator only | creation | constant |
| `tick_ms` [new] | `int`, 5 000 | the longest rest with a timed duty pending, a policy default committed at creation (README §8a) | creator only | creation | constant, > 0 |

**Invariants across fields.**
- `st is DONE` ⇔ `out` is not `uncertain`, and `out` is the answer sent (`record.py:110-113`, `tool.py:218-222`).
- A `Kept` with `st is not DONE` is never removed by a release or a closed channel (`record.py:90-94`, `record.py:115-118`).
- `count(st is not DONE and via = e) ≤ 64` for new effects through `e` (`tool.py:49-51`, `tool.py:202`).
- An `INTENT` entry exists only between its intent commit and its result commit in one activation, or until the next
  activation recovers it.

## II.4 Handlers

Every row is taken in every control state. "Answer later" means `answers += Answer(job, out)`; K1 of the next state
function sends it (§II.5). No handler sends, transfers, closes or calls a backend, and no shared row changes `step`.
"Then" names the state function that acts on what the row recorded.

| # | Contract | Message type | Endpoint | Authority | Validation | State mutation | Disposition | Then |
|---|---|---|---|---|---|---|---|---|
| H1 | §4.1 | `call`, not `is_call` | any | — | form | `strays += 1` | consume | — |
| H2 | README §6 | `call` | an end whose dual it holds | — | — | if it is its own unread call: settle it `refused(returned)` (`keyed.py:154-156`) | consume | — |
| H3 | §5 | `call`, request + room > `min(message, LIMIT·2/3)` | calling, resolver | — | size | answer later `refused(too_large)` | consume | K1 sends |
| H4 | §5 | `call`, `req.op ∉ OPS` | calling, resolver | — | op | answer later `refused(unknown_op)` | consume | K1 sends |
| H5 | §7, §9 | `call` | calling, resolver | — | `full` (32 waiting, or the state bound); same `(via, key)` already in `work`; `out_of_turn` (`keyed.py:137-143`) | none | **defer**, taken when, in order: `SERVE` has emptied `work`/`answers` below the bound; the first copy has left `work`; the earlier key of that end has been read | — |
| H6 | §3 | `call` | resolver | the resolver's `rights` and `calls` | `beyond` (`tool.py:258-264`) | answer later `refused(not_permitted \| unknown_call)` | consume | K1 sends |
| H7 | §5 | `call`, integer key `< low[via]` | calling, resolver | — | key | answer later `refused(released)` | consume | K1 sends |
| H8 | §4 | `call`, accepted | calling, resolver | as H6 | all above pass | `work += Job` | consume | `SERVE` serves it |
| H9 | §4.1 | `release`, not `is_release` | any | — | form | `strays += 1` | consume | — |
| H10 | §4.1 | `release {below}` | calling | — | a `Job` of this end with key `< below` is in `work` | none | **defer**, taken once `SERVE` has served those jobs (the same or next activation) | — |
| H11 | §4.1 | `release {below}` | calling | — | — | `low[via] = max(below, low[via])`; `drop_released` | consume | — |
| H12 | README §1 | `reply` matching `calls[key]` (end, request) | callee end | — | correlation | pop `calls[key]`; `links.owed +=`; subclass `answered` | consume | subclass state function |
| H13 | README §8a | `reply` uncorrelated or late | any | — | correlation fails | `strays += 1` unless both ends are its own | consume; never an error reply | — |
| H14 | §8 | notice with no handler (`withdraw`, `Stop`, …), well-formed | any | — | `well_formed` | [now] none; [new] `strays += 1` | [now] **defer with no condition** (`keyed.py:187-191`): see "Gaps"; [new] consume, no reply | — |
| H15 | README §8a | uninterpretable bytes | any | — | — | `strays += 1` | consume | — |

A subclass that accepts a notice (Auth: `Stop`) adds its own row for it, with its endpoint, authority and condition;
H14 covers only what no row names.

## II.5 State functions

[now] one state function, `serve` (`tool.py:156-173`), with no control field: it sends owed answers, recovers intents
left by a lost activation, serves `work`, adopts the operator's ledger decisions and tidies, all in one activation.
[new] (README §8a, "one responsibility per state function") the shared Tool has a **control field `step`** and three
control states, one per responsibility; each executor built on `ToolService` adds the states of its own other
responsibilities (lifecycle, sweeps, retries, ending) and names them in its own Part II. Serving calls stays one state:
it is the service's one responsibility, and its per-call steps are written out below.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SERVE` | serve each call in `work`, oldest first, once | calls (H8), answers owed | the call's reply; a resolver end with its `ok` | `RECOVER` when an `INTENT` is found at its start; `ADOPT` when it would rest and an adoption is due; an executor's own state by that executor's guards; else stays |
| `RECOVER` | close the intents a lost activation left | — | `uncertain {call_id}` per intent | `SERVE` |
| `ADOPT` | take the operator's ledger resolutions for `UNCERTAIN` entries nobody can settle through the protocol any more | the ledger (outside the view; checked at `adopt_next`) | nothing | `SERVE` |

**Shared bookkeeping K** (a helper run at the top of every state function, `SERVE`, `RECOVER`, `ADOPT` and each
executor's own; it starts no request and no outside effect, and decides nothing new):
K1 `send_answers`: reply to each queued `Answer` (decided by a handler); **commit** between batches if large
(`keyed.py:248-261`). K2 `keep_what_came`: **commit** what was read if it might not fit with the first answer
(`record.py:83-88`). K3 `drop_released` (told `DONE` entries below `low`). K4 `end_resolvers`: give back each resolver
end whose `calls` are all settled and with nothing unread (`tool.py:287-293`). K5 `release_keys` (subclass calls
only). K6 `close_returned`: close each channel given back with nothing unread that `needs` does not name, and drop
its `low`, `links` and released records (`keyed.py:266-283`). K's sends are committed in the state function's next
commit, or its final one.

### II.5.1 `SERVE`

1. **Meaning.** Serve each call read, oldest first, each exactly once by its class.
2. **Precondition.** A committed state; `step = SERVE`.
3. **Guards in priority order.** (a) an `INTENT` entry in `record` at activation start (no activation of `SERVE` leaves
   one committed, so it was left by a lost Worker) → enter `RECOVER`, nothing served. (b) K. (c) `work` not empty →
   serve, per call: `repeated` → class → (`nonrepeatable`, not local: `unfit` → the 64 bound → `reachable` →
   `activation_live` → `commits_left(2)`) → the ledger usable. (d) the executor's own guards (its Part II), in its
   stated order. (e) it would rest, an `UNCERTAIN` entry's calling end is gone (an *orphan*), and `adopt_next ≤ now` →
   enter `ADOPT`.
4. **State read and changed.** `answers`, `work`, `record`, `low`, `resolvers`, `ledger_id`, `ledger_seq`, `links`; the
   subclass's own fields through `prepare` and `local`.
5. **Channel operations.** K's; per call its `reply`; for `resolver`, a duplicate of the calling end transferred with
   its `ok`.
6. **Backend operations.** `invoke` through the hooks (§II.6); the ledger: `reserve`, `run`, `told`, `row`, and
   `effects.serve` for the settlement operations (which may call the `reconcile` and `gone` hooks).
7. **Execution order and commits.** K; then while `work`: `next_call` (oldest; a `READS` call passes older ones only
   while the ledger is unusable, `tool.py:175-183`); remove it; serve it; **commit** per call. Per call:
   - `repeated` → reply the recorded answer, or `conflict` (`record.py:102-108`). Ends.
   - **`read`, `idempotent`, `deduplicated`** (`tool.py:191-197`): append `Kept`; `act_local` or `invoke_again`
     (`reachable`; reserve in the ledger except for `read`/`READS`; run; up to `FAILURES` attempts). If the outcome is
     `uncertain` or the ledger says "never again": **commit** the intent first, then `settle` (`uncertain`). Else
     `settle` the answer (the per-call commit holds the result and the reply together).
   - **`nonrepeatable`** (`tool.py:199-216`): guards; reserve the ledger identity (`ledger_call`, `unfenced`); append
     `Kept` (`INTENT`, `call_id`, `given = prepare`); **commit** the intent; `invoke_once` (`reserve`,
     `activation_live`, run once); `settle`; the per-call commit holds the result and the reply. Formal SEL4's order is
     kept within the call: the result of a `nonrepeatable` call is committed only over its intent committed before
     (T2), and `uncertain` is answered only for such an intent (T3).
   - **Settlement operations** (`act_local`, `tool.py:224-240`; `effects.serve`, `effects.py:682-700`): calls like any
     other, served in their key order on their end; local, never reserved in the ledger; the ledger must be usable,
     else `NotHere` and nothing committed.
     - `check_effect`, `unsettled`: read the ledger row (and, for `check_effect`, the `reconcile` and `gone` hooks);
       no ledger write; `settle` the answer in the per-call commit.
     - `record_resolution`: [new] the `check_effect` test of the same disposition (refused `disallowed: <why>` if
       it fails, nothing written); then the ledger write `resolve(call_id, resolution)`, one durable ledger
       transaction that keeps the first resolution recorded (`effects.py:481-492`); then, in state, the call's
       `UNCERTAIN` entry becomes `DONE` with the resolved answer (`resolved`) and its `call_id` leaves every
       resolver's `calls`; `settle` `ok {recorded}` or `already_resolved` from what the ledger kept. The ledger
       write comes **before** the per-call commit, which holds the state change and the reply together.
     - `reconcile` [new]: if the ledger row already has a resolution, the answer is its disposition, and nothing
       is asked of the backend. Otherwise the `reconcile` hook, once. On `happened` or `not_happened`: the ledger
       write `resolve` with the `Resolution` `{resolution_id: "reconcile:" + call_id, call_id, disposition, by: <this
       Tool>, at: now, basis: "reconciled", retry: "new_call_allowed"` for `not_happened`, else `"none"}`; the
       disposition answered is the one the ledger kept; the state change as for `record_resolution`. On `unknown`:
       nothing written; `ok {disposition: "unknown"}`. The ledger write, if any, comes **before** the per-call
       commit, which holds the state change and the reply.
   Then (d), then (e). The rest is committed when the function returns.
8. **Next control state.** `RECOVER` (a); an executor's own state (d); `ADOPT` (e); else `SERVE`.
9. **Rest or release.** Returning with nothing changed is Rest (no `work`, no `answers`, nothing K does, no guard of
   (d)); with a timed duty pending (an orphan whose `adopt_next` is later; an executor's own, `dues`), what is done is
   committed and the activation ends with `RetryLater(min(earliest due − now, tick_ms))` (README §8a; `tick_ms`
   committed at creation, default 5 000; the one time read of `SERVE`, read once per activation), so a call arriving
   meanwhile waits at most a tick. `NotHere` (an unreachable backend or an unusable ledger) and
   `Transient` end the activation with nothing committed past the last commit; the Worker retries later or another
   Worker serves (README §3).
10. **Recovery, Worker lost:**

| Lost after | State found | Next activation | Outside |
|---|---|---|---|
| a handler's read, before any commit | message unread again | read again | nothing |
| K1/K2's commit | answers sent or `work` kept | continues | nothing |
| the intent commit (`nonrepeatable`), before the reservation | `INTENT` | `RECOVER`: row `never_started`, answer `uncertain`; `check_effect(not_happened)` allowed by `never_started` | nothing sent |
| the reservation, during or after the call | `INTENT` | `RECOVER`: row unsettled, answer `uncertain`; never invoked again (`effects.py:540-549`) | may have happened |
| the per-call result commit | `DONE`, reply sent | nothing to do | as answered |
| before the result commit, `read`/`idempotent`/`deduplicated` | call in `work` (or unread) | made again; for `deduplicated` only within `dedup_ttl_ms`, then intent committed and `uncertain` (`tool.py:343-344`, `effects.py:546-548`) | harmless by class |
| `record_resolution`'s ledger write, before its commit | ledger resolved; the entry still `UNCERTAIN`; the call in `work` or unread | served again: `resolve` returns the resolution already kept, so the same `resolution_id` is `ok {recorded}` and the state change and reply are committed then. If the calling end was given back meanwhile, `ADOPT` takes the ledger's resolution | nothing |
| `reconcile`'s hook, before its ledger write | the entry `UNCERTAIN`; the call in `work` or unread | served again: the hook is asked again and, by its contract (§II.6), gives the same definite answer and does nothing more | only what the hook does, once per `call_id` |
| `reconcile`'s ledger write, before its commit | ledger resolved; the entry `UNCERTAIN` | served again: answered from the ledger's resolution, the hook not asked; state change and reply committed | nothing |

### II.5.2 `RECOVER`

1. **Meaning.** Close every intent a lost activation left, so that each such call is answered `uncertain` once.
2. **Precondition.** `step = RECOVER`, entered by `SERVE` (a); every `INTENT` entry was made by an earlier activation.
3. **Guards.** K; then each `INTENT` entry, oldest first; none left → enter `SERVE`.
4. **State.** `record` (`INTENT` → `UNCERTAIN`, or `DONE` for a local operation), the ledger row.
5. **Channels.** K's; `reply uncertain {call_id}` per entry (or the local operation's answer).
6. **Backend.** The ledger: `unsettled`, or `never_started` if no reservation was made (`effects.py:436-450`). A
   `LOCAL` operation is done now instead (`tool.py:360-367`): it has no outside effect.
7. **Commits.** One per entry: the entry's new status and its reply (`recover`, `tool.py:360-367`). The last commit
   holds `ctx.enter(SERVE)`.
8. **Next.** `SERVE`.
9. **Rest.** Never: it acts or enters `SERVE`. An unusable ledger ends the activation with `NotHere`, nothing
   committed past the last commit.
10. **Recovery.** Lost before an entry's commit: the entry is still `INTENT`; marking the ledger row again is
    idempotent; the reply is sent once, with the commit. Lost after: the entry is `UNCERTAIN`, its reply out.

### II.5.3 `ADOPT`

1. **Meaning.** Take the operator's resolution, recorded in the ledger, for each orphan (an `UNCERTAIN` entry whose
   calling end and every resolver of it are gone): nobody can settle it through the protocol any more (§3).
2. **Precondition.** `step = ADOPT`, entered by `SERVE` (e).
3. **Guards.** K; then each orphan, oldest first.
4. **State.** `record` (`UNCERTAIN` → `DONE` with the resolved answer), `adopt_next`.
5. **Channels.** K's only: nobody is there to be told.
6. **Backend.** The ledger: `row` per orphan (`told_by_the_operator`, `tool.py:246-255`); no write.
7. **Commits.** One: every adopted entry, `adopt_next = now + adopt_wait_ms` (the policy default 60 000, a committed
   setting, README §8a), and `ctx.enter(SERVE)`.
8. **Next.** `SERVE`.
9. **Rest.** Never. An unusable ledger: `NotHere`, nothing committed; another activation tries again.
10. **Recovery.** Lost before its commit: nothing changed; the ledger is read again. After: the adopted entries are
    `DONE`; K closes their channels.

**The window that remains [now, documented]:** between the Engine revoking the activation's right and the first byte
of the call, `activation_live` narrows but does not close the window (`tool.py:317-319`). Only the other system could
refuse such a late call.

## II.6 Backend interface

What a subclass gives (`tool.py:76-143`):

| Hook | Meaning |
|---|---|
| `effect` / `class_of(s)` | the class of the type, or of the executor fixed in its state |
| `invoke(s, job) -> answer` | the outside operation. Returns `ok`, `refused` or `uncertain`, or raises |
| `reachable(s, job)` | raises `NotHere` if this Worker cannot reach the backend: nothing recorded, another Worker serves |
| `unfit(s, job)` | a refusal decided before any intent |
| `prepare(s, job)` | what goes into the intent's commit besides the request |
| `local(ctx, job)` | a `LOCAL` operation: state changes only, in `SERVE` (or `RECOVER`) |
| `target`, `identified`, `shown` | the call identity's target (never a secret), the request as identified (credential references left out), what the ledger shows |
| `client_wait_ms`, `effect_deadline_ms`, `dedup_ttl_ms`, `retain_results` | declared limits; `None` means no guarantee |
| `reconcile(s, call_id, row)` | `happened` / `not_happened` / `unknown`, if the backend can tell. Called by `reconcile` and by `check_effect` (`effects.py:710-713`), possibly again after a lost Worker, so it must be repeatable per `call_id`: asked again it gives the same definite answer, and any backend write it makes (a fence, ending a grant nobody holds) is done under `call_id` and leaves the same state when repeated |
| `gone(s, row)` | whether every local process of the call is proven ended |

**What `invoke` raising means [now]:** `NotHere` (every package's `Unresolvable`) and `Transient` before the intent:
nothing recorded, retried later. In `invoke_again` (`tool.py:330-358`): `Transient` is raised again; any other
exception is tried 3 times (`runtime.FAILURES`), then `refused(program_error)` for `idempotent` and `read`, `uncertain`
for `deduplicated`. In `invoke_once` (`tool.py:309-328`): any exception is `uncertain`.

**[new] Typed outcome.** `invoke` raises one of `NotSent`, `Rejected(kind)`, `Unknown`, or returns an answer. The Tool
maps: `NotSent` → no record, served later; `Rejected(kind)` → `refused(kind)`; `Unknown` → for `read`
`refused(unavailable)` after the retry bound, else `uncertain`; any other exception counts as `Unknown` (README §3).

**What a backend never decides:** the control state, any message to another executor, any widening of an end's
authority, the answer to a call already recorded, or when Entelia commits.

**The effect ledger** (`effects.py`, `docs/spec/programs.md` §5.1): a SQLite file per Tool pool, outside the Engine's
store, never restored with it. A call of class other than `read` is **reserved** in one durable transaction before it
starts (`effects.py:415-434`). `call_id = sha256(JCS(identity))` (`effects.py:90-93`, `effects.py:623`). A ledger that is
missing, foreign, damaged, stale or fenced raises `Unusable`: nothing invoked, nothing answered (`effects.py:392-413`).

## II.7 Lifetime, clean-up, trust boundaries

| Item | Leaves when |
|---|---|
| `Kept` `DONE` | its key is released and it was told, or its channel closed (`record.py:90-94`, `record.py:115-118`) |
| `Kept` `INTENT` / `UNCERTAIN` | only by recovery (→ `UNCERTAIN`) and a resolution (→ `DONE`) |
| `Resolver` | all its calls settled (given back) or its channel closed |
| `low[e]`, `links[e]` | the channel of `e` closed |
| a calling channel | given back, nothing unread, and `needs` no longer names it (`keyed.py:268-281`) |
| a ledger row | the operator's `prune`, once settled and no backup can execute it again |

Trust boundary: the record, the 64 bound and the fences are kept by the Worker's own code; only the backend's own
refusal of late requests makes `deadline` real.

## II.8 Traces

1. **Normal, `nonrepeatable`:** `call(3, invoke)` read → commit `INTENT`, `call_id=c` → reserve `c` → invoke → `ok` →
   commit `DONE`, `reply(3, ok)`.
2. **Refused before anything:** `call(4, invoke)` with 64 unsettled through this end → `reply(4, refused(unresolved_effects))`,
   one commit, no intent, no row.
3. **Partly failed:** invoke raises after sending → `reply(5, uncertain{c5})`, `UNCERTAIN`. Caller: `check_effect(c5,
   not_happened)` → `{allowed: false, why: may_still_complete}`; later `check_effect(c5, happened)` → `{allowed: true,
   basis: statement}`; caller commits its decision; `record_resolution(c5, {resolution_id: r, …})` → `ok {recorded: r}`;
   `call(5)` again → `ok {resolved: happened}`.
4. **Stopped:** the caller gives its end back with `c5` unsettled. The end stays open at the Tool; the operator resolves
   `c5` in the ledger; at `adopt_next` `SERVE` enters `ADOPT`, which makes the entry `DONE`; K closes the channel.
5. **Recovered:** Worker lost after the reservation of `c6`. Next activation: `SERVE` finds the `INTENT` → `RECOVER`
   → `reply(6, uncertain{c6})` → `SERVE`.
   The caller asks `resolver {calls: [c6], rights: [check, settle]}` → `ok {ep}`, and passes `ep` up in its own `ok`.
   The holder settles `c6`; the Tool gives the resolver end back; the holder closes it.
6. **A notice nobody handles [now]:** a caller sends `withdraw {key: 7}` on its calling end. H14 defers it for ever; the
   caller later gives its end back; `close_returned` finds a message unread and never closes the channel. [new] H14
   reads it, `strays += 1`, and the channel closes once nothing else names it.

## II.9 [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I; `entelia_std` files are in
`std/src/entelia_std/`):
- §2: `tool.py:287-293`, `tool.py:146-147`.
- §3: `effects.py:90-93`, `effects.py:689-690`, `tool.py:273-278`, `tool.py:258-264`, `tool.py:246-255`.
- §4.1: `protocol.py:184-200`, `protocol.py:172-173`.
- §4.2: `tool.py:96-97`, `tool.py:225-226`, `bounds.py:59`, `resolution.py:30-34`.
- §5: `effects.py:714-715`, `effects.py:726-729`, `effects.py:718-723` (deadline and gone process allow
  `not_happened`: see "Gaps"), `effects.py:481-494`, `effects.py:697-699`, `tool.py:242-244`, the reconcile hook
  `ToolService.reconcile` (`tool.py:87`) used only in `effects.py:710-713`; the stuck caller is reproduced by
  `examples/compositions/word_count.py`.
- §6: `effects.py:679`, `resolution.py:14`.
- §7: `record.py:102-108`.
- §8: an unaccepted notice blocking its channel: see "Gaps"; `record.py:90-94`, `record.py:115-118`, `record.py:70-81`,
  `effects_admin.py:452-495`.
- §9: `tool.py:202`, `tool.py:42`.

| # | [now] | [new] |
|---|---|---|
| 1 | `idempotent` after 3 failed attempts: `refused(program_error)` though an attempt may have landed (`tool.py:355-358`) | `uncertain {call_id}`, settled as any other |
| 2 | backend failures are untyped exceptions | `NotSent` / `Rejected(kind)` / `Unknown` (§II.6) |
| 3 | the 64 bound only for `nonrepeatable` (`tool.py:202`) | the bound for every class but `read` |
| 4 | `record_resolution` does not check that the disposition is allowed (`effects.py:693-699`) | refused `disallowed: <why>` unless `check_effect` allows it at that moment |
| 5 | `check_effect` with a missing or invalid `disposition` can answer `allowed: true, basis: never_started` (`effects.py:716-717`) | `refused(bad_request)` |
| 6 | `reconcile` is a hook only (`tool.py:87`) | a `reconcile` operation where `describe` offers it |
| 7 | no way to list a caller's unsettled calls | `unsettled {limit?, cursor?}` |
| 8 | no `describe`; class known only from the package and initialization | `describe.effects` and `describe.ops[op].revision` |
| 9 | a repeated call whose entry is still `INTENT` is answered `uncertain` without `call_id` (`record.py:107`), and the real answer follows later under the same key | a repeat waits: kept in `work` (H5 defers the copy) until the entry is `DONE` or `UNCERTAIN`, then the one recorded answer |
| 10 | an `uncertain` answer too large to record loses its `call_id` (`bounds.py:151-173`, `P.UNCERTAIN`) | keeps `{call_id}`; it is always small |
| 11 | `docs/spec/programs.md` §2.2: "after `uncertain` … retries under a new key" | §6 step 4 |
| 12 | bases `deadline` and `process_gone` allow `not_happened` by themselves (`effects.py:718-723`) | fences only; `not_happened` needs `inspected` evidence while fenced |
| 13 | two closings | `superseded {by}` under §6's conditions |
| 14 | a recovered call of an operation with no outside effect can be closed only `happened` by statement | basis `no_effect` for `effect_free` operations |
| 15 | `Service.on_other` defers every well-formed message it has no handler for, with no condition (`keyed.py:187-191`) | H14: consumed and counted, no reply; an executor that accepts a notice gives it its own row |
| 16 | one state function `serve` recovers, serves, adopts and tidies in one activation (`tool.py:156-173`); the operator's resolutions are looked up on every activation | control field `step`: `SERVE`, `RECOVER`, `ADOPT` (§II.5), each one responsibility; the shared bookkeeping K starts nothing; adoption at `adopt_next` (README §8a, 26 December) |

**Gaps found in the code.**
- **`keyed.py`'s fallback defers known but unhandled messages with no condition** (`keyed.py:187-191`). A `withdraw`,
  `Stop`, `env` or any other standard notice that reaches a Tool stays unread for ever. `close_returned` closes only
  channels with nothing unread (`keyed.py:272-273`) and `end_resolvers` gives a resolver back only with nothing unread
  (`tool.py:291`), so one such notice keeps a given-back channel open and a settled resolver out for good. Corrected
  policy (H14): every well-formed message without its own row is read, counted in `strays`, and has no effect and no
  reply; a defer is used only with a named condition (H5, H10, and an executor's own rows).
- `record_resolution` trusts the caller's `basis` and disposition; it does not re-run `check` (`effects.py:693-699`).
- `check` allows `not_happened` on a passed deadline or a gone process alone (`effects.py:718-723`).
- `check_effect` does not validate `disposition` (`effects.py:691-692`, `effects.py:716-717`).
- The 64 bound is checked only in `serve_once` (`tool.py:202`).
- `idempotent` answers `refused(program_error)` after attempts that may have landed (`tool.py:358`).
- A repeated call on an `INTENT` entry and a cut `uncertain` answer both lose the `call_id` (`record.py:107`,
  `bounds.py:151-173`).
- No standard executor implements `reconcile`.

## II.10 Tests

**Implementation tests (this code):**
- one test per handler row H1–H15, including: a deferred call taken once room is made (H5); a release deferred until
  the lower key is served (H10); an uncorrelated reply read with no reply sent (H13); a `withdraw` and a `Stop` read and
  counted, after which a given-back channel closes and a settled resolver goes back (H14);
- `SERVE`, `RECOVER`, `ADOPT`: each guard; a Worker lost after every commit of each (K's, each per-call commit, each
  recovered entry, the adoption), for each class; never invoked twice for `nonrepeatable`; every outcome the same or
  `uncertain`; an `INTENT` found at `SERVE`'s start enters `RECOVER` before any call is served; an orphan is adopted
  only after the operator's ledger write, never sooner than `adopt_next`, and `SERVE` rests with `RetryLater` until
  then, a tick at most: the lookup is made at `adopt_next` with no other traffic, and a call meanwhile is answered
  within a tick; K never sends a `call` (a check over every commit of the suite); a Worker lost between the ledger write of `record_resolution`
  or `reconcile` and its commit, and between `reconcile`'s hook and its ledger write: one resolution, the same answer;
- the ledger unusable: no intent, no answer, `READS` still served.

**Protocol conformance (any implementation, from Part I alone, given an endpoint and a fault-injecting backend):**
- every class: the backend fails before sending, is rejected, and is lost after sending; the answer is `refused`,
  `refused(kind)`, and `uncertain` (or a retry for `read`), never `refused` after a possible effect;
- repeat with the same key and request; the same key with another request → `conflict`; a released key → `released`;
- 64 unsettled through one end → `unresolved_effects` through it, another end still served, settlement still served;
- `check_effect` for every `basis` and every `why`; `record_resolution` twice with different ids → `already_resolved`;
- a passed deadline or a gone process alone never allows `not_happened`; `inspected` without a fence is
  `may_still_complete`; each condition of `superseded` broken alone gives `not_superseding` (or `may_still_complete`);
- resolvers: no widening, `already_given`, `too_many_resolvers`, return after the last settlement, a duplicated
  resolver where the first decision wins, a duplicate of the calling end that gets `unknown_call`;
- release and closing never drop an unsettled call; a notice the Tool does not accept never blocks giving its end back.

**Isolation:** a Tool written from Part I alone passes the conformance suite; the same suite passes against
`ToolService` with its record in another layout, and against an independently written Tool (no `entelia_std.tool`),
with `examples/compositions/word_count.py` unchanged; no Registry, Provider or Agent is needed; a Tool restart is seen
only through the three answers.

---

## Open questions

Settled 26 December and written in above: A1 (three facts, `superseded`, fences), A2 (one class; `repeat_safe` and
`effect_free` per operation), A4 (`reconcile` records itself; `unsettled`), A7 (`disallowed`). Settled 27 December
and written in above: A1 (`inspected` only while fenced), A2 (`superseded` only through the same end, same resource
and scope, a result showing the effect, and a `supersedable` operation), A3 (fences permanent).

None open.
