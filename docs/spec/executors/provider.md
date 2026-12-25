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
  only when a caller needs a *new* executor it cannot spawn itself, or should not choose freely. This is proved by test
  (Part II §10, I-4).
- **What may differ between Providers:** their policies, grants and withdrawal policy; their behaviour is the same.
  [now] none reports what it can make (a caller learns it from a Registry description or from the operator); [new]
  `describe` (§4.2).

## 2. Endpoint

- **Creation fields** (the type's descriptor): `grants` (name → end), `policies` (type → `{init, overrides, all?}`),
  `parent`, `admin`, `withdrawn`, `policy_version` (`provider.py:118`).
- **Obtaining a use end:** a Registry `lookup` of the Provider's entry, a creator's grant, or any end to it.
- **Duplicating:** any end may be duplicated; a duplicate is a use end (§3).
- **Lending:** each `prov` gives the caller one new end, `g`, toward the child, transferred with the `ok`. The child gets
  new duplicates of the grants its template names [now, `provider.py:239-249`]. A refused `prov` transfers nothing.
- **Template tokens** (never the caller's): `{"$ref": "self"}` the child's end toward this Provider,
  `{"$ref": "grant:<name>"}` a new end to a grant, `{"$ref": "handover"}` the dual of `g` [now, `provider.py:3-11`].
- **Giving back** (README §6): the caller gives `g` back to the child (it is the child's channel) when done. A caller
  that gives its own end to the Provider back has that channel closed and its records forgotten.

## 3. Authority

| End | What it carries | How it is obtained |
|---|---|---|
| **use end** | `prov`; **[new]** `describe`; the `release` notice | any end to the Provider, and every duplicate |
| **admin end** | `withdraw`, `allow`, `policy`; **[new]** the `Stop` notice | the creation field `admin`: for a Provider made by a System Definition, the Admin User keeps the dual [now, `packages/core/src/entelia_core/definitions.py:172-181`]; for a Provider made by `prov` of `std.provider`, its parent Provider keeps the dual [now, `provider.py:244-247`]. **A duplicate of it is a use end only:** the right belongs to the one end (`provider.py:142-143`) |
| **parent end** | the `Stop` notice | the creation field `parent`. [new] For a Provider made by `prov` of `std.provider`, the template sets it to `{"$ref": "handover"}`, so whoever holds `g` holds it; [now] a Provider the Session Provider spawns for one session |

- Authority comes from the end a request arrived through [now]. Nothing in `def` can grant anything.
- A policy operation through a use end is `refused(not_permitted)` [new; now `not_admin`, `provider.py:143`].
- **`Stop` needs the management right:** the admin end or the parent end. From a use end it means nothing: [now] left
  unread; [new, approved 27 December] dropped, so the channel can close.
- There is no `narrow`. A narrower Provider is another Provider with fewer policies, made by `prov` of `std.provider`
  under a policy that allows it; it inherits the withdrawal policy (§8).

## 4. Operations

Every service refuses `unknown_op` and `too_large` [now, `keyed.py:158-160`]. **[new]** each request has a schema; a
missing, ill-typed or unknown field is `refused(bad_request)`.

### 4.1 `prov` (any end)

- **Request:** `{op: "prov", type: text, def: map}`. `def` sets only fields the policy for `type` lists in `overrides`
  and the type declares public; it may hold no end, no end token and nothing shaped like an end reference, at any depth
  [now, `policy.py:105-125`]. **[new]:** `def` optional, default `{}`.
- **Answer:** `ok {ep: EndRef}`: the **handover end** `g`, a new end toward the child, transferred to the caller with the
  answer [now, `provider.py:241-252`].
  - If the child's type takes an environment (`env`), it starts waiting for one on the dual of `g` (E3). The caller
    delivers it with `env {ep}` on `g`, or the child does nothing [now, `provider.py:231-232`].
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

- **Request:** `{op: "withdraw" | "allow", types: [text], version: int ≥ 1}` [now, `provider.py:158-169`].
- **Rule:** a change applies only as the next version (`version = current + 1`). An older or equal version is
  acknowledged unchanged (a repeat). A later one is `refused(version_gap)`.
- **Answer:** `ok {version: int, withdrawn: [text]}`, sent only when **every Provider below** that is still held has
  applied and acknowledged this version: one acknowledgement covers the whole tree [now, `provider.py:254-265`]. A
  withdrawal is **not complete** while any Provider below has not applied it; the answer waits (it is never sent on a
  timeout), and `policy` shows who lags.
- **Effect:** later `prov` of a withdrawn type is refused. Nothing already made is ended.

### 4.4 `policy` (admin end)

- **Request:** `{op: "policy"}`. **Answer:** `ok {version, withdrawn, subs: [int]}`: the version, the withdrawn types,
  and the versions the Providers below have acknowledged [now, `provider.py:144-145`].

### 4.5 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | recorded `prov` answers below `below` go [now, `provider.py:177-181`] |
| `Stop` (wire tag `stop`, `std/src/entelia_std/protocol.py:64`) | the `parent` end [now, `provider.py:183-187`] or the `admin` end [new] | end this Provider once nothing is passing; from a use end dropped (§3). [new] The parent end given back counts as `Stop`: its holder owns the relation (§8) and ends it so |

## 5. Results

A Provider **never answers `uncertain`** (§6), so every `refused` means that nothing was made and nothing changed.

| Operation | Refusal | Meaning |
|---|---|---|
| `prov` | `not_allowed` | no policy for `type`, the type is not known here, `def` is not a map, or `def` sets a field outside `overrides` or the type's public fields, a value either schema refuses, or anything end-like [now, `provider.py:149-156`, `policy.py:105-125`]. **[new]:** kept for the type; a `def` problem becomes `bad_def: <field>` naming the field |
| `prov` | `withdrawn` | the type is withdrawn by the operator; judged when read and again when served [now, `provider.py:156`, `provider.py:216-218`] |
| `prov` | `bad_policy` | the operator's policy for this type is malformed [now, `policy.py:111`] |
| `prov` | `not_granted` | the policy's template names an end this Provider does not hold [now, `provider.py:222-223`] |
| `prov` | `bad_init` | the child type's descriptor refuses the filled initial state [now, `provider.py:235-238`] |
| `prov` | `conflict` | the same key with another request [now, `provider.py:134-137`] |
| `describe` [new] | `bad_request`, `cursor_stale` | a bad `limit` or `cursor`; the policy changed since the cursor was made |
| `withdraw`, `allow` | `not_permitted`, `bad_request`, `version_gap` | through a use end; malformed; a version beyond the next |
| `policy` | `not_permitted` | through a use end |

**What the caller does:**

| Answer | What to do |
|---|---|
| `ok {ep}` | you own the relation to a new child. Deliver its `env` if it takes one. End it by its own contract when done, then give the end back |
| `refused(withdrawn)` | the operator stopped this type. Nothing was made |
| `refused(not_allowed)`, `bad_def` [new] | change the request; nothing was made |
| `refused(not_granted)`, `bad_policy`, `bad_init` | the operator's configuration is wrong; report it. Nothing was made |
| `refused(version_gap)` (admin) | read `policy`, then send the missing versions in order |
| `refused(not_permitted)` | you sent a policy operation through a use end. Nothing changed |
| `refused(cursor_stale)` [new] | start `describe` again |

## 6. Effects

- **No outside effect; atomic.** The Provider makes no outside call and has no effect class. A `prov` spawns, transfers
  and answers atomically: there is no moment at which the child exists and the answer is lost.
- **Repeats** (README §1): a served `prov` is recorded by `(end, key)` until released; the same key and request gets the
  recorded answer, with no second child and no second transfer [now, `provider.py:134-137`]. A policy change repeated
  with its version (or an older one) is acknowledged unchanged.
- **A lost Provider Worker never loses an answer and never makes a second child:** either the child and its answer both
  happened, or the request is still unread.
- A caller never settles anything with a Provider: no answer is `uncertain`.

## 7. Concurrency

- **Children are made one at a time,** each atomically with its own answer [now, `provider.py:194-200`].
- **Judged twice.** A `prov` is judged by the policy when read and again when served, so a withdrawal taken in between
  refuses it [now, `provider.py:216-218`].
- **Policy changes apply in version order;** the answer to each waits for the whole tree below. A Provider below is
  sent one change at a time, in version order.
- Answers to different keys come in any order; the same key while the first is still being served waits.

## 8. Lifecycle

- **Creation:** by a System Definition (with an admin end) or by `prov` of `std.provider` under a managed Provider.
- **Inheritance.** A Provider made by `prov` of `std.provider` starts with this Provider's withdrawn types and version,
  and receives every later change in version order [now, `provider.py:233`, `provider.py:254-262`].
- **Every Provider of a system is in the managed tree [new].** Session Providers are made so ([`session.md`](session.md)
  §1): a policy change reaches them and their acknowledgement is part of the parent's `ok`. [now: the per-session
  `agents` Provider is spawned by the Session Provider with no `admin` and an empty withdrawn list,
  `packages/session/src/entelia_session/provider.py:228`, so it never learns of a withdrawal.]
- **Withdrawal is committed state,** never a file; a restore brings the policy back with the generation
  (`docs/spec/proposals/package-switch.md` C3).
- **Ending words** (README §6): only the `Stop` notice, from the `parent` or [new] the `admin` end, or [new] the parent
  end given back. It ends the Provider once no policy change is still passing, never what it made. It takes no `stop`
  request, `close` or `dispose`. [now] a Provider with no `parent` never ends; [new] its admin end may stop it.
- **On ending:** every end goes back to the owner of its other end [now, `keyed.py:296-299`]. Children keep running.
  A session's Provider ends when the session gives its `g` back ([`session.md`](session.md) §1). A Provider may live as
  long as the system.

## 9. Limits

- **Bounds.** The state stays within the service limit; each request keeps `8 × SMALL` free for its answer
  [now, `provider.py:124-125`]; at most 32 requests are being served at once (`keyed.py:127`); a further request waits
  unread. **[new]** Policy changes waiting for the tree below are counted apart, at most 32: a further `withdraw` or
  `allow` waits unread until one is answered, and `prov`, `describe` and `policy` are never held behind them. [now] the
  changes waiting for the tree count among the 32, so a Provider below that never acknowledges holds every request.
- **`describe` [new]** is paged as README §7.
- **Lifetime and clean-up.** Policies and grants for the Provider's life; recorded `prov` answers until released or the
  caller's end is given back; a Provider below until it gives its end back; a policy change until every Provider below
  has acknowledged it [new; now kept for the Provider's life, `provider.py:80`]; a change still passing is never
  dropped. Each child's spawn end goes when the child gives its end back (Part II §9).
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
| a Provider below (`std.provider`) | this file, §4.3 `withdraw` / `allow`; §4.5 `release` | passing each policy change down |
| a child type | its package descriptor (`info_of`, `packages.initial_payload`), read locally | `not_allowed`, `bad_init`, whether it takes `env` |
| a child | nothing: nothing is sent on its spawn channel | — |

## II.2 Message inventory

**Received**

| Endpoint | Message | Kind |
|---|---|---|
| any end toward a caller | `call prov`, [new] `call describe` | request |
| same | `call withdraw / allow / policy` through `admin` / through another end | request / unauthorized |
| same | `call` with an unknown `op`; not of call shape; too large | unknown op; malformed; too large |
| same | the same `(end, key)` again: while waiting, or after a recorded `prov` | repeat |
| same | `withdraw` / `allow` with an old or equal version | repeat of a change |
| same | `call` with no room, same key waiting, or an earlier key unread | temporarily untakable |
| same | `release {below}` | notice |
| `parent`, `admin` / any other end | `Stop` | notice (authorized / unauthorized) |
| `parent` | (no message) the parent end's dual comes back into the view | [new] counts as `Stop` |
| an end in `below` | `reply` to a change passed down: `ok {version}`, or a refusal | answer |
| any end | `reply` matching no call (a Provider below that has gone, or never asked) | late or uncorrelated answer |
| a channel both of whose ends are ours | our own unread `call` | own call returned |
| any end | other well-formed standard messages | not for this executor |
| any end | bytes that are no standard message | uninterpretable |

**Sent**

| Endpoint | Message |
|---|---|
| the caller's end | `reply`; with an `ok` of `prov`, `g` transferred |
| a new child | its spawn; its granted ends, transferred |
| an end in `below` | `call withdraw / allow {types, version}`; `release {below}` |
| every end (at the end) | the end itself, given back over itself |

## II.3 State schema

`ProviderState` [now, `provider.py:69-85`] over `ServiceState` (`keyed.py:53-60`). The whole state is at most
`bounds.service()`.

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `format` | int | 3 ([new] 4) | state format | — | fixed | — | — |
| `phase` | `OPEN \| ENDED` | `OPEN` | control state | `serve` | — | `ENDED` ⇒ `stopping` | — |
| `stopping` | bool | false | the management right asked to end | `on_stop`; [new] `serve` (parent end back) | set once | never back | — |
| `grants` | map text → Endpoint | creation | ends the templates may name | — | fixed | each owned | creation |
| `policies` | map type → `{init, overrides, all?}` | creation | what can be made, with which fields | — | fixed | checked when used (`bad_policy`) | creation |
| `parent` | Endpoint \| None | creation | the end `Stop` is accepted from | — | fixed | — | 1 |
| `admin` | Endpoint \| None | creation | the only end policy operations are accepted from | — | fixed | — | 1 |
| `withdrawn` | list text, sorted | creation | types refused | `change_policy` | — | equals the initial set folded with every applied change | state bound |
| `policy_version` | int ≥ 0 | creation | the version of `withdrawn` | `change_policy` | — | grows by 1 per applied change | — |
| `changes` | list `Change` | [] | [now] every change applied here; [new] the changes some Provider below still lacks | `change_policy`; [new] `serve` trims | applied / [new] removed once every Provider below has it | versions consecutive, ending at `policy_version`; [new] exactly the versions above `min(below)` (none when `below` is empty) | [now] unbounded; [new] ≤ `passing` (< 32): each such version still has its `Passing` |
| `below` | map Endpoint → int | {} | each Provider made here → the version it acknowledged | `provide`, `answered`, `serve`, `closed` | made / its end comes back | each ≤ `policy_version` | state bound |
| `provs` | list `Job` | [] | `prov` allowed when read, not yet served | `asked`, `serve` | handler / served | — | < 32 |
| `passing` | list `Passing` | [] | changes taken, not yet acknowledged by all below | `change_policy`, `serve` | handler / answered | each `version ≤ policy_version` | [new] 32, its own bound, not counted in the shared cap of waiting requests; [now] < 32 within it |
| `record` | list `Answer` | [] | served `prov`s by `(via, key)` | `serve`, `on_release`, `closed` | served / released or end back | ≤ 1 per `(via, key)` | state bound |
| `made` | int | 0 | children made (inspection and tests) | `provide` | — | grows | — |
| `next_key`, `calls`, `links`, `answers`, `strays` | as `keyed.py:53-60` | | our calls to Providers below; answers decided in handlers; consumed strays | | | `calls` ⊆ one per Provider below | < 32 |
| [new] `refused_by` | map Endpoint → text | {} | a Provider below that refused a change, and why | `answered`; cleared when it acknowledges or a new change is applied | — | keys ⊆ `below` | state bound |

Records: `Change{version, op, types}`; `Passing{job, version}`; `Job`, `Answer`, `Pending`, `Link` as `keyed.py`.
**Ends held outside the state:** each child's spawn end (`provide` transfers only its duplicate `g`), unnamed in the
state and so outside its bound (§9).

## II.4 Handlers

Shared rows come from `keyed.on_call`/`on_reply`/`on_other` (`keyed.py:146-191`). All handlers run in both control
states.

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| README §1 | `call` not of call shape | any | — | any | `P.is_call` false | `strays += 1` | consume | — |
| README §1 | own `call` returned | ours | — | any | matches a call of ours | settled `refused(returned)` (no effect: `answered` reads only `ok`) | consume | `serve` sends the change again if still behind |
| README §1 | `call` too large / unknown op | any | — | any | size; `op ∉ OPS` | `answers += too_large / unknown_op` | consume | `serve` sends |
| README §1 | `call`, no room / same key waiting / earlier key unread | any | — | any | `full` ([new] not counting `passing`), waiting, `out_of_turn` | none | **defer** until room (an answer sent, a key released); until the first is answered; until the earlier key is read | — |
| §9 [new] | `call withdraw / allow` while `passing` holds 32 | `admin` | admin | any | — | none | **defer** until a `Passing` is answered (the tree acknowledges a version). Only the admin's further changes wait; a Provider below that refuses for ever keeps them waiting, shown in `policy` (Open questions) | — |
| §4.1 | `call prov`, key recorded | any | use | any | `(via, key)` in `record` | `answers +=` the recorded answer, or `conflict` | consume | `serve` sends |
| §4.1 | `call prov`, refused | any | use | any | `refusal` (type, policy, `def`) not None | `answers += refused(reason)` | consume | `serve` sends |
| §4.1 | `call prov`, allowed | any | use | any | `refusal` None | `provs += job` | consume | `serve` makes the child |
| §4.2 [new] | `call describe` | any | use | any | `limit`, `cursor` well formed and current | `answers +=` the page, or `bad_request` / `cursor_stale` | consume | `serve` sends |
| §3 | `call withdraw / allow / policy` | not `admin` | — | any | `via ≠ admin` | `answers += not_permitted` [now `not_admin`] | consume | `serve` sends |
| §4.4 | `call policy` | `admin` | admin | any | — | `answers += ok {version, withdrawn, subs}` | consume | `serve` sends |
| §4.3 | `call withdraw / allow`, malformed or beyond the next version | `admin` | admin | any | types a text list, `version` int ≥ 1; `version ≤ policy_version + 1` | `answers += bad_request / version_gap` | consume | `serve` sends |
| §4.3 | `call withdraw / allow`, the next version | `admin` | admin | any | `version = policy_version + 1` | `withdrawn`, `policy_version` set; `changes += Change`; `passing += Passing`; [new] `refused_by` cleared | consume | `serve` passes it down, answers when all have it |
| §4.3 | `call withdraw / allow`, old or equal version | `admin` | admin | any | `version ≤ policy_version` | `passing += Passing(job, version)` | consume | `serve` answers when all have it |
| §4.3 | `reply ok {version}` from below | `below` | — | any | matches our call | `below[to] = max(below[to], min(version, policy_version))`; [new] `refused_by[to]` removed | consume | `serve` passes on, answers |
| §4.3 | `reply` refusal or other from below | `below` | — | any | matches our call | [now] none, so the same change is sent again at once (gap); [new] `refused_by[to] = reason` | consume | [new] `serve` does not resend to it until the next applied change |
| README §1 | `reply` matching nothing | any | — | any | no matching call | `strays += 1` | consume | — |
| §4.5 | `release {below}` | any | any | any | — | `record` of that end below `below` removed | consume | — |
| §4.5 | `Stop` | `parent`, [new] `admin` | management | any | `via ∈ {parent, admin}` | `stopping = true` | consume | `serve` ends when nothing passes |
| §3 | `Stop` | any other | — | any | — | [new] `strays += 1` | [now] **defer for ever** (`provider.py:185-186`, gap); [new] consume | — |
| — | other well-formed standard message | any | — | any | `well_formed` | [new] `strays += 1` | [now] **defer for ever** (`keyed.py:187-191`, gap); [new] consume | — |
| — | uninterpretable bytes | any | — | any | not well formed | `strays += 1` | consume | — |

Policy changes are decided in the handler [now, `provider.py:158-169`]: a change is state only, and its answer waits in
`passing` until the tree has it. No handler sends, spawns, transfers or commits.

## II.5 State functions

### `serve` (OPEN) [now, `provider.py:190-206`]

1. **Meaning:** make each allowed child, pass policy changes down, answer what the tree has acknowledged; end once
   stopping and nothing passes.
2. **Precondition:** `phase = OPEN`.
3. **Guards, in order:** (a) answers decided in handlers; (b) `provs` in order, each only if the caller's end is still
   held; (c) [new] the parent end's dual in view → `stopping`; (d) `pass_on`; (e) keys to release, returned channels;
   (f) the end condition `stopping ∧ passing empty ∧ quiet`.
4. **State read / changed:** `answers`, `provs`, `record`, `below`, `made`, `calls`, `links`, `passing`, [new]
   `changes` (trim), [new] `refused_by`, `stopping`, `phase`.
5. **Channel operations, in order:**
   1. `send_answers`.
   2. Per job of `provs` (popped first): `provide` (below) — judged again by `refusal`; every template token known and
      every named grant held (`not_granted`); the filled initial state checked with probes (`bad_init`); duplicate each
      named grant; spawn the child; duplicate the spawn end as `g`; for a `std.provider` child duplicate again as its
      admin channel and enter it in `below` at `policy_version`; transfer the grants to the child and `g` to the caller.
      The answer is recorded and sent. A job whose caller end is gone is dropped (nobody can read an answer).
   3. `pass_on` (`provider.py:254-265`): forget Providers below that are gone and have no call out; to each behind,
      with no call out, still there and [new] not in `refused_by`, send the next change it lacks; reply to every
      `passing` entry all of them now have; [new] remove from `changes` every version ≤ `min(below)` (all when `below` is
      empty).
   4. `release_keys`; `close_returned`; if the end condition holds, `give_back` every end.
6. **Backend operations:** none. `info_of` and `initial_payload` read the local package set (II.6).
7. **Commits:** `send_answers` may commit first when its answers are large (`keyed.py:248-261`). Then **one commit per
   job of `provs`** (`provider.py:194-200`): the first also holds every handler's read; each holds one child, its
   transfers, its record and its reply. Then the activation's final commit (implicit) holds steps 5.3–5.4; with no
   `provs`, it holds the handlers' reads as well.
8. **Next control state:** `ENDED` if the end condition held in step 5.4; else `OPEN`.
9. **Rest / release:** nothing read and nothing to do → Rest (sdk.md §4.3; no external input, so the empty commit is
   made). A Provider waiting for an answer from below rests until it comes.
10. **Recovery:** lost before the first commit: nothing committed; the requests are unread and judged again. Lost after
    the commit of child *k*: children 1..*k*, their transfers, records and replies are committed together; the rest wait
    in the committed `provs` and are served, judged again, by the next Worker. Lost before the final commit: no change was
    sent down and no `passing` answer sent; the next activation sends them (a key not committed is reused, so no
    duplicate key). No point exists at which a child exists without its record and reply.

### `ended` (ENDED) [now, `provider.py:208-211`]

1. **Meaning:** terminate once no end is held. 2. **Precondition:** `give_back` done. 3. **Guard:** `ctx.view.endpoints`
empty. 4. **State:** none. 5. **Channel operations:** `terminate`. 6. **Backend:** none. 7. **Commits:** the terminating
commit, first of its activation. 8. **Next:** none. 9. **Rest** while an end is still in view. 10. **Recovery:** checks
again in the next activation.

## II.6 Backend interface

None. A logical executor. What a type needs to be made comes from its package descriptor (`info_of`,
`provider.py:88-104`), read without the type's code where a descriptor exists. That read is of the serving Worker's
package set, not committed state: "type not known here" (`not_allowed`) and `bad_init` may differ between Workers with
different package sets (the same trust boundary as `registry.md` II.7 and its open question). Nothing read there
decides a control state, a message to another executor, or a widening of an end.

## II.7 Lifetime, clean-up and trust boundaries

| What | Leaves when |
|---|---|
| a recorded `prov` answer | `release` below its key, or the caller's end comes back |
| a `Change` | [new] every Provider below has acknowledged it (a new Provider below starts from the current `withdrawn`); [now] never |
| a `Passing` | every Provider below has its version; never on a timeout |
| a Provider below | its end comes back (it ended) and no call to it is out |
| `refused_by[e]` [new] | `e` acknowledges, a new change is applied, or `e` is gone |
| a child's spawn end | the child gives its end of that channel back (`close_returned`); otherwise at the Provider's end |

Nothing in flight is dropped. **Bound of `changes` [new]:** each version above `min(below)` still has its `Passing`, and
`passing` holds at most 32, so `changes` holds at most 32 entries. A slow or refusing Provider below can thus hold the
admin's further changes unread at that bound; that is the tree's back-pressure on the admin, never a dropped change.
[new] Because `passing` has its own bound, it never holds other callers' `prov`, `describe` or the admin's `policy`
read; [now] it shares the cap of 32 and holds them all. **Unbounded:** the spawn ends of long-lived children (gap).

## II.8 Traces

```
prov, normal
  1 Caller    asks prov {type: std.sandbox, def: {}}
  2 Provider  handler: allowed -> provs.  serve: duplicates grants; spawns child; g = duplicate of the spawn end;
              transfers; records; replies ok {ep: g}; commit
  3 Caller    holds g; asks bind on g (the child's contract)

prov withdrawn between reading and serving
  1 Caller    asks prov {type: t}          handler: allowed -> provs
  2 Admin     asks withdraw {[t], v+1}     (taken in the same activation) handler: applied; passing
  3 Provider  serve: refusal again -> refused(withdrawn), recorded; nothing spawned; commit

withdrawal through a tree
  1 Admin     asks withdraw {[t], 4}       P0 handler: applied; passing
  2 P0        serve: calls P1 withdraw {[t], 4}; final commit
  3 P1        applies; no Provider below: answers ok {version: 4}
  4 P0        handler: below[P1] = 4.  serve: replies admin ok {version: 4, withdrawn: [t]}; trims changes to []

a Provider below refuses (partly failed)
  1 P0        passes version 5 to P1        P1 answers refused(bad_request)
  2 P0        [new] refused_by[P1] = bad_request; not resent; the admin's answer waits; policy shows subs with 4

stopped
  1 Parent    gives g back (or sends Stop)  serve: stopping; nothing passing: give_back; ENDED.  ended: terminates

recovered
  1 Caller    asks prov                     Worker lost before the commit: nothing committed
  2 Provider  (next Worker) reads it again; makes one child; replies
```

## II.9 [now] versus [new], and gaps found in the code

| # | [now] | [new] |
|---|---|---|
| P1 | no way to ask a Provider what it can make | `describe` (§4.2), paged by README §7 |
| P2 | every `def` problem is `not_allowed` (`policy.py:105-125`) | `bad_def: <field>`; `not_allowed` only for the type |
| P3 | `def` required; a missing `def` is `not_allowed` | `def` optional, default `{}` |
| P4 | a Provider with no `parent` never ends; `Stop` from others stays unread (`provider.py:183-187`) | `Stop` also through `admin`; the parent end given back counts as `Stop`; from a use end dropped (approved 27 December) |
| P5 | requests not typed | a schema per operation, checked in `asked` (`bad_request`) |
| P6 | a policy operation through a use end is `refused(not_admin)` (`provider.py:143`) | `not_permitted` (README §6) |
| P7 | the per-session `agents` Provider is spawned by the Session Provider with only `{init, parent}`: no `admin`, empty `withdrawn` (`packages/session/src/entelia_session/provider.py:228`) | made by `prov` of `std.provider` from a managed Provider, so it inherits and acknowledges the withdrawal policy (§8; [`session.md`](session.md) §1) |
| P8 | `changes` kept for the Provider's life (`provider.py:80`) | trimmed to the versions some Provider below lacks (II.7) |
| P9 | a refusal from a Provider below is ignored and the same change sent again in the same activation, with no bound (`provider.py:171-175`, `:259-262`) | recorded in `refused_by`; not resent until the next change; the admin's answer keeps waiting |
| P10 | any well-formed message without a handler is deferred with no condition (`keyed.py:187-191`) | `strays += 1`, consumed (owner, 27 December) |
| P11 | changes waiting for the tree count among the 32 waiting requests (`keyed.py:127`): a Provider below that never acknowledges holds every caller's `prov` | `passing` has its own bound of 32; only further `withdraw`/`allow` wait |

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
- `prov` is judged against the Worker's package set, not committed state (II.6).

## II.10 Tests

**Implementation tests (against Part II).** Existing (`tests/test_core_construction.py`, `tests/test_policy.py`,
`tests/test_package_lifecycle.py`, `tests/test_configurator.py::test_a_repeated_call_acts_once`): a child made with the
ends its template names, once, with a crash after every commit; withdrawal moves one version at a time; acknowledged
once every Provider below has it, with a crash after every commit; a change waits for a Provider below that has not
answered; a session's Provider ends when its session says so; a `prov` withdrawn between reading and service makes
nothing; only public overridable fields with valid values; no end at any depth; delayed provisioning refused and a
restore brings the policy back; sub-providers inherit. New:
- one test per row of II.4 (mutation and disposition; each defer taken once its condition holds);
- `serve` with the Worker lost before the first commit, after each child's commit, and before the final commit: one
  child per request, each change sent down once per committed key;
- P8: after 1 000 changes with every Provider below acknowledging, `changes` is empty; with one lagging, it holds only
  the versions it lacks and never 32 or more;
- P9: a Provider below that refuses is not asked again until the next change; while 32 changes wait on it, a 33rd
  `withdraw` waits unread but `prov`, `describe` and `policy` from any end are answered; P4: the parent end given back ends the
  Provider; `Stop` through `admin` ends a root Provider; through a use end it is consumed and the channel closes;
- P10: an `env` sent to a Provider is consumed.

**Protocol conformance (against Part I only).**
- I-1 a caller written from Part I asks `prov`, delivers `env`, gives `g` back, and checks every refusal name of §5;
  P1: `describe` lists exactly the policies and withdrawn types, across pages with `next` iff cut; P2: each bad field is
  named; P6: a policy operation through a use end is `not_permitted`.
- I-3 an independently written Provider with the same messages passes I-1.
- I-5 a caller whose Provider Worker is lost at each commit sees one child and the same answer.
- P7: a withdrawal reaches a session's `agents` Provider before the admin's `ok`, and the `ok` waits while it lags.

**Isolation.**
- I-2 `provs` served several per commit, or policy changes moved from the handler to the state function: I-1 and the
  package-lifecycle tests pass with no caller change.
- I-4 every executor example of the other specifications runs in a system with no `std.provider`.

---

## Open questions

- **A Provider below that refuses a change** (P9). **Interim design:** the refusal is recorded in `refused_by`, the
  change is not resent until the next applied change, the admin's answer waits (shown in `policy` as a lagging `subs`
  version), and `passing` has its own bound of 32 so only the admin's further changes wait, never `prov`, `describe`
  or `policy` (§9, II.4). A `Stop` also waits, since the Provider ends only once nothing is passing. Should the admin
  instead get an answer naming the refusing Provider (applied here, not complete below; a new refusal or answer
  field), and may `Stop` end a Provider whose changes are refused below?
- **`prov` judged by the Worker's package set** (II.6): the same question as `registry.md`.
