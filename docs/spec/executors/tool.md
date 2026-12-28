# Tool: the shared contract for executors with outside effects

**Status: final design (Phase 0, 28 December), for the owner's review.** It builds on [`README.md`](README.md) (the
shared contract) and follows its §8 and §8a. Part I is the contract; **[v0.1]** marks what this design changes in it.
In Part II every row is **[now]** (the code at `entelia-sel` `d0172a4` does it, function named) or **[change n]** (item
n of §II.9). Formal, the Engine and the SDK are not changed.

"Tool" here is not a class. It is any executor whose operations reach something outside Entelia: a file store, a
model API, an MCP server, a container runtime, a credential store. Part I says what such an executor's answers mean
and how an unknown outcome is settled. Any implementation may meet it. Part II describes **(a)** the shared library in
`entelia_std` (functions for keyed calls, answer correlation, effect-ledger access, end checks, result forms and pure
checks; no state machine), and **(b)** the reference Tool executor `Tool`, built from it, with its own states. Nobody
is required to use that code, and nobody needs Part II to call a Tool. An executor that reuses library functions
still states its own handlers and state functions in its own specification and names the functions it uses (README
§8a).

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
- **The operator** can settle an effect in the ledger, outside Entelia, where the Tool keeps its calls in SEL's
  shared effect ledger (§6, "Where unsettled calls are kept"). The Tool adopts that decision for a call whose calling
  end is gone. This is not an end and grants nothing inside Entelia. A Tool that keeps its calls elsewhere states its
  own operator path, if it has one.
- **[v0.1] A resolver over every call.** An executor's own specification may give its creator, at creation, a resolver
  end whose calls are all its unsettled calls, of any end, now and later (Auth's operator end, `auth.md` §2). It
  carries the resolver rights of this section and nothing else, and it never goes back by itself.

## 4. Operations

### 4.1 The call contract (every Tool, every operation)

**Envelope.** `call {key, req}` through a calling end, `req.op` naming the operation. The answer is
`reply {key, req, out}` on the same channel, with `out` exactly one of `{"ok": result}`, `{"refused": why}`,
`{"uncertain": null | {"call_id": str}}`. `key` is an integer, or a text of 1 to 128 characters. `release {below}`
(a notice, no answer) says which integer keys the caller will not use again on that end.

**[v0.1] Keys (C7).** Integer keys with `release {below}` are recommended. A text key is never released: its recorded
answer stays until the calling end is given back, so a caller uses text keys only as far as that lifetime and the
Tool's record total (§9) allow. There is no other release protocol.

### 4.2 The settlement contract (Tools of class other than `read`)

These operations are served through the calling end that made the call, or through a resolver with the right named.
They invoke nothing outside except `reconcile`. A `read` Tool refuses them (`unknown_op` or `unknown_call`).

| Operation | Request | `ok` result |
|---|---|---|
| `check_effect` (observe; local) | `{op, call_id: str, disposition: "happened" \| "not_happened" \| "superseded", by?: str, evidence?: str (≤ 1024)}`; `by` only, and always, with `superseded` | `{allowed: true, basis: str, fenced: str \| null, at: int, result?: object, kept?: false}` or `{allowed: false, why: str, fenced: str \| null, at: int, resolution?: object}` |
| `record_resolution` (decide) | `{op, call_id: str, resolution: Resolution}`, at most 16 KiB | `{recorded: resolution_id}` |
| `resolver` (delegate) | `{op, calls: [str] (≥ 1, distinct), rights: ["check" \| "settle"] (≥ 1, distinct)}` | `{ep: Ref}`: the asker's own end of a new channel to the Tool, which it holds from this answer |
| `reconcile` (let the Tool find out; asks the backend) | `{op, call_id: str}`; offered only where `describe` says `reconcile: true` | `{disposition: "happened" \| "not_happened" \| "unknown"}` |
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
- **[v0.1]** `sizes: {request_bytes: int, result_bytes: int}` (C8): `request_bytes`, the size (the request as encoded
  in a message) up to which no request is refused `too_large`; `result_bytes`, the largest `ok` result it answers (a
  larger one is cut or refused as its specification says). Both are fixed limits of one message, set when the
  executor is made; running out of room at run time is another fact (§5, `no_room`; §9).
- `ops[op].revision`: a string, a digest of what the operation takes and does (its input schema and the Tool's class).
  It changes exactly when that changes. An approval binds to it (README §6). An executor whose operations come from
  elsewhere gives the revision per tool where it lists them (MCP: each listed tool's `digest`, `mcp.md` §4.1).
- **[v0.1]** `timed`: exactly the timed settings the executor commits, in milliseconds or `null` (off) (README §8b):
  `adopt_ms` where it adopts orphans (§II.10), and its own timed duties' settings; `{}` for a Tool with none. A
  backend deadline such as `effect_deadline_ms` is no timed setting (nothing waits for it): it is stated in `effects`.
- **What may differ by backend:** the class (an executor may be stricter than its type, never weaker than its backend
  needs), the deadline, the key memory, whether `reconcile` and each fence exist.

## 5. Results

**Refusals any Tool may give, whatever the operation** (nothing changed outside):

| `why` | When |
|---|---|
| `unknown_op` | `req.op` is not one of its operations |
| `too_large` | the request and the room for its answer exceed what one message may hold: a fixed limit, published as `describe.sizes` (§4.3) |
| `no_room` | **[v0.1]** the Tool's record is at its total (§9): capacity run out at run time, not the message's size. The same request may be taken later. A Tool may instead leave the call unread until there is room (README §7); it states which |
| `released` | the key is below what the caller released on this end |
| `conflict` | the same end and key were used with another request |
| `unresolved_effects` | this end has 64 unsettled calls (§9); only for a new call that may have an effect |
| `bad_request` | the request does not match the operation's typed schema |

Every executor's specification adds its own reasons per operation.

**`check_effect`.**
- **[v0.1] It observes; it never acts (C3).** It reports the evidence the Tool already keeps about the call and whether
  the asked closing is allowed now. It never asks the backend, never reconciles and never records a decision; that is
  `reconcile` and `record_resolution`. So `reconciled` and `contradicted` come only from backend evidence about this
  call the Tool already keeps (a Tool whose `reconcile` records its finding answers `already_resolved` instead).
- `fenced` names the fence that holds (§6), or `null`.
- **[v0.1] `result` only if kept (C4).** For `happened` with basis `statement`, `result` is the outside result the Tool
  actually received for this call and kept (`retain_results`), cut to 8 KiB. Where it received none (the usual case
  for an `uncertain` call) or kept none, the answer carries `kept: false` and no `result`. A Tool never makes up a
  result, and never later answers a success it did not receive: a settled call asked again under its key is
  `ok {resolved: …}` (below), never a result.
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
  first decision is final); `disallowed {cause}` (`cause`: the `why` `check_effect` would give) when `check_effect` would not allow the same disposition now (not
  `not_allowed`, which README §6 keeps for a policy).
- After it, the call itself, asked again under its key, is answered `ok {resolved: "happened"}`,
  `refused(resolved {disposition: "not_happened"})` (`{"why": "resolved", "disposition": "not_happened"}`) or `ok {resolved: "superseded", by}`. The call is no longer unsettled and no
  longer counts against the bound. The decision is the caller's; the Tool only records it. Making `resolution_id`
  from the caller's own request identity makes every retry the same.

**`resolver`.** Refused: `bad_request`; `unknown_call` (a call that is not unsettled and of this end, or not in the
asking resolver); `not_permitted` (more rights than the asking resolver has); `already_given` (the same asker already
has a resolver covering these calls and rights); `too_many_resolvers` (256 live).

**`reconcile`.** The Tool asks its backend about this call, and settles it only on decisive evidence about this
call's effect (§6, "Three facts"): then it records the resolution itself, with basis `reconciled` and `by` the Tool,
together with the answer. Anything less (the backend cannot be read, or its answer does not decide this call) is
`unknown`, never a guess, and records nothing. Refused:
`unknown_call`, `not_permitted` (needs `settle`), `unsupported` (the backend cannot tell), `already_resolved` (with the `resolution`; the call is
no longer unsettled).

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
| no answer yet | Wait. A Tool never answers because of a timeout of the caller. **[v0.1]** A caller's deadline ends its wait, not the call: the call may still complete, and its late answer is digested as README §8c says, against what the caller recorded when it sent the call (the end, the request, the revision and the authority it was sent under), never against what the caller holds now |

## 6. Effects

**The effect class.** A Tool has one class, the most demanding any of its operations needs (Formal SEL4). It says
what a call may do if it is sent again, and so what the Tool does after losing its Worker:

| Class | A repeat of the outside call… | After a lost Worker | `uncertain` from it means |
|---|---|---|---|
| `read` | has no outside effect (it may cost again, and may answer otherwise) | the call is made again | never answered; a read that cannot be done is `refused(unavailable)` |
| `idempotent` | leaves the same effect as once | made again | the attempts failed in an unknown way. Whether a new call is safe is the operation's `repeat_safe` (§4.3), not the class |
| `deduplicated` | is made once by the backend, while it remembers the call's key | made again with the same key while the backend remembers it; then `uncertain` | the backend's memory of the key has passed, or the attempts failed in an unknown way |
| `nonrepeatable` | may do it twice | never made again: `uncertain` | the call may have run once, or not at all. It never runs again by itself |

**[v0.1] Effect-free operations of a `nonrepeatable` Tool (C2).** They go through an intent like every call of the
Tool, so after a lost Worker they too may be answered `uncertain {call_id}`. Such a call is settled `not_happened`
by basis `no_effect`. It does not count toward the 64-call bound (§9); it counts toward the record total.

A caller does not need to know the class to use a Tool correctly. It only must handle the three answers as §5 says.
There is no per-operation class. An executor may publish per-operation `repeat_safe` and `effect_free` (§4.3); they
never change its class (README §4).

**Guarantees.**
- **No `refused` hides an effect** (README §2, rule 3).
- **`uncertain` is said only of a call whose intent was recorded first** (Formal; README §4). The Tool never turns it
  into `refused`, and never makes the call again by itself.
- **Not promised:** exactly once; the same result from a repeated `read`; rollback (restoring Entelia state never
  undoes an outside effect).

**[v0.1] Where unsettled calls are kept (decision of 28 December).** A Tool may keep its unsettled calls in SEL's
shared effect ledger (Part II), in its own committed state, or in an outside store of its own. Whichever it uses:
- it keeps every unsettled call until it is settled, and answers settlement for it (`check_effect`,
  `record_resolution`, `resolver`, `unsettled`, and `reconcile` where offered) all that time;
- it never ends with an unsettled call dropped. A Tool that keeps them itself does not end while one is unsettled: it
  rests, with no hint, holding no Worker, and serves settlement; it does not hold its right waiting. A Tool using the
  shared ledger may end with calls unsettled there: they stay in the ledger for the operator (§3);
- it never claims to recover an outside effect across an Engine restore that removed its record of the call. Recovering
  calls after such a restore is an ability of the shared ledger only (it lives outside the Engine's store and is not
  restored with it); it is not the ordinary recovery after a lost Worker (§II.3.1), which every Tool has.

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
- **Ending words (README §6):** this contract adds none, and **[v0.1] (C6)** it gives no generic management end and no
  generic right to end or stop a Tool. Each executor's own specification states who may stop it (which end, if any),
  what a plain duplicate of a calling end carries, and which of `stop`, `Stop`, `close`, `dispose` it accepts. A notice
  a Tool does not accept is read and has no effect; it never blocks its channel.
- **[v0.1] The `Stop` notice**, where accepted, is `{"p": "stop"}` on the end the executor's specification names. From
  it, a new call is `refused(ending)`; calls already read are answered; settlement operations stay served while any
  call is unsettled; then the Tool gives every end back and ends, under §6's "Where unsettled calls are kept" (kept
  by the Tool itself: not before every call is settled; in the shared ledger: they stay there).
- **An unsettled call is never forgotten.** Releasing its key does not drop it; the caller giving its end back does
  not drop it. It ends only by a resolution: through the calling end, a resolver, `reconcile`, or the operator.
- **Lifetime and clean-up.** A recorded answer leaves when its key is released or its calling end is given back. A
  resolver goes back once its calls are settled (§2). A settled ledger row is removed by the operator's `prune`, only
  once no history or backup could execute it again. An unsettled call, a call read and not yet answered, and an owed
  answer never leave by clean-up.

## 9. Limits

- **64 unsettled calls per calling end.** At the bound, every new call through that end that may have an effect is
  `refused(unresolved_effects)`. Settlement operations and `unsettled` are still served. Other ends are not affected.
  The bound counts for every class but `read`, and **[v0.1] (C2)** only calls that may have an effect: an unsettled
  effect-free call does not count.
- **[v0.1] A record total.** Everything the Tool keeps of its calls together (recorded answers, text keys' included,
  and unsettled calls of every kind) is bounded by a total the Tool states (its largest state, README §7). At it, a new
  call waits unread until there is room, or is `refused(no_room)` (§5), as the Tool states; nothing kept is dropped to
  make room.
- **256 live resolvers per Tool.**
- **Sizes:** a `Resolution` at most 16 KiB; `evidence` and `note` at most 1024 characters; a kept `result` cut to
  8 KiB; `unsettled` at most 64 per answer; a request and a result as `describe.sizes` says (§4.3).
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

# Part II: the shared library, and the reference Tool executor

Part II has two halves. **§II.1–§II.3: the library.** Functions and records in `std/src/entelia_std/*.py` that any
executor with outside effects may call: keyed calls, answer correlation, effect-ledger access, end checks, result
forms, pure checks. The library has **no control state**: no `@state`, no `step` field, no selector, no rest, no retry
loop, no ending. **§II.4–§II.12: the reference Tool executor** (`Tool`), one small executor built from the library,
with its own states. Model, MCP, Workspace, Auth and Sandbox do **not** inherit `Tool`'s states: each owns its state
functions, their order, its retries, its ending and its backend calls, and its own specification names the library
functions it uses (README §8a, "Shared code").

## II.1 What the library is, and what it never does

- **Functions over a state record.** `ToolService` (`tool.py`) on `Recorded` (`record.py`) on `Service` (`keyed.py`)
  is a class only so that its functions share the subclass's declarations (`OPS`, `LOCAL`, the class, the backend
  hooks of §II.3.2). **[change 1]** It carries no `@state` and no `control_field`; each executor declares its own.
- **Its records** (`ServiceState`, `RecordState`, `ToolState`, §II.2.7) are data the functions read and write. An
  executor holds them in its own state and adds its own `step`.
- **It never** enters a control state, chooses the next one, rests, raises `RetryLater`, spawns, or calls another
  executor. It sends, transfers or closes only where a row below says so (owed replies, a resolver end with its `ok`,
  settled resolvers, returned channels), always called by name from a state function.
- **Commits.** Three functions commit, each visible where it is called: `keep_what_came` (what was read, when it might
  not fit with the first answer), `send_answers` (between batches of replies, for size only), and `serve_call` (a
  call's intent, before its outside invocation: Formal SEL4 T2). Every other commit is the calling state's.
- **Handlers.** `Service` and `Recorded` register the envelope handlers (§II.2.1). They change state only (README §8a
  rule 2). An executor uses them as they are and adds its own checks in its `asked`.

## II.2 The library, function by function

Every row is **[now]** (the function exists at `d0172a4` and does this) or **[change n]** (§II.12).

### II.2.1 Keyed calls (the envelope: §4.1, the envelope refusals of §5, the repeat rule of §7)

Handlers, taken in every control state of an executor that uses them:

| Row | Message | Checks | State change | Function (module) |
|---|---|---|---|---|
| H1 [now] | `call`, not a well-formed call | form | `strays += 1` | `Service.on_call` (`keyed.py`) |
| H2 [now] | `call` on an end whose dual it holds | its own unread call? | that call settled `refused(returned)` | `Service.on_call` → `settled` |
| H3 [now] | `call` whose request and answer room exceed `min(message, LIMIT·2/3)` | size (`room`) | answer later `refused(too_large)` | `Service.on_call` |
| H4 [now] | `call`, `op ∉ OPS` | op | answer later `refused(unknown_op)` | `Service.on_call` |
| H5 [now] | `call` | `full` (32 waiting, or the state bound); the same `(via, key)` in `work`; its record still `INTENT`; an earlier key unread | none: **defer**, taken when room is made, the first copy left `work` or got its answer, the earlier key was read | `Service.on_call`, `Recorded.full`, `Recorded.undecided`, `Service.out_of_turn` |
| H6 [now] | `call` through a resolver end | `beyond` (§II.2.4) | answer later `refused(not_permitted \| unknown_call)` | `ToolService.asked` (`tool.py`) |
| H7 [now] | `call`, integer key below `low[via]` | key | answer later `refused(released)` | `Recorded.asked` (`record.py`) |
| H8 [now] | `call`, every check passed | — | `work += Job {via, key, req}` | `Recorded.asked` |
| H9 [now] | `release`, malformed | form | `strays += 1` | `Recorded.on_release` |
| H10 [now] | `release {below}`, a `Job` of this end below it still waiting | — | none: **defer** until those are served | `Recorded.on_release` |
| H11 [now] | `release {below}` | — | `low[via] = max(below, low[via])`; told records below dropped | `Recorded.on_release` → `drop_released` |
| H14 [now] | a well-formed notice no row names | — | `strays += 1` | `Service.on_other` |
| H15 [now] | uninterpretable bytes | — | `strays += 1` | `Service.on_other` |
| H16 [change 3] | `woke {id}` | a `WaitRec` in `waits` with this end and `id` | that `WaitRec` removed; nothing marked done (the owning state re-checks its due, `timing.md` rule B4); no match: `strays += 1` | `ToolService.woke` |

An executor adds its own checks by overriding `asked` and calling the library's `asked` last. It adds rows only for
messages these rows do not name (`Stop`, `close`).

Functions a state calls:

| Function | What it does | Sends / outside | Mark |
|---|---|---|---|
| `Recorded.keep_what_came(ctx)` | commits what was read when it might not fit with the first answer; the first step of every state that answers calls | commits | [now] |
| `Recorded.repeated(ctx, job)` | a recorded `(via, key)`: replies the recorded answer, or `refused(conflict)` for another request | the reply | [now] |
| `Recorded.entry(s, job)`, `untold(s, k)` | the record of a call; whether its answer is still owed | pure | [now] |
| `ToolService.settle(ctx, k, out)` → `Recorded.settle` | records the answer as the answer sent (`DONE`, or `UNCERTAIN` with its `call_id`), fitted to its room (`bounds.fit`) | the reply | [now] |
| `Recorded.drop_released(s)` | drops told `DONE` records below `low` | — | [now] |
| `Service.reply(ctx, job, out)`, `answer_later(ctx, job, out)` | sends one reply on the call's end if it is still there; records an answer decided by a handler | the reply; — | [now] |
| `Service.send_answers(ctx)` | sends owed answers, committing between batches only for size | replies | [now] |
| `Service.close_returned(ctx)`, `closed(s, ends)` | closes channels given back with nothing unread and not in `needs`, and drops their records (a record that is not `DONE` stays; `ToolService.closed` drops their resolvers) | `close` | [now] |
| `Service.needs(s)` (and `Recorded`, `ToolService` overrides) | the ends that must stay open: a waiting job's end, an `INTENT`, an untold or `UNCERTAIN` record | pure | [now] |
| `ToolService.upkeep(ctx)` | README §8a's five jobs and no others: `send_answers`, `release_keys`, `end_resolvers`, `close_returned`, `drop_released`. It never starts a request and never reads a backend or the ledger | replies, transfers, closes | [now]; loses `keep_what_came` [change 1] |
| `ToolService.next_call(s)` | which job of `work` to take: `LOCAL` calls first, then the oldest; a `READS` call passes older ones only while the ledger is unusable. An executor may narrow it | pure (reads the ledger's usability) | [now]; local first [change 4] |
| `ToolService.serve_call(ctx, job)` | serves **one** call by its class path (§II.3.1): repeat, bound, intent, invocation, answer. The calling state commits the result | the backend (`invoke`), the ledger; commits the intent | [now] |
| `ToolService.lost_intents(s)` | the `INTENT` records a lost activation left | pure | [now] |
| `ToolService.recover(ctx, k)` | closes one lost intent: the ledger row unsettled (or `never_started` with no reservation), the answer `uncertain {call_id}`; a local operation is done now | the ledger; the reply | [now] |

### II.2.2 Answer correlation (an executor's own calls to others)

| Function | What it does | Sends / outside | Mark |
|---|---|---|---|
| `Service.call(ctx, to, req, purpose, about)` | sends `call {key, req}` under the next own key and records `Pending {to, req, purpose, about}` | the call | [now] |
| `Service.on_reply` → `settled` (H12, H13) | a `reply` matching `calls[key]` by end and request: popped, the key marked answered (`links`), the executor's `answered(ctx, key, call, out)` called; anything else `strays += 1` | — | [now] |
| `answered(ctx, key, call, out)` | the executor's own handler of its replies (a hook) | — | [now] |
| `Service.release_keys(ctx)` | `release {below}` to a callee for keys whose answers were taken | the release | [now] |

An answer is interpreted against its `Pending` record, written when the call was sent (the end, the request, the
purpose, what it is about), never against what the executor holds now (README §8c) [now].

### II.2.3 Effect-ledger access (§4.2, §6; `effects.py`)

| Function | What it does | Outside | Mark |
|---|---|---|---|
| `effects.ledger(cfg)`, `effects.reported()` | the Worker's ledger; a context that reports an unusable ledger in the Worker's health and raises `Unusable` (`NotHere`) | the ledger file | [now] |
| `effects.identity(...)`, `effects.Call(tool, s, job, class, commit)` | the call's identity (`ns`, tool, end, key, op, target, the request as identified), `call_id = sha256(JCS(identity))`; a handle on its row | pure | [now] |
| `Call.unfenced`, `reserve`, `run`, `told`, `unsettled` | the row's life: not fenced; reserved in one durable transaction before the invocation; run and its outcome written; told; unsettled after a lost Worker | the ledger | [now] |
| `Ledger.usable`, `row`, `resolve`, `rows` | binding and freshness (`ledger_id`, `ledger_seq`); one row; the first resolution kept, in one transaction; rows for the operator | the ledger | [now] |
| `ToolService.ledger_call(s, k)`, `reserve(s, call)` | the `Call` of a record; the reservation, with `ledger_seq` and `ledger_id` | the ledger | [now] |
| `ToolService.invoke_once(ctx, k)` | a `nonrepeatable` invocation: reserve, `activation_live`, run once; `NotSent` → `refused(unavailable)`, `Rejected` → `refused(kind)`, anything else → `uncertain` | the backend, the ledger | [now] |
| `ToolService.invoke_again(ctx, k)` | a repeatable class: reserve (not for `read` or `READS`), run, up to `runtime.FAILURES` tries in this activation; `NotSent` → `Transient` | the backend, the ledger | [now] |
| `effects.serve(tool, s, job)` | `check_effect`, `record_resolution`, `reconcile`, `unsettled` against the ledger, with the `gone` hook, and the `reconcile` hook for `reconcile` only; any ledger write comes before the calling state's commit | the ledger; the `reconcile` hook | [now]; `check_effect` asks no hook but `gone`/`outdated` [change 9] |
| `ToolService.act_local(ctx, job)` | a local operation: `describe`, the settlement operations (`effects.serve`, `make_resolver`, `list_unsettled`), else the executor's `local` | the ledger for settlement | [now] |
| `ToolService.adopt(s, call_id, resolution)`, `resolved(k, resolution)` | a ledger resolution taken into state: the record `DONE` with its resolved answer, the `call_id` out of every resolver | — | [now] |
| `ToolService.orphans(ctx)` | `UNCERTAIN` records whose calling end and every resolver of them are gone | pure | [now] |
| `ToolService.adopt_found(s)` | reads the ledger row of each orphan and adopts each resolved one | the ledger (read) | [change 1]: the body of today's `adopting` |
| `ToolService.adopt_due(ctx)` | orphans exist, `adopt_ms` is set, `now ≥ adopt_next` | pure | [change 3] |
| `effects.Ledger.reserve`, `run` with an own identity | a call an executor makes for its own effect (Sandbox `release`), under a `call_id` no caller made, reported like any other | the ledger | [change 5] |

### II.2.4 End checks

| Function | What it does | Mark |
|---|---|---|
| `ToolService.beyond(r, req)` | why a resolver's holder may not ask this: an operation outside its `rights` (`not_permitted`), a call it does not name (`unknown_call`) | [now]; over every call [change 6] |
| `ToolService.make_resolver(ctx, job)` | checks `calls` and `rights` (within the asker's; `already_given`; 256 live), duplicates the asking end, records `Resolver {of, by, calls, rights}`; its `ok {ep}` goes in the calling state's commit | [now]; [change 6] |
| `ToolService.end_resolvers(ctx)` | gives back a resolver whose calls are all settled, over itself (upkeep job 3) | [now]; [change 6] |
| `ToolService.affects(s, job)`, `over_bound(s, job)`, `tool.unresolved(s, via, counts)` | whether a call may have an effect; whether its end is at 64 unsettled calls that may have an effect | [now]; an unsettled effect-free call not counted [change 8] |
| `Service.there(ctx, e)` | whether an end is still in the view | [now] |

### II.2.5 Result forms

| Function | What it does | Mark |
|---|---|---|
| `protocol.ok`, `refused`, `uncertain`, `uncertain_call`, `outcome`, `is_answer`, `ok_end` | the three answers and their reading | [now] |
| `bounds.fit(out, limit, ran)`, `Service.bounded`, `effects.bounded` | an answer cut to its room: `refused(result_too_large)` when nothing ran, `ok {truncated, bytes}` when it ran | [now] |
| `ToolService.described(s)`, `revision(s, op)`, `fences(s)` | `describe.effects`, `ops[op].revision`, the fences it can establish (§4.3) | [now]; `timed.adopt_ms` [change 3]; `sizes` [change 10] |
| `ToolService.sizes()` | `describe.sizes` (§4.3): `request_bytes = min(message, LIMIT·2/3) − max over OPS of room`, so no request up to it is `too_large` (H3); `result_bytes = max over OPS of answer_room` | [change 10] |
| `ToolService.list_unsettled(s, of, r, req)`, `tool.is_page(req)` | an `unsettled` page (§5), oldest first, with `next`; a well-formed page request | [now]; [change 6] |

### II.2.6 Pure checks (§5, §6; `effects.py`, `tool.py`)

| Function | What it decides | Mark |
|---|---|---|
| `effects.check(tool, s, row, disposition, evidence, by)` | `check_effect`: allowed with which `basis`, or `why` not, from what the ledger and the state keep; it calls no `reconcile` hook (§5); `result` only from a kept body that is not itself `uncertain`, else `kept: false` | [now]; [change 9] |
| `effects.fence(tool, s, row)`, `passed_deadline`, `workers_done` | which permanent fence holds | [now] |
| `effects.superseding(tool, s, row, by)` | every condition of "Closings" (§6) | [now] |
| `effects.checkable(req)`, `is_resolution`, `uncertain(row)`, `repeatable(row, now)` | the form of settlement requests; whether a row is unsettled; whether a `deduplicated` call may still be made again | [now] |
| `tool.stricter(*classes)` | the stricter class | [now] |

Timing helpers (`Deadline`, `expired`, `wait_plan`, `WaitRec`) are `timing.md`'s (§III.1), not this library's.

### II.2.7 Records

**Format.** Each executor sets its own `format`. **[change 1, 3]** `ToolState` changes, so every type that holds it
bumps its format by one (each specification says so). No state of the old format is read; no converter.

`ServiceState` (`keyed.py`) [now]: `format`; `next_key` (own calls, only grows); `calls: dict[int, Pending]` (own calls
not answered); `links: dict[Endpoint, Link {low, next, owed}]` (per callee end); `answers: list[Answer]` (decided by a
handler, not sent; with `work`, < 32 before a new call is read); `strays` (a counter).

`RecordState` (`record.py`) [now]: `work: list[Job]` (read, not served); `record: list[Kept]` (one per `(via, key)`
served and kept, within `bounds.state()`); `low: dict[Endpoint, int]` (released keys, only grows). **`Kept`**: `job`;
`st` (`INTENT` → `UNCERTAIN` → `DONE`, or `INTENT` → `DONE`); `out` (the answer sent); `call_id`; `made` (`[right,
commit]` of its intent); `given` (what `prepare` put aside); **[change 7]** `target` and `req_digest`: the identity's
target (the `target` hook's: identifiers, never a secret) and `sha256` of the request as identified, set with `call_id` by
`Kept.named(call)` wherever a call is first named, so committed with the intent.

`ToolState` (`tool.py`):

| Field | Type, initial | Fact | Invariant | Mark |
|---|---|---|---|---|
| `resolvers` | `dict[Endpoint, Resolver {of, by, calls, rights}]`, `{}` | resolver ends, by the executor's own end | ≤ 256; `calls` ⊆ unsettled `call_id`s of `of`, or `null` for one over every call; rights never wider than the asker's | [now]; `null` [change 6] |
| `ledger_id`, `ledger_seq` | `str` `""`; `int` 0 | the ledger it is bound to; the highest reservation committed | set once; only grows | [now] |
| `adopt_ms` | `int \| null`, 60 000 | the adoption setting (README §8b); `null`: off | constant; > 0 when set | [change 3]: replaces `adopt_wait_ms` |
| `adopt_next` | `int`, 0 | the earliest Worker-clock time the ledger is read again for orphans | — | [now] |
| `waits`, `wait_seq`, `last_spawn_ms` | `list[WaitRec]` `[]`; `int` 0; `int` 0 | the tracked Waits the executor spawned (`WaitRec.id` names the duty); the last id; the time of the last spawn (`timing.md` rule B3) | `len(waits) ≤ max_waits` | [change 3] |
| `max_waits` | `int`, 2 | the bound of tracked Waits (rule B5) | constant, ≥ 1 | [change 3] |
| `step`, `tick_ms`, `adopt_wait_ms` | removed: `step` is each executor's own | — | — | [change 1, 3] |

**Invariants** [now]: `st is DONE` ⇔ `out` is not `uncertain`, and `out` is the answer sent; a record that is not `DONE`
is never removed by a release or a closed channel; `count(st is not DONE and via = e) ≤ 64` for new effects through
`e`; an `INTENT` exists only between its intent commit and its result commit in one activation, or until a later
activation recovers it.

**Waits of several duties.** An executor with several timed duties keeps one `waits` list. The state that owns a duty
plans the Waits for that duty's due (`timing.wait_plan` over its own due and the `WaitRec`s whose `id` names its
duty); all of them count against `max_waits`. A state never spawns or gives back a Wait of another duty, except an
ending state, which gives back every one (rule B7).

## II.3 What `serve_call` does, and the hooks it calls

### II.3.1 The steps of one call

`ToolService.serve_call(ctx, job)` [now], in order:
1. `repeated` → the recorded answer, or `refused(conflict)`. Ends.
2. **`nonrepeatable`** (`serve_once`): for an invocation, `unfit` → the 64 bound (`over_bound`) → `reachable` →
   `activation_live` → `commits_left(2)` → the ledger identity (`ledger_call`, `unfenced`). Then append `Kept`
   (`INTENT`, `call_id`, `target`, `req_digest` [change 7], `given = prepare`), **commit** the intent, `invoke_once` or `act_local`, `settle`. The calling
   state's next commit holds the result and the reply. Formal SEL4: the result of a `nonrepeatable` call is committed
   only over its intent committed before (T2), and `uncertain` is answered only for such an intent (T3).
3. **`read`, `idempotent`, `deduplicated`**: the bound; append `Kept`; `act_local`, or `invoke_again`. If the outcome is
   `uncertain`, or the ledger says "never again": **commit** the intent first, then `settle`. Else `settle`.
4. **Settlement operations** (`act_local` → `effects.serve`): local, never reserved; the ledger must be usable, else
   `NotHere` and nothing committed. `check_effect` and `unsettled` only read. `record_resolution` tests the same
   disposition first (`refused(disallowed {cause})`), then `resolve` in the ledger, then `adopt`. `reconcile`: a
   resolution already in the ledger answers; else the `reconcile` hook once; a definite answer is written with
   `{resolution_id: "reconcile:" + call_id, by: <this Tool>, basis: "reconciled"}` and adopted; `unknown` writes
   nothing. `resolver`: `make_resolver`. Any ledger write comes before the calling state's commit.

**Interpreted against what was recorded.** The class a call is served under and its identity (end, key, the request
as identified, target, and so the principal and scope a credential reference stands for) are fixed in its record and
its ledger row at its first serving. A late or recovered outcome is recorded under them, never under the executor's
current values (README §8c) [now: `Kept`, `effects.identity`].

**Recovery, Worker lost** [now]:

| Lost after | State found | Next activation | Outside |
|---|---|---|---|
| a handler's read, before any commit | message unread again | read again | nothing |
| the intent commit (`nonrepeatable`), before the reservation | `INTENT` | `recover`: row `never_started`, `uncertain`; `check_effect(not_happened)` allowed by `never_started` | nothing sent |
| the reservation, during or after the call | `INTENT` | `recover`: row unsettled, `uncertain`; never invoked again | may have happened |
| the result commit | `DONE`, reply sent | nothing | as answered |
| before the result commit, `read`/`idempotent`/`deduplicated` | call in `work` (or unread) | made again; `deduplicated` only within `dedup_ttl_ms`, then intent and `uncertain` | harmless by class |
| `record_resolution`'s ledger write, before the commit | ledger resolved; record `UNCERTAIN` | served again: the same `resolution_id` is `ok {recorded}`; an orphan meanwhile is adopted | nothing |
| `reconcile`'s hook, before its ledger write | record `UNCERTAIN` | served again: the hook gives the same definite answer (§II.3.2) | only what the hook does, once per `call_id` |
| `reconcile`'s ledger write, before the commit | ledger resolved | answered from the ledger, the hook not asked | nothing |

**The window that remains** [now, documented]: between the Engine revoking the activation's right and the first byte
of the call, `activation_live` narrows but does not close the window. Only the other system could refuse a late call.

### II.3.2 Hooks a subclass gives (`tool.py`) [now]

| Hook | Meaning |
|---|---|
| `effect` / `class_of(s)` | the class of the type, or of the executor, fixed in its state |
| `invoke(s, job) -> answer` | the outside operation: returns `ok`, `refused` or `uncertain`, or raises `NotSent`, `Rejected(kind)`, `Unknown` (any other exception counts as `Unknown`, README §3) |
| `reachable(s, job)` | raises `NotHere` if this Worker cannot reach the backend: nothing recorded |
| `unfit(s, job)` | a refusal decided before any intent |
| `prepare(s, job)` | what goes into the intent's commit besides the request |
| `local(ctx, job)` | a `LOCAL` operation of its own: state changes only |
| `target`, `identified`, `shown` | the identity's target (never a secret); the request as identified (credential references left out); what the ledger shows |
| `client_wait_ms`, `effect_deadline_ms`, `dedup_ttl_ms`, `retain_results` | declared limits; `None` means no guarantee |
| `reconcile(s, call_id, row)` | `happened` / `not_happened` / `unknown`, if the backend can tell; repeatable per `call_id` (the same definite answer; any backend write under `call_id`, the same when repeated) |
| `gone(s, row)`, `outdated(s, row)` | every local process of the call proven ended; its version condition no longer holds at a backend whose versions never recur |
| `achieved(s, wanted, req, result)` | a later call's recorded result shows the effect of a `SUPERSEDABLE` operation achieved |
| `op_schema(op)` | the input schema, for `revision` |

**What a backend never decides:** the control state, any message to another executor, any widening of an end's
authority, the answer to a call already recorded, or when Entelia commits.

**The effect ledger** (`effects.py`, `docs/spec/programs.md` §5.1): a SQLite file per Tool pool, outside the Engine's
store, never restored with it. A call of class other than `read` is reserved in one durable transaction before it
starts. A ledger that is missing, foreign, damaged, stale or fenced raises `Unusable`: nothing invoked, nothing
answered.

---

## II.4 The reference Tool executor: what it provides

`Tool` (`tool.py`) **[change 2]** is `ToolService` with three states of its own. A subclass with `OPS` and `invoke` is a
working Tool, usable by any caller with an end: `examples/acme-pdf` (`Pdf`) and the test Tools of
`tests/test_tool_reference.py` are built on it. It has no lifecycle beyond the protocol (§8) and no timed duty but
adoption.

**Required:** no executor by call. It spawns `std.wait` (`timing.md` Pattern B) for adoption only. Outside Entelia: the
effect ledger for every class but `read`, and the subclass's backend through the hooks of §II.3.2.

## II.5 Message inventory

| Message | Direction, end | Keyed | Answer forms |
|---|---|---|---|
| `call {key, req}`, op in `OPS` | in, calling or resolver end | yes | `reply` with `ok`, `refused(why)`, `uncertain {call_id}` (§5) |
| `call` malformed, too large, unknown op, released key, while full, a repeat | in, any end | yes | H1–H8 |
| `release {below}` | in, calling end | no | none |
| `woke {id}` | in, from a Wait it spawned | no | none (H16) |
| `reply`, other notices (`withdraw`, `Stop`, …), bytes | in, any end | — | none (counted) |
| `reply {key, req, out}` | out, on the end of the call | — | — |
| a resolver end | out, with the `ok` of `resolver`; given back over itself once settled | — | — |
| `close` of a channel given back | out | — | — |
| spawn of a `std.wait {until_ms, id}`; its end given back to cancel it | out, by `ADOPT` **[change 3]** | — | `woke {id}` once, unless cancelled |

## II.6 Handlers

H1–H11 and H14–H16 of §II.2.1, as they are. `Tool` adds none. It makes no calls of its own, so H12–H13 only count
strays.

## II.7 Private state

`ToolState` (§II.2.7) plus `step: SERVE | RECOVER | ADOPT`, initial `SERVE` **[change 2]**. A subclass sets the
format. Invariant: `step = RECOVER` only while an `INTENT` exists.

## II.8 State functions

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery, Worker lost before / after each commit | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 2] | serve each call in `work`, one commit per call | creation; entered by the other states; a message | the backend through `serve_call`; the ledger | `keep_what_came`; per call one, or two (intent, then result and reply) | `RECOVER` (guard a); what `Tool.select` names; else rest, no hint | §II.3.1 | `Tool.serving` → `upkeep`, `keep_what_came`, `next_call`, `serve_call` |
| `RECOVER` [change 2] | answer `uncertain` once for each intent a lost activation left | an `INTENT` at `SERVE`'s start | the ledger: the row unsettled, or `never_started` | one per intent, with its reply; the last holds `enter(SERVE)` | `SERVE` | before a commit: still `INTENT`, the ledger mark is idempotent, the reply goes once with the commit; after: `UNCERTAIN`, reply out | `Tool.recovering` → `lost_intents`, `recover` |
| `ADOPT` [change 2, 3] | adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look | `Tool.select`: `adopt_due`, or `wait_plan` for the adoption due asks for a spawn or a give-back | the ledger (`row`, no write) when due; spawn of a `std.wait`, or the transfer of a Wait's end to give it back | one: adopted records, `adopt_next = now + adopt_ms` when it looked, the Waits and `last_spawn_ms`, `enter(SERVE)` | `SERVE` | before: nothing changed; the ledger read again and the Wait planned again; after: records `DONE`, upkeep closes their channels; the Waits as recorded | `Tool.adopting` → `orphans`, `adopt_due`, `adopt_found`, `timing.wait_plan` |

**`SERVE` in order** (`Tool.serving`): (a) an `INTENT` (`lost_intents`) → enter `RECOVER`, nothing served; (b) upkeep,
then `keep_what_came`; (c) while `next_call` gives a job: remove it from `work`, `serve_call`, **commit**; (d) upkeep,
then `Tool.select`: enter what it names, or rest with no hint. A message wakes it, a Wait's `woke` included.

**`Tool.select(ctx)`** [change 2], a pure lookup: `ADOPT` under its entry condition, else `None`. The adoption due is
`adopt_next` while orphans exist and `adopt_ms` is set, else none.

**`ADOPT` in order** (`Tool.adopting`): upkeep; if `adopt_due`: `adopt_found`, then `adopt_next = now + adopt_ms`; then
`wait_plan` over the adoption due (none once no orphan is left): give back each Wait it names, spawn the one it names,
or move the tracked one it names earlier (`retime`: `earlier {until_ms}` sent, its `WaitRec` changed; `timing.md` rule
B3); one commit with `enter(SERVE)`. An unusable ledger ends the activation with `NotHere` and nothing committed.

## II.9 Ends

- **Obtained:** its own channel's ends from creation; the parent end of each Wait `ADOPT` spawns.
- **Passed:** a resolver end, a duplicate of the asking end, with the `ok` of `resolver` (`make_resolver`) [now].
- **Given back:** a settled resolver over itself (`end_resolvers`) [now]; a channel given back, when nothing is unread
  and `needs` does not name it (`close_returned`) [now], a woken Wait's channel included; a tracked Wait's end, by
  `ADOPT`, once no orphan needs it [change 3].
- **Narrowed:** a resolver is never wider than its asker (`make_resolver`) [now].

## II.10 Lifecycle, timed behaviour, late answers

**Lifetime and clean-up** [now]:

| Item | Leaves when |
|---|---|
| `Kept` `DONE` | its key is released and it was told, or its channel closed (`drop_released`, `closed`) |
| `Kept` `INTENT` / `UNCERTAIN` | only by recovery (→ `UNCERTAIN`) and a resolution (→ `DONE`) |
| `Resolver` | all its calls settled (given back) or its channel closed |
| `low[e]`, `links[e]` | the channel of `e` closed |
| a calling channel | given back, nothing unread, and `needs` no longer names it |
| a ledger row | the operator's `prune`, once settled and no backup can execute it again |

`Tool` has no ending word (§8): it ends with its creator's lifecycle.

**Timed behaviour** [change 3]. One timed setting, `adopt_ms` (default 60 s; `null`: orphans are never adopted, and their
channels stay open until a resolution comes through the protocol). Pattern B (`timing.md` §III.2): `ADOPT` keeps the
Wait for `adopt_next` itself while orphans exist and gives it back when none is left. It re-checks `adopt_due` against
the clock: a `woke` is a wake, never proof.

**Late answers.** A Tool has no deadline on its callers; a caller's deadline is the caller's (README §8c). A backend
answer that comes after the Worker stopped waiting is not seen: the attempt counts as `Unknown`. A `woke` for a Wait
no longer tracked is dropped (H16).

**Trust boundary.** The record, the 64 bound and the fences are kept by the Worker's own code; only the backend's own
refusal of late requests makes `deadline` real.

## II.11 Replaceability

An independent implementation honours Part I only: the envelope and repeat rules (§4.1, §7), the three answers and
their promises (§5, §6), the settlement operations and resolvers where the class is not `read`, `describe.effects`
and `timed`, the limits (§9). It may keep any state, any control states, any ledger, any way of waiting, and use none
of the library. These checks apply to it from outside:
- every class: the backend fails before sending, is rejected, and is lost after sending; the answer is `refused`,
  `refused(kind)`, and `uncertain` (or a retry for `read`), never `refused` after a possible effect;
- repeat with the same key and request; the same key with another request → `conflict`; a released key → `released`;
- 64 unsettled through one end → `unresolved_effects` through it, another end still served, settlement still served;
- `check_effect` for every `basis` and every `why`; `record_resolution` twice with different ids → `already_resolved`;
- a passed deadline or a gone process alone never allows `not_happened`; `inspected` without a fence is
  `may_still_complete`; each condition of `superseded` broken alone gives `not_superseding` (or `may_still_complete`);
- resolvers: no widening, `already_given`, `too_many_resolvers`, return after the last settlement, a duplicated
  resolver where the first decision wins, a duplicate of the calling end that gets `unknown_call`;
- release and closing never drop an unsettled call; a notice the Tool does not accept never blocks giving its end back;
- **[v0.1]** an effect-free call left `uncertain` closes `not_happened` by `no_effect` and does not count toward the
  64; `check_effect(happened)` of a call with no kept result says `kept: false`; `describe.sizes` is there, and a
  request within `request_bytes` is never `too_large`.

The same suite passes against `Tool`, against each resource executor of SEL, and against an independently written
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
4. **Stopped:** the caller gives its end back with `c5` unsettled. The end stays open at the Tool. `SERVE` selects
   `ADOPT`, which spawns a Wait until `adopt_next`. The operator resolves `c5` in the ledger. `woke` → `SERVE` selects
   `ADOPT`, due: the record becomes `DONE`, no orphan is left, so no Wait is planned; upkeep closes the channel.
5. **Recovered:** Worker lost after the reservation of `c6`. Next activation: `SERVE` finds the `INTENT` → `RECOVER`
   → `reply(6, uncertain{c6})` → `SERVE`. The caller asks `resolver {calls: [c6], rights: [check, settle]}` →
   `ok {ep}`, and passes `ep` up in its own `ok`.

## II.12 Changes from d0172a4

1. **A library, not a base with states.** `ToolService`, `Recorded` and `Service` lose every `@state` and
   `control_field`: `ToolService.serve`, `recovering`, `adopting`, `after_serving`, `dues`, `clock_ms`, `rest_timed`
   are removed; the field `ToolState.step` leaves (each executor declares its own); `tick_ms`, `LEDGER_AGAIN_MS` and
   `std/src/entelia_std/timed.py` are removed; `ToolService.check` drops `tick_ms`. `upkeep` loses `keep_what_came`,
   which each answering state calls first. New `ToolService.adopt_found` (the ledger reading of today's `adopting`).
   Regression tests (`tests/test_tool_reference.py`): `test_the_library_declares_no_state` (no `@state` and no
   `control_field` in `keyed`, `record`, `tool.ToolService`);
   `test_upkeep_never_commits_what_was_read_and_never_starts_a_request` (`next_key` unchanged across upkeep, over every
   commit of the suite); `test_a_quiet_tool_releases_with_no_hint` (no `RetryLater` in any trace of the suite).
2. **The reference Tool executor `Tool`.** New class in `tool.py`: `Tool.serving` (`SERVE`), `Tool.recovering`
   (`RECOVER`), `Tool.adopting` (`ADOPT`), `Tool.select`, its `step`. `examples/acme-pdf` `Pdf` and the Tools of
   `tests/test_tool_reference.py` and `tests/test_tool_construction.py` subclass it. Regression: the existing suite
   passes against `Tool`; `test_serve_selects_only_after_its_batch`;
   `test_keep_what_came_precedes_the_first_answer_of_each_answering_state`.
3. **Waits in the library's records; `ADOPT` keeps its own.** `ToolService.woke` (H16, `P.Woke`); fields `adopt_ms`
   (replaces `adopt_wait_ms`), `waits`, `wait_seq`, `last_spawn_ms`, `max_waits`; `ToolService.adopt_due`; `described`
   adds `timed.adopt_ms`; `Tool.adopting` plans its Wait with `timing.wait_plan`. Format bump for every type that holds
   `ToolState`. Regression: `test_adoption_is_woken_by_a_wait_with_no_other_traffic`;
   `test_a_stale_woke_is_digested_and_dropped`; `test_adopt_gives_back_its_wait_when_no_orphan_is_left`;
   `tests/test_state_formats.py` updated.
4. **Local calls before invocations.** `ToolService.next_call` takes `LOCAL` calls first, so a settlement call never
   waits behind an invocation whose backend this Worker cannot reach. Regression:
   `test_a_check_effect_behind_an_invoke_whose_backend_is_unreachable_is_answered`.
5. **An executor's own ledger calls.** `effects.Ledger.reserve` and `run` accept a call identity made by the executor
   itself (no calling end), recorded and reported to the operator like any other. Regression:
   `test_an_own_ledger_call_appears_in_the_operator_report`.
6. **A resolver over every call** (Auth's operator end, `auth.md` §2). `Resolver.calls` may be `null`: every unsettled
   call of the executor, of any end, now and later. `beyond` passes the `call_id` of any record that is not `DONE`;
   `list_unsettled` lists every end's; `make_resolver` through it names any of them; `end_resolvers` never gives it
   back; `adopt` leaves it as it is. Only the executor's creator gives one, at creation. Regression:
   `test_a_resolver_over_every_call_settles_any_end_and_is_never_given_back`.
7. **A record entry names its call's identity** (owner's decision, 28 December, option a). At `650142e`,
   `effects_admin.recover` wrote, for an open call whose row the recovered ledger lacked, a row with `target: None` and
   the digest of the whole request (an MCP credential reference and a Model's `stream` included), so the row did not
   hash to its `call_id` (X1; seen as `test_cb_a_lost_ledger_is_recovered_from_its_backup` failing when a Worker was
   killed with an archive write open). New: `Kept.target`, `Kept.req_digest`, set by `Kept.named(call)` in
   `serve_once`, `invoke_again`, `Sandbox.serve_call` and `Model.attempt`/`give_up`; `effects_admin._blocked` builds the
   identity from them. Only identifiers are kept: the target is the `target` hook's, which names no secret (MCP: the
   principal and scope a reference stands for, never the reference or its secret); the request appears only as its
   digest. `Kept` is in every Tool's state and the Interaction's, so each bumps its format: `std.model` 9, `std.mcp` 8,
   `std.auth` 9, `std.workspace` 9, `std.sandbox` 9, `std.ui` 6 (and `acme.echo` 6, `acme.pdf` 6). Regression:
   `tests/test_effect_tools.py::test_a_recovered_row_of_an_open_intent_is_the_call_its_call_id_names` (Workspace,
   Auth, MCP, Model), `tests/test_sandbox_calls.py::test_a_recovered_row_of_an_open_run_is_the_call_its_call_id_names`.

8. **An effect-free call does not count toward the bound** (owner's decision C2, 28 December). `tool.unresolved`
   takes the counting rule; `over_bound` counts only records whose call `affects`. Regression:
   `tests/test_tool_reference.py::test_an_uncertain_effect_free_call_does_not_count_toward_the_bound`.
9. **`check_effect` observes only** (C3, C4). `effects.check` no longer calls the `reconcile` hook (a Tool's backend
   is asked only by `reconcile`); `result` goes with `happened`/`statement` only from a kept body that is not itself
   `uncertain`, else `kept: false`. Auth no longer routes `check_effect` to `SETTLE` (`auth.md` §II.9). The tests that encoded the
   old contract move to it: `test_tool_reference.py::test_check_effect_bases_and_fences`,
   `test_effect_ledger.py` (the `reconcile` hook is not asked by `check`).
10. **`describe.sizes`** (C8). `ToolService.sizes`, in `described`; Auth's and MCP's own `describe` add it. No state
   changes, so no format bump. Regression: `tests/contract` (`test_describe_effects_and_revisions` and the Model and
   Workspace `describe` tests check `sizes`).

**Gaps found in the code** (beyond the changes): none open in the shared code. Every earlier gap of this file (the
deferred notices, `record_resolution` without a check, the fences allowing `not_happened`, the unchecked
`disposition`, the bound for `nonrepeatable` only, `program_error` after a possible effect, the lost `call_id`, no
`reconcile` operation) is closed at d0172a4.

---

## Open questions

Settled 26 to 28 December and written in above: A1 (three facts, `superseded`, fences; `inspected` only while fenced),
A2 (one class; `repeat_safe` and `effect_free` per operation; `superseded` conditions), A3 (fences permanent), A4
(`reconcile` records itself; `unsettled`), A7 (`disallowed`). Owner's decisions of 28 December: where unsettled calls are kept
(§6; the shared ledger optional), C2 (effect-free calls of a `nonrepeatable` Tool, §6, §9), C3 (`check_effect`
observes only, §5), C4 (`result` only if kept, §5), C6 (no generic stop right, §8), C7 (keys, §4.1), C8
(`describe.sizes`, `no_room`, §4.3, §5).

For the owner: none open in this file.
