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

---

# Part I: public contract

## 1. Purpose and boundary

### 1.1 Admin User

- **What it does.** It is the operator's entry into the system, exposed under the alias `admin`. Each input is either a
  keyed call through one of its named ends, or the delivery of an environment to a newly made child. It records each
  answer under the operator's key, for the operator to read from its data [now, `admin.py:1-11`].
- **What it does not do.** It decides nothing: no policy, no plan, no retry. No package and no user ever reaches it: it
  answers every call `refused(unknown_op)` (it serves no operation, `keyed.py:160`).

### 1.2 Configurator

- **What it does.**
  1. **Builds the first system, once.** `run(plan)` sends the plan's steps as ordinary keyed calls, in dependency order,
     each at most once, through Root's admin end given with the call. When the run has ended it answers with every step's
     status and gives back every end it holds [now, `configurator.py:1-38`].
  2. **Keeps the system's package lock and withdrawal policy** for the system's whole life, and serves the package
     lifecycle operations: version switch, upgrade, withdrawal, uninstall [now, `configurator.py:45-75`].
  3. **Keeps the system's namespace**, made at bootstrap and never changed [now, `configurator.py:40-43`].
- **What it does not do.**
  - **It builds the first system only: one plan per system.** `run` is accepted once (`already_run`,
    `configurator.py:344`). A changed System Definition is never applied to a running system: there is no second run,
    no second Configurator, no diff and no reconcile. **An
    Agent's later changes never go through it.** They use the ordinary contracts: a Registry's admin operations by the
    holder of an admin end, a Provider's `prov`, an Agent's `offer_tool` (`agent.md`).
  - It undoes nothing. Configuration is not a transaction: steps done before a failure stay done.
  - It knows nothing of what the steps build (`configurator.py:1-2`). Its plan may name any end it is given.
  - It does not talk to Workers, the Engine or Providers for the package lifecycle. The platform tool (the supervisor)
    does: it disables and issues Worker credentials (Engine E-10), relays withdrawals to every managed Provider through
    the Admin User, and tells the Configurator what it did [now, `supervisor.py:313-352`]. The Configurator keeps the
    committed decision.
- **The supervisor is an explicit trust boundary.** It acts outside the system as the operator's agent, with the
  operator's alias credential. What it states (`acknowledged`'s providers, `uninstall`'s `disabled`, `advance`'s
  `evidence`) is recorded as its statement, named as such in `lock`, and never checked by the Configurator, which holds
  no Provider admin end and reads no Engine list. A system that does not trust the operator's tool cannot rely on
  `complete`, `uninstalled` or a switch's phases.
- **It is never required to use another executor.** Every standard executor is used through an end its caller holds;
  the Configurator only makes the first ends.

### 1.3 System Definition

- A YAML document, `apiVersion: entelia.adventibus.com/v1`, `kind: SystemDefinition`, compiled by
  `definitions.compile_definition` into a plan [now, `definitions.py:125-188`]. It names resources (a storage resource, an
  MCP server, a model), never host paths, commands or secrets: the Workers' configuration binds them.
- It is not an executor and is not stored in the system. Only the compiled plan is, in the Configurator's state.

## 2. Ends and authority

### 2.1 Admin User

- **Input authority:** whoever may submit external inputs to the alias `admin` (the alias credential, outside the model)
  [now, `admin.py:1-2`]. That is the operator, never a user (`docs/spec/security.md`).
- **Ends held by name** [now, `admin.py:31`, `admin.py:64-71`]:
  - `root`: Root's first admin end, given at creation (`bootstrap.py:21-31`);
  - `<key>`: the end an answer to the call with that key named under `ep`;
  - `<key>:<name>`: each end an answer named under `left` (the Configurator's run answer), for example
    `bootstrap:run:admin:<provider>`, a managed Provider's admin end;
  - [new] `<key>:resolver:<i>`: each resolver end an answer named under `resolvers`.
- What each held end may do is decided by the service behind it, not by the Admin User.

### 2.2 Configurator

| End | What it carries | How it is obtained |
|---|---|---|
| **any end** [now] | every operation | a Root `lookup` of the entry `configurator` (`bootstrap.py:57`) |
| **run end** [new] | `run`, and every change of the lock or the policy | the end through which `run` arrived; the Admin User keeps it as `bootstrap:lookup` [now, `supervisor.py:71`] |
| **read end** [new] | `status`, `lock`, `namespace` | any other end |

- **[now]** the Configurator checks no end: anyone holding an end to it may change the lock. Only Root's admin-end
  holders can look it up, so in practice only the operator can.
- **[new]** changes only through the run end; from any other end `refused(not_permitted)` (README §6). The supervisor already calls
  through that end, so nothing changes for it.
- **Root's admin end** is held only during the run, and given back with the run's answer.

## 3. Operations

### 3.1 Admin User inputs

Each input is one JSON map with a text `op` and a text `key`. A key is used once: an input whose key is waiting,
outstanding or answered changes nothing [now, `admin.py:55-56`].

| Input | Meaning | Recorded result under `key` |
|---|---|---|
| `{op: "call", key, to: name, req: {op, ...}, give?: name}` | a keyed call through the end `to`; `give` names a held end transferred with the call, whose reference the request carries as `ep` (the end leaves `ends`) [now, `admin.py:94-100`] | the service's `out` as it came: `ok`, `refused` or `uncertain` |
| `{op: "deliver", key, to: name, registry: name}` | an environment for the child behind the handover end `to`: a new end across `registry`, sent with `env` in one commit [now, `admin.py:88-93`] | `ok {d: EndRef}` |
| **[new]** `{op: "forget", key, keys: [text]}` | drop those results | `ok {}` |
| **[new]** `{op: "give_back", key, name}` | give the held end `name` back to its service (`transfer(e, e)`), so the service can forget its records | `ok {}`, or `refused(no_such_end)` |

- **Refusal recorded by the Admin User itself:** `no_such_end` (a named end is not held, or `give` names `to`)
  [now, `admin.py:86-87`].
- **[now]** an input with a valid key but an unknown `op` or a malformed `req` is ignored and nothing is recorded, so the
  operator waits for nothing (`admin.py:59-62`). **[new]** it is recorded as `refused(bad_order)`.

### 3.2 Configurator: `run`

- **Request:** `{op: "run", plan: [Step], ep: EndRef, namespace?: text, lock?: {package: Entry}}`; `ep` is Root's admin
  end, transferred with the call.
- **Step** [now, `configurator.py:20-28`, `configurator.py:125-140`]:
  - a call: `{id: text, to: name, req: {op, ...}, give?: name, after?: [id], pair?: bool}`; `to` is `root` or the id of
    an earlier step whose answer gave an end;
  - a delivery: `{id, deliver: true, to: name, registry: name, after?: [id]}`;
  - ids are unique and not `root`; every `after` names a step of the plan.
- **Result:** once the run has ended, always `ok`:
  `{phase: "done" | "failed", failed: id | null, steps: {id: "done" | "failed" | "waiting" | "uncertain"}, ep: EndRef, left: {name: EndRef}, unknown?, resolvers?, more?}`.
  `ep` (Root's admin end) and every end in `left` are transferred back in that commit [now, `configurator.py:445-459`].
  This is the composite rule (README §2, rule 5): the run answers for every step, and `refused` only if nothing was sent.
- **Refusals:** `already_run`, `bad_plan`, `no_admin_end` (the `ep` was not received) [now, `configurator.py:344-347`].
  Nothing was sent.
- **Partial failure:** the first step answered `refused` or `uncertain` fails the run; no further step is sent; the
  answer waits until every sent step is answered [now, `configurator.py:381-383`, `configurator.py:405-409`]. A plan whose
  waiting steps can no longer start fails its first waiting step as `refused(blocked)` [now, `configurator.py:400-402`].
  **[new]** a step answered `uncertain` has the status `uncertain`, not `failed`, so the answer never turns an unknown
  effect into a failure (README §2, rule 2). The run's answer then names each such step in README §5's one shape,
  `unknown: [{call_id: str | null, what: {tool?, op?, request?}}]`, `resolvers: [{ep, calls}]`, `more?`, and
  **hands the resolvers back** in the same commit as `ep` and `left`: for a step whose answer gave a `call_id`, the
  Configurator asks that Tool for a `resolver` through the step's end before answering; a resolver a composite
  step's `ok {unknown, resolvers}` carried is passed on as it is. Having handed them back, it keeps no duty for them
  (README §5, item 4). A step with no `call_id`, or whose Tool refuses the resolver, is listed with `call_id: null`;
  the operator settles it through the step's end, returned in `left`.
- **A step never answered** keeps the run open; `status` shows it.
- **Repeat:** [now] a second `run`, under any key, is `already_run`. [new] the same key and request gets the recorded
  answer (§3.4).

### 3.3 Configurator: reads (any end)

| Request | Result |
|---|---|
| `{op: "status"}` | `ok {phase: idle \| running \| failing \| done \| failed, steps: {id: {st, out}}, failed: id \| null}` [now, `configurator.py:335-336`] |
| `{op: "namespace"}` | `ok {namespace: text}` [now, `configurator.py:333-334`] |
| `{op: "lock"}` | `ok {lock: {package: Entry}, generation: int, policy: {version, withdrawn, log, complete, acked}, uninstalled: {package: Entry}}` [now, `configurator.py:331-332`] |

An **Entry** is `{name, version, digest, types: {type: state_version}, ops: {type: {op: input_schema}}, interop, effects,
states?, withdrawn?, withdrawn_at?, switch?}` (`std/src/entelia_std/lock.py:82-90`). `generation` rises with every change
of the lock, the policy or a switch [now, `configurator.py:363-364`].

### 3.4 Configurator: package lifecycle changes

All are decided in the commit that reads them, and each is recorded in `changes`, refusals included
[now, `configurator.py:357-370`]. None makes an outside call; none answers `uncertain`; `refused` means nothing changed.
The free-text refusals start with a fixed reason name: `incompatible: <detail>`.

| Request | Result | Refusals | Repeat |
|---|---|---|---|
| `{op: "prepare", package, manifest, digest, generation}`: start a switch to a new version, or install a package | `ok {switch: {id, phase: "prepared", to: Entry, from: {version, digest} \| null}}` | `bad_request`, `stale_generation`, `switch_in_progress`, `bad_manifest`, `incompatible: another package`, `incompatible: types of another package: [...]`, `incompatible: <why>` [now, `configurator.py:258-274`, `configurator.py:156-174`] | [now] a repeat is `stale_generation`; [new] the recorded answer |
| `{op: "advance", package, id, phase, evidence?}`: `prepared → fencing → activating → active` | `ok {switch}` | `not_locked`, `no_such_switch`, `bad_request`, `not_next`, `no_evidence` (to `activating` without the Engine's evidence that `from`'s credentials are disabled) [now, `configurator.py:277-306`] | a phase already reached is answered again with nothing changed [now, `configurator.py:293-294`] |
| `{op: "abandon", package, id}` | `ok {abandoned: id}` | `not_locked`, `no_such_switch`, `fenced` (from `fencing` on it only goes forward) | [now] a repeat is `no_such_switch`, or `not_locked` for an abandoned install; [new] the recorded answer |
| `{op: "upgrade", package, manifest, digest}`: replace without fencing (a deployment without per-version credentials) | `ok {upgraded, version}` | `not_locked`, `switch_in_progress`, the `prepare` compatibility refusals | [now] applied again, harmless (same entry); [new] the recorded answer |
| `{op: "withdraw" \| "allow", package}` | `ok {withdrawn \| allowed: package, policy: version}` | `not_locked` | already so: `ok` with no new version [now, `configurator.py:224-225`] |
| `{op: "acknowledged", version, providers: [text]}`: the supervisor reports which managed Providers have the policy up to `version` (each Provider's `ok` covers its whole tree below, session Providers included, [`provider.md`](provider.md) §3.3) | `ok {complete: int}` | `bad_request` | harmless (`max`) |
| `{op: "uninstall", package, disabled: [text]}`: end hosting | `ok {uninstalled, types}` | `not_locked`, `not_withdrawn`, `not_acknowledged`, `switch_in_progress`, `in_plan`, `not_disabled` (checked last: the supervisor disables the credentials, then asks again) [now, `configurator.py:229-243`] | [now] a repeat is `not_locked`; [new] the recorded answer |

- **Compatibility** [now, `lock.incompatible`]: the new version is the same package, keeps every type, reads every state
  version its executors may hold (`states`), and keeps every operation with an input schema at least as wide. A type of
  another package, locked or uninstalled, is refused (one type, one implementation).
- **Withdrawal survives versions.** A withdrawn package stays withdrawn on its new version, and types the new version
  adds are withdrawn too, as a new policy version the Providers must acknowledge [now, `configurator.py:188-198`].
- **What the Configurator takes on trust:** the supervisor's statements (§1.2, trust boundary) [now].
- **Before a run** [now] these changes are accepted on an empty lock, and `run` then replaces the lock
  (`configurator.py:351`). [new] they are refused `not_configured` until `run` has been read.

### 3.5 System Definition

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

Compile rules [now, `definitions.py:125-188`]:
- Each parameter value is checked against its schema; a missing one without `default`, or an unknown one, is refused.
- Each service becomes one step `create:<name>` on `root` (Registry `create`), after every service its `"$grant:"`
  placeholders name; otherwise in written order. Grants among services that cannot be ordered are refused.
- `move` may name only granted services. `description` is laid over the type's own description from its manifest.
- **Every `std.provider` service** gets an admin end: two more steps, `admin:<name>` (a `lookup` of the Configurator's own
  Root entry with `pair`, so it holds both ends of a new channel) and `register:<name>.admin` (the peer end registered in
  Root); the provider's `create` then sets `init.admin = "$grant:<name>.admin"` and moves that entry. The other end comes
  back in the run's `left` as `admin:<name>`, kept by the Admin User as `bootstrap:run:admin:<name>`
  [now, `definitions.py:23-30`, `definitions.py:56-62`, `definitions.py:172-181`]. A definition that sets `admin` itself is
  refused.
- `diagnose(plan)` reports types not known here and interfaces no type of the plan provides. It is a diagnostic, never a
  refusal [now, `definitions.py:214-220`].
- Any rule broken: `DefinitionError`, and nothing is sent.

## 4. Capabilities

- Admin User: none.
- Configurator: `status`, `lock`, `namespace` (§3.3). Every Configurator behaves the same; a deployment without per-version
  Worker credentials uses `upgrade`, one with them `prepare`/`advance`.

## 5. Guarantees and limits

- **Each step is sent at most once** and its status only moves forward: `waiting → sent → done | failed`,
  `waiting → done` (a delivery), `waiting → failed` (blocked) [now, `configurator.py:309`, `configurator.py:317-321`].
- **Authority is returned.** After its answer, the Configurator holds no end but the one it was reached through
  [now, `configurator.py:10-12`].
- **The lock is committed state.** A restore brings back the lock, the policy and any unfinished switch of its generation
  (`package-switch.md` C5).
- **One switch per package at a time**, only at the `generation` the supervisor read [now, `configurator.py:261-264`].
- **Admin keys are used once** [now, `admin.py:55`]. One order per commit [now, `admin.py:76-79`].
- **Lifetime and clean-up.** [now] neither executor bounds what it keeps: the Admin User's `results` and `ends` grow
  with every input (every supervisor command adds results under a fresh key,
  `tools/packages/src/entelia_packages/engine.py:145-160`); the Configurator's `changes` grows with every lifecycle
  request. **[new]** the Admin User drops results by `forget` and ends by `give_back` (the supervisor forgets each
  result it has read); the Configurator keeps the last 256 `changes`, policy `log` entries at or below `complete` once
  256 newer exist, and recorded answers until released; its `plan` and `steps` stay for `status` (bounded by the one
  message that carried them). Never dropped: an outstanding call or order, a switch under way, a policy version not
  yet `complete`.

## 6. Failure and recovery as the operator sees it

| Answer | What to do |
|---|---|
| `run` → `ok {phase: done}` | the system is built; keep `ep` (Root's admin end) and `left` |
| `run` → `ok {phase: failed, failed: id}` | read `status` for each step's `out`. Steps marked `done` happened. A step marked `uncertain` [new] may have happened: settle it through the resolver handed back (or the step's end in `left`) before acting. Build the rest by direct calls through the returned Root end; there is no second `run` |
| `refused(stale_generation)` | read `lock`, decide again with the new generation |
| `refused(not_disabled)`, `not_acknowledged`, `no_evidence` | do the supervisor's step first (disable credentials, sync the Providers, read the Engine's list), then ask again |
| `refused(in_plan)` | the system's own plan needs the package: withdraw or upgrade it, do not uninstall |
| a result recorded as `uncertain` at the Admin User | the service did not say what happened; settle it with that service (README §5) before repeating under a new key, unless the operation is `repeat_safe` and the call fenced (`tool.md` §6). A repeat's `ok` does not settle the first call: it closes as `superseded {by}` only when the repeat went through the same end, to the same resource and scope, its result shows the effect achieved, and that service's specification says superseding is safe for the operation (README §5); otherwise the first entry stays until decided from evidence |
| no result yet | the call is outstanding; wait. A lost Worker never loses a result: the reply stays in the channel |

## 7. Endpoint rules

- **Admin User:** keeps every end an answer names (`ep`, `left`); gives an end away only with `give` or a delivery
  [now]; **[new]** gives one back with `give_back`.
- **Configurator:** takes Root's admin end with `run`; keeps every end an answer names under the step's id until a later
  step gives it; with `pair`, keeps both ends of a channel to itself (`<id>` and `<id>:peer`); returns everything with the
  run's answer, Root's end as `ep` and the rest in `left` [now, `configurator.py:372-383`, `configurator.py:445-459`].
- **Ending.** [now] neither ever ends. [new] Both may live for the system's lifetime, and each has a normal ending
  for a system that is taken down:
  - **Configurator:** the `Stop` notice through the run end (the management right; from another end dropped and
    counted, approved 27 December).
    It then refuses lifecycle changes `ending`, waits until no run step is `sent` and no switch is between `fencing`
    and `active` (an unfinished `prepared` switch is abandoned), gives back every end and terminates.
  - **Admin User:** the operator's input `{op: "end", key}`: no new order is taken; once no call is outstanding, every
    held end is given back and it terminates.
  Ending words (README §6): only `Stop` (Configurator) and `end` (Admin User).

## 8. Use with no Agent

Bootstrap, as the operator's tool sends it (`bootstrap.py:37-61`), each stage after the previous one's answers:

```
1. call bootstrap:admin   to root  {op: grantAdmin}
   call bootstrap:create  to root  {op: create, name: configurator, type: std.configurator, init: {}}
2. call bootstrap:lookup  to root  {op: lookup, name: configurator}
3. call bootstrap:run     to bootstrap:lookup  {op: run, plan, namespace, lock}  give bootstrap:admin
```

Withdrawing and uninstalling a package, as the supervisor does (`supervisor.py:322-392`):

```
call to bootstrap:lookup                {op: withdraw, package: p}            -> ok {withdrawn: p, policy: 7}
for each managed provider n:
  call to bootstrap:run:admin:n         {op: policy}                          -> ok {version: 6, ...}
  call to bootstrap:run:admin:n         {op: withdraw, types: [...], version: 7}
call to bootstrap:lookup                {op: acknowledged, version: 7, providers: [n, ...]}
(the supervisor disables p's Worker credentials: Engine E-10)
call to bootstrap:lookup                {op: uninstall, package: p, disabled: [...]}
```

No Agent, Session or Model takes part.

---

# Part II: internal design

## 1. State

### 1.1 `AdminState` [now, `admin.py:21-33`]

| Field | Type | Meaning and invariant |
|---|---|---|
| `format` | `int = 3` | state format |
| `ends` | `map[text, Endpoint]` | held ends by name; set at creation (`root`) and by answers |
| `orders` | `list[Order{key, to, req?, give?, registry?}]` | inputs taken, not yet carried out |
| `results` | `map[text, Out]` | answers by operator key |
| keyed bookkeeping | `calls`, `links`, `answers`, `strays`, `next_key` | `keyed.py:53-60`; each outstanding call's `about` is the operator key |

- **Invariant** (`admin.py:41-44`): a key is in exactly one of `orders`, outstanding `calls`, `results`.
- **Initial:** only `ends` set. **Rest:** `orders` empty. **Termination:** none.

### 1.2 `ConfiguratorState` [now, `configurator.py:108-122`]

| Field | Type | Meaning and invariant |
|---|---|---|
| `format` | `int = 4` | state format |
| `phase` | `IDLE \| RUNNING \| FAILING \| DONE \| FAILED` | control state |
| `plan` | `list[Step]` | set once by `run`; valid by `plan_error` |
| `steps` | `map[id, {st, out}]` | keys equal the plan's ids; `st` moves only by `MOVES`; `st == "sent"` exactly for outstanding calls (`configurator.py:317-321`) |
| `ends` | `map[name, Endpoint]` | `root` and ends answers gave, by step id; empty after the run's answer if the caller was there |
| `run` | `Job \| None` | the `run` request until answered |
| `failed` | `id \| None` | the first step that failed the run |
| `lock` | `map[package, Entry]` | the hosted versions; an entry may carry `switch` |
| `changes` | `list[{op, package, out, entry?}]` | every lifecycle request, in order, with what a restore to that point hosts |
| `generation` | `int` | rises by one with every change of `lock`, `policy` or a switch |
| `policy` | `{version, withdrawn, log, complete, acked}` | `log` is consecutive from 1 to `version`; `complete ≤ version` |
| `uninstalled` | `map[package, Entry]` | entries whose hosting ended, with `disabled` |
| `namespace` | `text` | set by the first `run` that carries one; never changed |

- **Initial:** all defaults (`init/std.configurator.json`). **Rest:** any phase with no order to send. **Termination:** none.

## 2. Handlers

### 2.1 Admin User

| Message | Accept | Ignore | Defer |
|---|---|---|---|
| external input (`admin.py:49-62`) | a valid `call` or `deliver` with an unused key → `orders` | not JSON, no text key, a used key, unknown `op` or bad `req` [new: recorded `bad_order`] | — |
| `call` from anyone | — | answered `refused(unknown_op)` (no `OPS`) | — |
| `reply` (`admin.py:64-71`) | the result under the operator key; ends named under `ep` and `left` kept | an answer to nothing (`strays`) | — |

### 2.2 Configurator

| Message | Accept | Refuse (answer later) | Defer |
|---|---|---|---|
| `call` (shared) | into `asked` | `too_large`, `unknown_op` | no room; same call waiting |
| `run` (`configurator.py:341-355`) | in `IDLE`, a valid plan, `ep` received: set `run`, `plan`, `steps`, `ends`, `lock`, `namespace`; enter `RUNNING` in the reading commit | `already_run`, `bad_plan`, `no_admin_end` | — |
| reads | answered from state | — | — |
| lifecycle changes (`configurator.py:357-370`) | decided and made in the handler; answer later | the reasons of §3.4 | — |
| `reply` (`configurator.py:372-383`) | the step becomes `done` (ends kept; with `pair` also the dual) or `failed`; the first failure enters `FAILING` | — | — |

## 3. Transitions and control states

### 3.1 Admin User: `serve` [now, `admin.py:73-100`]

- For each order, one commit: if a named end is missing, record `no_such_end`; a delivery duplicates `registry`,
  transfers the new end over `to`, sends `env`, records `ok {d}`; a call transfers the `give` end if any and sends the
  keyed call with `about = key`. Then `tend` (answers, releases, returned channels).

### 3.2 Configurator

| State | Guard and work | Next |
|---|---|---|
| `IDLE` | `tend` | `RUNNING` by the `run` handler |
| `RUNNING` (`configurator.py:390-403`) | while a step is ready (waiting, its `after` all done, its ends held): `take` it, **commit**, one step a commit. Then `tend`. If any step is `sent`: stay. If steps still wait: the first fails `blocked` | `FAILING`; else `answer_run` → `DONE` |
| `FAILING` (`configurator.py:405-409`) | `tend`; nothing new is sent | when no step is `sent`: `answer_run` → `FAILED` |
| `DONE`, `FAILED` | `tend`; lifecycle requests still served by the handler | — |

- **`take`** (`configurator.py:429-443`): a delivery duplicates `registry`, transfers over `to`, sends `env` and marks the
  step `done` in the same commit; a call transfers `give` if any, marks the step `sent` and sends the keyed call, in the
  same commit.
- **`answer_run`** (`configurator.py:445-459`): one commit transfers `root` and every held end back over the run's end
  (if its holder is there), replies `ok {...}`, clears `run`, enters `DONE` or `FAILED`.
- Several ready steps: the first in plan order is taken; one per commit.

## 4. Ends held, lent and given back

| Executor | Field | Held | Given |
|---|---|---|---|
| Admin | `ends[*]` | until given with `give`, or [new] `give_back` | never otherwise |
| Configurator | `ends["root"]` | during the run | back with the answer, as `ep` |
| Configurator | `ends[<id>]`, `ends[<id>:peer]` | from the step's answer | to a later step's `give`, or back with the answer in `left` |
| Configurator | `resolvers` [new] | from a Tool's `resolver` answer, or a step's composite answer | back with the run's answer, in `resolvers` |
| Configurator | the run end | for its life | never |

## 5. Backend contract

None: both are logical executors. The package lifecycle's outside actions (Worker credentials, wheels, hand-offs) belong to
the supervisor and the Engine (E-10, `package-switch.md` §3); the Configurator only commits their phases.

## 6. Worker realization

- **Admin User.** A lost Worker resumes from the last commit. An order is carried out in exactly one commit, with its call
  sent in it, so an order is never sent twice; the reply is read whenever it arrives.
- **Configurator, run.** A step is `sent` in the commit that writes its call; a lost Worker resumes from that commit and
  never sends it again; its reply is read from the channel [now, `configurator.py:30-36`].
- **Configurator, lifecycle.** Decided in the reading commit; a lost Worker before it leaves the request unread. The
  supervisor's outside step (disabling a credential, say) may have happened without the Configurator's phase committed;
  the supervisor is idempotent per phase and reads the committed phase and the Engine's credential list after a crash
  (`package-switch.md` C2).

## 7. Traces

```
bootstrap, normal                    (Admin u, Root R, Configurator C)
  1 u  call grantAdmin, create configurator      R  answers ok {ep: a}, ok {}
  2 u  call lookup configurator                  R  answers ok {ep: c}
  3 u  call run {plan} give a, through c         C  run read, RUNNING
  4 C  step create:model sent                    R  creates; answers ok {}
  5 C  step create:sessions sent (after model)   R  creates; answers ok {}
  6 C  answer_run: transfers a and left; ok {phase: done, ...}; DONE

a step fails while another is out
  1 C  sends create:x and create:y (independent)
  2 R  answers create:x refused(bad_init)        C  FAILING; sends nothing more
  3 R  answers create:y ok                       C  no step sent: ok {phase: failed, failed: create:x, steps: {x: failed, y: done, z: waiting}}

version switch, supervisor crash after fencing
  1 S  prepare {p, manifest, digest, generation: 9}  C  ok {switch: {id: 10, phase: prepared}}
  2 S  advance {p, 10, fencing}                      C  the entry becomes `to`; ok
     (S disables p's old credential, then crashes)
  3 S  (restarted) reads lock: phase fencing; reads the Engine's list: disabled
  4 S  advance {p, 10, activating, evidence}         C  ok
  5 S  issues the new credential; advance {p, 10, active}   C  switch cleared; ok

recovered run
  1 C  step s sent; Worker lost after the commit
  2 C  (next Worker) s is `sent`: not sent again; its reply is read; the run goes on
```

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| A1 | `results` and `ends` grow without bound (`admin.py:31-33`) | `forget {keys}`, `give_back {name}` |
| A2 | a malformed order with a valid key is ignored, nothing recorded (`admin.py:59-62`) | recorded `refused(bad_order)` |
| C1 | every Configurator operation through any end (`configurator.py:327-339`) | changes only through the run end (`not_permitted`); reads through any |
| C2 | no keyed record: a repeated change is decided again (`prepare` → `stale_generation`, `uninstall` → `not_locked`) | changes recorded by `(end, key)` until released; the same key and request gets the recorded answer (README §1). Today's only caller, the Admin User, never repeats a key, so nothing breaks now |
| C3 | a step answered `uncertain` is `failed` (`configurator.py:375`) | status `uncertain`, and the step named in the run's `unknown` (README §5 shape) |
| C4 | lifecycle changes accepted before `run`, then `run` replaces the lock (`configurator.py:351`) | `refused(not_configured)` before `run` |
| C5 | `in_plan` matches a type as a substring of each step's JSON (`configurator.py:237`), so `std.ui` matches `std.uix` | match exact type names, as `definitions.types` walks them |
| C6 | `changes` unbounded | the last 256 kept; `log` trimmed below `complete` |
| C7 | an `uncertain` step hands nothing back | `resolvers` in the run's answer (§3.2) |
| C8 | neither executor ends | Configurator `Stop` through the run end; Admin User `end` input |
| D1 | nothing says a definition is applied once | stated (§1.2): no second run, no diff, no reconcile |

## 9. Tests that prove it

**Existing:** `tests/test_configurator_construction.py` (second run refused; replies in any order; a failure sends nothing
more and waits; blocked; a reply echoing another request is no answer; refusals; a whole plan with a crash after every
commit; steps move forward only); `tests/test_configurator.py` (resumes after each kind of failure; Engine restart; a failed
plan drains its sent steps); `tests/test_core_construction.py` (the operator calls, gives and delivers with a crash after
every commit; a key is used once); `tests/test_definitions.py`; `tests/test_package_lifecycle.py` (admin ends per provider;
delayed provisioning; sub-providers; switch survives a kill at each step; uninstall ends hosting only; restore racing a
switch; in-plan uninstall refused); `tests/test_lock.py`, `tests/test_package_lock.py`.

**New:**
- I-1 *From Part I alone:* an operator script written from this file bootstraps, reads `status` and `lock`, withdraws and
  uninstalls a package, and checks each refusal name of §3.4.
- I-2 *Internals changed:* lifecycle changes moved from the handler into a transition of their own; I-1 and the package
  lifecycle tests pass unchanged.
- I-3 *Swapped implementation:* an independently written Configurator with the same messages runs the standard plan.
- I-4 *Generic plan, no Registry, Provider or Agent:* a plan whose `root` is a plain test service (not a Registry) runs to
  `done`, proving the Configurator knows nothing of what it builds.
- I-5 *Failure by published answers only:* a step whose service is lost answers `uncertain`; the run is `failed` [now] /
  the step `uncertain` [new], and nothing is sent again.
- C1: a change through a read end is `not_permitted`. C2: the same `prepare` key repeated gets the first answer.
  C4: `withdraw` before `run` is `not_configured`. C5: uninstalling a package whose type is a prefix of a planned type.
  A1: `forget` and `give_back` shrink the state. C7: a plan step calling a `nonrepeatable` test Tool whose Worker is
  lost: the run's answer carries a resolver for its `call_id`, and the operator settles it. C8: `Stop` waits for a
  switch in `fencing`, then the Configurator terminates holding nothing.

---

## Open questions

None left by the 26 and 27 December decisions. (Later plans, beyond the one plan per system, wait for a need.)

## Gaps found in the code

- The Admin User's `results` and `ends` and the Configurator's `changes` are unbounded; every supervisor command adds
  results with a fresh random key (`tools/packages/src/entelia_packages/engine.py:145-160`).
- A malformed Admin order with a valid key leaves no result, and the tool waits until its timeout (`admin.py:59-62`).
- The Configurator keeps no keyed record (README §1) (C2).
- `uncertain` and `refused` steps are both `failed` in the run's answer (C3).
- Lifecycle changes before `run` are overwritten by it (C4).
- `in_plan` is a substring test (C5).
- The Configurator checks no end for lifecycle changes (C1).
- The per-session `agents` Provider is outside the withdrawal policy, so `acknowledged` can report a withdrawal complete
  while a session Provider still makes the type [now]. [new] it is made in the managed tree and its acknowledgement is
  part of its parent's ([`provider.md`](provider.md) §5, P7; [`session.md`](session.md) §1, §3.1).
