# The shared contract of the standard executors

**Status: proposal, for approval before any service changes.** Every executor specification in this folder builds on
it. **[now]** is how the code behaves at the commit this branch starts from (`entelia-sel` `2534320`); **[new]** is
proposed. Formal and the Engine are not changed by anything here. Revised 25 December after the owner's reviews of the
master plan (`tmp/notes/master-plan.md`, Part 0 and C.4.1).

## 0. Principles

> **Every executor is an independently specified, isolated, and replaceable unit of execution. Composition depends
> solely on explicit public contracts, never on another executor's implementation details.**

**Simple contracts. Rich composition. Explicit execution.**

> **SEL standardizes executor interactions, not executor implementations.** Any executor satisfying the published
> protocol and behavioral guarantees is a compatible implementation, regardless of its language, SDK, private state,
> handlers, transitions, or backend.

- **Three things are kept apart:** the *public contract* (Part I: a communication protocol, like an OpenAPI
  description, binding on every compatible implementation); the *reference implementation* (Part II: SEL's own
  executor, designed precisely, binding only on SEL); and the *SDK* (a general tool for the Entelia execution model).
  Typed message classes are offered for convenience, never required: the same contract can be implemented with the
  Python SDK, the raw level, or another language.
- **Two kinds of test:** *protocol conformance* checks an executor from outside against Part I; *implementation tests*
  check SEL's state, handlers, transitions and recovery against Part II.
- **The contract is external stable; the implementation is replaceable.** Complexity is solved inside an executor;
  interactions between executors stay simple.

- **What is standardised is the meaning of an interaction, not how an executor is built.** The answers, the authority
  rules, the endpoint rules and the recovery promises below are the standard. No executor is required to use a shared
  Tool class, a shared state layout or any `entelia_std` helper; those are conveniences.
- **A normal call is a request and an answer.** The extra contracts (settling an unknown effect, resolvers, delegation,
  discovery) are used only where they are needed, and never shown to a caller that does not need them.
- **An executor's own recovery steps are never exposed to its callers.** A caller sees only the published answers.
- **A caller knows only the other executor's public contract:** which requests exist, which answers can come, which
  authority is needed, and which execution and recovery guarantees are given. Never its private state, backend,
  transitions or number of commits.
- **Each standard executor is useful alone:** a valid endpoint is enough to use it. Registry, Provider and Auth are
  there when a caller needs discovery, creation or credentials, not on every path.
- **The owner of a capability carries its complexity,** as explicit state and transitions of its own, never as logic
  hidden in the SDK.

## 1. Request and answer

- **Request [now]:** `call {key, req}` through the caller's own end; `req.op` names the operation.
- **Answer [now]:** `reply {key, req, out}` on the same channel, matched by end, key and request, in any order. `out` has exactly
  one of `ok`, `refused`, `uncertain`.
- **Repeat [now]:** the same key and request gets the recorded answer. The same key with another request is
  `refused(conflict)`. `release {below}` says which keys the caller will not use again.
- **Other surfaces, same promises [now]:**
  - *Ingress executors* (Session Provider, User Session, Admin User) take authenticated outside inputs, each named by its own
    key (`session`, `(lane, seq)`, `key`), and record exactly one of the three answers below in committed data, with the same
    repeat rule.
  - *Notices* (`withdraw`, `env`, `Stop`, `member`, prompts) have no answer; their effect shows in later answers.
  - An operation that only lends a fresh end may serve a repeat again instead of returning the recorded answer, if its
    specification says so (Registry `lookup` [now]); every other operation records its answer.
- **Authority [now]:** it comes from the end a request arrived through, never from what the request says. An ID, a path or a
  name grants nothing.
- **Holding an end and having authority are different things.** An end lets its holder ask; what it may do through that end
  is decided by the service's own contract and state. A new or duplicated end of a Workspace has no scope until the
  scope's holder `narrow`s or `derive`s it [now]; Auth binds a principal to an end in its state [now]. Every resource
  executor (Device, Sandbox, Model, Auth) states what its ends carry.

## 2. What the three answers promise

| Answer | Promise to the caller |
|---|---|
| `ok` | The operation ended, and this is its result. A failure that the tool itself reported is a result |
| `refused` | This call changed nothing outside, and never will |
| `uncertain` | What happened outside is not known. The service will not try again by itself |

**Four rules follow:**

1. **A tool that ran and failed is `ok`** with the failure inside: a command's exit code [now], an MCP tool's `isError` [new:
   `ok {content, error: true}`].
2. **A caller never turns `uncertain` into `refused`.** An executor whose own answer depends on an uncertain one answers `uncertain`,
   or `ok` with the unknown effect named in it.
3. **`refused` after something was sent needs proof** that nothing happened: the other system said so.
4. **An operation that only reads may answer `refused(unavailable)`** whenever it cannot read, because rule 3 is met without proof.
5. **A composite answers for all of its steps [new].** An executor whose request is served by several calls of its own may
   answer `refused` only if none of those calls changed anything outside. Once one did, it answers `ok` with its own
   result schema saying what was done, for example
   `{"ok": {"status": "partial", "steps": [{"operation": "save", "status": "completed"}, {"operation": "execute", "status": "refused"}]}}`,
   and an unknown step is named in it as in section 5. Each executor says this in its own schema and state; there is no
   workflow runtime.

### Where the code breaks these rules today

| Executor | Today | Proposed |
|---|---|---|
| Workspace | `refused(unavailable)` after a `write` or `delete` that may have landed | `uncertain` for a change; unchanged for a read |
| Every Tool that may repeat a call | `refused(program_error)` after its last attempt, though an attempt may have landed (`idempotent`) | `uncertain`, as `deduplicated` already does |
| MCP | `refused(tool_error)` when the tool ran and said `isError` | `ok {content, error: true}` |
| MCP | `refused(tool_error)` also when the server could not be started | `refused(unavailable)`: true today, wrongly named |
| Model | `refused(backend_error)` for every failure | by kind: rejected → `refused(<kind>)`; lost after sending → `uncertain`, except with a `read` driver |

**Checked and already right:** an MCP server that did its work and died before answering is `uncertain`.

**To check with the Sandbox specification:** a container command whose runtime stops answering is reported `ok` with exit -1.

**A composite that breaks rule 5:** `examples/compositions/script_runner.py` answers `refused` when `Sandbox.run` is refused,
though its own `Workspace.write` already saved the script. It is fixed to rule 5, with a test that loses the Worker between
the two steps.

## 3. What a backend must tell its service [new]

A backend's failure is one of three, and says which. A service maps them and never guesses:

| Backend says | Meaning | Answer |
|---|---|---|
| `NotSent` | Nothing reached the other system | `refused`, or served later by another Worker |
| `Rejected(kind)` | The other system answered that it did nothing | `refused(kind)` |
| `Unknown` | Sent, and no usable answer | `uncertain`; for a pure read, `refused(unavailable)` |

Any other exception counts as `Unknown`. A new backend is tested by making it fail before, during and after its work.

## 4. Effect classes and commits [now]

One executor has one class, the most demanding that any of its operations needs.

| Class | Calls the backend | If the Worker is lost before the result is committed |
|---|---|---|
| `read`, `idempotent` | in the commit that records the result | called again |
| `deduplicated` | the same, with `call_id` as the backend's key | called again while the backend still knows the key; then `uncertain` |
| `nonrepeatable` | after a commit of the intent, once | `uncertain`; never called again |

**One class per Tool executor (Formal `Tool.effectClass`, kept).** A service whose operations differ takes the most
demanding class (`spec/sel.md`: a nonrepeatable Workspace records an intent before reads too). A specification may
publish per-operation repeat safety for callers; that never changes the executor's Formal class, and no per-operation
effect system is added to the SDK. Pure internal computation is not an outside call.

```
nonrepeatable:  read call → commit intent → reserve in ledger → call backend → commit result and reply
                                         └── Worker lost anywhere here ──→ next Worker: commit `uncertain` and reply
```

`uncertain` is said only of an intent already committed. Formal requires it, and the shared code does it on every path.

## 5. Settling an unknown outcome

**[now]** The holder of the call's channel may ask `check_effect` and `record_resolution`, or make a `resolver`: a channel that
can do only that, for the calls it names, to keep or give away. An unsettled entry is never forgotten. At 64 of them from one
end, the Tool refuses every new effect through that end with `unresolved_effects`.

**The gap.** Only the Agent does this, in code of its own. An ordinary executor that passes `uncertain` on, as rule 2 demands,
loses the call's name. Nobody can settle it, and after 64 such calls the executor can never use that Tool again. This was
reproduced with `examples/compositions/word_count.py`: calls 65 to 70 were all refused
(`tests/test_compositions.py`).

**Proposed: whoever answers `uncertain` keeps the duty until someone takes it over.** One small optional part in
`entelia_std` is available to the Agent and to everyone else (no executor must use it), with no change to the SDK:

- the caller's state keeps each unsettled call: whose it is, its `call_id` and its request's name;
- where the Tool can find out by itself (`reconcile`), the caller asks it to;
- otherwise the caller hands a `resolver` to the one it answers.

**Three things are kept apart (decided 26 December).** A second call's success is no evidence about the first.

1. **What happened** is a fact about one call: `happened` or `not_happened`, recorded only with evidence about *that
   call's* effect: the backend's own answer about the call (a lookup by `call_id`, a deduplication record, a version
   written with the call's id), or the caller's inspection (`inspected`), allowed only **while the call is fenced** and
   only with evidence that decides the call's contractual effect (not merely that a file looks unchanged). A passed deadline, a
   gone process or a later successful call is **not** such evidence by itself.
2. **Whether the call can still take effect** (`fenced`): the backend's stated guarantee that the first call can no
   longer land, such as a deadline the backend enforces by refusing late requests, an ended process that was the only
   path, or a version condition that no longer holds. A version fence is permanent only where the backend's versions
   never come back (a filesystem's inode, size and time can recur; such a backend states it cannot give a permanent
   `version` fence). Fenced says nothing about whether it already happened.
3. **Whether sending again is safe** (`repeat_safe`): a property the operation's specification states, given the
   backend's guarantees and concurrent callers. A plain overwrite is not repeat-safe where another caller may write in
   between, because a late first call could overwrite that change; a conditional change on a version is.

A caller may send again under a new key when (3) holds and the first call is fenced or a late landing is harmless; the
first entry stays unsettled. Such an entry is closed only by (1), or by `superseded {by: call_id}` when **all** hold
(decided 26 December): the first call is fenced; the later call went through the same end (no other end), to the same
resource and scope; the later call's result shows the requested effect was achieved (`ok` alone is not enough: a
failed command or a partial sync can be `ok`); and the operation's specification states superseding is safe for it.
`superseded` records that the effect is covered, **not** a claim that the first call did not happen. An entry that is neither decided nor fenced stays, counts against the bound
and is listed (`unsettled`); nothing closes it by guess.

The names every specification uses (`tool.md` §5, §6): closings `happened`, `not_happened`, `superseded {by}`; bases
`reconciled`, `never_started`, `no_effect` (an operation marked `effect_free`), `inspected` (with evidence, while
fenced), `statement` (`happened` only, a decision) and `superseded`; fences `deadline`, `process_gone`, `version`,
each Tool listing those it can establish in `describe.effects.fences`.

**How a resolver travels: (a), decided 25 December.** Refusals and `uncertain` carry no endpoint [now, `programs.md` §2.1],
and that stays. A Tool's own call still answers plain `uncertain`. A composite whose answer depends on an unknown effect it can
hand over answers `ok {…, unknown, resolvers, more?}`, transferring the resolver ends in that commit, as the Agent does today
(under the name `uncertain` [now]). The one shape every specification uses:

```
unknown:   [{call_id: str | null, what: {tool?: str, op?: str, request?: object}}]
resolvers: [{ep: <end>, calls: [call_id]}]
more:      bool            # present and true when the list was cut; the rest stays with the answerer
```

Option (b), an endpoint on `uncertain`, would change a protocol rule and is not taken.

**The five questions, answered:**

1. **Which outside call a resolver stands for:** exactly the `call_id`s the Tool named when it made it; it can do nothing
   else, and it names no other call [now].
2. **Who observes and who decides:** the holder of a resolver may `check_effect` (observe) and `record_resolution`
   (decide: `happened`, `not_happened` [now] or `superseded` [new]; whether sending again is safe is `repeat_safe`,
   not the decision). The first decision recorded is
   final; a later different one is `refused(already_resolved)` [now], kept apart from a key's `conflict`.
3. **When the caller does not take it:** the composite keeps the duty. It keeps each unsettled entry in its own state, asks
   the Tool to `reconcile` where the Tool can find out alone, and lists the entry in its own answers (`unknown`) and in any
   `inspect` it offers. Its entries count against its stated bound; at the bound it refuses new effectful requests with
   `unresolved_effects` rather than forget one.
4. **Delegation through several executors:** a resolver is an ordinary end. Transferring it moves the right; duplicating it
   shares the right, and the first decision still wins. A composite that passes a resolver up keeps no duty for it.
5. **After `release` and after the end:** releasing a call's key never drops its unsettled entry; the Tool keeps it until it
   is decided [now]. An executor with unsettled entries it still owns may end only after transferring their resolvers to the
   one it answers or to its own creator; otherwise it does not terminate. The Tool's own record survives either way.

All of this lives in each executor's state and in one optional helper in `entelia_std`; none of it is an SDK concept, and a
request with no unknown effect carries nothing extra.

**One sentence of `programs.md` §2.2 needs a warning:** "a caller that still wants the effect retries under a new key". That can do the
effect twice, so it may be done only after the first call is settled, or by someone who accepts that.

## 6. Endpoints

- **Lending [now]:** a service that gives access duplicates its own channel and transfers the new end in the commit of its `ok`.
- **Giving back [now]:** the holder transfers the end over itself; the service then holds both ends and closes the channel. An end is
  given back only when no open call uses it.
- **Narrower access is made only by the service itself** (`narrow`, `derive`) [now]. What a duplicate of an end can do is the
  service's to say: some services bind authority to the end in their state (Workspace scopes, Auth principals), so a plain
  duplicate gets nothing; others give every end the same rights. Each specification states which. An executor never passes
  an end to someone who should have less unless the service's contract says that end carries less.
- **Approvals bind to what they approve [new]:** the end (binding), the operation, the tool's revision, `input_digest`
  (`sha256:` + hex of the JCS form of the whole **request actually sent**, after path mapping and fixed fields, not the
  model's raw input) and the `scope`, never a tool name alone. **The only field left out of the digest is a credential
reference** (an opaque reference may be renewed between approval and send); the reference's principal, resource and
scope are inside the digest through `scope`, so a renewal for another principal or scope breaks the approval. **`scope` means the
  authority of the end the call goes through, including its principal**; how long an approval lasts is `expires {uses,
  until?}`, a separate field. A plan's input `range` never uses `"any"` by default; a specification may allow it only
  for a named field with a stated reason (repeat safety is not such a reason). A cut input is approved only after the
  person has seen it whole. The approval's answer is `{choice, note?}`; the asker checks `choice == "approve"` and
  re-checks every bound field before sending.
- **Using and managing are different ends [new]:** operations that end or suspend something for everybody need a management end.
- **Refusal names shared by all [new]:** `not_permitted` when the end lacks the right for the operation; `no_scope` /
  `unbound` when the end carries no authority at all (a plain duplicate); `not_allowed` only for a policy that refuses what
  the end may otherwise ask (Provider); `conflict` only for a key reused with another request; `version_conflict
  {version}` when an `expected_version` does not hold; `unknown_op`, `bad_request`, `unavailable` as their names say.
- **Ending words [new]:** `stop` ends the current work and keeps the executor; the `Stop` notice asks the executor to
  end (Formal: a request, never a forced kill; that it was answered and that it ended are two facts, and resources not
  cleaned up are reported);
  `close` ends it and hands over its duties (open calls, unknown effects, lent ends); `dispose` removes a resource the
  caller owns. Each specification says which it accepts.
- **Revisions [new]:** where a `describe` exists, each operation (or, for MCP, each tool) has a `revision`
  (`describe.ops[op].revision`, a string); every Tool's `describe` also has `effects` (its class, which operations are
  repeat-safe and effect-free, and its fences; `tool.md` §4.3).
- **An answer about something another caller started needs that caller's end [new]:** otherwise it is `unknown`, as for one that
  never existed.

## 7. Limits

- **Every executor states its largest state [now, `bounds`],** and leaves a request unread while its answer has no room.
- **Every list says when it was cut [new], in one form:** request `{limit?: int, cursor?: str}`; answer has `next: str`
  if and only if it was cut, to pass as `cursor`. A cursor is stable only as the specification states.
- **An idle executor holds no Worker [now]** and names every outside resource it still keeps [new].
- **Every executor has a lifetime and clean-up policy [new]:** a maximum state is not enough. Each specification says
  how finished records (results, sessions, ends, logs, retired entries) leave its state, so that long normal use keeps
  accepting new work. Nothing in flight, pending or owed is dropped by clean-up.
- **Trust boundaries are named [new]:** where a limit is kept only by a trusted Worker's own code (a Worker that could
  reach more of a backend than it promises), the specification says so, and keeps it apart from a limit the backend
  itself enforces. No isolation is claimed that the backend does not enforce on every path, including duplicates of a
  narrowed end.

## 8. What every specification in this folder contains

Every file `<executor>.md` has two parts, kept apart. **Part I is enough to use, or to re-implement compatibly, the
executor; nobody needs Part II for that.** Part II is the design of SEL's reference implementation. Files that describe
several executors (`session.md`, `admin.md`) repeat Part II per executor; `attachment.md` is a contract between two
executors and has Part I only, plus what each side must hold.

**Part I: public contract** (no internal state names, commit counts or orders)
1. **Purpose:** what it does and what it explicitly does not.
2. **Endpoint:** how an end is obtained, passed, duplicated and given back.
3. **Authority:** what each kind of end may do and its limits.
4. **Operations:** for each, the exact request and answer types (wire form).
5. **Results:** what `ok`, every `refused` reason and `uncertain` mean for each operation.
6. **Effects:** outside effects, effect class, repeat safety, fences, what the caller does on each answer.
7. **Concurrency:** parallel requests, repeats, ordering.
8. **Lifecycle:** creation, `stop`, `Stop`, `close`, ending, what is reported.
9. **Limits:** answer sizes, paging, resource bounds.
10. **Examples:** use from an independent outside executor, with no Agent.

**Part II: reference implementation**, written in this order, each step derived from the one before:
1. **Contracts:** *provided* (Part I) and *required* (each other executor's Part I it calls, by operation).
2. **Message inventory:** every message it can receive (requests, answers, notices, outside inputs, unknown or
   malformed ones) and every message it sends, by endpoint.
3. **State schema:** for every field and every record inside it: type and initial value; the fact it represents; which
   handler or transition changes it; when it is created and removed; invariants; maximum size.
4. **Handlers:** one row per received message kind: *Contract*, *Message type* (wire schema), *Endpoint*, *Authority*,
   *Control state* in which it is taken, *Validation* (form and correlation: endpoint, key and request must match a
   pending record), *State mutation*, *Disposition* (consume, or defer with the condition under which it will be taken),
   *Subsequent transition* (which state function acts on it).
5. **State functions:** for each `@state`: (1) meaning; (2) precondition at activation start; (3) guards in priority
   order; (4) private state read and changed; (5) channel operations; (6) backend operations; (7) exact commit
   positions; (8) choice of the next control state; (9) rest or release conditions; (10) recovery if the Worker is lost
   at each point. A diagram alone is not enough: the order of execution is shown.
6. **Backend interface** (where there is one): operations, results (`NotSent`, `Rejected`, `Unknown`), guarantees,
   stated limits. A backend never decides the next control state, the messages to other executors, any widening of an
   end's authority, or when Entelia commits.
7. **Lifetime and clean-up; trust boundaries** (§7).
8. **Traces:** normal, refused, partly failed, stopped, recovered.
9. **[now] versus [new]** with file references, and **gaps found in the code**.
10. **Tests:** implementation tests for every handler row and state function, recovery at every commit; protocol
    conformance tests from Part I alone; isolation (internals changed with no caller change, backend swapped, used
    without Registry, Provider or Agent).

## 8a. How SEL's reference implementations are built (SDK `docs/spec/sdk.md` §4, entelia #61)

**Handlers digest information; state functions act on it.** Private state joins the two.

- **One activation:** each observed message goes to its handler once, then each outside input; then the function of
  the control state runs **once**; then what is left is committed and the right released. State functions are never
  chained inside one activation: `ctx.enter(S)` ends the activation after its commit, and `S` runs in a later one.
- **A handler** validates the form, the endpoint's authority and the correlation (endpoint, key, request), interprets
  the meaning of an outside result, and changes private state only. It may `ctx.enter`. It never calls a backend,
  sends, spawns, transfers, closes or commits, and never runs a state function. What must be sent, withdrawn, passed on
  or closed because of a message is **recorded** by the handler and **done** by a state function (possibly in the same
  commit).
- **A state function** decides from state, re-checks conditions, calls the backend, performs channel operations,
  commits (an activation may commit several times; **every committed state must be recoverable on its own**), and
  chooses the next control state. A backend's synchronous return value is handled in the state function that called
  it; it is not turned into a message.
- **Nothing lives in the instance or the Worker's memory** between commits: no progress, no callbacks.
- **Every message kind has a policy;** that is not the same as consuming everything at once. A defer always names the
  condition under which the message will be taken; a message that can never be taken is consumed (and recorded if
  needed), never left unread, because an unread message blocks giving back or closing the channel. Answers and notices
  are never answered with an error (no reply loops); an unknown or uncorrelated answer is consumed and, if useful,
  recorded.
- **Simple executors need one state function** (`serve`); control states are added only where execution really has
  phases.
- **One responsibility per state function; no big transition** [owner review of 26 December]. A control state
  exists for one execution responsibility (one kind of outside work, or one decision), not for a phase of the whole
  executor, and the number of control states is never kept small by hiding several responsibilities in one function or
  in a helper it calls. Each state function shows, at its top, **what it waits for, what it sends and where it goes
  next**. It starts outside requests only for its own responsibility. Independent requests are sent together from the
  same function, so parallel work stays parallel; their progress is kept as **pending records** in private state
  (`wanted` → `asked` → `ready` | `failed`), and a request that needs another's answer is sent in a later activation.
  The four stages are meanings, not required field values: each specification keeps its own fields and says which
  value is which stage (`agent.md` II.5.2). The control field is `step`; where a specification names it `phase` and
  has no separate published stage (Agent, Provider, Registry, Admin User) that name is kept, and where both exist
  (User Session, Configurator) `step` is the control state and `phase` the published stage.
  A **selector** state (such as an Agent's `PREPARE` or `ACT`) only reads state and enters the specialised state that
  has work; it starts no request. Bookkeeping that every state shares (sending queued answers, giving back released ends,
  counting strays) may be one helper that runs in every state, selectors included; it **never starts a request to
  another executor or an outside effect**, and no state exists only to run it.
  **One activation performs one logical step;** the next step is reached by an explicit transition to a later
  activation, so every step has its own recovery point and recovery never depends on an internal control flow. Length
  or several commits are not by themselves the problem; several logical steps, or an execution policy hidden in a
  helper, are. A helper that runs in every state (an "upkeep") must not become a second execution system across
  states. A service whose one responsibility is serving independent calls keeps one serving state, with its per-call
  steps explicit, and its other responsibilities (retry scheduling, settlement, sweeps, lifecycle, ending) in states
  of their own. Code that runs on Entelia is not, for that reason alone, a good Entelia program.
- **Helpers are allowed** for pure lookups and computation. Sending, passing ends and execution decisions stay visible
  in the state function. No dispatcher, scheduler, workflow engine, state-machine DSL, Agent runtime, static Agent YAML,
  implicit multi-executor client, multi-activation abstraction, hidden commit or hidden retry.
- **Policy numbers are defaults, not protocol constants** [owner decision of 26 December]. Every number a
  specification in this folder gives for a wait, a retry, a count of attempts or a bound (a helper's `close` waits,
  a `resolver` retry, Auth's end-check lookups, Session's `keep_held` and `keep_created_total`, Admin's notes ring,
  limits and ceilings) is a **reference-implementation policy default**. Another implementation may choose other
  values; no caller may rely on one as part of the protocol. A value that affects execution (what is sent, when, or
  what an answer says) is part of the executor's **committed state**, set at creation (`settings`, `limits` or a
  named constant field) and, where the specification allows, changed only by a committed operation; it is never read
  from the Worker's configuration. A Worker's own resource rule that changes no outcome (how long it keeps a process
  or connection open) may stay in the Worker's configuration.
- **Timed duties rest a tick at most** [found in implementation, 27 December; owner to confirm]. A release with a retry hint holds the executor
  back until the hint passes, whatever arrives (scheduler.md §3), and a release without one never wakes an executor
  that is not exposed and has no message. So a state with a pending timed duty (a deadline, a retry, a repeat, a
  lookup, a sweep) rests with `RetryLater(min(time until the earliest due, tick))`, `tick` a committed policy default
  of 5 000 ms in the executor's settings (`std.timed`), so new input waits at most one tick; with none pending it
  rests without a hint. A duty is never left to "the next activation". A deadline on an **awaited answer** is not a
  timed duty: a hint would hold back the very answer that ends it, so it is looked at in every activation (the answer,
  an input, a stop) and wakes nothing by itself; a peer that stays silent is noticed at the next input.
- **Shared code** (typed messages and results, keyed request bookkeeping, pure endpoint checks, invariant checks,
  effect-recovery helpers, test and trace tools) is factored out only after it actually repeats, and never makes a
  public contract into a class to inherit. Reusing shared code does not excuse a specification from stating its own
  handlers and transitions.

## 9. What the first three examples showed

`examples/compositions` holds three executors that use the standard services with no Agent: `analyst` (Workspace, Model),
`word_count` (Auth, MCP), `script_runner` (Workspace, Sandbox). Each scenario also runs once for every commit with the Worker lost
right after it. No outside work ran twice, and every outcome was the same or `uncertain`.

- **The execution model held up.** Handlers note what arrived, one transition sends. None of the three needed an SDK feature.
- **All three repeat the same bookkeeping:** `waiting`, `needs`, a table of open requests and a counter for names. A mistake there
  overfills the state or closes a channel too early, and nothing says so when the program is written.
- **Answers are told apart by strings,** and every program must remember the `uncertain` case itself.
- **Section 5's gap** affects every program that uses a `nonrepeatable` Tool.
