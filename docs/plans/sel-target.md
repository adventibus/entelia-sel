# Entelia SEL — target architecture

**Status:** the maintainer's target for `entelia-sel` (2026-12-11), adopted as the completion goal
of Milestone 2. It extends `docs/spec/programs.md` (what is built), `entelia`
`docs/plans/platform-design.md` (packages, Workers, repositories) and formal SEL `v0.1.1`
(`entelia-formal` `spec/sel.md`). New operations, manifest fields, registry names and the
Workflow package are **product design**, not formal rules and not yet built; each is marked
**built**, **partial** or **planned**. §14 lists what the check against the formal model and the
code found.

**Revised 2026-12-11** after the worker-package correction and two reviews of it: backends are
selected by executors and connected by Workers, with no backend manager (§6.0); initialization is
validated by one fail-closed schema checker and may use a program's own constructor (§7.4); the
roadmap (§12) is SDK fixes → backend contract → conformance A–C → Model reference → conformance
D–H → M2-C; the backend gate is §13 items 29–42. Every item is marked **committed** (on a pushed
branch), **uncommitted** (in a working tree only) or **planned**.

> Entelia SEL is a complete, extensible standard agent system composed entirely of ordinary
> Entelia executors, connected through registries, providers, and explicitly granted capabilities.

SEL is neither an agent library nor a new Engine: it is a set of standard worker packages and
the standard distribution that composes them into a working agent system. Nothing here adds an
Engine feature for agents.

## 1. Goal

Installing SEL is enough to build an agent system with:

- authentication, authorization and several tenants;
- persistent per-user workspaces and sessions;
- conversational agents, long tasks, subagents and workflows;
- models, tools, MCP servers and skills registered at run time;
- code execution and file work in external sandboxes;
- user approval, questions, answers and stopping work;
- context compaction and long-term memory;
- recovery of work after Worker and Engine failures;
- extension by installing independent worker packages;
- one User API for the desktop and server deployments of `entelia-app`.

## 2. Terms

| Term | Meaning |
|---|---|
| Worker package | the installable distribution unit of programs |
| Program type | the state and behaviour contract of an executor |
| Executor | a logical actor that exists in the system |
| Provider | a program that creates executors |
| Registry | the capability directory: service names and the endpoints they give |
| Backend | an external service an executor uses (inference server, S3, Kubernetes, Vault, an MCP server); independent of Entelia, shareable by many Workers and executor types |
| Backend interface | the package's contract with a kind of backend (`ModelBackend`, `StorageBackend`) |
| Backend adapter | the package's code for one kind (`openai-compatible`, `s3`, `filesystem`) |
| Target | the part of an executor's state (or of a recorded request) that selects its backend and names the external resource |
| Worker configuration | what a Worker can reach: named services, the adapters it has, how it resolves secrets |
| Worker | a physical process running executor programs |

One installed `entelia/workspace` package serves many Workspace executors, one per user or
project; several Workers run them, possibly over one S3 backend.

## 3. Packages and program types

The nine packages stay; Core gains the configurator; Workflow is a new package. Skills and memory
start as Workspace and Agent features.

| Package | Type | Purpose | Lifetime | State |
|---|---|---|---|---|
| `entelia/core` | `std.admin` | bootstrap administrator | system | built |
| | `std.registry` | registration and discovery | system, tenant, session | built (M2-B added `members`, `unregister`) |
| | `std.provider` | configured provisioning | system, tenant | built (SEL6; M2-B: initialization policies, keyed record) |
| | `std.configurator` | runs a system definition | configuration task | built (M2-B) |
| `entelia/session` | `std.sessions` | Session Provider | system, tenant | built |
| | `std.session` | User executor | session | built |
| `entelia/agent` | `std.agent` | general agent harness | task, conversation | partial (§6.3) |
| `entelia/model` | `std.model` | external inference calls | system, tenant | partial: scripted, Anthropic |
| `entelia/workspace` | `std.workspace` | persistent files and resources | tenant, user, project | partial: local filesystem |
| `entelia/sandbox` | `std.sandbox` | external execution | session, task | partial: host, bwrap, per session |
| `entelia/auth` | `std.auth` | identity, policy, credential mediation | system, tenant, user | partial: assertions, file vault |
| `entelia/mcp` | `std.mcp` | external MCP servers | tenant, user | partial: stdio |
| `entelia/interaction` | `std.ui` | questions and approvals | session | built (SEL10; repeated answer in the conformance pass) |
| `entelia/workflow` | `std.workflow` | composing executors | workflow run | planned |

The general `std.provider`, configured with allowed types, an initialization policy and grants,
creates most executors: no provider per kind. The Session Provider stays a specialized program:
authentication, policy evaluation and session composition are its own policy. Roles (general,
coding, research agent) are provider configurations of `std.agent`, not new types; a new type only
when the harness or the state contract differs.

## 4. Logical structure

```
Admin User
  └─ Root Registry
       ├─ system services: Auth, Model
       ├─ providers: sessions, agents, workspaces, sandboxes, MCP, interaction, workflows
       └─ tenant registries ── authorized provisioning and grants
            Tenant A Registry
              ├─ Tenant Session Provider
              └─ per session: User executor + Session Registry
                   → Agent, subagents, Sandbox, Interaction, Workspace access, Model access
            Tenant B Registry … (the same)
```

Edges are composition; access is only the endpoints actually passed. A tenant is not a formal
primitive: it is a registry, providers and policy. The desktop configures one personal tenant;
servers add tenants.

## 5. Registries

A registry is a capability directory, not a list of executors. Names are local to a registry; the
Engine gives dots no meaning.

**Operations** (formal SEL5.2). **Built:** `list` (with descriptions, SEL8), `lookup`, `resolve`
(bounded upward search, SEL5.3), `register`, `create`, `grantAdmin`; member records (SEL5.4: the
`member` notice, `leave`, removal of ends no longer owned) and member migration (SEL5.5:
`migrateOut`, offer, consent, detach, attach), tested by
`test_provision_deliver_member_migrate_and_list`; and, since M2-B, the `members` query (admin;
answers `M_r`) and `unregister` (admin; removes `D(n)` and `Δ(n)`; the endpoint stays owned: not
Stop, not revocation).

**Root registry.** The system's initial composition, never reachable by users. Example names:
`system.auth`, `system.model.default`, `providers.{registry,agent,workspace,sandbox,mcp,interaction,workflow}`,
`tenants.personal`, `tenants.organization-a`. Root's admin end and broad resource ends never pass
to a tenant or a session.

**Tenant registry.** What one organization or person may use: `sessions` (`std.sessions`),
`model.default`, `model.coding`, `workspace.shared`, `agents.general`, `agents.coding` (agent
providers), `tools.github` (`std.mcp`), `tools.search`, `workflows.default`.

**Session registry.** What the user's agent actually discovers and uses — only the services
allowed for that session: `model`, `workspace` (the user's scope), `sandbox` (this session's),
`auth` (bound to the user), `interaction`, `agents.general` (subagent creation), `tools.github`,
`workflows`. The agent never reaches Root or the whole tenant: it discovers and calls only
through the registry end it was given. The Session Provider computes SEL7.2's allowed set `A` and
composes exactly that; forwarding must preserve it (§14.1).

## 6. Package targets

### 6.0 Backends: selected by executors, connected by Workers (all packages)

Physically Entelia is the Engine and Workers; logically, executors and channels. Backends are
outside both: deployed and supervised by the deployment (Compose, Helm, systemd, the desktop
supervisor), never by the Engine, never by a central manager. The Engine consumes its own store
through its implementation contract; a Worker consumes the backends of the programs it runs through
their packages' contracts, the same way. **No backend manager, no global backend registry, no
`RuntimeDefinition`, no shared backend base class, no Engine change.**

| Question | Answer |
|---|---|
| Who runs a backend? | the deployment, or an external provider |
| Who selects it? | the executor: its initial state, an authorized provisioning definition, or a recorded request when its contract allows it |
| Who connects to it? | the Worker running that executor, with its package's adapter |
| Who defines the interface? | the program's package (`ModelBackend` in `entelia/model`, …) |
| Who decides access? | the logical contracts (ends, scopes, SEL11–12) and the backend's own physical access policy |
| May Workers share a backend? | yes; sharing a backend is not sharing authority |
| Does the Engine know it? | no |

**Selection** happens at one of three points, by the program's contract:

1. *system configuration*: a system definition creates the executor with its target (an
   organization's Auth, a shared Workspace);
2. *provisioning*: a provider's policy lets a requester choose among allowed targets
   (a Model executor on `local-inference`);
3. *per request*: a long-lived service lets the caller choose per call (`infer` with a model
   name); the choice is part of the request, so it is in the Tool record (T0) and a recovery never
   changes it.

**What a target holds.** Driver (`openai-compatible`, `s3`), service location — a direct endpoint
or a named service the Worker configuration resolves — and the resource identity (a model, a
bucket and prefix, a runtime id). No secret: a credential is a reference resolved by the Worker
(§6.7). Each package defines its own target schema; nothing forces one universal shape. Where
recovery depends on it (Workspace, Sandbox), the resource identity is in committed state; a
Worker on another machine reaches the same resource through its own configuration.

**Resource identity, not address.** What must stay stable is the external resource, not how it is
reached. A new endpoint, DNS name or failover address for the same bucket, model or runtime is an
ordinary operations change. Pointing a name at a different resource (an empty bucket, another
cluster) changes the resource: the Worker refuses to serve the executor on it, and moving the data
is an explicit migration. A package checks identity by the resource itself — a marker or id the
backend reports (a bucket's identity object, a runtime id, a server's stated id) — never by
comparing service names or addresses.

**Worker configuration** says what a Worker can reach and how it resolves names and secrets
(`services: {local-inference: {endpoint, secretRef}}`); it never replaces the backend an executor
selected. The generic part of that contract — that a Worker gets configuration and secret
resolution from its deployment — is `entelia`'s (worker-package.md); every backend meaning stays in
its package.

**No fallback.** A Worker that lacks the adapter or cannot resolve the target never uses another
backend. It neither answers nor records an intent: it gives up the activation and reports why, so
a suitable Worker takes it (deployment places Workers so that every Worker of a type reaches that
type's backends; backend-aware scheduling is not planned). A temporary connection failure before
any effect is retried or answered `unavailable`. After an effect may have started, recovery follows
the Tool's SEL4 effect class: a `read` or `idempotent` call may run again; a `deduplicated` call
may run again with its idempotency key, only where the server is known to honour it (`H_F_T`); a
`nonrepeatable` intent is never started again — `uncertain` (H_NR).

| Situation | Outcome |
|---|---|
| invalid initialization parameters, disallowed target | provisioning refused |
| adapter missing on this Worker, target unresolvable here | activation given up, diagnosed; no answer, no intent |
| backend temporarily unreachable, nothing started | retried, or `unavailable` |
| authentication failed | refused (or a renewal, by the contract) |
| effect may have happened | by class: run again (`read`, `idempotent`, honoured `deduplicated`), else `uncertain` |
| effect done | the recorded result |

**Validation.** A provider override is checked by the same schema checker as initialization
descriptors (§7.4), not a separate implementation; combinations (this target allows these models)
are the type's: a schema over the whole parameter object (`oneOf` per target), or the program's
constructor when the rule is not a schema. The generic provider never learns what a field means.
A requester-chosen endpoint is checked by provider policy and again by the Worker (allowed hosts,
no internal networks, no local commands from a URL).

`entelia_std.runtime.backend(kind, default)` — one implementation per kind per Worker, with a
default in the code — is removed once every package resolves its own target (§12). Nothing replaces
it with a framework: each package has a small resolver for its own targets; shared code is limited
to configuration access and secret resolution.

### 6.1 `entelia/core`

`std.admin` holds the first administrator authority and requests system composition.
`std.registry` as §5. `std.provider` creates executors from its configuration and hands them
over; callers never inject endpoints, admin authority or internal state.

Before M2-B the provider checked only that the type was allowed and that the `$grant:` names in
the caller's `def` were its grants, then passed `def` into the child's initial state: a caller
could set any field, authority fields included. M2-B replaced this with a **provider-controlled
initialization policy**, per allowed type (built, `entelia_core.policy`). Each program declares
its **public initialization parameters** (`PARAMS`, a schema per field); internal and authority
fields (`env`, `ctr`, `calls`, `work`, `record`, `admins`, `grants`, `scopes`, …) are never among
them, so no policy can open them to a caller. An override must be both in the policy and public,
valid under both schemas, and nothing in `def` may be an end token or shaped like an end reference
(`{"chan", "sign"}`) at any depth:

- `init`: the provider's template — every field the caller may not set, including every end
  (`$self`, `$handover`, `$grant:<name>`). Only the provider's configuration names grants.
- `overrides`: the fields a caller may set, each with a schema (type, bounds, enumerations); a
  `def` with any other field, or any `$`-placeholder, is refused `not_allowed`.
- the child's initial state is the template with the validated overrides, checked against the
  program's initial predicate before the commit.

```yaml
type: std.provider
configuration:
  std.agent:
    init: {harness: general, maxSteps: 100, model: "$grant:model", env: "$handover"}
    overrides:
      instructionsRef: {type: string}
      contextBudget: {type: integer, minimum: 1000, maximum: 200000}
```

`std.configurator` replaces `standard.configure()`: an ordinary program that runs a system
definition by ordinary requests (§8).

### 6.2 `entelia/session`

**Session Provider** (`std.sessions`): verifies the identity result, evaluates policy, prepares
grants, and creates the session registry (allowed services only), the User executor, Interaction
and the session's Sandbox. The user's existing Workspace is reused: the session gets a scoped end
only.

**User executor** (`std.session`; formal SEL7.3 — a session stays a composition of registry, User
and policy, not a new primitive). Operations: `task` (built), `respond` (built), and planned
`continue`, `stop`, `approve`/`deny`, `delegate` (built as SEL2 delegation), `endSession`. It
records request key, requester, target, result and status; the same request under the same key
returns the existing task, never a second agent (built: keyed grounding, SEL3).

### 6.3 `entelia/agent` — the general harness

**A construction first** (M2-C0, `docs/spec/agent.md`, before the M2-C harness). The General Agent is
an Entelia distributed state machine, not an application workflow that happens to persist its
state: a Standard Program `P = (S, D, Init, T, H)` (Core C9), with its control states, durable
data, initial states, admission, handlers, transitions, rest condition, invariants and a
refinement projection onto a small base graph (`Initialized, Working, Settling, Completed,
Stopping`), written before the code. It is composed of **subgraphs** — construction units of the one
program, not executor kinds, not a workflow engine:

| Subgraph | Concern |
|---|---|
| Environment | environment acceptance; required ends (registry; scoped Workspace) |
| Discovery | instructions, skills (metadata), Model, tool descriptions |
| Context | working context, transcript archive, compaction |
| Reasoning | Model requests, observed answers, the next action |
| Invocation | tool calls and their results |
| Delegation | subagent provisioning, environment and scope handed on |
| Recovery | policies for `refused`, `uncertain`, invalid observations |
| Ending | Stop, pending work settled, ends returned, legal `term` |

Each subgraph states its entry condition, durable control, admitted events, handler edges,
transition edges, invariants, exit condition, rest condition and failure policy; the program's
`R_h`, `R_t` are their union lifted onto the whole state, each preserving the others' parts and the
global invariant. The control state is a product of the subgraphs' components constrained by the
invariant, never an enumerated product. Rules the construction keeps:

- **Distributed observation.** Sending a request, the service doing the work, the service
  committing its reply and the Agent observing it are four facts. Transitions depend only on
  committed state and the Agent's LocalView; no FIFO assumption; replies matched by end and key.
  Handlers consume observations; transitions perform channel operations (C9).
- **One caller construction** (SEL3): `pending: {key → {end, request, purpose}}`; `purpose`
  (`skill.metadata`, `context.archive`, `context.summarize`, `reasoning.infer`, `tool.invoke`,
  `delegation.provision`, …) says which subgraph the reply is for; the caller code knows no
  service's meaning.
- **Failures are edges.** A missing reply is not a failure; `refused`, `uncertain` and invalid
  replies have explicit edges per subgraph; a Worker failure is not an Agent transition. An
  `uncertain` external effect is never silently turned into a new invocation: the Agent checks by a
  safe request, asks the user, or returns the uncertainty. No timeout from the Worker's clock; a
  deadline is an observed message of a service whose contract says so.
- **Initialization is a graph, the constructor pure.** For the standard Agent, a scoped Workspace
  is required before inference: given by the requester by legal transfer after handover (SEL6), or
  obtained through an authorized service protocol — never duplicated as a provider grant.
  `InitReady = EnvAccepted ∧ WorkspaceAccepted ∧ OwnsRequiredEnds`; arrival order is free. A
  requester that never supplies the Workspace leaves the Agent waiting (Formal does not oblige it):
  the product defines refusal or an observable cancel.
- **Stop is a request** (C3.5–C3.6): `Running → Stopping → Draining → Settling → Terminated`; no new
  tool work after Stop; started effects are not cancelled by it; cancelling a task and ending the
  executor are separate operations.
- **Verification by the construction:** graph conformance, view agreement, endpoint ownership,
  keyed grounding, event deferral, reordered replies, no inference before `InitReady`, recovery at
  every commit boundary, legal rest and ending, refinement to the base graph, purity (SEL14).

**Workspace is the Agent's execution environment** (M2-C1), not a tool found on demand: skills,
instructions, memory, transcripts and artifacts live there; existing scopes are reused, a new
Workspace is never provisioned needlessly; initialization fails explicitly when the required
authority cannot be obtained.

**Model selection (built with the Model reference, §12).** The Agent's state names how it gets its
model: an existing service by registry name (`{mode: service, name: model.coding}`), or a new
Model executor from a provider (`{mode: provision, provider: providers.model, def: {target,
model}}`), made once and kept for the task (SEL16's two patterns). The Agent Worker never
connects to inference and holds no inference credential.

Today: a Model–Tool loop (about 135 lines) that delegates every external action to service
executors, sends the whole transcript to the model, and looks up the tool name the model asked
for. Target:

- **Dynamic tool discovery:** tool schemas built from registry descriptions (§7.3); no tool list
  in the agent's code.
- **Subagents:** the same `std.agent` (or a compatible type) created through a provider end the
  parent holds; the child gets only the workspace and tool scope it needs, never all of the
  parent's authority.
- **Context** (M2-C3): bounded working context — `summary_ref`, `transcript_ref`, recent messages,
  memory, skill and artifact references, a revision and a token budget — never an indefinitely
  growing transcript in state. The full transcript is append-oriented or immutable, versioned
  Workspace data with stable event identities; a reference is committed only after the storage
  acknowledgement is observed (`Discard(e) ⇒ ArchiveAcknowledged(e)`), and a repeated write of the
  same identity is safe. Compaction is a distributed protocol of the Agent, Workspace and Model,
  each step its own commit; pending calls, authority, unresolved work, tool-call/result pairs,
  active instructions and observed uncertainty stay structured durable state, never entrusted to a
  summary (a summary's faithfulness is the Model's contract, not Formal's). Policies: context
  budget, compaction thresholds, tool-result size limit, maximum steps, maximum concurrent
  subagents.
- **Inference requests grow the journal too:** a bounded Agent state alone does not bound it, since
  each `infer` message and the Model's record carry the context. M2-C sends bounded inline context;
  reference-based context (an artifact and its digest, read through an authorized Workspace scope —
  a reference grants nothing) follows with M2-D.
- **Memory:** Workspace data and a search tool first; a memory executor only when it needs its
  own meaning.
- **Ending work:** after Stop, no new work and no new tool calls; existing external effects are
  reported as they are. A returned result does not end the executor: reused and ending agents
  have distinct lifecycle policies.

### 6.4 `entelia/model`

A pure client of external inference: `describe`, `infer`. The inference engine is never an
executor (weights, GPU, KV cache and scheduling are an external system's). Default integration:
an OpenAI-compatible API; other provider adapters where needed. **The reference for §6.0**
(planned, §12): one Model Worker runs executors on different backends.

```yaml
type: std.model
init:
  target: {driver: openai-compatible, service: local-inference}   # or endpoint: https://…/v1
  model: qwen
  options: {maxTokens: 16000}
# Worker configuration (physical; not the executor's state):
services:
  local-inference: {endpoint: "http://127.0.0.1:8080/v1"}
  company-anthropic: {endpoint: "https://api.anthropic.com", secretRef: anthropic-key}
```

The generic `std.provider` creates Model executors from an authorized definition (override schema
on `target` and `model`, combinations checked by the type, §6.0). One type, many registered
services: `model.default`, `model.reasoning`, `model.coding`, `model.vision`.

### 6.5 `entelia/workspace`

Outlives sessions; each session gets a scoped end. **Target** (M2-D): `storage: {driver, service}`
and a stable `resource` (`{bucket, prefix}`, or a name the Worker maps to a host path) in committed
state; the Workspace provider chooses them by policy, never a caller's host path or another
tenant's bucket. `attach` becomes the backend's: a limited credential or a restricted mount for the
scope, not only a `{resource, prefix, mode}` description — a Sandbox whose Worker can reach the same
storage gets only the attached scope. Operations: `list`, `stat`, `read`, `write`,
`narrow`, `attach` (built), `delete`, `mkdir`, `move`/`copy` where the backend supports them
(planned). Backends: local filesystem (built), S3-compatible storage, Kubernetes PVC. Many
Workspace executors may share one physical storage; each keeps a clear resource identity and
scope. `dup` never copies a scope: the service issues a narrowed end, which then moves by legal
transfer. Large files move through an authenticated streaming path or a limited credential, not
through Engine payloads, and never around the Workspace's checks.

### 6.6 `entelia/sandbox`

Created per session or task by a provider. **Target** (M2-D): `runtime_target: {driver,
service}`, an execution `profile`, and a stable `runtime_id` in committed state. Creating,
attaching and disposing a persistent runtime are the Sandbox's own external effects under SEL4:
a replacement Worker finds the runtime by its id (or by the creation identity recorded with the
intent) and never makes a second one. The deployment runs the cluster or daemon; the Sandbox
executor decides when its runtime exists. The per-run copy runtime stays as an ephemeral backend
that claims no persistence. Operations: `bind` (once, at provisioning), `run`
(built); `status`, `cancel`, `dispose` (planned). Backends: host shell (approval-based, **no
isolation claimed**, said so in its description), bubblewrap (built), containers, OpenSandbox,
Kubernetes pods. Physical runtimes may be shared; logical sandboxes holding different users'
workspace authority never merge into one executor. `cancel` reports only what the backend
confirmed; it never claims to undo an effect.

### 6.7 `entelia/auth`

| Area | Function | Backends |
|---|---|---|
| Identity | who the user is | local OIDC, Keycloak |
| Policy | what is allowed | local policy, external policy |
| Credentials | mediated external access | OS keychain, Vault, IAM |

**Trust configuration** (M2-E): an Auth executor's identity, policy and credential stores are in
its state (`trust_domain`, `identity: {driver: oidc, issuer, audience}`, `policy`, `credentials:
{driver: vault, service, namespace}`), chosen by system configuration or an approved tenant
definition — never by the requester who is being authenticated. The Session Provider and the
gateway use the same explicit ingress trust configuration (the gateway builds `LocalIdentity` and
`LocalPolicy` itself today). Credential references name their issuer, resource, audience,
principal, scope and expiry, and are checked against the issuer, not trusted from the message;
the Worker calling the external function resolves them. A reference usable as a bearer secret is
not ordinary journal data.

Operations: `authenticate`, `authorize`, `validateDelegation`, `acquireCredential`,
`resolveCredential`, `refreshCredential`. IdP servers, including the small local one, are
deployment-runtime services, not Auth executors. Secrets, long-lived tokens and API keys never
enter executor state or the journal. A credential reference names its holder, resource, scope,
expiry and who may resolve it; it is never a bare bearer reference (SEL9; retained item, M2-E).

### 6.8 `entelia/mcp`

One package, many services: each MCP server is its own `std.mcp` executor
(`init: {target: {transport: streamable-http, endpoint: …} | {transport: stdio, profile:
approved-…}, authentication: {resource, issuer}}`, M2-E) registered under its own name. A stdio
target names an approved profile, never a command; an HTTP endpoint is checked by provider policy
and by the Worker. The connection cache is the Worker's; no logical recovery depends on an MCP
session in memory. Operations: `list` (tools and
schemas), `invoke`, `describe`. Transports: stdio (built), Streamable HTTP. Tools are discovered
and their schemas passed to the model; a new MCP server needs no agent change. An operation the
server does not make idempotent is not declared deduplicated: it runs under SEL4's actual effect
contract (§14.4). The effect class is fixed per executor at creation: `deduplicated` only when its
target declares that the server honours the idempotency key, else `nonrepeatable` (conformance
pass).

### 6.9 `entelia/interaction`

All human-in-the-loop goes through it: `ask` (built), `confirm`, `select`, `requestInput` —
product extensions of the one SEL10 contract. It keeps the question id, allowed responders,
allowed observers and pending/resolved state; questions survive app closes and Worker failures
and reappear in **Needs You**. An allowed repeated answer to a resolved question returns the
recorded resolution and never overwrites it (conformance pass: built, not yet committed).

### 6.10 `entelia/workflow`

An ordinary program, not new semantics: sequence, parallel branches, conditions, passing
results, user approval, failure recovery (e.g. research agent → analysis agent and data tool →
report agent → approval → save to workspace). Definitions are data; a workflow executor calls only
the agents and tools it was given. No general workflow DSL before the Program API proves
insufficient.

### 6.11 Skills

A skill is not an executor: `SKILL.md`, `references/`, `scripts/`, `assets/`, installed in a
Workspace scope (system, tenant, user, project) and discovered and read by the agent. Skill code
never runs in the agent's Worker: only through an allowed Sandbox or tool. Installing a skill
grants no new authority. **Progressive disclosure** (M2-C2): compact metadata (name, description,
path, version) discovered at initialization — searched or paged when the catalog is large, never
all injected into every request; a selected `SKILL.md` loaded when relevant; references, scripts
and assets read on demand; all through ordinary Workspace requests (Discovery subgraph), no Skill
Manager, no host filesystem access from the Agent's Worker. Executing skill scripts through a
Sandbox completes in M2-D.

## 7. From package to use

### 7.1 Manifest

**Committed** (`entelia` worker-package.md, `d9c917c`; SEL `1206c53`): `kind: WorkerPackage`,
`metadata`, `programs[]` with `entrypoint`, `init` (descriptor), per-type `provides`/`requires`,
`compatibility: {api, sdk}` (strict), `interop: {sel: v1}` (never read by the SDK), entry points
in `entelia.programs`, metadata-only packages through `ENTELIA_CATALOG`. **Planned** (SDK fixes,
§12 step 1, now committed): metadata compatibility separate from execution compatibility — a Worker that only
reads a package's metadata checks the manifest and descriptor **format** version, never that
package's SDK version, which binds only the Worker that runs its code (**committed**, `f170a79`). Package artifacts and
`configuration.schema` stay planned (worker-package.md §10).

### 7.2 Lifecycle — eight independent steps

| Step | What | By |
|---|---|---|
| Install | the package artifact is placed | the platform's installer (`entelia`, worker-package.md §6); `entelia-app` is its experience, SEL has no packaging of its own |
| Load | manifest, compatibility and entry points checked; only hosted code loaded | SDK |
| Host | Workers for its types started | runtime supervisor |
| Provision | an executor with its initial state and ends created | provider, registry |
| Register | name, description and end registered | registry administrator |
| Grant | ends passed to the allowed tenants and sessions | Session Provider, service |
| Discover | listed with its schema | agent |
| Invoke | used through the end obtained | agent, user, workflow |

Installing a package never makes its tools available to every agent.

### 7.4 Initialization: schema, constructor, authorization, access

Four checks, kept apart; none stands in for another:

| Check | Question | By |
|---|---|---|
| schema validation | are these parameters well formed? | the shared checker |
| initiality | is the resulting state an initial state of the type (InitLinked included)? | the program (descriptor verified against it, or its constructor) |
| provisioning authorization | may this requester choose these values here? | the provider's policy |
| physical backend access | can a Worker reach that resource? | the Worker, at execution |

**One schema checker, fail-closed** (planned, SDK fixes). `entelia.initialization` is the only
checker: descriptors and provider policies both use it (`policy.py` keeps the policy's structure —
template, overrides, end tokens — and calls it). Its vocabulary is fixed and written down: `type`
(with `endpoint`, `bytes`), `enum`, `const`, `anyOf`, `oneOf`, `allOf`, `properties`, `required`,
`additionalProperties`, `items`, `prefixItems`, `minimum`, `maximum`, `minLength`, `maxLength`,
`minItems`, `maxItems`, `pattern`. A schema with any other keyword, at any depth, is refused when it
is loaded (a descriptor) or configured (a provider policy) — never silently ignored. The bounds the
provider checks today (`minimum`, `maximum`, `maxLength`, `maxItems`) are kept. A descriptor may
give a schema for the whole parameter object (`"all"`), checked after the per-field schemas, so
cross-field rules (allowed target/model pairs) are enforceable; a provider policy may do the same
for its overrides. **Committed** (`entelia` `f170a79`, SEL `5f3e066`).

**Programmatic initialization by the program's constructor** (planned, SDK fixes). A program may
define `construct(params) → State`; the SDK uses it when present instead of overriding fields of
`initial()`'s state, and a program with required inputs need not have a default state at all.
Initialization stays deterministic and free of external effects: no backend call, no resource
creation, no clock or randomness — creating an external resource belongs to the executor's
execution, under its Tool contract. Both ways keep the typed initial data, the codec round trip
(decode, encode to the same bytes), the type's invariants and initial predicates, and InitLinked
(the ends are the spawn's own, passed by `f(ends)`). **Committed** (`entelia` `f170a79`): the SDK
computes the constructor twice and refuses differing bytes — a diagnostic for nondeterminism, not a
proof of purity (a constructor could repeat an effect and return the same bytes); determinism and
freedom from effects are the constructor's contract. The pre-check of a creator (provider, `U`)
builds the state with placeholder ends; the spawn itself names the ends its commit allocates
(InitLinked).

### 7.3 Service description

Every callable service registers a description of one shape (`kind`, `interface`, `name`,
`description`, `operations` with `inputSchema`, `outputSchema`, `effect`, and `capabilities`).
The agent builds the model's tool definitions from it. A description grants nothing: the service
checks scope, policy and input on every call. (SEL8 descriptions today are free maps filtered by
equality; the schema is M2-C.)

## 8. Standard system definition

`definitions/`: `standard-agent-system.yaml`, `personal-environment.yaml`,
`tenant-environment.yaml`, `general-agent.yaml`, `coding-agent.yaml`, `research-agent.yaml`.

**Initial state stays minimal:** the Admin User (`std.admin`) with its admin channel, and the Root
Registry. Everything else is built by the configurator.

A definition (`kind: SystemDefinition`; the schema is M2-B's work) names `services` (auth,
model), `providers` (`allowedTypes` each), `registries`, `sessionProviders` (environment,
services, authorities) and `exposure`. Names in a definition are not endpoints: the configurator
obtains ends by ordinary requests and answers and registers or passes them legally.

| # | Step | By |
|---|---|---|
| 1 | Admin User and Root initialized | Engine init |
| 2 | configurator created, given admin authority | Admin User |
| 3 | registries and service providers created | configurator |
| 4 | Auth and Model configured | configurator |
| 5 | tenant registries and resources | configurator |
| 6 | tenant Session Providers | configurator |
| 7 | limited grants to the Session Providers | registry, provider |
| 8 | Session Provider exposed | its executor's Worker |
| 9 | result checked, done | configurator |

A definition runs at first install and on explicit reconfiguration only — never again on each
app start.

The configuration inputs stay separate: **infrastructure** (the deployment's: which backends run
where), **Worker configuration** (what each Worker can reach, its adapters and secrets), the
**system definition** (which executors, providers, registries and policies exist, including which
backend choices each provider allows), and **provisioning requests** at run time. Starting
infrastructure or Workers never provisions or registers an executor; the configurator is an
ordinary executor started by an explicit administrator request.

### 8.1 Bootstrap

From `M0 = {Admin User, Root}`, the operator makes four keyed Admin User calls, each awaited
before the next: `grantAdmin` on Root (SEL-14: admin authority comes only from `grantAdmin`);
`create("configurator", std.configurator, {plan})` on Root; `lookup("configurator")`; and
`run` on the configurator, giving it the new admin end in the same commit (C3.3). The configurator
accepts one `run`, and answers it when the plan has finished or failed; the answer is kept in the
Admin User's data for the operator. Root's ends stay with the Admin User and the configurator:
definitions give services their environment from tenant registries, never from Root.

### 8.2 Recovery protocol

Reusing a request key does not by itself make provisioning idempotent: a key only matches a reply
to its call. The configurator, the provider and the registry each carry part of the guarantee:

1. **The configurator never re-sends.** A plan is a list of steps, each a call `{id, to, req,
   give?, after}`. Each step's status is in the configurator's committed state: `waiting`, then
   `sent` — in the commit that writes the call — then `done(out)` or `failed(out)` in the commit
   that reads the reply. A step is sent at most once. A configurator whose Worker fails resumes
   from its last commit on another Worker; the replies to sent steps are on their channels and are
   read there. Nothing is sent again.
2. **Endpoint ownership is state, never an assumption.** An end in an answer is owned by the
   configurator under the step's id; a later step that gives it transfers it in the commit that
   sends that step, and from then on the configurator no longer owns it.
3. **No automatic retry; failure drains.** A step answered `refused` or `uncertain` fails the run:
   an `uncertain` create may have happened. Independent steps can be outstanding together, so a
   failure does not mean the others have settled: from the failure on, no step is sent, and the
   run is answered only when every sent step has been answered (a step never answered keeps the
   run open, visible in `status`). The answer gives every step's final status — `done`, `failed`,
   or `waiting` (never sent). Configuration is not a transaction: a failure undoes nothing; steps
   done before or alongside it stay done. The operator decides; a reconfiguration is a new plan.
4. **Effectful requests are recorded by their services.** The provider (`prov`) and the registry
   (`create`, `register`, `unregister`, `grantAdmin`) keep a keyed record `(end, key) → (request,
   answer)`, as the Tool record does (SEL4). A repeated call — same end, same key, same request —
   gets the recorded answer and has no second effect: no second spawn, no second entry. The same
   key with a different request is refused `conflict`. A recorded answer naming an end that was
   already transferred names it again **without transferring anything**: the end has one owner,
   the requester that read the first answer; a repeat never creates a second end.
5. **Restore.** Restore removes a suffix of the journal for every executor at once: the
   configurator's state, the services' keyed records and every executor, entry and end they made
   go back to one earlier point together, so a step the restored state shows as `waiting` has no
   effect **in the retained logical state**, and sending it again is the first send in that
   history. This holds for committed state only: an external effect or resource made after that
   point — a process, a file, a call to an outside service, a Sandbox command — is not rolled
   back, and the restored records no longer show it.
6. **Authority is returned.** The configurator holds Root's admin end only for the run. Its answer
   to `run` — success or failure — transfers that end and every end still held back to the
   caller in the same commit (`ok {"phase", "failed", "steps", "ep", "left"}`). Afterwards the
   configurator holds no authority; it stays as the record of what it did (`status`) until
   cooperative Stop (M2-C) lets it end. The administrator's own admin end was never given away.

The M2-B recovery test kills the configurator's Worker after each kind of step (sent and
unanswered; answered and unread; an end received and not yet given) and checks that the finished
system has each executor and entry exactly once, and that no end has two owners. A second test
restarts the Engine twice during a run (a step sent and unanswered; an end received and a call
through it waiting); a third has a step refused while another is outstanding and checks the
drain, the reported statuses and the returned ends.

## 9. Extension scenario: a third-party tool

`acme/pdf-tools` (type `acme.pdf`; `extractText`, `getMetadata`, `renderPage`; `provides:
pdf-tools/v1`, `requires: workspace/v1`, `permissions: workspace:read`). The administrator
installs it and starts its Worker, creates an `acme.pdf` executor through a provider, passes it a
scoped Workspace end, and registers it as `tools.pdf` in a tenant or session registry. The agent
discovers it (`list` → `tools.pdf` → `lookup`) and uses it.

**Done when this works with no change to the Engine, the SDK, the agent or the app.**

## 10. Worker placement

| Pool | Packages | Role |
|---|---|---|
| control | core, session | registries, provisioning, users |
| agent | agent, workflow | agents and workflows |
| model | model | inference requests |
| storage | workspace | workspace work |
| execution | sandbox | external code |
| integration | mcp | external services |
| security | auth | authorization and credentials |
| interaction | interaction | the user's part |

The desktop may merge them into a few processes; servers scale them out. A Worker creates a
type from its descriptor, knowing its package by its metadata only; only a type without a
descriptor (`std.sessions`) needs its code where it is created (worker-package.md §5). Pools are not a security boundary:
type-aware acquire is a scheduling filter, so untrusted executor code runs in its own Engine trust
domain.

## 11. User API

| Area | Needed | Today |
|---|---|---|
| Identity | sign-in, current user, permissions | assertion only |
| Sessions | create, list, detail, end | create, readiness |
| Conversations | history, send, follow-up | — |
| Tasks | run, status, result, stop | run, status, result |
| Agents | discover, configure, create, use | — |
| Workspaces | list, read, upload, download, edit | — |
| Skills | list, install, select, remove | — |
| Tools | available tools and schemas | — |
| Workflows | definitions, run, status, result | — |
| Interaction | questions, approvals, answers | prompts, answer |
| Events | state changes filtered by permission | — |

Desktop and server use the same API. The gateway forwards authenticated requests to the User
executor and never uses the Admin API; it owns no agent or workflow state. A user's history is
the agents' conversations and tasks, never the Engine journal, which stays the console's
administrator domain. These contracts are written in `docs/spec/user-api.md` before the app
builds on them.

## 12. Roadmap and completion criteria

| Step | Goal | Done when |
|---|---|---|
| M2-A | packages | independent packages on Worker pools — **done** |
| M2-B | configurator, system definitions; provider initialization policy; keyed provisioning records; registry `members`, `unregister`; Agent Worker recovery tests | the whole system is built from the minimal M0 by a definition, and survives Worker failures mid-way with every executor and entry made once (§8.2) — **done** |
| WP | WorkerPackage contract (`entelia` worker-package.md), lazy loading, initialization descriptors, spawn by name, dependency diagnostics | a Worker without a package's code creates its type in a non-Root registry; Worker replaced, executor unchanged — **committed** (`entelia` `d9c917c`, SEL `1206c53`; no PR) |
| 1. SDK | (a) one fail-closed schema checker for descriptors and provider policies, vocabulary §7.4, whole-object schemas; `policy.py` calls it; (b) program constructors (`construct`), deterministic and effect-free; (c) metadata compatibility by format version, execution compatibility by SDK | unsupported keywords refused at any depth; existing bounds kept; a cross-field rule refuses a bad pair; a type with no default state created by its constructor; a metadata-only package of another SDK version accepted when its format matches — **committed** (`entelia` `f170a79`, SEL `5f3e066`) |
| 2. BK | backend contract (§6.0): `entelia` worker-package.md section on Worker configuration (connectivity, adapters, secret resolution; no fallback; resource identity, not address; Engine unaware); SEL `programs.md` §1.3 rewritten | **committed** (`entelia` worker-package.md §6.1, SEL programs.md §1.3); no code |
| 3. CP A–C | (A) one effect class per Tool (`EFFECT`, `OPS`); (B) H_NR: at most once per introducing activation, failure `uncertain`, no start after the activation is known to have ended; (C) SEL10 statuses and repeated responses | **committed** (SEL `3e7e954`; full suite 55 passed) |
| 4. MR | Model reference: `ModelState.target/model/options`; package-own resolution replacing `runtime.backend("model")`; two backend configurations in one Worker; generic provider creates Model executors (shared checker, whole-object rule for target/model); Agent model selection (service or provision) | gate items 29, 30, 36, 38 for Model, and Worker replacement with targets unchanged — **committed** (SEL `ca6d587`). Model is the first reference only: it does not establish the architecture for the other packages (gates 43–51) |
| 5. CP D–H | (D) SEL7.2 strict TableGranted, U a member of R, failure cleanup recorded; (E) a target type checked by its declared initialization parameters (descriptor), not its internal state; (F) contract-driven checkers; (G) SEL-21 premise checker over steps; (H) `docs/verification/conformance.md`; MCP effect class by target | **planned** |
| M2-C0 | Agent construction specification | `docs/spec/agent.md`: the C9 program, its subgraphs, base graph and refinement (§6.3), reviewed before code |
| M2-C1 | Agent initialization | Environment and Workspace subgraphs; `InitReady`; recovery at every boundary |
| M2-C2 | skills and instructions | Workspace-based discovery, progressive disclosure, versioned references |
| M2-C3 | context | bounded working context, transcript archive, budgets, compaction as a protocol |
| M2-C4 | general tool discovery | native SEL tools, third-party package tools and MCP tools by registry descriptions and operation schemas, no hardcoded server or operation names; **basic dynamic MCP**: an MCP executor connected at run time (approved stdio profile or Streamable HTTP endpoint), initialization and capability negotiation, real `tools/list` schemas, invocation, structured results |
| M2-C5 | agent lifecycle | conversations, subagents, Stop and ending, recovery |
| M2-D | Workspace, Sandbox | Workspace: local filesystem and S3-compatible (MinIO in tests), storage target, stable resource identity, backend-specific scoped attachment; Sandbox: local/bubblewrap and a container runtime, persistent runtime identity, provisioning, attachment, execution, recovery after Worker replacement, explicit disposal; Workspace and Sandbox Workers share storage without sharing authority; large artifacts by reference; skill scripts through a Sandbox |
| M2-E | MCP production, Auth, tenants, sessions | MCP authentication (configured credentials, OAuth), connection lifecycle and reconnection, `resources` and `prompts` (support documented), effect class by server contract; per-executor trust domains, issuer-bound credential references, gateway trust configuration, OIDC, per-user isolation, session end; `runtime.backend()` removed |
| M2-G | product integration | workflows, the complete User API, conversation and task management |
| M2-F, M2.5 | deployment and app | offline install and the product end to end (`entelia-app`) |

M2-G is the maintainer's added step for product integration; its parts may land inside M2-C–E.

**Order** (approved 2026-12-11): WP → 1. SDK → 2. BK → 3. CP A–C → 4. MR → 5. CP D–H → M2-C →
**Construction review first** (`construction-review.md`, for decision): SDK construction layer (R2),
`Std` split and the admission/decision fixes (R3), declared graphs (R4), then step 5 (R5) and
M2-C0 (R6). M2-D → M2-E. Production Workspace, Sandbox, MCP and Auth backends, and the General Agent, wait for
step 5. Within M2-C the construction specification (C0) comes before the harness (C1–C5). Each step is
bounded: no new framework, manager, executor kind or Engine operation; no Formal change to fit the
implementation.

**Conformance statuses** (`conformance.md`, step 5). Each Formal property is one of: *enforced*
(checked by code or a checker on every history), *trusted implementation assumption* (our code is
relied on, tests only), *external hypothesis* (a backend's: `H_F_T`, `H_W`, `H_K`, `H_S`,
`H_MCP`), or *outstanding violation*. Documenting a gap is not conformance: H_NR item 3 (no
invocation after the activation ends) is a Worker obligation the Engine cannot see; the check
before the call (`activation_live`) narrows the window between the Engine revoking the right and
the Worker starting the call but does not close it, so H_NR stays a trusted assumption with that
race stated, not an enforced property, until the start is fenced (for example by a lease margin
the Worker respects).

## 13. Completion gate (acceptance tests, none passed yet unless marked)

**System composition**
1. The standard system is built from the minimal M0 — *built (M2-B: every end-to-end test
   bootstraps from `definitions/standard-agent-system.yaml`)*.
2. A configurator failing mid-way resumes — *built (M2-B: `test_configurator_resumes_after_each_kind_of_failure`)*.
3. Package install and removal are independent of registry registration — *built for Worker
   start and replacement (`test_a_worker_package_is_composed_into_a_non_root_registry_by_ordinary_executions`);
   the separate environment is an import path, not an installed wheel in its own virtual
   environment, and the caller is the Admin User, not an Agent (those parts remain).*

**Agent**
4. Conversation with a real OpenAI-compatible model.
5. Dynamic tool discovery and schema-based calls.
6. A new third-party tool used with no agent change (§9).
7. Subagents with limited authority.
8. Context compaction and long conversations.
9. Skills discovered and executed.
10. Workflows with user approval.
11. Cooperative Stop and legal executor ending.

**Resources and security**
12. Local OIDC and external Keycloak.
13. Two tenants isolated in data and access.
14. Workspaces kept after the session ends.
15. Filesystem and S3/PVC backends checked.
16. Sandboxes of different sessions isolated — *partial: per-session Sandbox built*.
17. Credential authority, scope and expiry checked.
18. MCP over stdio and HTTP — *stdio built*.

**Recovery**
19. Agent Worker failure recovered at the harness's boundaries: while waiting for the model,
    while waiting for a tool, and while taking a result in — *built (M2-B:
    `test_agent_worker_recovers_at_each_harness_boundary`; the pools test covers the tools Worker
    only)*.
20. Tool Worker failure with `uncertain` — *built (pools test: the tools Worker killed during a
    Sandbox run, replaced, the call settled `uncertain`)*.
21. State kept across an Engine restart — *built*.
22. Restore checks resource and package compatibility.
23. Duplicate requests do not repeat external effects wrongly.
24. Repeated answers to a resolved question.

**Backends** (§6.0)
29. One Model Worker runs two Model executors on different inference endpoints.
30. An Agent gets a new Model executor from a provider with a target and model; the Agent Worker
    has no inference access.
31. One Workspace Worker runs a filesystem and a remote-storage Workspace.
32. A Workspace and a Sandbox Worker share one storage; the Sandbox reaches only the attached
    scope.
33. A new MCP endpoint connected by an allowed provider request.
34. Two Auth executors with different trust domains; credentials not usable across them.
35. A credential reference for another issuer, resource or audience refused.
36. A disallowed backend, model, URL or resource choice refused by the provider.
37. After a Worker replacement the executor continues on the same resource and runtime identity.
38. An unreachable or unresolvable backend: no fallback to another.
39. An uncertain non-repeatable operation is not run again by another Worker.
40. A new backend and package need no Engine or Core change.
41. A new backend adapter in a package needs no change to any other executor's implementation, the
    Engine, or the generic provisioning contracts (provider, registry, initialization); deployment
    configuration and the package's dependencies may change.
42. Two Workers reaching one resource by different addresses serve the same executor; a Worker
    whose configuration reaches a different resource refuses it. Checked by the resource's own
    identity, not by equal service names or endpoints.

**Backends across packages** (Model is only the first reference; each package shows the items that
apply to its contract, against actual backend implementations, not only scripted fixtures)
43. Workspace: one Worker serves a filesystem and an S3-compatible Workspace; stable resource
    identity, persistent data and scoped access across Worker replacement.
44. Sandbox: local and container runtimes; runtime provisioning, stable runtime identity, scoped
    Workspace attachment, execution, recovery after Worker replacement, explicit disposal.
45. Workspace and Sandbox Workers share physical storage without sharing unrestricted authority; an
    unsupported storage/attachment pair is refused, the Agent's calls unchanged.
46. MCP: executors connected at run time over approved stdio profiles and Streamable HTTP;
    initialization, capability negotiation, tool discovery with schemas, invocation, structured
    results; authentication, lifecycle and recovery by the server's actual contract.
47. Auth: identity, policy and credential stores selected per trusted configuration (34–35).
48. Per applicable package: several targets in one Worker; authorized dynamic provisioning;
    backend and Worker deployed independently; no silent fallback; effect recovery by class.
49. Adding an adapter changes no Engine, Core or unrelated executor (41, per package).

**General Agent** (M2-C)
50. Native, third-party and MCP tools used by the Agent through descriptions and schemas, with no
    hardcoded server or operation names; a newly connected MCP server's real schemas are read and
    called.
51. Agent initialization (registry, scoped Workspace, discovery, Model) recovers after Worker
    replacement at every boundary; no inference before `InitReady`.
52. Skills discovered from the Workspace without hardcoded paths in the harness and without loading
    every skill into the prompt; skill scripts run only through authorized services.
53. Long conversations keep bounded working state and inference context; the full transcript and
    artifacts stay reachable through authorized Workspace operations; compaction survives Worker and
    Engine failures.
54. Restore leaves no unresolved artifact reference within the supported retention horizon; no
    artifact of one history overwritten by another.
55. Journal growth measured under long Agent workloads: bytes per commit, state size, replay time,
    storage amplification.
56. Construction checks on the Agent: graph conformance, view agreement, keyed grounding, event
    deferral, reordered replies, legal rest and ending, refinement to the base graph.

**Product integration**
25. The complete user gateway API.
26. The same app on desktop and server.
27. Runtime and packages installed without internet.
28. Integration with an independent inference process.

## 14. Notes from the check against formal SEL v0.1.1 and the code

1. **Forwarding preserves `A`.** SEL5.3 resolution forwards a miss to the parent with a budget.
   If a session registry forwards to the tenant registry, a session reaches services the Session
   Provider excluded. The session registry therefore has no upward forwarding end, or forwards
   only to a registry composed for that session's allowed set. Decide in M2-B; test in M2-E.
2. **Registry operations.** Member records, `leave` and member migration were built (SEL5.4–5.5);
   M2-B added the `members` query and `unregister` (SEL5.2) — reconfiguration needs `unregister`.
3. **Configurator recovery** does not rest on request keys alone: the provider today keeps no
   record of what it provisioned, so a repeated `prov` would spawn again. §8.2 defines the
   protocol: the configurator never re-sends a committed step; provider and registry keep keyed
   records of effectful requests; a repeat names an already-transferred end without transferring
   it. M2-B.
4. **MCP `invoke` is declared deduplicated today** (`programs.md`). That claim holds only for
   servers that honour the key; otherwise it is non-repeatable (`uncertain` after a failure).
   Fixed per executor by its target in the conformance pass (§6.8).
5. **Backends move into their packages.** Today `sel/src/entelia_std/adapters.py` holds identity,
   authorization, the file vault, local storage, host and bwrap execution, stdio MCP and the
   models. Each moves to `packages/<name>/…/backends/`; the shared library keeps the protocol,
   program base, Tool record, runtime and checkers. Where two packages need the same mechanism
   (the gateway checks assertions Auth issues), the shared library holds only the interface, or
   the call goes to the Auth executor. Workers then install only their own packages' dependencies
   (no `anthropic` on a Workspace Worker). Done for the adapters; selection still goes through
   `runtime.backend(kind, default)`, one per Worker with a silent default — replaced by targets in
   each package (§6.0; Model in MR, the rest in M2-D/E).
6. **Generic manifest fields** (`compatibility`, `configuration.schema`, artifacts) belong to the
   `entelia` SDK loader, not to SEL.
7. **Journal growth.** The journal records realized steps, but a Standard Program's state is one
   complete encoded value per `comp`, and each `infer` carries its context: an append-only
   transcript makes storage grow as O(n²) in turns. Four separate levels: the LLM context (tokens),
   the executor state (bounded, §6.3), the physical journal encoding (`entelia`: lossless payload
   deduplication first, compression, binary delta only when measured; the Engine never interprets
   program state; replay and restore identical — `entelia` `docs/plans/journal-storage.md`), and
   retention (checkpoints are not retention; any horizon must keep the restore contract and the
   external artifacts restored states refer to).
8. **Trust domains** (§10) are a deployment matter for the Engine (`entelia-app` profiles): one Engine per trust
   domain until the formal model says otherwise.
9. **No backend manager.** A runtime manager that runs and binds every backend, or a central
   backend registry, was considered and rejected (§6.0): it would make one component understand
   every backend's meaning. Deployment tools start infrastructure; executors select; Workers
   connect.
10. **Silent default backends are a recovery hazard.** A Worker missing its configuration uses the
    default in the code today; a replacement Worker could serve the same Workspace from another
    store with no error. Removed with `runtime.backend()`.
