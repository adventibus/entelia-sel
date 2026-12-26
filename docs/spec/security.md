# Security and external obligations of the Core and SEL programs

**Status:** Phase 0 draft of [`plans/milestone-2.md`](../plans/milestone-2.md), for maintainer
approval. How the production implementation meets each Worker and external hypothesis that the
SEL theorems assume (`sel.md` SEL21.6). **None of these is enforced by the Engine or proved in
Lean.** Each is an obligation of a named component, met by its code and configuration, and tested
where a test can observe it.

## 1. Who observes what

| Party | May observe | Through | Never |
|---|---|---|---|
| Management app / operator | the whole system: executors, channels, payloads, journal, rights | Admin API with the admin credential | — (authorized inspection is **not** a licence to disclose: payloads may hold conversations, files, personal or business data) |
| User (through an app) | only `Visible` items of its own session: its requests' statuses and results, prompts addressed to it | the gateway: External API data reads of its User executor, filtered by SEL21.4 | other users' sessions, other executors, journal, Admin API |
| Worker | the local view of the right it holds | Engine API with the worker credential | anything outside its view |
| Auth Service, credential vault | credentials and external grants | its adapters, outside the model | — |
| Gateway | the User executors it fronts (alias credentials), the `sessions` alias | External API (inputs, G1 data) | revoke, restore, journal, other executors, exposure |

Consequences: the Admin API is never a user-facing path; the gateway never holds the admin
credential; the management app keeps its admin-only, local-by-default deployment (Milestone 1.5,
A3).

## 2. Credentials ($H_{\mathrm{cred}}$, SEL9) — an implementation obligation

The Engine stores whatever Workers commit and whatever the External API inbox receives, and
cannot tell a secret from data. So the obligation lies with the programs and the gateway:

1. **Long-lived secrets** (passwords, IdP refresh tokens, API keys, external access tokens) never
   appear in committed data, in a message payload, or in an External API input. They live in the
   `CredentialVault` adapter or the Worker's own configuration (a model API key).
2. **User authentication happens at the gateway**: the user presents its credential to the gateway;
   the gateway verifies it with the IdP and mints an **ingress assertion**: a signed, short-lived
   (default 60 s) token naming the principal `(iss, sub)`, its claims, the session id and the audience
   (`session.<id>` or `sessions`). Only the assertion enters the inbox.
3. **The receiving program never commits the assertion**: `U` and the Session Provider verify it in
   Compute (`Auth`) and commit the verified principal and claims digest (VerifiedAuth). The inbox copy
   expires; an expired assertion authenticates nothing.
4. **Credentials for external resources** are references ι issued by the Auth Service (SEL9); only ι
   travels in messages and committed data. Resolving ι to a secret is done by the consuming adapter's
   Worker in the vault.
5. **Entelia credentials confer no external authority**, and a restore revokes no external grant
   (SEL9): revocation is the vault's and the IdP's.
6. **Tests:** after every acceptance scenario, a scan of the journal, payloads, inbox and outbox for
   the scenario's secrets (user passwords, vault secrets, model keys) finds none.

## 3. Authorization and principal binding

| Hypothesis | Met by | Tested by |
|---|---|---|
| VerifiedAuth (SEL2): commits conform to a relation using the actual `Auth`, `Allow` | `U` and Session Provider Workers evaluate the adapters in Compute, from the assertion in the input they take in | invalid, expired, wrong-audience and other-principal assertions are never committed |
| `BoundAuthorized` (SEL7.3) | `U` checks principal `= u₀` or a recorded delegation covering the request | another principal's valid assertion refused (S5-D) |
| $H_{\mathrm{auth}}$ (SEL9): Auth answers only from a conforming service through a legitimately obtained endpoint | consumers obtain the Auth Service through their environment registry; answers on other channels are ignored | an Auth-shaped reply on another channel changes nothing |
| `Allow` stability within a run | the `Policy` adapter is configuration read at Worker start | — (a policy change applies to later commits; nothing is revoked) |

## 4. External effects, uncertainty, restore

| Area | What the implementation does | What is **not** claimed |
|---|---|---|
| $H_{\mathcal F_T}$ effect classes | each Tool declares one class; a service with mixed operations takes the most demanding | correctness of the external function |
| $H_{\mathrm{NR}}$ | invocation only in the introducing activation (`programs.md` §5) | that an invocation under way when the right is lost did not happen |
| Deduplicated class | the call's `call_id` as idempotency key, passed to the external service | that the service honours it ($H_{\mathcal F_T}$) |
| Uncertain outcome | the Tool answers `uncertain` for an open intent; callers retry with a new key | exactly-once; that the earlier effect did or did not happen |
| Restore | journal semantics only; the gateway shows the retained state; a result observed before a restore may disappear | undo of any external effect, workspace content, issued credential or sandbox runtime (SEL11, SEL12) |
| External effects across a restore | every invocation of a class other than `read` is reserved first in a ledger outside the store (`programs.md` §5.1); none is repeated beyond its class; abandoned ones are reported; an `uncertain` one is settled by the user, on evidence | exactly-once; external rollback; unrestricted live restore; that a ledger and its head file both put back to one earlier moment are noticed |
| The ledger's contents | requests (without credentials or file contents) and results up to 64 KiB: restricted operational data, mode 0600, read only by the operator's command, removed with their row, never logged | encryption at rest |
| Worker failure | committed state survives; uncommitted computation is lost and recomputed | liveness: that a Worker comes back, a reply arrives, a question is answered |

## 5. Resources and isolation

| Hypothesis | Met by | Limit |
|---|---|---|
| $H_{\mathrm{scope}}$ (SEL11) | the Workspace Worker checks the scope recorded for the reading end before every storage operation and credential issue | — |
| $H_W$ / $H_W^{\mathrm{file}}$ | the `Storage` adapter: the local adapter is a directory with per-object writes, linearized by the filesystem | the local adapter is not shared storage; several services on one `w` rely on the filesystem |
| $H_K$ (SEL12) | the Sandbox Worker configures the runtime only with credentials read in attach replies | — |
| Each Agent its own Sandbox; none shared between sessions (SEL12 access path, SEL-21) | by default each Agent makes its Sandbox through its `provider:sandbox` binding (the session's managed Provider) and binds it once, through its handover end, to a Workspace end within the session principal's scope; the handover end stays with that Agent (`programs.md` §10). No end is told apart by its name, and no other Agent and no caller outside the session can reach the Sandbox; a definition that binds a `sandbox` role shares it knowingly, within one session | the Sandbox's lifetime ends with nothing yet (sessions are not closed in M2-A) |
| $H_S$ | the `bwrap` runtime (Linux): every namespace unshared (no network, no host processes), system directories read-only, only the attached copy and a private `/tmp`; **not** the `local` runtime, which runs commands as the Worker's user | the isolation is bubblewrap's (kernel namespaces), not a VM boundary; resource limits are the deployment's |
| $H_{\mathrm{pure}}$, $H_{\mathrm{svc}}$ (SEL14) | the standard Agent's Worker hosts only Engine calls; external interaction exists only in service programs' adapters | a developer's non-standard Agent is outside SEL-19 |
| $H_{\mathrm{ops}}$, $H_{\mathrm{MCP}}$ (SEL15) | described Tools invoke only declared operations; the MCP adapter maps calls one-to-one to `tools/call` | the MCP server's behaviour |
| Confinement (SEL-21) | a run check over the journal (`entelia_conformance.checks.capability_flow`) | not a runtime mechanism; no secrecy or physical isolation |

## 6. Transport

The gateway and Engine API are served over loopback by default. A remote deployment puts both
behind TLS (Milestone 1.5's remote rule); tokens and assertions never travel in URLs.
