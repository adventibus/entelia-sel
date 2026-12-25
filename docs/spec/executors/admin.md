# Admin User (`std.admin`) and Configurator (`std.configurator`)

**Status: first design, for approval before any code changes.** It builds on the shared contract in
[`README.md`](README.md). **[now]** is the code at `entelia-sel` `2534320`; **[new]** is proposed. Code references are to
`packages/core/src/entelia_core/` (`admin.py`, `configurator.py`, `definitions.py`, `bootstrap.py`) unless another file is
named; `keyed.py` is `std/src/entelia_std/keyed.py`, `supervisor.py` is
`tools/packages/src/entelia_packages/supervisor.py`. The package lifecycle follows
[`../proposals/package-lifecycle.md`](../proposals/package-lifecycle.md) §1 and
[`../proposals/package-switch.md`](../proposals/package-switch.md) C2–C5; the operator's view is in
[`../../building-on-sel.md`](../../building-on-sel.md), "Your package in SEL's package lifecycle". Nothing here changes
Formal or the Engine.

Two executors and one file format are specified together because they serve one person, the operator:

- the **Admin User** turns the operator's authenticated inputs into keyed calls;
- the **Configurator** runs one plan to build the first system, then keeps the system's package lock and withdrawal
  policy;
- a **System Definition** is the YAML file compiled, outside any executor, into the Configurator's plan.

Part I is the public contract of both. Part II-A and Part II-B are the reference implementations, each in the order of
README §8.

---

# Part I: public contract

## 1. Purpose

### 1.1 Admin User

- **What it does.** It is the operator's entry into the system, exposed under the alias `admin`. Each input is either a
  keyed call through one of its named ends, or the delivery of an environment to a newly made child. It records each
  answer under the operator's key, for the operator to read from its data [now].
- **What it does not do.** It decides nothing: no policy, no plan, no retry. No package and no user ever reaches it: it
  answers every call `refused(unknown_op)` (it serves no operation).

### 1.2 Configurator

- **What it does.**
  1. **Builds the first system, once.** `run(plan)` sends the plan's steps as ordinary keyed calls, in dependency order,
     each at most once, through Root's admin end given with the call. When the run has ended it answers with every step's
     status and gives back every end it holds [now].
  2. **Keeps the system's package lock and withdrawal policy** for the system's whole life, and serves the package
     lifecycle operations: version switch, upgrade, withdrawal, uninstall [now].
  3. **Keeps the system's namespace**, made at bootstrap and never changed [now].
- **What it does not do.**
  - **It builds the first system only: one plan per system.** `run` is accepted once (`already_run`). A changed System Definition is never applied to a running system: there is no second run,
    no second Configurator, no diff and no reconcile. **An Agent's later changes never go through it.** They use the
    ordinary contracts: a Registry's admin operations by the holder of an admin end, a Provider's `prov`, an Agent's
    `offer_tool` (`agent.md`).
  - It undoes nothing. Configuration is not a transaction: steps done before a failure stay done.
  - It knows nothing of what the steps build. Its plan may name any end it is given.
  - It does not talk to Workers, the Engine or Providers for the package lifecycle. The platform tool (the supervisor)
    does: it disables and issues Worker credentials (Engine E-10), relays withdrawals to every managed Provider through
    the Admin User, and tells the Configurator what it did [now]. The Configurator keeps the
    committed decision.
- **The supervisor is an explicit trust boundary.** It acts outside the system as the operator's agent, with the
  operator's alias credential. What it states (`acknowledged`'s providers, `uninstall`'s `disabled`, `advance`'s
  `evidence`) is recorded as its statement, named as such in `lock`, and never checked by the Configurator, which holds
  no Provider admin end and reads no Engine list. A system that does not trust the operator's tool cannot rely on
  `complete`, `uninstalled` or a switch's phases.
- **It is never required to use another executor.** Every standard executor is used through an end its caller holds;
  the Configurator only makes the first ends.

### 1.3 System Definition

- A YAML document, `apiVersion: entelia.adventibus.com/v1`, `kind: SystemDefinition`, compiled, outside
  any executor, into a plan [now]. It names resources (a storage resource, an
  MCP server, a model), never host paths, commands or secrets: the Workers' configuration binds them.
- It is not an executor and is not stored in the system. Only the compiled plan is, in the Configurator.

## 2. Endpoint

### 2.1 Admin User

- **Its ingress** is the alias `admin`; nobody holds a channel end that reaches its inputs.
- **Ends held by name** [now]:
  - `root`: Root's first admin end, given at creation;
  - `<key>`: the end an answer to the call with that key named under `ep`;
  - `<key>:<name>`: each end an answer named under `left` (the Configurator's run answer), for example
    `bootstrap:run:admin:<provider>`, a managed Provider's admin end;
  - [new] `<key>:resolver:<i>`: each resolver end an answer named under `resolvers`.
- **Passing and giving back:** it keeps every end an answer names (`ep`, `left`); gives an end away only with `give` or a
  delivery [now]; **[new]** gives one back to its service with `give_back`, once no call of its own is open through it.

### 2.2 Configurator

| End | What it carries | How it is obtained |
|---|---|---|
| **any end** [now] | every operation | a Root `lookup` of the entry `configurator` |
| **run end** [new] | `run`, every change of the lock or the policy, and the `Stop` notice | the end through which `run` arrived; the Admin User keeps it as `bootstrap:lookup` [now] |
| **read end** [new] | `status`, `lock`, `namespace` | any other end |

- **Endpoint rules:** it takes Root's admin end with `run`; keeps every end an answer names under the step's id until a
  later step gives it; with `pair`, keeps both ends of a channel to itself (`<id>` and `<id>:peer`); returns everything
  with the run's answer, Root's end as `ep`, the rest in `left` and [new] resolvers in `resolvers`
  [now].
- **Root's admin end** is held only during the run, and given back with the run's answer.
- A duplicate of any end is a read end [new]: the right to change is bound to the one run end.

## 3. Authority

### 3.1 Admin User

- **Input authority:** whoever may submit external inputs to the alias `admin` (the alias credential, outside the model)
  [now]. That is the operator, never a user (`docs/spec/security.md`).
- What each held end may do is decided by the service behind it, not by the Admin User.

### 3.2 Configurator

- **[now]** the Configurator checks no end: anyone holding an end to it may change the lock. Only Root's admin-end
  holders can look it up, so in practice only the operator can.
- **[new]** changes and `Stop` only through the run end; a change from any other end is `refused(not_permitted)`
  (README §6), a `Stop` from another end is dropped and counted (approved 27 December). The supervisor already calls
  through that end, so nothing changes for it. Reads through any end.

## 4. Operations

### 4.1 Admin User inputs

Each input is one JSON map with a text `op` and a text `key`. A key is used once: an input whose key is waiting,
outstanding or answered changes nothing [now].

| Input | Meaning | Recorded result under `key` |
|---|---|---|
| `{op: "call", key, to: name, req: {op, ...}, give?: name}` | a keyed call through the end `to`; `give` names a held end transferred with the call, whose reference the request carries as `ep` (the end is no longer held) [now] | the service's `out` as it came: `ok`, `refused` or `uncertain` |
| `{op: "deliver", key, to: name, registry: name}` | an environment for the child behind the handover end `to`: a new end across `registry`, sent with `env` atomically [now] | `ok {d: EndRef}` |
| **[new]** `{op: "forget", key, keys: [text]}` | drop those results | `ok {}` |
| **[new]** `{op: "give_back", key, name}` | give the held end `name` back to its service (`transfer(e, e)`), so the service can forget its records | `ok {}`, or `refused(no_such_end)` |
| **[new]** `{op: "end", key}` | end the Admin User (§8) | `ok {}` |

### 4.2 Configurator: `run`

- **Request:** `{op: "run", plan: [Step], ep: EndRef, namespace?: text, lock?: {package: Entry}}`; `ep` is Root's admin
  end, transferred with the call.
- **Step** [now]:
  - a call: `{id: text, to: name, req: {op, ...}, give?: name, after?: [id], pair?: bool}`; `to` is `root` or the id of
    an earlier step whose answer gave an end;
  - a delivery: `{id, deliver: true, to: name, registry: name, after?: [id]}`;
  - ids are unique and not `root`; every `after` names a step of the plan.
- **Answer:** once the run has ended, always `ok`:
  `{phase: "done" | "failed", failed: id | null, steps: {id: "done" | "failed" | "waiting" | "uncertain"}, ep: EndRef, left: {name: EndRef}, unknown?, resolvers?, more?}`.
  `ep` (Root's admin end), every end in `left` and [new] every end in `resolvers` are transferred back with the answer
  [now].

### 4.3 Configurator: reads (any end)

| Request | Answer |
|---|---|
| `{op: "status"}` | `ok {phase: idle \| running \| failing \| done \| failed, steps: {id: {st, out}}, failed: id \| null}` [now] |
| `{op: "namespace"}` | `ok {namespace: text}` [now] |
| `{op: "lock"}` | `ok {lock: {package: Entry}, generation: int, policy: {version, withdrawn, log, complete, acked}, uninstalled: {package: Entry}}` [now] |

An **Entry** is `{name, version, digest, types: {type: state_version}, ops: {type: {op: input_schema}}, interop, effects,
states?, withdrawn?, withdrawn_at?, switch?}`. `generation` rises with every change
of the lock, the policy or a switch [now]. A step's `st` in `status` is one of `waiting`,
`sent`, `done`, `failed` and [new] `uncertain`.

### 4.4 Configurator: package lifecycle changes (run end [new])

| Request | Answer |
|---|---|
| `{op: "prepare", package, manifest, digest, generation}`: start a switch to a new version, or install a package | `ok {switch: {id, phase: "prepared", to: Entry, from: {version, digest} \| null}}` |
| `{op: "advance", package, id, phase, evidence?}`: `prepared → fencing → activating → active` | `ok {switch}` |
| `{op: "abandon", package, id}` | `ok {abandoned: id}` |
| `{op: "upgrade", package, manifest, digest}`: replace without fencing (a deployment without per-version credentials) | `ok {upgraded, version}` |
| `{op: "withdraw" \| "allow", package}` | `ok {withdrawn \| allowed: package, policy: version}` |
| `{op: "acknowledged", version, providers: [text]}`: the supervisor reports which managed Providers have the policy up to `version` (each Provider's `ok` covers its whole tree below, session Providers included, [`provider.md`](provider.md) §4.3) | `ok {complete: int}` |
| `{op: "uninstall", package, disabled: [text]}`: end hosting | `ok {uninstalled, types}` |

- **Compatibility** [now]: the new version is the same package, keeps every type, reads every state
  version its executors may hold (`states`), and keeps every operation with an input schema at least as wide. A type of
  another package, locked or uninstalled, is refused (one type, one implementation).
- **Withdrawal survives versions.** A withdrawn package stays withdrawn on its new version, and types the new version
  adds are withdrawn too, as a new policy version the Providers must acknowledge [now].

### 4.5 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | a caller of the Configurator | [new] recorded answers below `below` go; [now] read and ignored |
| `Stop` [new] | the Configurator's run end | end the Configurator (§8); from another end dropped |

The Admin User takes no notice; anything sent to it that is not a call or an answer is dropped [new].

### 4.6 System Definition

```yaml
apiVersion: entelia.adventibus.com/v1
kind: SystemDefinition
metadata: {name: standard-agent-system, version: 0.1.0}
parameters:                       # given at install; "${name}" as a whole value
  storage: {type: string, default: users}
services:                         # each becomes a Root entry
  workspace: {type: std.workspace, init: {resource: "${storage}", scopes: [{end: "$self", prefix: "/", mode: rw}]}}
  sandbox:   {type: std.provider, init: {policies: {std.sandbox: {init: {spawn: {$ref: self}}, overrides: {}}}}}
  sessions:  {type: std.sessions, init: {grants: {workspace: "$grant:workspace"}}, move: [workspace]}
```

Compile rules [now]:
- Each parameter value is checked against its schema; a missing one without `default`, or an unknown one, is refused.
- Each service becomes one step `create:<name>` on `root` (Registry `create`), after every service its `"$grant:"`
  placeholders name; otherwise in written order. Grants among services that cannot be ordered are refused.
- `move` may name only granted services. `description` is laid over the type's own description from its manifest.
- **Every `std.provider` service** gets an admin end: two more steps, `admin:<name>` (a `lookup` of the Configurator's own
  Root entry with `pair`, so it holds both ends of a new channel) and `register:<name>.admin` (the peer end registered in
  Root); the provider's `create` then sets `init.admin = "$grant:<name>.admin"` and moves that entry. The other end comes
  back in the run's `left` as `admin:<name>`, kept by the Admin User as `bootstrap:run:admin:<name>`
  [now]. A definition that sets `admin` itself is
  refused.
- A diagnostic pass over the plan reports types not known here and interfaces no type of the plan provides. It is a diagnostic, never a
  refusal [now].
- Any rule broken: the compile fails with the rule named, and nothing is sent.

### 4.7 Capabilities

- Admin User: none.
- Configurator: `status`, `lock`, `namespace` (§4.3). Every Configurator behaves the same; a deployment without
  per-version Worker credentials uses `upgrade`, one with them `prepare`/`advance`.

## 5. Results

### 5.1 Admin User

- **Refusal recorded by the Admin User itself:** `no_such_end` (a named end is not held, or `give` names `to`)
  [now].
- **[now]** an input with a valid key but an unknown `op` or a malformed `req` is ignored and nothing is recorded, so the
  operator waits for nothing. **[new]** it is recorded as `refused(bad_order)`.
- Every other result is the service's answer, unchanged.

### 5.2 Configurator: `run`

- **Refusals:** `already_run`, `bad_plan`, `no_admin_end` (the `ep` was not received) [now].
  Nothing was sent. **[new]** an `ep` that was received with a refused `run` is transferred back with the refusal.
- **`ok` with `phase: done`:** every step is `done`.
- **`ok` with `phase: failed`:** the first step answered `refused` or `uncertain` failed the run; no further step was
  sent; the answer came once every sent step was answered [now]. A
  plan whose waiting steps can no longer start fails its first waiting step as `refused(blocked)` [now]. **[new]** a step answered `uncertain` has the status `uncertain`, not `failed`, so the answer
  never turns an unknown effect into a failure (README §2, rule 2); it is named in `unknown` (§6).
- **A step never answered** keeps the run open; `status` shows it.
- **Repeat:** [now] a second `run`, under any key, is `already_run`. [new] the same key and request gets the recorded
  answer (once the run is answered; until then the repeat waits).

### 5.3 Configurator: lifecycle changes

None makes an outside call; none answers `uncertain`; `refused` means nothing changed. The free-text refusals start with
a fixed reason name: `incompatible: <detail>`.

| Request | Refusals | Repeat |
|---|---|---|
| `prepare` | `bad_request`, `stale_generation`, `switch_in_progress`, `bad_manifest`, `incompatible: another package`, `incompatible: types of another package: [...]`, `incompatible: <why>` [now] | [now] a repeat is `stale_generation`; [new] the recorded answer |
| `advance` | `not_locked`, `no_such_switch`, `bad_request`, `not_next`, `no_evidence` (to `activating` without the Engine's evidence that `from`'s credentials are disabled) [now] | a phase already reached is answered again with nothing changed [now] |
| `abandon` | `not_locked`, `no_such_switch`, `fenced` (from `fencing` on it only goes forward) | [now] a repeat is `no_such_switch`, or `not_locked` for an abandoned install; [new] the recorded answer |
| `upgrade` | `not_locked`, `switch_in_progress`, the `prepare` compatibility refusals | [now] applied again, harmless (same entry); [new] the recorded answer |
| `withdraw`, `allow` | `not_locked` | already so: `ok` with no new version [now] |
| `acknowledged` | `bad_request` | harmless (`max`) |
| `uninstall` | `not_locked`, `not_withdrawn`, `not_acknowledged`, `switch_in_progress`, `in_plan`, `not_disabled` (checked last: the supervisor disables the credentials, then asks again) [now] | [now] a repeat is `not_locked`; [new] the recorded answer |

Refusals for every change [new]: `not_permitted` (not the run end), `not_configured` (before `run` was read; [now] these
changes are accepted on an empty lock, and `run` then replaces the lock), `ending` (after `Stop`, except
`advance` of a switch in `fencing` or `activating`, and `acknowledged`, §8), `conflict` (the same key with another request). Shared: `unknown_op`, `too_large`.

### 5.4 What the operator does on each answer

| Answer | What to do |
|---|---|
| `run` → `ok {phase: done}` | the system is built; keep `ep` (Root's admin end) and `left` |
| `run` → `ok {phase: failed, failed: id}` | read `status` for each step's `out`. Steps marked `done` happened. A step marked `uncertain` [new] may have happened: settle it through the resolver handed back (or the step's end in `left`) before acting. Build the rest by direct calls through the returned Root end; there is no second `run` |
| `refused(stale_generation)` | read `lock`, decide again with the new generation |
| `refused(not_disabled)`, `not_acknowledged`, `no_evidence` | do the supervisor's step first (disable credentials, sync the Providers, read the Engine's list), then ask again |
| `refused(in_plan)` | the system's own plan needs the package: withdraw or upgrade it, do not uninstall |
| a result recorded as `uncertain` at the Admin User | the service did not say what happened; settle it with that service (README §5) before repeating under a new key, unless the operation is `repeat_safe` and the call fenced (`tool.md` §6). A repeat's `ok` does not settle the first call: it closes as `superseded {by}` only under all the conditions of README §5; otherwise the first entry stays until decided from evidence |
| no result yet | the call is outstanding; wait. A lost Worker never loses a result: the reply stays in the channel |

## 6. Effects

- **Neither executor calls an outside system.** The Admin User's calls and the Configurator's steps go to Entelia
  executors; their effects are those executors'.
- **The run is a composite** (README §2, rule 5): it answers for every step, and `refused` only if nothing was sent.
- **Unknown steps [new].** The run's answer names each `uncertain` step in README §5's one shape (`unknown`,
  `resolvers`, `more?`) and **hands the resolvers back** with `ep` and `left`: for a step whose answer gave a `call_id`,
  the Configurator asks that Tool for a `resolver` through the step's end before answering; a resolver that a composite
  step's `ok {unknown, resolvers}` carried is passed on as it is. Having handed them back, it keeps no duty for them
  (README §5, item 4). A step with no `call_id`, or whose Tool refuses the resolver, is listed with `call_id: null`; the
  operator settles it through the step's end, returned in `left`.
- **Lifecycle changes** have no outside effect: each is decided atomically with its answer. The supervisor's outside
  steps (credentials, wheels) are its own.
- **Effect class:** logical; a repeat of a recorded change [new] or of an Admin key has no second effect.

## 7. Concurrency

- **Admin User:** inputs are taken in their order; each order is carried out atomically, one after the other
  [now]. **Admin keys are used once** [now]. Answers come in any order.
- **Configurator run:** steps with no dependency between them are outstanding together; each is sent at most once and
  its status only moves forward: `waiting → sent → done | failed` ([new] `| uncertain`), `waiting → done` (a delivery),
  `waiting → failed` (blocked) [now]. Several ready steps: the first in
  plan order goes first.
- **Lifecycle changes** are taken while a run is under way. **One switch per package at a time**, only at the
  `generation` the supervisor read [now]. Repeats: [new] recorded by `(end, key)` until
  released (README §1).

## 8. Lifecycle

- **Creation.** The Admin User is made at bootstrap with Root's admin end; the Configurator by a Root `create`.
- **The lock is committed state.** A restore brings back the lock, the policy and any unfinished switch of its generation
  (`package-switch.md` C5).
- **Authority is returned.** After its run's answer, the Configurator holds no end but the ones it is reached through
  [now].
- **Ending.** [now] neither ever ends. [new] Both may live for the system's lifetime, and each has a normal ending for a
  system that is taken down:
  - **Configurator:** the `Stop` notice through the run end (the management right; from another end dropped and
    counted, approved 27 December). It then refuses new lifecycle changes `ending`, but still takes `advance` of a
    switch already in `fencing` or `activating` and `acknowledged`, which finish what is under way (interim design,
    Open question 1); it waits until no run step is `sent` and no switch is between `fencing` and `active` (an
    unfinished `prepared` switch is abandoned), gives back every end and terminates.
  - **Admin User:** the operator's input `{op: "end", key}`: no new order is taken; once no call is outstanding, every
    held end is given back and it terminates.
  - Ending words (README §6): only `Stop` (Configurator) and `end` (Admin User). Neither takes `stop`, `close` or
    `dispose`.

## 9. Limits

- **Sizes.** Each state stays within the shared service limit (`bounds.service`); a call whose answer has no room is
  left unread until there is room. A plan is at most one message.
- **Lifetime and clean-up.** [now] neither executor bounds what it keeps: the Admin User's results and ends grow with
  every input (every supervisor command adds results under a fresh key); the Configurator's record of lifecycle requests grows with
  every one. **[new]** the Admin User drops results by `forget` and ends by `give_back` (the supervisor forgets each
  result it has read), and holds at most 256 keys (orders taken, calls outstanding, results); an order beyond is not
  taken and is only counted, while `forget` and `end` are always taken (Open question 3). The Configurator keeps the
  last 256 lifecycle requests, policy `log` entries at or below `complete` once 256 newer exist, and at most 32
  recorded answers until released (a further change waits unread until the caller releases one); its plan and step statuses stay for `status`
  (bounded by the one message that carried them). Never dropped: an outstanding call or order, a switch under way, a
  policy version not yet `complete`.
- **Lists:** `status` and `lock` answer whole [now]; see Open question 4.

## 10. Examples

Bootstrap, as the operator's tool sends it, each stage after the previous one's answers:

```
1. call bootstrap:admin   to root  {op: grantAdmin}
   call bootstrap:create  to root  {op: create, name: configurator, type: std.configurator, init: {}}
2. call bootstrap:lookup  to root  {op: lookup, name: configurator}
3. call bootstrap:run     to bootstrap:lookup  {op: run, plan, namespace, lock}  give bootstrap:admin
```

Withdrawing and uninstalling a package, as the supervisor does:

```
call to bootstrap:lookup                {op: withdraw, package: p}            -> ok {withdrawn: p, policy: 7}
for each managed provider n:
  call to bootstrap:run:admin:n         {op: policy}                          -> ok {version: 6, ...}
  call to bootstrap:run:admin:n         {op: withdraw, types: [...], version: 7}
call to bootstrap:lookup                {op: acknowledged, version: 7, providers: [n, ...]}
(the supervisor disables p's Worker credentials: Engine E-10)
call to bootstrap:lookup                {op: uninstall, package: p, disabled: [...]}
forget {keys: [...]}                     (the supervisor drops what it has read) [new]
```

No Agent, Session or Model takes part.

---

# Part II-A: reference implementation of the Admin User

## A.1 Contracts

- **Provided:** Part I §§1.1, 2.1, 3.1, 4.1, 5.1, 7, 8, 9 (Admin parts).
- **Required:** whatever operation the operator names in `req`, by the named service's Part I (the Admin User never
  interprets it); the `env` delivery (C6.1 E3) of any child that takes an environment on its handover end; the shared
  keyed protocol (README §1: `call`, `reply`, `release`).

## A.2 Message inventory

**Received.**

| Endpoint | Message | Kind |
|---|---|---|
| alias `admin` (input) | `call`, `deliver`, [new] `forget`, `give_back`, `end` | operator orders |
| alias `admin` | a used key (waiting, outstanding or answered) | repeat |
| alias `admin` | valid key, unknown `op` or malformed `req` | malformed |
| alias `admin` | not JSON, no text `op` or `key` | uninterpretable |
| alias `admin` | any order after `end` [new] | untakable for ever |
| any held end | `reply` matching an outstanding call (end, key, request) | answer |
| any held end | `reply` matching nothing (late, echoed request differs, never asked) | uncorrelated answer |
| any end | `call` | unknown operation (it serves none) |
| any end | `call` too large | malformed |
| any end | `release`, `Stop`, `env`, `member`, prompts, any other standard notice | notice not for it |
| any end | bytes that are no standard message | uninterpretable |

No message is ever temporarily untakable by the Admin User: a `call` is answered `unknown_op` before any room check
(`keyed.py:157-163`). Inputs are not checked for room [now] (gap A-G5); [new] an order beyond 256 held keys is
counted and not taken (A.4).

**Sent.**

| Endpoint | Message |
|---|---|
| `ends[to]` | `call {key, req}` (with `give`'s end transferred), `env {d}` (with the new end transferred) |
| a caller's end | `reply … refused(unknown_op \| too_large)` |
| each called end | `release {below}` |
| `ends[name]` | the end itself transferred over itself (`give_back` [new], and every end at the end [new]) |

## A.3 State schema

`AdminState` [now, `admin.py:29-33`; new format 4].

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `format` | int | 3 ([new] 4) | state format | — | fixed | — | — |
| `phase` [new] | `OPEN \| ENDING \| ENDED` | `OPEN` | control state | `end` input handler (→ ENDING), `ending` (→ ENDED) | fixed field | only forward | — |
| `ends` | map[text, Endpoint] | `{root}` | ends held, by name | `answered` handler (adds); `serve` (removes a `give` end, a given-back end) | an answer's `ep`/`left`/[new] `resolvers`; removed when given | every value owned | within `bounds.service`; [now] unchecked |
| `orders` | list[Order] | `[]` | inputs taken, not yet carried out | input handler (adds); `serve`/`ending` (removes) | input; carried out | key unique across `orders`, `calls`, `results` | inputs of one activation |
| `results` | map[text, Out] | `{}` | the answer of each finished order | `answered`, `serve`, [new] `forget`/`end`/malformed handlers | answer or own refusal; [new] removed by `forget` | key in exactly one of the three (`admin.py:41-44`) | [new] 256 keys in `orders`, `calls` and `results` together (interim, Open question 3); [now] unbounded (gap A-G1) |
| `refused` [new] | int | 0 | order inputs not taken because 256 keys are held | input handlers | — | only grows | — |
| `next_key`, `calls`, `links`, `answers`, `strays` | keyed bookkeeping (`keyed.py:53-60`) | defaults | own outstanding calls (`about` = operator key), what each callee may forget, owed answers, invalid messages | `call` (serve), `on_reply`, `on_call`, `tend` | per call / link | `calls` keys unique | `answers` ≤ 32 waiting (`keyed.py:127`) |

`Order` [now, `admin.py:21-26`]: `key: text`, `to: text | None`, `req: map | None` (a call), `give: text | None`,
`registry: text | None` (a delivery); [new] `kind: "call" | "deliver" | "give_back"` replaces telling them apart by
`req is None`. Created by the input handler, removed in the commit that carries it out.

`Pending` (keyed): `to, req, purpose = "order", about = <operator key>`. `Answer` (keyed): `job, out`, for `unknown_op`
and `too_large` only.

## A.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| §9 [new] | input `call`, `deliver`, `give_back`, or a malformed order, while 256 keys are held | alias | alias credential | OPEN | key unused | `refused += 1`; nothing recorded (interim, Open question 3) | consume | none |
| §4.1 | input `call {key, to, req, give?}` | alias | alias credential | OPEN | JSON; text key unused; `req.op` text | append `Order(call)` | consume | `serve` |
| §4.1 | input `deliver {key, to, registry}` | alias | alias credential | OPEN | as above | append `Order(deliver)` | consume | `serve` |
| §4.1 [new] | input `forget {key, keys}` | alias | alias credential | OPEN, ENDING | key unused; `keys` list of text | drop `results[k]` for each `k` in `keys` (outstanding keys untouched); then `results[key] = ok {}` if a key is free, else `refused += 1` (a `forget` is always taken: it is how room is made; so is `end`, the last order) | consume | none |
| §4.1 [new] | input `give_back {key, name}` | alias | alias credential | OPEN | key unused; `name` text | append `Order(give_back)` | consume | `serve` |
| §8 [new] | input `end {key}` | alias | alias credential | OPEN | key unused | `results[key] = ok {}`; `ctx.enter(ENDING)` | consume | `ending` |
| §4.1 | input with a used key | alias | — | any | key in `orders`, `calls` or `results` | none | consume | none |
| §5.1 | input, valid unused key, unknown `op` or bad `req` | alias | — | OPEN | — | [now] none; [new] `results[key] = refused(bad_order)` | consume | none |
| — | input not JSON or without text `op`/`key` | alias | — | any | — | none | consume | none |
| §8 [new] | any order input except `forget` | alias | — | ENDING, ENDED | — | none (not taken, as §8 says) | consume | none |
| §1.1 | `call` | any | any | any | keyed shape | `answers += refused(too_large \| unknown_op)`; both ends ours: our own call settled `returned` (`keyed.py:154-156`) | consume | `tend` in the active state function |
| §4.1 | `reply` | the called end | — | any | `calls[key]` exists, same `to`, same `req` | `results[about] = out`; keep owned ends named under `ep`, `left` (as `<key>:<name>`), [new] `resolvers` (as `<key>:resolver:<i>`); `links[to].owed` grows | consume | `serve`/`ending` (releases) |
| README §1 | `reply` uncorrelated | any | — | any | no match | `strays += 1` unless both ends are ours | consume | none |
| README §1 | `release`, and every other well-formed standard message (`Stop`, `env`, `member`, prompts, …) | any | — | any | — | [now] `release` read and ignored; the others **deferred with no condition** (`keyed.py:187-191`, gap A-G3); [new] `strays += 1` | [new] consume | none |
| — | uninterpretable bytes | any | — | any | — | `strays += 1` | consume | none |

No handler sends, transfers or closes; every effect of a message is an `Order` or a result, carried out by a state
function.

## A.5 State functions

[now] one `@state` without a control field (`admin.py:73-80`). [new] the control field `phase`, with three.

**`serve` (OPEN)**
1. *Meaning:* carry out the orders taken, in input order, then tend the keyed bookkeeping.
2. *Precondition:* handlers of this activation have run; `phase = OPEN`.
3. *Guards, per order, in priority order:* a named end (`to`, `registry` for a delivery, `give`) not in `ends` or not
   owned, or `give == to` → result `refused(no_such_end)`; [new] a `give_back` whose end has an outstanding call →
   stays in `orders` (taken again once that call is answered); otherwise by kind.
4. *State:* reads `ends`, `calls`; changes `orders`, `ends`, `results`, `calls`, `links`, `answers`.
5. *Channel operations:* `deliver`: duplicate `ends[registry]`, transfer the new end over `ends[to]`, send `env {d}`,
   `results[key] = ok {d}`. `call`: if `give`, remove it from `ends` and transfer it over `ends[to]` with
   `req.ep = ref(give)`; send `call` (keyed, `about = key`). [new] `give_back`: transfer `ends[name]` over itself, remove
   it, `results[key] = ok {}`. Then `tend`: owed replies, `release`, closing channels whose other end came back with
   nothing unread.
6. *Backend:* none.
7. *Commits:* one per order, holding its removal from `orders`, its result and its sends; the first also holds the
   handlers' changes. Then the `tend` sends in the final commit.
8. *Next control state:* none chosen (OPEN; ENDING is entered only by the `end` handler).
9. *Rest:* no order that can be carried out and nothing to tend: the function changes nothing (Rest). Inputs keep it
   offered (`accepts_input`), so no empty commit.
10. *Recovery:* lost before order *k*'s commit: it is still in committed `orders` and is carried out by the next Worker;
    lost after: its call was sent with its removal, so never twice; the reply waits in the channel.

**`ending` (ENDING)** [new]
1. *Meaning:* finish what was taken before `end`, then give every end back.
2. *Precondition:* `phase = ENDING`.
3. *Guards:* orders left → as `serve`; then no order, no outstanding call, no owed answer → give back.
4. *State:* as `serve`; finally `ends = {}`.
5. *Channel operations:* as `serve`; then every end transferred over itself (`give_back`, `keyed.py:296-299`).
6. *Backend:* none.
7. *Commits:* one per order; the give-back and `enter(ENDED)` in one final commit.
8. *Next:* ENDED when nothing is outstanding; else stays.
9. *Rest:* waiting for answers: Rest. A callee that never answers keeps it in ENDING (stated, not hidden).
10. *Recovery:* every commit stands alone; a lost Worker resumes from it.

**`ended` (ENDED)** [new]: (1) end the executor; (2) `phase = ENDED`; (3) no end in view; (4) none; (5) `terminate`;
(6) none; (7) the terminating commit is the activation's first; (8) —; (9) ends still returning: Rest; (10) a lost Worker
terminates in the next activation.

## A.6 Backend interface

None. The alias credential and what the operator sends are outside the model; nothing outside decides an order's
meaning, a widening of an end's authority, or when the Admin User commits.

## A.7 Lifetime, clean-up and trust boundaries

- `results`: [new] until `forget`; `ends`: until given (`give`, delivery's end is the service's) or [new] `give_back`;
  `orders`: until carried out; keyed `links` until the channel closes. Never dropped: an outstanding call or order.
- **Trust:** the operator (alias credential) is trusted; the Admin User adds no check of its own on what services
  allow.

## A.8 Traces

```
call, normal
  1 operator  input call {key: k, to: root, req: {op: grantAdmin}}    handler: Order appended
  2 Admin     serve: sends call; commit (order removed, call sent)
  3 Root      reply ok {ep}                                          handler: results[k], ends[k] kept

refused locally
  1 operator  input call {key: k, to: nosuch, ...}                    serve: results[k] = refused(no_such_end)

malformed [new]
  1 operator  input {op: frobnicate, key: k}                          handler: results[k] = refused(bad_order)

recovered
  1 Admin     serve: order k sent; Worker lost after the commit
  2 Admin     (next Worker) k not in orders: nothing sent again; reply read when it comes

end [new]
  1 operator  input end {key: e}                                      handler: results[e] = ok {}; ENDING
  2 Admin     ending: a call still out: waits
  3 service   reply                                                   ending: gives every end back; ENDED; terminates
```

## A.9 [now] versus [new], and gaps found in the code

**Where Part I's [now] statements are in the code** (both executors; moved out of Part I):
- §1.1: `admin.py:1-11`, `keyed.py:160`.
- §1.2: `configurator.py:1-38`, `configurator.py:45-75`, `configurator.py:40-43`, `supervisor.py:313-352`, `configurator.py:1-2`, `configurator.py:344`.
- §1.3: `definitions.py (compile_definition, DefinitionError)`, `definitions.py:125-188`.
- §2.1: `admin.py:31`, `admin.py:64-71`, `bootstrap.py:21-31`.
- §2.2: `supervisor.py:71`, `configurator.py:372-383`, `configurator.py:445-459`, `bootstrap.py:57`.
- §3.1: `admin.py:1-2`.
- §4.1: `admin.py:55-56`, `admin.py:94-100`, `admin.py:88-93`.
- §4.2: `configurator.py:20-28`, `configurator.py:125-140`, `configurator.py:445-459`.
- §4.3: `configurator.py:335-336`, `configurator.py:333-334`, `configurator.py:331-332`, `configurator.py:363-364`, `std/src/entelia_std/lock.py:82-90`.
- §4.4: `std/src/entelia_std/lock.py (incompatible)`, `configurator.py:188-198`.
- §4.5: `keyed.py:183-185`.
- §4.6: `definitions.py:125-188`, `definitions.py:23-30`, `definitions.py:56-62`, `definitions.py:172-181`, `definitions.py:214-220`, `definitions.py (diagnose)`.
- §5.1: `admin.py:86-87`, `admin.py:59-62`.
- §5.2: `configurator.py:344-347`, `configurator.py:381-383`, `configurator.py:405-409`, `configurator.py:400-402`.
- §5.3: `configurator.py:258-274`, `configurator.py:156-174`, `configurator.py:277-306`, `configurator.py:293-294`, `configurator.py:224-225`, `configurator.py:229-243`, `configurator.py:351`.
- §7: `admin.py:76-79`, `admin.py:55`, `configurator.py:309`, `configurator.py:317-321`, `configurator.py:261-264`.
- §8: `configurator.py:10-12`, `bootstrap.py:37-61`.
- §9: `keyed.py:161-163`, `tools/packages/src/entelia_packages/engine.py:145-160`.
- §10: `bootstrap.py:37-61`, `supervisor.py:322-392`.

| # | [now] | [new] |
|---|---|---|
| A1 | `results` and `ends` grow without bound (`admin.py:31-33`) | `forget {keys}`, `give_back {name}` |
| A2 | a malformed order with a valid key is ignored, nothing recorded (`admin.py:59-62`) | recorded `refused(bad_order)` |
| A3 | no control field; never ends (`admin.py:73`) | `phase: OPEN \| ENDING \| ENDED`; `end` input |
| A4 | resolver ends in an answer are not kept | kept as `<key>:resolver:<i>` |
| A5 | `on_other` defers every well-formed message without a handler (`keyed.py:187-191`) | counted in `strays` and consumed |

**Gaps:**
- A-G1 `results` and `ends` unbounded; every supervisor command adds results under a fresh key
  (`tools/packages/src/entelia_packages/engine.py:145-160`).
- A-G2 a malformed order with a valid key leaves no result; the tool waits until its timeout (`admin.py:59-62`).
- A-G3 a well-formed message with no handler (a `Stop`, an `env`, a prompt) is deferred with no condition and keeps its
  channel from closing (`keyed.py:187-191`, `keyed.py:272-273`).
- A-G4 [newly found] the Admin User has no control field, so it has no state in which it can end.
- A-G5 [newly found] the input handler takes every order with no room check (`admin.py:49-62`): a flood of inputs can
  bring the state past `bounds.service`, and the commit is then refused (Open question 3).

## A.10 Tests

- **Implementation:** every row of A.4 (a used key changes nothing; `give == to` is `no_such_end`; an uncorrelated reply
  counts a stray; a `Stop` to the Admin User is consumed [new]); `serve` and `ending` with the Worker lost after every
  commit (existing: `tests/test_core_construction.py`, the operator calls, gives and delivers with a crash after every
  commit; a key is used once); `forget` and `give_back` shrink the state; `give_back` waits for an outstanding call;
  `end` terminates holding nothing; [new] with 256 keys held an order is counted and not taken, while `forget` and
  `end` are taken.
- **Protocol conformance (Part I only):** an operator script calls, delivers, forgets, gives back and ends, reading only
  recorded results.
- **Isolation:** an independently written Admin User with the same inputs passes the bootstrap test; the supervisor's
  tests pass unchanged.

---

# Part II-B: reference implementation of the Configurator

## B.1 Contracts

- **Provided:** Part I §§1.2, 2.2, 3.2, 4.2–4.5, 4.7, 5.2–5.4, 6–9 (Configurator parts).
- **Required:** whatever each plan step names, by that service's Part I; for the standard plan, Registry `create`,
  `lookup`, `register` ([`registry.md`](registry.md) §4); the `env` delivery (C6.1 E3); [new] a Tool's `resolver`
  ([`tool.md`](tool.md) §4.2) for an `uncertain` step; README §5's `unknown`/`resolvers` shape read from a composite
  step's `ok`.

## B.2 Message inventory

**Received.**

| Endpoint | Message | Kind |
|---|---|---|
| any end to it | `call run` | request (once) |
| any | `call status \| lock \| namespace` | read |
| run end [new] (any end [now]) | `call prepare \| advance \| abandon \| upgrade \| withdraw \| allow \| acknowledged \| uninstall` | change |
| not the run end [new] | a change | unauthorized |
| any | a change before `run` [new] | untakable (refused) |
| any | the same `(end, key)` with the same / another request | repeat / conflict |
| any | `call` too large, unknown `op` | malformed / unknown op |
| any | any `call` while the state has no room for its answer | temporarily untakable |
| a step's end | `reply` to the step's call | answer |
| a step's end | [new] `reply` to a `resolver` call | answer |
| any | `reply` matching nothing | uncorrelated answer |
| any caller | `release {below}` | notice |
| run end [new] | `Stop` | notice |
| other end | `Stop` | unauthorized notice |
| any | other standard notices (`env`, `member`, prompts, …) | notice not for it |
| any | bytes that are no standard message | uninterpretable |

**Sent.**

| Endpoint | Message |
|---|---|
| `ends[step.to]` | `call {key, req}` with a `give` end transferred; `env {d}` with a new end transferred (a delivery); [new] `call resolver` |
| a caller's end | `reply` (reads, changes, refusals); the run's `reply` with `ep`, `left`, [new] `resolvers` transferred |
| each called end | `release {below}` |
| every end | transferred over itself at the end [new] |

## B.3 State schema

`ConfiguratorState` [now, `configurator.py:108-122`, format 4; new format 5].

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `format` | int | 4 ([new] 5) | state format | — | fixed | — | — |
| `phase` | `IDLE \| RUNNING \| FAILING \| DONE \| FAILED` ([new] `\| ENDED`) | `IDLE` | control state | `run` handler, `answered` handler, state functions | fixed | `idle → running → done`, `running → failing → failed`; [new] any → `ended` | — |
| `plan` | list[Step] | `[]` | the plan | `run` handler | once | `plan_error(plan)` false | one message |
| `steps` | map[id, StepState] | `{}` | each step's status and answer | `run` handler (creates), `answered`, `running` (sent, blocked) | at `run`; for life | keys = plan ids; `st` only forward; `st == sent` ⇔ an outstanding call `purpose = step` with `about = id` (`configurator.py:317-321`) | plan size × one result |
| `ends` | map[name, Endpoint] | `{}` | `root` and ends answers gave | `run` handler, `answered`, `take`, `answer_run` | at `run`/answers; given with a step or the run's answer | every value owned while held | ≤ 1 + 2 × steps |
| `run` | Job \| None | None | the `run` request until answered | `run` handler; `answer_run` | — | set ⇔ phase in RUNNING, FAILING | one |
| `run_end` [new] | Endpoint \| None | None | the end changes and `Stop` are accepted through | `run` handler | at `run`; for life | set ⇔ `run` was read | one |
| `failed` | id \| None | None | the step that failed the run | `answered`, `running` (blocked) | once | — | — |
| `lock` | map[package, Entry] | `{}` | hosted versions, a switch in an entry | `run` handler, change handler, ending [new] (abandon) | — | one switch per package | packages × entry; within `bounds.service` |
| `changes` | list[{op, package, out, entry?}] | `[]` | lifecycle requests, refusals included, with what a restore to that point hosts | change handler | per request; [new] oldest beyond 256 dropped | — | [now] unbounded (gap C-G6); [new] 256 |
| `generation` | int | 0 | version of lock/policy/switch | change handler | — | only grows | — |
| `policy` | `{version, withdrawn, log, complete, acked}` | zeros | withdrawal policy | change handler | — | `log` consecutive up to `version` [now]; [new] from its oldest kept; `complete ≤ version` | [new] `log`: entries above `complete` + 256 |
| `uninstalled` | map[package, Entry] | `{}` | entries whose hosting ended | change handler | per package ever uninstalled | — | packages ever installed |
| `namespace` | text | `""` | the system's namespace | `run` handler | once | never changed | short |
| `stopping` [new] | bool | false | `Stop` read through the run end | `Stop` handler | — | only false → true | — |
| `record` [new] | list[Answer] | `[]` | answered changes and `run`, by `(end, key)` | change handlers (applied or refused through the run end), `answer_run`, `release` handler, step `tend` (end closed) | until released or the end closes | one per `(end, key)`; only the run end's answers (other ends' refusals are not recorded) | 32: a change that would make a 33rd is deferred until the run end releases one (B.4) |
| `returning` [new] | list[{job, ep}] | `[]` | an `ep` received with a refused `run`, to transfer back with the refusal | `run` handler | removed when sent | — | calls of one activation |
| `unknown` [new] | list[{step, call_id \| null, what}] | `[]` | unknown effects of the run | `answered` (step, resolver) | removed with the run's answer | — | ≤ steps (+ a composite's list, cut with `more`) |
| `resolvers` [new] | list[{ep, calls}] | `[]` | resolver ends to hand back | `answered` | transferred with the run's answer | each `ep` owned | ≤ steps |
| keyed bookkeeping | `next_key, calls, links, answers, strays` | defaults | as A.3 | as A.3 | | | as A.3 |

`StepState` [now `Step`, `configurator.py:103-105`]: `st: waiting | sent | done | failed` ([new] `| uncertain`),
`out: map | None`, [new] `call_id: text | None` (initial None; set by the `uncertain` reply handler; set to None when
no resolver can be had), [new] `resolver: unasked | asked | got | none` (initial `unasked`; `failing` (a) sets
`asked` in the commit that sends the call, or `none` when the step's end is not owned; the `resolver` reply handler
sets `got` or `none`; the `uncertain` reply handler sets `none` when the answer gives no `call_id`; only forward). `Pending.purpose`: `step`,
[new] `resolver`.

## B.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| README §1 | `call` (any op) | any | — | any | keyed: shape; size (`too_large`); `op ∈ OPS` (`unknown_op`) | `answers += refusal` | consume | `tend` |
| README §7 | `call` with no room, or same `(end, key)` still waiting (incl. [new] the `run` job) | any | — | any | `full()`, `waiting()` (`keyed.py:161-163`) | none | **defer until** an answer is sent and room is free, or the waiting one is answered | the current state function |
| README §1 [new] | change through the run end while `record` holds 32 answers | run end | run end | any | not a repeat of a recorded key | none | **defer until** a `release` from the run end, or that end coming back, removes a recorded answer. The run end's holder makes that room: the Admin User sends `release` for each key whose answer it has recorded (keyed `release_keys`), so only a holder that never releases waits, and only for its own changes | the current state function |
| §4.2 | `call run`, first | any | any | IDLE | `plan_error` false; `ep` owned | `run, plan, steps, ends = {root}, lock, namespace, changes`; [new] `run_end = via`; `ctx.enter(RUNNING)` | consume | `running` |
| §5.2 | `call run`, refused | any | any | any | `already_run`, `bad_plan`, `no_admin_end` | `answers += refusal`; [new] an owned `ep` → `returning` | consume | `tend` (and [new] the transfer back) |
| §5.2 [new] | `call run` repeat, same `(end, key)`, answered | any | — | after the answer | in `record` | `answers += recorded` (`conflict` if the request differs) | consume | `tend` |
| §4.3 | `call status \| lock \| namespace` | any | any | any | — | `answers += ok {…}` | consume | `tend` |
| §4.4 | change | run end ([now] any) | run end | not IDLE [new]; not stopping, except the two changes the next row lets through [new] | [new] `record` by `(end, key)`: same → recorded, other → `conflict` | `lock_change` (lock, policy, switch, generation); `changes` append; `answers += out`; [new] `record` append | consume | `tend` |
| §5.3 [new] | change, not through the run end | other | — | any | — | `answers += refused(not_permitted)` | consume | `tend` |
| §5.3 [new] | change before `run` | any | — | IDLE | — | `answers += refused(not_configured)` | consume | `tend` |
| §8 [new] | change after `Stop` | run end | — | stopping | not `advance` of a switch in `fencing`/`activating`, not `acknowledged` (those take the change row; Open question 1) | `answers += refused(ending)`; `record` append | consume | `tend` |
| §4.2 | `reply` to a step, `ok` | the step's end | — | RUNNING, FAILING | `calls[key]` matches | `steps[id] = done, out`; owned `ep` → `ends[id]`, with `pair` the dual → `ends[id:peer]`; [new] a composite's `unknown`/`resolvers`: entries → `unknown`, owned ends → `resolvers` | consume | `running`/`failing` |
| §5.2 | `reply` to a step, `refused` | the step's end | — | RUNNING, FAILING | matches | `steps[id] = failed`; first: `failed = id`, `ctx.enter(FAILING)` | consume | `failing` |
| §6 [new] | `reply` to a step, `uncertain` | the step's end | — | RUNNING, FAILING | matches | `steps[id] = uncertain, call_id` ([now] `failed`, `configurator.py:375`); `unknown` entry; first non-`ok`: `failed = id`, `ctx.enter(FAILING)` | consume | `failing` (asks the resolver) |
| §6 [new] | `reply` to `resolver` | the step's end | — | FAILING | matches | `ok {ep}` owned → `resolvers += {ep, calls: [call_id]}`, `resolver = got`; otherwise the `unknown` entry's `call_id = null`, `resolver = none` | consume | `failing` |
| README §1 | `reply` uncorrelated | any | — | any | no match | `strays += 1` unless both ends ours | consume | none |
| README §1 | `release {below}` | any | caller | any | — | [new] drop `record` entries of that end below `below`; [now] ignored | consume | none |
| §8 [new] | `Stop` | run end | management | any | `via == run_end` | `stopping = True` | consume | the current state function |
| §3.2 [new] | `Stop` | other | — | any | — | `strays += 1` | consume | none |
| — | other well-formed standard messages | any | — | any | — | [now] deferred with no condition (gap C-G7); [new] `strays += 1` | [new] consume | none |
| — | uninterpretable bytes | any | — | any | — | `strays += 1` | consume | none |

## B.5 State functions

Every state function begins with `tend` (`send_answers`, `release_keys`, `close_returned`) unless stated, and [new] sends
each `returning` end back over its caller's end with the refusal, in the same commit as that refusal.

**`idle` (IDLE)**
1. *Meaning:* answer reads and refusals until `run`. 2. *Precondition:* no run read. 3. *Guards:* [new] `stopping` cannot
be set (no run end; Open question 2). 4. *State:* `answers`, `links`, `returning`. 5. *Channels:* replies, releases,
closes. 6. *Backend:* none. 7. *Commits:* the final one. 8. *Next:* none (RUNNING is entered by the `run` handler).
9. *Rest:* nothing owed. 10. *Recovery:* unsent answers stay in committed `answers`.

**`running` (RUNNING)**
1. *Meaning:* send every ready step, one at a time, until all are done.
2. *Precondition:* `run` set; no step failed.
3. *Guards in order:* (a) the first waiting step in plan order whose `after` are all `done` and whose named ends are
   owned → `take` it, repeat; (b) a step `sent` → stay; (c) a step still `waiting` → it fails `refused(blocked)`,
   `failed = id`, enter FAILING; (d) otherwise → `answer_run(DONE)`.
4. *State:* reads `plan`, `steps`, `ends`; changes `steps`, `ends`, `calls`, `failed`.
5. *Channels:* `take`: a delivery duplicates `ends[registry]`, transfers it over `ends[to]`, sends `env`, step `done`; a
   call transfers `give` (removed from `ends`) and sends the keyed call, step `sent`. Then `tend`.
6. *Backend:* none.
7. *Commits:* one after each `take` (the step's status and its send together; the first also holds the handlers');
   then `tend` and (c)/(d) in the final commit; `answer_run` is one commit.
8. *Next:* FAILING (c, or the `answered` handler), DONE (d), or stays.
9. *Rest:* only `sent` steps left and nothing to tend.
10. *Recovery:* lost before a step's commit: it is still `waiting` and is taken again; lost after: it is `sent` and never
    sent again; its reply is read from the channel (`configurator.py:30-36`).

**`failing` (FAILING)**
1. *Meaning:* send nothing new; wait for every sent step; [new] obtain resolvers for `uncertain` steps; then answer.
2. *Precondition:* `failed` set.
3. *Guards in order:* (a) [new] an `uncertain` step with `call_id` and `resolver = unasked`: `ends[step.to]` owned → ask
   `{op: "resolver", calls: [call_id], rights: ["check", "settle"]}` through it, `resolver = asked`; not owned →
   `call_id = null`, `resolver = none`; (b) a step `sent` or a resolver call out → stay; (c) → `answer_run(FAILED)`.
4. *State:* `steps`, `calls`, `unknown`.
5. *Channels:* resolver calls; `tend`.
6. *Backend:* none.
7. *Commits:* one per resolver call (with its `resolver = asked`); `answer_run` one commit.
8. *Next:* FAILED or stays.
9. *Rest:* waiting for answers.
10. *Recovery:* a resolver asked is committed with its call: never asked twice; its answer is read later.

**`answer_run`** (helper of `running` and `failing`, one commit): if the run's caller is there, transfer `root`, every
held end (`left`) and [new] every `resolvers` end over `run.via`; reply `ok {phase, failed, steps, ep, left, unknown?,
resolvers?, more?}` (the lists cut to the answer's room, `more: true` if cut; what is cut stays with the operator
through the step's end in `left`); [new] record it; clear `run`, `unknown`, `resolvers`; enter DONE or FAILED. [now] if
the caller is gone, the ends stay held for ever (gap C-G9); [new] each is given back over itself.

**`done` / `failed` (DONE, FAILED)**
1. *Meaning:* serve reads and lifecycle changes (decided in handlers); [new] end on `Stop`.
2. *Precondition:* run answered.
3. *Guards [new]:* `stopping` and a switch `prepared` → abandon it (lock entry restored, `changes` append, `generation +
   1`); `stopping`, no step `sent`, no switch in `fencing` or `activating`, nothing owed → give back every end, enter
   ENDED.
4. *State:* `answers`, `links`, `lock`, `changes`, `generation`.
5. *Channels:* `tend`; at the end every end transferred over itself.
6. *Backend:* none.
7. *Commits:* the final one (abandon and give-back may share it).
8. *Next:* ENDED [new], or stays.
9. *Rest:* nothing owed; a switch in `fencing` or `activating` waits for the supervisor's `advance`, which is
   still taken while stopping (B.4), so the wait ends when the supervisor finishes its step.
10. *Recovery:* every commit stands alone.

**`ended` (ENDED)** [new]: terminate when no end is in view (first commit of an activation); else Rest.

## B.6 Backend interface

None: a logical executor. The package lifecycle's outside actions (Worker credentials, wheels, hand-offs) belong to the
supervisor and the Engine (E-10, `package-switch.md` §3); the Configurator only commits their phases. The supervisor's
statements (`acknowledged`, `disabled`, `evidence`) are taken on trust (§1.2) and never decide a control state, a message
to another executor, a widening of authority or a commit. After a crash the supervisor reads the committed phase and the
Engine's credential list and repeats its step (idempotent per phase, `package-switch.md` C2).

## B.7 Lifetime, clean-up and trust boundaries

- `plan`, `steps`, `namespace`: for life (one message). `ends`, `unknown`, `resolvers`: until the run's answer.
  `record`: until released or the caller's end closes [new]. `changes`: the last 256 [new]. `policy.log`: [new] entries
  at or below `complete` once 256 newer exist go. `uninstalled`: one entry per package ever uninstalled, for life.
- Never dropped: a `sent` step, a switch under way, a policy version above `complete`.
- **Trust:** the supervisor (§1.2); the run end's holder is the operator's tool.

## B.8 Traces

```
bootstrap, normal                    (Admin u, Root R, Configurator C)
  1 u  call grantAdmin, create configurator      R  answers ok {ep: a}, ok {}
  2 u  call lookup configurator                  R  answers ok {ep: c}
  3 u  call run {plan} give a, through c         C  handler: run read, run_end = c, RUNNING
  4 C  running: create:model sent; commit        R  creates; answers ok {}
  5 C  create:sessions sent (after model)        R  creates; answers ok {}
  6 C  answer_run: transfers a and left; ok {phase: done, ...}; DONE

a step fails while another is out
  1 C  sends create:x and create:y (independent)
  2 R  answers create:x refused(bad_init)        C  handler: FAILING; nothing more is sent
  3 R  answers create:y ok                       C  failing: ok {phase: failed, failed: create:x, steps: {x: failed, y: done, z: waiting}}

an uncertain step [new]
  1 C  step t sent to a nonrepeatable test Tool  Tool's Worker lost: uncertain {call_id: c7}
  2 C  handler: t uncertain, call_id c7; FAILING
  3 C  failing: resolver {calls: [c7]} sent      Tool  ok {ep: r}       handler: resolvers += {r, [c7]}
  4 C  answer_run: ok {phase: failed, steps: {t: uncertain}, unknown: [{call_id: c7, …}], resolvers: [{ep: r, calls: [c7]}]}

version switch, supervisor crash after fencing
  1 S  prepare {p, manifest, digest, generation: 9}  C  ok {switch: {id: 10, phase: prepared}}
  2 S  advance {p, 10, fencing}                      C  the entry becomes `to`; ok
     (S disables p's old credential, then crashes)
  3 S  (restarted) reads lock: phase fencing; reads the Engine's list: disabled
  4 S  advance {p, 10, activating, evidence}         C  ok
  5 S  issues the new credential; advance {p, 10, active}   C  switch cleared; ok

stopped [new]
  1 S  Stop through the run end                  C  handler: stopping; a switch is in fencing: waits
  2 S  advance … active                          C  done: nothing under way: gives every end back; ENDED; terminates

recovered run
  1 C  step s sent; Worker lost after the commit
  2 C  (next Worker) s is `sent`: not sent again; its reply is read; the run goes on
```

## B.9 [now] versus [new], and gaps found in the code

| # | [now] | [new] |
|---|---|---|
| C1 | every Configurator operation through any end (`configurator.py:327-339`) | changes only through the run end (`not_permitted`); reads through any |
| C2 | no keyed record: a repeated change is decided again (`prepare` → `stale_generation`, `uninstall` → `not_locked`) | changes and `run` recorded by `(end, key)` until released; the same key and request gets the recorded answer (README §1). Today's only caller, the Admin User, never repeats a key, so nothing breaks now |
| C3 | a step answered `uncertain` is `failed` (`configurator.py:375`) | status `uncertain`, and the step named in the run's `unknown` (README §5 shape) |
| C4 | lifecycle changes accepted before `run`, then `run` replaces the lock (`configurator.py:351`) | `refused(not_configured)` before `run` |
| C5 | `in_plan` matches a type as a substring of each step's JSON (`configurator.py:237`), so `std.ui` matches `std.uix` | match exact type names, as `definitions.types` walks them |
| C6 | `changes` unbounded | the last 256 kept; `log` trimmed below `complete` |
| C7 | an `uncertain` step hands nothing back | `resolvers` in the run's answer (§6) |
| C8 | the Configurator never ends | `Stop` through the run end; `ENDED` |
| C9 | the run's end is not kept after the answer | `run_end` committed |
| D1 | nothing says a definition is applied once | stated (§1.2): no second run, no diff, no reconcile |

**Gaps:**
- C-G1 no keyed record (C2). C-G2 `uncertain` and `refused` steps both `failed` (C3). C-G3 changes before `run`
  overwritten (C4). C-G4 `in_plan` a substring test (C5). C-G5 no end checked for changes (C1).
- C-G6 `changes` and `policy.log` unbounded.
- C-G7 well-formed messages without a handler deferred with no condition (`keyed.py:187-191`); a `Stop` today is one of
  them and keeps its channel from closing.
- C-G8 [newly found] a refused `run` (`already_run`, `bad_plan`) whose `ep` was transferred with it leaves Root's admin end
  with the Configurator, named in no field (`configurator.py:341-347`); `needs` does not cover it, so it is held unnamed
  for ever. [new] transferred back with the refusal.
- C-G9 [newly found] `answer_run` keeps `ends` when the run's caller is gone (`configurator.py:453-456`): those ends stay
  held for ever. [new] given back over themselves.
- C-G10 [newly found] `status` and `lock` answers are recorded unbounded (`answer_later` with no `bounded`,
  `configurator.py:331-339`): a large plan or lock can exceed a result (Open question 4).
- C-G11 the per-session `agents` Provider is outside the withdrawal policy, so `acknowledged` can report a withdrawal
  complete while a session Provider still makes the type [now]. [new] it is made in the managed tree and its
  acknowledgement is part of its parent's ([`provider.md`](provider.md) §8, P7; [`session.md`](session.md) §1).

## B.10 Tests

- **Implementation** (each row of B.4, each state function, recovery after every commit). Existing:
  `tests/test_configurator_construction.py` (second run refused; replies in any order; a failure sends nothing more and
  waits; blocked; a reply echoing another request is no answer; refusals; a whole plan with a crash after every commit;
  steps move forward only); `tests/test_configurator.py` (resumes after each kind of failure; Engine restart; a failed
  plan drains its sent steps); `tests/test_definitions.py`; `tests/test_package_lifecycle.py` (admin ends per provider;
  delayed provisioning; sub-providers; switch survives a kill at each step; uninstall ends hosting only; restore racing a
  switch; in-plan uninstall refused); `tests/test_lock.py`, `tests/test_package_lock.py`. New: C1 a change through a
  read end is `not_permitted`; C2 the same `prepare` key repeated gets the first answer; C4 `withdraw` before `run` is
  `not_configured`; C5 a package whose type is a prefix of a planned type uninstalls; C6 after 300 changes 256 are kept;
  C7 a plan step calling a `nonrepeatable` test Tool whose Worker is lost: the run's answer carries a resolver for its
  `call_id`, the Worker lost after the resolver commit asks no second one; C8 `Stop` waits for a switch in `fencing`,
  the supervisor's `advance` is taken while stopping and any other change is `ending`, then the Configurator
  terminates holding nothing; a 33rd unreleased change waits until the run end releases one; a step answered
  `uncertain` with no `call_id` asks no resolver; C-G8 a `bad_plan` run gives its `ep` back; a `Stop` through a read
  end is consumed and its channel can close.
- **Protocol conformance (Part I only):** I-1 an operator script bootstraps, reads `status` and `lock`, withdraws and
  uninstalls a package, and checks each refusal name of §5.3; I-5 a step whose service is lost answers `uncertain`: the
  run is `failed` [now] / the step `uncertain` [new], and nothing is sent again.
- **Isolation:** I-2 lifecycle changes moved from the handler into a state function of their own: I-1 and the package
  lifecycle tests pass unchanged; I-3 an independently written Configurator with the same messages runs the standard
  plan; I-4 a plan whose `root` is a plain test service (not a Registry) runs to `done`, with no Registry, Provider or
  Agent.

---

## Open questions

1. **Changes while the Configurator ends.** It waits for a switch between `fencing` and `active`, which only an
   `advance` can finish; refusing that `advance` `ending` would wait for ever. **Interim design (§8, B.4):** after
   `Stop`, `advance` of a switch in `fencing` or `activating` and `acknowledged` are still taken; every other change is
   `ending`. Is that the contract, or should `Stop` refuse until no switch is fenced?
2. **Stopping an idle Configurator.** Before `run` there is no run end, so no `Stop` is accepted. Should it stop through
   any end then, or never end before a run?
3. **An Admin input with no room.** Inputs cannot wait behind each other without blocking `forget`. **Interim design
   (A.3, A.4):** at most 256 keys are held (orders, outstanding calls, results); an order beyond is not taken, nothing
   is recorded, and `refused` counts it; `forget` and `end` are always taken. Should it instead be recorded as a refusal (a new
   name, `no_room`), or is the count enough?
4. **`status` and `lock` sizes.** Neither is bounded or paged (README §7). Page them, cut them with a stated mark, or
   state a maximum plan and lock size?
