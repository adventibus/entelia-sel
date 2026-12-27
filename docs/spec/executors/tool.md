# Tool: the shared contract for executors with outside effects

**Status: final design (Phase 0, 28 December), for the owner's review.** It builds on [`README.md`](README.md) (the
shared contract) and follows its §8 and §8a. Part I is the contract; **[v0.1]** marks what this design changes in it.
In Part II every row is **[now]** (the code at `entelia-sel` `d0172a4` does it, function named) or **[change n]** (item
n of §II.9). Formal, the Engine and the SDK are not changed.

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
  - **The settlement contract** (§4.2) applies only to a Tool whose effect class is not `read`. It is used only after
    an answer `uncertain`. A caller that never receives `uncertain` never meets it.
- **What it does not fix.**
  - The meaning of each operation: that is the executor's own specification (`model.md`, `mcp.md`, `workspace.md`…).
  - How a Tool is built: no shared class, state layout or helper is required.
  - How an operator settles effects outside Entelia (the ledger tools): that is operations, not this contract.
  - Exactly-once execution and outside rollback: nobody promises them (§6).

## 2. Endpoint

| End | How it is obtained | Passed, duplicated, given back |
|---|---|---|
| **calling end** | any end of the Tool's channel: lent by a Registry `lookup`, a Provider, the Tool's creator, or another executor | as the executor's own specification says |
| **resolver end** | the `ok` of `resolver` (§4.2), asked through a calling end or another resolver; the end comes with that answer | passed on (the right moves) or duplicated (the right is shared; the first decision still wins, §7) |

- **A resolver goes back by itself** once every call it names is settled. The Tool transfers its own end over the
  resolver channel, and the holder, now holding both ends, closes it.
- **A calling end with unsettled calls stays open at the Tool.** The caller may still give its end back. The
  unsettled calls stay, and then only a resolver made earlier or the operator can settle them.
- **A caller that ends with unsettled calls it still owns** first transfers their resolvers to the one it answers, or
  to its creator (README §5, question 5).
- Refusals and `uncertain` carry no end (README §5; `docs/spec/programs.md` §2.1).

## 3. Authority

- **A call belongs to the end it was sent through.** Its identity is the end, the key and the request. The right to
  observe and settle an unknown outcome is held by that end, and by the resolvers made from it.
- **A calling end** carries the right to send calls. Which operations succeed is the executor's own contract (scope,
  principal, policy).
- **A duplicate of a calling end is another end.** Its calls are other calls. It cannot observe or settle the calls of
  the original: they are `unknown_call` through it. To share that right, make a resolver and pass it on.
- **A resolver end** carries only `check` and/or `settle` on the calls it names. It never widens: a resolver made
  through a resolver names a subset of its calls and of its rights. Through a resolver, any operation other than the
  settlement operations is `not_permitted`, and any call not named is `unknown_call`.
- **The operator** can settle an effect in the ledger, outside Entelia. The Tool adopts that decision for a call whose
  calling end is gone. This is not an end and grants nothing inside Entelia.

## 4. Operations

### 4.1 The call contract (every Tool, every operation)

**Envelope.** `call {key, req}` through a calling end, `req.op` naming the operation. The answer is
`reply {key, req, out}` on the same channel, with `out` exactly one of `{"ok": result}`, `{"refused": why}`,
`{"uncertain": null | {"call_id": str}}`. `key` is an integer, or a text of 1 to 128 characters. `release {below}`
(a notice, no answer) says which integer keys the caller will not use again on that end.

### 4.2 The settlement contract (Tools of class other than `read`)

These operations are served through the calling end that made the call, or through a resolver with the right named.
They invoke nothing outside except `reconcile`. A `read` Tool refuses them (`unknown_op` or `unknown_call`).

| Operation | Request | `ok` result |
|---|---|---|
| `check_effect` (observe) | `{op, call_id: str, disposition: "happened" \| "not_happened" \| "superseded", by?: str, evidence?: str (≤ 1024)}`; `by` only, and always, with `superseded` | `{allowed: true, basis: str, fenced: str \| null, at: int, result?: object}` or `{allowed: false, why: str, fenced: str \| null, at: int, resolution?: object}` |
| `record_resolution` (decide) | `{op, call_id: str, resolution: Resolution}`, at most 16 KiB | `{recorded: resolution_id}` |
| `resolver` (delegate) | `{op, calls: [str] (≥ 1, distinct), rights: ["check" \| "settle"] (≥ 1, distinct)}` | `{ep: Ref}` |
| `reconcile` (let the Tool find out) | `{op, call_id: str}`; offered only where `describe` says `reconcile: true` | `{disposition: "happened" \| "not_happened" \| "unknown"}` |
| `unsettled` (what is still open) | `{op, limit?: int (1..64, default 64), cursor?: str}` (README §7) | `{calls: [{call_id: str, key, op: str, since: int}], next?: str}`, oldest first |

`Resolution` is `{resolution_id: str, call_id: str, disposition, by: str, under?: any, at: int, evidence?: str (≤ 1024),
note?: str (≤ 1024), basis: str, retry: "none" | "new_call_allowed"}`. `disposition` may be `superseded`, with
`superseded_by: call_id` and `retry: "none"`. `at` is milliseconds since the epoch.

### 4.3 What `describe` adds

A Tool that offers `describe` includes:
- `effects`: `{class: str, repeat_safe: [op], effect_free: [op], supersedable: [op], fences: [str], dedup_ttl_ms?: int,
  effect_deadline_ms?: int, reconcile: bool, unresolved_limit: 64, retain_results: bool}`.
  - `repeat_safe`: operations safe to send again under a new key, given the backend's guarantees **and concurrent
    callers** (README §5, fact 3). A plain overwrite is not repeat-safe where another caller may write in between; a
    change conditional on a version is. An `idempotent` class does not make every operation repeat-safe.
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
- **[v0.1]** `timed`: each timed setting of the executor, in milliseconds or `null` (off) (README §8b).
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
| `bad_request` | the request does not match the operation's typed schema |

Every executor's specification adds its own reasons per operation.

**`check_effect`.**
- `fenced` names the fence that holds (§6), or `null`. `result` is what the Tool kept of the outside result, cut to
  8 KiB, only for `happened` with basis `statement`.
- `basis` when allowed:

| `basis` | Allows | Means |
|---|---|---|
| `reconciled` | the disposition the backend gave | the backend answered about this call: a lookup by `call_id`, a deduplication record, a version written with the call's id |
| `statement` | `happened` | the caller accepts that it happened. A decision, not evidence. Always allowed; it never permits a new call |
| `never_started` | `not_happened` | the call was closed before any attempt: nothing was sent |
| `no_effect` | `not_happened` | the operation is `effect_free` (§4.3): it has no outside effect at all |
| `inspected` | `not_happened`, with `evidence`, **only while fenced** | the caller looked at everything the call could have changed, and its evidence decides the call's contractual effect. The operation's specification says what decides it: not merely that a file looks unchanged, when a write of the same bytes or a later change could hide the call. The fence keeps it so. Without a fence it is never allowed (decision A1 of 27 December) |
| `superseded` | `superseded` | every condition of "Closings" (§6) holds |

- A passed deadline or a gone process is a fence only. Alone it never allows `not_happened`.
- `why` when not allowed: `already_resolved` (with the `resolution`), `not_uncertain` (the call is not unsettled),
  `contradicted` (the backend says the other disposition), `evidence_required`, `may_still_complete` (not fenced),
  `not_superseding` (`by` is not a call of this end to the same resource and scope, or its result does not show the
  effect achieved, or the operation is not in `supersedable`).
- Refused: `unknown_call` (no such call through this end, or not named by this resolver), `not_permitted` (a resolver
  without `check`), `bad_request` (no valid `disposition`, or `by` missing or extra).

**`record_resolution`.**
- Refused: `unknown_call`; `not_permitted` (a resolver without `settle`); `bad_request` (no `resolution_id`, a
  disposition outside the three, or too large); `already_resolved` (another `resolution_id` was recorded first: the
  first decision is final); `disallowed: <why>` when `check_effect` would not allow the same disposition now (not
  `not_allowed`, which README §6 keeps for a policy).
- After it, the call itself, asked again under its key, is answered `ok {resolved: "happened"}`,
  `refused("resolved: not_happened")` or `ok {resolved: "superseded", by}`. The call is no longer unsettled and no
  longer counts against the bound. The decision is the caller's; the Tool only records it. Making `resolution_id`
  from the caller's own request identity makes every retry the same.

**`resolver`.** Refused: `bad_request`; `unknown_call` (a call that is not unsettled and of this end, or not in the
asking resolver); `not_permitted` (more rights than the asking resolver has); `already_given` (the same asker already
has a resolver covering these calls and rights); `too_many_resolvers` (256 live).

**`reconcile`.** On a definite answer the Tool records the resolution itself, with basis `reconciled` and `by` the
Tool, together with the answer. `unknown` is the answer when the backend cannot be read, never a guess. Refused:
`unknown_call`, `not_permitted` (needs `settle`), `unsupported` (the backend cannot tell).

**`unsettled`.** The unsettled calls of this end (through a resolver: the calls it names that are still unsettled).
`next` is there if and only if the list was cut; send it as `cursor`. A cursor stays valid while the calls before it
are unsettled; a settled call is simply not listed again. A caller that lost a `call_id` can find it again, settle it,
and get below the bound.

**What the caller does with each answer:**

| Answer | What the caller does |
|---|---|
| `ok` | Use the result. A failure the tool reported is inside it (an exit code, `error: true`) and is the caller's to judge |
| `refused(why)` | Nothing happened outside. It may change the request, or send again under a **new** key |
| `uncertain {call_id}` | It **owns the duty** to settle the call, until it hands it over (§6). It keeps `call_id` in its state |
| `uncertain` with no `call_id` | Only from a Tool of class `read` or from an executor that keeps no record of outside calls (Interaction). Nothing can be settled: treat as unknown and decide alone |
| no answer yet | Wait. A Tool never answers because of a timeout of the caller. **[v0.1]** A caller's deadline ends its wait, not the call: the call may still complete, and its late answer is digested as README §8c says |

## 6. Effects

**The effect class.** A Tool has one class, the most demanding any of its operations needs (Formal SEL4). It says
what a call may do if it is sent again, and so what the Tool does after losing its Worker:

| Class | A repeat of the outside call… | After a lost Worker | `uncertain` from it means |
|---|---|---|---|
| `read` | has no outside effect (it may cost again, and may answer otherwise) | the call is made again | never answered; a read that cannot be done is `refused(unavailable)` |
| `idempotent` | leaves the same effect as once | made again | the attempts failed in an unknown way. Whether a new call is safe is the operation's `repeat_safe` (§4.3), not the class |
| `deduplicated` | is made once by the backend, while it remembers the call's key | made again with the same key while the backend remembers it; then `uncertain` | the backend's memory of the key has passed, or the attempts failed in an unknown way |
| `nonrepeatable` | may do it twice | never made again: `uncertain` | the call may have run once, or not at all. It never runs again by itself |

A caller does not need to know the class to use a Tool correctly. It only must handle the three answers as §5 says.
There is no per-operation class. An executor may publish per-operation `repeat_safe` and `effect_free` (§4.3); they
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

**Fences:** `deadline` (the backend refuses a request older than `effect_deadline_ms`, and that time has passed since
the last attempt ended), `process_gone` (every local process of the call is proven ended and was the only path to the
effect), `version` (the call's version condition no longer holds at the backend). Each Tool states in
`describe.effects.fences` which it can establish. **A fence must be permanent** (decision A3 of 27 December). A
`version` fence is permanent only where the backend's versions never recur (a generation number, an object version
id). Where a version can come back (a filesystem's inode, size and modification time), the condition may hold again
later and the first call could still land, so such a Tool does not list `version` in `fences`.

**Closings.** An unsettled call is closed by one of three: `happened` (nothing may follow), `not_happened` (a new call
under a new key is allowed), or `superseded {by: call_id}` (decision A2 of 27 December). `superseded` is allowed only
when **all** of these hold:
- the call is fenced;
- `by` is a later call **of the same end** (never of another end, nor of a duplicate), to the same resource and scope;
- `by`'s recorded result shows the requested effect achieved, by the rule the operation's specification gives. An `ok`
  alone is not enough: a failed command, a tool's `error: true` or a partial sync can be `ok`;
- the operation's specification states that superseding is safe for it, published in `describe.effects.supersedable`.
  An operation not listed there is never superseded.

`superseded` records that the effect is covered, **not** that the first call did not happen. Nothing may follow it. A
holder of only a resolver cannot make the later call, so it cannot supersede; it settles by the other closings.

**Settling an `uncertain` call, in order:**
1. If `describe` says `reconcile: true`, ask `reconcile`. A definite answer ends it.
2. Otherwise close it as allowed above: `check_effect` with the closing, then commit the decision in the caller's own
   state, then `record_resolution` until it is `ok`. `happened` by `statement` is always possible.
3. Or hand the duty to whoever the caller answers: ask a `resolver`, and pass it in an `ok` answer of its own in
   README §5's one shape (`unknown`, `resolvers`, `more?`), with the end transferred along with that answer. A caller
   that passes the resolver on keeps no duty for it.
4. A caller that wants the effect again sends under a new key only (a) after `not_happened`; (b) for a `repeat_safe`
   operation whose first call is fenced or whose late landing is harmless (the first call **stays unsettled** until
   decided, or closed `superseded {by}` where allowed); or (c) when it accepts that the effect may happen twice. A
   call neither decided nor fenced stays, counts against the bound and is listed by `unsettled`.

**A composite** (an executor whose request is served by several calls) answers as README §2 rule 5 says, naming
unknown steps as in step 3.

## 7. Concurrency

- **Order:** answers come in any order (README §1).
- **Repeat** (README §1): the same end, key and request gets the recorded answer, and nothing is done again. The same
  key with another request is `conflict`. A repeat that arrives while the first call's outcome is not yet recorded
  waits for it, and then gets the one recorded answer. It never gets a reply of its own before that.
- **`check_effect`:** a repeat is harmless. Its class is `read` in meaning; it is served as a local operation of the
  Tool.
- **`record_resolution`:** the same `resolution_id` again is `ok {recorded}`, harmless; a different one after the
  first is `already_resolved`. Duplicated resolvers race; the first decision wins.
- **`resolver`:** the recorded answer under the same key; the same request under a new key is `already_given`, so one
  asker cannot pile up ends.
- **Other ends** are never affected by one end's unsettled calls or bound.

## 8. Lifecycle

- **Creation [v0.1]:** a Tool's timed settings are fixed when it is made (README §8b).
- **Ending words (README §6):** this contract adds none. A Tool is ended by its creator's lifecycle; each executor's
  specification says which of `stop`, `Stop`, `close`, `dispose` it accepts. A notice a Tool does not accept is read
  and has no effect; it never blocks its channel.
- **An unsettled call is never forgotten.** Releasing its key does not drop it; the caller giving its end back does
  not drop it. It ends only by a resolution: through the calling end, a resolver, `reconcile`, or the operator.
- **Lifetime and clean-up.** A recorded answer leaves when its key is released or its calling end is given back. A
  resolver goes back once its calls are settled (§2). A settled ledger row is removed by the operator's `prune`, only
  once no history or backup could execute it again. An unsettled call, a call read and not yet answered, and an owed
  answer never leave by clean-up.

## 9. Limits

- **64 unsettled calls per calling end.** At the bound, every new call through that end that may have an effect is
  `refused(unresolved_effects)`. Settlement operations and `unsettled` are still served. Other ends are not affected.
  The bound counts for every class but `read`.
- **256 live resolvers per Tool.**
- **Sizes:** a `Resolution` at most 16 KiB; `evidence` and `note` at most 1024 characters; a kept `result` cut to
  8 KiB; `unsettled` at most 64 per answer.
- **A Tool that cannot record safely does not answer.** If its record of outside calls is unusable, calls wait unread
  or unanswered; they are not refused or guessed. Operations that only read may still be served.
- **Trust boundary.** The record, the bound and the fences are kept by the Tool's own Worker code. A `deadline` fence
  is only as good as the backend's refusal of late requests; a Tool claims it only where the backend enforces it on
  every path.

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

## II.1 What it provides

`ToolService` (`std/src/entelia_std/tool.py`) on `Recorded` (`record.py`) on `Service` (`keyed.py`), with the effect
ledger (`effects.py`). It gives any executor with outside effects: the record of each call (a repeat gets the
recorded answer), the per-call path of its effect class (an intent before a `nonrepeatable` invocation), the ledger
reservation, the settlement contract, resolvers, `describe.effects`, recovery of lost intents, and adoption of the
operator's resolutions. A subclass with `OPS` and `invoke` is a working Tool, usable by any caller with an end.
Model, MCP, Workspace, Auth and Sandbox are built on it; Interaction uses `Recorded` only. Another implementation may
keep entirely different state, provided Part I holds.

**Required:** no executor by call. It spawns `std.wait` (`timing.md` Part I) for its timed duties **[change 3]**. Outside Entelia: the effect ledger (a SQLite file per Tool pool) for every class but
`read`, and the subclass's backend through the hooks of §II.5.5.

## II.2 Message inventory

| Message | Direction, end | Keyed | Answer forms |
|---|---|---|---|
| `call {key, req}`, op in `OPS` | in, calling end or resolver end | yes | `reply` with `ok`, `refused(why)`, `uncertain {call_id}` (§5) |
| `call`, op not in `OPS`, malformed, too large, released key, while full, a repeat | in, any end | yes | as H1–H8 below |
| `release {below}` | in, calling end | no (notice) | none |
| `reply {key, req, out}` to an own call | in, from a subclass's callee | answers our key | — |
| `woke {id}` | in, from a Wait it spawned **[change 3]** | no (notice) | none |
| `reply` uncorrelated or late | in, any end | — | none (counted) |
| notices with no row (`withdraw`, `Stop`, `env`, `member`, …; `protocol.py`) | in, any end | no | none |
| uninterpretable bytes | in, any end | — | none |
| any message on an end whose dual the Tool also holds | in | — | none |
| `reply {key, req, out}` | out, on the end of the call | — | — |
| a resolver end | out, transferred with the `ok` of `resolver`; given back over itself once settled | — | — |
| `close` | out, a channel given back | — | — |
| spawn of a `std.wait {until_ms, id}`; its end given back to cancel it | out, by `WAKE` and ending states **[change 3]** | — | `woke {id}` once, unless cancelled (`timing.md` Part I) |
| `release {below}` | out, to a callee | no | — |

## II.3 Handlers

No handler sends, transfers, closes, calls a backend or commits. "Answer later" means `answers += Answer(job, out)`;
upkeep (1) of the next state function sends it (§II.5.1). Every row is taken in every control state. A subclass adds
rows of its own only for messages these rows do not name, or adds checks in `asked` before H7.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| H1 [now] | `call`, not a well-formed call | form | `strays += 1` | `Service.on_call` |
| H2 [now] | `call` on an end whose dual it holds | its own unread call? | if so, that call settled `refused(returned)` | `Service.on_call` → `settled` |
| H3 [now] | `call` whose request and answer room exceed `min(message, LIMIT·2/3)` | size | answer later `refused(too_large)` | `Service.on_call` |
| H4 [now] | `call`, `op ∉ OPS` | op | answer later `refused(unknown_op)` | `Service.on_call` |
| H5 [now] | `call` | `full` (32 waiting, or the state bound); the same `(via, key)` in `work`; its entry still `INTENT` (`undecided`); `out_of_turn` | none: **defer**, taken when, in order, room is made, the first copy left `work` or got its answer, the earlier key was read | `Service.on_call`, `Recorded.full`, `Recorded.undecided`, `Service.out_of_turn` |
| H6 [now] | `call` through a resolver end | the resolver's `rights` and `calls` | answer later `refused(not_permitted \| unknown_call)` | `ToolService.asked` → `beyond` |
| H7 [now] | `call`, integer key below `low[via]` | key | answer later `refused(released)` | `Recorded.asked` |
| H8 [now] | `call`, every check passed | — | `work += Job` | `Recorded.asked` |
| H9 [now] | `release`, malformed | form | `strays += 1` | `Recorded.on_release` |
| H10 [now] | `release {below}` with a `Job` of this end below it still waiting | — | none: **defer**, taken once those jobs are served | `Recorded.on_release` |
| H11 [now] | `release {below}` | — | `low[via] = max(below, low[via])`; released told records dropped | `Recorded.on_release` → `drop_released` |
| H12 [now] | `reply` matching `calls[key]` (end, request) | correlation | pop `calls[key]`; `links.owed +=`; `answered` | `Service.on_reply` → `settled` |
| H13 [now] | `reply` uncorrelated or late | correlation fails | `strays += 1` unless both ends are its own | `Service.on_reply` |
| H14 [now] | a well-formed notice no row names | — | `strays += 1` | `Service.on_other` |
| H15 [now] | uninterpretable bytes | — | `strays += 1` | `Service.on_other` |
| H16 [change 3] | `woke {id}` | a `WaitRec` in `waits` with this end and `id` | that `WaitRec` removed; nothing marked done (the duty's own state re-checks its due time, `timing.md` rule B4). No match (stale, or crossing a cancel): `strays += 1` | `ToolService.woke` |

A subclass that makes calls of its own overrides `answered` (H12's hook) for its replies.

## II.4 Private state

**Format.** Each type sets its own `format`. **[change 3]** `ToolState` changes, so every type built on `ToolService`
bumps its format by one (Model 5 → 6, MCP 6 → 7; Workspace, Auth, Sandbox in their own specifications). No state of
the old format is read; there is no converter (unreleased formats).

**`ServiceState`** (`keyed.py`) [now]

| Field | Type, initial | Fact | Changed by | Invariant, max |
|---|---|---|---|---|
| `format` | `int`, the type's | layout of this state | never | constant |
| `next_key` | `int`, 0 | next key of its own calls | `call` | only grows |
| `calls` | `dict[int, Pending]`, `{}` | own calls not yet answered: `Pending {to, req, purpose, about}` | `call` adds; H12 removes | — |
| `links` | `dict[Endpoint, Link]`, `{}` | per callee end, `Link {low, next, owed}`, for releases | `call`, `settled`, `release_keys`, `closed` | one per callee end |
| `answers` | `list[Answer]`, `[]` | answers decided by a handler, not yet sent | handlers add; upkeep (1) empties | counts in `waiting`: with `work`, < 32 before a new call is read |
| `strays` | `int`, 0 | messages read and dropped | handlers | counter |

**`RecordState`** (`record.py`) [now]

| Field | Type, initial | Fact | Changed by | Invariant, max |
|---|---|---|---|---|
| `work` | `list[Job]`, `[]` | calls read and not served: `Job {via, key, req}` | H8 adds; `SERVE` removes | `len(answers) + len(work) < 32` before a new call is read |
| `record` | `list[Kept]`, `[]` | every served call still kept | `SERVE`, `RECOVER`, `ADOPT`, resolutions, upkeep (4), (5) | one per `(via, key)`; within `bounds.state()` with owed room |
| `low` | `dict[Endpoint, int]`, `{}` | per calling end, keys below it are released | H11, `closed` | only grows per end |

**`Kept`**: `job`; `st` (`INTENT` → `UNCERTAIN` → `DONE`, or `INTENT` → `DONE`); `out` (the answer sent); `call_id`
(its ledger name); `made` (`[right, commit number]` of its intent); `given` (what `prepare` put aside). Formal's
`intent(q)` is `INTENT` or `UNCERTAIN`; `UNCERTAIN` only adds that the caller was told.

**Due times and Waits** [change 3]. A timed duty keeps its due time in committed state (`adopt_next` here; a
service's own `*_ms` fields or `Deadline` records, `timing.md` §III.1). The live Waits are `WaitRec {id, ep,
until_ms}` records in `waits`. There is no per-duty wake record: one Wait covers the earliest due of all duties.

**`ToolState`** (`tool.py`)

| Field | Type, initial | Fact | Changed by | Invariant, max |
|---|---|---|---|---|
| `resolvers` [now] | `dict[Endpoint, Resolver]`, `{}` | by the Tool's own end: `Resolver {of, by, calls, rights}` | `make_resolver` adds; a resolution removes from `calls`; upkeep (3) gives back; `closed` drops | ≤ 256; `calls` ⊆ unsettled `call_id`s of `of`; rights never wider than the asker's |
| `ledger_id` [now] | `str`, `""` | the ledger it is bound to | first reservation | set once |
| `ledger_seq` [now] | `int`, 0 | highest reservation committed | each reservation | only grows; a ledger ending below it is stale |
| `step` [now] | `SERVE \| RECOVER \| ADOPT \| <the service's own>`, `SERVE` | the control state | `ctx.enter` in state functions | `RECOVER` only while an `INTENT` entry exists |
| `adopt_ms` [change 3] | `int \| null`, `60 000` | the adoption setting (README §8b); replaces `adopt_wait_ms`; `null`: off | creator only | constant; `> 0` when set |
| `adopt_next` [now] | `int`, 0 | the earliest Worker-clock time `ADOPT` reads the ledger again | `ADOPT` | — |
| `waits` [change 3] | `list[WaitRec]`, `[]` | the live Waits it spawned | `WAKE` and ending states add and give back; H16 removes | `len ≤ max_waits` |
| `wait_seq` [change 3] | `int`, 0 | the last Wait `id` | `WAKE` | only grows |
| `max_waits` [change 3] | `int`, 2 | the bound of live Waits (`timing.md` rule B5), a policy default | creator only | constant; ≥ 1 |
| `tick_ms` | removed **[change 2]** | — | — | — |

**Invariants across fields** [now].
- `st is DONE` ⇔ `out` is not `uncertain`, and `out` is the answer sent (`Recorded.settle`, `ToolService.settle`).
- A `Kept` with `st is not DONE` is never removed by a release or a closed channel (`drop_released`, `closed`).
- `count(st is not DONE and via = e) ≤ 64` for new effects through `e` (`over_bound`).
- An `INTENT` entry exists only between its intent commit and its result commit in one activation, or until the next
  activation recovers it.

## II.5 State functions

### II.5.1 Upkeep and the selector

**Upkeep** (`ToolService.upkeep`) runs at the top of every state function, shared states and the service's own. It
does README §8a's five things and no others **[change 1]**: (1) send owed replies (`send_answers`, a commit between
batches only for size); (2) release answered keys of its own calls (`release_keys`); (3) give back settled resolvers
(`end_resolvers`); (4) close channels given back with nothing unread, with their records (`close_returned`,
`closed`); (5) drop strays: told records below `low` (`drop_released`). It never starts a request and never reads a
backend or the ledger.

`keep_what_came` (commit what was read when it might not fit with the first answer) is not upkeep. It is the first
step of every state that answers calls (`SERVE`, `RECOVER`, and a service's own answering states) **[change 1]**.

**The selector** `select(ctx)` **[change 1]** is a pure function. It reads state, the view and the Worker clock, and
starts nothing. It names the state that must act after `SERVE`'s batch, in this order: the service's own state
(`select_own(ctx)`, §II.5.4), then `ADOPT` when `adopt_due(ctx)`, then `WAKE` when `wait_plan(due_times(ctx), waits,
max_waits)` asks for a spawn or a give-back, else `None`. `None` means a plain rest with **no hint**; a message wakes
the executor (a Wait's `woke` included). No state releases with `RetryLater` for a timed
duty **[change 2]**. `NotHere` and `Transient` still end an activation with nothing committed past the last commit,
and the Worker retries or another Worker serves (README §3).

`adopt_due(ctx)` **[change 3]**: `adopt_ms` is not `null`, orphans exist, and `now ≥ adopt_next`. `due_times(ctx)`
**[change 3]** is the list of due times of every pending timed duty: `adopt_next` while orphans exist and `adopt_ms` is
set, plus what the service's own `due_times` hook adds (§II.5.4). An *orphan* is an `UNCERTAIN` entry whose calling end and every
resolver of it are gone.

### II.5.2 The shared states

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery, Worker lost before / after each commit | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 1] | serve each call in `work`, local calls first, one commit per call | creation; entered by every other state when done; a message | the backend through `invoke`; the ledger (`reserve`, `run`, `told`, `row`, `resolve`); `reconcile` and `gone` hooks for settlement calls | per call: one, or two for a `nonrepeatable` call or an `uncertain` (intent, then result and reply) | `RECOVER` (guard a); `select(ctx)`; else rest | §II.5.3 table | `ToolService.serve` |
| `RECOVER` [now] | answer `uncertain` once for each intent a lost activation left | an `INTENT` entry at `SERVE`'s start | the ledger: mark the row `unsettled`, or `never_started` if no reservation | one per entry, its new status and its reply; the last holds `enter(SERVE)` | `SERVE` | before an entry's commit: still `INTENT`, the ledger mark is idempotent, the reply goes once with the commit; after: `UNCERTAIN`, reply out | `ToolService.recovering` → `recover` |
| `ADOPT` [change 3] | take the operator's ledger resolution for each orphan, and fix the next look | `adopt_due(ctx)` | the ledger: `row` per orphan (no write) | one: the adopted entries, `adopt_next = now + adopt_ms`, `enter(SERVE)` | `SERVE` | before: nothing changed, the ledger read again; after: entries `DONE`, upkeep (4) closes their channels | `ToolService.adopting` |
| `WAKE` [change 3] | keep the Waits: spawn one for the earliest uncovered due, give back those no longer needed (`timing.md` rules B3, B5, B6) | `wait_plan(due_times(ctx), waits, max_waits)` is not `(None, [])` | spawn of a `std.wait {until_ms, id}`; transfer of each given-back Wait's end over itself | one: the spawn, the transfers, `waits`, `wait_seq`, `enter(SERVE)` | `SERVE` | before: nothing spawned, `WAKE` runs again; after: the Waits are as recorded | `ToolService.waking` |

**`SERVE` in order** (`ToolService.serve`):
- (a) An `INTENT` entry in `record` (`lost_intents`) → enter `RECOVER`, nothing served. No activation of `SERVE`
  leaves one committed, so a lost Worker left it.
- (b) Upkeep; then `keep_what_came`.
- (c) While `next_call(s)` gives a job: remove it from `work`, `serve_call`, **commit**. `next_call` takes local calls
  (`LOCAL`: `describe`, the settlement operations, a service's own local operations) before calls that invoke the
  backend **[change 4]**. So a settlement call never waits behind an invocation whose backend this Worker cannot
  reach. Among the rest it takes the oldest; a `READS` call passes older ones only while the ledger is unusable [now].
- (d) Upkeep; then `select(ctx)`: enter the state it names, or rest.

`RECOVER`, `ADOPT` and `WAKE` never rest; an unusable ledger ends the activation with `NotHere` and nothing committed.

### II.5.3 `SERVE`: the steps of one call

`serve_call(ctx, job)` [now], in order:
1. `repeated` → the recorded answer, or `refused(conflict)`. Ends.
2. **`nonrepeatable`** (`serve_once`): for an invocation, `unfit` → the 64 bound (`over_bound`) → `reachable` →
   `activation_live` → `commits_left(2)` → the ledger identity (`ledger_call`, `unfenced`). Then append `Kept`
   (`INTENT`, `call_id`, `given = prepare`), **commit** the intent, `invoke_once` (`reserve`, `activation_live`, run
   once) or `act_local`, `settle`. The per-call commit holds the result and the reply. Formal SEL4's order: the
   result of a `nonrepeatable` call is committed only over its intent committed before (T2), and `uncertain` is
   answered only for such an intent (T3).
3. **`read`, `idempotent`, `deduplicated`**: the bound; append `Kept`; `act_local`, or `invoke_again` (`reachable`;
   reserve in the ledger except for `read` and `READS`; run; up to `runtime.FAILURES` attempts). If the outcome is
   `uncertain`, or the ledger says "never again": **commit** the intent first, then `settle`. Else `settle` (the
   per-call commit holds the result and the reply).
4. **Settlement operations** (`act_local` → `effects.serve`): local, never reserved; the ledger must be usable, else
   `NotHere` and nothing committed.
   - `check_effect`, `unsettled` (`list_unsettled`): read the ledger row (for `check_effect`, also the `reconcile` and
     `gone` hooks); no ledger write.
   - `record_resolution`: the `check_effect` test of the same disposition (`refused(disallowed: <why>)` if it fails,
     nothing written); then the ledger write `resolve` (one durable transaction that keeps the first resolution); then
     in state the `UNCERTAIN` entry becomes `DONE` with the resolved answer and its `call_id` leaves every resolver
     (`adopt`, `resolved`); `ok {recorded}` or `already_resolved` from what the ledger kept.
   - `reconcile`: a resolution already in the ledger answers, the backend not asked. Otherwise the `reconcile` hook,
     once. On `happened` or `not_happened`: the ledger write `resolve` with `{resolution_id: "reconcile:" + call_id,
     by: <this Tool>, basis: "reconciled", retry: "new_call_allowed" | "none"}`, then the state change as for
     `record_resolution`. On `unknown`: nothing written.
   - `resolver` (`make_resolver`): a duplicate of the asking end, its `Resolver` record and the `ok` in one commit.
   - Any ledger write comes **before** the per-call commit, which holds the state change and the reply together.

**Recovery, Worker lost** [now]:

| Lost after | State found | Next activation | Outside |
|---|---|---|---|
| a handler's read, before any commit | message unread again | read again | nothing |
| an upkeep or `keep_what_came` commit | answers sent or `work` kept | continues | nothing |
| the intent commit (`nonrepeatable`), before the reservation | `INTENT` | `RECOVER`: row `never_started`, answer `uncertain`; `check_effect(not_happened)` allowed by `never_started` | nothing sent |
| the reservation, during or after the call | `INTENT` | `RECOVER`: row unsettled, answer `uncertain`; never invoked again | may have happened |
| the per-call result commit | `DONE`, reply sent | nothing to do | as answered |
| before the result commit, `read`/`idempotent`/`deduplicated` | call in `work` (or unread) | made again; for `deduplicated` only within `dedup_ttl_ms`, then intent committed and `uncertain` | harmless by class |
| `record_resolution`'s ledger write, before its commit | ledger resolved; entry `UNCERTAIN`; call in `work` or unread | served again: `resolve` returns the kept resolution, the same `resolution_id` is `ok {recorded}`; if the calling end is gone meanwhile, `ADOPT` takes it | nothing |
| `reconcile`'s hook, before its ledger write | entry `UNCERTAIN` | served again: the hook is asked again and gives the same definite answer (§II.5.5) | only what the hook does, once per `call_id` |
| `reconcile`'s ledger write, before its commit | ledger resolved; entry `UNCERTAIN` | answered from the ledger, the hook not asked | nothing |

**The window that remains** [now, documented]: between the Engine revoking the activation's right and the first byte
of the call, `activation_live` narrows but does not close the window. Only the other system could refuse such a late
call.

### II.5.4 What a service adds: its own states and hooks

A service built on `ToolService` adds the states of its other responsibilities (retry scheduling, sweeps, lifecycle,
ending), each one responsibility, in its own Part II. The shared code gives these hooks, and only these:

| Hook | What it may do | What it may not do |
|---|---|---|
| `select_own(ctx) -> state \| None` [change 1, renamed from `after_serving`] | a pure lookup: name the service's own state that has work, in its stated order | start anything; read a backend |
| an own `@state` | its one responsibility. It begins with guard (0) "something read is `SERVE`'s → enter `SERVE`" unless it answers calls itself, then upkeep. It ends by entering `SERVE` or a state of its own. It rests with no hint. It may call the service's own ledger for its own effect (Sandbox `release`, under a `call_id` no caller made, with the class it declares) | serve calls of `SERVE`'s kind; release with `RetryLater` for a timed duty; spawn or give back Waits (`WAKE` does) |
| `due_times(ctx) -> list[int]` [change 3] | a pure lookup: add the due times of the service's own pending timed duties | start anything |
| `next_call(s)` | narrow which jobs `SERVE` takes (Model: not those waiting for a retry) | start anything |
| `serve_call`, `serve_once`, `act_local`, `local`, `invoke`, `prepare`, `unfit`, `reachable`, `recover` | add steps of serving **that call**: validation, the class it is recorded under, its outcome, the due time of a pending duty for it | change the executor's lifecycle stage; schedule a sweep; spawn a Wait or call another executor; give back ends other than the call's own |
| `lost_intents(s)` | leave out an intent the service answers itself (Workspace's accepted `close`) | — |
| `answered(ctx, key, call, out)` | the handler of replies to the service's own calls | send, call, commit |
| `upkeep` extension | only README §8a's five things (dropping settled records of its own, giving back ends it owes) | decide, read a backend, start a request |

**Timed duties [change 3]** (Pattern B, `timing.md` §III.2). A service's duty with a time (a retry, a sweep, a
lookup) keeps its due time in its state and lists it through `due_times`. The state that owns the duty fixes the time in
its commit (`SERVE` may fix it for a call in that call's commit). The shared `WAKE` keeps a Wait for the earliest due;
H16 digests `woke`; the owning state, chosen by `select_own` when `now ≥` its due, re-checks its own condition. A duty
settled first simply leaves `due_times`; `WAKE` gives back a Wait no due needs. **Ending:** a service's ending state gives
back every live Wait (rule B7) before its own ends.

**Where settlement is served.** Settlement stays in `SERVE` when it is local bookkeeping (the ledger row and the
record). A service whose settlement writes or reads its backend (Auth's `reconcile` writes its store) serves it in a
state of its own (Auth `SETTLE`), routed by `next_call` and `select_own`; that state calls `serve_call` per call, so the
per-call path stays the shared one.

### II.5.5 Backend interface

What a subclass gives (`tool.py`) [now]:

| Hook | Meaning |
|---|---|
| `effect` / `class_of(s)` | the class of the type, or of the executor fixed in its state |
| `invoke(s, job) -> answer` | the outside operation. Returns `ok`, `refused` or `uncertain`, or raises |
| `reachable(s, job)` | raises `NotHere` if this Worker cannot reach the backend: nothing recorded, another Worker serves |
| `unfit(s, job)` | a refusal decided before any intent |
| `prepare(s, job)` | what goes into the intent's commit besides the request |
| `local(ctx, job)` | a `LOCAL` operation: state changes only |
| `target`, `identified`, `shown` | the call identity's target (never a secret), the request as identified (credential references left out), what the ledger shows |
| `client_wait_ms`, `effect_deadline_ms`, `dedup_ttl_ms`, `retain_results` | declared limits; `None` means no guarantee |
| `reconcile(s, call_id, row)` | `happened` / `not_happened` / `unknown`, if the backend can tell. Called by `reconcile` and by `check_effect`, possibly again after a lost Worker, so it must be repeatable per `call_id`: asked again it gives the same definite answer, and any backend write it makes is done under `call_id` and leaves the same state when repeated |
| `gone(s, row)`, `outdated(s, row)` | whether every local process of the call is proven ended; whether its version condition no longer holds at a backend whose versions never recur |
| `achieved(s, wanted, req, result)` | whether a later call's recorded result shows the effect of a `SUPERSEDABLE` operation achieved |
| `op_schema(op)` | the input schema, for `revision` |

**What `invoke` raising means** [now]. `NotSent` (nothing reached the other system), `Rejected(kind)` (it did
nothing) or `Unknown` (sent, no usable answer); any other exception counts as `Unknown` (README §3).
- In `invoke_once`: `NotSent` → `refused(unavailable)`; `Rejected` → `refused(kind)`; anything else → `uncertain`.
- In `invoke_again`: `NotSent` and a transient failure → `Transient` (nothing recorded, later); `Rejected` →
  `refused(kind)`; anything else is tried `runtime.FAILURES` times, then `refused(unavailable)` for a read and
  `uncertain` for a call that may have landed.

**What a backend never decides:** the control state, any message to another executor, any widening of an end's
authority, the answer to a call already recorded, or when Entelia commits.

**The effect ledger** (`effects.py`, `docs/spec/programs.md` §5.1): a SQLite file per Tool pool, outside the Engine's
store, never restored with it. A call of class other than `read` is **reserved** in one durable transaction before it
starts (`Ledger.reserve`). `call_id = sha256(JCS(identity))`. A ledger that is missing, foreign, damaged, stale or
fenced raises `Unusable`: nothing invoked, nothing answered.

## II.6 Ends

- **Obtained:** the Tool holds its own channel's ends from creation; the parent end of each Wait it spawns
  (`WAKE`) [change 3].
- **Passed:** a resolver end, a duplicate of the asking end, transferred with the `ok` of `resolver`
  (`make_resolver`) [now].
- **Given back:** a settled resolver goes back over itself (`end_resolvers`) [now]; a channel given back is closed
  when nothing is unread and `needs` does not name it (`close_returned`) [now], a woken Wait's channel included; a
  live Wait's end by `WAKE` or the ending state, to cancel it [change 3].
- **Narrowed:** a resolver is never wider than its asker (`make_resolver`) [now]; a service narrows its own ends in
  its own specification.

## II.7 Lifecycle, timed behaviour, late answers

**Lifetime and clean-up** [now]:

| Item | Leaves when |
|---|---|
| `Kept` `DONE` | its key is released and it was told, or its channel closed (`drop_released`, `closed`) |
| `Kept` `INTENT` / `UNCERTAIN` | only by recovery (→ `UNCERTAIN`) and a resolution (→ `DONE`) |
| `Resolver` | all its calls settled (given back) or its channel closed |
| `low[e]`, `links[e]` | the channel of `e` closed |
| a calling channel | given back, nothing unread, and `needs` no longer names it |
| a ledger row | the operator's `prune`, once settled and no backup can execute it again |

**Timed behaviour** [change 3]. The shared code has one timed setting, `adopt_ms` (default 60 s; `null`: orphans are
never adopted, and their channels stay open until a resolution comes through the protocol). While orphans exist,
`adopt_next` is in `due_times`, so `WAKE` keeps a Wait for it and `ADOPT` runs when it comes, with no other traffic. Pattern
B; precision as `timing.md` Part I §8.

**Late answers.** A Tool has no deadline on its callers; a caller's deadline is the caller's (README §8c). A backend
answer that comes after the Worker stopped waiting is not seen at all: the attempt counts as `Unknown`. A `woke`
for a Wait no longer recorded is digested and dropped (H16).

**Trust boundary.** The record, the 64 bound and the fences are kept by the Worker's own code; only the backend's own
refusal of late requests makes `deadline` real.

## II.8 Replaceability

An independent implementation honours Part I only: the envelope and repeat rules (§4.1, §7), the three answers and
their promises (§5, §6), the settlement operations and resolvers where the class is not `read`, `describe.effects`
and `timed`, the limits (§9). It may keep any state, any number of control states, any ledger, any way of waiting.
These checks apply to it from outside:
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

The same suite passes against `ToolService` with its record in another layout, and against an independently written
Tool (no `entelia_std.tool`), with `examples/compositions/word_count.py` unchanged; no Registry, Provider or Agent is
needed; a Tool restart is seen only through the three answers.

**Traces.**
1. **Normal, `nonrepeatable`:** `call(3, invoke)` read → commit `INTENT`, `call_id=c` → reserve `c` → invoke → `ok` →
   commit `DONE`, `reply(3, ok)`.
2. **Refused before anything:** `call(4, invoke)` with 64 unsettled through this end → `reply(4,
   refused(unresolved_effects))`, one commit, no intent, no row.
3. **Partly failed:** invoke raises after sending → `reply(5, uncertain{c5})`, `UNCERTAIN`. The caller:
   `check_effect(c5, not_happened)` → `{allowed: false, why: may_still_complete}`; `check_effect(c5, happened)` →
   `{allowed: true, basis: statement}`; commits its decision; `record_resolution(c5, …)` → `ok {recorded: r}`;
   `call(5)` again → `ok {resolved: happened}`.
4. **Stopped:** the caller gives its end back with `c5` unsettled. The end stays open at the Tool. The operator
   resolves `c5` in the ledger. At `adopt_next` the Wait spawned by `WAKE` sends `woke`; `SERVE` selects
   `ADOPT`, which makes the entry `DONE`; upkeep closes the channel.
5. **Recovered:** Worker lost after the reservation of `c6`. Next activation: `SERVE` finds the `INTENT` → `RECOVER`
   → `reply(6, uncertain{c6})` → `SERVE`. The caller asks `resolver {calls: [c6], rights: [check, settle]}` →
   `ok {ep}`, and passes `ep` up in its own `ok`.

## II.9 Changes from d0172a4

1. **`SERVE` serves; the choice of the next state is one pure selector; upkeep has three jobs.** `ToolService.serve`
   keeps guard (a) and the per-call loop, and calls `select` after its batch. New `ToolService.select` (own state,
   then `ADOPT`, then `WAKE`). `after_serving` is renamed `select_own` in every service. `upkeep` loses `keep_what_came`, which
   `serve`, `recovering` and each service's answering states call first. Regression tests
   (`tests/test_tool_reference.py`): `test_serve_calls_the_selector_only_after_its_batch`;
   `test_upkeep_never_commits_what_was_read_and_never_starts_a_request` (a check over every commit of the suite:
   `next_key` unchanged across upkeep); `test_keep_what_came_precedes_the_first_answer_of_each_answering_state`.
2. **No rest with a hint for a timed duty.** Remove `ToolService.rest_timed`, `dues`, `clock_ms`, the `tick_ms`
   field, `LEDGER_AGAIN_MS` and the module `std/src/entelia_std/timed.py`. `ToolService.check` drops `tick_ms`.
   Regression: `test_a_quiet_tool_releases_with_no_hint` (no `RetryLater` raised by any shared state, in every
   trace of the suite).
3. **Adoption and every timed duty through Waits (Pattern B).** New `ToolService.woke` (H16), `ToolService.waking`
   (`WAKE`), the hook `due_times` and the selector's `WAKE` branch (`wait_plan`, `timing.md` §III.1); fields `adopt_ms`
   (replaces `adopt_wait_ms`), `waits`, `wait_seq`, `max_waits`; `ToolService.adopting` sets `adopt_next` only;
   `described` adds `timed.adopt_ms`; the ending path gives back live Waits. Format bump for every `ToolService` type.
   Regression tests: `test_adoption_is_woken_by_a_wait_with_no_other_traffic`;
   `test_wake_keeps_at_most_two_waits_and_cancels_the_latest_for_an_earlier_due`;
   `test_a_stale_woke_is_digested_and_dropped`; `test_wake_gives_back_its_waits_when_no_due_is_left`;
   `test_ending_gives_back_every_live_wait`; `tests/test_state_formats.py` updated.
4. **Local calls before invocations.** `ToolService.next_call` takes `LOCAL` calls first. Regression:
   `test_a_check_effect_behind_an_invoke_whose_backend_is_unreachable_is_answered`.
5. **A service's own state may call its own ledger.** `effects.Ledger.reserve` and `run` accept a call identity made
   by the service itself (no calling end), recorded and reported to the operator like any other. Regression:
   `test_an_own_ledger_call_appears_in_the_operator_report`.

**Gaps found in the code** (beyond the changes): none open in the shared code. Every earlier gap of this file (the
deferred notices, `record_resolution` without a check, the fences allowing `not_happened`, the unchecked
`disposition`, the bound for `nonrepeatable` only, `program_error` after a possible effect, the lost `call_id`, no
`reconcile` operation) is closed at d0172a4.

---

## Open questions

Settled 26 to 28 December and written in above: A1 (three facts, `superseded`, fences; `inspected` only while fenced),
A2 (one class; `repeat_safe` and `effect_free` per operation; `superseded` conditions), A3 (fences permanent), A4
(`reconcile` records itself; `unsettled`), A7 (`disallowed`).

For the owner: none open in this file.
