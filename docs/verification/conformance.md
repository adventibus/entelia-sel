# SEL conformance: every property and how it holds

This document says, for every property of Formal's SEL (`entelia-formal` `v0.1.2`, `b43a0f2`; the labels are those of `1912d7b`, mapped to its names in `reports/naming/labels.tsv`:
`spec/sel.md` and `lean/Entelia/SEL/`) and every hypothesis its theorems rest on, how this
implementation stands to it. Each is in exactly one class:

- **enforced**: an independent check refuses or reports a violation. Either code refuses it at every
  commit (the SDK's construction checks: the control graph, fragment write scopes, keyed edges,
  declared invariants; or a refusal in the program), or a contract checker of `entelia_conformance`
  runs on the retained history of every deployment test (the `deployment` fixture's teardown) and of
  the registry, provisioning and configurator tests;
- **trusted implementation assumption**: our code implements it and tests exercise it, but no
  check refuses or detects a violation on an arbitrary history;
- **external hypothesis**: about a Worker's or the outside world's behaviour, which committed data
  cannot show (Formal SEL21.1: these get no definition and become no Engine state);
- **outstanding**: not shown to hold. §4 says what is missing.

Documenting a gap is not conformance: a property is enforced only if a check would catch its
violation. Per contract, with its code and tests: [`contract-table.md`](../plans/contract-table.md).

## 1. Contracts and theorems

A name `a/b` is rule `b` of contract checker `a` (§1.0). The others are functions of `checks.py`.

| Formal | Property | Class | How |
|---|---|---|---|
| SEL3 | a caller's discipline: one request per key, a key released only once settled, a call kept until its answer is read; a Tool's replies are to calls it read (`KeyedGrounded`) | enforced | `caller`; keyed machines `calls`, `work` at every commit |
| SEL-2 | authorized answers | enforced | from `KeyedGrounded` with `Acc = Authorized`: `Server` intake refuses before any effect; `ingress` (for `U`) |
| SEL4 T0, SEL-3 | record retention: an entry changes only `intent → done`; a `done` goes with its key's release or its closed channel (T0″), an unsettled entry never; no new entry for a released key or a closed end; the bound rises only by a release read | enforced | `tool-contract/entry-removed`, `intent-removed`, `entry-changed`, `new-entry`, `released-fell`, `released-unread`; `tool_records` |
| SEL4 T1 | an answer is the recorded result | enforced | `tool-contract/reply` |
| SEL4 T2 | a result is introduced by the rule of the Tool's class: a non-repeatable one only over an intent of the view | enforced | `tool-contract/result`; that the result is in $\mathcal F_T$ is $H_{\mathcal F_T}$ |
| SEL4 T3 | `uncertain` only for an intent of the view | enforced | `tool-contract/uncertain` |
| SEL4 effect class | one class per Tool, fixed | enforced | `EFFECT`, or `configured`: the executor's initialization parameter `effect` (MCP), written by no rule; `tool_records` |
| SEL-4 | call correspondence | enforced | its hypotheses (C1)–(C3) are SEL3 and T0–T3 above |
| SEL5.2, SEL-14 | registry admin authority: an admin end only by a `grantAdmin` read in that commit through an admin end; `members` answers the view's record | enforced | `registry/admin`, `registry/members`; AdminInitial in `table_granted` |
| SEL5.3, SEL-11 | resolution (a)–(e): an answer is the entry's or the upstream's, read in that commit; one forward per request, with a fresh key and a smaller budget, recorded until answered; `not_found` only for a name not in the table | enforced | `registry/resolve`, `forward`, `forward-record`, `forward-key`, `chain` |
| SEL5.4, SEL-12 | member record and notices | enforced (a member that ended and returned its environment end is outside SEL-12's hypotheses until the registry reads its `leave`, (m2)) | `registry/member`, `registry/notice`; `member_records`, `registered_members` |
| SEL5.5, SEL-13 | member migration: offer, consent, detach with the transfer, attach | enforced | `registry/offer`, `consent`, `detach`, `moved`, `member` |
| SEL5.6, SEL-A | acyclicity (optional) | enforced | `acyclic` |
| SEL6, SEL-9 | configured provisioning: `Ok`, linked initialization, handover | enforced | `entelia_core.policy` refuses at intake (fail-closed schema); `test_provisioning.py` |
| SEL6 | one child per request | enforced | the provider's keyed `work` and record, at every commit |
| SEL7.2, SEL-1 | Session Provider: TableGranted (strict, from the recorded decision), AdminInitial, `Δ_T`, scoped ends, `SP` keeps nothing; `U` a member of `R`; a failed construction records the ends it leaves | enforced | `table_granted` (§1.2), `registered_members` |
| SEL7.2 (C3.7) | the decision `A(u, c, Λ)` still holds at the spawn | external hypothesis | the decision is taken once, at intake, and recorded; that the policy did not withdraw it meanwhile is the policy's |
| SEL7.3 I0–I2, I4, SEL-16, SEL-2 for `U` | keyed ingress by `(session, seq)`: retirement only by a recorded acknowledgement, at most one dispatch, grounded in acceptance; the principal fixed, delegations granted | enforced | `ingress`, with each deployment's input evidence |
| SEL7.3 I3 | routes from bindings: an end `U` uses for a task is the answer to its own keyed call; a conversation's end is that of `U`'s spawn | enforced | `session/binding`, with `caller` |
| SEL-15 | delivery conditional on a read | enforced | `session_flows` |
| SEL7.3 egress | a recorded result is the answer to its request's own dispatch, read in that commit, and never changes | enforced | `session/result`, `session/result-kept`; `ingress` (no result for a retired number) |
| SEL7.3 egress, responses | a `respond` request's result is the `Resolved` or `NotAdmitted` that names it, read on its question's ι after its one dispatch; any other answer is one of `U`'s own, marked `own`, for every operation (`ResultsGrounded`) | enforced | `interaction/result`, `respond`, `responder`, `message`, `withdrawn`; the mapping of `U`'s entry to Formal's record and result: `user-api.md` §3 |
| SEL7.3 `Visible` | a user reads of a session only what is recorded, and only as its principal or the request's own user; a resolution, only as an observer of its question | enforced | a read is no commit, so no history shows it: `test_egress.py` compares the gateway's answers with the Lean relation for every user and item, a response to a question that excludes the principal included |
| SEL7.3 | VerifiedAuth: the assertion verified before admission | trusted implementation assumption | the assertion is never committed (by design), so no checker can see it; negative end-to-end tests |
| SEL7.3 | dispatch target checked by its initialization contract | enforced | the session refuses a target whose descriptor refuses the parameters (`bad_target`); `_declared_init` |
| SEL8, SEL-7 | listing sound and complete for the table and the descriptions (D1) | enforced | `registry/list`; descriptions at creation: `table_granted` |
| SEL9 | an Auth's bindings: made by a `session` or `derive` it read, never changed; a credential only to a principal the policy allows, for a resource the end is for, and a reference, never a secret | enforced | `auth/initial`, `binding`, `credential` |
| SEL9, SEL-17 | the backend's answers are sound for the call's arguments | external hypothesis | $H_{\mathrm{auth}}$ |
| SEL9 | credential mediation: no secret in committed data | external hypothesis | $H_{\mathrm{cred}}$; tested: the end-to-end teardown searches the store and journal for every secret |
| SEL10, SEL-18 | User Interaction: ι allocated with the intent and naming one call for ever (`IdentityAllocated`, `IdentityInjective`), kept with its entry (`KeptWithEntry`), a response admitted only through ι from a user the question admits (`ResponseAdmitted`), a result told only once recorded (`Announced`), one resolution observed (`Observed`), the entry gone only by T0 | enforced | `interaction/identity`, `admitted`, `announced`, `mirror`, `service`, `reclaim`; `tool-contract`, `tool_records` (a mutation for every tag: `test_interaction_lifecycle.py` I-11) |
| SEL11 W0, SEL-6 | a scope is kept unchanged until its channel is closed; a new one only for the end its narrowing made in that commit | enforced | `workspace/W0/*` |
| SEL11 W1, SEL-6 | narrowing only | enforced | `workspace/W1` |
| SEL11 W2 | a committed result only for an operation within the end's scope; a refusal tells nothing of what is outside | enforced | `workspace/W2`, `workspace/W2/told`; `confinement` (a session's scopes under its principal's prefix) |
| SEL11 W3, SEL-8 | a credential of exactly the end's scope | enforced | `workspace/W3` |
| programs.md §10.1 [I] | a file said to be written in parts had all of them, with the announced size and `sha256` | enforced | `workspace/parts/kept`, `workspace/parts/whole`; kills at every storage call: `test_file_parts.py` |
| SEL-6, SEL-8 (actual effects) | operations and credentials within scope in the outside world | external hypothesis | $H_{\mathrm{scope}}$, $H_W$, $H_K$, $H_S$: backends |
| SEL12 | the Sandbox is bound once, to an end it was given, with an identity of its own; a command runs only with the credential its attachment was answered, in a directory within it | enforced | `sandbox/bound`, `credential`, `attached` |
| SEL12 (actual attachment) | the runtime honours the credential | external hypothesis | $H_K$, $H_S$; $H_{\mathrm{NR}}$ (§2) |
| SEL13 A1, SEL-5, SEL-10 | the transcript advances only by what the commit read (a message, the Model's answer, a call's answer) and otherwise stutters | enforced | `agent/A1/*`; keyed graphs, write scopes and invariants at every rule ([`agent.md`](../spec/agent.md) §6) |
| SEL13 A1 | the harness's own choices (what it calls, when it ends a turn for a limit) are $F_A$'s | trusted implementation assumption | `test_agent.py`, `test_agent_recovery.py`, `test_conversations.py` |
| SEL13 A2 | a task's answer is the output of the turn that this commit ends | enforced | `agent/A2`, `agent/A1/answer` |
| SEL13 A3 | the Agent's caller discipline | enforced | `caller` (every executor) |
| SEL14 Pu1 | the pure Agent takes no external input | enforced | `std.agent` declares no input rule (`takes_input` is false) |
| SEL14, SEL-19 | purity on the journal; attribution to services | external hypothesis | $H_{\mathrm{pure}}$, $H_{\mathrm{svc}}$ |
| SEL15 | a Tool's record and status follow its declared operations and edges | enforced | `declared_contracts` |
| SEL15, SEL-20 | a Worker performs no undeclared operation; the MCP adapter | external hypothesis | $H_{\mathrm{ops}}$, $H_{\mathrm{MCP}}$ |
| SEL19, SEL-21 | conditional capability flow | enforced | `session_flows`: from each session's own creation (two sessions of one principal are two segments), `K` and `H` as SEL19 defines them, step by step over the journal; the premises and the conclusion after every commit; `confinement` |
| SEL1 `H_if` | Worker interfaces change no logical state outside a commit, give users no activation control, bypass no authorization | trusted implementation assumption | `entelia_std.runtime`; the SDK Worker |

### 1.0 The contract checkers, and why their silence means something

`checks.all_checks` runs `contracts.checked` on every deployment history: the retained states and the
journal's realized steps, commit by commit (`commits.py`: the view, the final state, what was read,
written, transferred, allocated and closed). Each module (`tools`, `callers`, `workspace`, `registry`,
`auth`, `sandbox`, `agent`, `session`, `bounds`, the size of a commit: programs.md §18, and `values`, how numbers are
carried: §19) states how it reads the implementation's data as Formal's
relation, and uses nothing else of the implementation.

- **Each rule fails on what it forbids.** `tests/test_contract_mutations.py` takes a history that a real
  deployment committed (`tests/histories`), makes one forbidden change, asserts that the history
  changed and that exactly the named rule reports it: 109 mutations, at least one for each of the
  69 rules (a test asserts that none is missing). Where one fact is stated by two contracts, the
  case names both.
- **Each rule meets its situation.** Every checker counts the situations its rules are about. Over one
  full suite (70 histories, 14,435 commits):

| Contract | Situations met (number of them) |
|---|---|
| `tool-contract` | entry introduced 1,450; ok reply 1,382; result introduced (idempotent) 989; result removed, key released 659; keys released 359; result removed, end closed 267; result introduced (read) 236; intent completed 217; result introduced (nonrepeatable) 217; bound dropped, end closed 177; intent kept, end closed 8; uncertain reply 6; result introduced (undeclared) 1 |
| `caller` | call written 2,758; reply matched 2,754; ok reply written 2,647; release written 471 |
| `workspace` | W0 entry kept 7,489; W2 operation 562; W0 entry new 177; W1 narrowing 177; initial scope 64; W3 attachment 46; W0 entry removed 43; W2 operation refused by scope 5 |
| `registry` | resolved locally 331; member notice written 123; member added by its notice 123; listing 69; admin end added 68; member removed 44; forward 15; forward answered 15; not found 12; resolved upstream 10; listing with a filter 4; members listed 4; offer 2; consent 2; moved 2; member end transferred 2; member attached 2; commit with several forwards 2 |
| `auth` | binding new 115; binding removed 40; credential 29 |
| `sandbox` | bound 58; invocation attached 46; command result 42 |
| `agent` | stuttering 1,884; advancing 1,178; assistant event 142; result event 140; user event 82; answer event 81; task answered 81; ending commit 40; turn ended 3; summary 2; turn ended by the Model 1 |
| `session` | result from its dispatch 121; end bound 112; conversation bound 27; result removed with its entry 7; answered without a dispatch 3 |

With `ENTELIA_SITUATIONS=<file>` each checked history appends its counts there; with
`ENTELIA_HISTORIES=<dir>` each is saved, and its replay compared with the Engine's own snapshots
(`saved.py`). That is how `tests/histories` is made again.

**Met in no history so far.** A forward given up because its requester is gone: allowed by
`registry/forward-record`, so no violation is missed by it.

**Not claimed.** T2 for a Tool of another package that has its class only in its code (`undeclared`
above: the acme examples, which read): its other rules are checked. A package whose class the checker
must know states it in its executor's `effect`.

**What the history cannot show.** Which of an end's closing and a record's removal came first inside one
commit; a refusal's reason, except that it must not tell of what lies outside a scope; anything said
to a reader of committed data (`Visible`, tested at the gateway).

### 1.1 Two levels of graph checking

Keyed edges and control edges are checked at two levels, which give different guarantees:

- **Per rule, at every commit (the SDK, P-2):** the Worker computes each commit by rules, and
  each rule's changes must be edges that rule declares; a violation refuses the commit before it
  is sent. This is the guarantee the construction rests on, and it holds on every history the SDK
  Worker produces.
- **Per commit, on the history (`declared_contracts`):** the checker sees only the states before
  and after a commit, not which rules ran. It accepts a status change when a path of declared
  edges (of any rules, not through `ABSENT`) connects the two. So `accepted → done` passes when
  `accepted → dispatched` and `dispatched → done` are both declared, even if no single commit could
  take both. It detects changes that no combination of declared edges explains (for example a
  status moving backwards, or code written outside the SDK); it does not re-prove the per-rule
  check.

### 1.2 What `table_granted` checks, and what it does not

At the commit that creates each session: the registry's names are exactly the recorded decision's
non-scoped services, the decision is the policy's, each entry is an end `R` owns, a `shared` entry
leads to the service its grant leads to, a `session` entry to a new executor of its type, a
`provisioned` entry to a child of the provider its grant leads to (a channel joins them: the
provider keeps the spawn end), `U`'s scoped ends are exactly the allowed scoped services' and lead
to the services their grants name, `R`'s descriptions are the Provider's, `R`'s only admin end leads
to `U` (AdminInitial), `U` is a member of `R`, and the Session Provider owns no end of a channel
whose other end a session member owns. Not checked: the provisioned child's initialization against
the provider's policy (the provider's own contract, SEL6, checked by `entelia_core.policy` at
intake), and anything after creation (the table then changes only by its admins' calls, SEL5.2).

### 1.3 Initialization descriptors and omitted defaults

Internal fields are omitted from the encoding while they hold their defaults (A4). The defaults
are part of the type's meaning: changing one, or adding an internal field, changes how existing
committed states decode. That is a package-upgrade question (production.md D, upgrade and restore),
not settled by the smaller descriptor.

Tool backends' `H_F_T` (the external function behaves as its declared class says) is an external
hypothesis for every Tool: read and idempotent operations harmless to repeat, deduplicated ones
honouring the idempotency key.

## 2. H_NR: non-repeatable effects

**Across a restore** (SEL-04, `programs.md` §5.1): every external invocation is reserved in a ledger
that no restore takes back, under an identity fixed by the call. Checked after every end-to-end test
by `entelia_conformance.effects`, on the ledger, the retained history, the services' logs and the Engine's commit
outcomes: `unreserved`, `identity`, `repeated`, `unauthorized-resolution`, `unfounded-abandoned`, each with a
mutation it detects (`test_checks.py`). The Agent's side is `agent/A1/resolution`: what it
commits as decided is what a user's request said, and the Tool allowed it. Not checked: that a backend keeps the deadline or the
deduplication time stated for it.

User approval is authorization; it does not enforce H_NR. The Engine is not changed to simplify
external effects. What holds, and under which conditions:

| H_NR item | Class | How |
|---|---|---|
| 1. invoked only under the right that recorded the intent | enforced | `ToolService` invokes only after the commit that made the intent, in the same activation |
| 2. at most once per introducing activation | enforced (on one Worker process) | the effect ledger takes one reservation per call, before the invocation |
| 3. never once the activation has ended | trusted implementation assumption, under the operating conditions below | `runtime.activation_live` |
| 4. an intent found under another right is `uncertain`, never invoked; a failed invocation is `uncertain` | enforced | `ToolService.recover`; T3 keeps `uncertain` final |

**Supported path.** A non-repeatable Tool runs on the SDK Worker (`entelia_std.runtime.serve`),
which always acquires leased rights and renews them every third of the lease. An intent is
recorded, and an invocation started, only while at least `nr_lease_margin_ms` of the lease
(default: a third of it) is surely left at the Engine, counted from the send time of the last
successful acquire or renewal (`lease_left_ms`). Otherwise the computation stops: before the
intent, the call waits unread for the next right (nothing started, nothing `uncertain`); after
it, the next right answers the intent `uncertain`. A right whose renewals have been failing starts
nothing, so a lease the Engine has expired, and the executor offered to another Worker, does not
start an invocation.

**Effects after the start (directive finding #3).** A Sandbox command can outlive its activation
by its whole run time. Its write-back to the shared storage is the last external effect, so the
activation is checked again right before it (`runtimes.exec` and `poll`). If the activation has
ended:
- the changes stay in the runtime's own copy, and this Worker, which may already be replaced,
  writes nothing to the storage;
- the call is `uncertain` and never repeated
  (`test_a_command_that_outlives_its_activation_writes_nothing_back`, filesystem and S3).

A later command in the same runtime writes the kept changes back under its own live activation,
and lists them in its `synced` answer. The window left is the time between that check and the
conditional writes (finding #1), not the command's run time.

**A paused Worker (fault injection, finding #3).** A Worker can stop between its activation's
check (`tool.py`, after the reservation) and the command's start: paused by the operating system,
a debugger, or swapped out. The test pauses it with `SIGSTOP` there, lets three lease periods
pass and starts a replacement, which answers the call `uncertain` (H_NR 4). It then resumes the
paused Worker with `SIGCONT`. Without a further check, the resumed Worker started the command in
the runtime after its lease had ended; the write-back check kept the result out of the storage,
but the command ran. Every runtime now checks the activation again right before the process
starts (`_spawn`, the container's `run_in`, `launch`). The resumed Worker starts nothing and
writes nothing
(`test_a_paused_worker_resumed_after_its_lease_starts_nothing_and_writes_nothing`; the oracle
finds the history conforming; without the check the test fails).

**A partitioned Worker (finding #3).** The same window, with the Worker running on but cut off:
the Sandbox Worker reaches the Engine through a proxy (`tests/fixtures/partition.py`), which
holds every connection open and passes nothing once cut. Its heartbeats time out, and after a
whole lease without renewal it assumes the right lost. A replacement answers the call
`uncertain`. When the held command would start, the activation is over, so nothing starts and
nothing is written. Healed, the Worker commits nothing stale
(`test_a_partitioned_worker_healed_after_its_lease_starts_nothing_and_writes_nothing`; the oracle
finds the history conforming).

The window that remains is between that last check and the process's start, or the storage's
conditional write. It is bounded by the lease against the clock rates (§2 operating conditions),
not by how long the Worker was stopped. No check removes it entirely: exactly-once execution is
not claimed.

**Not covered by the margin.** A Worker suspended (or its host paused) between the margin check
and the start, for longer than the margin, starts the invocation under a lease the Engine may have
expired. The margin narrows the window to the time between the check and the start; H_NR item 3
stays a trusted assumption. production.md E's fault scenarios exercise process pause and resume,
partitions between Engine and Worker, lease expiry, revoke and restore, and a Worker killed right
after the intent commit.

**Operating conditions.** An operator revokes the right of a non-repeatable Tool, or restores a
journal prefix that drops a commit recording an intent, only after the Worker that held the right
is known to have stopped. Neither the Engine nor the Worker can see a revoke before the next
renewal, so this is the operator's obligation. The remaining race is between the two hosts' clock
rates over one lease.

**Restricted paths.** Not supported for non-repeatable Tools: a Worker that does not acquire with
leases, or that does not check the margin before an invocation (Engine `lease.allow_unleased`
stays off); a revoke or restore against the operating conditions.

**Reporting.** An uncertain outcome is answered `uncertain` and stays so (T3). The standard Agent
never repeats it automatically: an action identical to one answered `uncertain` in the task (same
tool, operation and input) is not called again; the Model is told
`refused: uncertain_not_repeated`, and the task's answer lists every uncertain call
(`ok.uncertain`), so the user decides whether to try again. A committed result is not uncertain.
The Agent also stops a task after `MAX_TOOL_CALLS` (32) tool calls, so no Model can make it loop.

## 3. Outside SEL

- **Worker credentials** (`entelia` api.md §2.1, production.md A5): a credential scoped to classes
  and to Worker names limits which Worker may realize which executors. Access control on the API,
  not a SEL property.

## 4. Outstanding

No property of §1 is outstanding.

Formal 0.1.2 gives no contract for reclaiming a released key's unsettled `intent`: it is kept until an
operator resolves it (contract-table.md §6, SEL-04).
