# Tool: the shared contract for executors with outside effects

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) (the shared
contract) and follows its §8. **[now]** is the code at `entelia-sel` `2534320`, with a `file:line` reference;
**[new]** is proposed. Formal and the Engine are not changed.

"Tool" here is not a class. It is any executor whose operations reach something outside Entelia: a file store, a
model API, an MCP server, a container runtime, a credential store. Part I says what such an executor's answers mean
and how an unknown outcome is settled. Any implementation may meet it. Part II describes the shared code in
`entelia_std` (`ToolService`, the record, the effect ledger) as **one** implementation that meets it. Nobody is
required to use that code, and nobody needs Part II to call a Tool.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it fixes.** For every executor with outside effects:
  - what `ok`, `refused` and `uncertain` promise (README §2);
  - what a repeated call does, per effect class;
  - how an unknown outcome is observed and settled, and by whom;
  - what is kept, for how long, and the bounds.
- **Two layers, the second optional.**
  - **The call contract** (§3.1) applies to every Tool. A normal call is a request and an answer. Nothing more.
  - **The settlement contract** (§3.2) applies only to a Tool whose effect class is not `read`, and is used only
    after an answer `uncertain`. A caller that never receives `uncertain` never meets it.
- **What it does not fix.**
  - The meaning of each operation: that is the executor's own specification (`model.md`, `mcp.md`, `workspace.md`…).
  - How a Tool is built: no shared class, state layout or helper is required.
  - How an operator settles effects outside Entelia (the ledger tools): that is operations, not this contract.
  - Exactly-once execution and outside rollback: not promised by anyone. Restoring Entelia state never undoes an
    outside effect.

## 2. Ends and authority

| End | How it is obtained | What it carries |
|---|---|---|
| **calling end** | any end of the Tool's channel: lent by a Registry `lookup`, a Provider, the Tool's creator, or another executor | the right to send calls. Which operations succeed is the executor's own contract (scope, principal, policy) |
| **resolver end** | `resolver` (§3.2), asked through a calling end or through another resolver | only `check` and/or `settle` on the calls it names; nothing else |

- **A call belongs to the end it was sent through.** Its identity is the end, the key and the request [now,
  `std/src/entelia_std/effects.py:90-93`]. The right to observe and settle an unknown outcome is held by that end,
  and by the resolvers made from it.
- **A duplicate of a calling end is another end.** Its own calls are other calls. It cannot observe or settle the
  calls of the original: they are `unknown_call` through it [now, `effects.py:689-690`]. To share that right, make
  a resolver and pass it on.
- **A resolver never widens.** A resolver made through a resolver names a subset of its calls and of its rights
  [now, `std/src/entelia_std/tool.py:273-278`]. Through a resolver, any operation other than the settlement
  operations is `not_permitted`, and any call not named is `unknown_call` [now, `tool.py:258-264`].
- **The operator** can settle an effect in the ledger, outside Entelia. The Tool adopts that decision for a call
  whose calling end is gone [now, `tool.py:246-255`]. This is not an end and grants nothing inside Entelia.

## 3. Operations

### 3.1 The call contract (every Tool, every operation)

**Envelope [now].** `call {key, req}` through a calling end, `req.op` naming the operation; answer
`reply {key, req, out}` on the same channel, `out` exactly one of `{"ok": result}`, `{"refused": why}`,
`{"uncertain": null | {"call_id": str}}` (`std/src/entelia_std/protocol.py:184-200`). `key` is an integer, or a
text of 1 to 128 characters (`protocol.py:172-173`).

**Refusals any Tool may give, whatever the operation:**

| `why` | When | Changed outside |
|---|---|---|
| `unknown_op` | `req.op` is not one of its operations | nothing |
| `too_large` | the request and the room for its answer exceed what one message or the state may hold | nothing |
| `released` | the key is below what the caller released on this end | nothing |
| `conflict` | the same end and key were used with another request | nothing |
| `unresolved_effects` | this end has 64 unsettled calls (§5); only for a new call that may have an effect | nothing |
| `bad_request` [new, as a rule] | the request does not match the operation's typed schema | nothing |

Every executor's specification adds its own reasons per operation.

**Repeat [now].** The same end, key and request is answered with the recorded answer and does nothing again
(`std/src/entelia_std/record.py:102-108`). [new] A repeat that arrives while the first call's outcome is not yet recorded waits for it,
and gets the one recorded answer then; it never gets a reply of its own before that. A record is kept until the caller releases the key (`release {below}`)
or gives its end back; an unsettled one is kept longer (§5).

**The effect class.** A Tool has one class, the most demanding any of its operations needs (Formal SEL4). It says
what a call may do if it is sent again, and so what the Tool does after losing its Worker:

| Class | A repeat of the outside call… | After a lost Worker | `uncertain` from it means |
|---|---|---|---|
| `read` | has no outside effect (it may cost again, and may answer otherwise) | the call is made again | [new] never answered; a read that cannot be done is `refused(unavailable)` |
| `idempotent` | leaves the same effect as once | made again | [new] the attempts failed in an unknown way. Whether a new call is safe is the operation's `repeat_safe` (§4), not the class |
| `deduplicated` | is made once by the backend, while it remembers the call's key | made again with the same key while the backend remembers it; then `uncertain` | the backend's memory of the key has passed, or the attempts failed in an unknown way |
| `nonrepeatable` | may do it twice | never made again: `uncertain` | the call may have run once, or not at all. It never runs again by itself |

A caller does not need to know the class to use a Tool correctly; it only must handle the three answers as §6
says. The class is reported where `describe` is offered (§4). There is no per-operation class: an executor may publish
per-operation `repeat_safe` and `effect_free` (§4), which never change its class (README §4).

### 3.2 The settlement contract (Tools of class other than `read`)

These operations are served through the calling end that made the call, or through a resolver with the right
named. They invoke nothing outside except `reconcile`. A `read` Tool refuses them: `unknown_op` or `unknown_call`
[now, `tool.py:96-97`, `tool.py:225-226`].

**Three facts, kept apart (README §5).** A later call's success is never evidence about an earlier one.
- **What happened** to this call: `happened` or `not_happened`, only on evidence about *this call's* effect.
- **Fenced:** the backend guarantees the call can no longer take effect. It says nothing about whether it already did.
- **Repeat-safe:** the operation's specification says a new call is safe to send, given the backend and concurrent
  callers (§4). It says nothing about the first call.

**Closings.** An unsettled call is closed by one of three [new: `superseded`; the other two now, `effects.py:679`]:
`happened` (nothing may follow), `not_happened` (a new call under a new key is allowed,
`std/src/entelia_std/resolution.py:14`), or `superseded {by: call_id}` (decision A2 of 27 December), allowed only when
**all** of these hold:
- the call is fenced;
- `by` is a later call **of the same end** (never of another end, nor of a duplicate), to the same resource and scope;
- `by`'s recorded result shows the requested effect achieved, by the rule the operation's specification gives (an `ok`
  alone is not enough: a failed command, a tool's `error: true` or a partial sync can be `ok`);
- the operation's specification states that superseding is safe for it, published in `describe.effects.supersedable`
  (§4). An operation not listed there is never superseded.

`superseded` records that the effect is covered, **not** that the first call did not happen; nothing may follow it. A
holder of only a resolver cannot make the later call, so it cannot supersede; it settles by the other closings.

#### `check_effect`: observe

- **Request:** `{op: "check_effect", call_id: str, disposition: "happened" | "not_happened" | "superseded", by?: str,
  evidence?: str (≤ 1024)}`; `by` only, and always, with `superseded`.
- **Result:** `ok` with one of
  - `{allowed: true, basis: str, fenced: str | null, at: int, result?: object}`;
  - `{allowed: false, why: str, fenced: str | null, at: int, resolution?: object}`.
  `fenced` [new] names the fence that holds (below), or `null`. `at` is milliseconds since the epoch. `result` is what
  the Tool kept of the outside result, cut to 8 KiB, only for `happened` with basis `statement` [now,
  `effects.py:714-715`, `effects.py:726-729`].
- **Fences [new as a separate fact]:** `deadline` (the backend refuses a request older than `effect_deadline_ms`, and
  that has passed since the last attempt ended), `process_gone` (every local process of the call is proven ended and was
  the only path to the effect), `version` (the call's version condition no longer holds at the backend). Each Tool
  states in `describe.effects.fences` which it can establish.
- **A fence must be permanent** (decision A3 of 27 December). A `version` fence is permanent only where the backend's
  versions never recur (a generation number, an object version id). Where a version can come back (a filesystem's
  inode, size and modification time), the condition may hold again later and the first call could still land, so such
  a Tool does not list `version` in `fences`.
- **`basis` when allowed:**

| `basis` | Allows | Means |
|---|---|---|
| `reconciled` | the disposition the backend gave | the backend answered about this call: a lookup by `call_id`, a deduplication record, a version written with the call's id [now] |
| `statement` | `happened` | the caller accepts that it happened. A decision, not evidence; always allowed, and it never permits a new call [now] |
| `never_started` | `not_happened` | the intent was closed before any attempt: nothing was sent [now] |
| `no_effect` [new] | `not_happened` | the operation is `effect_free` (§4): it has no outside effect at all |
| `inspected` [new] | `not_happened`, with `evidence`, **only while fenced** | the caller looked at everything the call could have changed, and its evidence decides the call's contractual effect (the operation's specification says what decides it: not merely that a file looks unchanged, when a write of the same bytes or a later change could hide the call); the fence keeps it so. Without a fence it is never allowed (decision A1 of 27 December) |
| `superseded` [new] | `superseded` | every condition of "Closings" above holds |

  A passed deadline or a gone process is a fence only: alone it never allows `not_happened` [new]. [now] both do
  (`effects.py:718-723`): see "Gaps".
- **`why` when not allowed:** `already_resolved` (with the `resolution`), `not_uncertain` (the call is not unsettled),
  `contradicted` (the backend says the other disposition), `evidence_required`, `may_still_complete` (not fenced) [now];
  `not_superseding` [new] (`by` is not a call of this end to the same resource and scope, or its result does not show
  the effect achieved, or the operation is not in `supersedable`).
- **Refused:** `unknown_call` (no such call through this end, or not named by this resolver), `not_permitted`
  (a resolver without `check`), `bad_request` [new] (no valid `disposition`, or `by` missing or extra).
- **Repeat:** harmless. Its class is `read` in meaning; it is served as a local operation of the Tool.

#### `record_resolution`: decide

- **Request:** `{op: "record_resolution", call_id: str, resolution: Resolution}`, at most 16 KiB
  (`std/src/entelia_std/bounds.py:59`), where `Resolution` is
  `{resolution_id: str, call_id: str, disposition, by: str, under?: any, at: int, evidence?: str (≤ 1024), note?: str (≤ 1024), basis: str, retry: "none" | "new_call_allowed"}`
  (`resolution.py:30-34`); [new] `disposition` may be `superseded`, with `superseded_by: call_id` and `retry: "none"`.
- **Result:** `ok {recorded: resolution_id}`.
- **Refused:** `unknown_call`; `not_permitted` (a resolver without `settle`); `bad_request` (no `resolution_id`, a
  disposition outside the three, or too large); `already_resolved` (another `resolution_id` was recorded first: the
  first decision is final [now, `effects.py:481-494`, `effects.py:697-699`]); [new] `disallowed: <why>` when
  `check_effect` would not allow the same disposition now (not `not_allowed`, which README §6 keeps for a policy).
- **After it:** the call itself, asked again under its key, is answered `ok {resolved: "happened"}` or
  `refused("resolved: not_happened")` [now, `tool.py:242-244`], or [new] `ok {resolved: "superseded", by}`. The
  unsettled entry is gone, and with it its count against the bound.
- **Repeat:** the same `resolution_id` again is `ok {recorded}`, harmless. The decision is the caller's commit; the
  Tool only records it. Making `resolution_id` from the caller's own request identity makes every retry the same.

#### `resolver`: delegate

- **Request:** `{op: "resolver", calls: [str] (≥ 1, distinct), rights: ["check" | "settle"] (≥ 1, distinct)}`.
- **Result:** `ok {ep: Ref}`; the new end is transferred to the caller in the same commit [now, `tool.py:266-285`].
- **Refused:** `bad_request`; `unknown_call` (a call that is not unsettled and of this end, or not in the asking
  resolver); `not_permitted` (more rights than the asking resolver has); `already_given` (the same asker already has
  a resolver covering these calls and rights); `too_many_resolvers` (256 live).
- **Repeat:** the recorded answer. The same request under a new key is `already_given`, so one asker cannot pile up
  ends.

#### `reconcile` [new]: let the Tool find out

- **Request:** `{op: "reconcile", call_id: str}`. Offered only where `describe` says `reconcile: true`.
- **Result:** `ok {disposition: "happened" | "not_happened" | "unknown"}`. On a definite answer the Tool records the
  resolution itself, with basis `reconciled` and `by` the Tool, in the same commit as the answer.
- **Refused:** `unknown_call`, `not_permitted` (needs `settle`), `unsupported` (the backend cannot tell).
- **Class:** a read of the backend; `unknown` is the answer when the backend cannot be read, never a guess.
- [now] the hook exists (`ToolService.reconcile`, `tool.py:87`) and is used only inside `check_effect`
  (`effects.py:710-713`). No standard executor implements it.

#### `unsettled` [new]: what is still open

- **Request:** `{op: "unsettled", limit?: int (1..64, default 64), cursor?: str}` (README §7).
- **Result:** `ok {calls: [{call_id: str, key, op: str, since: int}], next?: str}`, oldest first: the unsettled calls
  of this end (through a resolver: the calls it names that are still unsettled). `next` is there if and only if the
  list was cut; send it as `cursor`. A cursor stays valid while the calls before it are unsettled; a settled call is
  simply not listed again.
- **Why:** a caller that lost a `call_id` can find it again, settle it, and get below the bound. Today such a caller is
  stuck for good (README §5, reproduced by `examples/compositions/word_count.py`).

## 4. Capabilities

- **[new] A Tool that offers `describe` includes `effects`:**
  `{class: str, repeat_safe: [op], effect_free: [op], supersedable: [op], fences: [str], dedup_ttl_ms?: int, effect_deadline_ms?: int, reconcile: bool, unresolved_limit: 64, retain_results: bool}`.
  - `repeat_safe`: operations safe to send again under a new key, given the backend's guarantees **and concurrent
    callers**. A plain overwrite is not repeat-safe where another caller may write in between (a late first call would
    undo that write); a change conditional on a version is. An `idempotent` class does not make every operation
    repeat-safe.
  - `effect_free`: operations with no outside effect at all (MCP `list`); a recovered one is closed with `no_effect`.
    An operation that writes back anything, even on a first read (Sandbox `poll`), is not effect-free.
  - `supersedable`: operations whose specification states that superseding is safe, each with the rule for which
    results show the effect achieved (§3.2). Empty unless a specification says so.
  - `fences`: which fences of §3.2 this Tool can establish, each permanent (a `version` fence only where versions
    never recur).
  - A value the backend does not guarantee is absent, never guessed. Values that change what an answer means
    (`effect_deadline_ms`, `dedup_ttl_ms`) are fixed in the executor's committed state at creation, not read from a
    Worker's configuration (decision F1).
- **[new] `revision`:** per operation, `describe.ops[op].revision`, a string: a digest of what the operation takes
  and does (its input schema and the Tool's class). It changes exactly when that changes. An approval binds to the
  endpoint, the operation, this revision, `input_digest` and the scope (README §6). An executor whose operations come
  from elsewhere gives the revision per tool where it lists them (MCP: each listed tool's `digest`, `mcp.md` §3.1).
- **What may differ by backend:** the class (an executor may be stricter than its type, never weaker than its backend
  needs), the deadline, the key memory, whether `reconcile` and each fence exist.

## 5. Guarantees and limits

- **No `refused` hides an effect.** `refused` after anything was sent only when the other system said it did nothing.
- **`uncertain` is said only of a call whose intent was recorded first** (Formal). It is never turned into
  `refused` by the Tool, and the call is never made again by itself.
- **An unsettled call is never forgotten.** Releasing its key does not drop it; the caller giving its end back does
  not drop it [now, `record.py:90-94`, `record.py:115-118`]. It ends only by a resolution: through the calling end, a
  resolver, `reconcile` [new], or the operator.
- **Bound: 64 unsettled calls per calling end.** At the bound, every new call through that end that may have an
  effect is `refused(unresolved_effects)`; settlement operations and `unsettled` are still served; other ends are not
  affected. [now] counted for `nonrepeatable` Tools only (`tool.py:202`); [new] for every class but `read`.
- **Bound: 256 live resolvers per Tool** [now, `tool.py:42`].
- **A Tool that cannot record safely does not answer.** If its record of outside calls is unusable, calls wait unread
  or unanswered; they are not refused or guessed. Operations that only read may still be served.
- **Order:** answers come in any order; each matches by end, key and request.
- **Not promised:** exactly once; the same result from a repeated `read`; rollback.
- **Lifetime and clean-up.** A `DONE` record leaves when its key is released or its calling end is given back [now,
  `record.py:70-81`, `record.py:115-118`]; a resolver goes back once its calls are settled; a settled ledger row is
  removed by the operator's `prune`, only once no history or backup could execute it again [now,
  `effects_admin.py:452-495`]. An unsettled entry, a call in `work` and an owed answer never leave by clean-up.
- **Trust boundary.** The record, the bound and the fences are kept by the Tool's own Worker code. A fence
  `deadline` is only as good as the backend's refusal of late requests; a Tool claims it only where the backend
  enforces it on every path.

## 6. Failure and recovery as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok` | Use the result. A failure the tool reported is inside it (an exit code, `error: true`) and is the caller's to judge |
| `refused(why)` | Nothing happened outside. It may change the request, or send again under a **new** key |
| `uncertain {call_id}` | It **owns the duty** to settle the call, until it hands it over. It keeps `call_id` in its state. A new call under a new key is never evidence about the first (below, step 4) |
| `uncertain` with no `call_id` | Only from a Tool of class `read` or from an executor that keeps no record of outside calls (Interaction). Nothing can be settled: treat as unknown and decide alone |
| no answer yet | Wait. A Tool never answers by a timeout of the caller. To stop waiting, the caller withdraws on its own side; the call may still complete |

**Settling an `uncertain` call, in order:**
1. If `describe` says `reconcile: true`, ask `reconcile`. A definite answer ends it.
2. Otherwise close it as §3.2 allows: `check_effect` with the closing, then commit the decision in the caller's own
   state, then `record_resolution` until it is `ok`. `happened` by `statement` is always possible.
3. Or hand the duty to whoever the caller answers: ask a `resolver`, and pass it in an `ok` answer of its own in
   README §5's one shape, `{…, unknown: [{call_id, what: {tool?, op?, request?}}], resolvers: [{ep, calls}], more?}`,
   transferring the end in that commit. A caller that passes the resolver on keeps no duty for it.
4. A caller that wants the effect again sends under a new key only (a) after `not_happened`; (b) for a `repeat_safe`
   operation whose first call is fenced or whose late landing is harmless: the first call **stays unsettled** until
   decided, or, if fenced and the operation is `supersedable`, closed `superseded {by}` once the new call's result
   shows the effect achieved (§3.2); or (c) when it accepts that the effect
   may happen twice. An entry neither decided nor fenced stays, counts against the bound and is listed by
   `unsettled`.

**A composite** (an executor whose request is served by several calls) answers `refused` only if none of its calls
changed anything outside; otherwise `ok` with what was done, naming unknown steps as above (README §2 rule 5).

## 7. Endpoint rules

- **Resolver ends are lent in the `ok` answer** that makes them, in that commit.
- **A resolver goes back by itself** once every call it names is settled: the Tool transfers its own end over the
  resolver channel, and the holder, now holding both ends, closes it [now, `tool.py:287-293`].
- **A resolver may be passed on** (transfer: the right moves) or duplicated (the right is shared; the first decision
  still wins, §3.2).
- **A calling end with unsettled calls stays open at the Tool** [now, `tool.py:146-147`]. The caller may still give its
  end back; the entries stay, and only a resolver made earlier or the operator can settle them then.
- **A caller that ends with unsettled calls it still owns** transfers their resolvers first to the one it answers, or
  to its creator (README §5, question 5).
- **Ending words (README §6):** this contract adds none. A Tool is ended by its creator's lifecycle; each executor's
  specification says which of `stop`, `Stop`, `close`, `dispose` it accepts.
- Refusals and `uncertain` carry no end [now, `docs/spec/programs.md` §2.1].

## 8. Use with no Agent

An executor that sends a message through an MCP Tool and passes an unknown outcome on, written against Part I only:

```python
def answered(self, ctx, key, call, out):              # handler
    s = ctx.state
    if call.purpose == "send" and "uncertain" in out:
        s.unknown[call.about] = P.uncertain_call(out)   # the call_id: the duty is ours now
        s.to_hand_over.append(call.about)
    elif call.purpose == "resolver":
        job, cid = s.open.pop(call.about), s.unknown.pop(call.about)
        self.answer_later(ctx, job, P.ok({"status": "unknown",
            "unknown": [{"call_id": cid, "what": {"tool": "mcp", "op": "invoke"}}],
            "resolvers": [{"ep": out["ok"]["ep"], "calls": [cid]}]}))  # the end moves with the answer: no duty left
    ...

@state
def serve(self, ctx):                                  # transition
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

# Part II: internal design (the `entelia_std` implementation)

This Part describes `ToolService` (`std/src/entelia_std/tool.py`) on `Recorded` (`record.py`) and `Service`
(`keyed.py`), with the effect ledger (`effects.py`). Workspace, Auth, MCP, Model, Sandbox and Interaction use it
today. Another implementation may keep entirely different state, provided Part I holds.

## 1. State

**`ServiceState`** (`std/src/entelia_std/keyed.py:53-60`), the bookkeeping of every keyed service:

| Field | Type | Meaning |
|---|---|---|
| `format` | `int` | of the type's state |
| `next_key` | `int` | the next key of its own calls |
| `calls` | `dict[int, Pending]` | its own calls without an answer: `{to, req, purpose, about}` |
| `links` | `dict[Endpoint, Link]` | per callee end: `{low, next, owed}` for releases |
| `answers` | `list[Answer]` | answers decided in a handler, to be sent: `{job, out}` |
| `strays` | `int` | invalid messages and answers to nothing asked |

**`RecordState`** (`record.py:37-41`) adds:

| Field | Type | Meaning |
|---|---|---|
| `work` | `list[Job]` | calls read and not served; `Job = {via: Endpoint, key, req}` |
| `record` | `list[Kept]` | every served call still kept |
| `low` | `dict[Endpoint, int]` | per calling end: keys below it are released |

**`Kept`** (`record.py:28-34`): `job: Job`, `st: St`, `out: dict | None`, `call_id: str | None`, `made: list`
(`[right, commit number]` of its intent), `given: dict` (what `prepare` put aside). `St` is `INTENT`, `UNCERTAIN`,
`DONE` (`record.py:22-25`). Formal's `intent(q)` is `INTENT` or `UNCERTAIN`; `UNCERTAIN` only adds that the caller
was told.

**`ToolState`** (`tool.py:61-65`) adds:

| Field | Type | Meaning |
|---|---|---|
| `resolvers` | `dict[Endpoint, Resolver]` | by the Tool's own end: `{of: Endpoint, by: Endpoint, calls: list[str], rights: list[str]}` |
| `ledger_id` | `str` | the ledger it is bound to, from its first effect on |
| `ledger_seq` | `int` | the highest reservation it committed: a ledger ending below it is a stale copy |

**Invariants.**
- At most one `Kept` per `(via, key)` (`record.py:99-100`).
- `st is DONE` ⇔ `out` is not `uncertain`, and `out` is the answer sent (`record.py:110-113`, `tool.py:218-222`).
- A `Kept` with `st is not DONE` is never removed by a release or a closed channel (`record.py:90-94`,
  `record.py:115-118`).
- For each resolver `r`: `r.calls` ⊆ the `call_id`s of `UNCERTAIN` entries of `r.of` when made; settled ones are
  removed (`tool.py:233-235`).
- `count(st is not DONE and via = e) ≤ 64` for new effects through `e` (`tool.py:49-51`, `tool.py:202`).
- The state, with the room kept for every owed answer, stays under `bounds.state()` (`record.py:50-59`).

**Initial state:** empty record, no resolvers, `ledger_id = ""`. **Rest:** `quiet` when nothing is in `work`, no
`INTENT` entry, no own call and no lent end is out (`record.py:120-122`, `keyed.py:292-294`). **Termination:** a
Tool does not terminate by itself; its creator's lifecycle decides. While an `UNCERTAIN` entry exists its calling
end is kept (`tool.py:146-147`).

## 2. Handlers

| Message | Accept | Refuse (answer later) | Defer |
|---|---|---|---|
| `call` (`keyed.py:146-165`) | well-formed, op known, room, not the same `(via, key)` already waiting → `asked` | `too_large`; `unknown_op` | no room (`full`: 32 waiting, or the state bound); the same call already waiting; an earlier key of the same caller unread while room is short (`keyed.py:137-143`) |
| `call`, via `Recorded.asked` (`record.py:65-68`) | key not below `low[via]` → appended to `work` | `released` | — |
| `call`, via `ToolService.asked` (`tool.py:149-153`) | through a resolver: only what it permits | `not_permitted`, `unknown_call` | — |
| `release {below}` (`record.py:70-81`) | `low[via] = max(below, low[via])`; drop released `DONE` entries | malformed: counted in `strays` | a call below `below` from the same end is still waiting |
| `reply` (`keyed.py:167-181`) | matches a pending own call by key, end and request | — (stray) | — |
| other well-formed message (`keyed.py:187-191`) | — | — | kept for a program that knows it |

## 3. Transitions and control states

One control state, `serve` (`tool.py:156-173`). Each activation runs, in order:

1. `send_answers`: send what handlers decided, in as many commits as size needs (`keyed.py:248-261`).
2. `keep_what_came`: commit what was read first if it might not fit with the first answer (`record.py:83-88`).
3. **Recover** each `INTENT` entry made by an earlier activation, one commit each (`tool.py:161-163`, `tool.py:360-367`).
   - Guard: an entry with `st is INTENT`. This activation has made none yet.
   - Sends: the reply. Commit: entry `UNCERTAIN` with `uncertain {call_id}`, or for a local operation `DONE` with its result.
   - Ledger: the row is marked unsettled; with no row, one is made saying `never_started` (`effects.py:436-450`).
4. **Serve** `work`, oldest first, one commit per call (`tool.py:164-168`). `next_call` lets a read pass older calls
   only while the ledger is unusable (`tool.py:175-183`).
   - `repeated`: a recorded call is answered from the record; another request under its key is `conflict`
     (`record.py:102-108`).
   - **Class `read`, `idempotent`, `deduplicated`** (`tool.py:191-197`): append `Kept`; invoke (`invoke_again`);
     settle and reply in **one** commit. If the outcome is `uncertain` or the ledger says "never again", commit the
     intent first, then answer `uncertain`.
   - **Class `nonrepeatable`** (`tool.py:199-216`): guard `unfit`, then the 64 bound, then `reachable`, then the
     activation's right and two commits left (`tool.py:202-207`); ledger usable; commit the intent with its
     `call_id`; invoke once (`invoke_once`); commit the result and reply.
5. `told_by_the_operator`: an `UNCERTAIN` entry whose end is gone takes the operator's ledger decision (`tool.py:246-255`).
6. `drop_released`, `end_resolvers` (`tool.py:287-293`), `release_keys`, `close_returned` (`keyed.py:218-290`).

**Local operations** (`LOCAL`: state changes only, including `check_effect`, `record_resolution`, `resolver`) are served
by `act_local` (`tool.py:224-240`). At a `nonrepeatable` Tool they too go through an intent (Formal T2); recovered, they
are simply done (`tool.py:363-364`).

**Which runs first:** answers owed, then recovered intents, then new work. A step that cannot proceed raises: the
activation ends with nothing committed past the last commit, and the next continues.

## 4. Ends held, lent and given back

| Field | Ends | Lent | Given back / closed |
|---|---|---|---|
| `work`, `record` (`via`) | calling ends (the Tool holds the other end of each caller's channel) | — | closed when the caller gave its end back, nothing is unread, and `needs` no longer names it (`keyed.py:268-281`) |
| `resolvers` (keys) | the Tool's end of each resolver channel | the dual, in the `ok` of `resolver` (`tool.py:283-285`) | transferred back over itself once `calls` is empty (`tool.py:287-293`); dropped from state if its channel closed (`tool.py:369-371`) |
| `calls`, `links` | ends of services this Tool itself calls | — | as `keyed.Service` |

`needs` (`record.py:61-63`, `tool.py:146-147`) keeps every end with waiting work, an `INTENT`, an untold answer, or an
`UNCERTAIN` entry.

## 5. Backend contract

What a subclass gives (`tool.py:76-143`):

| Hook | Meaning |
|---|---|
| `effect` / `class_of(s)` | the class of the type, or of the executor fixed in its state |
| `invoke(s, job) -> answer` | the outside operation. Returns `ok`, `refused` or `uncertain`, or raises |
| `reachable(s, job)` | raises `NotHere` if this Worker cannot reach the backend: nothing recorded, another Worker serves |
| `unfit(s, job)` | a refusal decided before any intent |
| `prepare(s, job)` | what goes into the intent's commit besides the request |
| `target`, `identified`, `shown` | the call identity's target (never a secret), the request as identified (credential references left out), what the ledger shows |
| `client_wait_ms`, `effect_deadline_ms`, `dedup_ttl_ms`, `retain_results` | declared limits; `None` means no guarantee |
| `reconcile(s, call_id, row)` | `happened` / `not_happened` / `unknown`, if the backend can tell |
| `gone(s, row)` | whether every local process of the call is proven ended |

**What `invoke` raising means [now]:**
- `NotHere` (every package's `Unresolvable`) and `Transient` before the intent: nothing recorded, retried later.
- In `invoke_again` (`tool.py:330-358`): `Transient` (or `runtime.transient(e)`) is raised again, so the activation
  ends and the call is tried later; any other exception is tried 3 times (`runtime.FAILURES`), then
  `refused(program_error)` for `idempotent` and `read`, `uncertain` for `deduplicated`.
- In `invoke_once` (`tool.py:309-328`): any exception is `uncertain`.

**[new] Typed outcome.** `invoke` raises one of `NotSent`, `Rejected(kind)`, `Unknown`, or returns an answer. The Tool
maps: `NotSent` → no record, served later; `Rejected(kind)` → `refused(kind)`; `Unknown` → for `read`
`refused(unavailable)` after the retry bound, else `uncertain`. Any other exception counts as `Unknown`. This removes
`refused(program_error)` after attempts that may have landed (README §2).

## 6. Worker realization

**The effect ledger** (`effects.py`, `docs/spec/programs.md` §5.1): a SQLite file per Tool pool, outside the Engine's
store, never restored with it. A call of class other than `read` is **reserved** in one durable transaction before it
starts (`effects.py:415-434`). `call_id = sha256(JCS(identity))` (`effects.py:90-93`, `effects.py:623`). A ledger that is
missing, foreign, damaged, stale or fenced raises `Unusable`: nothing invoked, nothing answered (`effects.py:392-413`).

**`nonrepeatable`, Worker lost at each point:**

| Lost after | State | Next activation | Outside |
|---|---|---|---|
| reading the call, before the intent commit | call unread again | serves it as new | nothing sent |
| the intent commit, before the reservation | `INTENT` | `recover`: row made `never_started`, answer `uncertain`; `check_effect(not_happened)` allowed, basis `never_started` | nothing sent |
| the reservation, during or after the call | `INTENT` | `recover`: row marked uncertain, answer `uncertain`; never invoked again (`effects.py:540-549`) | may have happened |
| the result commit | `DONE`, reply sent | nothing to do | happened as answered |

**`read`, `idempotent`, `deduplicated`:** the call is made inside the transition that commits its result. Lost before
that commit: the call is read again and made again: harmless by the class. For `deduplicated` the ledger allows it only
within `dedup_ttl_ms` of the reservation; past it, the intent is committed and the answer is `uncertain`
(`tool.py:343-344`, `effects.py:546-548`).

**The window that remains [now, documented]:** between the Engine revoking the activation's right and the first byte
of the call, `activation_live` narrows but does not close the window (`tool.py:317-319`). Only the other system could
refuse such a late call.

## 7. Traces

1. **Normal, `nonrepeatable`:** `call(3, invoke)` read → commit `INTENT`, `call_id=c` → reserve `c` → invoke → `ok` →
   commit `DONE`, `reply(3, ok)`.
2. **Refused before anything:** `call(4, invoke)` with 64 unsettled through this end → `reply(4, refused(unresolved_effects))`,
   one commit, no intent, no row.
3. **Partly failed:** invoke raises after sending → `reply(5, uncertain{c5})`, `UNCERTAIN`. Caller: `check_effect(c5,
   not_happened)` → `{allowed: false, why: may_still_complete}`; later `check_effect(c5, happened)` → `{allowed: true,
   basis: statement}`; caller commits its decision; `record_resolution(c5, {resolution_id: r, …})` → `ok {recorded: r}`;
   `call(5)` again → `ok {resolved: happened}`.
4. **Stopped:** the caller gives its end back with `c5` unsettled. The end stays open at the Tool; the operator resolves
   `c5` in the ledger; `told_by_the_operator` makes the entry `DONE`; the channel closes.
5. **Recovered:** Worker lost after the reservation of `c6`. Next activation: `recover` → `reply(6, uncertain{c6})`.
   The caller asks `resolver {calls: [c6], rights: [check, settle]}` → `ok {ep}`, and passes `ep` up in its own `ok`.
   The holder settles `c6`; the Tool transfers the resolver end back; the holder closes it.

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| 1 | `idempotent` after 3 failed attempts: `refused(program_error)` though an attempt may have landed (`tool.py:355-358`) | `uncertain {call_id}`, settled as any other (§3.2) |
| 2 | backend failures are untyped exceptions | `NotSent` / `Rejected(kind)` / `Unknown` (§5) |
| 3 | the 64 bound only for `nonrepeatable` (`tool.py:202`); `deduplicated` unsettled entries grow to the state bound | the bound for every class but `read` |
| 4 | `record_resolution` does not check that the disposition is allowed (`effects.py:693-699`): the caller's `basis` is trusted | refused `disallowed: <why>` unless `check_effect` allows it at that moment |
| 5 | `check_effect` with a missing or invalid `disposition` can answer `allowed: true, basis: never_started` (`effects.py:716-717`) | `refused(bad_request)` |
| 6 | `reconcile` is a hook only (`tool.py:87`) | a `reconcile` operation where `describe` offers it |
| 7 | no way to list a caller's unsettled calls | `unsettled {limit?, cursor?}` |
| 8 | no `describe`; class known only from the package and initialization | `describe.effects` (with `repeat_safe`) and `describe.ops[op].revision` |
| 9 | a repeated call whose entry is still `INTENT` is answered `uncertain` without `call_id` (`record.py:107`), and the real answer follows later under the same key | a repeat waits for the outcome: no reply until the entry is `DONE` or `UNCERTAIN`, then the one recorded answer (as `interaction.md` §3.1) |
| 10 | an `uncertain` answer too large to record loses its `call_id` (`bounds.py:151-173`, `P.UNCERTAIN`) | keeps `{call_id}`; it is always small |
| 11 | `docs/spec/programs.md` §2.2: "after `uncertain` … retries under a new key" | §6 step 4: after `not_happened`, for a repeat-safe operation that is fenced or harmless late, or accepting a double effect |
| 12 | bases `deadline` and `process_gone` allow `not_happened` by themselves (`effects.py:718-723`) | fences only (`check_effect.fenced`, permanent); `not_happened` needs `inspected` evidence that decides the effect, while fenced |
| 13 | two closings; nothing records that a fenced call is covered by a later call | `superseded {by}`: same end, same resource and scope, result showing the effect, `supersedable` operation; not a claim that the first call did not happen |
| 14 | no way to close a recovered call of an operation with no outside effect but `happened` by statement | basis `no_effect` for `effect_free` operations |

## 9. Tests that prove it

**Contract tests, any implementation** (one suite, given only an endpoint and a fault-injecting backend):
- every class: the backend fails before sending, is rejected, and is lost after sending; the answer is `refused`,
  `refused(kind)`, and `uncertain` (or a retry for `read`), never `refused` after a possible effect;
- a Worker lost after each commit of a `nonrepeatable` call: never invoked twice; every outcome the same or `uncertain`;
- repeat with the same key and request; the same key with another request → `conflict`; a released key → `released`;
- 64 unsettled through one end → `unresolved_effects` through it, another end still served, settlement still served;
- `check_effect` for every `basis` and every `why`; `record_resolution` twice with different ids → `already_resolved`;
- a passed deadline or a gone process alone never allows `not_happened`; `inspected` without a fence is
  `may_still_complete`; `superseded` only when fenced, `by` of the same end and the same resource and scope, its result
  showing the effect, and the operation `supersedable`: each condition broken alone gives `not_superseding` (or
  `may_still_complete`); a call of another end or an `ok` with a failed result never supersedes; a new `ok` call never
  closes the first by itself;
- resolvers: no widening, `already_given`, `too_many_resolvers`, return after the last settlement, a duplicated
  resolver where the first decision wins, a duplicate of the calling end that gets `unknown_call`;
- release and closing never drop an unsettled entry.

**Isolation tests:**
- **From Part I alone:** a new effectful executor, written by someone given only Part I, passes the contract suite.
- **Internals changed:** the same suite passes against `ToolService` with its record replaced by another layout (for
  example a dictionary by `call_id`), with no change to any caller or test.
- **Implementation swapped:** a second, independently written Tool (no `entelia_std.tool`) passes the same suite, and
  `examples/compositions/word_count.py` works against it unchanged.
- **No Registry, Provider or Agent:** the suite holds only the Tool's endpoint, made by a test creator.
- **Counterpart failure:** the caller sees a Tool restart (Worker lost at each commit) only through the three answers.

---

## Open questions

Settled 26 December and written in above: A1 (three facts, `superseded`, fences), A2 (one class; `repeat_safe` and
`effect_free` per operation), A4 (`reconcile` records itself; `unsettled`), A7 (`disallowed`). Settled 27 December
and written in above: A1 (`inspected` only while fenced, with evidence that decides the effect), A2 (`superseded`
only through the same end, same resource and scope, a result showing the effect, and a `supersedable` operation),
A3 (fences permanent; `version` only where versions never recur).

None open.

## Gaps found in the code

- `record_resolution` trusts the caller's `basis` and disposition; it does not re-run `check` (`effects.py:693-699`).
- `check` allows `not_happened` on a passed deadline or a gone process alone (`effects.py:718-723`); a later call's
  success is not used, but nothing records `superseded` either.
- `check_effect` does not validate `disposition` (`effects.py:691-692`, `effects.py:716-717`).
- The 64 bound is checked only in `serve_once` (`tool.py:202`).
- `idempotent` answers `refused(program_error)` after attempts that may have landed (`tool.py:358`).
- A repeated call on an `INTENT` entry and a cut `uncertain` answer both lose the `call_id` (`record.py:107`,
  `bounds.py:151-173`).
- No standard executor implements `reconcile`.
