# Admin User (`std.admin`) and Configurator (`std.configurator`)

**Status: final design for SEL v0.1 (Phase 0), for the owner's review.** It builds on the shared contract in
[`README.md`](README.md): the implementation standard (§8a), timed duties (§8b), late answers
(§8c). Base: `feature/sel-reference` `d0172a4`. In Part II every row is **[now]** (the code at `d0172a4` does this, in
the function named) or **[change n]** (the numbered list at the end of that part). In Part I, **[v0.1]** marks a
contract change; everything else is what the code at `d0172a4` does. Code is in `packages/core/src/entelia_core/`
(`admin.py`, `configurator.py`, `definitions.py`, `bootstrap.py`) unless another file is named; `keyed.py` is
`std/src/entelia_std/keyed.py`. The package lifecycle follows [`../proposals/package-lifecycle.md`](../proposals/package-lifecycle.md)
§1 and [`../proposals/package-switch.md`](../proposals/package-switch.md) C2–C5; the operator's view is in
[`../../building-on-sel.md`](../../building-on-sel.md). Nothing here changes Formal, the Engine or the SDK.

Two executors and one file format serve one person, the operator:

- the **Admin User** turns the operator's authenticated inputs into keyed calls and records the answers;
- the **Configurator** runs one plan to build the first system, then keeps the system's package lock and withdrawal
  policy;
- a **System Definition** is the YAML file compiled, outside any executor, into the Configurator's plan.

---

# Part I: public contract

## 1. Purpose

### 1.1 Admin User

- **What it does.** It is the operator's entry into the system, exposed under the alias `admin`. Each input is a
  keyed call through one of its named ends, the delivery of an environment to a newly made child, or the giving back
  of a held end. It records each answer under the operator's key, for the operator to read from its data.
- **What it does not do.** It decides nothing: no policy, no plan, no retry, no reading of a request or an answer
  beyond the ends an answer names. No package and no user ever reaches it: it answers every call
  `refused(unknown_op)` (it serves no operation).

### 1.2 Configurator

- **What it does.**
  1. **Builds the first system, once.** `run(plan)` sends the plan's steps as ordinary keyed calls, in dependency
     order, each at most once, through Root's admin end given with the call. When the run has ended it answers with
     every step's status and gives back every end it holds.
  2. **Keeps the system's package lock and withdrawal policy** for the system's whole life, and serves the package
     lifecycle operations: version switch, upgrade, withdrawal, uninstall.
  3. **Keeps the system's namespace**, made at bootstrap and never changed.
- **What it does not do.**
  - **One plan per system.** `run` is accepted once (`already_run`). A changed System Definition is never applied to
    a running system: no second run, no second Configurator, no diff, no reconcile. **An Agent's later changes never
    go through it.** They use the ordinary contracts: a Registry's admin operations, a Provider's `prov`, an Agent's
    `offer_tool` (`agent.md`).
  - It undoes nothing. Configuration is not a transaction: steps done before a failure stay done.
  - It knows nothing of what the steps build. Its plan may name any end it is given.
  - It does not talk to Workers, the Engine or Providers for the package lifecycle. The platform tool (the
    supervisor) does: it disables and issues Worker credentials (Engine E-10), relays withdrawals to every managed
    Provider through the Admin User, relays each lock change that adds or removes types to Root's `approve`
    ([`registry.md`](registry.md) §4.6a), reports a Provider in `acknowledged` only when its answer says
    `complete: true` ([`provider.md`](provider.md) §4.3), and tells the Configurator what it did. The Configurator
    keeps the committed decision.
- **The supervisor is an explicit trust boundary.** It acts outside the system as the operator's agent, with the
  operator's alias credential. What it states (`acknowledged`'s providers, `uninstall`'s `disabled`, `advance`'s
  `evidence`) is recorded as its statement, named as such in `lock`, and never checked by the Configurator, which
  holds no Provider admin end and reads no Engine list. A system that does not trust the operator's tool cannot rely
  on `complete`, `uninstalled` or a switch's phases.
- **It is never required to use another executor.** Every standard executor is used through an end its caller
  holds; the Configurator only makes the first ends.

### 1.3 System Definition

- A YAML document, `apiVersion: entelia.adventibus.com/v1`, `kind: SystemDefinition`, compiled outside any executor
  into a plan. It names resources (a storage resource, an MCP server, a model), never host paths, commands, secrets
  or Worker placement: the Workers' configuration binds them.
- It is not an executor and is not stored in the system. Only the compiled plan is, in the Configurator.

## 2. Endpoint

### 2.1 Admin User

- **Its ingress** is the alias `admin`; nobody holds a channel end that reaches its inputs.
- **Ends held by name:**
  - `root`: Root's first admin end, given at creation;
  - `<key>`: the end an answer to the call with that key named under `ep`;
  - `<key>:<name>`: each end an answer named under `left` (the Configurator's run answer), for example
    `bootstrap:run:admin:<service>`, a managed Provider's operator admin end, or [v0.1]
    `bootstrap:run:settle:<service>`, Auth's operator settlement end (§4.6);
  - `<key>:resolver:<i>`: each resolver end an answer named under `resolvers`.
- **Passing and giving back:** it gives an end away only with `give` (transferred with a call) or a delivery (a new
  duplicate of a registry end); it gives an end back to its service with `give_back`, once no call of its own is open
  through it, and every end when it ends.

### 2.2 Configurator

| End | What it carries | How it is obtained |
|---|---|---|
| **run end** | `run`, every change of the lock or the policy, the `Stop` notice | the end through which `run` arrived; the Admin User keeps it as `bootstrap:lookup` |
| **management end** | the `Stop` notice; its other end given back counts as `Stop`; every call through it is a read | the creation field `manage`: one of the Configurator's own ends, named by its creator (a Root `create` names its end of the spawn channel with `"$self"`, whose other end Root keeps as the entry `configurator`), or none. Never lent; a duplicate of it is a read end |
| **read end** | `status`, `lock`, `namespace` | any other end, for example a Root `lookup` of `configurator` |

- It takes Root's admin end with `run`; keeps every end an answer names under the step's id until a later step gives
  it; with `pair`, keeps both ends of a channel to itself (`<id>` and `<id>:peer`); returns everything with the run's
  answer: Root's end as `ep`, the rest in `left`, resolvers in `resolvers`.
- Root's admin end is held only during the run.

## 3. Authority

- **Admin User.** Whoever may submit external inputs to the alias `admin` (the alias credential, outside the model):
  the operator, never a user (`docs/spec/security.md`). What each held end may do is decided by the service behind it.
- **Configurator.** Changes only through the run end; from any other end `refused(not_permitted)` (README §6).
  `Stop` through the run end or the management end, or the management end's other end given back (as a Provider's
  parent end, [`provider.md`](provider.md) §4.5); a `Stop` from another end is dropped and counted. Reads through any
  end.

## 4. Operations

### 4.1 Admin User inputs

Each input is one JSON map with a text `op` and a text `key` (at most 128 characters). A key is used once: an input
whose key is waiting, outstanding, answered or noted changes nothing.

| Input | Meaning | Recorded result under `key` |
|---|---|---|
| `{op: "call", key, to: name, req: {op, ...}, give?: name}` | a keyed call through the end `to`; `give` names a held end transferred with the call, whose reference the request carries as `ep` (the end is no longer held) | the service's answer as it came: `ok`, `refused` or `uncertain` |
| `{op: "deliver", key, to: name, registry: name}` | an environment for the child behind the handover end `to`: a new end across `registry`, sent with `env` atomically | `ok {d: EndRef}` |
| `{op: "give_back", key, name}` | give the held end `name` back to its service, so the service can forget its records. [v0.1] From its turn in input order the name is no longer usable: a later order naming it is `refused(no_such_end)`. The end itself goes back once no call of the Admin User through it is outstanding | `ok {}` when it has gone back, or `refused(no_such_end)` |
| `{op: "forget", key, keys: [text]}` (at most 256 keys) | drop those results and those short results | `ok {}` (a short result) |
| `{op: "end", key}` | end the Admin User (§8) | `ok {}` (a short result) |

**Admission.** An order is taken only with room for its result reserved; one it cannot take is answered
`refused(no_room)` under its key. Short results (`no_room`, `bad_order`, `ending`, and the answers of `forget` and
`end`) are kept in one **notes ring** of at most 64, shared by every client of the input API, each until forgotten.
The bound on inputs reaching the Admin User is **assumed of the input API in front of the alias `admin`** (the
Engine's external-input admission, outside the model): it admits at most 64 inputs whose results have not been
read, **counted over all clients together**, never per client, each at most one message (`bounds.message`). While
the notes ring holds 64 unread notes (published in the state, `notes`), the input API refuses every new input to
`admin` at admission (HTTP 429), except a `forget` naming a held note's key. An input that arrives anyway with the
ring full (the deployment did not keep the limit) is consumed unrecorded, counted (`refused`) and [v0.1] **has no
effect**, `end` included. An unread note is never overwritten. There is no queue in the SDK or the Admin User.

Any order may instead get `refused(no_room)`, `refused(bad_order)` or, after `end`, `refused(ending)`, as a short
result. `forget` and `end` are never `no_room`: `forget` is how room is made, `end` the last order.

### 4.2 Configurator: `run`

- **Request:** `{op: "run", plan: [Step], ep: EndRef, namespace?: text, lock?: {package: Entry}}`; `ep` is Root's
  admin end, transferred with the call.
- **Step:**
  - a call: `{id: text, to: name, req: {op, ...}, give?: name, after?: [id], pair?: bool}`; `to` is `root` or the id
    of an earlier step whose answer gave an end;
  - a delivery: `{id, deliver: true, to: name, registry: name, after?: [id]}`;
  - ids are unique and not `root`; every `after` names a step of the plan.
- **Answer:** once the run has ended, always `ok`:
  `{phase: "done" | "failed", failed: id | null, steps: {id: "done" | "failed" | "waiting" | "uncertain"}, ep: EndRef, left: {name: EndRef}, unknown?, resolvers?, more?}`.
  `ep`, every end in `left` and every end in `resolvers` are transferred with the answer.

### 4.3 Configurator: reads (any end)

| Request | Answer |
|---|---|
| `{op: "status", limit?: int (1..256, default 256), cursor?: text}` | `ok {phase: idle \| running \| failing \| done \| failed \| ended, failed: id \| null, steps: {id: {st, outcome, bytes}}, next?: text}`: one page of steps in plan order, each with its status, the outcome of its answer (`ok`, `refused: <reason>`, `uncertain`, or null) and the answer's size |
| `{op: "status", step: id}` | `ok {id, st, out}`: that step's whole answer; `out` is `{cut: true, bytes}` only if it cannot fit one answer |
| `{op: "namespace"}` | `ok {namespace: text}` |
| `{op: "lock", limit?: int (1..64, default 64), cursor?: text}` | `ok {generation, policy: {version, complete, acked}, lock: {package: Entry}, uninstalled: {package: Entry}, withdrawn: [type], log: [entry], next?: text}`: one page |

- **Paging** (README §7): `next` is present if and only if the page was cut, to pass as `cursor`. The plan is fixed
  at `run`, so a `status` cursor (a position in plan order) stays valid for the Configurator's life; each page shows
  the steps as they stand when read. A step summary is at most 512 bytes. A `lock` page walks the `lock` entries by
  package name, the `uninstalled` entries by name, the `withdrawn` types by name, then the `log` by version, each page
  with the head; a `lock` cursor carries the `generation` it was made at, and once `generation` has risen it is
  `refused(cursor_stale)`.
- **Maximum sizes:** an Entry is at most 64 KiB (`prepare` and `upgrade` refuse a larger one `bad_manifest`; a `run`
  whose `lock` holds one is `bad_plan`); `acked`'s provider list at most 16 KiB (`acknowledged` refuses a larger one
  `bad_request`). So the head and one item always fit one answer.

An **Entry** is `{name, version, digest, types: {type: state_version}, ops: {type: {op: input_schema}}, interop,
effects, states?, withdrawn?, withdrawn_at?, switch?}`. `generation` rises with every change of the lock, the policy
or a switch. A step's `st` is one of `waiting`, `sent`, `done`, `failed`, `uncertain`.

### 4.4 Configurator: package lifecycle changes (run end only)

| Request | Answer |
|---|---|
| `{op: "prepare", package, manifest, digest, generation}`: start a switch to a new version, or install a package | `ok {switch: {id, phase: "prepared", to: Entry, from: {version, digest} \| null}}` |
| `{op: "advance", package, id, phase, evidence?}`: `prepared → fencing → activating → active` | `ok {switch}` |
| `{op: "abandon", package, id}` | `ok {abandoned: id}` |
| `{op: "upgrade", package, manifest, digest}`: replace without fencing (a deployment without per-version credentials) | `ok {upgraded, version}` |
| `{op: "withdraw" \| "allow", package}` | `ok {withdrawn \| allowed: package, policy: version}` |
| `{op: "acknowledged", version, providers: [text]}`: the supervisor reports which managed Providers have the policy up to `version` (only an answer with `complete: true` counts, [`provider.md`](provider.md) §4.3) | `ok {complete: int}` |
| `{op: "uninstall", package, disabled: [text]}`: end hosting | `ok {uninstalled, types}` |

- **Compatibility:** the new version is the same package, keeps every type, reads every state version its executors
  may hold (`states`), and keeps every operation with an input schema at least as wide. A type of another package,
  locked or uninstalled, is refused (one type, one implementation).
- **Withdrawal survives versions.** A withdrawn package stays withdrawn on its new version, and types the new
  version adds are withdrawn too, as a new policy version the Providers must acknowledge.

### 4.5 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | a caller of the Configurator | recorded answers of that end below `below` go |
| `Stop` | the Configurator's run end or management end | end the Configurator (§8); from another end dropped and counted |
| (no message) | the management end's other end comes back | counts as `Stop` |

The Admin User takes no notice: anything sent to it that is not a call or an answer is consumed and counted.

### 4.6 System Definition

```yaml
apiVersion: entelia.adventibus.com/v1
kind: SystemDefinition
metadata: {name: standard-agent-system, version: 0.1.0}
parameters:                       # given at install; "${name}" as a whole value
  storage: {type: string, default: users}
services:                         # each becomes a Root entry
  workspace: {type: std.workspace, init: {resource: "${storage}",
              scopes: [{end: "$self", prefix: "/", mode: rw}]}}
  sandbox:   {type: std.provider, init: {policies: {std.sandbox: {init: {spawn: {$ref: self}}, overrides: {}}}}}
  sessions:  {type: std.sessions, init: {grants: {workspace: "$grant:workspace"}}, move: [workspace]}
```

(The fields of each type's `init`, its timed settings included (README §8b), are in each executor's file; the example
only shows the shape.)

Compile rules:
- Each parameter value is checked against its schema; a missing one without `default`, or an unknown one, is refused.
- Each service becomes one step `create:<name>` on `root` (Registry `create`), after every service its `"$grant:"`
  placeholders name; otherwise in written order. Grants among services that cannot be ordered are refused.
- `move` may name only granted services. `description` is laid over the type's own description from its manifest.
- **Operator admin ends.** Every `std.provider` service gets an admin end whose
  other end comes back to the operator: two more steps, `admin:<name>` (a `lookup` of the Configurator's own Root
  entry with `pair`, so it holds both ends of a new channel) and `register:<name>.admin` (the peer end registered in
  Root); the service's `create` then names `"$grant:<name>.admin"` as `init.admin` and moves that entry. The other end
  comes back in the run's `left` as `admin:<name>`, kept by the Admin User as `bootstrap:run:admin:<name>`. A Provider
  definition that sets `admin` itself is refused.
- **[v0.1] Operator settlement ends.** Every `std.auth` service gets, by the same two steps (`settle:<name>`,
  `register:<name>.settle`), a **settlement-only** end named in its `init.operator`: the resolver contract
  ([`tool.md`](tool.md) §2, §4.2: check and settle) over every call of that Auth, plus `resolve {call_id}`
  ([`auth.md`](auth.md)). It cannot make a session, issue, revoke, grant an admin end or stop Auth. The other end
  comes back in `left` as `settle:<name>`, kept as `bootstrap:run:settle:<name>`. An Auth definition that sets
  `operator` itself is refused.
- Every `std.registry` service whose `init` sets no `approved` gets the lock's types as `approved`, with the lock's
  `generation` as `approved_at` ([`registry.md`](registry.md) §2). Root itself gets them at bootstrap.
- **[v0.1] `std.wait` in every plan.** Executors with timed duties spawn `std.wait` themselves
  ([`timing.md`](timing.md)); no step creates one and no definition names it. The plan's types always include
  `std.wait` (package `entelia/core`), so Root approves it, the lock holds its package and `uninstall` refuses that
  package `in_plan`. Which Worker hosts `std.wait` (`timing.md` §III.3) is Worker configuration, never the definition.
- A diagnostic pass reports types not known here and interfaces no type of the plan provides. It is a diagnostic,
  never a refusal.
- Any rule broken: the compile fails with the rule named, and nothing is sent.

### 4.7 Capabilities

- Admin User: none.
- Configurator: `status`, `lock`, `namespace`. A deployment without per-version Worker credentials uses `upgrade`,
  one with them `prepare`/`advance`.

## 5. Results

### 5.1 Admin User

- `refused(no_such_end)`: a named end is not held (or was ordered back), or `give` names `to`. Nothing was sent.
- `refused(bad_order)`: a valid unused key, but an unknown `op` or a malformed order.
- `refused(no_room)`: the order was not taken: 256 keys are held, or the state has no room to reserve its result
  (§9). Nothing was sent. The operator forgets results it has read and sends the order again under a new key.
- `refused(ending)`: an order sent after `end`; nothing was done.
- `no_room`, `bad_order`, `ending` and the answers of `forget` and `end` are short results, in the notes ring, each
  until forgotten; none is pushed out by a newer one.
- **A service's answer larger than the room reserved for it** (`bounds.result`, for example a file's content) is
  recorded as `{too_large: {bytes, outcome, kept: [name]}}`. [v0.1] The ends an answer names are kept only within the
  same room: an answer kept whole and the ends it names fit `bounds.result` together; otherwise it is `too_large`, the
  ends that fit are kept (listed in `kept`) and the others are given back to their services. The operator reads such
  content another way.
- Every other result is the service's answer, unchanged.

### 5.2 Configurator: `run`

- **Refusals:** `already_run`, `bad_plan`, `no_admin_end` (the `ep` was not received), `ending` (stopped first).
  Nothing was sent. An `ep` received with a refused `run` is transferred back with the refusal.
- **`ok` with `phase: done`:** every step is `done`.
- **`ok` with `phase: failed`:** the first step answered `refused` or `uncertain` failed the run; no further step was
  sent; the answer came once every sent step was answered. A plan whose waiting steps can no longer start fails its
  first waiting step as `refused(blocked)`. A step answered `uncertain` has the status `uncertain`, never `failed`
  (README §2, rule 2), and is named in `unknown` (§6). A `Stop` during the run sends no further step: the first
  waiting step fails `refused(ending)`.
- **A step never answered** keeps the run open; `status` shows it.
- **Repeat:** a second `run` under another key is `already_run`; the same key and request gets the recorded answer
  (until it is answered, the repeat waits unread).

### 5.3 Configurator: lifecycle changes

None makes an outside call; none answers `uncertain`; `refused` means nothing changed. Free-text refusals start with a
fixed reason name: `incompatible: <detail>`. Every change is recorded by `(end, key)` until released: the same key and
request gets the recorded answer.

| Request | Refusals |
|---|---|
| `prepare` | `bad_request`, `stale_generation`, `switch_in_progress`, `bad_manifest`, `incompatible: another package`, `incompatible: types of another package: [...]`, `incompatible: <why>` |
| `advance` | `not_locked`, `no_such_switch`, `bad_request`, `not_next`, `no_evidence` (to `activating` without the Engine's evidence that `from`'s credentials are disabled); a phase already reached is answered again with nothing changed |
| `abandon` | `not_locked`, `no_such_switch`, `fenced` (from `fencing` on it only goes forward) |
| `upgrade` | `not_locked`, `switch_in_progress`, the `prepare` compatibility refusals |
| `withdraw`, `allow` | `not_locked`; already so: `ok` with no new version |
| `acknowledged` | `bad_request`; a repeat is harmless (`max`) |
| `uninstall` | `not_locked`, `not_withdrawn`, `not_acknowledged`, `switch_in_progress`, `in_plan`, `not_disabled` (checked last: the supervisor disables the credentials, then asks again) |

Refusals for every change: `not_permitted` (not the run end), `not_configured` (before `run`), `ending` (after `Stop`,
every change except `advance` of a switch in `fencing` or `activating` to its next phase, and `acknowledged`, §8),
`conflict` (the same key with another request). Shared: `unknown_op`, `too_large`. Reads: `bad_request` (a bad
`limit`, `cursor` or `step`), `cursor_stale` (`lock`), `no_such_step`.

### 5.4 What the operator does on each answer

| Answer | What to do |
|---|---|
| `run` → `ok {phase: done}` | the system is built; keep `ep` (Root's admin end) and `left` |
| `run` → `ok {phase: failed, failed: id}` | read `status` for each step's `out`. Steps marked `done` happened. A step marked `uncertain` may have happened: settle it through the resolver handed back (or the step's end in `left`) before acting (§6). Build the rest by direct calls through the returned Root end; there is no second `run` |
| `refused(stale_generation)` | read `lock`, decide again with the new generation |
| `refused(cursor_stale)` | the lock changed between pages; read `lock` again from the first page |
| `refused(no_room)` at the Admin User | nothing was sent; `forget` results already read, then send the order again under a new key |
| `refused(not_disabled)`, `not_acknowledged`, `no_evidence` | do the supervisor's step first (disable credentials, sync the Providers, read the Engine's list), then ask again |
| `refused(in_plan)` | the system's own plan needs the package: withdraw or upgrade it, do not uninstall |
| a result recorded as `uncertain` | the service did not say what happened; settle it with that service (README §5, and §6 below) before repeating under a new key |
| no result yet | the call is outstanding; wait. A lost Worker never loses a result: the reply stays in the channel |

## 6. Effects

- **Neither executor calls an outside system.** The Admin User's calls and the Configurator's steps go to Entelia
  executors; their effects are those executors'. Effect class: logical; a repeat of a recorded change or of an Admin
  key has no second effect.
- **The run is a composite** (README §2, rule 5): it answers for every step, and `refused` only if nothing was sent.
- **Unknown steps.** The run's answer names each `uncertain` step in README §5's shape (`unknown`, `resolvers`,
  `more?`) and hands the resolvers back with `ep` and `left`: for a step whose answer gave a `call_id`, the
  Configurator asks that service for a `resolver` ([`tool.md`](tool.md) §4.2) through the step's end before
  answering; a resolver a composite step's `ok {unknown, resolvers}` carried is passed on as it is. Having handed them
  back, it keeps no duty for them (README §5). A step with no `call_id`, or whose service refuses the resolver, is
  listed with `call_id: null`; the operator settles it through the step's end, returned in `left`.
- **Settling effects through the Admin User [v0.1: stated, no protocol change].** The Admin User routes every
  settlement as an ordinary `call` order and reads none of it:
  - through a **resolver end** it holds (`<key>:resolver:<i>`): `check_effect`, `record_resolution` (`tool.md` §4);
  - through **Auth's operator settlement end** (`bootstrap:run:settle:auth`, §4.6), at any time, settlement only:
    `unsettled`, `check_effect`, `record_resolution`, and `resolve {call_id}`, which tells Auth to look at the ledger
    now for a call handed to the operator ([`auth.md`](auth.md));
  - **in the ledger**, outside Entelia, with the operator's ledger tool (`entelia-effects`,
    `std/src/entelia_std/effects_admin.py`: `effects`, `evidence`, the operator's decision); the Tool or Auth adopts
    it on its own (`tool.md` `ADOPT`, `auth.md` `END_OPERATOR`), and a `resolve {call_id}` through the Admin User
    only makes Auth look sooner.
  The answer is recorded under the operator's key like any other. Which operations exist and who may use them is the
  service's contract; the Admin User needs no change when a service adds one.
- **Lifecycle changes** have no outside effect: each is decided atomically with its answer. The supervisor's outside
  steps (credentials, wheels) are its own.

## 7. Concurrency

- **Admin User:** inputs are taken in their order; orders are carried out one after the other, in input order; a key
  is used once. Answers come in any order. An end ordered back goes back once the calls through it are answered,
  without holding back later orders.
- **Configurator run:** steps with no dependency between them are outstanding together; each is sent at most once
  and its status only moves forward: `waiting → sent → done | failed | uncertain`, `waiting → done` (a delivery),
  `waiting → failed` (blocked or stopped). Several ready steps: the first in plan order goes first.
- **Lifecycle changes** are taken while a run is under way, decided in the order read. **One switch per package at
  a time**, only at the `generation` the supervisor read.

## 8. Lifecycle

- **Creation.** The Admin User is made at bootstrap with Root's admin end; the Configurator by a Root `create`, with
  `manage` (`"$self"` in the standard bootstrap).
- **The lock is committed state.** A restore brings back the lock, the policy and any unfinished switch of its
  generation (`package-switch.md` C5).
- **Authority is returned.** After its run's answer, the Configurator holds no end but the ones it is reached
  through.
- **Ending.** Both may live for the system's lifetime; each has a normal ending for a system taken down. Ending words
  (README §6): only `Stop` (Configurator) and `end` (Admin User).
  - **Configurator:** `Stop` through the run end or the management end, or the management end's other end given back
    (for example by Root's `unregister configurator`, [`registry.md`](registry.md) §4.5). **A stopping Configurator
    only finishes changes already in progress:** it refuses every new lifecycle change `ending`; it still takes
    `advance` of a switch in `fencing` or `activating` to its next phase (past `prepared` old credentials are
    disabled, so it only goes forward, `package-switch.md` C2) and `acknowledged`. A switch still `prepared` is
    abandoned and its entry restored. It does not wait for a policy version to become `complete` (that is the
    Providers' state). A run in progress is not cut short: steps already `sent` are waited for, no new step is sent,
    and the run is answered before the end. Then it gives back every end and terminates. Stopped before `run`, it
    refuses a `run` `ending` (returning its `ep`), gives back every end and terminates. A Configurator created with
    no management end can be stopped only after `run`.
  - **Admin User:** `{op: "end", key}`: every later order but `forget` is answered `refused(ending)`; once no call is
    outstanding and every end ordered back has gone back, every held end is given back and it terminates.

## 9. Limits

- **Sizes.** Each state stays within the shared service limit (`bounds.service`). A plan is at most one message.
- **Admin User.** It takes an order only when fewer than 256 keys are held (orders taken, calls outstanding, ends
  waiting to go back, results) and its state, with `bounds.result` reserved for every call outstanding, every `call`
  order taken but not yet sent and the new one, stays within `bounds.state`; otherwise `refused(no_room)`. An
  accepted call's answer, with the ends it names, always has its room (§5.1). At most 64 short results. Results stay
  until `forget`; ends until given or given back. The numbers 256 and 64 are reference-implementation defaults
  (README §8a), committed in its state (`limits`).
- **Configurator.** The last 256 lifecycle requests; policy `log` entries at or below `complete` once 256 newer
  exist; at most 32 recorded answers until released (a further change waits unread until the caller releases one);
  the plan and step statuses for life (bounded by the one message that carried them). Never dropped: an outstanding
  call or order, a switch under way, a policy version not yet `complete`.
- **Lists:** `status` and `lock` are paged (§4.3).

## 10. Examples

Bootstrap, as the operator's tool sends it, each stage after the previous one's answers:

```
1. call bootstrap:admin   to root  {op: grantAdmin}
   call bootstrap:create  to root  {op: create, name: configurator, type: std.configurator, init: {manage: "$self"}}
2. call bootstrap:lookup  to root  {op: lookup, name: configurator}
3. call bootstrap:run     to bootstrap:lookup  {op: run, plan, namespace, lock}  give bootstrap:admin
```

Withdrawing and uninstalling a package, as the supervisor does:

```
call to bootstrap:lookup                {op: withdraw, package: p}            -> ok {withdrawn: p, policy: 7}
for each managed provider n:
  call to bootstrap:run:admin:n         {op: withdraw, types: [...], version: 7}
                                        -> ok {version: 7, complete: true | false, not_applied?: [...]}
call to bootstrap:lookup                {op: acknowledged, version: 7, providers: [n, ... (complete only)]}
(the supervisor disables p's Worker credentials: Engine E-10)
call to bootstrap:lookup                {op: uninstall, package: p, disabled: [...]}  -> ok {uninstalled, types}
call to root                            {op: approve, types: <the lock's types>, at: <generation>}
forget {keys: [...]}                     (the tool drops what it has read)
```

Settling a credential call that Auth handed to the operator ([v0.1]):

```
entelia-effects evidence c42 --ledger ...                          (what is known; the operator decides)
call k1 to bootstrap:run:settle:auth {op: record_resolution, call_id: c42, ...}   -> ok
  or, after writing the decision in the ledger:
call k1 to bootstrap:run:settle:auth {op: resolve, call_id: c42}                  -> ok
forget {keys: [k1]}
```

No Agent, Session or Model takes part.

---

# Part II-A: reference implementation of the Admin User

## A.1 What it provides

The operator's one door into a running system: it passes each authenticated order through an end it holds by name,
hands out ends (`give`, `deliver`), gives ends back, and collects every answer under the operator's key for the
operator's tool to read from its data. It is usable by any tool that can post inputs to the alias and read the
state; the supervisor and the bootstrap are its two users in SEL. It needs no other executor to exist beyond the ends
it is given.

## A.2 Message inventory

| In / out | Endpoint | Message | Keyed | Answer / effect |
|---|---|---|---|---|
| in | alias `admin` (input) | `call`, `deliver`, `give_back` | by the operator's `key` | recorded result, or a short result |
| in | alias `admin` | `forget`, `end` | by `key` | short result |
| in | alias `admin` | malformed order (valid key), used key, not JSON / no text `op` or `key` | — | `bad_order` note; nothing; nothing |
| in | a held end | `reply` matching an outstanding call (end, key, request) | yes | recorded under the order's key |
| in | any end | `reply` matching nothing | — | counted (`strays`) |
| in | any end | `call` | yes | `refused(unknown_op)` or `refused(too_large)` |
| in | any end | `release`, `Stop`, `env`, any other notice, bytes of no message | — | consumed, counted |
| out | `ends[to]` | `call {key, req}` (with `give`'s end transferred) | yes | — |
| out | `ends[to]` | `env {d}` with a new duplicate of `ends[registry]` transferred | no | — |
| out | a caller's end | `reply … refused(unknown_op \| too_large)` | yes | — |
| out | each called end | `release {below}` | — | — |
| out | an end | the end itself, transferred over itself (`give_back`, surplus ends, ending) | — | — |

Every input is consumed in the activation that sees it. No message is temporarily untakable.

## A.3 Handlers

| # | Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|---|
| H1 | input, nothing to record | not JSON, no text `op`; or key not text, over 128 chars, or used (in `orders`, `calls`, `returning`, `results`, `notes`) | — | none | `on_order`, `used` [now; `returning` in `used`: change 1] |
| H2 | `forget` | input `forget {key, keys}` | `keys` a list of ≤ 256 texts, else `bad_order` note | drop `results[k]` and the note of `k` for each `k` (open keys untouched); then `note(key, ok)` | `on_order` [now] |
| H3 | after `end` | any order but `forget` | `ending` | `note(key, refused(ending))` | `on_order` [now] |
| H4 | `end` | input `end {key}` | not `ending` | `note(key, ok)`; `ending = true` only if the note was kept | `on_order` [change 3] |
| H5 | order taken | input `call`, `deliver`, `give_back` | well formed (`order`); fewer than `limits.keys` held and room reserved (`fits`) | `orders += Order(kind)` | `on_order`, `order`, `fits`, `held` [now; `held` counts `returning`: change 1] |
| H6 | order not taken | as H5 | `order` fails → `bad_order`; `fits` fails → `no_room` | `note(key, refused(...))` | `on_order` [now] |
| H7 | note | (every short result) | ring below `limits.notes` | append the note; else `refused += 1`, nothing else | `note` [now] |
| H8 | answer | `reply` matching `calls[key]` | same end, key, request | `results[about] = out`; owned ends named under `ep`, `left` (`<about>:<name>`), `resolvers` (`<about>:resolver:<i>`) go to `ends` **while the result and they fit `bounds.result`**; else the result is `too_large {bytes, outcome, kept}` and ends beyond the room go to `returning` with no key | keyed `on_reply` → `settled` → `answered` [now; room rule: change 2] |
| H9 | stray answer | `reply` matching nothing | — | `strays += 1` unless both ends are ours | keyed `on_reply` [now] |
| H10 | call to it | `call` | keyed shape, size, `op` (it serves none) | `answers += refused(unknown_op \| too_large)`; our own call returned to us settles `returned` | keyed `on_call` [now] |
| H11 | release | `release` | — | none | keyed `on_release` [now] |
| H12 | anything else | every other notice, bytes of no message | — | `strays += 1` | keyed `on_other` [now] |

No handler sends, transfers or closes. Every effect of an input is an `Order`, a result or a note, carried out by a
state function.

## A.4 Private state

`AdminState`, **format 6** [change 1; `d0172a4` is format 5].

| Field | Type, initial | Meaning | Invariant |
|---|---|---|---|
| `phase` | `SERVE \| RETURN \| ENDING \| ENDED`, `SERVE` | the control state (A.5) | `ENDING`, `ENDED` only with `ending` |
| `ending` | bool, false | `end` was taken | only false → true |
| `ends` | map[name, Endpoint], `{root}` | ends held, by name | every value owned; no value also in `returning` |
| `orders` | list[`Order{key, kind: call \| deliver \| give_back, to, req?, give?, registry?}`], `[]` | orders taken, not yet carried out, in input order | — |
| `returning` | list[`Returning{key: text \| null, end}`], `[]` | [change 1] ends due to go back: ordered back (`key`), or beyond an answer's room (no key) | each `end` owned |
| `results` | map[key, answer], `{}` | the result of each finished order | — |
| `notes` | list[`Note{key, out}`], `[]` | the notes ring, published for the input API | `len ≤ limits.notes` |
| `limits` | `{keys: 256, notes: 64}`, creation | policy defaults (README §8a) | fixed |
| `refused` | int, 0 | inputs consumed unrecorded, the ring full | only grows |
| `next_key, calls, links, answers, strays` | keyed bookkeeping (`keyed.py` `ServiceState`) | own calls (`purpose = "order"`, `about` = operator key), what each callee may forget, owed answers, strays | — |

Every key is in exactly one of `orders`, `calls` (as `about`), `returning`, `results`, `notes`. Held keys (`orders` +
`calls` + keyed `returning` + `results`) ≤ `limits.keys`. State + `bounds.result` × (outstanding calls + `call`
orders) ≤ `bounds.state`. A call is started only in `SERVE`. Checked by `check` [now; with `returning`: change 1].

## A.5 State functions

The shared bookkeeping **K** (`tend`) runs at the top of `SERVE`, `RETURN` and `ENDING`: owed replies (README §8a
`upkeep`), and the keyed protocol's own housekeeping: `release` of answered keys, and closing a channel whose other
end came back with nothing unread and nothing needed. It starts no request and reads no backend.

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery (Worker lost before / after a commit) | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` | carry out each order, in input order, through held ends | `orders` not empty (else it rests) | per order: `call` → keyed call through `ends[to]`, `give`'s end transferred; `deliver` → duplicate `ends[registry]`, transfer it over `ends[to]`, send `env`; `give_back` → no channel operation: `ends[name]` moves to `returning` | one per order: its removal from `orders`, its sends, its result (`deliver`: `ok {d}`; any end missing: `no_such_end`) | `RETURN` if a `returning` end has no call of ours outstanding; `ENDING` if `ending` and no order, call, owed answer or `returning`; else `SERVE` (rests) | before: the order is still in `orders`, carried out again; after: removed with its send, never twice; the reply waits in the channel | `serve`, `carry_out_all`, `carry_out` [now; give_back branch and next state: change 1] |
| `RETURN` | give back every end due to go back whose calls of ours are all answered | a `returning` end with no outstanding call through it | each such end transferred over itself; a keyed one records `results[key] = ok {}` | one, for all of them, with `enter(SERVE)` | `SERVE` | before: still in `returning`, given back again; after: gone, its result recorded | `return_ends` [change 1] |
| `ENDING` | give every end back | `ending`; no order, call, owed answer or `returning` | every end in view transferred over itself | one, with `enter(ENDED)` | `ENDED`; `SERVE` if something is open again | before: `ENDING` again | `ending` [now; `returning` guard: change 1] |
| `ENDED` | terminate | no end in view | — | the terminating commit | — | a lost Worker terminates in the next activation | `ended` [now] |

**Why `give_back` has its own state, and `call` and `deliver` do not.** `call` and `deliver` each pass one operator
message through one held end; each is complete, from the Admin User's side, in the commit that sends it; neither
waits for anything; both recover the same way. What differs (a call leaves a pending record; a delivery duplicates a
registry end) is in what is sent, not in when or under what condition, so one state carries both, its per-kind step
written out in `carry_out`. Giving an end back has another effect (authority leaves for good, and the service may
forget its records) and another condition (the Admin User's own calls through that end must be answered first).
At `d0172a4` that wait is a `continue` inside `SERVE`'s loop (`carry_out_all`), and a later order may still use an end
already ordered back. Now `SERVE` takes the order at its turn (the name leaves `ends`) and `RETURN` does the transfer
when it is allowed. `ENDING` stays apart from `RETURN`: it ends the executor (every end in view, then terminate) and
is not an order.

**Rest.** `SERVE` with no order to carry out and nothing for K rests with no hint: inputs and replies wake it. A
callee that never answers keeps the order's key open (and, after `end`, the Admin User in `SERVE`); that is visible
in `calls`, never hidden.

## A.6 Ends

- **Obtained:** `root` at creation; every owned end an answer names under `ep`, `left` or `resolvers` (H8).
- **Passed:** `give` with a call (the end leaves `ends` in the commit that sends it); `deliver` (a new duplicate of
  the registry end, transferred with `env`).
- **Given back:** an ordered `give_back` and an answer's surplus ends, by `RETURN`; every end at `ENDING`.
- **Narrowed:** never by the Admin User; narrowing is an operation of the service behind an end.

## A.7 Lifecycle, timed behaviour, late answers

- **Lifecycle:** created at bootstrap (`bootstrap.py`) with `ends = {root}` and `limits`; ends by `end` (Part I §8).
- **Timed behaviour:** none. The Admin User has no timed setting, spawns no Wait and never rests with a hint.
- **Late answers:** none exist for it: it sets no deadline, so every answer is recorded whenever it comes. A waiting
  limit belongs to the operator's tool; a result it gave up on stays under its key until forgotten (change 4).

## A.8 Replaceability

An independent Admin User must honour Part I §§2.1, 4.1, 5.1, 7, 8, 9: the five inputs and their results, a key used
once, the names `<key>`, `<key>:<name>`, `<key>:resolver:<i>`, short results in a published `notes` ring that is never
overwritten, `no_room` instead of silent loss, and no reading of requests or answers beyond the ends named. The
supervisor and the bootstrap rely on nothing else (they read `results`, `notes` and `ends` from its data).

## A.9 Changes from `d0172a4`

1. **`RETURN` state; `give_back` taken at its turn.** `carry_out` (give_back branch) moves `ends[name]` to the new
   `returning` field instead of transferring; `carry_out_all` loses its skip; new `@state(Phase.RETURN)
   return_ends`; `serve` and `ending` guards count `returning`; `used`, `held` and `check` count it. Format 5 → 6
   (`Phase.RETURN`, `Returning`, `AdminState.returning`). Tests (`tests/test_admin_reference.py`): update
   `test_give_back_waits_for_the_ends_own_call_and_end_gives_every_end_back`; new
   `test_an_end_ordered_back_is_not_used_by_a_later_order` (`give_back e`, then `call to e` → `no_such_end`) and
   `test_a_waiting_give_back_holds_back_no_later_order`; a crash after each `RETURN` commit in
   `tests/test_core_construction.py::test_the_operator_calls_gives_and_delivers_with_a_crash_after_every_commit`.
2. **An answer's ends count in its reserved room.** `answered` keeps the result whole only if it and the ends it
   keeps fit `bounds.result`; else `{too_large: {bytes, outcome, kept}}`, with the ends beyond the room put in
   `returning` (no key). Test: `test_ends_beyond_an_answers_room_go_back` (an answer naming more ends than fit: the
   state stays within `bounds.state`, `kept` lists the kept names, the others come back to their service).
3. **`end` with the notes ring full has no effect.** `on_order` sets `ending` only when its note was kept. Test:
   extend `test_a_full_notes_ring_is_never_overwritten_and_counts_what_it_could_not_keep` with an `end`.
4. **The operator's tool forgets what it has read** (`tools/packages/src/entelia_packages/engine.py`). `AdminUser.call`
   also reads `notes` for its key (a `no_room` or `bad_order` is returned at once, not waited for until the timeout),
   and sends `forget` for each key once read; on start the tool reads and forgets the results left under its own
   prefix by an earlier run that gave up waiting (late results are read, not lost). Test (tools tests): 300
   successive supervisor calls never meet `no_room`; a `no_room` note is returned at once.

---

# Part II-B: reference implementation of the Configurator

## B.1 What it provides

The first build of a system from a compiled plan, by ordinary keyed calls with partial failure stated honestly
(done, failed, uncertain, waiting), and, for the system's life, the package lock and withdrawal policy that the
operator's tool changes and reads. Usable by any holder of Root's admin end with any plan whose steps name services
by their Part I; the supervisor and the bootstrap are its users in SEL. Requires, for a plan's steps, only those
services' contracts; for an `uncertain` step, a `resolver` operation (`tool.md` §4.2).

## B.2 Message inventory

| In / out | Endpoint | Message | Keyed | Answer / effect |
|---|---|---|---|---|
| in | any end | `run` | yes | the run's answer when it ends, or a refusal |
| in | any end | `status`, `lock`, `namespace` | yes | one page |
| in | run end | `prepare`, `advance`, `abandon`, `upgrade`, `withdraw`, `allow`, `acknowledged`, `uninstall` | yes | decided and recorded |
| in | other end / before `run` | a change | yes | `not_permitted` / `not_configured` |
| in | any end | same `(end, key)`: same request / another | yes | recorded answer / `conflict` |
| in | any end | too large, unknown `op` | yes | `too_large`, `unknown_op` |
| in | any end | a call while the state has no room | yes | deferred until room |
| in | a step's end | `reply` to a step's call, to a `resolver` call | yes | digested |
| in | any end | `reply` matching nothing | — | counted |
| in | a caller | `release {below}` | — | recorded answers below go |
| in | run end, management end | `Stop` | — | `stopping` |
| in | management end | (no message) its other end in view | — | counts as `Stop` |
| in | other end | `Stop`, any other notice, bytes of no message | — | counted |
| out | `ends[step.to]` | `call {key, req}` (with `give` transferred); `env {d}` (a delivery); `call resolver` | yes / no | — |
| out | a caller | `reply`: reads, changes, refusals; the run's answer with `ep`, `left`, `resolvers` transferred; a refused `run` with its `ep` | yes | — |
| out | each called end | `release {below}` | — | — |
| out | every end | transferred over itself at the end, or when the run's caller is gone | — | — |

## B.3 Handlers

| # | Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|---|
| H1 | call admission | any `call` | keyed: shape; size → `too_large`; `op ∈ OPS` → `unknown_op`; no room, the same `(end, key)` waiting (including `run`, a queued change) or an earlier call of the caller unread → defer until it is taken | `answers += refusal`, or nothing | keyed `on_call` [now] |
| H2 | `run` | `call run` | recorded `(end, key)` → recorded answer; `stopping` → `ending`; not idle or `run` set → `already_run`; `plan_error`, or a `lock` Entry > 64 KiB → `bad_plan`; `ep` not owned → `no_admin_end` | refused with an owned `ep`: `returning += {job, ep, why}`; refused without: `answers +=`; accepted: `run`, `run_end = via`, `ends = {root}` | `asked` → `start`, `recorded` [now] |
| H3 | read | `call status \| lock \| namespace` | `limit`, `cursor`, `step` well formed; `lock` cursor at the current `generation` (`cursor_stale`); `step` a plan id (`no_such_step`) | `answers +=` one page within `bounds.result` | `asked` → `read`, `status`, `lock_page` [now] |
| H4 | change | `call <lifecycle op>` | idle → `not_configured`; not the run end → `not_permitted`; recorded `(end, key)` → recorded answer or `conflict`; `record` + `queued` ≥ 32 → defer until the run end releases a key or comes back | `queued += job` (decided by `CHANGE`) | `asked` → `change`, `recorded` [now] |
| H5 | step answer | `reply` to a step's call | `calls[key]` matches (end, key, request) | `ok`: `done`, owned `ep` → `ends[id]`, with `pair` the dual → `ends[id:peer]`, a composite's `unknown`/`resolvers` taken in; `refused`: `failed`; `uncertain`: `uncertain` with `call_id` (`resolver = unasked`, or `none` without one), `unknown +=`; the first non-`ok`: `failed = id`, `phase = failing` | keyed `on_reply` → `settled` → `answered` [now] |
| H6 | resolver answer | `reply` to a `resolver` call | matches | `ok {ep}` owned → `resolvers += {ep, [call_id]}`, `resolver = got`; else that `unknown` entry's `call_id = null`, `resolver = none` | `answered` → `got_resolver` [now] |
| H7 | stray answer | `reply` matching nothing | — | `strays += 1` unless both ends are ours | keyed `on_reply` [now] |
| H8 | release | `release {below}` | — | drop `record` entries of that end with integer keys below `below` | `on_release` [now] |
| H9 | `Stop` | `Stop` | `via ∈ {run_end, manage}` | `stopping = true`; else `strays += 1` | `on_stop` [now] |
| H10 | anything else | every other notice, bytes of no message | — | `strays += 1` | keyed `on_other` [now] |

A read's page is computed in its handler (pure) and recorded as an owed answer; K sends it.

## B.4 Private state

`ConfiguratorState`, **format 6** (unchanged).

| Field | Type, initial | Meaning | Invariant |
|---|---|---|---|
| `step` | `Control`, `IDLE` | the control state (B.5) | `IDLE` only while `phase = idle`; `ENDING`, `ENDED` only with `stopping` |
| `phase` | `idle \| running \| failing \| done \| failed \| ended`, `idle` | the published stage (`status`, the run's answer) | `idle → running → done`, `running → failing → failed`, any → `ended` |
| `plan` | list[Step], `[]` | the plan, fixed at `run` | `plan_error(plan)` false |
| `steps` | map[id, `Step{st, out, call_id, resolver}`], `{}` | each step's status and answer; `resolver`: `unasked → asked → got \| none` | keys = plan ids; `st` only forward (`MOVES`); `st = sent` ⇔ an outstanding call `purpose = step`, `about = id` |
| `ends` | map[name, Endpoint], `{}` | `root` and the ends answers gave | owned while held; given with a step or the run's answer |
| `run` | Job \| null | the `run` request until answered | — |
| `run_end` | Endpoint \| null | the end changes and `Stop` come through | set ⇔ a `run` was read |
| `manage` | Endpoint \| null, creation | the management end (`Stop` only) | never `run_end`; null once its channel closed |
| `stopping` | bool, false | `Stop` read, or `manage`'s other end back | only false → true |
| `queued` | list[Job], `[]` | changes read through the run end, not yet decided | one per `(end, key)`; `record` + `queued` ≤ 32 (+1 for the run's answer) |
| `record` | list[Answer], `[]` | the run end's decided changes and the run, until released or the end closes | one per `(end, key)` |
| `returning` | list[`{job, ep, why}`], `[]` | an `ep` received with a refused `run` | sent back with its refusal by K |
| `unknown` | list[`{step, call_id \| null, what}`], `[]` | the run's unknown effects | until the run's answer |
| `resolvers` | list[`{ep, calls}`], `[]` | resolver ends to hand back | each `ep` owned; until the run's answer |
| `failed` | id \| null | the step that failed the run | set once |
| `lock`, `generation`, `policy`, `uninstalled`, `changes` | as Part I §4.3–4.4 | the package lock and policy; `changes` the last 256 requests | `generation` only grows; one switch per package; `policy.log` kept from `complete` − 256 |
| `namespace` | text, `""` | the system's namespace | set once |
| keyed bookkeeping | `next_key, calls, links, answers, strays` | as A.4 | — |

Checked by `check` [now].

## B.5 State functions

K (`upkeep`): each `returning` end sent back with its refusal (over its caller's end, or over itself if the caller is
gone), then `tend` (owed answers, releases, returned channels). It starts no request. [change 1] At `d0172a4` `upkeep`
also turns `manage`'s returned other end into `stopping`; that is a lifecycle observation, not bookkeeping, and moves
into the first guard of the two states that rest (`IDLE`, `SELECT`). Every other state ends in `SELECT` within one
activation, so nothing is missed.

The pending records (README §8a): a step's `st` (`waiting` = wanted, `sent` = asked, `done` = ready, `failed` /
`uncertain` = failed); a resolver's `resolver` (`unasked`, `asked`, `got` / `none`).

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery (Worker lost before / after) | Code function |
|---|---|---|---|---|---|---|---|
| `IDLE` | accept the recorded `run`, or end if stopped first | `phase = idle` | none (K's) | one: the acceptance (plan, steps all `waiting`, lock, namespace, `changes` seeded with the run's lock, `phase = running`), or the refusal `ending` (its `ep` to `returning`) | `SELECT`; `ENDING` if stopped and nothing owed; else rests | before: `run` is still recorded (its handler's commit), accepted again; `stopping` is committed or `manage`'s dual still in view | `idle`, `accept`, `can_end` [now; `manage` guard: change 1] |
| `SELECT` | choose the one state that has work (a selector) | `phase ≠ idle` | none (K's) | K's, then the `enter` | in order: `queued` → `CHANGE`; run open, not failed: stopping with a step `waiting` → `FAIL_STEP`, a ready step → `SEND_STEPS`, a step `waiting` and none `sent` → `FAIL_STEP`; failed with an `uncertain` step `resolver = unasked` → `ASK_RESOLVERS`; run open, no call out, failed or nothing `waiting` → `ANSWER_RUN`; no run, stopping, a switch `prepared` → `ABANDON`; `can_end` → `ENDING`; else rests | nothing to redo | `select`, `ready`, `prepared`, `can_end` [now; `manage` guard: change 1] |
| `CHANGE` | decide and answer each queued lifecycle change, in the order read | `queued` not empty | none: the supervisor's statements are taken on trust (§1.2) | one per change: its removal from `queued`, the change (`generation + 1` when the lock or policy changed, `changes` and `policy.log` trimmed), its `record` entry, its answer; the last with `enter(SELECT)` | `SELECT` | before: still queued, decided again on the same committed state (same answer); after: recorded, a repeat answered from `record` | `decide_changes`, `finishing`, `change_lock`, `lock_change`, `_prepare`, `_advance` [now] |
| `SEND_STEPS` | send every ready plan step | run open, not failed, not stopping; a step `waiting` whose `after` are `done` and whose named ends are owned | per step, in plan order: a call through `ends[to]` (`give` transferred, removed from `ends`), step `sent`; a delivery: duplicate `ends[registry]`, transfer over `ends[to]`, send `env`, step `done` | one per step (status and send together); the last with `enter(SELECT)`. A step a delivery makes ready goes in the next `SEND_STEPS` | `SELECT` | before: still `waiting`, taken again; after: `sent`, never sent again, its reply read from the channel | `send_steps`, `ready_now`, `take` [now] |
| `FAIL_STEP` | decide that the run cannot go on | run open, not failed; stopping with a step `waiting`, or a step `waiting` with none ready and none `sent` | none | one: the first waiting step `failed` (`refused(ending)` or `refused(blocked)`), `failed = id`, `phase = failing`, `enter(SELECT)` | `SELECT` | before: decided again, the same | `fail_step` [now] |
| `ASK_RESOLVERS` | obtain a resolver for each `uncertain` step | failed; an `uncertain` step with `call_id` and `resolver = unasked` | per step, through `ends[step.to]` if held and its other end is elsewhere (`there`): `{op: resolver, calls: [call_id], rights: [check, settle]}`, all together; otherwise `call_id = null`, `resolver = none` | one, with every call and its `resolver = asked`, and `enter(SELECT)` | `SELECT` | before: asked again; after: committed with its call, never asked twice | `ask_resolvers` [now] |
| `ANSWER_RUN` | answer the run and hand every end back | run open; no call out; every step `done`, or failed | the run's reply with `root`, `left` and `resolvers` transferred over `run.via` (each end over itself if the caller is gone); `unknown` cut to a quarter of `bounds.result`, `more: true` if cut | one: the transfers, the reply, its `record` entry, `run`, `ends`, `unknown`, `resolvers` cleared, `phase = done \| failed`, `enter(SELECT)` | `SELECT` | before: nothing sent, answered again from the same state | `answer_run_state`, `answer_run` [now] |
| `ABANDON` | while stopping, abandon each switch still `prepared` | stopping, no run, a switch `prepared` | none | one: each entry restored (removed for a fresh install), recorded in `changes`, `generation + 1`, `enter(SELECT)` | `SELECT` | before: abandoned again from the same state | `abandon`, `prepared`, `change_lock` [now] |
| `ENDING` | give every end back | `can_end`: stopping; no run, call, owed answer, `returning`, queued change, switch; `quiet`; nothing unread in view | every end in view transferred over itself | one, with `ends = {}`, `phase = ended`, `enter(ENDED)` | `ENDED`; `SELECT` (`IDLE` before the run) if something came in | before: `ENDING` again | `ending`, `can_end` [now] |
| `ENDED` | terminate | no end in view | — | the terminating commit | — | terminates in the next activation | `ended` [now] |

**Notes.** A switch in `fencing` or `activating` is never abandoned: `SELECT` rests until the supervisor's `advance`,
which `CHANGE` takes while stopping. "Nothing unread in view" in `can_end` covers only deliberately deferred changes
(H4: the run end's 32 recorded answers full); `ENDING` gives back no end with one unread and re-enters the state that
serves it. `SEND_STEPS` sends calls and deliveries from one state because both are "send a ready plan step", with the
same entry condition and recovery; the difference is the message.

## B.6 Ends

- **Obtained:** `manage` at creation; Root's admin end and `run_end` with `run`; each owned end a step's answer
  names (`ends[id]`, with `pair` also `ends[id:peer]`); resolver ends from a `resolver` answer or a composite's `ok`.
- **Passed:** a step's `give` (removed from `ends` in the commit that sends it); a delivery's new duplicate of
  `ends[registry]`.
- **Given back:** with the run's answer (`ep`, `left`, `resolvers`), or each over itself if the caller is gone; a
  refused `run`'s `ep` with its refusal; every end at `ENDING`.
- **Narrowed:** never.

## B.7 Lifecycle, timed behaviour, late answers

- **Lifecycle:** Part I §8; `IDLE` → the run's states → `SELECT` resting for the system's life → `ABANDON` /
  `ENDING` / `ENDED` after `Stop`.
- **Timed behaviour:** none. The Configurator has no timed setting and spawns no Wait; it never rests with a
  hint. A plan step has no deadline: the run's answer must hand back every end, and a step's ends exist only once it
  is answered; a deadline would end only the wait, not the call (README §8c), and there is nothing else for the run
  to do meanwhile. The operator watches `status`.
- **Hosting `std.wait`** is the deployment's business (Part I §4.6); the plan only counts its type.
- **Late answers:** none: with no deadline, every step answer is the answer and is digested by H5.

## B.8 Replaceability

An independent Configurator must honour Part I §§2.2, 3, 4.2–4.5, 5.2–5.4, 6–9: one run, steps each sent at most once
in dependency order, `uncertain` never turned into `failed`, resolvers handed back, every end returned with the run's
answer, changes only through the run end, recorded by `(end, key)`, paged reads with `cursor_stale`, and the `Stop`
rules. The supervisor and `tests/test_package_lifecycle.py` use only these.

## B.9 Changes from `d0172a4`

1. **`manage`'s returned other end is a guard, not bookkeeping.** Move the check out of `upkeep` into a pure helper
   `stop_asked(ctx)` read as the first guard of `idle` and `select`, which set `stopping`. Test: the existing
   `tests/test_configurator_reference.py::test_the_management_end_given_back_is_a_stop` passes; new in
   `tests/test_core_states.py`: `upkeep` alone never changes `stopping` or `step`.
2. **`std.wait` in every plan.** `definitions.types` always adds `std.wait`. Tests (`tests/test_definitions.py`):
   every compiled plan's types include `std.wait`; `uninstall` of `entelia/core` is `in_plan` while a system runs.
3. **Auth gets an operator settlement end, not an admin end.** `compile_definition` applies the pairing of
   `admin_steps` to `std.auth` services under the names `settle:<name>`, `register:<name>.settle` and sets
   `init.operator = "$grant:<name>.settle"`; `init.admins` is unchanged. Tests: `test_definitions.py`: the standard
   plan has `settle:auth` and `register:auth.settle`, and no `admin:auth`; a bootstrap test: the Admin User holds
   `bootstrap:run:settle:auth`, through which Auth's `unsettled` and `resolve` answer and `session`, `revoke` and
   `grantAdmin` are refused `not_permitted`.
4. **Missing regression test, no code change:** an `uncertain` step. New in `tests/test_configurator_reference.py`:
   `test_an_uncertain_step_hands_back_a_resolver` (a step calling a `nonrepeatable` test Tool answered `uncertain`:
   status `uncertain`, the run `failed`, the answer carries a resolver for its `call_id`; a Worker lost after the
   `ASK_RESOLVERS` commit asks no second one; a step with no `call_id` asks none and is listed with `call_id: null`).
