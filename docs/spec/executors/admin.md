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
    the Admin User, and tells the Configurator what it did [now]; [new] it relays each lock change that adds or removes
    types to Root's `approve` ([`registry.md`](registry.md) §4.6a, decision D2 of 28 December), and reports a Provider
    in `acknowledged` only when that Provider's answer says `complete: true` ([`provider.md`](provider.md) §4.3,
    decision D3). The Configurator keeps the committed decision.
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
| **management end** [new, decision A6 of 28 December] | the `Stop` notice only, before or after `run`; every call through it is a read | the creation field `manage`: one of the Configurator's own ends, named by its creator at creation (a Root `create` names the Configurator's end of its spawn channel with `"$self"`, whose other end Root keeps as the entry `configurator`), or none. Never lent; a duplicate of it is a read end |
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
- **[new]** changes only through the run end; a change from any other end is `refused(not_permitted)` (README §6).
  `Stop` through the run end or the management end (decision A6 of 28 December), and the management end's other end
  given back counts as `Stop` (as a Provider's parent end, [`provider.md`](provider.md) §4.5); a `Stop` from another
  end is dropped and counted (approved 27 December). The supervisor already calls through the run end, so nothing
  changes for it. Reads through any end.

## 4. Operations

### 4.1 Admin User inputs

Each input is one JSON map with a text `op` and a text `key` (at most 128 characters [new]). A key is used once: an
input whose key is waiting, outstanding or answered changes nothing [now].

**Admission [new, decision C1 of 28 December].** An order the Admin User takes has room for its result reserved
before it is taken; one it cannot take is answered `refused(no_room)` under its key, explicitly. Rejections are not
stored without bound: at most 64 short results are kept (§5.1, the **notes ring**). The bound on how many inputs reach
the Admin User is **assumed of the input API in front of the alias `admin`** (the Engine's external-input admission,
outside the model): it admits at most 64 inputs whose results have not been read (forgotten), **counted over all
inputs to that Admin User from all clients together**, never per client [owner decision of 26 December], each at most
one message (`bounds.message`). **An unread refusal result is never overwritten:** while the notes ring holds 64
unread notes (published in the Admin User's state, `notes`), the input API refuses every new input to `admin` at
admission (HTTP 429, nothing reaches the Admin User), except a `forget` naming at least one held note's key, which
frees a place before its own answer takes one. Should an input arrive anyway with the ring full (the deployment did
not keep the limit), the Admin User stores nothing over the old notes: the input is consumed unrecorded and counted
(`refused`). There is no queue in the SDK or the Admin User.

| Input | Meaning | Recorded result under `key` |
|---|---|---|
| `{op: "call", key, to: name, req: {op, ...}, give?: name}` | a keyed call through the end `to`; `give` names a held end transferred with the call, whose reference the request carries as `ep` (the end is no longer held) [now] | the service's `out` as it came: `ok`, `refused` or `uncertain` |
| `{op: "deliver", key, to: name, registry: name}` | an environment for the child behind the handover end `to`: a new end across `registry`, sent with `env` atomically [now] | `ok {d: EndRef}` |
| **[new]** `{op: "forget", key, keys: [text]}` (at most 256 keys) | drop those results, and those short results | `ok {}` (a short result) |
| **[new]** `{op: "give_back", key, name}` | give the held end `name` back to its service (`transfer(e, e)`), so the service can forget its records | `ok {}`, or `refused(no_such_end)` |
| **[new]** `{op: "end", key}` | end the Admin User (§8) | `ok {}` (a short result) |

Any order may instead get `refused(no_room)`, `refused(bad_order)` or, after `end`, `refused(ending)` (§5.1), as a
short result. `forget` and `end` are
always taken and never `no_room`: `forget` is how room is made, `end` the last order.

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
| `{op: "status"}` | [now] `ok {phase: idle \| running \| failing \| done \| failed, steps: {id: {st, out}}, failed: id \| null}` |
| [new] `{op: "status", limit?: int (1..256, default 256), cursor?: text}` | `ok {phase, failed, steps: {id: {st, outcome, bytes}}, next?: text}`: one page of steps in plan order, each with its status, the outcome of its answer (`ok`, `refused: <reason>`, `uncertain`, or null) and the answer's size |
| [new] `{op: "status", step: id}` | `ok {id, st, out}`: that step's whole answer; `out` is `{cut: true, bytes}` only if it cannot fit one answer |
| `{op: "namespace"}` | `ok {namespace: text}` [now] |
| `{op: "lock"}` | [now] `ok {lock: {package: Entry}, generation: int, policy: {version, withdrawn, log, complete, acked}, uninstalled: {package: Entry}}` |
| [new] `{op: "lock", limit?: int (1..64, default 64), cursor?: text}` | `ok {generation, policy: {version, complete, acked}, lock: {package: Entry}, uninstalled: {package: Entry}, withdrawn: [type], log: [entry], next?: text}`: one page |

**Sizes and paging [new, decision C2 of 28 December]** (README §7). `status` and `lock` are paged; `next` is present if
and only if the page was cut, to pass as `cursor`.
- **`status`:** the plan is fixed at `run`, so a `status` cursor (a position in plan order) stays valid for the
  Configurator's life; each page shows the steps as they stand when it is read. A step summary is at most 512 bytes;
  a step's whole answer is read by `step`.
- **`lock`:** one page walks, in this order, the `lock` entries by package name, the `uninstalled` entries by package
  name, the `withdrawn` types by name, then the `log` entries by version; each page carries the head (`generation`,
  `policy.version`, `complete`, `acked`) and its share of the four collections. A `lock` cursor carries the
  `generation` it was made at; once `generation` has risen it is `refused(cursor_stale)`, and the reader starts again.
- **Maximum sizes:** an Entry is at most 64 KiB (`prepare` and `upgrade` refuse a larger one `bad_manifest`; a `run`
  whose `lock` holds one is `bad_plan`); `acked`'s provider list at most 16 KiB (`acknowledged` refuses a larger one
  `bad_request`). So the head and one item always fit one answer, and every page holds at least one item.
- [now] both answer whole, unbounded (C-G10).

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
| `{op: "acknowledged", version, providers: [text]}`: the supervisor reports which managed Providers have the policy up to `version` (each Provider's `ok` covers its whole tree below, session Providers included; [new, D3] only an `ok` with `complete: true` counts, [`provider.md`](provider.md) §4.3) | `ok {complete: int}` |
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
| `Stop` [new] | the Configurator's run end or management end | end the Configurator (§8); from another end dropped |
| (no message) [new] | the management end's other end comes back | counts as `Stop` (A6) |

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
- **[new, D2]** every `std.registry` service whose `init` sets no `approved` gets the lock's types as `approved`, with
  the lock's `generation` as `approved_at` ([`registry.md`](registry.md) §2). Root itself gets them in its initial state
  at bootstrap.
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
- **[new, C1]** `refused(no_room)`: the order was not taken, because 256 keys are held or the state has no room to
  reserve its result (§9). Nothing was sent. The operator forgets results it has read and sends the order again under
  a new key.
- **[new]** `refused(ending)`: an order sent after `end`; nothing was done.
- **Short results [new]:** `no_room`, `bad_order`, `ending`, and the answers of `forget` and `end` hold no key among the 256; they
  are kept in the notes ring of at most 64, each until the operator `forget`s it. None is ever pushed out by a newer
  one: with 64 unread notes, new inputs are refused at admission (§4.1), not stored over old ones.
- **[new]** a service's answer larger than the room reserved for it (`bounds.result`, for example a file's content) is
  recorded as `{too_large: {bytes, outcome}}`, with every end it named kept; the operator reads such content another way.
- Every other result is the service's answer, unchanged.

### 5.2 Configurator: `run`

- **Refusals:** `already_run`, `bad_plan`, `no_admin_end` (the `ep` was not received) [now].
  Nothing was sent. **[new]** an `ep` that was received with a refused `run` is transferred back with the refusal.
- **`ok` with `phase: done`:** every step is `done`.
- **`ok` with `phase: failed`:** the first step answered `refused` or `uncertain` failed the run; no further step was
  sent; the answer came once every sent step was answered [now]. A
  plan whose waiting steps can no longer start fails its first waiting step as `refused(blocked)` [now]. **[new]** a step answered `uncertain` has the status `uncertain`, not `failed`, so the answer
  never turns an unknown effect into a failure (README §2, rule 2); it is named in `unknown` (§6).
- **[new, A5]** a `Stop` during the run sends no further step: the first waiting step fails `refused(ending)` and the
  run is answered `failed` once every sent step is answered.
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
changes are accepted on an empty lock, and `run` then replaces the lock), `ending` (after `Stop`, every change except
those that finish a change already in progress, §8: `advance` of a switch in `fencing` or `activating` to its next
phase, and `acknowledged`), `conflict` (the same key with another request). Shared: `unknown_op`, `too_large`.

Reads [new]: `bad_request` (a bad `limit`, `cursor` or `step`), `cursor_stale` (`lock` only, §4.3), `no_such_step`.

### 5.4 What the operator does on each answer

| Answer | What to do |
|---|---|
| `run` → `ok {phase: done}` | the system is built; keep `ep` (Root's admin end) and `left` |
| `run` → `ok {phase: failed, failed: id}` | read `status` for each step's `out`. Steps marked `done` happened. A step marked `uncertain` [new] may have happened: settle it through the resolver handed back (or the step's end in `left`) before acting. Build the rest by direct calls through the returned Root end; there is no second `run` |
| `refused(stale_generation)` | read `lock`, decide again with the new generation |
| `refused(cursor_stale)` [new] | the lock changed between pages; read `lock` again from the first page |
| `refused(no_room)` [new] at the Admin User | nothing was sent; `forget` results already read, then send the order again under a new key |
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
  - **Configurator:** the `Stop` notice through the run end or the management end, or the management end's other end
    given back (from another end dropped and counted, approved 27 December). **A stopping Configurator only finishes
    changes already in progress, safely (decision A5 of 28 December):** it refuses every new lifecycle change
    `ending`; it still takes `advance` of a switch already in `fencing` or `activating` to its next phase (a switch
    past `prepared` has disabled old credentials and can only go forward, `package-switch.md` C2), and
    `acknowledged`, which records the supervisor's report of a policy version already issued. A switch still
    `prepared` (nothing fenced) is abandoned and its entry restored. It does not wait for a policy version to become
    `complete`: that is the Providers' state, and the version stays as issued. It waits until no run step is `sent`
    and no switch is between `fencing` and `active`, gives back every end and terminates. A run in progress is not cut
    short: steps already `sent` are waited for, no new step is sent (the run fails its first waiting step
    `refused(ending)`), and the run is answered before the end.
  - **Configurator before `run` [new, decision A6 of 28 December]:** it may be stopped through the management end (or
    by its other end coming back, for example by Root's `unregister configurator`, which gives the entry's end back,
    [`registry.md`](registry.md) §4.5). Nothing is in progress: it refuses later calls as above, gives back every end
    and terminates. A Configurator created with no management end can be stopped only after `run`.
  - **Admin User:** the operator's input `{op: "end", key}`: no new order is taken: each but `forget` is answered
    `refused(ending)`, a short result [new]; once no call is outstanding, every held end is given
    back and it terminates.
  - Ending words (README §6): only `Stop` (Configurator) and `end` (Admin User). Neither takes `stop`, `close` or
    `dispose`.

## 9. Limits

- **Sizes.** Each state stays within the shared service limit (`bounds.service`); a call whose answer has no room is
  left unread until there is room. A plan is at most one message.
- **Admission [new, C1].** The Admin User takes an order only when fewer than 256 keys are held (orders taken, calls
  outstanding, results) and its state, with `bounds.result` reserved for every call outstanding, every `call` order
  taken but not yet sent, and the new one, stays within `bounds.state`; otherwise `refused(no_room)` (a short result). An accepted call's answer always has
  its room. The input API's limit (§4.1, over all clients together) is what bounds the inputs reaching it; the Admin
  User stores no more than 64 short results and never overwrites an unread one. The numbers 256 and 64 are
  reference-implementation defaults (README §8a), committed in its state (`limits`).
- **Lifetime and clean-up.** [now] neither executor bounds what it keeps: the Admin User's results and ends grow with
  every input (every supervisor command adds results under a fresh key); the Configurator's record of lifecycle requests grows with
  every one. **[new]** the Admin User drops results by `forget` and ends by `give_back` (the supervisor forgets each
  result it has read), and holds at most 256 keys and 64 short results (above). The Configurator keeps the
  last 256 lifecycle requests, policy `log` entries at or below `complete` once 256 newer exist, and at most 32
  recorded answers until released (a further change waits unread until the caller releases one); its plan and step statuses stay for `status`
  (bounded by the one message that carried them). Never dropped: an outstanding call or order, a switch under way, a
  policy version not yet `complete`.
- **Lists:** [now] `status` and `lock` answer whole; [new] paged, with the maximum sizes of §4.3 (decision C2).

## 10. Examples

Bootstrap, as the operator's tool sends it, each stage after the previous one's answers:

```
1. call bootstrap:admin   to root  {op: grantAdmin}
   call bootstrap:create  to root  {op: create, name: configurator, type: std.configurator, init: {manage: "$self"}}  [new: manage]
2. call bootstrap:lookup  to root  {op: lookup, name: configurator}
3. call bootstrap:run     to bootstrap:lookup  {op: run, plan, namespace, lock}  give bootstrap:admin
```

Withdrawing and uninstalling a package, as the supervisor does:

```
call to bootstrap:lookup                {op: withdraw, package: p}            -> ok {withdrawn: p, policy: 7}
for each managed provider n:
  call to bootstrap:run:admin:n         {op: policy}                          -> ok {version: 6, ...}
  call to bootstrap:run:admin:n         {op: withdraw, types: [...], version: 7}
  (each answers ok {version: 7, complete: true | false, not_applied?: [...]}: n is reported only if complete) [new]
call to bootstrap:lookup                {op: acknowledged, version: 7, providers: [n, ...]}
(the supervisor disables p's Worker credentials: Engine E-10)
call to bootstrap:lookup                {op: uninstall, package: p, disabled: [...]}  -> ok {uninstalled, types}
call to root                            {op: approve, types: <the lock's types>, at: <generation>}  [new, D2]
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
| alias `admin` | any order after `end` [new] | refused (`ending`, a short result) |
| alias `admin` | an order while 256 keys are held or no result room can be reserved [new] | refused (`no_room`, a short result) |
| any held end | `reply` matching an outstanding call (end, key, request) | answer |
| any held end | `reply` matching nothing (late, echoed request differs, never asked) | uncorrelated answer |
| any end | `call` | unknown operation (it serves none) |
| any end | `call` too large | malformed |
| any end | `release`, `Stop`, `env`, `member`, prompts, any other standard notice | notice not for it |
| any end | bytes that are no standard message | uninterpretable |

No message is ever temporarily untakable by the Admin User: a `call` is answered `unknown_op` before any room check
(`keyed.py:157-163`). Inputs are not checked for room [now] (gap A-G5); [new] every input is consumed in the
activation that sees it: taken with its result's room reserved, or answered by a short result (A.4). How many inputs
arrive is bounded by the input API (Part I §4.1), outside the model.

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
| `phase` [new] | `SERVE \| ENDING \| ENDED` | `SERVE` | control state (A.5) | `ctx.enter` in state functions | fixed field | only forward; `ENDING`, `ENDED` only with `ending` | — |
| `ending` [new] | bool | false | the operator's `end` was taken | `end` input handler | — | only false → true | — |
| `ends` | map[text, Endpoint] | `{root}` | ends held, by name | `answered` handler (adds); `serve` (removes a `give` end, a given-back end) | an answer's `ep`/`left`/[new] `resolvers`; removed when given | every value owned | within `bounds.service`; [now] unchecked |
| `orders` | list[Order] | `[]` | inputs taken, not yet carried out | input handler (adds); `serve` (removes) | input; carried out | key unique across `orders`, `calls`, `results` | inputs of one activation |
| `results` | map[text, Out] | `{}` | the answer of each finished order | `answered`, `serve` | answer or own refusal (`no_such_end`); [new] removed by `forget` | key in exactly one of `orders`, `calls`, `results`, `notes` (`admin.py:41-44`) | [new] 256 keys in `orders`, `calls` and `results` together, and bytes: state + `bounds.result` × (outstanding calls + `call` orders in `orders`) ≤ `bounds.state` (C1); [now] unbounded (gap A-G1) |
| `notes` [new] | list[{key, out}] | `[]` | the notes ring: short results `no_room`, `bad_order`, `ending`, and the answers of `forget` and `end`; published, so the input API can refuse at admission while it is full | input handlers; `forget` | appended by a handler only while fewer than `limits.notes` are held; removed only by `forget` (never pushed out unread) | keys unique; `len(notes) ≤ limits.notes` | `limits.notes` (default 64) entries × (128-char key + small `out`) |
| `limits` [new, 26 December] | `{keys: int, notes: int}` | creator; defaults `{keys: 256, notes: 64}` | the reference-implementation defaults (README §8a) for held keys and the notes ring | never | creation | — | small |
| `refused` [new] | int | 0 | inputs consumed unrecorded because the notes ring was full (the input API's limit was not kept); no note is ever dropped for them | input handlers | — | only grows | — |
| `next_key`, `calls`, `links`, `answers`, `strays` | keyed bookkeeping (`keyed.py:53-60`) | defaults | own outstanding calls (`about` = operator key), what each callee may forget, owed answers, invalid messages | `call` (serve), `on_reply`, `on_call`, `tend` | per call / link | `calls` keys unique | `answers` ≤ 32 waiting (`keyed.py:127`) |

`Order` [now, `admin.py:21-26`]: `key: text`, `to: text | None`, `req: map | None` (a call), `give: text | None`,
`registry: text | None` (a delivery); [new] `kind: "call" | "deliver" | "give_back"` replaces telling them apart by
`req is None`. Created by the input handler, removed in the commit that carries it out.

`Pending` (keyed): `to, req, purpose = "order", about = <operator key>`. `Answer` (keyed): `job, out`, for `unknown_op`
and `too_large` only.

## A.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| §4.1 | input with a used key | alias | — | any | key in `orders`, `calls`, `results` or `notes` | none | consume | none |
| §9 [new, C1] | input `call`, `deliver` or `give_back` when it cannot be taken | alias | alias credential | not `ending` | key unused; well formed; 256 keys held, or `fits(state + this order + bounds.result × (outstanding calls + unsent call orders + 1))` false (`bounds.state`; *unsent call orders*: `call` orders in `orders`, taken but not yet sent) | `note(key, refused(no_room))` | consume | none |
| §4.1 | input `call {key, to, req, give?}` | alias | alias credential | not `ending` | JSON; text key unused (≤ 128 chars); `req.op` text; room as above | append `Order(call)` (its result room now counted) | consume | `serve` |
| §4.1 | input `deliver {key, to, registry}` | alias | alias credential | not `ending` | as above | append `Order(deliver)` | consume | `serve` |
| §4.1 [new] | input `give_back {key, name}` | alias | alias credential | not `ending` | as above; `name` text | append `Order(give_back)` | consume | `serve` |
| §4.1 [new] | input `forget {key, keys}` | alias | alias credential | any | key unused; `keys` list of ≤ 256 texts | drop `results[k]` and the `notes` entry of `k` for each `k` in `keys` (outstanding keys untouched); `note(key, ok {})` | consume | none |
| §8 [new] | input `end {key}` | alias | alias credential | not `ending` | key unused | `note(key, ok {})`; `ending = true` | consume | `serve` (then `ending`) |
| §5.1 | input, valid unused key, unknown `op` or bad `req` | alias | — | not `ending` | — | [now] none; [new] `note(key, refused(bad_order))` | consume | none |
| — | input not JSON or without text `op`/`key` | alias | — | any | — | none | consume | none |
| §8 [new] | any order input except `forget`, key unused | alias | — | `ending` | — | `note(key, refused(ending))` | consume | none |
| §1.1 | `call` | any | any | any | keyed shape | `answers += refused(too_large \| unknown_op)`; both ends ours: our own call settled `returned` (`keyed.py:154-156`) | consume | `tend` in the active state function |
| §4.1 | `reply` | the called end | — | any | `calls[key]` exists, same `to`, same `req` | `results[about] = out`; keep owned ends named under `ep`, `left` (as `<key>:<name>`), [new] `resolvers` (as `<key>:resolver:<i>`); `links[to].owed` grows | consume | `serve` (releases) |
| README §1 | `reply` uncorrelated | any | — | any | no match | `strays += 1` unless both ends are ours | consume | none |
| README §1 | `release`, and every other well-formed standard message (`Stop`, `env`, `member`, prompts, …) | any | — | any | — | [now] `release` read and ignored; the others **deferred with no condition** (`keyed.py:187-191`, gap A-G3); [new] `strays += 1` | [new] consume | none |
| — | uninterpretable bytes | any | — | any | — | `strays += 1` | consume | none |

`note(key, out)` appends `{key, out}` to `notes` when fewer than `limits.notes` (64) are held; with the ring full it
stores nothing and `refused += 1` (no unread note is overwritten; the input API keeps such inputs out, §4.1). A
`forget` drops the notes it names before its own answer is noted. No handler
sends, transfers or closes; every effect of a message is an `Order`, a result or a note, carried out by a state
function. The reply handler (`reply` row) records a service's `out` larger than `bounds.result` as
`{too_large: {bytes, outcome}}`, keeping the ends it names.

## A.5 State functions

[now] one `@state` without a control field (`admin.py:73-80`). [new] the control field `phase`, with three states, one
responsibility each (README §8a); `ending` (set by the `end` handler) says that `end` was taken. Carrying out orders is
the Admin User's one service and stays in `serve`, also after `end`; `ending` gives back and nothing else.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `serve` (SERVE) | carry out each order, in input order | inputs (orders) | calls, deliveries, give-backs | `ENDING` when `ending` and nothing is outstanding |
| `ending` (ENDING) | give every end back | no order, no outstanding call, no owed answer | every end | `ENDED` |
| `ended` (ENDED) | terminate | no end in view | — | — |

**`serve` (SERVE)**
1. *Meaning:* carry out the orders taken, in input order, then tend the keyed bookkeeping.
2. *Precondition:* handlers of this activation have run.
3. *Guards, per order, in priority order:* a named end (`to`, `registry` for a delivery, `give`) not in `ends` or not
   owned, or `give == to` → result `refused(no_such_end)`; [new] a `give_back` whose end has an outstanding call →
   stays in `orders` (taken again once that call is answered); otherwise by kind. Then (d): `ending`, no order, no
   outstanding call, no owed answer → enter ENDING.
4. *State:* reads `ends`, `calls`; changes `orders`, `ends`, `results`, `calls`, `links`, `answers`.
5. *Channel operations:* `deliver`: duplicate `ends[registry]`, transfer the new end over `ends[to]`, send `env {d}`,
   `results[key] = ok {d}`. `call`: if `give`, remove it from `ends` and transfer it over `ends[to]` with
   `req.ep = ref(give)`; send `call` (keyed, `about = key`). [new] `give_back`: transfer `ends[name]` over itself, remove
   it, `results[key] = ok {}`. Then `tend` (shared bookkeeping, starting no request): owed replies, `release`, closing
   channels whose other end came back with nothing unread.
6. *Backend:* none.
7. *Commits:* one per order, holding its removal from `orders`, its result and its sends; the first also holds the
   handlers' changes. Then the `tend` sends and the `enter` of (d) in the final commit.
8. *Next control state:* ENDING (d), else SERVE.
9. *Rest:* no order that can be carried out and nothing to tend: the function changes nothing (Rest). Inputs keep it
   offered (`accepts_input`), so no empty commit. A callee that never answers keeps it in SERVE with `ending` set
   (stated, not hidden).
10. *Recovery:* lost before order *k*'s commit: it is still in committed `orders` and is carried out by the next Worker;
    lost after: its call was sent with its removal, so never twice; the reply waits in the channel.

**`ending` (ENDING)** [new]
1. *Meaning:* give every end back.
2. *Precondition:* `ending`; entered by `serve` (d).
3. *Guards:* an order, an outstanding call or an owed answer (none can arrive after `end` but a reply or a refusal
   noted by a handler) → enter SERVE; else give back.
4. *State:* finally `ends = {}`.
5. *Channel operations:* every end transferred over itself (`give_back`, `keyed.py:296-299`).
6. *Backend:* none.
7. *Commits:* the give-back and `enter(ENDED)` in one commit.
8. *Next:* ENDED, or SERVE.
9. *Rest:* never.
10. *Recovery:* lost before the commit: `ending` again.

**`ended` (ENDED)** [new]: (1) end the executor; (2) `phase = ENDED`; (3) no end in view; (4) none; (5) `terminate`;
(6) none; (7) the terminating commit is the activation's first; (8) —; (9) ends still returning: Rest; (10) a lost Worker
terminates in the next activation.

## A.6 Backend interface

None. The alias credential and what the operator sends are outside the model; nothing outside decides an order's
meaning, a widening of an end's authority, or when the Admin User commits.

## A.7 Lifetime, clean-up and trust boundaries

- `results`: [new] until `forget`; `notes` [new]: until `forget` only (never pushed out unread); `ends`: until given (`give`,
  delivery's end is the service's) or [new] `give_back`; `orders`: until carried out; keyed `links` until the channel
  closes. Never dropped: an outstanding call or order, or the room reserved for its result.
- **Trust boundary of admission [new, C1]:** the limit on inputs reaching the Admin User is kept by the input API in
  front of the alias `admin` (Part I §4.1), outside the model, over all clients together; it reads the published
  `notes` and refuses new inputs while the ring is full. The Admin User's own bound is 256 keys, the reserved result
  room and 64 notes, enforced in its handlers, which never overwrite an unread note.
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
  1 operator  input {op: frobnicate, key: k}                          handler: notes += {k, refused(bad_order)}

no room [new, C1]
  1 operator  input call {key: k9, ...} with 256 keys held            handler: notes += {k9, refused(no_room)}; nothing sent
  2 operator  input forget {key: f, keys: [k1 … k40]}                  handler: 40 results dropped; notes += {f, ok {}}
  3 operator  input call {key: k10, ...}                              handler: Order appended (room reserved); serve sends it

recovered
  1 Admin     serve: order k sent; Worker lost after the commit
  2 Admin     (next Worker) k not in orders: nothing sent again; reply read when it comes

end [new]
  1 operator  input end {key: e}                                      handler: results[e] = ok {}; ending = true
  2 Admin     serve: a call still out: waits (SERVE)
  3 service   reply                                                   serve: nothing outstanding -> ENDING; ending: gives every end back; ENDED; terminates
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
| A3 | no control field; never ends (`admin.py:73`) | `phase: SERVE \| ENDING \| ENDED`, `ending`; `end` input; `ending` gives back and serves nothing (README §8a) |
| A4 | resolver ends in an answer are not kept | kept as `<key>:resolver:<i>` |
| A5 | `on_other` defers every well-formed message without a handler (`keyed.py:187-191`) | counted in `strays` and consumed |
| A6 | every input taken with no room check (`admin.py:49-62`) | taken only with its result's room reserved; otherwise `refused(no_room)` as a short result in the notes ring (at most 64, never overwritten unread); the input API bounds what arrives over all clients and refuses at admission while the ring is full (decision C1, 28 December) |

**Gaps:**
- A-G1 `results` and `ends` unbounded; every supervisor command adds results under a fresh key
  (`tools/packages/src/entelia_packages/engine.py:145-160`).
- A-G2 a malformed order with a valid key leaves no result; the tool waits until its timeout (`admin.py:59-62`).
- A-G3 a well-formed message with no handler (a `Stop`, an `env`, a prompt) is deferred with no condition and keeps its
  channel from closing (`keyed.py:187-191`, `keyed.py:272-273`).
- A-G4 [newly found] the Admin User has no control field, so it has no state in which it can end.
- A-G5 [newly found] the input handler takes every order with no room check (`admin.py:49-62`): a flood of inputs can
  bring the state past `bounds.service`, and the commit is then refused ([new] A6).

## A.10 Tests

- **Implementation:** every row of A.4 (a used key changes nothing; `give == to` is `no_such_end`; an uncorrelated reply
  counts a stray; a `Stop` to the Admin User is consumed [new]); `serve` and `ending` with the Worker lost after every
  commit (existing: `tests/test_core_construction.py`, the operator calls, gives and delivers with a crash after every
  commit; a key is used once); `forget` and `give_back` shrink the state; `give_back` waits for an outstanding call;
  `end` terminates holding nothing; [new] with 256 keys held, or with no room to reserve a result, an order gets
  `refused(no_room)` in `notes` and nothing is sent, while `forget` and `end` are taken; with 64 unread notes a further
  input is not stored (counted in `refused`) and every earlier note is still there to read, and an input-API test
  refuses inputs from two clients together once 64 are unread, while a `forget` of a held note is admitted; an order after `end` gets `refused(ending)`; a reply larger than `bounds.result`
  is recorded as `too_large` with its ends kept; with eight calls outstanding each reserving `bounds.result`, every
  reply is recorded (no commit refused for size); many `call` inputs taken in one activation, before any is sent, each
  reserve `bounds.result`, so the first that would not fit gets `no_room` and every sent call's reply still fits.
- **Protocol conformance (Part I only):** an operator script calls, delivers, forgets, gives back and ends, reading only
  recorded results and short results; with 300 orders in flight it reads `no_room` for those beyond, never nothing.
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
| any | `call status \| lock \| namespace` ([new] with `limit`, `cursor`, `step`) | read |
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
| run end, management end [new] | `Stop` | notice |
| management end [new] | (no message) its other end comes back into view | counts as `Stop` |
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
| `phase` | `IDLE \| RUNNING \| FAILING \| DONE \| FAILED` ([new] `\| ENDED`) | `IDLE` | [now] the control state; [new] the published stage only (`status`, the run's answer) | [now] `run` handler, `answered` handler, state functions; [new] `IDLE` (→ running), the step reply handlers and `FAIL_STEP` (→ failing), `ANSWER_RUN` (→ done, failed), `ENDING` (→ ended) | fixed | `idle → running → done`, `running → failing → failed`; [new] any → `ended` | — |
| `step` [new] | `IDLE \| SELECT \| CHANGE \| SEND_STEPS \| FAIL_STEP \| ASK_RESOLVERS \| ANSWER_RUN \| ABANDON \| ENDING \| ENDED` | `IDLE` | the control state (B.5) | `ctx.enter` in state functions | fixed | `IDLE` only while `phase = idle`; `ENDING`, `ENDED` only with `stopping` | — |
| `queued` [new] | list[Job] | `[]` | lifecycle changes read through the run end, not yet decided | change handler (append), `CHANGE` (remove) | per change | one per `(end, key)`; with `record` ≤ 32 | 32 with `record` |
| `plan` | list[Step] | `[]` | the plan | `run` handler | once | `plan_error(plan)` false | one message |
| `steps` | map[id, StepState] | `{}` | each step's status and answer | `IDLE` (creates), `answered`, `SEND_STEPS` (sent), `FAIL_STEP` (failed) | at `run`; for life | keys = plan ids; `st` only forward; `st == sent` ⇔ an outstanding call `purpose = step` with `about = id` (`configurator.py:317-321`) | plan size × one result |
| `ends` | map[name, Endpoint] | `{}` | `root` and ends answers gave | `run` handler, `answered`, `SEND_STEPS`, `ANSWER_RUN` | at `run`/answers; given with a step or the run's answer | every value owned while held | ≤ 1 + 2 × steps |
| `run` | Job \| None | None | the `run` request until answered | `run` handler (recorded), `IDLE` (refused when stopping), `ANSWER_RUN` | — | set ⇔ `phase` in running, failing, or a `run` recorded and not yet accepted | one |
| `run_end` [new] | Endpoint \| None | None | the end changes and `Stop` are accepted through | `run` handler | at `run`; for life | set ⇔ `run` was read | one |
| `manage` [new] | Endpoint \| None | creation (`init.manage`, the creator's choice; none if absent) | the management end: `Stop` only (A6) | K (→ None when its channel closes) | creation | never `run_end`; never lent | one |
| `failed` | id \| None | None | the step that failed the run | `answered`, `FAIL_STEP` | once | — | — |
| `lock` | map[package, Entry] | `{}` | hosted versions, a switch in an entry | `IDLE` (the run's), `CHANGE`, `ABANDON` [new] | — | one switch per package | packages × entry; [new] each Entry ≤ 64 KiB (C2); within `bounds.service` |
| `changes` | list[{op, package, out, entry?}] | `[]` | lifecycle requests, refusals included, with what a restore to that point hosts | `IDLE`, `CHANGE`, `ABANDON` | per request; [new] oldest beyond 256 dropped | — | [now] unbounded (gap C-G6); [new] 256 |
| `generation` | int | 0 | version of lock/policy/switch | `CHANGE`, `ABANDON` | — | only grows | — |
| `policy` | `{version, withdrawn, log, complete, acked}` | zeros | withdrawal policy | `CHANGE` | — | `log` consecutive up to `version` [now]; [new] from its oldest kept; `complete ≤ version` | [new] `log`: entries above `complete` + 256; `acked` providers ≤ 16 KiB (C2) |
| `uninstalled` | map[package, Entry] | `{}` | entries whose hosting ended | `CHANGE` | per package ever uninstalled | — | packages ever installed |
| `namespace` | text | `""` | the system's namespace | `IDLE` | once | never changed | short |
| `stopping` [new] | bool | false | `Stop` read through the run end or `manage`, or `manage`'s dual given back | `Stop` handler; K (dual back) | — | only false → true | — |
| `record` [new] | list[Answer] | `[]` | answered changes and `run`, by `(end, key)` | `CHANGE` (every change decided through the run end, `ending` refusals included), `ANSWER_RUN`, `release` handler, K (end closed) | until released or the end closes | one per `(end, key)`; only the run end's answers (other ends' refusals are not recorded) | 32: a change that would make a 33rd is deferred until the run end releases one (B.4) |
| `returning` [new] | list[{job, ep}] | `[]` | an `ep` received with a refused `run`, to transfer back with the refusal | `run` handler | removed when sent | — | calls of one activation |
| `unknown` [new] | list[{step, call_id \| null, what}] | `[]` | unknown effects of the run | `answered` (step, resolver) | removed with the run's answer | — | ≤ steps (+ a composite's list, cut with `more`) |
| `resolvers` [new] | list[{ep, calls}] | `[]` | resolver ends to hand back | `answered` | transferred with the run's answer | each `ep` owned | ≤ steps |
| keyed bookkeeping | `next_key, calls, links, answers, strays` | defaults | as A.3 | as A.3 | | | as A.3 |

`StepState` [now `Step`, `configurator.py:103-105`]: `st: waiting | sent | done | failed` ([new] `| uncertain`),
`out: map | None`, [new] `call_id: text | None` (initial None; set by the `uncertain` reply handler; set to None when
no resolver can be had), [new] `resolver: unasked | asked | got | none` (initial `unasked`; `ASK_RESOLVERS` sets
`asked` in the commit that sends the call, or `none` when the step's end is not owned; the `resolver` reply handler
sets `got` or `none`; the `uncertain` reply handler sets `none` when the answer gives no `call_id`; only forward). `Pending.purpose`: `step`,
[new] `resolver`.

## B.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| README §1 | `call` (any op) | any | — | any | keyed: shape; size (`too_large`); `op ∈ OPS` (`unknown_op`) | `answers += refusal` | consume | K |
| README §7 | `call` with no room, or same `(end, key)` still waiting (incl. [new] the `run` job) | any | — | any | `full()`, `waiting()` (`keyed.py:161-163`) | none | **defer until** an answer is sent and room is free, or the waiting one is answered | K of the next state function |
| README §1 [new] | change through the run end while `record` holds 32 answers | run end | run end | any | not a repeat of a recorded key | none | **defer until** a `release` from the run end, or that end coming back, removes a recorded answer. The run end's holder makes that room: the Admin User sends `release` for each key whose answer it has recorded (keyed `release_keys`), so only a holder that never releases waits, and only for its own changes | the current state function |
| §4.2 | `call run`, first | any | any | `phase = idle`, [new] not stopping | `plan_error` false; `ep` owned; [new] every `lock` Entry ≤ 64 KiB (else `bad_plan`) | [new] `run`, `ends = {root}`, `run_end = via` recorded; `IDLE` accepts it (plan, steps, lock, namespace, changes), as the code does (`configurator.py:439-471`) | consume | `IDLE` |
| §5.2 | `call run`, refused | any | any | any | `already_run`, `bad_plan`, `no_admin_end`, [new] `ending` (stopping) | `answers += refusal`; [new] an owned `ep` → `returning` | consume | K (and [new] the transfer back) |
| §5.2 [new] | `call run` repeat, same `(end, key)`, answered | any | — | after the answer | in `record` | `answers += recorded` (`conflict` if the request differs) | consume | K |
| §4.3 | `call status \| lock \| namespace` | any | any | any | [new] `limit` in range; `cursor` one this Configurator made (`lock`: at the current `generation`, else `cursor_stale`); `step` a plan id (else `no_such_step`) | `answers +=` [new] one page, bounded to `bounds.result` (C2: `status` pages in plan order, `lock` walks lock, uninstalled, withdrawn, log), or the one step; [now] the whole, unbounded (C-G10) | consume | K |
| §4.4 | change | run end ([now] any) | run end | not `phase = idle` [new]; not stopping (the next row) | [new] `record` by `(end, key)`: same → recorded, other → `conflict` (answered here); the same `(end, key)` in `queued` → **defer until** `CHANGE` has decided it | [now] `lock_change` decided here; [new] `queued += job`, decided by `CHANGE` | consume | `CHANGE` |
| §5.3 [new] | change, not through the run end | other | — | any | — | `answers += refused(not_permitted)` | consume | K |
| §5.3 [new] | change before `run` | any | — | `phase = idle` | — | `answers += refused(not_configured)` | consume | K |
| §8 [new] | change after `Stop` | run end | — | stopping | as the change row; whether it finishes a change in progress (`advance` of a switch in `fencing`/`activating` to its next phase, or `acknowledged`, A5) is decided by `CHANGE` on the committed lock | [new] `queued += job`; `CHANGE` answers `refused(ending)` and records it | consume | `CHANGE` |
| §4.2 | `reply` to a step, `ok` | the step's end | — | `phase` running, failing | `calls[key]` matches | `steps[id] = done, out`; owned `ep` → `ends[id]`, with `pair` the dual → `ends[id:peer]`; [new] a composite's `unknown`/`resolvers`: entries → `unknown`, owned ends → `resolvers` | consume | `SELECT` |
| §5.2 | `reply` to a step, `refused` | the step's end | — | `phase` running, failing | matches | `steps[id] = failed`; first: `failed = id`, `phase = failing` ([now] `ctx.enter(FAILING)`) | consume | `SELECT` |
| §6 [new] | `reply` to a step, `uncertain` | the step's end | — | `phase` running, failing | matches | `steps[id] = uncertain, call_id` ([now] `failed`, `configurator.py:375`); `unknown` entry; first non-`ok`: `failed = id`, `phase = failing` | consume | `SELECT` → `ASK_RESOLVERS` |
| §6 [new] | `reply` to `resolver` | the step's end | — | `phase` failing | matches | `ok {ep}` owned → `resolvers += {ep, calls: [call_id]}`, `resolver = got`; otherwise the `unknown` entry's `call_id = null`, `resolver = none` | consume | `SELECT` |
| README §1 | `reply` uncorrelated | any | — | any | no match | `strays += 1` unless both ends ours | consume | none |
| README §1 | `release {below}` | any | caller | any | — | [new] drop `record` entries of that end below `below`; [now] ignored | consume | none |
| §8 [new] | `Stop` | run end or management end | management | any | `via ∈ {run_end, manage}` | `stopping = True` | consume | `IDLE` ends at once (A6); else `SELECT` |
| §3.2 [new] | `Stop` | other | — | any | — | `strays += 1` | consume | none |
| — | other well-formed standard messages | any | — | any | — | [now] deferred with no condition (gap C-G7); [new] `strays += 1` | [new] consume | none |
| — | uninterpretable bytes | any | — | any | — | `strays += 1` | consume | none |

## B.5 State functions

[now] five state functions over `phase`; `done` and `failed` are two lines each but call `after_run`, `tend_all` and
`end_if_done`, and every lifecycle change (`prepare`, `advance`, `abandon`, `upgrade`, `withdraw`, `allow`,
`acknowledged`, `uninstall`) is decided **in the change handler** (`change` → `change_lock` → `lock_change`,
`_prepare`, `_advance`, `configurator.py:280-392, 473-552`): a phase machine of the package lifecycle hidden in a
handler and its helpers, beside the run's own machine hidden in `running`/`failing`/`answer_run`. [new, README §8a]
The control field is `step`, one responsibility per state; `phase` stays the published stage (Part I §4.3 `status`),
changed by the states and handlers named in B.3. A change is recorded by its handler and decided by `CHANGE`. A plan
step's pending record (README §8a) is its `st`: `waiting` is wanted, `sent` asked, `done` ready, `failed` or
`uncertain` failed; a resolver's is `resolver` (`unasked`, `asked`, `got`, `none`).

| State | Responsibility | Waits for | Sends / decides | Next |
|---|---|---|---|---|
| `IDLE` | accept the `run`, or end if stopped first (A6) | `run` (handler), `Stop` | accepts the plan | `SELECT`, `ENDING` |
| `SELECT` | selector: K, then read state and enter the state that has work | — | K's only (replies, give-backs) | the states below; rests when none has work |
| `CHANGE` | decide and answer each queued lifecycle change | `queued` (handler) | the change's answer; `lock`, `policy`, a switch | `SELECT` |
| `SEND_STEPS` | send every ready plan step | steps whose `after` are done and ends owned | each step's call or delivery | `SELECT` |
| `FAIL_STEP` | decide that the run cannot go on: the first waiting step fails | a step waiting with none ready and none sent (`blocked`), or `stopping` (`ending`) | `failed`, `phase = failing` | `SELECT` |
| `ASK_RESOLVERS` | obtain a resolver for each `uncertain` step | `uncertain` steps with `resolver = unasked` | `resolver` calls, together | `SELECT` |
| `ANSWER_RUN` | answer the run and hand every end back | no call out; all done, or failed with every resolver settled | the run's reply with the ends | `SELECT` |
| `ABANDON` | while stopping, abandon each switch still `prepared` (A5) | `stopping`, a `prepared` switch | lock entries restored | `SELECT` |
| `ENDING` | give every end back | `stopping`, no step `sent`, no switch, nothing owed, `quiet`, nothing deferred unread | every end | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

**Bookkeeping K** (`tend_all`), run at the top of every state function, `SELECT` included; it starts no request to
another executor and no outside effect, and no state exists only to run it: [new] each
`returning` end sent back over its caller's end with the refusal, in the same commit as that refusal; [new, A6] when
`manage`'s other end has come back (the creator gave it back), that channel closed, `manage = None` and `stopping =
True` in the same commit: the give-back is the creator's request to end; then `send_answers`, `release_keys`,
`close_returned`.

**`IDLE`**
1. *Meaning:* accept the recorded `run`; [new] end if stopped first (A6). 2. *Precondition:* `phase = idle`.
3. *Guards:* K; (a) [new] `stopping` (a `Stop` through `manage`, or its other end come back): a recorded `run` is
refused `ending` (it never starts), its `ep` to `returning`, `run`, `run_end`, `ends` cleared; nothing owed → enter
ENDING; (b) a recorded `run` → accept: `plan`, `steps` (all `waiting`), `lock`, `namespace`, `changes` (the run's
lock, for retention), `phase = running`, enter SELECT. 4. *State:* `run`, `plan`, `steps`, `lock`, `namespace`,
`changes`, `phase`, `returning`. 5. *Channels:* K's. 6. *Backend:* none. 7. *Commits:* one (the acceptance with its
`enter`, or the refusal). 8. *Next:* SELECT, ENDING, or IDLE. 9. *Rest:* nothing recorded and nothing owed.
10. *Recovery:* lost before the commit: the `run` is still recorded (its handler's commit), accepted again; a lost
Worker before (a)'s commit leaves `stopping` committed (or `manage`'s dual still in view) and the next activation
ends.

**`SELECT`** (selector; it starts no request and changes nothing but `step`, K's records aside)
1. *Meaning:* choose the one state that has work. 2. *Precondition:* `phase ≠ idle`.
3. *Guards:* K first (owed answers, `returning`, returned channels, `manage`'s dual); then, in order: (1) `queued` not
empty → `CHANGE`; (2) `run` set and `failed` unset: `stopping` with a step `waiting` →
`FAIL_STEP`; a ready step (waiting, its `after` all `done`, its named ends owned) → `SEND_STEPS`; no step `sent` and
a step `waiting` → `FAIL_STEP`; (3) `run` set and `failed` set: an `uncertain` step with `call_id` and `resolver =
unasked` → `ASK_RESOLVERS`; (4) `run` set, no call out, and every step `done` or `failed` set → `ANSWER_RUN`; (5)
`run` unset, `stopping`: a switch `prepared` → `ABANDON`; no switch at all, no step `sent`, nothing owed, `quiet` →
`ENDING`. 4. *State:* reads all; K's records. 5. *Channels:* K's only. 6. None. 7. *Commits:* K's; then the `enter`
(with K's last commit when it has one).
8. *Next:* as chosen. 9. *Rest:* none holds (steps `sent` and nothing else; or after the run, nothing owed and not
stopping; or a switch in `fencing`/`activating` waiting for the supervisor's `advance`, which is still taken while
stopping, B.4); K's commits stand. 10. *Recovery:* lost before a K commit: K is done again; nothing else to redo.

**`CHANGE`** [new as a state; now decided in the handler]
1. *Meaning:* decide each lifecycle change recorded by its handler, in the order read, and answer it.
2. *Precondition:* `queued` not empty.
3. *Guards, per change:* `stopping` and not `finishing` (not `advance` of a switch in `fencing`/`activating` to its
   next phase, not `acknowledged`: A5) → `refused(ending)`; otherwise `lock_change` (pure: `prepare` → a switch
   `prepared` at `generation + 1`, or `stale_generation`, `switch_in_progress`, the compatibility refusals; `advance`
   one phase at a time, `fencing` → `activating` only with `evidence`, then `active`; `abandon` only while `prepared`;
   `withdraw`/`allow` → a new policy version; `acknowledged` → `complete`; `uninstall` only withdrawn, acknowledged,
   with no switch, not in the plan (exact type names, C5), with `disabled`; `upgrade` with no switch).
4. *State:* `queued`, `lock`, `policy`, `generation`, `changes` (append; the last 256 kept), `policy.log` (trimmed
   below `complete`), `uninstalled`, `record`.
5. *Channels:* K's; the change's answer.
6. *Backend:* none: the supervisor's statements (`acknowledged`, `disabled`, `evidence`) are taken on trust (§1.2).
7. *Commits:* one per change: its removal from `queued`, the state change (with `generation + 1` when `ok` changed
   the lock or policy), its `record` entry and its answer. The last holds `enter(SELECT)`.
8. *Next:* SELECT. 9. *Rest:* never.
10. *Recovery:* lost before a change's commit: it is still in `queued` and decided again on the same committed state
    (the same answer); after: recorded and answered, never decided twice; a repeat of its key is answered from
    `record` by its handler.

**`SEND_STEPS`**
1. *Meaning:* send every ready step; independent steps go out together and run in parallel at their services.
2. *Precondition:* `run` set, `failed` unset, not `stopping`.
3. *Guards:* K; each waiting step in plan order whose `after` are all `done` and whose named ends are owned.
4. *State:* `steps`, `ends`, `calls`.
5. *Channels:* per step: a delivery duplicates `ends[registry]`, transfers it over `ends[to]`, sends `env`, step
   `done`; a call transfers `give` (removed from `ends`) and sends the keyed call, step `sent`.
6. *Backend:* none.
7. *Commits:* one per step (its status and its send together; the first also holds the handlers'); the last holds
   `enter(SELECT)`. A delivery that makes a further step ready is sent by the next `SEND_STEPS`.
8. *Next:* SELECT. 9. *Rest:* never.
10. *Recovery:* lost before a step's commit: it is still `waiting` and is taken again; lost after: it is `sent` and
    never sent again; its reply is read from the channel (`configurator.py:30-36`).

**`FAIL_STEP`**: (1) Decide that the run cannot go on. (2) `run` set, `failed` unset; `stopping` with a step waiting
([new, A5]), or no step sent and a step waiting with none ready (`blocked`). (3) K; then act. (4) The first waiting step
in plan order fails `refused(ending)` (stopping) or `refused(blocked)`; `failed = id`; `phase = failing`. No new step is
sent; those `sent` are waited for. (5) K's. (6) None. (7) One commit with `enter(SELECT)`. (8) SELECT. (9) Never
rests. (10) Lost before the commit: decided again, the same.

**`ASK_RESOLVERS`** [new]
1. *Meaning:* obtain a resolver for each `uncertain` step, so that the run's answer hands it back (§6).
2. *Precondition:* `failed` set; an `uncertain` step with `call_id` and `resolver = unasked`.
3. *Guards:* K; per such step: `ends[step.to]` owned → ask; not owned → `call_id = null` (in the step and its
   `unknown` entry), `resolver = none`.
4. *State:* `steps`, `unknown`, `calls`.
5. *Channels:* `{op: "resolver", calls: [call_id], rights: ["check", "settle"]}` per step through its end, all sent
   together.
6. *Backend:* none.
7. *Commits:* one, holding every call with its `resolver = asked` (and each `none`), with `enter(SELECT)`.
8. *Next:* SELECT. 9. *Rest:* never.
10. *Recovery:* a resolver asked is committed with its call: never asked twice; its answer is read later.

**`ANSWER_RUN`** (was the helper `answer_run` of `running` and `failing`)
1. *Meaning:* answer the run and hand back every end it holds.
2. *Precondition:* `run` set; no call out; every step `done`, or `failed` set and every resolver call answered.
3. *Guards:* K; then act.
4. *State:* `ends`, `resolvers`, `unknown`, `run`, `record`, `phase`.
5. *Channels:* if the run's caller is there, transfer `root`, every held end (`left`) and [new] every `resolvers` end
   over `run.via`; reply `ok {phase, failed, steps, ep, left, unknown?, resolvers?, more?}` (the lists cut to the
   answer's room, `more: true` if cut; what is cut stays with the operator through the step's end in `left`). [now] if
   the caller is gone, the ends stay held for ever (gap C-G9); [new] each is given back over itself.
6. *Backend:* none.
7. *Commits:* one: the transfers, the reply, [new] its `record` entry, `run`, `unknown`, `resolvers`, `ends` cleared,
   `phase = done | failed`, `enter(SELECT)`.
8. *Next:* SELECT. 9. *Rest:* never.
10. *Recovery:* lost before the commit: nothing sent; answered again from the same state.

**`ABANDON`** [new, A5]: (1) While stopping, abandon each switch still `prepared`. (2) `stopping`, `run` unset, a switch
`prepared`. (3) K; then each such switch. (4) Its lock entry restored (removed for a fresh install), `changes` append,
`generation + 1`. (5) K's. (6) None. (7) One commit with `enter(SELECT)`. (8) SELECT. (9) Never rests. (10) Lost before
the commit: abandoned again from the same state. A switch in `fencing` or `activating` is never abandoned: it waits
for the supervisor's `advance` (taken while stopping), and a policy version above `complete` does not hold the end
(it is the Providers' state, §8).

**`ENDING`** [new]: (1) Give every end back. (2) `stopping`; no step `sent`; no switch; nothing owed; `quiet`; nothing
unread in view. (3) K; a queued change, an answer owed, or anything unread in view → enter SELECT (IDLE before the
run); else act. The "nothing unread" guard is a guard over deliberately deferred messages only: every message a handler
takes is consumed, so what is unread here is a change its handler deferred (the run end's 32 recorded changes full,
until a key is released or that end comes back); `ENDING` reads none of them and gives back no end with one unread (an
unread message blocks the give-back), it enters the state that serves them. (4) `ends = {}`, `phase = ended`. (5) Every end transferred
over itself. (6) None. (7) One commit with `enter(ENDED)`. (8) ENDED. (9) Never rests. (10) Lost before the commit:
ENDING again.

**`ENDED`** [new]: terminate when no end is in view (first commit of an activation); else Rest.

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
- `manage` [new]: from creation until its channel closes (its dual given back, which also ends the Configurator).
- **Trust:** the supervisor (§1.2); the run end's holder is the operator's tool; the management end's holder is the
  creator's choice (Root's entry in the standard system).
- **Sizes [new, C2]:** every read answer is one page within `bounds.result`; an Entry ≤ 64 KiB and `acked` ≤ 16 KiB
  keep the head and one item within it.

## B.8 Traces

```
bootstrap, normal                    (Admin u, Root R, Configurator C)
  1 u  call grantAdmin, create configurator      R  answers ok {ep: a}, ok {}
  2 u  call lookup configurator                  R  answers ok {ep: c}
  3 u  call run {plan} give a, through c         C  handler: run recorded, run_end = c; IDLE accepts
  4 C  SEND_STEPS: create:model sent; commit        R  creates; answers ok {}
  5 C  create:sessions sent (after model)        R  creates; answers ok {}
  6 C  ANSWER_RUN: transfers a and left; ok {phase: done, ...}

a step fails while another is out
  1 C  sends create:x and create:y (independent)
  2 R  answers create:x refused(bad_init)        C  handler: failed, phase failing; nothing more is sent
  3 R  answers create:y ok                       C  ANSWER_RUN: ok {phase: failed, failed: create:x, steps: {x: failed, y: done, z: waiting}}

an uncertain step [new]
  1 C  step t sent to a nonrepeatable test Tool  Tool's Worker lost: uncertain {call_id: c7}
  2 C  handler: t uncertain, call_id c7; phase failing
  3 C  ASK_RESOLVERS: resolver {calls: [c7]} sent      Tool  ok {ep: r}       handler: resolvers += {r, [c7]}
  4 C  ANSWER_RUN: ok {phase: failed, steps: {t: uncertain}, unknown: [{call_id: c7, …}], resolvers: [{ep: r, calls: [c7]}]}

version switch, supervisor crash after fencing
  1 S  prepare {p, manifest, digest, generation: 9}  C  CHANGE: ok {switch: {id: 10, phase: prepared}}
  2 S  advance {p, 10, fencing}                      C  the entry becomes `to`; ok
     (S disables p's old credential, then crashes)
  3 S  (restarted) reads lock: phase fencing; reads the Engine's list: disabled
  4 S  advance {p, 10, activating, evidence}         C  ok
  5 S  issues the new credential; advance {p, 10, active}   C  switch cleared; ok

stopped [new]
  1 S  Stop through the run end                  C  handler: stopping; a switch is in fencing: waits
  2 S  advance … active                          C  CHANGE: ok; ENDING: gives every end back; ENDED; terminates

stopped before run [new, A6]
  1 u  call unregister configurator to root      R  entry removed; the entry's end given back (registry.md §4.5)
  2 C  IDLE: manage's other end in view (K): stopping; nothing owed: ENDING gives every end back; ENDED; terminates

stopped during a run [new, A5]
  1 S  Stop through the run end                  C  handler: stopping
  2 C  FAIL_STEP: create:y still waiting -> failed refused(ending); phase failing; create:x (sent) awaited
  3 R  answers create:x ok                       C  ANSWER_RUN: ok {phase: failed, failed: create:y, ...}
  4 C  ENDING: stopping, nothing under way: gives every end back; ENDED

lock read across pages [new, C2]
  1 S  lock {limit: 64}                          C  ok {generation: 12, lock: {64 entries}, next: "12:64"}
  2 S  prepare {...}                             C  CHANGE: generation 13
  3 S  lock {cursor: "12:64"}                    C  refused(cursor_stale); S reads from the first page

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
| C10 | no management end; no `Stop` before `run` | `manage` named at creation; `Stop` through it, or its dual given back, at any time (A6, 28 December) |
| C11 | `status` and `lock` answered whole (`configurator.py:331-339`) | paged with `limit`/`cursor`; `status {step}`; Entry ≤ 64 KiB, `acked` ≤ 16 KiB; `cursor_stale` on `lock` (C2, 28 December) |
| C12 | — | while stopping no new run step is sent, a waiting step fails `refused(ending)`; only switch phases past `prepared` and `acknowledged` are taken (A5, 28 December) |
| C13 | lifecycle changes decided in the change handler (`configurator.py:473-552`); the run's steps, failure, resolvers and answer in `running`/`failing`/`answer_run`; `done`/`failed` hide stopping, abandoning and ending in `after_run` | control field `step`: `IDLE`, `SELECT` (a selector, running K), `CHANGE`, `SEND_STEPS`, `FAIL_STEP`, `ASK_RESOLVERS`, `ANSWER_RUN`, `ABANDON`, `ENDING`, `ENDED`; `phase` only published; a change recorded by its handler, decided by `CHANGE` (README §8a, 26 December) |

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
  `configurator.py:331-339`): a large plan or lock can exceed a result ([new] C11).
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
  end is consumed and its channel can close; C10 `Stop` through `manage` before `run` and the dual of `manage` given
  back each end an idle Configurator, a `run` in the same activation is refused `ending` with its `ep` returned, and a
  lost Worker before the give-back commit ends in the next activation; C11 a plan of 1,000 steps and a lock of 300
  entries read completely across pages, each page within `bounds.result`, `next` iff cut, a `prepare` between pages
  makes the next `lock` page `cursor_stale`, a 65 KiB Entry is `bad_manifest`; C12 a `Stop` during a run sends no
  further step and the run is answered before the end.
- **Protocol conformance (Part I only):** I-1 an operator script bootstraps, reads `status` and `lock` across pages,
  withdraws and uninstalls a package, stops a Configurator before and after `run`, and checks each refusal name of
  §5.3; I-5 a step whose service is lost answers `uncertain`: the
  run is `failed` [now] / the step `uncertain` [new], and nothing is sent again.
- **Implementation, states [new, C13]:** each state's guard and its recovery before and after each commit; `SELECT`
  starts no request and commits only K's records and its `enter`; no state exists only to run K; a change read during a run is decided between two `SEND_STEPS`
  without delaying a sent step; a change whose key is still in `queued` is deferred, then answered from `record`; a
  `Stop` while a switch is `prepared` and another in `fencing`: `ABANDON` restores the first, `ENDING` waits for the
  second's `advance`; the `status` `phase` values stay those of Part I in every state.
- **Isolation:** I-2 lifecycle changes moved from the handler into a state function of their own (`CHANGE`, now the
  reference design): I-1 and the package lifecycle tests pass unchanged; I-3 an independently written Configurator with the same messages runs the standard
  plan; I-4 a plan whose `root` is a plain test service (not a Registry) runs to `done`, with no Registry, Provider or
  Agent.

---

## Open questions

None. Settled by the decisions of 28 December and now contract text: A5 (a stopping Configurator only finishes
changes in progress, §8), A6 (the management end fixed at creation, §2.2, §8), C1 (`no_room` and admission at the
input API, §4.1, §5.1, §9), C2 (`status` and `lock` paged with stated maximum sizes, §4.3).
