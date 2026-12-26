# Provider (`std.provider`)

**Status: first design, for approval before any code changes.** It builds on the shared contract in
[`README.md`](README.md). **[now]** is the code at `entelia-sel` `2534320`; **[new]** is proposed. Code references are
to `packages/core/src/entelia_core/provider.py` unless another file is named; `policy.py` is
`packages/core/src/entelia_core/policy.py`, `keyed.py` is `std/src/entelia_std/keyed.py`. Formal names (SEL6, C4.1,
C6.1 E3) are those the code cites; nothing here changes Formal or the Engine.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Provider makes executors for others. A caller asks for a type and the few fields the operator's
  policy lets it choose (`prov`); the Provider spawns the child, gives it the ends the policy names, and gives the caller
  one end toward it, atomically with the answer.
- **Who decides what can be made.** The operator, through the policies fixed at the Provider's creation and the
  withdrawal policy changed through its admin end. The caller decides only the fields the policy marks as overridable.
- **What it does not do.**
  - It does not manage what it made. It keeps the far end of each child's spawn channel, but sends nothing on it,
    never stops a child, and does not count live children [now]. The caller who received the end owns that relation and
    ends it (by the child's own contract, for example a Sandbox's `dispose`).
  - It does not deliver an environment. A child that takes one waits for it on its handover end; the caller delivers it
    (§4.1).
  - It lets no caller name an end. Every end a child gets comes from the policy's template.
  - It runs no backend and makes no outside call.
- **It is never required.** Every other standard executor is used through an end its caller already holds. A caller
  that already holds a Sandbox, Model or Agent end uses it directly and never touches a Provider. A Provider is there
  only when a caller needs a *new* executor it cannot spawn itself, or should not choose freely.
- **What may differ between Providers:** their policies, grants and withdrawal policy; their behaviour is the same.
  [now] none reports what it can make (a caller learns it from a Registry description or from the operator); [new]
  `describe` (§4.2).

## 2. Endpoint

- **Creation fields** (the type's descriptor): `grants` (name → end), `policies` (type → `{init, overrides, all?}`),
  `parent`, `admin`, `withdrawn`, `policy_version`.
- **Obtaining a use end:** a Registry `lookup` of the Provider's entry, a creator's grant, or any end to it.
- **Duplicating:** any end may be duplicated; a duplicate is a use end (§3).
- **Lending:** each `prov` gives the caller one new end, `g`, toward the child, transferred with the `ok`. The child gets
  new duplicates of the grants its template names [now]. A refused `prov` transfers nothing.
- **Template tokens** (never the caller's): `{"$ref": "self"}` the child's end toward this Provider,
  `{"$ref": "grant:<name>"}` a new end to a grant, `{"$ref": "handover"}` the dual of `g` [now].
- **Giving back** (README §6): the caller gives `g` back to the child (it is the child's channel) when done. A caller
  that gives its own end to the Provider back has that channel closed and its records forgotten.

## 3. Authority

| End | What it carries | How it is obtained |
|---|---|---|
| **use end** | `prov`; **[new]** `describe`; the `release` notice | any end to the Provider, and every duplicate |
| **admin end** | `withdraw`, `allow`, `policy`; **[new]** `retry`, `detach` and the `Stop` notice | the creation field `admin`: for a Provider made by a System Definition, the Admin User keeps the dual [now]; for a Provider made by `prov` of `std.provider`, its parent Provider keeps the dual [now]. **A duplicate of it is a use end only:** the right belongs to the one end |
| **parent end** | the `Stop` notice | the creation field `parent`. [new] For a Provider made by `prov` of `std.provider`, the template sets it to `{"$ref": "handover"}`, so whoever holds `g` holds it; [now] a Provider the Session Provider spawns for one session |

- Authority comes from the end a request arrived through [now]. Nothing in `def` can grant anything.
- A policy operation through a use end is `refused(not_permitted)` [new; now `not_admin`].
- **`Stop` needs the management right:** the admin end or the parent end. From a use end it means nothing: [now] left
  unread; [new, approved 27 December] dropped, so the channel can close.
- There is no `narrow`. A narrower Provider is another Provider with fewer policies, made by `prov` of `std.provider`
  under a policy that allows it; it inherits the withdrawal policy (§8).

## 4. Operations

Every service refuses `unknown_op` and `too_large` [now]. **[new]** each request has a schema; a
missing, ill-typed or unknown field is `refused(bad_request)`.

### 4.1 `prov` (any end)

- **Request:** `{op: "prov", type: text, def: map}`. `def` sets only fields the policy for `type` lists in `overrides`
  and the type declares public; it may hold no end, no end token and nothing shaped like an end reference, at any depth
  [now]. **[new]:** `def` optional, default `{}`.
- **What `type` means is judged from committed state [new, decision D2 of 28 December].** The types this Provider may
  make are its committed `policies` (fixed at creation from a plan compiled against the system's lock) less its
  committed `withdrawn` list; a type outside them is refused (`not_allowed`, `withdrawn`) on every Worker alike. A type
  with a policy is served: a Worker that lacks the type's descriptor does not judge the request (it answers nothing,
  and a Worker that has the descriptor serves it). [now] "the type is not known here" is judged by the serving
  Worker's installed packages, so two Workers may answer the same `prov` differently.
- **Answer:** `ok {ep: EndRef}`: the **handover end** `g`, a new end toward the child, transferred to the caller with the
  answer [now].
  - If the child's type takes an environment (`env`), it starts waiting for one on the dual of `g` (E3). The caller
    delivers it with `env {ep}` on `g`, or the child does nothing [now].
  - What the child does with messages on `g` is the child's contract (a Sandbox takes `bind` there, for example).

### 4.2 `describe` (any end) [new]

- **Request:** `{op: "describe", limit?: int, cursor?: text}` (README §7).
- **Answer:** `ok {types: {type: {overrides: {field: schema}}}, withdrawn: [type], version: int, ops: {op: {revision:
  str}}, next?: text}`: what this Provider can make now and what a caller may set, in type order; `ops` gives each
  operation's revision (README §6). `types` is paged; the next page starts after the last type shown. A read; it grants
  nothing.
- **Why:** a caller that holds only the Provider's end, with no Registry description, can learn what to ask. Model has
  `describe` for the same reason (master plan C.4.6).

### 4.3 `withdraw`, `allow` (admin end)

- **Request:** `{op: "withdraw" | "allow", types: [text], version: int ≥ 1}` [now].
- **Rule:** a change applies only as the next version (`version = current + 1`). An older or equal version is
  acknowledged unchanged (a repeat). A later one is `refused(version_gap)`. [new] A change that would put this
  Provider more than 32 versions ahead of a Provider below is `refused(lagging_below {ids})` before anything is
  applied: retry or detach that Provider first.
- **Providers below are numbered [new]:** each Provider made here gets an `id` (an integer from a counter that only
  grows, never reused), shown in `policy`; a Provider deeper down is named by its **path**, the list of ids from here.
- **Answer [new, decision D3 of 28 December]:** `ok {version: int, withdrawn: [text], complete: bool, not_applied?:
  [{path: [int], version: int, reason: text}], more?: bool}`, sent once this Provider has applied the change and
  **every Provider below** that is still held has answered for this version (or is being detached): one answer
  covers the whole tree.
  - `complete: true`: every Provider below that is still held applied it, wholly (each of their answers was itself
    `complete`). It counts only Providers that applied it and those lawfully cut off (detached, and the detach
    finished: the Provider ended and its end came back, §4.3b), which are no longer below. A Provider below that
    refused, is silent or is still detaching keeps it `false` [owner decision of 26 December].
  - `complete: false`: applied here, and by every Provider below not named; `not_applied` names each Provider in the
    tree that did not apply it, with the version it has applied and why: its refusal, `"detaching"`, or a deeper
    Provider's reason passed up with its path prefixed. Cut at 64 entries (`more: true`); `policy` along the path shows
    the rest.
  - **Never `refused` once something was applied:** a refusal below never undoes or hides what was applied above.
  - [now] the answer waits until every Provider below has acknowledged, and a refusal below is ignored and the change
    sent again at once, for ever (P9), so the answer and any `Stop` wait for ever.
- **A withdrawal is complete only when** every Provider below has applied it or has been lawfully cut off (detached
  and ended, §4.3b). It is never complete on a timeout, and a silent Provider below (one that does not answer) is
  waited for; `policy` shows it, and `detach` cuts it off.
- **Effect:** later `prov` of a withdrawn type is refused here. Nothing already made is ended; ends already passed to a
  Provider below (its grants) are not claimed to lose authority because of a withdrawal.

### 4.3a `retry` (admin end) [new, D3]

- **Request:** `{op: "retry", version: int ≥ 1}` (at most the current version).
- **Effect:** each Provider below that refused a version at or below `version` is sent, again and in order, the
  changes it lacks; each that answered `complete: false` is sent `retry {version}` in turn. Providers below that
  applied wholly are not asked.
- **Answer:** as `withdraw` (`ok {version, withdrawn, complete, not_applied?, more?}`), once every Provider asked has
  answered. A repeat asks again; it is harmless.

### 4.3b `detach` (admin end) [new, D3]

- **Request:** `{op: "detach", id: int}`: a Provider directly below.
- **Effect:** this Provider sends that Provider `Stop` through the admin end it holds toward it, and sends it no
  further change. While it is still there it is named in answers and `policy` as `detaching`; once its end has come
  back (it has ended), it is **cut off**: it is forgotten here and no longer holds a withdrawal back. A detached
  Provider ends only by its own contract (once its own changes are answered, §8); executors it made keep running, and
  the ends it was given (its grants) and those it passed on keep working until their holders give them back:
  detachment does not claim to take authority away at once. **Accepting `detach` or sending `Stop` is not
  revocation** [owner decision of 26 December]: until the detach has finished, the Provider is `detaching` and every
  answer covering it says `complete: false`.
- **Answer:** `ok {detached: id}` once `Stop` is sent (the detach is accepted, not finished).

### 4.4 `policy` (admin end)

- **Request:** `{op: "policy"}` [now]; [new] `limit?: int (1..256, default 256)`, `cursor?: text` (README §7).
- **Answer:** [now] `ok {version, withdrawn, subs: [int]}`: the version, the withdrawn types, and the versions the
  Providers below have acknowledged. **[new]** `ok {version, withdrawn, complete: int, subs:
  [{id, version, refused?: {version, reason}, partial?: {version, not_applied, more?}, detaching?: true}], next?}`:
  `complete` is the highest version every Provider below (a detaching one included, at the version it has) has applied wholly, as they last answered (a Provider below
  that completes later is seen after a `retry`); `subs` paged by `id`.

### 4.5 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | recorded `prov` answers below `below` go [now] |
| `Stop` (wire tag `stop`) | the `parent` end [now] or the `admin` end [new] | end this Provider once nothing is passing; from a use end dropped (§3). [new] The parent end given back counts as `Stop`: its holder owns the relation (§8) and ends it so; [new, D3] so does the admin end given back (the Provider above has ended, so no policy change can reach this one any more) |

## 5. Results

A Provider **never answers `uncertain`** (§6), so every `refused` means that nothing was made and nothing changed.

| Operation | Refusal | Meaning |
|---|---|---|
| `prov` | `not_allowed` | no policy for `type`, the type is not known here, `def` is not a map, or `def` sets a field outside `overrides` or the type's public fields, a value either schema refuses, or anything end-like [now]. **[new]:** kept for the type; a `def` problem becomes `bad_def: <field>` naming the field |
| `prov` | `withdrawn` | the type is withdrawn by the operator; judged when read and again when served [now] |
| `prov` | `bad_policy` | the operator's policy for this type is malformed [now] |
| `prov` | `not_granted` | the policy's template names an end this Provider does not hold [now] |
| `prov` | `bad_init` | the child type's descriptor refuses the filled initial state [now] |
| `prov` | `conflict` | the same key with another request [now] |
| `describe` [new] | `bad_request`, `cursor_stale` | a bad `limit` or `cursor`; the policy changed since the cursor was made |
| `withdraw`, `allow` | `not_permitted`, `bad_request`, `version_gap`, [new] `lagging_below {ids}` | through a use end; malformed; a version beyond the next; more than 32 versions ahead of those Providers below. Each means nothing was applied; once applied, the answer is `ok` (§4.3) |
| `retry` [new] | `not_permitted`, `bad_request` | through a use end; `version` not an integer in `1..current` |
| `detach` [new] | `not_permitted`, `bad_request`, `no_such_provider` | through a use end; malformed; no Provider directly below with that `id` (or already detaching) |
| `policy` | `not_permitted`; [new] `bad_request`, `cursor_stale` | through a use end; a bad `limit` or `cursor`; a Provider below added or removed since the cursor |

**What the caller does:**

| Answer | What to do |
|---|---|
| `ok {ep}` | you own the relation to a new child. Deliver its `env` if it takes one. End it by its own contract when done, then give the end back |
| `refused(withdrawn)` | the operator stopped this type. Nothing was made |
| `refused(not_allowed)`, `bad_def` [new] | change the request; nothing was made |
| `refused(not_granted)`, `bad_policy`, `bad_init` | the operator's configuration is wrong; report it. Nothing was made |
| `refused(version_gap)` (admin) | read `policy`, then send the missing versions in order |
| `ok {complete: false, not_applied}` (admin) [new] | applied here and in the rest of the tree; the named Providers did not apply it. Fix their cause and `retry`, or `detach` them; the withdrawal is complete when `policy` (or the answer to `retry`) says so |
| `refused(lagging_below {ids})` (admin) [new] | nothing applied; `retry` or `detach` those Providers, then send the change again |
| `refused(not_permitted)` | you sent a policy operation through a use end. Nothing changed |
| `refused(cursor_stale)` [new] | start `describe` again |

## 6. Effects

- **No outside effect; atomic.** The Provider makes no outside call and has no effect class. A `prov` spawns, transfers
  and answers atomically: there is no moment at which the child exists and the answer is lost.
- **Repeats** (README §1): a served `prov` is recorded by `(end, key)` until released; the same key and request gets the
  recorded answer, with no second child and no second transfer [now]. A policy change repeated
  with its version (or an older one) is acknowledged unchanged, with the tree's current state for that version [new].
  `retry` is repeat-safe (it asks again); `detach` repeated is `no_such_provider` once the first was taken.
- **A lost Provider Worker never loses an answer and never makes a second child:** either the child and its answer both
  happened, or the request is still unread.
- A caller never settles anything with a Provider: no answer is `uncertain`.

## 7. Concurrency

- **Children are made one at a time,** each atomically with its own answer [now].
- **Judged twice.** A `prov` is judged by the policy when read and again when served, so a withdrawal taken in between
  refuses it [now].
- **Policy changes apply in version order;** the answer to each waits for an answer from the whole tree below
  ([new] applied, partly applied, or refused; §4.3). A Provider below is sent one change at a time, in version order;
  [new] after a refusal it is sent nothing more until `retry` or the next applied change.
- Answers to different keys come in any order; the same key while the first is still being served waits.

## 8. Lifecycle

- **Creation:** by a System Definition (with an admin end) or by `prov` of `std.provider` under a managed Provider.
- **Inheritance.** A Provider made by `prov` of `std.provider` starts with this Provider's withdrawn types and version,
  and receives every later change in version order [now].
- **Every Provider of a system is in the managed tree [new].** Session Providers are made so ([`session.md`](session.md)
  §1): a policy change reaches them and their acknowledgement is part of the parent's `ok`. [now: the per-session
  `agents` Provider is spawned by the Session Provider with no `admin` and an empty withdrawn list,
  so it never learns of a withdrawal.]
- **Withdrawal is committed state,** never a file; a restore brings the policy back with the generation
  (`docs/spec/proposals/package-switch.md` C3).
- **Ending words** (README §6): only the `Stop` notice, from the `parent` or [new] the `admin` end, or [new] the parent
  or admin end given back. It ends the Provider once no policy change is still passing, never what it made. It takes
  no `stop` request, `close` or `dispose`. [now] a Provider with no `parent` never ends; [new] its admin end may stop
  it. [new, D3] A change stops passing once every Provider below has answered it (or is detaching), so a refusal below
  no longer keeps a `Stop` waiting; only a Provider below that never answers does, and `detach` releases that wait.
- **On ending:** every end goes back to the owner of its other end [now]. Children keep running.
  A session's Provider ends when the session gives its `g` back ([`session.md`](session.md) §1). A Provider may live as
  long as the system.

## 9. Limits

- **Bounds.** The state stays within the service limit; each request keeps `8 × SMALL` free for its answer
  [now]; at most 32 requests are being served at once; a further request waits
  unread. **[new]** Policy changes waiting for the tree below are counted apart, at most 32: a further `withdraw` or
  `allow` waits unread until one is answered, and `prov`, `describe` and `policy` are never held behind them. [now] the
  changes waiting for the tree count among the 32, so a Provider below that never acknowledges holds every request.
- **`describe` [new]** and **`policy` [new]** are paged as README §7. **`not_applied` [new]** holds at most 64 entries
  (then `more: true`), each path at most 16 ids (a deeper one is cut and `more: true`).
- **Versions ahead [new, D3]:** at most 32 versions ahead of any Provider below (`lagging_below`), so the changes kept
  for Providers below are bounded.
- **Lifetime and clean-up.** Policies and grants for the Provider's life; recorded `prov` answers until released or the
  caller's end is given back; a Provider below until it gives its end back (a detached one too); [new] its refusal or
  partial report until it answers a later change or `retry` wholly, or is gone; a policy change until every Provider below
  has acknowledged it [new; now kept for the Provider's life]; a change still passing is never
  dropped. Each child's spawn end goes when the child gives its end back.
- **Runtimes per user are limited by the backend** (decided 27 December). A Provider counts no children per user or per
  requesting end and has no `limit` in a policy: its count could only be per Provider, and a child that never gives its
  spawn end back would never leave it. The backend that hosts the runtimes (the Sandbox backend,
  [`sandbox.md`](sandbox.md) §7, §9) refuses a creation beyond its limit, and that refusal reaches the caller through the
  child's own answer, never through `prov`.

## 10. Examples

A program that holds a provider end `p` and needs its own Sandbox:

```python
key = self.call(ctx, s.p, {"op": "prov", "type": "std.sandbox", "def": {}}, "prov")
# answered: out == {"ok": {"ep": ref}} -> s.sandbox = P.ep(out["ok"]["ep"])
self.call(ctx, s.sandbox, {"op": "bind", "ws": P.ref(ws_end)}, "bind")   # the Sandbox's own contract, on its handover end
```

A program that was given a Sandbox end at creation skips the `prov` and is otherwise unchanged
(`examples/compositions/script_runner.py` works that way, with no Provider in the system).

---

# Part II: reference implementation

SEL's Provider is `ConfiguredProvider` over the shared keyed bookkeeping (`keyed.py`). Reusing it does not change the
rows and steps below, which are this executor's own.

## II.1 Contracts

- **Provided:** Part I §4 (operations and notices), §5 (results), §2–§3 (ends).
- **Required:**

| Other executor | Its contract | Used for |
|---|---|---|
| a Provider below (`std.provider`) | this file, §4.3 `withdraw` / `allow`; §4.3a `retry`; §4.5 `release` and `Stop` | passing each policy change down; asking again after a refusal or a partial answer (`retry`); ending a detached one (`Stop`, §4.3b) |
| a child type | its package descriptor (`info_of`, `packages.initial_payload`), read locally | `not_allowed`, `bad_init`, whether it takes `env` |
| a child | nothing: nothing is sent on its spawn channel | — |

## II.2 Message inventory

**Received**

| Endpoint | Message | Kind |
|---|---|---|
| any end toward a caller | `call prov`, [new] `call describe` | request |
| same | `call withdraw / allow / policy`, [new] `retry / detach` through `admin` / through another end | request / unauthorized |
| same | `call` with an unknown `op`; not of call shape; too large | unknown op; malformed; too large |
| same | the same `(end, key)` again: while waiting, or after a recorded `prov` | repeat |
| same | `withdraw` / `allow` with an old or equal version | repeat of a change |
| same | `call` with no room, same key waiting, or an earlier key unread | temporarily untakable |
| same | `release {below}` | notice |
| `parent`, `admin` / any other end | `Stop` | notice (authorized / unauthorized) |
| `parent`, [new] `admin` | (no message) the end's dual comes back into the view | [new] counts as `Stop` |
| an end in `below` | `reply` to a change or [new] `retry` passed down: `ok {version}` ([new] with `complete`, `not_applied?`, `more?`), or a refusal | answer |
| an end in `below` | (no message) a Provider below's end comes back (it ended; [new] a detached one is then cut off) | view change |
| any end | `reply` matching no call (a Provider below that has gone, or never asked) | late or uncorrelated answer |
| a channel both of whose ends are ours | our own unread `call` | own call returned |
| any end | other well-formed standard messages | not for this executor |
| any end | bytes that are no standard message | uninterpretable |

**Sent**

| Endpoint | Message |
|---|---|
| the caller's end | `reply`; with an `ok` of `prov`, `g` transferred |
| a new child | its spawn; its granted ends, transferred |
| an end in `below` | `call withdraw / allow {types, version}`; [new] `call retry {version}`; [new] `Stop` (a `detach`); `release {below}` |
| every end (at the end) | the end itself, given back over itself |

## II.3 State schema

`ProviderState` [now, `provider.py:69-85`] over `ServiceState` (`keyed.py:53-60`). The whole state is at most
`bounds.service()`.

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `format` | int | 3 ([new] 4) | state format | — | fixed | — | — |
| `phase` | [now] `OPEN \| ENDED`; [new] `SERVE \| DETACH \| PASS_ON \| ANSWER \| ENDING \| ENDED` | `OPEN` [now] / `SERVE` [new] | control state (II.5) | `ctx.enter` in state functions | — | `ENDING`, `ENDED` ⇒ `stopping` | — |
| `stopping` | bool | false | the management right asked to end | `on_stop`; [new] K (parent or admin end back) | set once | never back | — |
| `grants` | map text → Endpoint | creation | ends the templates may name | — | fixed | each owned | creation |
| `policies` | map type → `{init, overrides, all?}` | creation | what can be made, with which fields | — | fixed | checked when used (`bad_policy`) | creation |
| `parent` | Endpoint \| None | creation | the end `Stop` is accepted from | — | fixed | — | 1 |
| `admin` | Endpoint \| None | creation | the only end policy operations are accepted from | — | fixed | — | 1 |
| `withdrawn` | list text, sorted | creation | types refused | `change_policy` | — | equals the initial set folded with every applied change | state bound |
| `policy_version` | int ≥ 0 | creation | the version of `withdrawn` | `change_policy` | — | grows by 1 per applied change | — |
| `changes` | list `Change` | [] | [now] every change applied here; [new] the changes some Provider below still lacks | `change_policy`; [new] `ANSWER` trims | applied / [new] removed once every Provider below not detaching has it | versions consecutive, ending at `policy_version`; [new] exactly the versions above the lowest `version` among the Providers in `below` not detaching (none when there is none) | [now] unbounded; [new] ≤ 32 (`lagging_below`, §4.3) |
| `below` | [now] map Endpoint → int; [new] map Endpoint → `Below` | {} | each Provider made here and still held: [now] the version it acknowledged; [new] its record | `provide`, `answered`, `PASS_ON`, `DETACH`, K (forget), `closed`, [new] `retry`/`detach` handlers | made / its end comes back (detached or not) and no call to it is out | each `version ≤ policy_version`; ids unique | state bound |
| `next_id` [new] | int | 0 | the next id for a Provider below | `provide` | — | only grows; an id is never reused | — |
| `provs` | list `Job` | [] | `prov` allowed when read, not yet served | `asked`, `SERVE` | handler / served | — | < 32 |
| `passing` | list `Passing` | [] | changes ([new] and `retry`s) taken, not yet answered | `change_policy`, [new] `retry` handler, `ANSWER` | handler / answered once the tree below has answered (D3) | each `version ≤ policy_version` | [new] 32, its own bound, not counted in the shared cap of waiting requests; [now] < 32 within it |
| `record` | list `Answer` | [] | served `prov`s by `(via, key)` | `SERVE`, `on_release`, `closed` | served / released or end back | ≤ 1 per `(via, key)` | state bound |
| `made` | int | 0 | children made (inspection and tests) | `provide` | — | grows | — |
| `next_key`, `calls`, `links`, `answers`, `strays` | as `keyed.py:53-60` | | our calls to Providers below; answers decided in handlers; consumed strays | | | `calls` ⊆ one per Provider below | < 32 |

Records: `Change{version, op, types}`; `Passing{job, version}`; `Job`, `Answer`, `Pending`, `Link` as `keyed.py`.
**`Below` [new, D3]:** `id: int` (from `next_id`); `version: int` (the highest it applied, as it answered);
`refused: {version, reason} | None` (set by a refusal of a change; cleared by its `ok`, by `retry`, or by the next
applied change here); `partial: {version, not_applied (≤ 64 entries, paths ≤ 16), more} | None` (set by an `ok` with
`complete: false`; cleared by an `ok` with `complete: true`); `retry_due: bool` (set by `retry` for a partial one;
cleared in the commit that sends `retry`); `detaching: None | "due" | "sent"` (set `due` by `detach`; `sent` in the
commit that sends `Stop`); `detach_job: Job | None` (the `detach` request, answered in that commit). This replaces the
earlier interim `refused_by` map.
**Ends held outside the state:** each child's spawn end (`provide` transfers only its duplicate `g`), unnamed in the
state and so outside its bound (§9).

## II.4 Handlers

Shared rows come from `keyed.on_call`/`on_reply`/`on_other` (`keyed.py:146-191`). All handlers run in every control
state.

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| README §1 | `call` not of call shape | any | — | any | `P.is_call` false | `strays += 1` | consume | — |
| README §1 | own `call` returned | ours | — | any | matches a call of ours | settled `refused(returned)` (no effect: `answered` reads only `ok`) | consume | `PASS_ON` sends the change again if still behind |
| README §1 | `call` too large / unknown op | any | — | any | size; `op ∉ OPS` | `answers += too_large / unknown_op` | consume | K sends |
| README §1 | `call`, no room / same key waiting / earlier key unread | any | — | any | `full` ([new] not counting `passing`), waiting, `out_of_turn` | none | **defer** until room (an answer sent, a key released); until the first is answered; until the earlier key is read | — |
| §9 [new] | `call withdraw / allow / retry` while `passing` holds 32 | `admin` | admin | any | — | none | **defer** until a `Passing` is answered. With D3 a `Passing` is answered once every Provider below has answered (applied, partly applied or refused) or is detaching, so only a Provider below that never answers keeps it; `detach` of that Provider makes the condition true | — |
| §4.1 | `call prov`, key recorded | any | use | any | `(via, key)` in `record` | `answers +=` the recorded answer, or `conflict` | consume | K sends |
| §4.1 | `call prov`, refused | any | use | any | `refusal` (type, policy, `def`) not None | `answers += refused(reason)` | consume | K sends |
| §4.1 | `call prov`, allowed | any | use | any | `refusal` None | `provs += job` | consume | `SERVE` makes the child |
| §4.2 [new] | `call describe` | any | use | any | `limit`, `cursor` well formed and current | `answers +=` the page, or `bad_request` / `cursor_stale` | consume | K sends |
| §3 | `call withdraw / allow / policy` | not `admin` | — | any | `via ≠ admin` | `answers += not_permitted` [now `not_admin`] | consume | K sends |
| §4.4 | `call policy` | `admin` | admin | any | [new] `limit`, `cursor` well formed and current | `answers += ok {version, withdrawn, subs}` ([new] one page of `below` by `id`, with `complete`; or `bad_request` / `cursor_stale`) | consume | K sends |
| §4.3 | `call withdraw / allow`, malformed or beyond the next version | `admin` | admin | any | types a text list, `version` int ≥ 1; `version ≤ policy_version + 1` | `answers += bad_request / version_gap` | consume | K sends |
| §4.3 [new] | `call withdraw / allow`, the next version, too far ahead | `admin` | admin | any | `version = policy_version + 1`; some `b` in `below`, not detaching, with `version − b.version > 32` | `answers += refused(lagging_below {ids})`; nothing applied | consume | K sends |
| §4.3 | `call withdraw / allow`, the next version | `admin` | admin | any | `version = policy_version + 1`; [new] not too far ahead | `withdrawn`, `policy_version` set; `changes += Change`; `passing += Passing`; [new] every `below[e].refused` cleared (the next change resends what each lacks) | consume | `PASS_ON` passes it down; `ANSWER` answers when the tree has answered |
| §4.3 | `call withdraw / allow`, old or equal version | `admin` | admin | any | `version ≤ policy_version` | `passing += Passing(job, version)` | consume | `ANSWER` answers from the tree's current state |
| §4.3a [new] | `call retry {version}` | `admin` | admin | any | `1 ≤ version ≤ policy_version`, else `bad_request` | for each `b` in `below`, not detaching: `b.refused` with `refused.version ≤ version` → cleared; `b.partial` with `partial.version ≤ version` → `retry_due = true`; `passing += Passing(job, version)` | consume | `PASS_ON` sends what is due; `ANSWER` answers when the tree has answered |
| §4.3b [new] | `call detach {id}` | `admin` | admin | any | a `b` in `below` with that `id` and `detaching = None`, else `bad_request` / `no_such_provider` | `b.detaching = "due"`, `b.detach_job = job` | consume | `DETACH` sends `Stop` and answers in one commit |
| §4.3 | `reply ok {version, complete?, not_applied?, more?}` from below | `below` | — | any | matches our call | `below[to].version = max(…, min(version, policy_version))`; [new] `refused = None`; `complete` false → `partial = {version, not_applied (cut to 64, paths to 16), more}`; true or absent ([now] Providers) → `partial = None` | consume | `PASS_ON`, `ANSWER` |
| §4.3 | `reply` refusal or other from below | `below` | — | any | matches our call | [now] none, so the same change is sent again at once (gap); [new] `below[to].refused = {version of the call, reason}` | consume | [new] `PASS_ON` sends it nothing until `retry` or the next applied change |
| README §1 | `reply` matching nothing | any | — | any | no matching call | `strays += 1` | consume | — |
| §4.5 | `release {below}` | any | any | any | — | `record` of that end below `below` removed | consume | — |
| §4.5 | `Stop` | `parent`, [new] `admin` | management | any | `via ∈ {parent, admin}` | `stopping = true` | consume | `ENDING` when nothing passes |
| §4.5 [new] | (view) the dual of `parent` or `admin` back | — | management | any | — | — (K sets `stopping`) | — | `ENDING` |
| §3 | `Stop` | any other | — | any | — | [new] `strays += 1` | [now] **defer for ever** (`provider.py:185-186`, gap); [new] consume | — |
| — | other well-formed standard message | any | — | any | `well_formed` | [new] `strays += 1` | [now] **defer for ever** (`keyed.py:187-191`, gap); [new] consume | — |
| — | uninterpretable bytes | any | — | any | not well formed | `strays += 1` | consume | — |

Policy changes are decided in the handler [now, `provider.py:158-169`]: a change is state only, and its answer waits in
`passing` until the tree has answered. No handler sends, spawns, transfers or commits: `retry` and `detach` only mark
`Below` records; `DETACH` and `PASS_ON` send.

## II.5 State functions

[now] one state function `serve` (`provider.py:190-206`) makes children, passes policy changes down, detaches, answers
changes, trims and ends, in one activation. [new, README §8a] Control field `phase`, one responsibility per state.
Serving `prov` stays one state: it is the Provider's service.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SERVE` | make each allowed child (`provs`), one per commit | `prov` (handler) | spawn, transfers, `ok {ep: g}` | `DETACH`, `PASS_ON`, `ANSWER`, `ENDING` by guard (d); else stays |
| `DETACH` | detach: `Stop` to each Provider below marked `due`, with its `detach` answer | `detach` (handler) | `Stop`; `ok {detached}` | `SERVE` |
| `PASS_ON` | policy pass-on: send each Provider below the change or `retry` it lacks, all together | an applied change, `retry`, an answer from below | `withdraw`/`allow`/`retry` calls | `SERVE` |
| `ANSWER` | answer each `Passing` the tree has settled; trim `changes` | answers from below, `detach` | the `Passing`s' replies | `SERVE` |
| `ENDING` | give every end back | `stopping ∧ passing empty ∧ quiet` | every end | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

**Bookkeeping K**, at the top of every state function, starting no request: `send_answers` (a commit first when large,
`keyed.py:248-261`); `release_keys`; `close_returned`; [new] the dual of `parent` or `admin` in view → `stopping`
(an observation, like a handler's); [new] a Provider below whose end is gone and that has no call out is forgotten
(a detached one is then cut off).

### `SERVE` [now, `provider.py:190-206`]

1. **Meaning:** make each allowed child.
2. **Precondition:** none beyond committed state.
3. **Guards, in order:** (a) K; (b) `provs` in order, each only if the caller's end is still held; (c) — ; (d) with
   `provs` empty, the first that holds: a `b` with `detaching = "due"` → `DETACH`; a `b` not detaching, still there,
   with no call out, and `retry_due`, or behind (`version < policy_version`) with `refused = None` → `PASS_ON`; a
   `Passing` whose every `b` is settled (below), or a version in `changes` no `b` lacks → `ANSWER`; `stopping ∧
   passing empty ∧ quiet` → `ENDING`.
4. **State read / changed:** `answers`, `provs`, `record`, `below`, `made`, `next_id`.
5. **Channel operations, in order:** K's; per job of `provs` (popped first): `provide` — judged again by `refusal`;
   every template token known and every named grant held (`not_granted`); the filled initial state checked with
   probes (`bad_init`); duplicate each named grant; spawn the child; duplicate the spawn end as `g`; for a
   `std.provider` child duplicate again as its admin channel and enter it in `below` at `policy_version` ([new] with
   `id = next_id`, `next_id += 1`); transfer the grants to the child and `g` to the caller. [new, D2] The type is
   judged by committed `policies` and `withdrawn` (`refusal`); its descriptor is then read from the Worker's package
   set, and a Worker that has none raises `NotHere` here, before this job's commit: nothing of the activation after
   the last commit is kept, and a Worker with the descriptor serves the job. The answer is recorded and sent. A job
   whose caller end is gone is dropped (nobody can read an answer).
6. **Backend operations:** none. `info_of` and `initial_payload` read the local package set (II.6).
7. **Commits:** **one commit per job of `provs`** (`provider.py:194-200`): the first also holds every handler's read;
   each holds one child, its transfers, its record and its reply. The final commit holds the `ctx.enter` of (d).
8. **Next control state:** `DETACH`, `PASS_ON`, `ANSWER`, `ENDING`, or `SERVE`.
9. **Rest / release:** nothing read and nothing to do → Rest (sdk.md §4.3; no external input, so the empty commit is
   made). A Provider waiting for an answer from below rests until it comes; there is no timer (a silent Provider below
   is the admin's to `detach`, never presumed by time).
10. **Recovery:** lost before the first commit: nothing committed; the requests are unread and judged again. Lost after
    the commit of child *k*: children 1..*k*, their transfers, records and replies are committed together; the rest
    wait in the committed `provs` and are served, judged again, by the next Worker. No point exists at which a child
    exists without its record and reply. `NotHere` [new] before a job's commit is the same as a loss before it.

### `DETACH` [new, D3]

(1) Detach the Providers below the admin asked to detach. (2) A `b` with `detaching = "due"`. (3) K; then each such `b`.
(4) `below` (`detaching = "sent"`, `detach_job` answered). (5) `Stop` on `b`'s end; `ok {detached: id}` to
`detach_job`. (6) None. (7) One commit holding every `Stop`, its answer and `detaching = "sent"`, with
`ctx.enter(SERVE)`. (8) `SERVE`. (9) Never rests. (10) `detaching = "due"` and `detach_job` are committed by the
handler and cleared only in the commit that sends the `Stop` and the answer, so each is sent once.

### `PASS_ON` [now, `provider.py:254-265`]

1. **Meaning:** pass policy changes down: each Provider below gets what it lacks, all of them in parallel.
2. **Precondition:** some `b` as `SERVE` (d) names for `PASS_ON`.
3. **Guards:** K; then each `b` not detaching, still there, with no call out: `retry_due` → `retry {version}` (its
   `Passing`'s), `retry_due = false`; else behind and `refused = None` → the next change it lacks [now: also when it
   refused]. A detaching `b` is sent nothing, so it never holds a change back.
4. **State:** `below`, keyed `calls`, `links`, `next_key`.
5. **Channels:** one keyed call per such `b`, sent together (independent requests: their progress is each `b`'s
   record and its pending call).
6. **Backend:** none.
7. **Commits:** one, holding every call with its pending record and `retry_due` cleared, with `ctx.enter(SERVE)`.
8. **Next:** `SERVE`.
9. **Rest:** never.
10. **Recovery:** lost before the commit: no change was sent (a key not committed is reused, so no duplicate key);
    sent again. After: each call out once; its answer is taken by a handler.

### `ANSWER` [new, D3]

1. **Meaning:** answer what the tree has acknowledged, and keep `changes` to what some Provider below still lacks.
2. **Precondition:** as `SERVE` (d) names for `ANSWER`.
3. **Guards:** K; each `Passing` (version `v`) whose every `b` is **settled**: detaching, or with no call out and
   nothing due (caught up, refused, or partial with no retry due); then the trim.
4. **State:** `passing`, `changes`.
5. **Channels:** each such `Passing`'s reply: `complete` = no `b` is detaching or refused, and every `b` has `version ≥
   v` and `partial = None` (only a `b` already forgotten by K, cut off, no longer counts; a detaching `b` keeps it
   `false` until its end has come back); `not_applied` = each detaching `b` (`"detaching"`), each refused `b` (its
   reason), and each entry of each `partial` with `b.id` prefixed to its path, cut at 64 (`more`). [now] a `Passing`
   is answered only when every Provider below has its version.
6. **Backend:** none.
7. **Commits:** one: the replies, the answered `Passing`s removed, and every version ≤ the lowest `version` among the
   Providers in `below` not detaching removed from `changes` (all when there is none), with `ctx.enter(SERVE)`.
8. **Next:** `SERVE`.
9. **Rest:** never.
10. **Recovery:** lost before the commit: no answer sent; answered again from the same state.

### `ENDING` and `ENDED` [now, `provider.py:206-211`]

**`ENDING`.** (1) Give every end back. (2) `stopping ∧ passing empty ∧ quiet`. (3) K; `provs`, `answers` or a call out
→ `SERVE`; else act. (4) `phase`. (5) `give_back` every end. (6) None. (7) One commit with `ctx.enter(ENDED)`.
(8) `ENDED`. (9) Never rests. (10) Lost before the commit: `ENDING` again.

**`ENDED`.** 1. **Meaning:** terminate once no end is held. 2. **Precondition:** `give_back` done. 3. **Guard:**
`ctx.view.endpoints` empty. 4. **State:** none. 5. **Channel operations:** `terminate`. 6. **Backend:** none.
7. **Commits:** the terminating commit, first of its activation. 8. **Next:** none. 9. **Rest** while an end is still in
view. 10. **Recovery:** checks again in the next activation.

## II.6 Backend interface

None. A logical executor. **[new, D2]** which types may be made is committed state: `policies` less `withdrawn`. What a
type needs to be made (public fields, `env`, the initial-state check) comes from its package descriptor (`info_of`,
`provider.py:88-104`), read without the type's code where a descriptor exists; a Worker without the descriptor raises
`NotHere` and never answers for the type. The Engine's per-version Worker credentials make every Worker that serves
the type hold its locked version; without them (`upgrade` deployments) two Workers may read different descriptor
versions during an upgrade, the trust boundary stated in `admin.md` §1.2. [now] "type not known here" (`not_allowed`)
is the serving Worker's package set, so two Workers may judge differently. Nothing read there decides a control
state, a message to another executor, or a widening of an end.

## II.7 Lifetime, clean-up and trust boundaries

| What | Leaves when |
|---|---|
| a recorded `prov` answer | `release` below its key, or the caller's end comes back |
| a `Change` | [new] every Provider below not detaching has acknowledged it (a new Provider below starts from the current `withdrawn`); [now] never |
| a `Passing` | every Provider below has its version; never on a timeout |
| a Provider below | its end comes back (it ended) and no call to it is out |
| `below[e].refused` [new] | `e` answers `ok`, `retry` asks it again, a new change is applied, or `e` is gone |
| `below[e].partial` [new] | `e` answers `complete: true`, or `e` is gone |
| a detached Provider below [new] | its end comes back (it ended) and no call to it is out: then it is cut off |
| a child's spawn end | the child gives its end of that channel back (`close_returned`); otherwise at the Provider's end |

Nothing in flight is dropped. **Bound of `changes` [new]:** a change more than 32 versions ahead of any Provider below
is refused before it applies (`lagging_below`), so `changes` holds at most 32 entries. A refusing Provider below no
longer holds anything: the admin gets `ok {complete: false}` and decides (`retry`, `detach`). Only a Provider below
that never answers keeps a `Passing` open, and the admin's further changes wait unread behind 32 of them; `detach`
ends that wait. Because `passing` has its own bound, it never holds other callers' `prov`, `describe` or the admin's
`policy` read; [now] it shares the cap of 32 and holds them all. **Trust boundary [new]:** a Provider below that
answers `ok` is believed to have applied the change; its code is the standard Provider's, run by Workers the Engine
admits. **Unbounded:** the spawn ends of long-lived children (gap).

## II.8 Traces

```
prov, normal
  1 Caller    asks prov {type: std.sandbox, def: {}}
  2 Provider  handler: allowed -> provs.  SERVE: duplicates grants; spawns child; g = duplicate of the spawn end;
              transfers; records; replies ok {ep: g}; commit
  3 Caller    holds g; asks bind on g (the child's contract)

prov withdrawn between reading and serving
  1 Caller    asks prov {type: t}          handler: allowed -> provs
  2 Admin     asks withdraw {[t], v+1}     (taken in the same activation) handler: applied; passing
  3 Provider  SERVE: refusal again -> refused(withdrawn), recorded; nothing spawned; commit

withdrawal through a tree
  1 Admin     asks withdraw {[t], 4}       P0 handler: applied; passing
  2 P0        PASS_ON: calls P1 withdraw {[t], 4}; commit
  3 P1        applies; no Provider below: answers ok {version: 4}
  4 P0        handler: below[P1] = 4.  ANSWER: replies admin ok {version: 4, withdrawn: [t]}; trims changes to []

a Provider below refuses (partly failed) [new, D3]
  1 Admin     asks withdraw {[t], 5}        P0 handler: applied (version 5); passing
  2 P0        PASS_ON: passes 5 to P1 (id 0) and P2 (id 1)
  3 P1        answers refused(bad_request)  P0 handler: below[P1].refused = {5, bad_request}
  4 P2        applies; its child P3 (id 0) refuses; answers ok {version: 5, complete: false,
              not_applied: [{path: [0], version: 4, reason: bad_request}]}   P0 handler: below[P2].partial = {...}
  5 P0        ANSWER: every Provider below settled: replies admin ok {version: 5, withdrawn, complete: false,
              not_applied: [{path: [0], version: 4, reason: bad_request}, {path: [1, 0], version: 4, reason: bad_request}]}
  6 Admin     (cause fixed) asks retry {5}  P0 PASS_ON: P1's refusal cleared -> sends withdraw 5; P2 retry_due -> sends retry {5}
  7 P1, P2    answer ok {version: 5, complete: true}   P0: replies admin ok {version: 5, complete: true}

a Provider below that never answers, detached [new, D3]
  1 P0        passes 6 to P1; no answer      the admin's answer waits (never on a timeout); policy shows P1 at 5
  2 Admin     asks detach {id: 0}           P0 DETACH: sends Stop to P1; replies ok {detached: 0}; P1 detaching:
              ANSWER: the Passing for 6 is answered ok {complete: false, not_applied: [{path: [0], version: 5, reason: detaching}]}
  3 P1        ends; its end comes back      P0 K: P1 forgotten (cut off); policy complete = 6

stopped
  1 Parent    gives g back (or sends Stop)  K: stopping; ENDING gives back; ENDED terminates

recovered
  1 Caller    asks prov                     Worker lost before the commit: nothing committed
  2 Provider  (next Worker) reads it again; makes one child; replies
```

## II.9 [now] versus [new], and gaps found in the code

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §2: `provider.py:118`, `provider.py:239-249`, `provider.py:3-11`.
- §3: `packages/core/src/entelia_core/definitions.py:172-181`, `provider.py:244-247`, `provider.py:142-143`, `provider.py:143`.
- §4: `keyed.py:158-160`.
- §4.1: `policy.py:105-125`, `provider.py:88-104`, `provider.py:241-252`, `provider.py:231-232`.
- §4.3: `provider.py:158-169`.
- §4.4: `provider.py:144-145`.
- §4.5: `provider.py:177-181`, `std/src/entelia_std/protocol.py:64` (wire tag `stop`), `provider.py:183-187`.
- §5: `provider.py:149-156`, `policy.py:105-125`, `provider.py:156`, `provider.py:216-218`, `policy.py:111`, `provider.py:222-223`, `provider.py:235-238`, `provider.py:134-137`.
- §6: `provider.py:134-137`.
- §7: `provider.py:194-200`, `provider.py:216-218`.
- §8: `provider.py:233`, `provider.py:254-262`, `packages/session/src/entelia_session/provider.py:228`, `keyed.py:296-299`.
- §9: `provider.py:124-125`, `keyed.py:127`, `provider.py:80`.

| # | [now] | [new] |
|---|---|---|
| P1 | no way to ask a Provider what it can make | `describe` (§4.2), paged by README §7 |
| P2 | every `def` problem is `not_allowed` (`policy.py:105-125`) | `bad_def: <field>`; `not_allowed` only for the type |
| P3 | `def` required; a missing `def` is `not_allowed` | `def` optional, default `{}` |
| P4 | a Provider with no `parent` never ends; `Stop` from others stays unread (`provider.py:183-187`) | `Stop` also through `admin`; the parent end given back counts as `Stop`; from a use end dropped (approved 27 December) |
| P5 | requests not typed | a schema per operation, checked in `asked` (`bad_request`) |
| P6 | a policy operation through a use end is `refused(not_admin)` (`provider.py:143`) | `not_permitted` (README §6) |
| P7 | the per-session `agents` Provider is spawned by the Session Provider with only `{init, parent}`: no `admin`, empty `withdrawn` (`packages/session/src/entelia_session/provider.py:228`) | made by `prov` of `std.provider` from a managed Provider, so it inherits and acknowledges the withdrawal policy (§8; [`session.md`](session.md) §1) |
| P8 | `changes` kept for the Provider's life (`provider.py:80`) | trimmed to the versions some Provider below not detaching lacks (II.7) |
| P9 | a refusal from a Provider below is ignored and the same change sent again in the same activation, with no bound (`provider.py:171-175`, `:259-262`) | recorded in `below[e].refused`; not resent until `retry` or the next change; the admin is answered (P12) |
| P10 | any well-formed message without a handler is deferred with no condition (`keyed.py:187-191`) | `strays += 1`, consumed (owner, 27 December) |
| P11 | changes waiting for the tree count among the 32 waiting requests (`keyed.py:127`): a Provider below that never acknowledges holds every caller's `prov` | `passing` has its own bound of 32; only further `withdraw`/`allow` wait |
| P12 | a refusal below keeps the admin's answer and any `Stop` waiting for ever (`provider.py:254-265`) | answered `ok {complete, not_applied, more}` once the tree has answered; never `refused` once applied; `lagging_below` before applying; ids and paths (decision D3, 28 December). This replaces P9's interim |
| P13 | no way to resend to a refusing Provider below, or to cut one off | `retry {version}`, `detach {id}`; the admin end given back counts as `Stop` (D3) |
| P14 | `prov` judged by the Worker's package set (`provider.py:88-104`) | committed `policies` less `withdrawn`; a Worker without the descriptor raises `NotHere` (decision D2, 28 December) |
| P15 | one state function `serve` makes children, passes changes down, detaches, answers changes and ends (`provider.py:190-206`) | `SERVE`, `DETACH`, `PASS_ON`, `ANSWER`, `ENDING`, `ENDED`, one responsibility each (README §8a, 26 December) |

**Gaps found in the code:**

- The session's own `agents` Provider is outside the withdrawal policy (P7).
- Two defers with no condition keep their channel from closing: a `Stop` from a non-parent end (`provider.py:185-186`)
  and every well-formed message without a handler (`keyed.py:187-191`).
- `changes` grows with every policy change for the Provider's life (`provider.py:80`) (P8).
- A Provider below that refuses a change is asked again at once, for ever (P9).
- The Provider holds each child's spawn end (only `g`, its duplicate, is transferred, `provider.py:241-250`). It goes only
  when the child gives its end back. The state does not name these ends, so the state limit does not count them; a
  Provider with many long-lived children holds that many channels, unbounded by any stated limit (README §7).
- `made` counts children; nothing reads it but tests.
- `prov` is judged against the Worker's package set, not committed state (II.6; [new] P14).

## II.10 Tests

**Implementation tests (against Part II).** Existing (`tests/test_core_construction.py`, `tests/test_policy.py`,
`tests/test_package_lifecycle.py`, `tests/test_configurator.py::test_a_repeated_call_acts_once`): a child made with the
ends its template names, once, with a crash after every commit; withdrawal moves one version at a time; acknowledged
once every Provider below has it, with a crash after every commit; a change waits for a Provider below that has not
answered; a session's Provider ends when its session says so; a `prov` withdrawn between reading and service makes
nothing; only public overridable fields with valid values; no end at any depth; delayed provisioning refused and a
restore brings the policy back; sub-providers inherit. New:
- one test per row of II.4 (mutation and disposition; each defer taken once its condition holds);
- `SERVE` with the Worker lost before the first commit and after each child's commit; `PASS_ON`, `DETACH`, `ANSWER`
  and `ENDING` each with the Worker lost before and after its commit: one child per request, each change sent down
  once per committed key; independent changes to several Providers below in one `PASS_ON` commit; `SERVE` sends no
  policy call;
- P8: after 1 000 changes with every Provider below acknowledging, `changes` is empty; with one lagging, it holds only
  the versions it lacks and never 32 or more; once that one is detaching, `changes` is trimmed to what the others lack;
- P9, P12: a Provider below that refuses is not asked again until `retry` or the next change, and the admin is answered
  `ok {complete: false}` naming it by path (also two levels down), never `refused`; a change 33 versions ahead of it is
  `lagging_below` with nothing applied; `retry` resends in order and a `complete: true` answer follows; P13: `detach`
  of a silent Provider below answers the waiting `Passing` (`detaching`, `complete: false`), sends `Stop` once (also
  with the Worker lost before and after that commit), and once its end comes back `policy.complete` reaches the
  version; `complete` is never `true` while a Provider below is refused, silent or detaching (all others applied); a `Stop` to
  a Provider whose Provider below refuses ends it; while 32 `Passing`s wait on a silent Provider, a 33rd `withdraw`
  waits unread but `prov`, `describe` and `policy` from any end are answered; P4: the parent end given back ends the
  Provider; the admin end given back ends a sub-Provider; `Stop` through `admin` ends a root Provider; through a use
  end it is consumed and the channel closes;
- P14: a `prov` of a type without a policy is `not_allowed` on two Workers with different package sets; a type with a
  policy on a Worker without its descriptor commits nothing and is served by another Worker, one child only;
- P10: an `env` sent to a Provider is consumed.

**Protocol conformance (against Part I only).**
- I-1 a caller written from Part I asks `prov`, delivers `env`, gives `g` back, and checks every refusal name of §5;
  P1: `describe` lists exactly the policies and withdrawn types, across pages with `next` iff cut; P2: each bad field is
  named; P6: a policy operation through a use end is `not_permitted`.
- I-3 an independently written Provider with the same messages passes I-1.
- I-5 a caller whose Provider Worker is lost at each commit sees one child and the same answer.
- P7: a withdrawal reaches a session's `agents` Provider before the admin's `ok`, and the `ok` waits while it has
  not answered; if it refuses, the `ok` says `complete: false` and names it.
- P12 (Part I only): a test admin reads `ok {complete, not_applied}`, retries and detaches through Part I alone.

**Isolation.**
- I-2 `provs` served several per commit, or policy changes moved from the handler to the state function: I-1 and the
  package-lifecycle tests pass with no caller change.
- I-4 every executor example of the other specifications runs in a system with no `std.provider`.

---

## Open questions

None. A Provider below that refuses a change was settled by decision D3 of 28 December (§4.3, §4.3a, §4.3b, §8; II.5
`PASS_ON`, `ANSWER`, `DETACH`), and `prov` judged from committed state by D2 (§4.1, II.6).
