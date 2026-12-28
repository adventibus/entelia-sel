# Provider (`std.provider`)

It builds on the shared contract in [`README.md`](README.md): requests and answers (§1, §2), ends (§6), limits (§7),
the implementation standard (§8a), timed duties (§8b), late answers (§8c); the timing pieces are in
[`timing.md`](timing.md). Code references are to `packages/core/src/entelia_core/provider.py` at `d0172a4`
unless another file is named; `policy.py` is `packages/core/src/entelia_core/policy.py`, `keyed.py` is
`std/src/entelia_std/keyed.py`. Formal names (SEL6, C4.1, C6.1 E3) are those the code cites; nothing here changes
Formal or the Engine. A change from `d0172a4` is marked **[v0.1]** in Part I and **[change n]** in Part II (the list is
II.9); everything else is what the code does.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Provider makes executors for others. A caller asks for a type and the few fields the operator's
  policy lets it choose (`prov`); the Provider spawns the child, gives it the ends the policy names, and gives the caller
  one end toward it, atomically with the answer. It also passes the operator's withdrawal policy down the tree of
  Providers it made.
- **Who decides what can be made.** The operator, through the policies fixed at the Provider's creation and the
  withdrawal policy changed through its admin end. The caller decides only the fields the policy marks as overridable.
- **What it does not do.**
  - It does not manage what it made. It sends nothing to a child, never stops one, and keeps no record of the children
    it made. **[v0.1]** It keeps a child's spawn end only when the operator's template names it (`{"$ref": "self"}`, as a
    `std.provider` child's `parent` does), or keeps a management end the policy does not give the caller (§2);
    every other spawn end goes to the child at once. The caller who received the
    end owns the relation and ends it (by the child's own contract, for example a Sandbox's `dispose`).
  - It never relays a call to what it made. The caller talks to the child through `g` directly.
  - It does not deliver an environment. A child that takes one waits for it on its handover end; the caller delivers it
    (§4.1).
  - It lets no caller name an end. Every end a child gets comes from the policy's template.
  - It runs no backend and makes no outside call.
- **It is never required.** A caller that already holds a Sandbox, Model or Agent end uses it directly and never
  touches a Provider. A Provider is there only when a caller needs a *new* executor it cannot spawn itself, or should
  not choose freely.
- **What may differ between Providers:** their policies, grants, withdrawal policy and wait for
  Providers below; their behaviour is the same. `describe` (§4.2) says what one can make.

## 2. Endpoint

- **Creation fields** (the type's descriptor): `grants` (name → end), `policies` (type → `{init, overrides, all?,
  manage?}`), `parent`, `admin`, `withdrawn`, `policy_version`; **[v0.1]** `below_wait_ms` (a timed setting, README
  §8b: how long a Provider below may leave a change unanswered; `int | null`, default 600 000; `null`: off) and
  `on_silence: "report" | "detach"` (default `"report"`, §4.5).
- **Obtaining a use end:** a Registry `lookup` of the Provider's entry, a creator's grant, or any end to it.
- **Duplicating:** any end may be duplicated; a duplicate is a use end (§3).
- **Lending:** each `prov` gives the caller one new end, `g`, toward the child, transferred with the `ok`. The child gets
  new duplicates of the grants its template names. A refused `prov` transfers nothing.
- **Template tokens** (never the caller's): `{"$ref": "self"}` the child's end toward this Provider,
  `{"$ref": "grant:<name>"}` a new end to a grant, `{"$ref": "handover"}` the dual of `g`. A child whose type takes a
  management end (`manage`: a Model, an MCP executor, a Configurator) and whose template names none gets `self`.
- **[v0.1] Only the executor made now is filled.** A `prov` fills the template for the one child it makes: every token
  in it, at any depth, is that child's end, made and given now. A subtree marked `{"$template": value}` is not the
  child's: it is data the child, a Provider, uses later (its own `policies`). The Provider takes the marker off, one
  level, and the child gets `value` exactly as written: its tokens are not resolved, not checked against this
  Provider's grants, and this Provider keeps nothing for them; the child resolves them, against its own grants, when it
  makes its own child. A `$template` inside `value` is the next level's. So a right never moves into a template, and a
  template never takes a right from the Provider above. A `$template` key beside other keys makes the policy malformed
  (`bad_policy`, and a definition carrying it is refused when loaded); in `def` it is refused like a token
  (`bad_def`).
  **[v0.1]** The other end of that channel, the **management end** `m`, goes to the caller with `g` **only when the
  type's policy grants it** (`manage: true`, the operator's explicit permission); then the Provider keeps nothing of
  it. Otherwise the Provider keeps `m` until it ends, and a plain `prov` never gets it. `g` stays an ordinary calling
  end; whoever the caller lends `g` to cannot stop the child.
- **Giving back** (README §6): the caller gives `g` back to the child (it is the child's channel) when done. A caller
  that gives its own end to the Provider back has that channel closed and its records forgotten.

## 3. Authority

| End | What it carries | How it is obtained |
|---|---|---|
| **use end** | `prov`, `describe`; the `release` notice | any end to the Provider, and every duplicate |
| **admin end** | `withdraw`, `allow`, `policy`, `retry`, `detach`; the `Stop` notice | the creation field `admin`: for a Provider made by a System Definition the Admin User keeps the dual; for a Provider made by `prov` of `std.provider` its parent Provider keeps the dual. **A duplicate of it is a use end only** |
| **parent end** | the `Stop` notice | the creation field `parent`; for a Provider made by `prov` of `std.provider` the template sets it (usually `{"$ref": "handover"}`, so whoever holds `g` holds it) |

- Authority comes from the end a request arrived through. Nothing in `def` can grant anything.
- A policy operation through a use end is `refused(not_permitted)`.
- **`Stop` needs the management right:** the admin end or the parent end. From a use end it is read and means nothing.
- There is no `narrow`. A narrower Provider is another Provider with fewer policies, made by `prov` of `std.provider`
  under a policy that allows it; it inherits the withdrawal policy (§8).

## 4. Operations

Every request has a schema: a missing, ill-typed or unknown field is `refused(bad_request)`; an unknown `op` is
`unknown_op`, a request too large for its answer's room `too_large`.

### 4.1 `prov` (any end)

- **Request:** `{op: "prov", type: text, def?: map}` (`def` defaults to `{}`). `def` sets only fields the policy for
  `type` lists in `overrides` and the type declares public; it may hold no end, no end token and nothing shaped like an
  end reference, at any depth.
- **What `type` means is judged from committed state.** The types this Provider may make are its committed
  `policies` less its committed `withdrawn` list; a type outside them is refused (`not_allowed`, `withdrawn`) on every
  Worker alike. A type with a policy is served: a Worker that lacks the type's descriptor does not judge the request (it
  answers nothing, and a Worker that has the descriptor serves it).
- **Answer:** `ok {ep: EndRef, manage?: EndRef}`: the **handover end** `g`, a new end toward the child, transferred to
  the caller with the answer; and **[v0.1]** `manage`, the child's management end `m`, only when the type's policy
  grants it (`manage: true`, §2). The caller holds `m` as the child's manager and gives it back to end the
  child.
  - If the child's type takes an environment (`env`), it starts waiting for one on the dual of `g` (E3). The caller
    delivers it with `env {ep}` on `g`, or the child does nothing.
  - What the child does with messages on `g` is the child's contract (a Sandbox takes `bind` there, for example).

### 4.2 `describe` (any end)

- **Request:** `{op: "describe", limit?: int, cursor?: text}` (README §7).
- **Answer:** `ok {types: {type: {overrides: {field: schema}}}, withdrawn: [type], version: int, ops: {op: {revision:
  str}}, timed: {below_wait_ms}, next?: text}`: what this Provider can make now and what a caller may set, in type
  order; `timed` repeats the timed setting (README §8b) **[v0.1]**. `types` is paged; the
  next page starts after the last type shown. A read; it grants nothing.

### 4.3 `withdraw`, `allow` (admin end)

- **Request:** `{op: "withdraw" | "allow", types: [text], version: int ≥ 1}`.
- **Rule:** a change applies only as the next version (`version = current + 1`). An older or equal version is
  acknowledged unchanged (a repeat). A later one is `refused(version_gap)`. A change that would put this Provider more
  than 32 versions ahead of a Provider below is `refused(lagging_below {ids})` before anything is applied.
- **Providers below are numbered:** each Provider made here gets an `id` (from a counter that only grows, never
  reused), shown in `policy`; a Provider deeper down is named by its **path**, the list of ids from here.
- **Answer:** `ok {version: int, withdrawn: [text], complete: bool, not_applied?: [{path: [int], version: int, reason:
  text}], more?: bool}`, sent once this Provider has applied the change and every Provider below that is still held
  has answered for this version or is being detached: one answer covers the whole tree.
  - `complete: true`: every Provider below that is still held applied it, wholly. A Provider below that refused, is
    silent or is detaching keeps it `false`.
  - `complete: false`: applied here, and by every Provider below not named; `not_applied` names each Provider in the
    tree that did not apply it, with the version it has and why: its refusal, `"silent"` **[v0.1]** (no answer within
    `below_wait_ms`), `"detaching"`, or a deeper Provider's reason passed up with its path prefixed. Cut at 64 entries (`more: true`).
  - **Never `refused` once something was applied.**
- **A withdrawal is complete only when** every Provider below has applied it or has been lawfully cut off (detached and
  ended, §4.5). It is never complete on a timeout.
- **Effect:** later `prov` of a withdrawn type is refused here. Nothing already made is ended; ends already passed to a
  Provider below are not claimed to lose authority because of a withdrawal.

### 4.4 `retry` (admin end)

- **Request:** `{op: "retry", version: int ≥ 1}` (at most the current version).
- **Effect:** each Provider below that refused a version at or below `version` is sent, again and in order, the
  changes it lacks; each that answered `complete: false` is sent `retry {version}`.
- **Answer:** as `withdraw`, once every Provider asked has answered. A repeat asks again; it is harmless.

### 4.5 `detach` (admin end), and a silent Provider below

- **Request:** `{op: "detach", id: int}`: a Provider directly below.
- **Effect:** this Provider sends that Provider `Stop` through the admin end it holds toward it, and sends it no
  further change. While it is still there it is named in answers and `policy` as `detaching`; once its end has come
  back (it has ended) it is **cut off**: forgotten here, no longer holding a withdrawal back. A detached Provider ends
  only by its own contract; executors it made keep running, and ends it was given keep working until their holders give
  them back. **Accepting `detach` or sending `Stop` is not revocation.**
- **Answer:** `ok {detached: id}` once `Stop` is sent.
- **A silent Provider below [v0.1].** Four events are kept apart:
  - **response timeout:** a change (or `retry`) passed down is unanswered after `below_wait_ms` (re-checked against
    the call, never inferred from the wake alone). The change's answer comes with `complete: false` and that Provider
    in `not_applied` as `"silent"`; `policy` shows it `silent: true`. Nothing else happens to it;
  - **policy application failure:** it answered with a refusal or `complete: false` (§4.3);
  - **logical detach:** this Provider sends it `Stop` and passes it nothing more (`detaching`), on the admin's
    `detach`, or on a response timeout only when the operator chose `on_silence: "detach"`;
  - **executor termination:** its end came back; it is cut off.
  A late answer from a silent Provider is still read (§6): it clears `silent`, and the version it applied is recorded.
  With `below_wait_ms` off, no timeout is reported and only the admin detaches.

### 4.6 `policy` (admin end)

- **Request:** `{op: "policy", limit?: int (1..256, default 256), cursor?: text}`.
- **Answer:** `ok {version, withdrawn, complete: int, subs: [{id, version, refused?: {version, reason}, partial?:
  {version, not_applied, more?}, detaching?: true, silent?: true}], next?}`: `complete` is the highest version every
  Provider below has applied wholly, as they last answered; `subs` paged by `id`.

### 4.7 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | recorded `prov` answers below `below` go |
| `Stop` (wire tag `stop`) | the `parent` or `admin` end | end this Provider once nothing is passing; from a use end read and dropped. The parent or admin end given back counts as `Stop` |

## 5. Results

A Provider **never answers `uncertain`** (§6), so every `refused` means that nothing was made and nothing changed.

| Operation | Refusal | Meaning |
|---|---|---|
| every operation | `bad_request`, `unknown_op`, `too_large` | malformed |
| `prov` | `not_allowed` | no policy for `type` |
| `prov` | `bad_def: <field>` | `def` sets a field outside `overrides` or the type's public fields, a value either schema refuses, or anything end-like |
| `prov` | `withdrawn` | the type is withdrawn by the operator; judged when read and again when served |
| `prov` | `bad_policy`, `not_granted`, `bad_init` | the operator's policy is malformed; its template names an end this Provider does not hold; the child type's descriptor refuses the filled initial state |
| `prov` | `conflict` | the same key with another request |
| `describe`, `policy` | `cursor_stale` | the policy (or the Providers below) changed since the cursor was made |
| `withdraw`, `allow` | `not_permitted`, `version_gap`, `lagging_below {ids}` | through a use end; a version beyond the next; more than 32 versions ahead of those Providers below |
| `retry`, `policy` | `not_permitted` | through a use end |
| `detach` | `not_permitted`, `no_such_provider` | through a use end; no Provider directly below with that `id`, or already detaching |

**What the caller does:**

| Answer | What to do |
|---|---|
| `ok {ep, manage?}` | you own the relation to a new child. Deliver its `env` if it takes one. End it by its own contract when done (or give `m` back, if granted), then give the end back |
| `refused(withdrawn)` | the operator stopped this type. Nothing was made |
| `refused(not_allowed)`, `bad_def` | change the request; nothing was made |
| `refused(not_granted)`, `bad_policy`, `bad_init` | the operator's configuration is wrong; report it. Nothing was made |
| `refused(version_gap)` (admin) | read `policy`, then send the missing versions in order |
| `ok {complete: false, not_applied}` (admin) | applied here and in the rest of the tree; fix the named Providers' cause (a `"silent"` one may still answer) and `retry`, or `detach` them |
| `refused(lagging_below {ids})` (admin) | nothing applied; `retry` or `detach` those Providers, then send the change again |

## 6. Effects

- **No outside effect; atomic.** A `prov` spawns, transfers and answers atomically: there is no moment at which the
  child exists and the answer is lost.
- **Repeats** (README §1): a served `prov` is recorded by `(end, key)` until released; the same key and request gets the
  recorded answer, with no second child. A policy change repeated with its version (or an older one) is acknowledged
  unchanged, with the tree's current state for that version. `retry` is repeat-safe; `detach` repeated is
  `no_such_provider` once the first was taken.
- **Late answers from below** (README §8c): an answer that comes after its wait ran out, or after the Provider below
  was detached, is still read: the version it applied is recorded and shown in `policy`; a detaching one stays
  detaching.
- **A lost Provider Worker never loses an answer and never makes a second child.**

## 7. Concurrency

- **Children are made one at a time,** each atomically with its own answer.
- **Judged twice.** A `prov` is judged by the policy when read and again when served.
- **Policy changes apply in version order;** a Provider below is sent one change at a time; after a refusal it is sent
  nothing more until `retry` or the next applied change.
- Answers to different keys come in any order; the same key while the first is still being served waits.

## 8. Lifecycle

- **Creation:** by a System Definition (with an admin end) or by `prov` of `std.provider` under a managed Provider.
- **Inheritance.** A Provider made by `prov` of `std.provider` starts with this Provider's withdrawn types and version,
  receives every later change in version order, and **[v0.1]** inherits `below_wait_ms`.
- **Every Provider of a system is in the managed tree.** A session's Providers are made so
  ([`session.md`](session.md) §1).
- **Withdrawal is committed state,** never a file; a restore brings the policy back with the generation
  (`docs/spec/proposals/package-switch.md` C3).
- **Ending words** (README §6): only the `Stop` notice from the `parent` or `admin` end, or either end given back. It
  ends the Provider once no policy change is still passing, never what it made. A change stops passing once every
  Provider below has answered it, is silent (§4.5) or is detaching. **[v0.1]** A stopping Provider still waits for a
  call below only until it is silent (`below_wait_ms`): a silent Provider below never holds its ending forever; it is
  reported, and detached only as §4.5 says. With `below_wait_ms` off, only an answer or the admin's `detach` lets it end.
- **On ending:** every end goes back to the owner of its other end; children keep running (a child whose management
  end this Provider kept, a `std.provider` child by its `parent`, sees it come back, by its own contract).

## 9. Limits

- **Bounds.** The state stays within the service limit; each request keeps `8 × SMALL` free for its answer; at most 32
  requests are being served at once. Policy changes waiting for the tree below are counted apart, at most 32: a further
  `withdraw`, `allow` or `retry` waits unread, and `prov`, `describe` and `policy` are never held behind them.
- **Paging:** `describe`, `policy` (README §7). `not_applied` holds at most 64 entries, each path at most 16 ids.
- **Versions ahead:** at most 32 versions ahead of any Provider below (`lagging_below`).
- **Lifetime and clean-up.** Policies and grants for the Provider's life; recorded `prov` answers until released or the
  caller's end is given back; a Provider below until its end comes back; a policy change until every Provider below
  not detaching has it. A child's kept spawn end (only when the template names `self`, or `manage` is not granted, §2) until
  the child gives its end back or the Provider ends.
- **Runtimes per user are limited by the backend.** A Provider counts no children; the backend that hosts the runtimes
  ([`sandbox.md`](sandbox.md)) refuses a creation beyond its limit, and that refusal reaches the caller through the
  child's own answer, never through `prov`.

## 10. Examples

A program that holds a provider end `p` and needs its own Sandbox:

```python
key = self.call(ctx, s.p, {"op": "prov", "type": "std.sandbox"}, "prov")
# answered: out == {"ok": {"ep": ref}} -> s.sandbox = P.ep(out["ok"]["ep"])
self.call(ctx, s.sandbox, {"op": "bind", "ws": P.ref(ws_end)}, "bind")   # the Sandbox's own contract, on its handover end
```

A program that was given a Sandbox end at creation skips the `prov` and is otherwise unchanged
(`examples/compositions/script_runner.py` works that way, with no Provider in the system).

---

# Part II: reference implementation

`ConfiguredProvider` over the shared keyed bookkeeping (`keyed.py`). Reusing it does not change the rows below, which
are this executor's own.

## II.1 What it provides

New executors from a policy, and a withdrawal policy passed down a tree of Providers. Usable by any executor (an Agent
for its Sandbox and subagents, the Session Provider for a session's services, a program of its own). Required of
others: a Provider below answers §4.3 `withdraw`/`allow`, §4.4 `retry` and takes `release` and `Stop`; `std.wait` sends `woke`
([`timing.md`](timing.md) Part I) [change 2]; a child type's descriptor is read locally (`info_of`,
`packages.initial_payload`). A child is required to do nothing: nothing is sent on its channels.

## II.2 Message inventory

| In / out | Message | End | Keyed | Answer forms |
|---|---|---|---|---|
| in | `call prov`, `describe` | any end toward a caller | yes | `ok`, `refused` (§5) |
| in | `call withdraw / allow / retry / detach / policy` | `admin` (others: `not_permitted`) | yes | `ok`, `refused` |
| in | `call` of the wrong shape, unknown `op`, too large | any | — | counted; `unknown_op`, `too_large` |
| in | `reply` to a change or `retry` passed down | an end in `below` | yes (ours) | `ok {version, complete?, not_applied?, more?}`, or a refusal |
| in | `woke {id}` [change 2] | a Wait's channel | no (notice) | — |
| in | `reply` matching no call; our own call returned | any | — | counted; settled `refused(returned)` |
| in | `release {below}` | any | no | — |
| in | `Stop` | `parent`, `admin` (others: counted) | no | — |
| in | (no message) the dual of `parent` or `admin` comes back; a Provider below's end comes back | — | — | — |
| in | any other well-formed message, or bytes that are no message | any | — | counted (`keyed.on_other`) |
| out | `reply`; with an `ok` of `prov`, `g` transferred | the caller's end | yes | — |
| out | a child's spawn; its granted ends transferred; its spawn end kept if the template names `self` or fills `manage` without the policy's grant, sent to the caller as `m` if the policy grants `manage`, else given to the child [change 1, 3] | new channels | — | — |
| out | `call withdraw / allow {types, version}`, `call retry {version}`; `Stop` (detach); `release` | an end in `below` | yes / no | — |
| out | spawn of a `std.wait {until_ms, id}`; a Wait's end given back to cancel it [change 2] | new channels | — | `woke {id}` once, unless cancelled |
| out | every end over itself, at the end | each end | — | — |

## II.3 Handlers

Shared rows come from `keyed.py`; `asked` and `answered` are the Provider's hooks. No handler sends, spawns, transfers,
closes or commits.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| H1 [now] | `call` wrong shape / too large / unknown op | `P.is_call`; size; `op ∉ OPS` | `strays += 1` / `answers += too_large / unknown_op` | `keyed.on_call` |
| H2 [now] | `call` with no room, the same key waiting, an earlier key unread | `full` (not counting `passing`), waiting, `out_of_turn` | none; **defer** until room / the first answered / the earlier read | `keyed.on_call` |
| H3 [now] | a policy op through a non-admin end; a request failing its schema | `via ≠ admin`; `Q.well_formed` | `answers += not_permitted / bad_request` | `asked` |
| H4 [now] | `call prov`, key recorded | `(via, key)` in `record` | `answers +=` the recorded answer, or `conflict` | `asked` |
| H5 [now] | `call prov` | `refusal(here=False)` | refused → `answers += refused(why)`; allowed → `provs += job` | `asked`, `refusal` |
| H6 [now] | `call describe` / `policy` | cursor current | `answers +=` one page, or `cursor_stale` | `asked`, `describe`, `policy_page` |
| H7 [now] | `call detach {id}` | a `b` with that `id`, not detaching | `b.detaching = "due"`, `b.detach_job = job`; `changes` trimmed; else `answers += no_such_provider` | `detach` |
| H8 [now] | `call withdraw / allow / retry` while `passing` holds 32 | — | none; **defer** until a `Passing` is answered | `asked` |
| H9 [now] | `call retry {version}` | `version ≤ policy_version` | each `b` not detaching: `refused` at or below it cleared; `partial` at or below it → `retry_due`; `passing += Passing` | `retry` |
| H10 [now] | `call withdraw / allow` | `version` vs `policy_version + 1`; `lagging_below` | gap → `version_gap`; too far ahead → `lagging_below {ids}`; next → `withdrawn`, `policy_version`, `changes += Change`, every `b.refused` cleared, trim, `passing += Passing`; old or equal → `passing += Passing` | `change_policy` |
| H11 [now] | `reply` from below | keyed match | `ok {version}` → `b.version` raised, `refused` cleared, `partial` set or cleared, trim; otherwise `b.refused = {version, reason}`; returned or `b` forgotten → nothing | `answered` |
| H12 [change 2] | `woke {id}` | a `WaitRec` in `waits` with this end and `id` | that `WaitRec` removed; nothing decided here (`ANSWER` and `DETACH` re-check `due_ms`, `timing.md` rule B4). No match: `strays += 1` | `on_woke` (new) |
| H14 [now] | `reply` matching no call | — | `strays += 1` | `keyed.on_reply` |
| H15 [now] | `release {below}` | — | `record` of that end below `below` removed | `on_release` |
| H16 [now] | `Stop` | `via ∈ {parent, admin}` | `stopping = true`; otherwise `strays += 1` | `on_stop` |
| H17 [now] | any other well-formed message; bytes | — | `strays += 1` | `keyed.on_other` |

## II.4 Private state

`ProviderState` over `ServiceState`; at most `bounds.service()`. **Format 6** [changes 1, 2, 3] (5 at `d0172a4`:
`made` removed; `below_wait_ms`, `on_silence`, `waits`, `wait_seq`, `last_spawn_ms`, `max_waits`, `Below.due_ms`,
`Phase.WAKE`, the policy's `manage` added; a format-5 state is refused, not converted).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `phase` | `SERVE \| DETACH \| PASS_ON \| WAKE \| ANSWER \| ENDING \| ENDED` | the control state (II.5) | `ENDING`, `ENDED` ⇒ `stopping` |
| `stopping` | bool | the management right asked to end | never back |
| `grants`, `policies` | creation | what templates may name; what can be made | fixed |
| `parent`, `admin` | Endpoint \| None | the ends `Stop` and policy operations are accepted from | set to None once given back (K) |
| `below_wait_ms`, `on_silence` [change 2] | `int \| null`, 600 000; `"report" \| "detach"`, `"report"` | the wait for a Provider below (README §8b); what a timeout does (§4.5) | fixed; `> 0` when set |
| `waits` [change 2] | list `WaitRec {id, ep, until_ms}` | the tracked Waits (`timing.md` §III.1) | `len ≤ max_waits` |
| `wait_seq`, `last_spawn_ms`, `max_waits` [change 2] | int; int; int (2) | the last Wait id; when the last Wait was spawned; the bound of tracked Waits | only grow; fixed |
| `withdrawn`, `policy_version` | sorted list; int | the withdrawal policy and its version | `policy_version` grows by 1 per applied change |
| `changes` | list `Change{version, op, types}` | the changes some Provider below, not detaching, still lacks | versions consecutive, ending at `policy_version`; ≤ 32 |
| `below` | Endpoint → `Below` | each Provider made here and still held | ids unique; each `version ≤ policy_version` |
| `next_id` | int | the next id | only grows |
| `provs` | list `Job` | `prov` allowed when read, not yet served | < 32 with `answers` |
| `passing` | list `Passing{job, version}` | changes and `retry`s taken, not yet answered | ≤ 32, its own bound |
| `record` | list `Answer` | served `prov`s by `(via, key)` | ≤ 1 per `(via, key)` |
| `next_key`, `calls`, `links`, `answers`, `strays` | as `keyed.py` | our calls below; answers decided in handlers | ≤ 1 call below per `b` |

**`Below`:** `id`; `version` (the highest it applied); `refused: {version, reason} | None`; `partial: {version,
not_applied, more} | None`; `retry_due: int` (0: none); `detaching: None | "due" | "sent"`; `detach_job: Job | None`;
[change 2] `due_ms: int | None` (when the wait for its call below runs out; set in the commit that sends the call,
cleared by H11). **Silent** is derived, not stored: a call out and `now ≥ due_ms`.

What the Provider keeps of what it made is only this: `below` (for `complete`, `detach` and the tree's answers),
`record` (repeats), and a child's spawn end where the operator's template names `self` (a `std.provider` child's
`parent`: the tree ends with its root) or a management end the policy does not grant to the caller. It keeps no count
and no list of children [change 1].

## II.5 State functions

Each state shows what it waits for, what it sends and where it goes. **K** is `upkeep`: the parent or admin end given
back → `stopping` (an observation); a Provider below whose end is gone with no call out forgotten; send owed answers,
`release`, close returned channels. K starts no request. The next state is the pure lookup `next_phase` [change 2], in
this order: `DETACH` (a `b` with `detaching = "due"`, or [change 2] with `on_silence = "detach"` a silent `b` not
detaching), `PASS_ON` (a `b` with something `due`), `WAKE` (`wait_plan` asks for a spawn or a give-back, `timing.md`
§III.1; `dues` are the `due_ms` of calls out not yet past, also when `stopping` [change 4]; stopping with none, every
tracked Wait goes back), `ANSWER` (`passing` and
`tree_settled`, which counts a silent `b` as settled), `ENDING` (`stopping`, `passing` empty, `quiet`), else `SERVE`.
Every state other than `SERVE` ends in `SERVE`.

| State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery (Worker lost) | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 1, 3] | make each allowed child | `provs` (H5), or a change of view | spawn; grants and `g` (and `m` if granted) transferred; the spawn end given to the child unless kept; `reply ok {ep: g, manage?: m}` | K; one commit per job (child, transfers, record, reply) | `next_phase`; rests when `SERVE` | before a job's commit: the job is in committed `provs` (or unread), judged again; after: one child and its answer, never two. `NotHere` before a job's commit = lost before it | `serve`, `provide`, `refusal` |
| `DETACH` [now; change 2] | send `Stop` to each Provider below marked `due`, or silent under `on_silence = "detach"`, with its `detach` answer if an admin asked | a `b` with `detaching = "due"`, or silent with `on_silence = "detach"` | `Stop`; `ok {detached}` | K; one commit | `SERVE` | `due` and `detach_job` are cleared only in the commit that sends: each sent once | `detach_below` |
| `PASS_ON` [now; change 2] | send each Provider below the change or `retry` it lacks, all together, and fix its `due_ms = now + below_wait_ms` | a `b` with something `due` | `withdraw` / `allow` / `retry` calls | K; one commit | `SERVE` | before the commit: nothing sent; sent again; after: each call out once | `pass_on`, `due` |
| `WAKE` [change 2] | keep the Waits: one for the earliest `due_ms`, give back those no longer needed (`timing.md` §III.2, Pattern B) | `wait_plan` asks for a spawn or a give-back | spawn of a `std.wait {until_ms, id}`; transfer of each given-back Wait's end over itself | K; one commit: spawn, transfers, `waits`, `wait_seq`, `last_spawn_ms` | `SERVE` | before the commit: nothing spawned, `WAKE` again; after: the Waits as recorded | `wake_below` (new) |
| `ANSWER` [now; change 2] | answer each `Passing` the tree has settled (a silent `b` in `not_applied` as `"silent"`); trim `changes` | `passing` and `tree_settled` | the `Passing`s' replies | K; one commit | `SERVE` | before the commit: answered again from the same state | `answer`, `outcome`, `trim` |
| `ENDING` [now] | give every end back | `stopping`, nothing passing, `quiet` (no call out that is not silent, no live Wait) | every end over itself | K; one commit | `ENDED`; `SERVE` if work appeared | before the commit: `ENDING` again | `ending`, `give_back` |
| `ENDED` [now] | terminate | no end in view | none | the terminating commit | — | checks again | `ended` |

**`SERVE`.** Per job (popped first; a job whose caller is gone is dropped): `provide` judges again by `refusal` (a
Worker without the descriptor raises `NotHere`); checks every template token outside a `$template` known [change 5] and every named grant held
(`not_granted`); checks the filled initial state with probes (`bad_init`); duplicates each named grant; spawns the
child; duplicates the spawn end as `g`; for a `std.provider` child duplicates again as its admin channel, enters it in
`below` with `id = next_id`, and passes it `withdrawn`, `policy_version`, `below_wait_ms` and `on_silence` [change
2]; transfers the grants to the child and `g` to the caller; [change 1, 3] transfers the spawn end to the caller as
`m` when it filled `manage` and the policy grants it; keeps it when the template names `self` or `manage` is not
granted; otherwise gives it to the child over itself.

**`WAKE`.** One kind of outside work: spawning and giving back Waits (Pattern B, `timing.md` §III.2). It never sends to
a Provider below; reporting a timeout is `ANSWER`'s and a detach `DETACH`'s, both decided from `due_ms` against the
clock. A `woke` after the call was answered changes nothing (H11 cleared `due_ms`).

## II.6 Ends

- **Obtained:** creation fields (`grants`, `parent`, `admin`); each child's spawn end; the parent end of each Wait it spawns [change 2]; each `std.provider`
  child's admin channel (into `below`).
- **Passed:** `g` to the caller; duplicates of grants to a child; a management end `m` to the caller [change 3]; a spawn end not named in the template, to the child
  [change 1].
- **Given back:** the parent or admin end's channel closed once given back (K); every end at `ENDING`; a live Wait's end by `WAKE` (cancel) [change 2]; a woken Wait's channel closed by K.
- **Narrowed:** never; a narrower Provider is another Provider.

## II.7 Lifecycle, timed behaviour, late answers

- **Lifecycle:** Part I §8.
- **Timed behaviour** (Pattern B): one timed setting, `below_wait_ms`. `null`: no wait; only the admin detaches.
  Otherwise each call below gets `due_ms` in the commit that sends it; `WAKE` keeps a Wait for the earliest; a `b`
  whose call is still out at `due_ms` is silent (never before; `timing.md` Part I): `ANSWER` reports it, and `DETACH`
  detaches it only under `on_silence = "detach"`. A `woke` is a wake: both re-check. Stopping, `WAKE` keeps the Wait
  for a call below still out and not yet past its `due_ms` (`ENDING` waits for it to be answered or silent, and only
  that Wait wakes the Provider at its due) [change 4], and gives back every Wait once none is, before `ENDING`.
- **Late answers** (README §8c): an answer from a Provider below after its wait ran out is digested by H11 (version,
  refusal or partial recorded; silent cleared); a detaching `b` stays detaching; the `Passing` already answered
  `complete: false` is not answered again. An answer to a forgotten `b` is read and changes nothing.

## II.8 Replaceability

An independent Provider needs only Part I: `prov` and its refusals, `describe`, the policy operations and their tree
answers, the `Stop` rule, the four events of §4.5. How it splits states, and how it measures the wait, is its own; a Provider below of another implementation must answer `withdraw`/`allow` with `ok {version}`
(with `complete` when it has Providers below of its own) for the tree's answer to be complete.

## II.9 Changes from `d0172a4`

1. **No record of what was made beyond what `complete`, `detach` and clean-up need.** At `d0172a4`, `provide` keeps
   every child's spawn end (unnamed in the state, so unbounded) and `made` counts children (read only by tests). New:
   `provide` gives the spawn end to the child over itself unless the child's initial state names it; `made` removed.
   Tests (`tests/test_provider_reference.py`): `test_a_child_not_naming_self_gets_its_spawn_end_and_the_provider_keeps_none`;
   `test_a_child_that_takes_a_management_end_gets_its_creators_end` (existing) still passes.
2. **A silent Provider below is reported after `below_wait_ms` (Pattern B), detached only by policy.** New creation
   fields `below_wait_ms` (`int | null`), `on_silence`; fields `waits`, `wait_seq`, `last_spawn_ms`, `max_waits`,
   `Below.due_ms`; `Phase.WAKE` with state function `wake_below`; handler `on_woke` (H12); `pass_on` sets `due_ms`;
   `answered` (H11) clears it; `tree_settled` and `outcome` count a silent `b` as settled, `"silent"`; `next_phase`
   and `detach_below` take a silent `b` only under `on_silence = "detach"`; `provide` passes both settings to a
   `std.provider` child; `policy_page` shows `silent`; `describe` shows `timed.below_wait_ms`. Tests:
   `test_a_silent_provider_below_is_reported_not_applied_and_not_detached` (with the Worker lost before and after
   `WAKE`'s commit); `test_on_silence_detach_detaches_a_silent_provider_below`;
   `test_a_late_answer_clears_silent_and_records_the_version`; `test_a_woke_after_the_answer_changes_nothing`;
   `test_below_wait_null_never_reports_silent`; `test_at_most_two_waits_tracked_for_many_calls_below`;
   `test_a_stopping_provider_gives_back_its_waits_and_ends`.

3. **The management end of a `manage` child goes to the caller only when the policy grants it** (changes Part I §2,
   §4.1). At `d0172a4`, `provide` fills `manage` with `self` and keeps the spawn end. New: a policy may carry
   `manage: true` (`Q.well_formed` of policies accepts it); then `provide` transfers that end to the caller,
   `ok {ep: g, manage: m}`; without it the end is kept as at `d0172a4`. Tests:
   `test_a_child_that_takes_a_management_end_gets_its_creators_end` (unchanged: no grant, the Provider keeps it);
   `test_a_policy_granting_manage_gives_the_caller_m_and_keeps_nothing`; `test_a_plain_prov_never_gets_m`;
   `test_a_caller_lent_g_cannot_stop_a_managed_child`.

4. **A stopping Provider never hangs on a silent Provider below** (a gap of change 2, found after the merge). Change 2
   gave back every Wait once `stopping`, while `ENDING` waits for each call below to be answered or silent; silence is
   derived from the clock at a wake, so with the Waits gone a Provider below that never answered held the ending
   forever. Code: `wait_wanted` plans over the dues of calls out also when stopping, and gives every Wait back only
   when stopping with none. Test: `test_a_stopping_provider_waits_for_a_silent_provider_below_only_until_its_due`
   (the change answered with the silent one `not_applied`, no `Stop` sent below, the Provider ended).

5. **Only the executor made now is filled; a `$template` subtree is the next Provider's** (owner's decision, 28
   December; changes Part I §2). At `faebed9`, `policy.fill` and `policy.tokens` resolve and count object tokens at any
   depth, so a template written for a `std.provider` child's own child was filled with this Provider's ends (its
   `self`, `handover` or grants), and its `self` made this Provider keep the spawn end. New: `policy.is_template`,
   `TEMPLATE = "$template"`; `fill` unmarks a `{"$template": value}` subtree one level and keeps `value` as written;
   `tokens` counts nothing inside it; `is_token` counts the marker, so a caller's `def` carrying it is `bad_def`;
   `malformed` refuses a marker beside other keys (`stray_marker`). No state change (a template is data). Tests:
   `tests/test_provider_reference.py::test_a_nested_template_is_not_resolved_and_a_top_level_ref_is`,
   `::test_a_template_marker_beside_other_keys_is_a_malformed_policy`;
   `tests/test_policy.py::test_only_the_executor_made_now_is_filled`.

## II.10 Tests

- **Implementation (Part II):** one test per row of II.3; each state of II.5 with the Worker lost before and after
  each commit: one child per request, each change sent down once, each `at` and `cancel` once; changes 1–5 as listed.
  Existing: `tests/test_provider_reference.py`, `tests/test_core_construction.py`, `tests/test_policy.py`,
  `tests/test_package_lifecycle.py`, `tests/test_core_states.py`.
- **Protocol (Part I only):** a caller written from Part I asks `prov`, delivers `env`, gives `g` back and checks every
  refusal of §5; `describe` across pages; an admin reads `ok {complete, not_applied}`, retries and detaches; an
  independently written Provider with the same messages passes the same tests.
- **Isolation:** every executor example of the other specifications runs with no `std.provider`.
