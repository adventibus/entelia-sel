# Milestone 2 — production Core and SEL programs

**Formal baseline:** `entelia-formal` `v0.1.1` (`157f1ae`). **Precondition:** the integration gate
of [`milestone-1.md`](https://github.com/adventibus/entelia/blob/develop/docs/plans/milestone-1.md#after-milestone-1-the-integration-gate); this plan is its Phase 0.

**Continuation (approved 2026-12-11):** [`platform-design.md`](https://github.com/adventibus/entelia/blob/develop/docs/plans/platform-design.md): executor
packages, runtime configuration, system definitions and backends, with a revised roadmap from M2-A on.
The current roadmap and completion gate are [`sel-target.md`](sel-target.md) §12–§13 (revised
2026-12-11); [`milestone-2-status.md`](milestone-2-status.md) records what is committed.

**Goal.** The production Core and SEL programs as independent Worker program libraries
(`entelia-sel`), usable without the app, on local and remote systems, with production
initialization and bootstrap, and an integrated system realized end to end: a user authenticates,
gets a Session, asks an Agent to do work that uses a Model, a Workspace, a Sandbox, an MCP tool and
a question to the user, and observes the result — with recovery, restore and the negative cases.

**Premise.** The Engine is used as it is. SEL adds no Engine semantics (`sel.md` SEL0). A change to
the Engine is considered only for a contract shown unrealizable on it, with the evidence; the two
server additions G1 and G2 ([`user-api.md`](../spec/user-api.md) §2) are interface reads and an
access-control scope, not Engine changes.

**Out of scope.** Engine redesign; reopening Milestones 1 or 1.5; formal changes; user screens
(application milestone); packaging and the standalone distribution (application milestone, which
bundles this library unchanged); hosted LLM adapters; a container sandbox runtime; registry
migration (outside SEL); SEL-A.

## Phases

The phases below are the plan as approved at the gate. The package came out flatter than planned
(no `core`/`sel` subpackages; `base.Std` instead of separate `Env`/`Caller`/`Service`/`Requester`
classes); [`programs.md`](../spec/programs.md) §1 is the structure as built and §16 lists the
planned parts that were not implemented. Status per phase: [`milestone-2-status.md`](milestone-2-status.md).

Each phase ends with its focused tests green locally (CI is disabled until the maintainer
re-enables it), the contract checkers applied to every scenario's committed histories, and a short
demonstration on a real server. Each phase is one or a few pull requests into `develop`.

### Phase 0 — integration gate and implementation specifications

- **Deliverables:** [`integration-review.md`](../spec/integration-review.md),
  [`programs.md`](../spec/programs.md), [`security.md`](../spec/security.md),
  [`user-api.md`](../spec/user-api.md), this plan.
- **Acceptance:** maintainer approval of decisions D1–D10, G1, G2 and the open questions.

### Phase 1 — protocol, Core library, bootstrap

- **Deliverables:** `entelia-sel` skeleton; `protocol` (envelope, requests, references, keys);
  `base` (`Env`, `Caller`, `Service`, `Requester`); `core.Provider`, `core.Registry` (Core part),
  Root, `core.User`; `core.bootstrap.m0()`; `checks` for X1, R-1, R-3, V-2, H2.
- **Acceptance scenarios:** (1-a) `init` from `m0()`, the administrator creates a provider through
  Root and looks it up; (1-b) an ordinary provisioning with E3 delivery by inheritance and framing,
  the child accepts; (1-c) refused create/register through a non-admin end; (1-d) a restore before
  the acceptance gives the child pending again; checkers green on every history.
- **Formal contracts:** C3.4, C3.5, C4.1/P, C5.1/R, C6.1, C7, C11.1.

### Phase 2 — SEL communication, Tool foundations, standard environment, discovery

- **Deliverables:** keyed calls and replies everywhere (SEL3); `ToolRecord` with the three
  invocation rules (§6.2) and described Tools (SEL15); the standard registry protocols (admin ends,
  `grantAdmin`, descriptions and `list`, `resolve` with forwarding, member records, member migration);
  `ConfiguredProvider` with `InitLinked`; checkers T0–T3, SEL-14, D1, non-branching forwards.
- **Acceptance scenarios:** (2-a) a Tool call answered and repeated from the record; a conflict;
  (2-b) a non-repeatable Tool whose Worker is killed after the intent: the replacement answers
  `uncertain`, a new key succeeds, the external call happened once per introducing commit;
  (2-c) `resolve` upstream through two registries, two outstanding forwards answered in either
  order, budget 0, `Fwd = ⊥`, a local refusal not forwarded; (2-d) listing sound and complete;
  (2-e) `grantAdmin` through a non-admin end refused; (2-f) a member migrated with consent, an
  unread request read by the new registry, an offer outside `MigAllow` ignored.
- **Formal contracts:** SEL3–SEL6, SEL8, SEL15; theorems SEL-3, SEL-4, SEL-7, SEL-9, SEL-11–SEL-14.

### Phase 3 — User, Session, authorization, credential mediation

- **Deliverables:** adapters `Authenticator`, `Policy`, `CredentialVault` with local
  implementations; `SessionProvider`; `UserExecutor` (ingress record, routes, dispatch, outbox,
  delegations); `AuthService`; server additions G1 and G2; `gateway`; checkers I0–I4,
  `TableGranted`, `AdminInitial`, `Visible`.
- **Acceptance scenarios:** (3-a) a session created from an external `createSession`: the table has
  exactly the allowed names, `e⁻` stays with `R`, `e⁺` moves to `U`, the Session Provider keeps none;
  (3-b) a valid credential without `Allow(createSession)` creates nothing; (3-c) deferred dispatch,
  a retry while accepted, a retry after dispatch, a conflicting retry; (3-d) another principal's
  valid credential refused by `U`; (3-e) only `Visible` items reach a user through the gateway, and
  an unauthorized user sees nothing; (3-f) `acquireCredential` returns a reference, never the
  secret; a user without `Allow` gets none; (3-g) the secret scan of `security.md` §2 is clean.
- **Formal contracts:** SEL2, SEL7, SEL9, SEL21.4; SEL-1, SEL-2, SEL-15, SEL-16, SEL-17.

### Phase 4 — Workspace, Sandbox, external functionality

- **Deliverables:** `Workspace` with scopes, narrowing, attachment and the file interface (local
  `Storage`); `Sandbox` (local `Runtime`, documented as not isolating); Model service with
  `ScriptedModel`; MCP adapter (`McpClient` over stdio) with a test MCP server; `UserInteraction`;
  checkers W0–W3 and SEL-6.
- **Acceptance scenarios:** (4-a) narrowing `{/a rw}` → `{/a/b r}`, a read within scope, a write and
  a read outside refused, a narrowing beyond the parent's scope refused, an end without scope gets
  nothing; (4-b) attach issues a credential within scope; the Sandbox runs a command over the
  attached files; (4-c) an MCP tool listed from the server's `tools/list` and called with a
  credential reference resolved in the vault; a wrong-resource reference refused; (4-d) a question
  pending across activations, answered through the gateway by the right user, a wrong responder
  refused, a duplicate gets the recorded answer, a response for a request a restore dropped refused.
- **Formal contracts:** SEL10–SEL12, SEL15, SEL16; SEL-6, SEL-8, SEL-18, SEL-20.

### Phase 5 — Agent and integrated system realization

- **Deliverables:** `Agent` (A1–A3, pure, step-local) with the default harness;
  `sel.standard.configure`; an end-to-end system script (`scripts/` or `examples/`) that starts a
  server, Workers and the gateway from a deployment spec; checkers A1–A2, Pu1, SEL-21.
- **Acceptance scenario (5-a, end to end):** from `m0()` and a spec, the standard configuration is
  built; Alice authenticates at the gateway and gets a Session; she asks the Agent to "summarize
  `/notes/plan.md` and count its lines"; the Agent resolves the Model once and makes several keyed
  inferences, reads a Skill and the file through a narrowed Workspace end, runs `wc -l` in a Sandbox
  attached to that scope, calls an MCP tool with a credential reference, asks Alice a question and
  receives her answer; Alice observes the result through the gateway; Bob, with his own Session,
  observes nothing of Alice's and his Session holds no protected end (SEL-21 checked on the run).
- **(5-b) recovery:** the same scenario with every Worker killed at random points and restarted:
  the result arrives or a non-repeatable step is reported uncertain and retried under a new key;
  no committed result is duplicated; the checkers stay green.
- **(5-c) restore:** a restore to before the Agent's reply: the gateway shows the request
  dispatched again, not done; external effects are not undone (stated, and observed in the
  workspace).
- **Formal contracts:** SEL13, SEL14, SEL17 (optional patterns), SEL18, SEL19; SEL-5, SEL-10,
  SEL-19, SEL-21.

## Ordering decisions

- The Auth relations (adapters) come with the User executor in Phase 3, before the Agent, because
  ingress needs them; the Auth **Service** (credential mediation) is in Phase 3 too, since the MCP
  flow of Phase 4 uses it.
- The Tool base is in Phase 2 with the standard registry, because `resolve`, `list` and every later
  service share the keyed-call grounding it implements.
- User Interaction moves to Phase 4: its delegated responses need the User executor (Phase 3).

## Completion gate

All phases' acceptance scenarios pass locally; the Milestone 1 suites still pass unchanged; the
secret scan is clean; an independent review of what changed; the documents state every claim with
its hypotheses. Then a report to the maintainer. No version, tag or release without an explicit
request.
