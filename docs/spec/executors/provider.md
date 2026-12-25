# Provider (`std.provider`)

**Status: first design, for approval before any code changes.** It builds on the shared contract in
[`README.md`](README.md). **[now]** is the code at `entelia-sel` `2534320`; **[new]** is proposed. Code references are
to `packages/core/src/entelia_core/provider.py` unless another file is named; `policy.py` is
`packages/core/src/entelia_core/policy.py`, `keyed.py` is `std/src/entelia_std/keyed.py`. Formal names (SEL6, C4.1,
C6.1 E3) are those the code cites; nothing here changes Formal or the Engine.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it does.** A Provider makes executors for others. A caller asks for a type and the few fields the operator's
  policy lets it choose (`prov`); the Provider spawns the child in one commit, gives it the ends the policy names, and
  gives the caller one end toward it.
- **Who decides what can be made.** The operator, through the policies fixed at the Provider's creation and the
  withdrawal policy changed through its admin end. The caller decides only the fields the policy marks as overridable.
- **What it does not do.**
  - It does not manage what it made. It keeps the far end of each child's spawn channel, but sends nothing on it,
    never stops a child, and does not count live children [now]. The caller who received the end owns that relation and ends it (by the child's own contract, for example a
    Sandbox's `dispose`).
  - It does not deliver an environment. A child that takes one waits for it on its handover end; the caller delivers it
    (§3.1).
  - It lets no caller name an end. Every end a child gets comes from the policy's template.
  - It runs no backend and makes no outside call.
- **It is never required.** Every other standard executor is used through an end its caller already holds. A caller
  that already holds a Sandbox, Model or Agent end uses it directly and never touches a Provider. A Provider is there
  only when a caller needs a *new* executor it cannot spawn itself, or should not choose freely. This is proved by test
  (Part II §9, I-4).

## 2. Ends and authority

| End | What it carries | How it is obtained | A duplicate of it |
|---|---|---|---|
| **use end** | `prov`; **[new]** `describe` | from a Registry `lookup` of the Provider's entry, from a creator's grant, or as any end to it | a use end too |
| **admin end** | `withdraw`, `allow`, `policy`; **[new]** the `Stop` notice | the field `admin` at creation: for a Provider made by a System Definition, the Admin User keeps the dual [now, `packages/core/src/entelia_core/definitions.py:172-181`]; for a Provider made by `prov` of `std.provider`, its parent Provider keeps the dual (`below`) [now, `provider.py:244-247`] | **a use end only.** The right is bound to the one end in state (`admin`, `provider.py:142-143`) |
| **parent end** | the `Stop` notice | the field `parent` at creation. [new] For a Provider made by `prov` of `std.provider`, the template sets it to `{"$ref": "handover"}`, so whoever holds `g` (§3.1) holds it; [now] a Provider the Session Provider spawns for one session | nothing beyond a use end |

- **`Stop` needs the management right:** the admin end or the parent end. From a use end it means nothing: [now]
  left unread; [new, approved 27 December] counted in `strays` and dropped, so the channel can close.

- Authority comes from the end a request arrived through [now]. Nothing in `def` can grant anything.
- There is no `narrow`. A narrower Provider is another Provider with fewer policies, made by `prov` of `std.provider`
  under a policy that allows it; it inherits the withdrawal policy (§5).

## 3. Operations

A Provider **never answers `uncertain`**: it makes no outside call, and `prov` spawns, transfers and answers in one
commit. So `refused` always means that nothing was made and nothing changed. Requests every service refuses:
`unknown_op`, `too_large` [now, `keyed.py:158-160`].

### 3.1 `prov` (any end)

- **Request:** `{op: "prov", type: text, def: map}`. `def` sets only fields the policy for `type` lists in `overrides`
  and the type declares public; it may hold no end, no end token and nothing shaped like an end reference, at any depth
  [now, `policy.py:105-125`]. **[new]:** `def` optional, default `{}`.
- **Result:** `ok {ep: EndRef}`: the **handover end** `g`, a new end toward the child, transferred to the caller in the
  answering commit [now, `provider.py:241-252`].
  - If the child's type takes an environment (`env`), it starts waiting for one on the dual of `g` (E3). The caller
    delivers it with `env {ep}` on `g`, or the child does nothing [now, `provider.py:231-232`].
  - What the child does with messages on `g` is the child's contract (a Sandbox takes `bind` there, for example).
- **Refusals [now]:**

  | Reason | Meaning |
  |---|---|
  | `not_allowed` | no policy for `type`, the type is not known here, `def` is not a map, or `def` sets a field outside `overrides` or the type's public fields, a value either schema refuses, or anything end-like [now, `provider.py:149-156`, `policy.py:105-125`] |
  | `withdrawn` | the type is withdrawn by the operator; judged when read and again when served [now, `provider.py:156`, `provider.py:216-218`] |
  | `bad_policy` | the operator's policy for this type is malformed [now, `policy.py:111`] |
  | `not_granted` | the policy's template names an end this Provider does not hold [now, `provider.py:222-223`] |
  | `bad_init` | the child type's descriptor refuses the filled initial state [now, `provider.py:235-238`] |
  | `conflict` | the same key with another request [now, `provider.py:134-137`] |

  **[new]:** `not_allowed` keeps its meaning for the type; a `def` problem becomes `bad_def: <field>` naming the field,
  so a caller knows what to change. Both mean nothing was made.
- **Repeat:** the recorded answer, no second child and no second transfer [now, `provider.py:134-137`]; recorded by
  `(end, key)` until released.
- **Effect class:** logical, atomic. "There is no state where the child exists and the answer is lost."

### 3.2 `describe` (any end) [new]

- **Request:** `{op: "describe", limit?: int, cursor?: text}` (README §7).
- **Result:** `ok {types: {type: {overrides: {field: schema}}}, withdrawn: [type], version: int, ops: {op: {revision:
  str}}, next?: text}`: what this Provider can make now and what a caller may set, in type order; `ops` gives each
  operation's revision (README §6). `next` is present if and only if `types` was cut; pass it as `cursor` for the
  next page, which starts after the last type shown. A cursor carries `version`; after a policy change it is
  `refused(cursor_stale)` and the caller starts again. A read; it grants nothing.
- **Why:** a caller that holds only the Provider's end, with no Registry description, can learn what to ask. Model has
  `describe` for the same reason (master plan C.4.6).
- **Refusals:** `bad_request` (a bad `limit` or `cursor`), `cursor_stale`; otherwise none beyond the shared ones.

### 3.3 `withdraw`, `allow` (admin end)

- **Request:** `{op: "withdraw" | "allow", types: [text], version: int ≥ 1}` [now, `provider.py:158-169`].
- **Rule:** a change applies only as the next version (`version = current + 1`). An older or equal version is
  acknowledged unchanged (a repeat). A later one is `refused(version_gap)`: read `policy` and send what is missing.
- **Result:** `ok {version: int, withdrawn: [text]}`, sent only when **every Provider below** that is still held has
  applied and acknowledged this version: one acknowledgement covers the whole tree [now, `provider.py:254-265`]. A
  withdrawal is **not complete** while any Provider below has not applied it; the answer waits (it is never sent on a
  timeout), and `policy` shows who lags.
- **Refusals:** `not_permitted` [new; now `not_admin`, `provider.py:143`], `bad_request`, `version_gap`.
- **Effect:** later `prov` of a withdrawn type is refused. Nothing already made is ended.

### 3.4 `policy` (admin end)

- **Request:** `{op: "policy"}`. **Result:** `ok {version, withdrawn, subs: [int]}`: the version, the withdrawn types,
  and the versions the Providers below have acknowledged [now, `provider.py:144-145`]. **Refusal:** `not_permitted`.

### 3.5 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | recorded `prov` answers below `below` go [now, `provider.py:177-181`] |
| `Stop` (wire tag `stop`, `std/src/entelia_std/protocol.py:64`) | the `parent` end [now, `provider.py:183-187`] or the `admin` end [new] | end this Provider once nothing is passing; from a use end dropped (§2). [new] The parent end given back counts as `Stop`: its holder owns the relation (§6) and ends it so |

## 4. Capabilities

- [now] none reported; a caller learns what can be made from a Registry description or from the operator.
- [new] `describe` (§3.2). Providers differ only in their policies, grants and withdrawal policy; their behaviour is the
  same.

## 5. Guarantees and limits

- **One child a commit**, each answered in its own commit [now, `provider.py:194-200`].
- **Judged twice.** A `prov` is judged by the committed policy when read and again when served, so a withdrawal read
  in between refuses it [now, `provider.py:216-218`].
- **Withdrawal is committed state**, never a file; a restore brings the policy back with the generation
  (`docs/spec/proposals/package-switch.md` C3).
- **Inheritance.** A Provider made by `prov` of `std.provider` starts with this Provider's withdrawn types and version,
  and receives every later change in version order [now, `provider.py:233`, `provider.py:254-262`].
- **Every Provider of a system is in the managed tree [new].** It is made by the System Definition (with an admin
  end) or by `prov` of `std.provider` under a managed Provider. Session Providers are made so
  ([`session.md`](session.md) §1, §3.1): a policy change reaches them and their acknowledgement is part of the
  parent's `ok`. [now: the per-session `agents` Provider is spawned by the Session Provider with no `admin` and an
  empty withdrawn list, `packages/session/src/entelia_session/provider.py:228`, so it never learns of a withdrawal.]
- **Bounds.** The state stays within the service limit; each request keeps `8 × SMALL` free for its answer
  [now, `provider.py:124-125`]; recorded answers go with released keys or a closed end.
- **Lifetime and clean-up.** Policies and grants for the Provider's life; recorded `prov` answers until released or
  the caller's end closes; a Provider below until it gives its end back. `changes` [now: for the Provider's life,
  `provider.py:80`]; [new] a change goes once every Provider below has acknowledged it (a new one starts from the
  current `withdrawn`), and a change still passing is never dropped. Each child's spawn end goes when the child
  gives its end back (Gaps). A Provider may live as long as the system; its normal ending is `Stop` (§3.5), which
  ends no child. A session's Provider ends when the session gives its `g` back ([`session.md`](session.md) §1).
- **Runtimes per user are limited by the backend** (decided 27 December). A Provider counts no children per user
  or per requesting end and has no `limit` in a policy: its count could only be per Provider, and a child that never
  gives its spawn end back would never leave it. The backend that hosts the runtimes (the Sandbox backend,
  [`sandbox.md`](sandbox.md) §5.3) refuses a creation beyond its limit, and that refusal reaches the caller through
  the child's own answer, never through `prov`.

## 6. Failure and recovery as the caller sees it

| Answer | What to do |
|---|---|
| `ok {ep}` | you own the relation to a new child. Deliver its `env` if it takes one. End it by its own contract when done, then give the end back |
| `refused(withdrawn)` | the operator stopped this type. Nothing was made |
| `refused(not_allowed)`, `bad_def` [new] | change the request; nothing was made |
| `refused(not_granted)`, `bad_policy`, `bad_init` | the operator's configuration is wrong; report it. Nothing was made |
| `refused(version_gap)` (admin) | read `policy`, then send the missing versions in order |
| `refused(not_permitted)` | you sent a policy operation through a use end. Nothing changed |

- A lost Provider Worker never loses an answer and never makes a second child: either the commit with the spawn and the
  answer happened, or the request is still unread.
- A caller never settles anything with a Provider: no answer is `uncertain`.

## 7. Endpoint rules

- **Lending:** each `prov` gives the caller one new end, `g`, toward the child. The child gets new duplicates of the
  grants its template names [now, `provider.py:239-249`]. A refused `prov` transfers nothing.
- **Template tokens** (never the caller's): `{"$ref": "self"}` the child's end toward this Provider,
  `{"$ref": "grant:<name>"}` a new end to a grant, `{"$ref": "handover"}` the dual of `g` [now, `provider.py:3-11`].
- **Giving back:** the caller gives `g` back to the child (it is the child's channel) when done. A caller gives its own
  end to the Provider back by `transfer(e, e)`; the Provider then closes that channel and forgets its records.
- **Ending words** (README §6): a Provider accepts only the `Stop` notice, from its `parent` or [new] `admin` end;
  it ends the executor once nothing is passing, never what it made. It takes no `stop` request, `close` or `dispose`.
- **On `Stop`:** every end goes back to the owner of its other end [now, `keyed.py:296-299`].

## 8. Use with no Agent

A program that holds a provider end `p` and needs its own Sandbox:

```python
key = self.call(ctx, s.p, {"op": "prov", "type": "std.sandbox", "def": {}}, "prov")
# answered: out == {"ok": {"ep": ref}} -> s.sandbox = P.ep(out["ok"]["ep"])
self.call(ctx, s.sandbox, {"op": "bind", "ws": P.ref(ws_end)}, "bind")   # the Sandbox's own contract, on its handover end
```

A program that was given a Sandbox end at creation skips the `prov` and is otherwise unchanged
(`examples/compositions/script_runner.py` works that way, with no Provider in the system).

---

# Part II: internal design

## 1. State

`ProviderState` [now, `provider.py:69-85`], over the keyed bookkeeping of `ServiceState` (`keyed.py:53-60`).

| Field | Type | Meaning and invariant |
|---|---|---|
| `format` | `int = 3` | state format |
| `phase` | `OPEN \| ENDED` | control state |
| `stopping` | `bool` | `Stop` read from `parent` or [new] `admin` |
| `grants` | `map[text, Endpoint]` | ends the templates may name; fixed at creation |
| `policies` | `map[type, {init, overrides, all?}]` | fixed at creation; each checked when used (`bad_policy`) |
| `parent` | `Endpoint \| None` | `Stop` is accepted from it and [new] from `admin` |
| `admin` | `Endpoint \| None` | the only end policy operations are accepted from |
| `withdrawn` | `list[text]` (sorted) | types refused; equals the fold of `changes` over the initial set |
| `policy_version` | `int ≥ 0` | the version of `withdrawn`; equals the last change's version |
| `changes` | `list[Change{version, op, types}]` | [now] every change applied here; [new] those some Provider below has not acknowledged; versions consecutive |
| `below` | `map[Endpoint, int]` | Providers made here → the version each acknowledged; each `≤ policy_version` |
| `provs` | `list[Job]` | allowed when read, not yet served |
| `passing` | `list[Passing{job, version}]` | changes applied, not yet acknowledged by all below |
| `record` | `list[Answer]` | served `prov`s by `(via, key)`, until released or the end closes |
| `made` | `int` | children made (a counter for tests and inspection) |

- **Initial states:** defaults, except `grants`, `policies`, `parent`, `admin`, `withdrawn`, `policy_version`
  (`provider.py:118`).
- **Rest:** `OPEN`, `provs` and `answers` empty; `passing` may wait for an answer from below; no Worker is held.
- **Termination:** `ENDED` once `stopping`, nothing `passing` and `quiet` (`provider.py:204-206`); terminates when it
  holds no end (`provider.py:208-211`). [now] a Provider with no `parent` never ends; [new] its admin end may stop it.

## 2. Handlers

| Message | Accept | Refuse (answer later) | Defer |
|---|---|---|---|
| `call` (shared, `keyed.py:147-166`) | into `asked` | `too_large`, `unknown_op` | no room; same `(via, key)` waiting; earlier key unread |
| `prov` in `asked` (`provider.py:133-141`) | allowed → `provs` | a recorded key: its answer, or `conflict`; any `refusal` reason | — |
| `withdraw` / `allow` | through `admin`: applied if next version, then `passing` | `not_permitted` [new; now `not_admin`], `bad_request`, `version_gap` | — |
| `policy` | through `admin`: answered from state | `not_permitted` [new; now `not_admin`] | — |
| `reply` (`provider.py:171-175`) | an acknowledgement from below raises `below[to]` | — | — |
| `release` | drops records of that end below `below` | — | — |
| `Stop` | from `parent` or [new] `admin`, or [new] the parent end given back: `stopping = True` | [new] from a use end: `strays`, dropped | [now] from any other end: unread |

Policy changes are decided in the handler [now, `provider.py:158-169`]: a change is state, and its answer waits in
`passing` until the tree has it.

## 3. Transitions and control states

**`serve` (OPEN)** [now, `provider.py:190-206`]:

1. Send answers decided in handlers.
2. For each job in `provs`, in order: if the caller's end is still held, `provide` (§3.1 of this part below), record and
   reply; **commit**. One child a commit.
3. `pass_on`: forget Providers below that are gone; send each one behind the next change it lacks (one call at a time per
   Provider); answer every `passing` change all of them now have.
4. Release keys, close returned channels; if stopping and nothing is passing, give every end back and enter `ENDED`.

**`provide`** [now, `provider.py:213-252`], inside one commit:
- *Guard:* `refusal` again (withdrawn since read); every template token known and every named grant held.
- *Check:* the filled initial state against the type's descriptor, with probes for ends (`bad_init`).
- *Sends:* duplicate each named grant; spawn the child; duplicate the spawn end as `g` (the next channel); for a
  `std.provider` child, duplicate again as its admin channel and enter it in `below`; transfer the grants to the child and
  `g` to the caller.
- *Postcondition:* the child exists with exactly the template's ends; the caller holds `g`; the answer is recorded.

**`ended` (ENDED):** terminate when no end is held.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `grants` | yes | a duplicate per child that names it | at the end |
| `admin`, `parent` | yes | never | at the end |
| `below` | the admin channel of each Provider made here | never | when that Provider gives its end back, or at the end |
| each child's spawn end | yes, unused, while the child lives | its duplicate `g`, to the caller | closed when the child gives its end of that channel back, e.g. as it ends (`keyed.py:268-285`); otherwise at the Provider's end |

## 5. Backend contract

None. A logical executor. What a type needs to be made comes from its package descriptor (`info_of`,
`provider.py:88-104`), read without the type's code where a descriptor exists.

## 6. Worker realization

No outside call. Handlers fill `provs`; their effect is committed with the first `provide` commit of the activation.
- Lost before that commit: nothing is committed; the requests are unread and the next Worker reads them again.
- Lost after the commit of child *k*: children 1..*k*, their transfers, records and replies are committed together; the
  rest wait in the committed `provs` and are served, judged again, by the next Worker.
- There is no point at which a child exists without its record and its reply.

## 7. Traces

```
prov, normal
  1 Caller    asks prov {type: std.sandbox, def: {}}
  2 Provider  reads; allowed -> provs
              duplicates grants; spawns child; g = duplicate of the spawn end; transfers; records; answers ok {ep: g}   (one commit)
  3 Caller    reads; holds g; asks bind on g (the child's contract)

prov withdrawn between reading and serving
  1 Caller    asks prov {type: t}           Provider reads; allowed -> provs
  2 Admin     asks withdraw {[t], v+1}      (read in the same activation) applied; passing
  3 Provider  serves: refusal again -> refused(withdrawn); nothing spawned

withdrawal through a tree
  1 Admin     asks withdraw {[t], 4}        P0 applies; passing
  2 P0        asks P1 withdraw {[t], 4}     P1 applies; P1 has no providers below: answers ok
  3 P0        reads; below[P1] = 4; answers admin ok {version: 4, withdrawn: [t]}

recovered
  1 Caller    asks prov                      Worker lost before the commit: nothing committed
  2 Provider  (next Worker) reads it again; makes one child; answers
```

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| P1 | no way to ask a Provider what it can make | `describe` (§3.2), paged by README §7 |
| P2 | every `def` problem is `not_allowed` (`policy.py:105-125`) | `bad_def: <field>`; `not_allowed` only for the type |
| P3 | `def` required; a missing `def` is `not_allowed` | `def` optional, default `{}` |
| P4 | a Provider with no `parent` never ends; `Stop` from others stays unread (`provider.py:183-187`) | `Stop` also through `admin`; from a use end dropped (approved 27 December) |
| P5 | requests not typed | a schema per operation, checked in `asked` (`bad_request`) |
| P6 | a policy operation through a use end is `refused(not_admin)` (`provider.py:143`) | `not_permitted`, the shared name (README §6) |
| P7 | the per-session `agents` Provider is spawned by the Session Provider with only `{init, parent}`: no `admin`, empty `withdrawn` (`packages/session/src/entelia_session/provider.py:228`) | made by `prov` of `std.provider` from a managed Provider, so it inherits and acknowledges the withdrawal policy (§5; [`session.md`](session.md) §1, §3.1) |
| P8 | `changes` kept for the Provider's life (`provider.py:80`) | dropped once acknowledged by every Provider below |

## 9. Tests that prove it

**Existing** (`tests/test_core_construction.py`, `tests/test_policy.py`, `tests/test_package_lifecycle.py`,
`tests/test_configurator.py::test_a_repeated_call_acts_once`): a child made with the ends its template names, once, with a
crash after every commit; withdrawal moves one version at a time; acknowledged once every Provider below has it, with a
crash after every commit; a change waits for a Provider below that has not answered; a session's Provider ends when its
session says so; a `prov` withdrawn between reading and service makes nothing; only public overridable fields with valid
values; no end at any depth; delayed provisioning refused and a restore brings the policy back; sub-providers inherit.

**New:**
- I-1 *From Part I alone:* a caller written from this file asks `prov`, delivers `env`, gives `g` back, and checks every
  refusal name.
- I-2 *Internals changed:* `provs` served several per commit, or policy changes moved from the handler to the
  transition: the I-1 test and the package-lifecycle tests pass with no caller change.
- I-3 *Swapped implementation:* an independently written Provider with the same messages passes I-1.
- I-4 *Not needed:* every executor example of the other specifications runs in a system with no `std.provider`.
- I-5 *Failure by published answers only:* a caller whose Provider Worker is lost at each commit sees one child and the
  same answer.
- P1: `describe` lists exactly the policies and withdrawn types, across pages with `next` iff cut; P2: each bad field
  is named; P6: a policy operation through a use end is `not_permitted`; P7: a withdrawal reaches a session's `agents`
  Provider before the admin's `ok`, and the `ok` waits while it lags; P4: `Stop` through `admin` ends a root Provider,
  through a use end is dropped; P8: after many changes, `changes` holds only unacknowledged ones.

---

## Open questions

None left by the 27 December decisions (runtimes per user limited by the backend, §5; dropping a `Stop` from a use
end approved, §2).

## Gaps found in the code

- The session's own `agents` Provider is outside the withdrawal policy (P7).
- A `Stop` from a non-parent end is deferred forever and keeps its channel from closing (`provider.py:185-186`).
- `changes` grows with every policy change for the Provider's life (`provider.py:80`) (P8).
- The Provider holds each child's spawn end (only `g`, its duplicate, is transferred, `provider.py:241-250`). It goes only
  when the child gives its end back. `ProviderState` does not name these ends, so the state limit does not count them;
  a Provider with many long-lived children holds that many channels, unbounded by any stated limit (README §7).
- `made` counts children; nothing reads it but tests.
