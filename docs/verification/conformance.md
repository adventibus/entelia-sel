# SEL conformance: every property and how it holds

This document says, for every property of Formal's SEL (`entelia-formal` `spec/sel.md`, v0.1.1) and
every hypothesis its theorems rest on, how this implementation stands to it. Each is in exactly one
class:

- **enforced**: checked by code at every commit (the SDK's construction checks: the control
  graph, fragment write scopes, keyed edges, declared invariants; or a refusal in the program), or
  by a contract checker (`conformance/src/entelia_conformance/checks.py`) that runs on the retained
  history of every end-to-end test (the `deployment` fixture's teardown) and of the provisioning,
  registry and configurator tests;
- **trusted implementation assumption**: our code implements it and tests exercise it, but no
  check refuses or detects a violation on an arbitrary history;
- **external hypothesis**: about a Worker's or the outside world's behaviour, which committed data
  cannot show (Formal SEL21.1: these get no definition and become no Engine state);
- **outstanding**: known not to hold. None is open (see the end of this document).

Documenting a gap is not conformance: a property is enforced only if a check would catch its
violation.

## 1. Contracts and theorems

| Formal | Property | Class | How |
|---|---|---|---|
| SEL3 | call protocol: keyed calls and replies, `KeyedGrounded` | enforced | `Caller`, `Server` fragments; keyed machines `calls`, `work` checked at every commit; `declared_contracts` |
| SEL-2 | authorized answers | enforced | from `KeyedGrounded` with `Acc = Authorized`: `Server` intake refuses before any effect; `ingress` (for `U`) |
| SEL4 T0–T3, SEL-3 | Tool record: one entry per `(c̄, κ)`, never removed (also when the Tool closes a returned channel: `Returned` removes nothing; a deletion exception added 2026-12-12 was withdrawn 2026-12-13), `done`/`uncertain` final, a non-repeatable operation enters as an intent | enforced | `Tool` fragment (keyed `record`, declared edges); `tool_records`, `declared_contracts` |
| SEL4 effect class | one class per Tool, fixed | enforced | `EFFECT` (class-level), or `configured`: the executor's initialization parameter `effect` (MCP), refused by the descriptor's schema unless a class, written by no rule; `tool_records` refuses a change and checks intents by it |
| SEL-4 | call correspondence | enforced | its hypotheses (C1)–(C3) are SEL3 and T0–T3 above |
| SEL5.2, SEL-14 | registry admin authority; registry-side ends | enforced | admin ops refused unless through `admins` (`Server` intake); `forwards_outstanding` invariant; AdminInitial in `table_granted` |
| SEL5.3, SEL-11 | resolution (a)–(e): bounded forwarding, local refusal, attenuation with provenance, nearest binding | trusted implementation assumption | `registry.py` `query`/`forward`; `test_registry.py`, `test_core_construction.py` |
| SEL5.4, SEL-12 | member record grounding and soundness | enforced (under `EnvKept`: a member that ended and returned its environment end to the registry is outside SEL-12's hypotheses until the registry reads its `leave`, (m2)) | `member_records`, `registered_members` |
| SEL5.5, SEL-13 | member migration | trusted implementation assumption | `registry.py` `offer`/`give`/`send_consent`/`detach`; construction tests |
| SEL5.6, SEL-A | acyclicity (optional) | enforced on this configuration | `acyclic` |
| SEL6, SEL-9 | configured provisioning: `Ok`, linked initialization, handover, one child per request | enforced (`Ok`, linkage); trusted (once per request) | `entelia_core.policy` refuses at intake (fail-closed schema); keyed `work`; `test_provisioning.py` |
| SEL7.2, SEL-1 | Session Provider: TableGranted (strict, from the recorded decision), AdminInitial, `Δ_T`, scoped ends, `SP` keeps nothing | enforced, as listed in §1.2 | `table_granted` |
| SEL7.2 | `U` a member of `R` | enforced | `U` is spawned with `R` as its environment and sends its member notice; `table_granted`, `registered_members` |
| SEL7.2 | a failed construction records the ends it leaves | enforced | `sessions[sid].left`; `table_granted` |
| SEL7.2 (C3.7) | the decision `A(u, c, Λ)` still holds at the spawn | external hypothesis | the decision is taken once, at intake, and recorded; that the policy did not withdraw it meanwhile is the policy's |
| SEL7.3 I0–I4, SEL-15, SEL-16, SEL-2 for `U` | keyed ingress, delegations, at most one dispatch, dispatch grounded in acceptance; a conversation opened only by its admitted `open`, each relayed `message`/`stop`/`close` one call to that conversation's Agent | enforced | `ingress` |
| SEL7.3 | VerifiedAuth: the assertion verified before admission | trusted implementation assumption | the assertion is never committed (by design), so no checker can see it; `session.admitted`; negative end-to-end tests |
| SEL7.3 | dispatch target checked by its initialization contract | enforced | the session refuses a target whose descriptor refuses the parameters (`bad_target`); `_declared_init` |
| SEL8, SEL-7 | descriptions and listing | enforced (descriptions at creation); trusted (listing) | `table_granted`; `registry.py` `list` |
| SEL9, SEL-17 | Auth answers sound for the call's arguments | external hypothesis `H_auth` | — |
| SEL9 | credential mediation: no secret in committed data | external hypothesis `H_cred`; tested | the vault; the end-to-end test searches the store and journal for every secret |
| SEL10, SEL-18 | User Interaction: pending across activations, responder authorized, a duplicate gets the recorded resolution | enforced (record); trusted (responder) | Tool record and keyed `prompts`; `ingress` for `respond` requests; S5-F tests |
| SEL11 W0–W3, SEL-6 | Workspace scopes: entries kept, narrowing only, committed results within scope | trusted implementation assumption (W0–W3); enforced per session (scope prefixes) | `workspace.py`; `confinement` checks every scope reachable from a session is under the principal's prefix |
| SEL-6, SEL-8 (actual effects) | operations and credentials within scope | external hypotheses `H_scope`, `H_W`, `H_K`, `H_S` | backends |
| SEL12 | attachment and Sandbox | external hypotheses `H_K`, `H_S`; H_NR (§2) | — |
| SEL13 A1–A3, SEL-5, SEL-10 | Agent work state and resumption from committed state | enforced (keyed graphs, write scopes, the base-graph projection and seven invariants at every rule, [`agent.md`](../spec/agent.md) §6); trusted (`F_A` correspondence) | `declared_contracts`; `test_agent.py`, `test_agent_recovery.py`, `test_conversations.py` |
| SEL14 Pu1 | the pure Agent takes no external input | enforced | `std.agent` declares no input rule (`takes_input` is false) |
| SEL14, SEL-19 | purity on the journal; attribution to services | external hypotheses `H_pure`, `H_svc` | — |
| SEL15, SEL-20 | description soundness for ok-results; MCP adapter | external hypotheses `H_ops`, `H_MCP` | — |
| SEL19, SEL-21 | conditional capability flow | enforced on this configuration | `session_flows`: from each session's own creation (two sessions of one principal are two segments), `K` and `H` as SEL19 defines them, step by step over the journal; the premises (initial ends in `H`, no transfer of a `K`-end outside `H`) and the conclusion after every commit; `confinement` |
| SEL1 `H_if` | Worker interfaces change no logical state outside a commit, give users no activation control, bypass no authorization | trusted implementation assumption | `entelia_std.runtime`; the SDK Worker |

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
| 1. invoked only under the right that recorded the intent | enforced | `Tool.invoke_intent` compares the intent's `x` with the current right |
| 2. at most once per introducing activation | enforced (on one Worker process) | `runtime.once` marks the start before the invocation |
| 3. never once the activation has ended | trusted implementation assumption, under the operating conditions below | `runtime.activation_live` |
| 4. an intent found under another right is `uncertain`, never invoked; a failed invocation is `uncertain` | enforced | `Tool.invoke_intent`; T3 keeps `uncertain` final |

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
check (`tool.py`, before `runtime.once`) and the command's start: paused by the operating system,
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

None open. Closed in this pass:

- MCP's effect class was fixed at `deduplicated`, a claim of `H_F_T` that a server not honouring
  idempotency keys breaks. It is now the MCP executor's initialization parameter `effect`,
  `nonrepeatable` unless the definition (`mcp_effect`) names a weaker class for a server known to
  support it.
- The Agent re-asked an `uncertain` non-repeatable call under a new key, against decision 1. It
  now declines and reports it.
