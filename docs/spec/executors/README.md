# The shared contract of the standard executors

**Status: SEL v0.1 design, for the owner's review before any code changes.** Every executor specification in this
folder builds on it. Formal, the Engine and the SDK are not changed by anything here. Revised 28 December (plan
`tmp/notes/plan-sel-v01-refinement.md`, revision 3). The marks **[now]** and **[new]** in §1–§7 are from the
25 December revision (base `entelia-sel` `2534320`) and are kept as its record; **[v0.1]** marks what this revision
changes. Part II rows of every specification are marked **[now]** (the code at `d0172a4` does it) or **[change n]**
(§8).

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
- **Layers [v0.1].** *Application executors:* Agent. *Resource executors:* Model, Workspace, Sandbox, Tool, MCP, Auth,
  Interaction, Registry, Provider. *System composition:* Session, Admin, Configurator. *Optional implementation
  utilities* (not architecture): timing and `std.wait`, keyed calls, effect recovery, codec.

## 1. Request and answer

- **Request [now]:** `call {key, req}` through the caller's own end; `req.op` names the operation.
- **Answer [now]:** `reply {key, req, out}` on the same channel, matched by end, key and request, in any order. `out` has exactly
  one of `ok`, `refused`, `uncertain`.
- **Refusal form [v0.1]:** a refusal is a reason name, then its typed detail where it has one, written
  `name {field, …}` in these specifications. On the wire it is the name alone as a string when it has no detail
  (`{"refused": "read_only"}`), and `{"why": name, ...detail}` when it has one
  (`{"refused": {"why": "version_conflict", "version": "v3"}}`). No detail field is named `why`; no reason carries free
  text after its name (`unsupported_policy {policy}`, never `"unsupported_policy: idle_ms"`). A caller reads the name from
  the string or from `why`. The settlement refusals of [`tool.md`](tool.md) follow it: `disallowed {cause}`
  (`{"why": "disallowed", "cause": "may_still_complete"}`) and `resolved {disposition}`
  (`{"why": "resolved", "disposition": "not_happened"}`).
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
   A question shown to a person and withdrawn or expired with no answer is `refused(withdrawn | expired)`: being shown
   decides nothing (`interaction.md`).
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

**The intent names its call** [v0.1]. The commit of an intent keeps, with the call's `call_id`, what of the call's
identity (external-effects X1) the request does not say: its target and the digest of the request as identified. The
target holds identifiers only, never a credential, a credential reference or a secret (an MCP server's target: the
server, its URL without user or query, the account's name, and the principal and scope a credential reference stands
for). An effect ledger lost and recovered (`effects_admin.recover`) rebuilds the row of every call still open from
them, so that row is the call its `call_id` names (`tool.md` §II.12 change 7).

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
   final; a later different one is `refused(already_resolved)` [now], kept apart from a key's `conflict`. A decision
   the Tool would not allow now is `refused(disallowed {cause})`; the call asked again after `not_happened` is
   `refused(resolved {disposition: "not_happened"})` (wire form, §1: `{"why": "disallowed", "cause": …}`,
   `{"why": "resolved", "disposition": "not_happened"}`).
3. **When the caller does not take it:** the composite keeps the duty. It keeps each unsettled entry in its own state, asks
   the Tool to `reconcile` where the Tool can find out alone, and lists the entry in its own answers (`unknown`) and in any
   `inspect` it offers. Its entries count against its stated bound; at the bound it refuses new effectful requests with
   `unresolved_effects` rather than forget one.
4. **Delegation through several executors:** a resolver is an ordinary end. Transferring it moves the right; duplicating it
   shares the right, and the first decision still wins. A composite that passes a resolver up keeps no duty for it.
5. **After `release` and after the end:** releasing a call's key never drops its unsettled entry; the Tool keeps it until it
   is decided [now]. An executor with unsettled entries it still owns may end only after transferring their resolvers to the
   one it answers or to its own creator; otherwise it does not terminate. The Tool's own record survives either way.

**[v0.1] Where a Tool keeps its unsettled calls (owner's decision, 28 December).** SEL's shared effect ledger is optional.
A compatible Tool (a Model included) may keep its unsettled calls in that ledger, in its own committed state, or in an
outside store of its own. What is forbidden is ending with an unsettled effect dropped. Without the shared ledger, the Tool
keeps each unsettled call in its state, keeps answering settlement (`check_effect`, `record_resolution`, `resolver`,
`unsettled`, `reconcile` where offered), and does not end until every one is settled: it rests with no hint and holds no
right while it waits. With the shared ledger, a Tool may end with calls unsettled there, for the operator. No Tool claims to
recover an outside effect across an Engine restore that removed its record of the call: recovery after such a restore is the
shared ledger's own ability (it is outside the Engine's store), distinct from the ordinary recovery after a lost Worker that
every Tool has (`tool.md` §6, §8).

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
- **An idle executor holds no Worker [now]** and names every outside resource it still keeps [new]. The one
  exception is a sleeping Wait, or a Pattern A waiting state (`timing.md`) [v0.1]: holding a Worker slot is its job.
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

**Part II: reference implementation** [v0.1], in this order, each step derived from the one before. Every table row
is marked **[now]** (the code at `d0172a4` does it; the code function is named) or **[change n]** (item n of step 9).
Code function names are real (or, for [change n], the proposed name), and rows map one to one onto code functions
after the changes.
1. **What it provides:** the resource or function in three to five lines, usable without the Agent; who uses it.
2. **Message inventory:** every message in and out: operation, from which end, keyed or not, answer forms; notices,
   outside inputs, unknown or malformed messages.
3. **Handlers:** a table `handler | message | checks | state change | code function`.
4. **Private state:** the schema with its invariants and bounds; the format number (raised on any change,
   `docs/operations/formats.md` §4).
5. **State functions:** a table `state | one responsibility | entry condition | outside calls (executors, backends) |
   commits | next state | recovery if the Worker dies before or after each commit | code function`; then one short
   paragraph per state only where the table is not enough.
6. **Ends:** where each end is obtained, passed, given back and narrowed.
7. **Lifecycle and ending; timed behaviour** (which duties, which pattern, which state spawns and cancels Waits,
   §8b); **late answers** (§8c).
8. **Replaceability:** what an independent implementation must honour (Part I only).
9. **Changes from `d0172a4`:** a numbered list, each with the code functions to change and its regression test.

## 8a. Implementation standard [v0.1]

How SEL's reference implementations are built (SDK `docs/spec/sdk.md` §4). **Handlers digest information; state
functions act on it; private state joins the two.**

### The eight rules

1. **Public contract.** Part I alone is enough to use the executor or to replace it. A caller knows the requests, the
   answers, the authority they need and the guarantees given; never private state, backend, transitions or the
   number of commits.
2. **Handler.** One per received message kind. It validates the form, the end's authority and the correlation (end,
   key, request), interprets the meaning, and changes private state only; it may `ctx.enter` and may read the
   Worker's clock. It never sends, spawns, transfers, closes, calls a backend or commits, and never runs a state
   function. What must be sent or closed because of a message is **recorded** by the handler and **done** by a state
   function. Every message kind has a policy: consume, or defer with the condition under which it will be taken. A
   message that can never be taken is consumed (and counted), never left unread, since an unread message blocks
   closing its channel. Answers and notices are never answered with an error.
3. **State function.** One control state = **one execution responsibility** (one kind of outside work, or one
   decision), never a phase of the whole executor. It decides from state, re-checks its conditions, makes its outside
   calls, sends, commits and chooses the next control state, and says at its top what it waits for, what it sends and
   where it goes next. It may **batch** independent requests of the same kind: their messages may share a commit, and
   each backend call in the batch has its own commit of its result before the next call starts (one call per
   commit). It may not hide a second kind of work, nor a loop of its own across states. A synchronous backend result
   is handled in the state function that called it; it is not turned into a message. A **selector** state only reads
   state and enters the state that has work. Simple executors need one state function (`serve`).
4. **Backend.** A backend reports `NotSent`, `Rejected(kind)` or `Unknown` (§3); it never decides the next control
   state, the messages to other executors, any widening of an end's authority, or when Entelia commits. It claims a
   capability only where it enforces it (§8d).
5. **Authority.** Authority comes from the end a message arrived through (§1, §6), never from what the message says.
6. **Recovery.** Every committed state is one the program can go on from. The specification says, for each commit,
   what happens if the Worker is lost just before and just after it. Nothing lives in the instance or the Worker's
   memory between commits.
7. **Liveness.** Every pending duty is woken by a message: an answer, an outside input, or a Wait's `woke` (§8b). A
   state with nothing to do rests **with no hint**. `RetryLater` is used only by an activation that could not do its
   work now and committed nothing for it (a backend not reachable), and as `RetryLater(0)` between the slices of a
   sleep that holds its right (the Wait, a Pattern A state; `timing.md`). It never schedules a duty, and no state
   polls the clock with it.
8. **Composition.** An executor uses another only through that one's Part I. Its Part II lists the contracts it
   requires, by operation. Optional services (`model`, …) are bindings given at creation; a configuration that
   needs a binding it was not given is refused at creation, naming what is missing. No executor depends on another's
   internals or placement.

### The eight audit questions (asked of every executor)

1. What is its essential job, in three lines?
2. Is its contract readable and usable apart from its implementation?
3. What state change does each handler make from which message?
4. What is the one job of each state function?
5. Is every outside call (message, spawn, backend) visible where it happens?
6. Is every commit a meaningful recovery point?
7. Is the structure still clear with every helper removed?
8. Can a new resource be used without a needless intermediate step?

### What follows from them

- **One activation:** each observed message goes to its handler once, then each outside input; then the function of
  the control state runs **once**; then what is left is committed and the right released. `ctx.enter(S)` ends the
  activation after its commit, and `S` runs in a later one. One activation performs one logical step.
- **Pending records.** Independent requests are sent together; their progress is kept in private state as pending
  records (`wanted` → `asked` → `ready` | `failed`, meanings, not required field values; each specification says
  which of its values is which stage). A request that needs another's answer is sent in a later activation. The
  control field is `step`; where a specification names it `phase` and has no separate published stage (Agent,
  Provider, Registry, Admin User) that name is kept; where both exist (User Session, Configurator) `step` is the
  control state and `phase` the published stage.
- **`upkeep`.** One helper may run in every state, selectors included, and does only five things, each finishing
  what was already done: (1) send owed replies; (2) release answered keys (`release {below}` to a service whose
  answers it has taken); (3) give back settled resolvers; (4) close channels given back to it (both ends held, nothing
  unread), with the records of those channels; (5) drop strays. It never starts a request, never calls or reads a
  backend, and no state exists only to run it.
- **Helpers** are allowed for pure lookups and computation. Sending, passing ends and execution decisions stay visible
  in the state function. No dispatcher, scheduler, workflow engine, state-machine DSL, Agent runtime, static Agent
  YAML, implicit multi-executor client, multi-activation abstraction, hidden commit or hidden retry.
- **Policy numbers are defaults, not protocol constants** [owner decision of 26 December]. Every number a
  specification gives for a wait, a retry, a count of attempts or a bound is a reference-implementation default;
  another implementation may choose other values, and no caller may rely on one. A value that affects execution
  (what is sent, when, or what an answer says) is committed state, set at creation (`settings`, `limits` or a named
  field) and changed only by a committed operation where the specification allows; it is never read from the
  Worker's configuration. A Worker's own resource rule that changes no outcome may stay in the Worker's configuration.
- **Shared code** (typed messages and results, keyed request bookkeeping, pure endpoint checks, invariant checks,
  effect-recovery helpers, test and trace tools) is factored out only after it actually repeats, and never makes a
  public contract into a class to inherit. Reusing it does not excuse a specification from stating its own handlers
  and state functions.
- **Static checks are an aid only.** A check that finds a send in a handler or a long state function helps a
  reviewer; passing it never shows that an executor is good. The audit questions are answered by reading the
  specification against the code.

## 8b. Timed duties [v0.1]

SEL has no shared Timer. An executor with a timed duty (a deadline, a retry, a sweep, an idle limit, a lifetime; each
specification names its own) meets it with the pieces of [`timing.md`](timing.md): pure helpers in
`entelia_std.timing` and the `std.wait` executor.

- **Two patterns** (`timing.md` §III.2). **A, synchronous:** a waiting state holds the executor's right until the
  time (`wait_until`, then `RetryLater(0)` with no commit between slices) and reacts to nothing meanwhile. **B,
  asynchronous:** a named state of the executor spawns a `std.wait` with `until_ms`; the Wait sends `woke {id}` once
  and ends; the executor's handler matches the `woke` against its committed record of tracked Waits and ignores a
  stale one. Each specification that has a timed duty says which pattern it uses.
- **No tick.** A waiting state in Pattern B rests **with no hint**; it is woken by a message, a `woke` or anything
  else. No state releases with `RetryLater` to schedule a duty or poll the clock.
- **A wake is not proof.** `woke` never comes early, but it is never evidence that something did not happen: the
  state that owns the duty re-checks it against its committed due time (`expired`).
- **Bounded, cancellable.** At most `max_waits` tracked Waits per executor (default 2), at most one new Wait per
  60 s slice (within it, an earlier due moves the newest tracked Wait earlier with `earlier {until_ms}`, met late by at
  most one slice; `timing.md` rule B3); live Waits ≤ `max_waits` + those cancelled within the last slice (`timing.md` rule B5). Cancel is giving
  the Wait's end back. An ending executor gives back every tracked Wait.
- **Settings.** Each timed setting is a duration (milliseconds, or seconds where an existing public name ends in `_s`,
  as Model's `retry_s`) or `null` (off), fixed at creation, and `describe` (or
  `inspect`, for an executor with no `describe`) repeats it under `timed`: exactly the timed settings the executor
  commits, the shared adoption setting `adopt_ms` ([`tool.md`](tool.md) §4.3) included wherever it adopts. No setting needs a binding: a creation is
  never refused for want of a timer.
- **Precision.** Never before the time; once after it, when the Wait is given a chance to run. No latency bound is
  promised; lateness is an operational metric (`timing.md` Part I). The deployment hosts `std.wait` (`timing.md`
  §III.3).

## 8c. Late answers [v0.1]

A deadline ends the **wait**, not the **call**. When an answer comes after its deadline, the executor still digests
it, exactly as it would have in time, except that it is not used as the result of a turn or request that has moved
on:

- the real outcome is recorded in the call's record, which is then ended;
- an unsettled effect it names is closed, or kept with its resolver (§5);
- ends it returns are taken back or given back;
- credentials it carries are kept or revoked, as the executor's specification says.

**Interpreted as sent.** A late answer is read against what was **recorded when the request was sent**: the end it
went through, the binding, the revision, the principal, the authority and what its effect means. Never against the
binding, revision or principal active now. So the call record keeps those at send time (a credential goes to the
recorded principal and binding; an effect is closed in the recorded meaning).

Applies to every executor that waits for another with a deadline (Agent, Model, Tool, Sandbox, Auth, MCP). A late
answer is never dropped as a stray while its call record exists.

## 8d. Backend capabilities and executor decisions [v0.1]

- **Backend capabilities:** memory, CPU, disk quota, isolation, suspend and dispose. A backend claims one only where
  it enforces it on every path; a check before a run is not a limit. `describe` lists what the backend enforces.
- **Executor decisions:** the idle timeout, the runtime's lifetime and every lifecycle decision (when to suspend,
  resume, dispose, give up) belong to the executor, timed by its own Waits (§8b). A backend needs no idle or lifetime
  feature of its own.

## 9. What the first three examples showed

`examples/compositions` holds three executors that use the standard services with no Agent: `analyst` (Workspace, Model),
`word_count` (Auth, MCP), `script_runner` (Workspace, Sandbox). Each scenario also runs once for every commit with the Worker lost
right after it. No outside work ran twice, and every outcome was the same or `uncertain`.

- **The execution model held up.** Handlers note what arrived, one transition sends. None of the three needed an SDK feature.
- **All three repeat the same bookkeeping:** `waiting`, `needs`, a table of open requests and a counter for names. A mistake there
  overfills the state or closes a channel too early, and nothing says so when the program is written.
- **Answers are told apart by strings,** and every program must remember the `uncertain` case itself.
- **Section 5's gap** affects every program that uses a `nonrepeatable` Tool.
