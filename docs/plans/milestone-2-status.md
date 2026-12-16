# Milestone 2 — status

Plan: [`milestone-2.md`](milestone-2.md); target: [`sel-target.md`](sel-target.md) (the completion
goal, adopted 2026-12-11). Formal baseline `entelia-formal` `v0.1.1`.

## 2026-12-11 — first end-to-end realization

The maintainer set the goal "implement the SEL and finish end to end test". This is the first
implementation, on branch `feature/std-core`. It follows the Phase 0 documents, and the deviations
are listed below. The integration gate (conditions 3 and 4) still awaits the maintainer's approval,
and every decision listed there remains open to change.

### Implemented

- **Server additions G1 and G2** (`user-api.md` §2). G1: `GET /v1/external/{alias}/data` on the
  alias credential, plus the read accessor `Engine::exposed_data`, a read transaction that leaves
  semantics unchanged. G2: an optional `exposure_token_file` (narrowed after review,
  below). Both are documented in `api.md` and `openapi.yaml`.
- **`programs/python` (`entelia-sel`):**
  - the protocol and the program base;
  - the Tool record with the read, idempotent and non-repeatable invocation rules (H_NR through the
    right identity);
  - the registry (`lookup` by `dup` or `derive`, `list`, `register`);
  - Model (scripted), Workspace (scopes, `narrow`, `derive`, `attach`, fail-closed), Sandbox
    (non-repeatable, attached scope), MCP (stdio, `tools/list`, `tools/call` with a vault-resolved
    credential reference), Auth (principal-bound ends, credential references, `Allow`) and User
    Interaction (identity channel allocated in the intent commit, responses through it only);
  - the Session Provider (assertion verification, `Allow`, a narrowed Workspace end and a bound
    Auth end, the session `(R, U, UI)` created in one commit and none of its ends kept);
  - the User executor (ingress record keyed by the client's key, `BoundAuthorized`, conflicts,
    dispatch to a new Agent, prompts and responses);
  - the pure, step-local Agent with a model-driven tool loop;
  - the gateway (identity provider, short-lived ingress assertions, `Visible` filtering, no Admin
    API);
  - the Worker runtime (current right, alias binding).
- **Tests** (`programs/python/tests`). Each runs a real server, Worker processes and the gateway,
  and the history is checked on the oracle:
  - 5-a: the whole flow through every service; a retry with the same key changes nothing, and a
    different request under the key is a conflict;
  - another user sees nothing of the first user's session, and their scope excludes the first
    user's files;
  - the store scan finds no secret, user token or assertion key;
  - an unauthenticated user is refused; a user without `Allow(createSession)` gets no session;
  - 5-b / 2-b: every Worker is killed during a non-repeatable run. The replacement answers
    `uncertain`, the Agent asks again under a new key, and no call ever ran twice;
  - 5-c: a restore to before the user's answer. The gateway shows the request dispatched and the
    question open, the command's run is not undone, and answering again completes the task;
  - G1 and G2: what each credential can do.
- **Milestone 1 suites unchanged and green** on the modified server: the SDK (271 tests, 73
  histories) and the system tests (13 tests, 13 histories).

### Found and fixed by the tests

- An exposed program must never rest. In the Milestone 1 realization of K4, an exposed executor
  whose empty commit recorded its view is not offered again, so a pending input waits forever.
  `programs.md` §8 already said this; the base now applies it to every exposed program.
- An intent must be introduced by a transition, never at intake. Intake and the transition share a
  commit, so an intent recorded at intake let the invocation happen in the commit that introduced
  it. The kill test caught a command run twice for the same call.

### Added the same day

- **Bootstrap through Root** (Phase 1). `standard.m0()` is `M0 = {u, Root}`. The
  administrator's User executor `std.admin` is exposed as `admin`; its keyed calls go through its
  ends, and their answers are kept in its data. `standard.configure()` is the administrator's calls:
  - Root's `create` (C11.1, the E1 environment) makes each service;
  - then it makes the Session Provider, giving it a new end to each service and moving the
    Workspace's root scope and the Auth admin end to it (a scoped end is moved, never duplicated);
  - the stages are awaited in order, since a channel's messages have no order.

  The full user flow runs on this configuration. (The first, static `M0` with every service
  written into it was removed after review.)
- **Registry protocols** (Phase 2, SEL5): `resolve` with upstream forwarding (budget,
  `Fwd = ⊥`, refusals passed back, concurrent forwards), `grantAdmin`, `register` of a transferred
  end, `list`.
- **Contract checkers** (`entelia_conformance.checks`). They run on the retained history of every test,
  after the oracle:
  - Tool records (T1–T3, and non-repeatable entries entering as intents);
  - ingress (I0–I4);
  - TableGranted;
  - confinement (no channel joins two principals' sessions; every scope and Auth binding reachable
    from a session is its principal's).

  Each checker is shown to catch an injected fault, and the session membership it relies on is
  asserted on a real run.

### Completed the same day

- **Configured provisioning** (SEL6, `std.provider`):
  - `prov(type, def)` admitted by `Ok` (the allowed types);
  - one commit spawns the child in `init_τ(def, N)`, where `"$self"`, `"$grant:<name>"` and
    `"$handover"` name the child's actual initial ends (`InitLinked`);
  - children that use an environment start `Pending(h)`.
- **E3 delivery** (C6.1): the administrator's `deliver` gives the registry by inheritance; the
  child accepts it and writes its member notice.
- **Member records and migration** (SEL5.4, SEL5.5):
  - members are added only from a notice read through the end, or by an Attach;
  - `migrateOut` runs Offer (μ allocated in the commit), Consent, Detach+Transfer (accepted requests
    and forwards answered, every record of `ē` removed, `moved` written) and Attach;
  - offers through ends outside `MigAllow` are ignored. Registries never write member notices, so
    no registry's end is ever migrated.
- **Discovery** (SEL8): descriptions `Δ`, and `list(filter)` sound and complete over the table.
- **Deduplicated effect class** (SEL4): invoked in the reading commit with an idempotency key fixed
  by the call. MCP `tools/call` carries it in `_meta`, and the e2e test checks it arrives.
- **Checker `member_records`** (SEL-12): every recorded member has the registry as its parent.
  Shown to catch a stale record.
- **Tests:** `test_provisioning.py` covers `Ok`, E3 with `InitLinked`, delivery, the member
  record, listing with and without a filter, a refused and a successful migration (Agent untouched,
  `ē` owned by the target, offers and consents cleared), and a Workspace whose root scope is on the
  handover end. `programs/python/tests`: 12 passed, three runs in a row, every history conforming
  and every contract checker clean.
- **Isolating sandbox runtime** (SEL12, $H_S$): `sandbox_runtime: bwrap` runs every command under
  bubblewrap, with every namespace unshared (no network, no host processes), system directories
  read-only, and only the attached copy at `/work` and a private `/tmp`. The e2e deployment uses it
  whenever `bwrap` is installed. `test_sandbox_runtime.py` shows that host files are absent, the pid
  namespace is private and the only network interface is loopback, while the `local` runtime reads
  the host file.
- **Claude model adapter** (SEL16): `std.model` with `script: claude` rebuilds the transcript into a
  Messages request at every inference, with one strict client tool `use` (service, operation,
  input). The request uses `claude-opus-5-5`, adaptive thinking, effort `medium` (both
  configurable) and server-side refusal fallbacks. A refusal, an invalid call or a truncated answer
  becomes a final text and is never a guessed action. The credential is the SDK's own (environment
  or profile), never in a state, a message or the journal. Tests use a fake client, so no live call
  or billing.
- **Checker `acyclic`** (SEL-A, optional): the parent relation has no cycle in any retained state.
  Shown to catch one.
- **Milestone 1 suites:** SDK 271 passed. `tests/system` `test_11_worker_independence` failed
  intermittently, on the unchanged develop server as well (1 run in 6). Two causes, both in the
  test scenario:
  - a rest is a recorded commit, and the SDK Leaf rests when it is offered `L` before the
    requester's next call;
  - the scenario's phases advanced on an API-only rest.

  Both now count only commits with steps, the rule every trigger in the harness already follows.
  The asserted alternation (API-only, SDK, API-only, each continuing from the other's state) is
  unchanged.

## 2026-12-11 — review corrections (PR #47 review)

The implementation was reviewed against the Core and SEL contracts, not the PR description. G1 is
approved as a read-only committed-data observation interface.

- **BoundAuthorized** (SEL7.3). `U` now commits an input only if the assertion verifies to `u`,
  `Allow(u, session:<op>)` holds, and `u = u₀` or a recorded delegation covers the operation.
  Principal authentication alone no longer admits. Delegation is implemented: `delegate {to,
  scope}` from `u₀` only, scope ⊆ {`task`, `respond`}; a delegate's entries record their requester
  `by`; a delegated response carries its responder. The gateway checks `Allow` first (`403`) and
  shows a session to its principal and its delegates only.
- **Prompt identity** (SEL10). A prompt's external identity is its identity channel's name, never
  reused (CEM G3), not an array position. A response for a prompt not in the record — dropped by a
  restore — or already answered is refused (`unknown_prompt`).
- **G2 authority narrowed.** The exposure credential's only operation is `PUT
  /v1/exposure/{alias}` `{executor, worker, right}`. It binds only under the executor's current
  right, never rebinds an alias bound to another executor, never unbinds, never lists. Admin
  exposure routes take the admin token only. The gateway holds no exposure credential: G1 answers
  `404` for an unbound alias, and the gateway trusts an alias only for the User executor of that
  session. Trust assumption: `user-api.md` §2.2.
- **Checkers say what they check** (`programs.md` §15):
  - `ingress` checks `Allow` and the delegation rule on every new entry, that a delegation is
    added only with `u₀`'s `delegate` entry of that commit, and dispatch grounding: one call
    carrying the accepted request, to an Agent of the session's `R`;
  - `table_granted` checks completeness and the provenance of each entry, not just soundness;
  - assertion verification is not checkable from committed data (the assertion is never
    committed), and is shown by the negative end-to-end tests.
- **Acceptance scenarios completed:**
  - negative authorization: a user without `session:task` is refused at the gateway and by `U`;
    another principal's credential is refused on a session; a delegate's task and delegation are
    refused; a third user sees nothing;
  - delegation: a delegate answers a prompt and the answer carries the delegate;
  - stale response after restore: a response for a prompt the restore dropped is refused, and the
    re-asked prompt has a new identity.
- **Removed:** the prompt index ids, the gateway's exposure listing and token, the exposure token
  on `/v1/admin/exposure`, the static `M0`, `spawn_named`, and `docs/spec/core-protocol.md`.
- **Documents reconciled** with the package as built: `programs.md` (structure, requests,
  checkers, and §16, the Phase 0 design not implemented), `user-api.md`, `api.md`, `openapi.yaml`,
  `security.md`, `integration-review.md`.

## 2026-12-11 — SDK developer experience and runtime integration

From the SDK review. No Engine change; no SEL concept in the SDK.

- **Activation context and lifecycle hooks** (`sdk.md` §6.1). `entelia.worker.current()` gives
  the read-only activation context: executor, worker, right, commit count, ended, stopping.
  `Worker.on_activation` runs before the first commit; its failure is the activation's failure,
  and the right is released with the failure hint. `Worker.on_activation_end` always runs before
  release. `entelia-sel`'s runtime now uses only these: no private method is overridden, the
  per-right cache is dropped at the end of the activation, and configuration is per Worker.
- **Exposed programs**: `StandardProgram.exposed(x)`, per executor. The SDK never rests an
  exposed executor (K4); this replaces each program's own `rest` override.
- **Typed spawn**: `spawn_typed` takes a state function of the new channel's parent end, and
  `Execution.next_name(after)` names a later allocation, so no program counts steps.
- **Clients**: `ExternalClient.data(alias)` (G1), `ExposureClient.claim(...)` (G2), and
  `errors.Ended`.
- **Payload**: immutable (`copy` and `deepcopy` return it), and `size` counts beyond `len()`'s
  bound.
- **Not done**: performance work. Nothing was measured on real SEL work, so nothing was
  optimized. Tutorials: the SDK and `entelia-sel` READMEs give the entry points; full tutorials
  are future work.

## 2026-12-11 — Program API; entelia-sel written with it

From the SDK design review: two developer levels, the **Program API** and the **Raw API**
(`sdk.md` §7). A program is a `State` class and a `Program` with `@handle` / `@on_input` handlers,
`@transition` bodies building one commit through a `Transaction`, `@invariant` / `@initial`
predicates and an `idle` policy. It compiles into the existing C9 translation, so no execution rule
is added. Codec, initial state, `Admit`, `H`, `T`, `R_h` and `R_t` are derived from the
declaration.

- **Equivalence:** declared programs and hand-written C9 twins give the same commit, step for step,
  refusals included (`test_declarative.py`).
- **entelia-sel** is written with the Program API. No `Transition`, `StateAfter`, fragment or step
  counting is left. Committed states and messages are byte-identical, so the checkers, the
  gateway and every end-to-end scenario run unchanged and pass.
- **Differences:**
  - the provider's handover channel is made right after the spawn (`spawn(links=1)`), so its name
    differs;
  - malformed protocol messages (extra keys, wrong types) are now read and dropped instead of
    partly processed.

## 2026-12-11 — Program API review corrections

- **Each rule keeps to its own target.** A handler changed the state the SDK compared it against,
  so a handler without a target could change the control state, and one with a target could set
  another value that was then silently overwritten. Where another handler declared that edge, the
  C9 graph check let it through. A handler now works on a copy; both cases are refused. A
  regression test reproduces it (`test_each_handler_keeps_to_its_own_target`), and `sdk.md` §7.1
  states the rule.
- **`entelia.declarative` split** into `schema` (records and their encoding), `rules`
  (decorators, `Idle`), `transaction` (guard and handler contexts, `Transaction`) and
  `declarative` (the compilation to C9). All internal; `entelia` still exports the same Program
  API, and the two developer levels are unchanged.
- **Agent made readable.** `next_move` now only names the move. Each move is its own transition:
  `lookup`, `infer`, `finish`, `give_up`, `attach`, `call_tool`. On 1 152 generated states (task,
  action, tools, waiting, attached end, owned ends) the old and new Agents give identical commits,
  rests and refusals.
- **Tutorial and example:** `docs/tutorial.md` walks through `examples/python/orders.py`, the
  dispatcher declared with the Program API, which is tested on a server like the other examples.

## 2026-12-11 — recovery and authorization review (independent)

An independent review of `entelia_std` against SEL2–SEL4, SEL7.3 and SEL9–SEL11 confirmed the
recovery behaviour (rights across restore, H_NR, keys, prompts, exposure) and the authorization
paths (BoundAuthorized, delegation, ingress, scope narrowing, no secret in the journal). Fixed:

- **The Sandbox kept callers' Workspace ends** and ran any caller's command over any end it
  held. This was confirmed on a server: the administrator read Alice's file. A first fix lent each
  end to one call, but the reviewers rejected it, because it still told ends apart by their names:
  a name is not a secret and not proof of delegation. The fix is now structural (2026-12-11, second
  round). No Sandbox is shared: the Session Provider makes one per session through a Sandbox
  provider and binds it once, through its handover end, to a Workspace end of the session's
  principal. Only that session's registry gets the handover end. `run` takes `dir`, a path inside
  the bound scope, instead of an end, and the Agent no longer transfers ends with calls. Tests:
  `test_each_session_has_its_own_sandbox` and `test_sandbox_calls.py`. The `confinement` checker
  counts the Sandbox as a member of its session.
- **Two intents for one call** when the call was read twice during its attach (SEL4 T0). The
  attach path now checks the record first; `test_sandbox_calls.py`.
- **The `session` claim of a createSession assertion** was minted but never checked; now it must
  match.
- **Principals must be one path segment** (they name `/users/<principal>`); `..` would have
  reached the root.
- **Gateway observation by a delegate** now also needs `Allow` for the operation (SEL7.3: the same
  binding).

Kept for the phase that implements each one (the reviewers' list; contract gaps, not new audits):

| Item | Contract | Phase |
|---|---|---|
| A resolved prompt asked again answers `unknown_prompt`; SEL10 returns the recorded resolution | SEL10 | before M2-C |
| A non-repeatable invocation must not start after its activation ended (`runtime.once` checks the right, not that the activation is live) | H_NR | before M2-D |
| MCP effect class and idempotency: the key is `(type, via, κ)` with no request digest; `security.md` says `(spawn channel, end, κ)` | SEL15, H_F_T | M2-D |
| Workspace `write` is declared `idempotent`; a repeated overwrite after a restore can undo a later write. Match the backend's real consistency and deduplication | SEL11 Restore | M2-D |
| Credential references are bearer: `vault_resolve` does not check the grant's principal; `acquireCredential` issues a new grant per repetition; no lifetime | SEL9 | M2-E |
| A provider restored away keeps its exposure alias; the recreated one fails `claim` | K4, restore | before M2-E |

## 2026-12-11 — M2-A: packages and Worker pools (PR #50)

- **Type-aware acquire** (engine.md §7.1): acquire `types`; a server-configured classifier
  (`typed-state`) keeps the Engine codec-free. Classes are physical offer metadata, recomputed on
  every data write, after reclassification on open, and after every restore (tested from M0 and
  from a checkpoint). The filter is a scheduling hint, not an authorization.
- **SQLite schema v2**, upgraded from v1 on open after an automatic pre-upgrade copy
  (`<store>.v1-<seconds>`). Downgrade only through that copy, and only if nothing used the
  upgraded store (store-sqlite.md §4.1).
- **Nine executor packages** in `packages/` (core, session, agent, model, workspace, sandbox, mcp,
  auth, interaction), each with an `entelia.yaml` manifest and `entelia.programs` entry points.
  `entelia-sel` keeps the protocol, base, tool record, runtime, adapters, checkers, the loader and
  `entelia-worker`. No program list remains. Packages create each other's types by name
  (`packages.program`) and import none of each other (tested by an import scan).
- **`entelia-worker --packages`**: a Worker loads every installed package and hosts the named
  ones, naming their types in acquire.
- **Acceptance.** The system tests run three disjoint pools (control, agents, tools) on one Engine.
  In `test_pools_run_their_own_types_and_recover_after_replacement`, the tools Worker is killed
  during a Sandbox run. No other pool takes the Sandbox, and a replacement tools Worker settles
  the call (H_NR: `uncertain`, then a new call). Every Worker log is checked: none was offered a
  type its pool does not host.

Not in M2-A: package artifacts, install by the Server, retention for restore points (M2-F); system
definitions (M2-B). Dependencies between packages are declared as interfaces
(`provides`/`requires`); a spawned type must be *installed* where its creator runs.

## 2026-12-11 — repository split

`entelia-sel` became its own repository, split from `adventibus/entelia` at `02ce4aa`
(platform-design.md §12). Paths and names in the sections above are those before the split:

| Before (in `entelia`) | Now |
|---|---|
| `programs/python/src/entelia_std` (`entelia-std`) | `sel/src/entelia_std` (`entelia-sel`) |
| `programs/python/tests` | `tests/` |
| `packages/` | `packages/` |
| `entelia_std.packages`, `entelia_std.worker_cli` (`entelia-worker`) | the SDK: `entelia.packages`, `entelia-worker` (sdk.md §9) |
| the SDK's test fixtures (`sdk/python/tests/conftest.py`, `recorder.py`) | the SDK's harness `entelia.testing` (sdk.md §8) |
| `test_server_additions.py` (Engine API, no SEL) | `entelia/sdk/python/tests/` |
| `docs/spec/{programs,security,user-api,integration-review}.md`, `docs/plans/milestone-2*.md` | `docs/` here |

Every manifest names the SEL Worker runtime (`runtime.worker: entelia_std.runtime:serve`), so the
SDK's `entelia-worker` runs SEL packages on a `StdWorker`. Behaviour is unchanged: the same 29
tests pass here against `entelia-server` and `oracle-check` built from `entelia`, and the two
server-addition tests pass in `entelia`.

## 2026-12-11 — M2-B: configurator and system definitions

The SEL target (`sel-target.md`) was approved in principle with four corrections, made in its §5,
§6.1, §8.1–8.2, §13 and §14. M2-B implements them:

- **`std.configurator`** (`entelia/core`): runs a plan by keyed calls in dependency order; each
  step's status is committed state (`waiting`, `sent`, `done`, `failed`); a step is sent at most
  once; ends from answers are owned under the step's id until given away; `refused` or `uncertain`
  fails the run without retry; a plan that can no longer progress fails as `blocked`.
- **System definitions** (`entelia_core.definitions`, `definitions/standard-agent-system.yaml`):
  `SystemDefinition` YAML with parameters, compiled into a plan of `create` steps on Root.
  `standard.bootstrap(plan)` replaces `standard.configure()`: `grantAdmin` (SEL-14), create the
  configurator, look it up, `run(plan)` giving it the admin end. Every end-to-end test now builds
  the standard system this way from `M0 = {u, Root}`.
- **Initialization policies** (`entelia_core.policy`): a provider's configuration is a template per
  type plus override schemas; ends are named by object tokens only the template may contain; a
  caller's `def` outside the overrides, invalid, or naming an end is refused `not_allowed`.
- **Keyed provisioning records** (`base.repeated`/`keep`): the provider's `prov` and the
  registry's `create`, `register`, `unregister`, `grantAdmin` answer a repeated call from the
  record — no second spawn or entry, and an end already transferred is named, not transferred.
- **Registry** `members` and `unregister` (SEL5.2).
- **Tests** (37 in all after the review corrections, every history conforming on the oracle; the full suite passed 3 runs in a row on 2026-12-11):
  - `test_configurator_resumes_after_each_kind_of_failure`: the configurator's Worker killed with a
    step sent and unanswered, with its answer written and unread, and holding an end not yet
    given; the plan finishes with every executor and entry once, contracts checked;
  - `test_a_repeated_call_acts_once`: one key sent several times to the provider and the registry,
    one spawn, one entry, one end, `conflict` for the other request;
  - `test_agent_worker_recovers_at_each_harness_boundary`: the Agent alone in its pool, its Worker
    killed while waiting for the model, while waiting for the Sandbox, and with the Sandbox's
    answer unread; each task completes, the command ran once;
  - the initialization policy cases in `test_provision_deliver_member_migrate_and_list`.

**Review corrections (closing M2-B):**

- the configurator returns Root's admin end and every end it still holds with its answer to
  `run`, success or failure, and holds no authority afterwards (sel-target.md §8.2 (6));
- a failure drains: no further step is sent, the answer waits for every sent step and reports
  every step's status; nothing is undone (§8.2 (3));
- programs declare public initialization parameters (`PARAMS`); overrides must be public and in
  the policy, and end-shaped values are refused at any depth (§6.1; `tests/test_policy.py`);
- restore rolls back retained logical state only, never external effects (§8.2 (5));
- `test_engine_restart_during_configuration` and `test_a_failed_plan_drains_its_sent_steps`.

Not in M2-B: tenant registries and their forwarding rule (sel-target.md §14.1, M2-E), schema'd
service descriptions (M2-C), reconfiguration by a later definition (needs a diff of definitions;
`unregister` is its base).

## 2026-12-11 — Executor packages, backends, configurable sessions

SEL is the set of executor packages; the shared library (`std/`, `entelia_std`) holds only what
every standard executor needs above the SDK (call protocol, program base, Tool record and H_NR,
scope order, SEL2 authorization, SEL9 credential mediation). Branch `chore/executor-packages`:

- **Backends** (programs.md §1.3): each package names the interface it needs; the Worker's
  configuration binds the implementation and the resources. States name resources, never host
  paths, commands or secrets. Storage refuses physical targets outside a scope; the Sandbox copies
  links as links; the MCP client follows the lifecycle and gives servers a minimal environment;
  policy denies by default everywhere.
- **Model is not the Agent**: a neutral inference contract; the prompt and the `use` tool are the
  Agent's harness.
- **Sessions from configuration** (§7.1): the Session Provider's `services` (`shared`, `scoped`,
  `provisioned`, `session`), `descriptions` and `target` come from the definition. `R` gets the
  descriptions and its own spawn end as its first admin end (AdminInitial). The Registry's
  `derive` lookups are gone (a lookup is a `dup`, R-5): `U` holds the scoped ends and derives one
  per task for the target (SEL18 item 9).
- **Acceptance:** `test_a_third_party_tool_is_discovered_and_used` — a package outside
  `packages/` (`tests/thirdparty`, `acme/echo`) is installed, created and granted by a changed
  definition, and used by an Agent, with no change to any standard executor.
- 44 tests; the full suite passed twice in a row.

Open from the reviews: a Workspace path checked and then opened is not atomic (TOCTOU, M2-D with
the storage backends); the Sandbox is still a per-run copy (M2-D); backends are bound per kind,
not per resource (a resource → backend map when a Worker needs two storage backends); the
Formal conformance pass is next.

## 2026-12-11 — Worker packages (entelia `feature/worker-package`)

The packaging contract is the platform's: `entelia/docs/spec/worker-package.md`, realized by the
Python SDK. SEL supplies standard worker packages and has no packaging of its own.

- **Physical, not logical.** `kind: WorkerPackage`. Installing or running a Worker creates,
  registers or connects nothing; composition is ordinary execution.
- **Metadata, initialization, implementation apart.** A Worker loads only the code it hosts. Every
  standard type except `std.sessions` ships an initialization descriptor (`init/<type>.json`,
  `scripts/descriptors.py`), verified against its code (`tests/test_descriptors.py`). Registry,
  Provider, Session Provider and `U` create types by name from descriptors (`tx.spawn("type", …)`):
  the same two steps as before, InitLinked as before.
- **Logical dependencies are diagnostics.** `provides`/`requires` per type; `definitions.diagnose`
  reports, never refuses.
- **Manifests:** `compatibility: {api: v1, sdk}`, `interop: {sel: v1}`.
- **Acceptance** (`test_a_worker_package_is_composed_into_a_non_root_registry_by_ordinary_executions`):
  only the acme pool has acme's code; the others know it by a metadata-only copy
  (`ENTELIA_CATALOG`). The Admin User has Root create a registry provider. It provisions a registry,
  whose admin end comes back by handover. That registry creates `acme.echo` on a Worker without acme's
  code. The admin discovers it by description and name, and calls it. acme's Worker is killed and
  replaced, and the same executor continues its record.
- Requires the SDK of entelia `feature/worker-package`.

Not done (worker-package.md §10): catalog, installer, retention, signed bundles, per-package
environments, per-Worker execution rights, configuration definitions shipped in packages.

## 2026-12-11 — plan revised: backends, initialization, then the conformance pass

`sel-target.md` revised (committed): backends are selected by executors and connected by Workers,
with no backend manager (§6.0); one fail-closed schema checker and program constructors (§7.4);
approved order WP → 1. SDK fixes → 2. backend contract → 3. conformance A–C → 4. Model reference →
5. conformance D–H → M2-C (§12); backend gate items 29–42 (§13). Conformance pass, then
uncommitted (committed since as `3e7e954`, below):

- (A) one effect class per Tool (`EFFECT`), operations named `invoke` or `local` (`OPS`);
- (B) H_NR: `runtime.once` marks the start, a failed or repeated computation is `uncertain` and
  never invokes again; an ended activation starts no invocation (`activation_live`);
- (C) SEL10: prompts `pending`/`resolved`; a repeated answer from an allowed responder gets the
  recorded resolution; observers see status and resolution.

Targeted tests pass (`test_tool_contract.py`, `test_descriptors.py`, `test_e2e.py` 9/9); the full
suite has not been run on these changes. D–H open (`sel-target.md` §12, CP).

## 2026-12-11 — steps 1–3: schema checker, constructors, backend contract, conformance A–C

- **1. SDK** (`entelia` `f170a79`): one fail-closed schema checker (`entelia.initialization`;
  unknown keywords refused at any depth; `oneOf`, `allOf`, `const`, bounds, lengths, item counts,
  `pattern`; `all` for rules across fields); programmatic initialization by the program's
  constructor `construct(params)`, computed twice; metadata-only packages bound by format and Engine
  API, not by `sdk`. SEL `5f3e066`: `policy.py` uses that checker; malformed policies refused when a
  definition loads and `bad_policy` at `prov`.
- **2. Backend contract** (docs): `entelia` worker-package.md §6.1, SEL programs.md §1.3.
- **3. Conformance A–C** (SEL `3e7e954`, the work listed above, now committed).
- Tests: SEL 55 passed; SDK 314 passed; `entelia` tests and examples 24 passed.

Next: 4. Model reference (MR), then 5. conformance D–H.

## 2026-12-11 — step 4: Model reference; plan extended for M2-C–E

- **Model reference** (SEL `ca6d587`): `std.model` selects its backend (`target`, `model`,
  `options`); `entelia_model.targets` resolves against the Worker's drivers, services (secret by
  name) and allowed endpoints; an OpenAI-compatible adapter; no fallback (unresolvable: no answer,
  no record, logged). The Agent's `model_source` takes a service by name or provisions its own
  Model; `U` passes `target.init` and refuses `bad_target`. Provider `all` rules check the template
  with the def over it. Tests: two inference services in one Worker, Worker replaced with targets
  unchanged, provider pairs, an Agent provisioning its Model (gates 29, 30, 36, 38).
- **Plan** (`sel-target.md`): the General Agent as a C9 construction with subgraphs, written first
  (`docs/spec/agent.md`, M2-C0); Workspace as the Agent's environment; skills by progressive
  disclosure; bounded context and compaction as a protocol; basic dynamic MCP in M2-C4; Workspace,
  Sandbox, MCP and Auth each to show the backend contract (gates 43–49); General Agent gates 50–56.
  `entelia` `docs/plans/journal-storage.md`: physical journal encoding, measured first.

## 2026-12-12 — R1 decided; Model corrections

- **R1 approved** with refinements (`construction-review.md` §3.1, §4): field components versus
  projections, rules moving several keyed entries, fragment composition by an explicit list,
  view invariants limited to the observation, shared Tool record, and how the recorded authorization
  decision relates to TableGranted.
- **Model corrections** (found by review): allowed endpoints match scheme, host, port and whole
  path segments, not a string prefix; a target has exactly one form (`oneOf`); an ambient SDK
  credential only for a service configured `ambient: true`; a malformed provider response is
  `backend_error`, never repaired into `{}`; an Agent whose Model cannot be had finishes instead of
  asking again.
- **Tests:** SEL full suite 66 passed, oracle 21 histories conform (after the Model reference and
  these corrections; the earlier "55 passed" predates both).

- **R2 SDK construction layer** (`entelia` `519c05d`, sdk.md §7.5): keyed machines with declared
  moves (several entries per rule), fragments with write scopes composed by an explicit list,
  `derived` control checked but never set, `Commit.rules` trace, `Program.describe()`. All compile
  into `StandardProgram`. View checks are deferred to the first program that needs one (S5). What
  drove it: the Configurator cannot declare `control = "phase"` while it inherits `Std`, because
  `idle → running` happens in `serve`, under a generic transition with no target. SDK suite 321
  passed (80 histories conform).

- **SDK review fixes** (`entelia` `e572884`): checks on the final successor (a field target is applied
  before the write-scope check), unique keyed identities with a hashable status, a trace that
  records the one selection the commit makes; `OWN` places a program's own rules among its
  fragments.
- **Goal set (2026-12-12): the production desktop app** on Linux, macOS and Windows, with inference
  configured by the user. Plan: `entelia-app` `docs/plans/desktop-production.md` (P1 = R3–R5 here).

## 2026-12-12 — R3, first part

- `entelia_std.fragments`: `Caller` (replies matched by end, key **and echoed request**; stray
  replies counted), `Answers`/`Server(ops)` (answers decided by handlers, written by one transition;
  unknown operations refused), `Invalid` (malformed messages counted). `Standard` is the rule-free
  type base; `Std` keeps the old dispatch for programs not yet converted.
- **Configurator constructed**: `control = "phase"` (idle → running → done, running → failing →
  failed), keyed steps (`waiting → sent → done | failed`, `waiting → done`, `waiting → failed`),
  `fragments = (Server, OWN, Caller, Invalid)`, the invariant "sent ⇔ outstanding call". `run` is
  reserved at admission. `INIT = ()`: one initial state, so its descriptor stays sound with an
  invariant of its own. `tests/test_configurator_construction.py`: a second run in the same commit
  refused, replies in any order, failure drains without new steps, a reply with a different echoed
  request is not an answer, unknown and malformed messages.
- **F1 fixed**: the Agent takes the task in the step that admits it (`Std.admitted`); a second
  task is refused `busy` (test). **F4 fixed**: the Session Provider decides `A(u,c,Λ)` once at
  intake and records it; later steps read the record. **F2/F3 for `Std`**: replies must echo their
  request; `env` is read only when acceptable; the blanket drop now reads only malformed messages
  and stray replies, and leaves every other message unread.
- Found: a third-party package's descriptor embeds SEL's internal state fields (`answers`,
  `strays` changed `acme.echo.json`). Independently versioned packages need internal fields kept
  out of descriptors, or a compatibility range. Tracked for WorkerPackage distribution (P5).
- Tests: SEL 73 passed (21 histories conform), SDK 325 passed.

### 2026-12-12 — A1 (R3): every standard program constructed; `Std` deleted

The production plan (`entelia-app` `docs/plans/production.md`, approved 2026-12-12) names this
step A1. Every standard program now derives from the rule-free `Standard` and declares its own
graph; the dispatcher `Std` (`accept` / `serve` / `on_reply` through one `next_job`) is gone.

- **Session Provider**: keyed sessions `ABSENT → pending | denied`, `pending → asking →
  created | failed`; transitions `ask`, `bind`, `create_session`; replies read per purpose;
  invariant: pending records exactly for sessions in progress (`bcdc0a4`).
- **User Session**: keyed requests (`accepted → deriving | ready → dispatched → done`) and
  prompts (`pending → resolved`); transitions `respond`, `derive`, `dispatch_task` (`bcdc0a4`).
- **Admin**: keyed operations `ABSENT → queued → sent → ABSENT`; `deliver` and `call` apart; a
  key already pending is not admitted again (before, a `deliver` could overwrite it).
- **Registry**: keyed requests by (end, key), the oldest accepted served next by the transition
  of its operation (`repeat`, `query`, `forward`, `change`, `offer`); forwards `forwarded → given |
  failed → ABSENT`; migrations `offered → consented → ABSENT` (`detach`); consents it gives
  `due → sent`. Migration no longer threads through the request queue (F6).
- **Provider**: keyed requests; `repeat` and `provision`.
- **Tools**: one `Tool(effect, ops)` fragment (intake, `repeat`, the class's edges: `invoke_now`
  for read / idempotent / deduplicated; `intend` and `invoke_intent` for non-repeatable), keyed
  `work` and `record`. Workspace `scope_end`, Auth `bind_end`, Sandbox `bind`, `attach`,
  `attached`, `attach_failed` (a run is attached before its intent). `ToolService` stays only
  as a declarative shorthand listing the fragment, for third-party Tools (`acme.echo`).
- **Interaction**: the Tool record with no invocation edges, and its own prompt graph (`ask`,
  `take_response`); no longer overrides a superclass rule to disable it (F6).
- **Agent** (the present one, replaced in B): `take_task`, the six moves, one reply handler per
  purpose; the environment through the `Environment` fragment.
- Found: an invariant of its own makes a type with parameters lose its descriptor (the rule
  allows one only with `INIT = ()`). The Registry's `forwarded_are_outstanding` and Admin's
  `answered_once` are therefore construction-test checks until A4 separates public initialization
  from internal state construction.
  **Resolved (A4, first part)**: the SDK's `@invariant(reads=…)` (`entelia` `db9a71f`) declares
  and enforces the fields an invariant reads; an invariant that reads no settable field keeps the
  descriptor. Both are declared invariants again; Admin's descriptor now takes only `ends`.
- A second call with the same end and key now stays unread while the first is in progress (the
  keyed machine has one entry per call), where `Std` queued it twice.

### 2026-12-12 — A4: public initialization apart from internal state

- `@invariant(reads=…)` (SDK `db9a71f`): Registry `forwards_outstanding` and Admin
  `keys_answered_once` are declared invariants again; Admin's descriptor takes only `ends`.
- `State.omit_defaults` (SDK `b55f6b9`): SEL's internal fields (`ctr`, `calls`, `work`, `member`,
  `answers`, `strays`, and a Tool's `record`) are encoded only when they differ from their
  defaults. No initial state, and so no descriptor, contains them: SEL can change them without
  changing a package's descriptor (`acme.echo.json` is now `{env}` only, regenerated once; test
  `test_a_packages_descriptor_holds_none_of_seLs_internal_fields`). A Tool's record is no longer
  an initialization parameter. Metadata-only provisioning is unchanged: descriptor states stay
  byte-identical to the code's (`initialization.verify`). `protocol.state_of` fills the omitted
  fields for observers. SEL suite: 89 passed, 21 histories conform.

### 2026-12-12 — A2, A3, A5: constructions tested, conformance D–H, Worker credentials

- **A2.** Construction tests for every program: Model, MCP, Auth and Agent
  (`test_service_construction.py`) join Registry, Admin, Provider, Tool, Session and Sandbox.
- **A3 D.** The Session Provider records its decision `A(u, c, Λ)` with the session;
  `table_granted` checks the table strictly against it. `U` is spawned with `R` as its
  environment and sends its member notice (`registered_members`). A failed construction records
  the ends it leaves (`left`).
- **A3 E.** A dispatched executor is checked by its type's descriptor (`_declared_init`).
- **A3 F.** `declared_contracts`: every program's declared invariants and keyed edges, read from
  its code, on every committed state (a path through `ABSENT` is not a move).
- **A3 G.** `session_flows`: SEL-21's premises and conclusion over the journal's steps from each
  session's creation, `K` and `H` as SEL19 defines them. The `deployment` fixture passes the
  journal; every end-to-end test runs all checkers.
- **A3 H.** `docs/verification/conformance.md` classifies every Formal SEL property and
  hypothesis; none outstanding. H_NR: a lease margin before the intent and before the invocation
  (`runtime.activation_live`, SDK `lease_left_ms`); the operating conditions and restricted paths
  are stated there. MCP's effect class is configured per server (`effect`, default
  `nonrepeatable`). The Agent never repeats an `uncertain` call and reports it; it stops after 32
  tool calls.
- **A5** (`entelia` `be3fca2`): scoped Worker credentials in the server.
- **OOM guard** (`entelia` SDK testing): a history over 32 MB is not checked; the oracle runs
  with at most 4 GB (notes/2026-12-12-oom-incident.md).

Next: report step A; B0 needs approval before B1.

### 2026-12-12 — B: the General Agent (B0 approved; B1–B5 implemented)

- **B0** [`docs/spec/agent.md`](../spec/agent.md): approved; the implementation's changes are marked
  "(as built)" there (Ending returns each end to its own peer and `term`s in a fresh activation;
  the workspace is optional for readiness; MCP tools as `<service>__<tool>`; subagents get the
  registry and a narrowed workspace only).
- **The Agent** (`packages/agent`): subgraphs as SDK fragments (Discovery, Conversation, Context,
  Invocation, Delegation, Reasoning, Ending), a base-graph projection checked at every rule, five
  keyed machines, seven declared invariants; the harness pure (`harness.py`).
- **B1/B2/B4** initialization as a graph: member notice, Model (service or provisioned), the
  registry's listing, each MCP server's tools, skills by front matter (bodies on `skill__load`);
  tools only from descriptions, which packages declare in their manifests and the definition loader
  registers; several calls outstanding (`parallel_calls`), MCP credentials by reference.
- **B3** transcript archived per event in the Workspace; the window compacted by the Model in its
  own commits, an event removed only once archived and acknowledged.
- **B5** conversations in `U` (`open`, `message`, `stop`, `close`, `end`; `task` one-shot): follow-ups
  queued, Stop ends the turn at once (late replies recorded), Close drains and ends the Agent owning
  nothing; subagents from a `kind: agents` provider; limits.
- **Checks:** SEL suite 114 passed, 22 histories conform (oracle) and the SEL contract checkers
  (extended: conversations in `ingress`; SEL-12 under `EnvKept`). **Real model:**
  `tests/test_real_model.py` (opt-in, `ENTELIA_REAL_MODEL=1`, `OPENROUTER_KEY`) passed with
  `openai/gpt-oss-20b` through OpenRouter: `sandbox__run` then `workspace__read` from the discovered
  catalog, the second turn answered from the conversation's context.
- **Returned channels closed:** a registry, provider or Tool service that gets an ended Agent's
  end back closes that channel by its own rule (`Returned`) [corrected 2026-12-13: it removes nothing; see below];
  `test_conversations.py` asserts no executor holds both ends of a channel after the conversations.
- **Recovery at every commit boundary** (agent.md §9): `test_agent.py` runs a whole conversation
  (initialization, parallel calls with a credential, a follow-up, a skill, compaction, Stop with a
  held call, Close, `term`) three ways: plainly, with a new program decoding the committed state
  after every commit, and with every commit built twice from the same view; the answers, calls,
  final state and phases are identical.
- **Real model in the full suite** (`ENTELIA_REAL_MODEL=1`): 117 passed, none skipped, 24
  histories conform. Alone, 10 of 10 runs passed with the Workspace paths described as absolute.
  Seen while tuning, all model behavior, never a system fault: `wc` run through `/bin/sh -c` (the
  check now accepts it); paths with a leading space or relative, refused `out_of_scope` as the
  Workspace's contract says; with a `pattern: "^/"` added to the schemas, gpt-oss-20b read `/`
  until the Agent's 32-call limit stopped the turn (pattern removed). Such a 32-call turn makes a
  history the oracle cannot check within `ORACLE_MEM_MB=4096` (a test-infrastructure limit).
- **Subagents in a deployment** (`test_conversations.py`): the child is made by the session's own
  `agents` provider (kind `session`), so it is a session member and the registry end it gets never
  leaves the session (SEL-21; with a shared provider the session checker refused that transfer:
  delegation had only been tested on the program alone); it gets a narrowed workspace and an Auth
  end the parent derives (`dlg.derive`), and its MCP call gets a credential by reference.
- **Not B's:** the dedicated User API endpoints for conversations: the approved B0 (§8) gives
  them to D, over the requests B added.

### 2026-12-13 — A–B review closure (review of 308fbb1; the Implementation Directive)

Corrected (the review's P0s):
- **Workspace required** for every Agent, subagents included: `InitReady = EnvReady ∧
  WorkspaceReady ∧ ModelReady ∧ DiscoveryReady`, ownership in the LocalView (`ready`); `no
  workspace` refuses every message. (B had made it optional to simplify delegation: withdrawn.)
- **Tool records never removed:** `Returned` closes a returned channel and removes nothing;
  `tool_records` is strict again (the deletion exception of 2026-12-12 withdrawn).
- **Restore-safe transcript:** immutable files named by sequence and content digest, a hash chain
  whose head is in the committed state; a reused sequence after a restore gets another name.

Added (P1s): rediscovery (`refresh`, the Discovery subgraph re-run between turns, relayed by `U`);
the complete Model request bounded (system, skills, tool schemas, summary, window, reserved
output; a Model's declared token limits); backpressure and bounds (`inbox`, `message_chars`,
`summary_chars`, `uncertain` by digest, `turn_inferences`); archive failure retried, messages
refused `context_full` until it recovers; skills beyond the index named, searchable
(`skill__search`) and loadable by name. Stated, not fixed: a subagent's authority is narrowed only
in the Workspace (agent.md §5.7 table): **open**.

Measured:
- Program level, 200 turns: the Agent's committed state ≤ ≈ 24 KB, flat after turn 20; Model
  requests ≤ ≈ 25 KB; 800 archived events, the chain whole.
- **Deployment, release-blocking finding:** at 100 turns the journal is 648 MB in 1,934 records
  (quadratic), the Model service's state 1.7 MB (its Tool record keeps each whole inference
  request, ≈ 17 KB, T0), `U` 65 KB (≈ 630 B per turn, I0); 200 turns exceed the 10 GB cap.
  Causes: T0 keeps `done(q, r)` with the whole `q`; every commit's `Write` records the
  executor's data before and after (`d0`, `v`). The test is kept, opt-in (`ENTELIA_LONG=1`),
  until the decisions are made (Tool record representation, record retention in Formal,
  physical journal encoding).

Checks: SEL suite with `ENTELIA_REAL_MODEL=1`: 125 passed, 1 skipped (the long deployment test),
24 histories conform. Evidence matrix: entelia-app `docs/plans/completion-matrix.md`.

### 2026-12-14 — the store's chunked journal, measured; the remaining bound is logical

entelia `feature/journal-delta` 9196e1b (store-sqlite schema version 3, chunked steps;
`cargo test --workspace` passes). The 100-turn deployment run against it (inline requests,
this branch):

| at 100 turns | value |
|---|---|
| logical journal (`/v1/admin/journal`) | 647 MB, 1,921 records (unchanged, as designed) |
| journal as stored (chunks + manifests) | 55.6 MB (11.6× smaller) |
| store file | 159 MB (chunks of about 4 KiB on 4 KiB pages spill into overflow pages, close to 2×; executor rows) |

The run was killed again after turn 100 (exit 137 inside 10 GB). The test process reads the whole
logical journal, and so does the oracle. Disk is no longer the bound; the logical size is, and it
comes from Tool records that only grow (the Model's: 1.73 MB at 100 turns). The fix is the record
release in `docs/spec/proposals/tool-record-release.md`, which changes a Formal law and the
`tool_records` checker and so awaits the user's approval. Nothing in it is implemented.

### 2026-12-14 — B5 follow-ups

- **Auth narrowed for subagents** (a986821): `derive` with `resources`. The child's end acquires
  credentials only for the services of its allowed tools; checked in the program and in a
  deployment (the binding is `["mcp", "workspace"]`).
- **Registry not narrowed:** SEL8 D1 rules out a partial view of `R`. The child needs a registry
  of its own, an architecture decision that is pending.
- **Refresh through U:** a deployment test (`refresh` between turns, then the next turn).
- **Subagent cleanup tested:**
  - a refused narrowing or derivation closes the child already made, and its channel closes when
    it returns its end;
  - a Stop reaches a running child, and its late answer is recorded but not acted on.

### 2026-12-14 — SEL4 T0′ implemented (f961d88); 200 turns measured

Callers release settled keys and Tools drop the entries below (approved proposal); the checker
enforces T0′ exactly. The full suite passes (132 passed, 23 histories conform). The opt-in
200-turn run now finishes within 10 GB:

| turn | Agent | U | Model record | journal |
|---|---|---|---|---|
| 50 | 13 KB | 34 KB | 1 entry, 13 KB | 56 MB |
| 100 | 24 KB | 66 KB | 2, 44 KB | 135 MB |
| 150 | 17 KB | 97 KB | 3, 46 KB | 230 MB |
| 200 | 27 KB | 129 KB | 3, 75 KB | 336 MB |

- **The Agent, sampled every 10 turns,** rises and falls with compaction: its peaks stay near
  28 KB, and its maximum is 44.6 KB, within its construction bound. The test now asserts that
  bound instead of a ratio to the turn-50 sample.
- **Still open:** U's request record (SEL7.3 I0) grows by about 640 B per turn. The recorded
  history (888 MB) is therefore over the oracle's cap, so the 200-turn run is not
  oracle-checked. The fix is proposed in `docs/spec/proposals/ingress-record-release.md` and
  awaits approval.

### 2026-12-14 — B5 closed; C2 Workspace on S3 started

- **Subagent authority closed** (f43add4): the child's own registry `R_c`, together with the
  narrowed Workspace and the restricted Auth end.
- **C2:** `entelia_workspace.s3:S3Storage`, behind the optional extra
  `entelia-workspace[s3]` (boto3). The Worker's configuration binds it; credentials come from the
  environment variables it names.
  - **Same contract on both backends:** one suite runs on the filesystem and on a real MinIO
    server (`tests/test_storage_contract.py`). It covers reading and writing, listing, stat,
    delete, scope escapes refused by the backend after normalization, an unknown resource, an
    unreachable service (`Unavailable` → `refused(unavailable)`, no fallback), and one bucket
    shared by two backends.
  - **A deployment on S3:** a whole conversation runs on S3 with its history oracle-checked; its
    transcript lands in the bucket and nothing is written locally.
  - **Found and fixed:** the local backend raised `ValueError` on a NUL path where it should
    refuse `OutOfScope`.
  - **MinIO:** it ships source only now (Docker Hub repository gone, downloads 410). The tests
    take `ENTELIA_MINIO_BIN`, a binary built with `go install github.com/minio/minio@latest`.
- **Full suite with MinIO:** 159 passed, 2 skipped, 24 histories conform.
- **C2 still open:**
  - versions for transcripts and artifacts;
  - the path-escape suite on macOS and Windows (needs those machines);
  - backend-specific attachment to the Sandbox from S3;
  - filesystem races (TOCTOU) in LocalStorage under concurrent writers.
