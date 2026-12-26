# Production Core and SEL programs

**Status:** the implementation specification of the standard packages and `entelia-sel` as built (PR #47, packages: M2-A), for maintainer
approval. Formal baseline `entelia-formal` `v0.1.2` (`b43a0f2`): `core.md` C3–C7, C9, C11 and
`sel.md` SEL1–SEL19. Review and decisions D1–D10: [`integration-review.md`](integration-review.md).
Security obligations: [`security.md`](security.md). User-facing integration:
[`user-api.md`](user-api.md). What the Phase 0 design had and this implementation does not: §16.

Labels: **[F]** formal (cited, never restated as a new rule), **[I]** implementation choice.

## 1. Package architecture [I, D1; worker packages: entelia docs/spec/worker-package.md]

The programs are **worker packages** in `packages/<name>/`, each an independently built Python
distribution `entelia-<name>` with a manifest `src/entelia_<name>/entelia.yaml` and one entry point
per program type in the group `entelia.programs`, and, for every type whose initial states its
parameters describe exactly, an initialization descriptor `init/<type>.json` (written by
`scripts/descriptors.py`, verified against the code by `tests/test_descriptors.py`). They share one
library, `entelia-std` (`std/`), which depends only on the SDK distribution `entelia` (`StandardExecutor`, the
Worker runtime and its hooks, `codec`, the clients). Nothing
lists the programs: the SDK's loader (`entelia.packages`, sdk.md §9) finds what the environment's distributions
declare. A package imports no other package; it creates another package's type by name
(`ctx.spawn("std.registry", params)`), from that type's descriptor: the other package need only be
known by its metadata. `std.sessions` has no descriptor (its configuration is checked by an initial
predicate of its own), so it is created where `entelia-session` is installed. Manifests declare
`compatibility: {api, sdk}`, `interop: {sel: v1}` and, per type, `provides`/`requires`; a
definition's `requires` are diagnosed (`definitions.diagnose`), never enforced. Nothing
here knows a Worker identity, a physical placement or `entelia-app`. The SDK contains no SEL
concept; everything below is ordinary programs.

| Package | Types | Formal |
|---|---|---|
| `entelia/core` (`entelia_core`) | `std.registry` (the Generic Registry with the SEL5 protocols; Root is an instance), `std.provider` (`ConfiguredProvider`), `std.admin` (the administrator's User executor `u`), `std.configurator` (runs a system definition's plan) | C4.1, C5, C11.1, SEL5, SEL6, SEL8 |
| `entelia/session` (`entelia_session`) | `std.sessions` (Session Provider), `std.session` (the User executor `U`); the user-facing gateway ([`user-api.md`](user-api.md)), outside the model, never commits | SEL7, K4, SEL7.3, SEL21.4 |
| `entelia/agent` | `std.agent`: the pure Agent | SEL13, SEL14 |
| `entelia/model` | `std.model`; the demonstration model script | SEL16 |
| `entelia/workspace` | `std.workspace` | SEL11 |
| `entelia/sandbox` | `std.sandbox` (one per Agent by default, never shared between sessions, §10) | SEL12 |
| `entelia/mcp` | `std.mcp` | SEL15 |
| `entelia/auth` | `std.auth` | SEL9 |
| `entelia/interaction` | `std.ui` | SEL10 |

| `entelia-std` module (shared by every standard executor) | Content | Formal |
|---|---|---|
| `entelia_std.protocol` | the message envelope, replies, keys, endpoint references, environment values | C3.4, C3.5, C6.1, SEL3 |
| `entelia_std.keyed` | `Service`: keyed calls and their answers, the room kept for them, releases, returned channels (§17); a type's initialization descriptor | C6.1, SEL3, SEL4 T0′, SEL6 |
| `entelia_std.inputs` | an exposed program's external input: JSON with an `op` | K4 |
| `entelia_std.record`, `entelia_std.effects` | the Tool record; the effect ledger (§5.1) | SEL4, H_NR |
| `entelia_std.tool` | `ToolService`: the Tool record and effect classes | SEL4 T0–T3 |
| `entelia_std.authz` | external authorization: identity (`Auth(k)`) and policy (`Allow`, deny by default) backend interfaces, local implementations | SEL2 |
| `entelia_std.credentials` | credential mediation: the credential store interface (issue ι, resolve at the using service), the local vault | SEL9, H_cred |
| `entelia_std.scope` | the scope order (`norm`, `within`) | SEL11 |
| `entelia_std.runtime` | `StdWorker`, `serve`: the Worker-side obligations (§1.1); `backend(kind, default)`, the Worker's backend binding (§1.3) | H_NR, K4 |
| `entelia_core.bootstrap` | `m0()` (`{u, Root}`), `bootstrap(plan)` (the operator's calls that start the configurator), `state_of` | C7, SEL18 |
| `entelia_core.definitions` | system definitions (YAML) compiled into the configurator's plan | SEL18 |
| `entelia_core.policy` | providers' initialization policies: templates, end tokens, override schemas | SEL6 |
| `entelia_conformance.checks` (package `entelia-sel-conformance`: verification tooling, not run by executors) | contract checkers over committed histories (§15) | SEL20–SEL22 |

**Independence.** Every program is an ordinary Standard Program (C9): any of them can be replaced
by one written in any language that speaks §2. Interoperability rests on §2 only.

### 1.1 Hosting [I]

`entelia_std.serve(engine, token, programs, cfg)` returns a `StdWorker`, an SDK `Worker` whose
lifecycle hooks (`sdk.md` §6.1) carry the two Worker-side obligations:

- **the current right** (H_NR): programs read the right's identity from the SDK's activation
  context (`runtime.current_right()`), and no invocation starts once the activation is known to have
  ended (`runtime.activation_live()`);
- **exposure of run-time executors** (G2): in `on_activation`, a program whose state names an alias
  (`alias_of`) is bound to it with the exposure credential under the executor's current right; a
  failure is the activation's failure (the right is released with the failure hint).

Configuration (`cfg`: policy, adapters, secrets files) is per Worker. Which Worker hosts which type
is deployment configuration; nothing in the programs depends on it.

### 1.2 Program parts [I]

A standard program is an SDK `StandardExecutor` (`sdk.md` §4) whose state extends `keyed.ServiceState`: `format`,
the version of the type's state, which every state says (code that does not read it refuses the system,
[`../operations/formats.md`](../operations/formats.md)); `next_key` and `calls`, its own outstanding calls
(key → `{to, req, purpose, about}`); `answers`, those decided and not sent yet; `links`, what each caller has
released and which channels came back; `strays`, the invalid messages read. Its base `keyed.Service` reads
calls, answers and releases and asks the program:

- `asked(ctx, job)`: a request there is room for; the program takes it into its state, or refuses it
  (`answer_later`; $\operatorname{Acc}$);
- `answered(ctx, key, call, out)`: the answer to a call of its own.

The program's state functions do the work and send. Exposed programs take external inputs and make no empty
commit (K4). A child's initial state may name the child's own ends (`InitLinked`). §17 has the constructions.

A program written without these parts is equally standard if its committed histories meet the
contracts; `entelia_conformance.checks` checks them on any history.

### 1.3 Backends [I]

**The contract** (`entelia` worker-package.md §6.1; sel-target.md §6.0): an executor **selects** its
backend — by its initial state (its *target*: driver, a named service or a direct endpoint, and the
resource identity), by an authorized provisioning definition, or per request where its contract
allows it, the choice then being in the Tool record. The Worker running it **connects**, with its
package's adapter and its runtime configuration (named services, adapters, secret resolution).
Configuration never replaces a selected backend; a Worker that cannot resolve a target gives up the
activation without answering or recording an intent (no fallback); a target that reaches a
different resource than the one in committed state is refused, checked by the resource's own
identity. States name resources and references, never host paths, commands or secrets. Recovery
after a call may have started follows the Tool's effect class (§5).

**Model follows the contract** (`entelia_model.targets`): `ModelState.target` (`{driver, service}`,
`{driver, endpoint}` or `{driver}`), `model`, `options`; the Worker's `model_drivers` (adapters
beyond the package's `scripted`, `anthropic`, `openai-compatible`), `model_services` (`{endpoint,
secret?, ambient?}`, the secret a name in `resource_secrets_file`; `ambient: true` alone lets an
adapter use its SDK's own credential) and `model_endpoints` (allowed URLs for direct endpoints:
scheme, host and port exact, path by whole segments). A target has exactly one form. A response the
adapter cannot map to the contract is answered `backend_error`, never repaired. An unresolvable target raises `Unresolvable`: no answer, no record, the
activation released and logged. The Agent selects its Model by `model_source` (§12).

**The Workspace (2026-12-14)** selects its storage the same way: the executor's state names
`driver` (`filesystem`, `s3`, or one of the Worker's `storage_drivers`) and `resource`, the
storage's identity, the same for every Worker that serves it. The Worker's configuration binds the
pair (`storage: {resource: directory}`, `s3: {resource: {endpoint, bucket, root, …}}`). One Worker
serves executors of several drivers and resources at once, and a replacement Worker with the same
bindings continues. An unbound pair raises `Unresolvable` (`entelia_workspace.targets`): no
answer, no fallback. A backend failure is answered `refused(unavailable)`; every Workspace
operation is idempotent. The attach credential carries `{driver, resource, prefix, mode}`, and the
Sandbox materializes it from its own Worker's bindings (`entelia_sandbox.attachment`; packages do not
import each other). An attachment it cannot materialize is refused `not_attachable` **before
anything runs**.

**Not yet** (the Sandbox runtime, MCP and Auth; production.md C3–C5): each Worker binds one
implementation per kind (`runtime.backend(kind, default)`, `backends: {kind: "module:Class"}`),
with a default in the code when its configuration names none. That is the silent fallback the
contract forbids. The Sandbox still gets a per-run scratch copy, with no persistent runtime and no
write-back (C3 lifecycle, open).

| Package | Interface (`kind`) | Local implementation | Resources in the Worker's configuration |
|---|---|---|---|
| `entelia/workspace` | `StorageBackend`, selected by the executor's `driver` and `resource` (above): read, write (`exclusive`: create once), list, stat, delete, each within a scope prefix, refusing a physical target outside it; and what files in parts (§10.1) are built on: `read_version`, `place`, `tree`, `remove` | `LocalStorage` (`filesystem`), `S3Storage` (`s3`, extra `[s3]`) | `storage`, `s3`, `storage_drivers` |
| `entelia/sandbox` | `SandboxBackend` (`sandbox`): run over an attachment `{driver, resource, prefix, mode}` | `LocalRuntime` (no isolation), `BwrapRuntime` (H_S), `ContainerRuntime` (docker: no network, read-only root, no capabilities, unprivileged user) | `storage`, `s3` (the same bindings), `sandbox_image`, `sandbox_container_cli`, `sandbox_copy_max_bytes` |
| `entelia/mcp` | `McpClient` (`mcp`): one session, initialize first | `StdioClient` (minimal environment) | `mcp_servers: {name: {command, env}}` |
| `entelia/model` | `ModelBackend`: the inference contract (`entelia_model.protocol`), selected by the executor's `target` (above) | `ScriptedBackend` (scripts from `model_scripts`), `ClaudeBackend`, `ChatCompletions` (OpenAI-compatible) | `model_drivers`, `model_services`, `model_endpoints` |
| `entelia-std` | `IdentityBackend` (`identity`), `PolicyBackend` (`policy`), `CredentialBackend` (`credentials`) | `LocalIdentity`, `LocalPolicy`, `LocalVault` | `assertion_key_file`, `policy`, `vault_dir`, `resource_secrets_file` |

The Model knows nothing of the Agent: the Agent's harness (`entelia_agent.harness`) owns the
system text, the `use` tool and the meaning of a call; the Model converts a neutral request and
result. Test scenarios and fault injection (`tests/fixtures`) are bound the same way.

## 2. Protocol and encoding [I, D2, D3]

Program data and messages are deterministic CBOR (`architecture.md` §3.7). Every message is a map
with a text field `"p"`. An endpoint reference is `Endpoint.to_json()` (`{"chan": name, "sign":
"+"|"-"}`, the actual, canonical name); naming an endpoint transfers nothing (C3.3), so a message
naming an endpoint it hands over is written in the commit that transfers it.

### 2.1 Envelope

| Message | Meaning | Formal |
|---|---|---|
| `{"p":"call","key":κ,"req":q}` | a request `q` with the caller's key κ | SEL3 `call(κ,q)`; C3.1 |
| `{"p":"reply","key":κ,"req":q,"out":o}` | the answer to the call with key κ, echoing its request; `o` is `{"ok": r}`, `{"refused": why}` or `{"uncertain": null}` | SEL3; C3.4 X1 |
| `{"p":"env","ep":d}` | environment delivery on a handover end | C6.1 E3 |
| `{"p":"member"}`, `{"p":"leave"}` | member notice / leave notice through the environment end | SEL5.4 |
| `{"p":"give","ep":e,"as":role}` | a notice naming an endpoint transferred in the same commit | C3.3 |
| `{"p":"offer"/"consent"/"moved","mu":μ,"ep":ē}` | member migration between registries | SEL5.5 |
| `{"p":"prompt","question":q,"responders"?,"observers"?,"kind","about"?,"conversation"?}` | a question on its identity channel ι (`kind`: `question`, `approve {tool, input, cut?}`, `plan {plan: [{tool, reason}]}`, `authorize {service, url}`) | SEL10 |
| `{"p":"respond","iota":ι,"request":κ,"answer":a,"principal":u}` | a response on ι, naming ι and the request in its sender's ingress record | SEL10 |
| `{"p":"resolved","iota":ι,"request":κ,"answer":a,"by":u}` | ι's resolution, told on ι to the responder `κ` came from | SEL10, SEL7.3 |
| `{"p":"not_admitted","iota":ι,"request":κ,"why":w}` | a response refused: nothing changed, nothing revealed | SEL10 |
| `{"p":"withdraw","key":κ}` | the asker no longer waits for its call κ; no reply. A question withdrawn is `uncertain` | SEL-03 R4 |
| `{"p":"stop"}` | the writer asks the reader to end itself (a registry, a session's provider, a User Interaction, an Agent's children) | C3.5 X2 |
| `{"p":"release","below":b}` | the caller will never send a key below `b` on this end: the service may forget its answers below `b` | SEL3, SEL4 T0′ |

`q` is a map with a text field `"op"`. Refusals and `uncertain` are not ok-replies and carry no
claim. An ok-result that names an endpoint transfers it to the caller in the replying commit.

**A caller's duties.** A service keeps every answer until it may forget it, so a client that is not written
with `entelia_std` must do what `keyed` does: send `release {below}` once its answers below `below` are read (it
does at 8 keys or 4 KiB), and give an end back (`transfer(e, e)`) when it is done with the service. The answers
of a caller that does neither stay in the service's state, which all its callers share; when it is full, the
service reads no new call from anyone until room is made. Neither removes an unsettled effect (§5).

### 2.2 Keys, retries and conflicts

- **Key uniqueness (SEL3).** Keys are integers from `ctr` in the caller's committed data; a restore
  rolls the counter back with the writes it numbered.
- **External keys** come from the client through the gateway (`[A-Za-z0-9._:-]{1,128}`), scoped to
  one User executor (SEL7.3 I2).
- **Retry** with the same key and request: a Tool repeats its recorded result (T1) or, for an open
  intent under another right, answers `uncertain` (T3); the User executor exposes the recorded
  status and dispatches nothing (I2). The same key with another request: `refused: conflict` at a
  Tool; recorded as a conflict and nothing else at `U`.
- **After `uncertain`** a caller that still wants the effect retries under a **new** key.

### 2.3 Requests

| Program | `op` | Arguments | ok-result | Formal |
|---|---|---|---|---|
| Registry | `lookup` | `name` | `{"ep": g}` (by `dup`, R-5) | C5.2(3) |
| | `resolve` | `name, budget` | `{"ep": g}` | SEL5.3 |
| | `list` | `filter` (equalities on the description) | `{"entries": [[n, δ or null]…]}` | SEL8 D1 |
| | `register` (admin) | `name, ep, desc?, mode?` | `{}` | C5.1, SEL5.2 |
| | `create` (admin) | `name, type, init, desc?, move?, mig?` (`"$self"`, `"$grant:<n>"` in `init`) | `{}` | C5.1 E1, C11.1 |
| | `grantAdmin` (admin) | — | `{"ep": e}` | SEL5.2, SEL-14 |
| | `unregister` (admin) | `name` | `{}` | SEL5.2 |
| | `members` (admin) | — | `{"members": [ē…]}` | SEL5.2, SEL5.4 |
| | `migrateOut` (admin) | `ep, to` | `{}` | SEL5.5 |
| Configured provider | `prov` | `type, def` (only the policy's override fields; no end) | `{"ep": g}` (the handover) | C4.1, SEL6 |
| | `withdraw`, `allow` (admin) | `types, version` (applied only as the next version) | `{"version", "withdrawn"}` | proposals/package-switch.md C3 |
| | `policy` (admin) | — | `{"version", "withdrawn", "subs"}` (the versions the providers below acknowledged) | — |
| Configurator | `run` (once) | `plan, ep` (Root's admin end, transferred with the call) | `{"phase": "done"\|"failed", "failed", "steps": {id: status}, "ep", "left"}` once ended; `ep` and `left` are transferred back | SEL18 |
| | `status` | — | `{"phase", "steps", "failed"}` | — |
| | `lock`, `namespace`; `upgrade`, `uninstall`, `withdraw`, `allow`, `prepare`, `advance`, `abandon`, `acknowledged` | the package lock and its switches ([`../operations/formats.md`](../operations/formats.md), proposals/package-switch.md) | the lock, or the change made | — |
| Model | `infer` | `system` (text), `messages` (`{role: user, text}`, `{role: assistant, text?, calls}`, `{role: tool, id, content}`), `tools` (`{name, description, input_schema}`) | `{"text", "calls": [{id, name, input}…], "stop"}`, `stop` one of `end`, `tool`, `refusal`, `max_tokens` | SEL16 |
| Workspace | `read`, `list`, `stat`, `write` (with `exclusive: true`: created once, the same text again ok, other text `refused(exists)`), `delete`; `write_part`, `write_end`, `write_status`, `write_cancel` (§10.1); `narrow`, `derive`; `attach` | `path`, `text` / `prefix, mode` / — | `{"text", "version"}`, `{"names"}`, `{"kind", "size"?, "version"?}`, `{}`, `{"deleted"}` / `{"ep": ē}` / `{"resource", "prefix", "mode"}` (the credential) | SEL11, SEL12 |
| Sandbox | `run` (non-repeatable) | `argv, dir?` (a path within the scope the Sandbox is bound to) | `{"exit", "stdout", "stderr"}` | SEL12 |
| | `start` (non-repeatable), `poll`, `cancel` | `argv, dir?` / `run` / `run` | `{"run", "runtime"}` / `{"status": running\|exited\|cancelled\|lost\|unknown, …, "runtime"}` (ended: `exit, stdout, stderr`, written back) / `{"cancelled"}` | SEL12 |
| | `status` (local), `dispose` (by its provisioner: the Agent that made it) | — | `{"driver", "runtime", "running"}` / `{"disposed"}` | — |
| Sandbox | `bind` (once, by its provisioner) | `ws` (a Workspace end transferred with the call) | `{}` | SEL12 |
| MCP | `list`; `invoke` (the server's configured class) | — / `operation, input, cred?` | `{"tools"}` / `{"content"}` | SEL15 |
| Auth | `session` (admin end), `derive`; `acquireCredential` | `principal` / `resources?` (a subset of the scope's) / `resource` | `{"ep": ē}` / `{"cred": ι}` | SEL9 |
| User Interaction | `ask` | `question` | `{"answer": a, "by": u}` | SEL10 |
| Every Tool | `check_effect`, `record_resolution` (§5.1) | `call_id, disposition, evidence` / `call_id, resolution` | `{"allowed": true, "basis", "at", "result"?}` or `{"allowed": false, "why", …}` / `{"recorded": resolution_id}` | external-effects.md X4 |
| | `resolver` (§5.1) | `calls, rights` (`check`, `settle`) | `{"ep": ē}` | — |
| Agent | `task` | `text`, or `input` (a JSON object) as `U` forwards it; from a parent Agent also `tools, descs, allow` | `{"text": answer, "uncertain"?, "resolvers"?, "more"?}` | SEL13 A2 |
| | `message`; `refresh`, `stop`, `close`; `resolve`, `unresolved` | `text` / — / `call_id, …` / — | [`agent.md`](agent.md) §5.2, §5.6a | SEL13 |
| Session Provider (external input) | `createSession` | `assertion, session` | — (external) | SEL7.2 |
| User executor (external input) | `task`, `open`, `message`, `stop`, `close`, `refresh`, `resolve`, `respond`, `delegate`, `file`, `end`; `reserve`, `release`, `lane_close` | `key, assertion, lane, seq, …`; `task` and `message` carry `text`, `input` (a JSON object) or both, forwarded unchanged to the target ([`user-api.md`](user-api.md)) | recorded in `U`'s data | SEL7.3 |

Descriptions δ are maps chosen by the registrant (`kind`, `text`, …); `list` filters by equality on
their fields.

## 3. Core [F: C4–C7, C11]

### 3.1 Registry, Root

- **State:** `D` (`[name, end, mode]`, distinct names), `admins` (`Mgmt`), `desc` (`Δ`),
  `members` (`M`), `mig` (`MigAllow`), migration `offers`/`consents`, `retired` (ends of
  unregistered names, still owned), `record` (keyed record), RegistryRef.
- **Allow** at intake: `lookup`, `resolve`, `list` through any end; `register`, `unregister`,
  `create`, `grantAdmin`, `members`, `migrateOut` only through an end in `admins`; effect
  conditions at the transition.
- **Keyed record** (sel-target.md §8.2 (4)): `create`, `register`, `unregister`, `grantAdmin` are
  recorded by `(end, key)` with their answers; a repeat of the same request gets the recorded
  answer with no second effect (no end transferred again), another request under the key is
  refused `conflict`. The record is not `D`, `Δ`, `Mgmt` or `M`: SEL5.2's effect obligation is
  unaffected.
- **`unregister(n)`** removes `D(n)` and `Δ(n)`; the end stays owned (`retired`). **`members`**
  answers the `M` of the commit's view, so it waits for a commit that changes no member
  (`members_committed`). **`create`** refuses to `move` a member end (only a migration moves one).
- **Lookup** is a `dup` across `D(n)` and the `xfer` of the new end over the request's end, with the
  reply in the same commit (R-5). A registry knows nothing of the services it lists: scoped access is
  made by the service and passed on by its holder (SEL11, SEL18 item 9), never through a lookup.
- **Root** is a `Registry` whose only admin end is `e₀⁻`; RegistryRef Self.
- **R-2.** The registry never returns, closes or transfers a designated endpoint.

### 3.2 Environments (C6.1)

A program with an environment (`std.agent`) accepts `env(d)` on its handover end when its RegistryRef is `Pending(h)`
and records `Endpoint(d)`. It writes its `member` notice in a later commit, whose view has that environment
(`MemberNotices`). It does nothing else until then.

### 3.3 Administrator `u` and bootstrap (C7, C11.1)

- **`u`** (`AdminUser`, exposed as `admin`): external inputs `{"op":"call","key","to","req"}` make
  a keyed call on a named end (Root's `e₀⁺` first; ends returned in ok-replies are kept by key);
  `{"op":"deliver","to","registry"}` gives a provisioned child its registry by inheritance (E3).
  Replies are recorded in `results` under the administrator's key (observed with G1).
- **`M0`** (`standard.m0()`): executors `u`, Root; channel `e₀` with `e₀⁺` at `u`, `e₀⁻` at Root;
  exposure `{"admin": u}`. Everything else is built by the configurator (§13).

## 4. Standard registry protocols [F: SEL5, SEL8]

- **In the commit that reads it.** SEL5.2 and SEL5.3 tie a grant, a forward and an upstream answer
  passed on to the read of their request. One transition (`relay`, first in order) serves all that a
  commit read of them.
- **Admin ends** (SEL5.2): `grantAdmin` dups across the request's end and records the registry's
  new end in `admins`.
- **Descriptions and listing** (SEL8): `list` replies with every `(n, Δ(n))` of the committed table
  matching the filter — sound and complete. Listing grants nothing.
- **Resolution** (SEL5.3): local first; otherwise, with `budget > 0` and an owned `Endpoint(d)`
  environment, one forward `resolve(n, budget−1)` through `d`, matched by key; the upstream end is
  passed down by `xfer`. `Fwd = ⊥` is `budget = 0`. A name registered while its forward is out is
  answered from the table if the upstream has none.
- **Member records** (SEL5.4): added on reading `member` through `d̄`, or by Attach; removed on
  `leave`, on Detach, or when the registry no longer owns `d̄`. A registry that stops gives an end
  back only in a commit whose view has no member.
- **Member migration** (SEL5.5): `migrateOut(ep, to)` → `offer(μ, ē)` (μ allocated in that commit)
  → `consent` by the target under `mig` → Detach + Transfer (accepted requests and forwards
  answered, every record of `ē` removed, `moved`) → Attach. Offers through ends outside `mig` are
  ignored. Registries write no member notices, so no registry is migrated.

## 5. Tool [F: SEL4, SEL15]

`record` entries `{via, key, req, st, out, x, n, call_id}` (`x`, `n`: the intent's commit; `call_id`: §5.1) with `st ∈ {intent, done, uncertain}` (T0). A `done`
entry goes when its caller releases the key, or with its end's closed channel (`ReturnedEnds`: the
end's results and bound go in the commit that closes it; T0″): in both cases only once nothing queued
still tells its result (`Announced`). An `intent` or `uncertain` entry does not go by a release or a
closed channel, and a channel with an open intent is not closed before its outcome. Only a resolution
(`record_resolution`, §5.1) settles an `uncertain` entry: it becomes `done`, answered with the resolution
from then on, and goes like any other `done` entry; its ledger row stays. Replies only from the record
(T1). **One effect class per Tool** (SEL4 `Tool.effectClass`):
`EFFECT`, the most demanding of its operations', and every invocation runs under it. `OPS` names each
operation `invoke` (an invocation of `F_T`) or `local` (a change of the service's own state that
invokes nothing — narrowing, binding, asking a person — served by the subclass). Classes [I, D8]:

| Tool | `EFFECT` | `local` ops |
|---|---|---|
| Model | per executor: `read` unless its target's driver promises less, then the strictest it has had (the type itself is declared `nonrepeatable`, the most any driver may need) | — |
| acme echo | read | — |
| Workspace | idempotent (writes, deletes, parts; `READS` below) | `narrow`, `derive` |
| Auth | idempotent | `session`, `derive` |
| MCP | `configured`: the executor's `effect` (initialization parameter, default `nonrepeatable`; the definition's `mcp_effect`); `list` takes the same class | — |
| Sandbox | nonrepeatable | `bind`, `status` |
| User Interaction | nonrepeatable (vacuous: it invokes nothing) | `ask` |

**Reads of a Tool whose class is another one (`READS`).** Formal gives a Tool one class: "A Tool has one
effect class … A service whose operations differ in class takes the most demanding one … This costs commits, not
a guarantee; per-request classes are not required" (SEL4). So the Workspace stays `idempotent`, for every
operation. `READS` names those of its operations that change nothing outside: `read`, `list`, `stat`,
`write_status`. They are invoked, recorded and answered exactly as the class says. Only the effect ledger
(§5.1) leaves them out. The ledger is not in SEL4: it is how this implementation keeps the hypotheses
$H_{\mathcal F_T}$ and $H_{\mathrm{NR}}$ for effects across a restore. An invocation with no external
effect meets "repeating an invocation gives the same effect as once" without it.
**For package authors:** an external effect gets the record, the ledger and $H_{\mathrm{NR}}$ only through a
Tool (`ToolService`, or a service that keeps the same protocol). An executor that reaches the outside world by
itself, in a state function, gets none of them: the SDK repeats a step after a lost commit, so its effect may
happen twice or be lost to a restore, and nothing records which. `READS` is refused, when the
class is made, for a Tool that is or can be configured `nonrepeatable`: there T2 asks an intent before every
result. So the Sandbox's `poll` and an MCP server's `list` keep their Tool's class; Auth's
`acquireCredential` mints something and is no read.

- **read / idempotent:** invoked in the commit that reads the call; `done` and the reply in that
  commit.
- **deduplicated:** as idempotent, with the call's `call_id` (below) as its idempotency key; MCP
  `tools/call` carries it in `_meta.idempotencyKey`. A call reserved before is sent again only within
  the service's declared `dedup_ttl_ms`; past it, or with none declared, it is recorded as an intent
  and answered `uncertain`.
- **non-repeatable** ($H_{\mathrm{NR}}$): one commit records `intent` with the right `x` it runs under;
  after it, the same activation reserves the call in the effect ledger (§5.1), invokes it at most once,
  and its next commit records `done`. The order is in the code of one function (`ToolService`), so the
  invocation is after the commit and never inside a transition that may run again. An invocation that
  raised is `uncertain`. No invocation starts once the activation is known to have ended
  (`runtime.activation_live`). An activation that finds an open intent it did not make answers it
  `uncertain`, tells the ledger so, and never invokes it. **Not enforced:** the check before the call narrows, but does not
  close, the window between the Engine revoking `x` and the Worker starting the call; H_NR item 3 is
  a trusted Worker assumption with that race (sel-target.md §12, conformance statuses).
- A Tool that declares no class is `nonrepeatable`.
- **local operations:** of a non-repeatable Tool they enter as intents too, and complete in a later
  commit (T2: one class per Tool). Scope and Auth's bind make a new end across the caller's (`dup`),
  record its scope or principal before any message can arrive on it, and reply with it, in one commit; `ask` is
  User Interaction (§9).

### 5.1 The effect ledger [I: part of $H_{\mathrm{NR}}$ and $H_{\mathcal F_T}$]

[`proposals/external-effects.md`](proposals/external-effects.md), revision 2 with its §6. A restore
takes back a Tool's record, never what the Tool did outside. So every invocation of a class other than `read` is first
**reserved** in a SQLite file outside the Engine's store (`entelia_std.effects`), one per Tool pool, on one
host. Exactly-once execution and external rollback are not claimed.

- **Identity.** `call_id = sha256(JCS({v, ns, tool, end, key, op, target, req}))`: the system's
  namespace (made at bootstrap, committed in the Configurator), the executor, the caller's end and
  key, the Tool's `target(state, call)` and the request. A credential reference is not part of `req`
  (`identified`): a call sent again with a renewed one is the same call. An `uncertain` answer is
  `{"uncertain": {"call_id": …}}`.
- **By value.** `call_id` and the request's digest are taken over the request with each number in the one
  form of its value (§19): `0.5`, `0.50` and `5e-1` are one request, so writing a number otherwise is no
  way around "not repeated". The row keeps the request as it was written.
- **A number written otherwise, under the same end and key,** is a conflict, not the same call, and
  nothing is invoked. A caller sends again exactly what it recorded (§2.2), and the Tool's record names one
  request (T1), so the Tool answers `refused("conflict")`. If a restore took that record away, the ledger
  still has the call: a `nonrepeatable` one is `uncertain`; a `deduplicated` or `idempotent` one may be sent
  again under the same `call_id`, as any repetition of it.
- **Reservation.** One durable write transaction checks the fence and inserts; the invocation starts only
  after it. A `nonrepeatable` call has at most one attempt, ever. A restored state that comes to a
  call already reserved answers it `uncertain`.
- **Fail closed.** With no ledger configured, or one that is missing, foreign, damaged, of another format, older than what the
  Tool committed (`ledger_id`, `ledger_seq`) or not ending where its head file `<ledger>.head` says, nothing is
  invoked or answered and an intent stays open. The Worker's health report says `ledger_unavailable`,
  `ledger_incomplete` or `fenced`. No ledger is ever made or repaired by a Worker.
- **What a Tool declares** (a value, or a method of its state; none is assumed):

| | Meaning | Workspace | Auth | Sandbox | MCP |
|---|---|---|---|---|---|
| `target` | what the call acts on; never a secret | driver, resource, scope prefix | domain, principal | driver, runtime id | server, URL without user and query, account |
| `client_wait_ms` | how long the Worker waits; evidence of nothing | — | — | `sandbox_timeout_s` | `mcp_timeout_s` |
| `effect_deadline_ms` | after it the **backend** guarantees the call cannot complete | — | — | — | `mcp_servers.<s>.effect_deadline_ms`, if the operator states it |
| `dedup_ttl_ms` | how long the **backend** recognizes a key | — | — | — | `mcp_servers.<s>.dedup_ttl_ms`, if stated |
| `reconcile` | an authoritative check by the service | — | — | — | — (MCP has none) |
| `gone` | whether every local process of the call is proven ended, and nothing it changed is still to be written outside | — | — | `bwrap`: yes; `container`: only once it is stopped; `process`: never | — |
| `retain_results` | bodies kept in the ledger (64 KiB), else digests | no | no | yes | yes |

  A Model executor's class is its own (above): `read` for a target whose driver promises it, and nothing is
  recorded then.
- **A lost command's files.** A Sandbox runtime keeps its own copy of the Workspace, and each command's changes are
  written back after it. What a killed command changed stays in the copy, and the next command's write-back takes it
  along. So while the copy differs from what was last agreed with the storage, whatever made it differ,
  `not_happened` is refused `may_still_complete`. After another command the changes are in the Workspace, where the
  user sees that it happened. A file in conflict (changed on both sides) keeps the copy different.
- **Two operations more,** for the end that made a call: `check_effect {call_id, disposition, evidence}`
  says whether a resolution is allowed, `record_resolution {call_id, resolution}` records the Agent's
  committed one, once per `resolution_id`. Neither invokes anything. T2 holds for them too: at a
  `nonrepeatable` Tool they go through an intent, like its `local` operations.
- **`resolver {calls, rights}`** (2026-12-18), for the end that made the calls: a new end through which its holder may
  only `check` and/or `settle` the calls named, all of them `uncertain` and its own. The new channel, what it may do
  and the answer that gives it are one commit. Its holder may ask for another with no more than it has: a sub-delegation
  never widens, and the same one asked for twice is refused `already_given`. At most 256 are live; one whose calls are
  all settled goes back to its holder, who closes it. It is how an Agent that ends leaves its unknown effects to someone
  who can settle them ([`agent.md`](agent.md) §5.6a). It reaches no other operation of the Tool.
- **With the record's releases (T0′, T0″).** A `done` entry goes with its released key or its closed channel; its row
  stays, so a restored state that comes to the call again does not make it. An `uncertain` entry stays until it is
  resolved; then it is `done` and goes like one.
  While the ledger cannot be used an intent stays open, so its channel is not closed and nothing is
  released unanswered.
- **Cost.** Several synced writes for each recorded invocation. Polls of the Sandbox take their Tool's one
  class, so they are recorded too. `READS` (§5) are not.
- **Reading goes on without the ledger.** While it cannot be used, or is fenced, a `READS` call is served, also
  before older calls of the same executor that wait for the ledger. With a usable ledger the order is the
  order of the calls.

**Settings.** The first two must be in the configuration of every Worker that hosts a Tool of a class other than `read`:

| Key | Meaning |
|---|---|
| `effect_ledger` | the ledger file's absolute path: the same file for every Worker of the pool, on a local file system |
| `system_namespace` | the system's namespace, as given to `bootstrap(plan, lock, namespace)` |
| `health_dir` | optional: each Worker writes `<worker>.json` there (a `/` of its name as `_`), `{worker, ok, effects, state_format, package_lock}`, each absent, `null`, or what is wrong ([`../operations/formats.md`](../operations/formats.md)) |

The gateway takes the same first two, optionally: with them it can tell a user the effects a
restore abandoned. The operator's side is [`../operations/restore.md`](../operations/restore.md).

## 6. Configured provisioning [F: SEL6]

`ConfiguredProvider(grants, policies)`: `prov(τ, def)` is accepted iff `τ` has a policy and is
installed, and `def` sets only fields that are in the policy's `overrides` and in the program's
public parameters (`PARAMS`), each valid under both schemas, with no end token and nothing shaped
like an end reference at any depth (`Ok`; `entelia_core.policy`; sel-target.md §6.1). The child's fields are the policy's
template with `def` over it; the template names ends by object tokens `{"$ref": "self"}`,
`{"$ref": "handover"}`, `{"$ref": "grant:<n>"}` — never the caller, and untouched by a registry's
`create`, so a provider's policies pass through the definition that creates it. One commit: `dup`
of each grant the template names, the child spawned in that state with the tokens replaced by its
actual initial ends (`InitLinked`) and, right after it, the handover `g` made by `dup` across the
spawn end, `xfer` of the grant ends to the child, `xfer` of `g` to
the requester, reply `ok {"ep": g}`, recorded by `(end, key)`: a repeat of the same request gets
that answer with no second spawn and no second transfer. A child
that uses an environment starts `Pending(h)` (E3); the requester delivers it (`deliver`, §3.3).

## 7. Session Provider and User executor [F: SEL7]

### 7.1 Session Provider (`std.sessions`)

- **Data:** `grants` (name → its own end to a service, from the definition), `services` (what a
  session gets; below), `descriptions` (`Δ_SP`), `target` (the type tasks go to), `sessions`
  (id → status, principal), pending creations. A configuration that is not one is refused at
  creation (an initial predicate).
- **Entry:** external input `createSession {assertion, session}`. The assertion is verified in
  Compute (`Auth`) and `Allow(u, createSession)` by policy; otherwise nothing but a count is
  committed (refused) or the session is recorded `denied`.
- **Bound:** the record of a session is never removed (a `U` is checked against it): about 110 bytes
  each. Above half of what a commit carries (some 55 000 sessions with the default
  `max_request_bytes`) a Provider takes no more, and counts them as `refused`.
- **Services** (each under `Allow(u, use:<name>)`; `{principal}` in a call is filled in):

  | `kind` | What the session gets | Example |
  |---|---|---|
  | `shared` | a table entry: a new end to the service of `grant` | `model`, `mcp` |
  | `scoped` | an end the service makes for `u` (a keyed `call` to `grant`), held by `U`, never in the table | `workspace` (`narrow` to `/users/{principal}`), `auth` (`session`) |
  | `provisioned` | a table entry: the handover end of a new executor (a keyed `call` to a provider `grant`); with `bind`, an end from another `grant` sent through it (`{op, <field>: end}`) | `sandbox` |
  | `session` | a new executor of `type` made for the session, `U` its parent; the table gets a new end to it | `ui` |

- **Creation:** once every end has come and every bind is answered, one commit spawns the session's
  executors, `R` with the table of exactly the allowed non-scoped names (`TableGranted`), their
  descriptions (`Δ_T = Δ_SP` restricted to them) and its own spawn end as its only admin end
  (`AdminInitial`), and `U` holding `e⁺` (the admin end's dual), the scoped ends and the session
  executors' ends. It keeps none of the session's ends. Adding a service to sessions is a change of
  the definition only (`tests/test_third_party.py`).

### 7.2 User executor `U` (`std.session`)

- **Data:** `principal` (`u₀`), `session`, `alias`, `delegations` (`Del`: `[u, σ]`, σ ⊆
  {`task`, `respond`}), `requests` (key → `{op, by, digest, status, out, …}`), `conflicts`,
  `prompts` (`{iota, question, status, answer?, by?}`), `refused`, `r` (`e⁺`), `scoped`, `children`, `target`.
- **Ingress (BoundAuthorized):** an input is committed only if its assertion verifies to `u`
  (`Auth(k) = (u, c)`), `Allow(u, session:<op>)`, and `u = u₀` or a recorded delegation `(u, σ)`
  has `op ∈ σ`. Otherwise only the `refused` count changes; the assertion is never committed.
  `delegate {to, scope}` is admitted only from `u₀` and adds the delegation in that commit (I4).
- **Record (I0–I2):** an entry per key, recording its requester `by`; statuses advance
  `accepted → deriving → ready → dispatched → done` and never go back; a repeated key with an equal request changes
  nothing; with another request it is recorded as a conflict.
- **Dispatch (I1):** for a `task`, `U` first asks each scoped service for a new end of the same
  scope (`derive`, made by the service); then, in the commit that changes it to `dispatched`, one
  call to a new executor of the `target` type spawned with a new end to `R` as its environment and
  the derived ends as its `tools`; its reply makes it `done`. A target type takes `env` and `tools`
  and answers `task`.
- **Prompts:** a `prompt` read through an end from `UI` is recorded with its channel ι. Its
  external identity is ι's name (`alloc.x.n.i`), never reused, restores included (CEM G3). `U`'s
  prompts mirror the service: `pending`, `resolved` (with the `answer` and `by` the service told), or
  `withdrawn`. A `respond` names a prompt. If `U`'s policy and the question admit its user, it is
  `accepted`; the first one to a pending prompt is `dispatched` as one `Respond` on ι, and is `done`
  only when a reply naming it is read. Every other one keeps its status and has no result; what it
  sees of the question is an `observation`. A name not in the record (dropped by a restore) is
  `refused: unknown_prompt`. A prompt and its resolution are shown only to users `U`'s policy
  allows and the question lets observe it. The mapping of every operation's statuses to Formal's
  record and result: [`user-api.md`](user-api.md) §3, "Request records".
- **Exposure:** the Worker hosting `U` binds `session.<id>` with the exposure credential under `U`'s
  current right (§1.1). `U` is exposed and never rests (K4).

## 8. Auth and credential mediation [F: SEL9]

A Tool. `session(principal)` through an admin end, and `derive` through a bound end, make a new end
bound to that principal (bind class). `acquireCredential(resource)` checks
`Allow(u, credential:<resource>)` and returns a **reference** ι from the vault; the secret stays in
the vault, outside committed data. The MCP adapter's Worker resolves ι, outside the model.

## 9. User Interaction [F: SEL10]

`ask(question, responders?, observers?)` records `intent` with identity ι, a channel made by `dup` across the service's end
toward `U` in that commit, and writes `prompt` on ι. A `respond` read through ι,
naming ι, by a user the recorded question admits, resolves the pending intent once (`done`,
`{"answer", "by"}`, reply to the asker, `Resolved` on ι). Any other response changes nothing: for a
resolved ι it is told the resolution if its user is admitted; from a user the question excludes it
is answered `NotAdmitted`; through any other end, or naming another channel, it is counted as stray.
A question withdrawn before it was shown is refused `withdrawn`. One that was shown is ended by an answer, by its asker (`Withdraw`, or its end come back: settled
`uncertain`, ι given back to `U`) or with the service
([`user-api.md`](user-api.md) §3). The delegated path is `U`'s: the response it sends was
committed by `U` under BoundAuthorized (§7.2).

## 10. Workspace, attachment, Sandbox [F: SEL11, SEL12]

- **Workspace:** scopes `[end, prefix, mode]`, `mode ∈ {r, rw}`; operations and `attach` only
  through an end with a recorded scope (fail-closed); `narrow`/`derive` make new scoped ends within
  the caller's scope. Storage is a local directory (`root`) ($H_W$).
- **Attachment:** `attach` returns a credential for the end's scope; the Sandbox uses only such
  credentials ($H_K$).
- **Each Agent its own Sandbox (the default):** no Sandbox is shared between sessions, and the
  Agents of one session do not share one by default. The Agent definition gives each Agent a
  `provider:sandbox` binding (an end of the session's managed Provider, whose policy allows
  `std.sandbox`), turns the `sandbox` feature on and binds no `sandbox` role
  ([`executors/agent.md`](executors/agent.md) I.8.4, II.5.12). The Agent makes its Sandbox with
  `prov`, holds its handover end `g`, and binds it once, by `bind` through `g`, to a Workspace end
  narrowed from its own (the session principal's scope); it disposes of it before it ends or on a
  Workspace switch. Only the provider's spawn end and `g` lead to a new Sandbox, so the end it is
  bound to came from its provisioner: no end is ever told apart by its name. `g` stays with that
  Agent, so no other Agent, and no caller outside the session, reaches it. A definition that binds
  a `sandbox` role shares that Sandbox knowingly (within one session only), and the Agent never
  disposes of it. A later `bind` is refused (`not_bindable`), a `run` before one `unbound`. The
  physical runtime (`local`, `bwrap`, later containers) is shared by every Sandbox a Worker hosts.
- **Sandbox:** `run` attaches the bound end ($H_K$) and executes `argv` over a copy of `dir` (within
  the bound scope; the whole scope by default), non-repeatable. A call read twice while its attach
  is outstanding records one intent (SEL4 T0). Runtime
  `local`: a scratch directory, **not** an isolation boundary; runtime `bwrap`: bubblewrap with
  every namespace unshared, read-only system directories, the copy at `/work` ($H_S$ on Linux).
- **A user's `.entelia` directory is no part of what a command gets**: the transcripts of all their
  conversations, their settings and their skills. It is not copied in, counted or listed (`pulled`),
  and nothing a command writes there is written back; a scope inside it is `not_attachable`. The
  Agent reads skills and transcripts through the Workspace. A script bundled in a skill's directory
  therefore has to be copied elsewhere in the workspace before a command can run it.
- **Versions:** `read` and `stat` of a file carry its `version`, an opaque text: another one means the file was
  replaced or changed. On S3 it is the object's ETag (the same bytes written again can keep it); on a filesystem it
  is made of the inode, the times and the size. A ranged `read` takes the bytes, the size and the version from
  one open file, or one answer of S3.

### 10.0 Workspace files and committed state [I]

The Workspace is outside the model: its files are not part of any commit. What an application can rely on:

- **A restore leaves the Workspace ahead.** Restoring the Engine takes back commits, not files: a file written
  after the restored point stays (SEL11, SEL12, [`security.md`](security.md)).
- **A plain `write` is last-writer-wins.** Writes are idempotent, so a write is made again after a commit that
  failed, or sent again after a restore under the same `call_id` (§5.1). Such a repeat can overwrite a later
  write by another holder of the same scope.
- **`version` is an observation, not a condition.** `read` and `stat` tell it; `write` does not check it. There
  is no compare-and-set.

So the pattern for files a program's state depends on, which the Agent's transcript uses
([`agent.md`](agent.md) §3): write each file once, under a name made from its content, with
`exclusive: true` (the same text again is ok, another text `refused(exists)`), and commit only its name or
digest in the executor's state. A restored state then names files that still exist and still say what they said;
newer files are unreferenced, never wrong. Mutable files shared by several writers are the application's to
coordinate.

**A narrower scope per application** needs no change: a second `scoped` service in `sessions.services` (for
example `{name: appfiles, kind: scoped, grant: workspace, call: {op: narrow, prefix: "/users/{principal}/apps/x",
mode: rw}}`), which `U` derives per task and gives the target as `tools.appfiles`; or `provisioned` with
`bind.call: {op: narrow, …}`; or `narrow` at run time by any holder. Two rules to know: `U` serves the user's
`file` requests through the first scoped service, in name order, whose description has `kind: workspace`, so give
an application's own scope no such description; and `std.agent` uses only the tool named `workspace`.

### 10.1 Files in parts [I]

A file larger than one request is written by an **upload**: `path`, an id of the client's own (`upload`),
and the whole file's `size` and `sha256`. Every call carries the four; with the end's scope they are the
upload's identity, so uploads never mix, also to one path.

| Operation | Does | Class |
|---|---|---|
| `write_part {offset, data}` | keeps a part (at most 720 KiB); parts come in order without gaps, and the same part again is ok | idempotent: an immutable file named by its offset and length |
| `write_end {exclusive?}` | checks that the parts are the `size` bytes with that `sha256`, and puts the file at its path | idempotent, as `write` |
| `write_status` | `{next, ended, part_bytes, max_bytes}` | changes nothing (`READS`) |
| `write_cancel` | forgets the parts | idempotent |

- **Staged in the storage** at `/.entelia/uploads/<scope>/<upload>/<offset>-<length>` of the resource, the same on
  every backend: so any Worker continues an upload, and no state holds it. On S3 each part is an object, not a
  part of a multipart upload: S3's own parts are at least 5 MiB, more than a request carries.
- **No user's:** no operation reaches that place, whatever its scope (`out_of_scope`), `list` does not name it, and a
  Sandbox gets nothing below a `.entelia` directory (above).
- **Whole or not at all.** `write_end` streams the parts into one file beside them (into one object's PUT on S3),
  and publishes it in one atomic step after the last byte was checked: a rename, or a link if `exclusive`; on
  S3 the PUT itself, with `If-None-Match` if `exclusive`. Then it writes `ended`, with its answer, and removes
  the parts. Killed before the step, the old file is there; after it, the new one. The same call again
  finishes what was left, and once `ended` is there, changes nothing. Killed between the step and `ended`, it
  publishes the same bytes once more, as a repeated `write` does.
- **Refused, with nothing changed:** `wrong_order` and `missing_part` (both say where the next part starts),
  `beyond_size`, `conflict` (other bytes for a part kept), `wrong_sha256` (the parts are removed: the client
  starts again), `exists`, `ended`, `too_large`, `too_many_uploads`, `quota`.
- **The scope** is checked on every call, and the path opened without following a link, as for a `write`.
- **Bounds:**

| Setting of the Worker | Default | Bounds |
|---|---|---|
| `max_file_bytes` | 256 MiB | one file. On S3 at most 5 GiB, the limit of one PUT |
| `upload_bytes` | twice `max_file_bytes` | everything staged in one scope |
| `upload_ttl_s` | 24 h | an upload with no new part for so long is removed, and an ended one's answer |

  At most 16 uploads are under way in one scope, and the answers of the last 32 ended ones are kept. Every Worker
  that has served a storage sweeps it, with a thread of its own, also when no call comes. With no such
  Worker running, nothing is removed until one serves the storage again.
- **The cost in the journal.** A part is in its request, in the call and in the states around them, each in base64: in the
  retained journal, as the administrator reads it, about 27 times its size, and a range read about 16 times. On
  the Engine's disk 30 MiB up and down took 195 MB. Every `write` and `read` costs the same for its bytes.

## 11. Model and MCP [F: SEL15, SEL16]

- **Model:** a read-only Tool; `infer` takes the inference contract and returns the next action.
  Its backend is the executor's `target` (§1.3): `scripted` (scripts `echo`, `summarize` for
  tests), `anthropic` (Claude through the Anthropic SDK; the Agent's harness offers one client tool
  `use`: service, operation, input), `openai-compatible` (Chat Completions). One Worker serves
  executors on different targets; secrets are the Worker's.
- **MCP:** `list` (`tools/list`) and `invoke` (`tools/call`, under the server's configured class; the idempotency key always in `_meta`) over stdio. A call needing
  credentials carries a reference ι, resolved by the adapter's Worker.

## 12. Agent [F: SEL13, SEL14]

The construction is [`agent.md`](agent.md). In short: one long-lived Agent per conversation, pure (SEL14: no
external input; every model inference, file, command, MCP call and user question is a keyed call to a
service), with one control state (`STARTING → IDLE ⇄ WORKING`, any `→ CLOSING → ENDED`). **Model selection**
(`model_source`, public) is `{mode: service, name}` (default `model`), or `{mode: provision, provider, def}`:
one `prov(std.model, def)`, the end kept for the Agent's life. The Session Provider's `target.init` gives
every Agent its parameters (U checks them against the target's initialization contract first: `bad_target`
if refused).

## 13. Standard configuration [F: SEL18]

The standard system is a **system definition**, `definitions/standard-agent-system.yaml`
(sel-target.md §8): the services `model`, `workspace`, `sandbox` (a provider of
Sandboxes, one per Agent), `mcp`, `auth`, then the Session Provider with a new end to each service, the Workspace
root scope and the Auth admin end moved to it, and its `services` (§7.1). Its Worker exposes it as
`sessions`. A definition names resources (a storage resource, an MCP server, a model), never host
paths, commands or secrets: the Workers' configuration binds them (§1.3).

`definitions.load(path, parameters)` compiles it into a plan: one `create` on Root per service,
after the services its `"$grant:"` placeholders name. `entelia_core.bootstrap.bootstrap(plan)` gives the Admin
User's calls, in stages: `grantAdmin` on Root and `create` the configurator; `lookup` it; `run(plan)`
giving it the new admin end (SEL-14). The configurator (`std.configurator`) sends each step once,
in dependency order, keeps the ends answers give until a step gives them away, and fails the run on
a `refused` or `uncertain` answer (no retry), then sends nothing more and waits for every sent step
to settle. Its answer to `run` reports every step's status and transfers Root's admin end and any
end still held back to the administrator: afterwards it holds no authority. Its recovery protocol:
sel-target.md §8.2.

## 14. Deployment [I]

The SDK's `entelia-worker [--packages entelia/agent,entelia/model] <engine> <token file> <config>
[name]` runs a `StdWorker` (every package's manifest names the runtime `entelia_std.runtime:serve`) hosting the named installed packages (all
of them by default); it names their types in acquire (engine.md §7.1), so a pool of Workers is
offered only its own types. `entelia-worker --list` lists the installed packages.
`python -m entelia_session gateway <config> <port>` runs the gateway.

## 15. Verification [I]

Focused tests per program on a real server (the SDK harness, every history replayed on the
oracle), end-to-end scenarios ([`milestone-2.md`](../plans/milestone-2.md)), and the checkers of
`entelia_conformance.checks` on every committed history at the end of each scenario:

| Checker | What it checks | Not checked (why) |
|---|---|---|
| `tool_records` | T0–T2: an entry goes only released or with its closed channel and never unsettled, `done`/`uncertain` never change, the request kept, non-repeatable operations entered as intents | that a result is in $\mathcal F_T$ (external) |
| `contracts` (`tool-contract`, `caller`, `workspace`, `registry`, `auth`, `sandbox`, `agent`, `session`) | the contracts of SEL3–SEL13 commit by commit, from the Lean statements ([`conformance.md`](../verification/conformance.md) §1.0) | SEL10 (`interaction`); external hypotheses |
| `effects.ledger` | a pool's effect ledger against the history, the services' logs and the Engine's commit outcomes: no invocation without a reservation, none repeated beyond its class, every resolution an Agent's, asked for by a user allowed to, `abandoned` only where the Engine says `rolled_back` | after a restore: who asked for a resolution of the part removed; after a pruning: the reservations removed |
| `ingress` | I0–I2, I4 on `U`'s record: an entry goes only retired by a recorded acknowledgement, request and requester never change, status only advances, answers never change; a new entry recorded with `Allow` for its requester, as `u₀` or under a delegation recorded before it covering its operation; a delegation added only with `u₀`'s `delegate` entry of that commit and never removed; a dispatch is one call carrying the accepted request, to an Agent of this session's `R`; `u₀` and alias constant | that the assertion verified (`Auth(k)`): the assertion is never committed, by design; shown by the negative e2e tests |
| `interaction` | SEL10 and SEL7.3 `ResultsGrounded`, `Announced`, `Observed`, through `U`'s mirror and the Interaction service ([`proposals/interaction-lifecycle.md`](proposals/interaction-lifecycle.md) §6) | who the gateway shows a prompt to (`Visible`): no commit records it; tested at the gateway |
| `table_granted` | `TableGranted`: `R`'s names are exactly those `u₀` is allowed; each entry an end `R` owns leading to a service of that name, `ui` to the session's own | — |
| `member_records` | SEL-12: every recorded member has the registry as its parent | — |
| `acyclic` | SEL-A (optional): no parent cycle | — |
| `confinement` | SEL-21 on this configuration: no channel joins sessions of two principals; Workspace scopes and Auth bindings reachable from a session are its principal's | other paths of authority outside these programs |

No refinement proof of the implementation is claimed.

## 16. Phase 0 design not implemented

The Phase 0 draft of this document specified more than the SEL needs for the acceptance
scenarios. Not implemented, each optional for the formal contracts (a registry or service may
refuse an operation it does not offer):

- Stop (C3.5) handling;
- a separate Core Generic Provider program (`ConfiguredProvider` is the only provider);
- the User executor's `lookup` and `list` inputs, and target resolution by `resolve` calls to `R`
  (a task's target is always a new Agent under `R`);
- Auth `authenticate`, `authorize`, `validateDelegation`, `resolveAuthorization`,
  `refreshCredential` (the session's Auth end is bound at creation);
- described-Tool schemas (SEL15 description soundness): descriptions are free-form maps.

## 17. Constructions [I; production.md A1–A2; written anew 2026-12-18]

Every standard program is an SDK `StandardExecutor` (sdk.md): a state class, `@handle` for what it
observes, one function for each control state, and `check(before, after)`, which every commit must pass.
One activation runs one control state, in one commit or several; every committed state is a valid start
for another Worker.

**What they share is two bases** (`entelia_std`), each of ordinary handlers and methods:
- `keyed.Service`: calls by key and their answers (SEL3), requests left unread while there is no room for
  their answers, answers owed, releases (SEL4 T0′), and channels that came back;
- `tool.ToolService`, on it: the Tool record and the effect classes (§5), resolvers and recovery.
  `record.Recorded` is the record alone, for User Interaction.

A program adds its own states. What every one of them promises:
- a well-formed message it does not know stays unread (C9 P-3); an invalid one is counted (`strays`);
- an answer is matched by its end, key and echoed request; any other is counted;
- a request it has no room to answer stays unread: the sender waits, and nothing is lost (§18);
- the fields a creator may not set have their defaults in every initial state, so the descriptor says all.

| Program | Control states | Each entry of work | External hypotheses |
|---|---|---|---|
| Configurator `std.configurator` | `idle → running → done`, `running → failing → failed` | a step: `waiting → sent → done \| failed` | — |
| Registry `std.registry` | `open → ended` | a request: asked, forwarded, granting; a migration: offered, consented | — |
| Provider `std.provider` | `open → ended` | a `prov` is answered in the commit that reads it | the policy (`policies`) is configuration |
| Admin `std.admin` | one | a call of the operator's: queued, sent | the operator's alias credential |
| Session Provider `std.sessions` | one | a session: `asking → created \| failed`, or `denied` | assertion verification (VerifiedAuth), the policy |
| User Session `std.session` | `open → ending → leaving → stopping → ended` | a request: `accepted → making → dispatched → done`; a prompt: `pending → resolved \| withdrawn` | assertion verification, the policy |
| Workspace `std.workspace`, Auth `std.auth` | one | the record: `done` in the commit that reads the call | $H_W$, $H_K$; the vault (H_cred) |
| Sandbox `std.sandbox` | one | the record: `intent → done \| uncertain` | H_NR, $H_S$ |
| Model `std.model` | one | the record: `done` at once, or as its driver's class says | the target resolved by the Worker, no fallback |
| MCP `std.mcp` | one | the record, by the configured `effect` | $H_{\mathrm{MCP}}$, and for `deduplicated` that the server honours the idempotency key |
| Interaction `std.ui` | `open → stopping → ended` | the record: `intent → done \| uncertain`, and nothing is invoked | — |
| Agent `std.agent` | `starting → idle ⇄ working`, `→ closing → ended` | [`agent.md`](agent.md) §3 | $H_{\mathrm{pure}}$, $H_{\mathrm{svc}}$ |

**How each is tested** (`tests/translated.py`): the program runs as a Worker runs it, with every commit judged by
the Formal model's rules, and stopped after any commit, its next activation starting from the committed state alone.
`test_core_construction.py`, `test_configurator_construction.py`, `test_session_construction.py`,
`test_tool_construction.py`, `test_sandbox_calls.py`, `test_agent.py`, `test_agent_effects.py`.

## 18. The size of a commit [I; request-identity.md R9]

The Engine refuses a commit above `max_request_bytes` (16 MiB by default, and at most). A commit
restates data: the state once for each message read, about three times for each written, four times for
an executor made; everything unread on an endpoint for each message read from it; all in base64. An
executor whose state outgrew that could never commit again, so every standard program keeps within
shares of it (`entelia_std.bounds`, where the arithmetic is), for any limit a deployment sets:

| Bound | Default | Holds |
|---|---|---|
| `state()` | 2.7 MiB | a state, with the room reserved for the answers it waits for |
| `message()` | 1.5 MiB | one message |
| `content()` | 1.1 MiB | a file's content in one request or answer |
| `result()` | 255 KiB | any other answer of a service |
| `answer()` | 113 KiB | an Agent's answer to its session |
| `prompt()` | 34 KiB | a question |

| Program | What keeps it within them |
|---|---|
| every one | handlers fill at most a third of a commit (sdk.md §4.2); answers are sent in as many commits as they need; a call with no room for its answer, beside those of the calls being served, stays unread until there is; results are released at 8 keys or 4 KiB; an answer above `result()` is refused, or cut if the operation took effect |
| `std.session` | R9: admission with reserved room, contents held once |
| `std.workspace` | a read or list above `content()` is refused with the size; ranged reads; files in parts (§10.1) |
| `std.model` | an answer above `result()` is refused `result_too_large` |
| `std.mcp` | a tool's result above `result()` is cut: `{truncated, bytes}` |
| `std.sandbox` | output tails of 8 KiB; each list of files names at most 200, then how many more |
| `std.ui` | a question above `prompt()` is refused `too_long`; notices are written a commit's worth at a time |
| `std.agent` | its limits have ceilings (agent.md §2); nothing new is asked while its state is above half of `state()`; a tool result is kept up to `answer()`; its answer is cut to half of `answer()`, with `truncated: {chars, kept}`, and is whole in the transcript |

A value outside the codec's data model (a lone surrogate, `NaN`) can never be committed either: a
service's answer with one is refused `result_not_representable`, or cut to text if it took effect.
Fractions are carried as §19 says.

**Nesting.** The codec allows 100 containers in each other in a state or a message, and SEL puts a value
from outside inside others: a model's tool input is nine levels down in the state of an Agent that asks
the next inference. So a value from outside has at most 64 levels (`DEPTH`), and 36 are left for what is
put around it. A JSON text of more than 1000 levels is not read at all (`decimals.NESTED`).

| Nested more than 64 levels | What is said |
|---|---|
| a model's answer, with a tool input in it | refused `result_too_deep`; the turn ends with it |
| an MCP tool's result | it ran: cut to text (`{truncated, bytes}`); of a `read` server: refused `result_too_deep` |
| an MCP tool's schema | the tool is left out of the listing and named in `left_out`; the Agent tells the model |
| a User API request | 400 `bad_request` |
| a field of a user's settings | ignored, as any field that is not of its type |
| **more than 1000** | a model's answer: `backend_error`; an MCP result: `uncertain` (it ran, and its answer cannot be read), at once; a User API request: 400 `bad_body` |

**The outcome of an external operation has its room before the operation starts.** A Tool reads a call
only if its state has room for the call, its answer and the answers of every call it is still serving,
those with an intent included. Otherwise the call stays unread: no intent, no reservation in the effect
ledger, no invocation. So no limit leaves an effect without its record.
- What is counted for a call is 1 KiB for its record and the most it can answer: `result()`, `content()`
  for a Workspace `read` or `list`, `prompt()` for a question, and 16 KiB (`RESOLUTION`) for `check_effect` and
  `record_resolution`, whatever `result()` is.
- An unsettled entry (`intent`, `uncertain`) leaves the record only once it is resolved (T0), so until then its
  request takes room. With `UNRESOLVED` (64) of them from one calling end, a Tool refuses a new effect through
  that end `unresolved_effects`; other callers are served. Together they are bounded by the state's size: a
  Tool executor full of them reads no further call; it loses nothing, and another executor has to serve.
- The ledger is a file, not a commit: its rows do not count toward the limit. What a Tool commits of
  it is `ledger_id`, `ledger_seq`, and a `call_id` in each entry.

**An answer above its bound, after the operation ran.** It may have changed something outside, so it
is never told as if nothing had run, and it is never `uncertain`, because the Tool knows what it was:

| Where | What is recorded |
|---|---|
| effect ledger | the row is `finished`, with the digest and the size of the **whole** answer; its body only up to 64 KiB and only if the Tool retains bodies. Its result is `done`. As for every finished call of the class `nonrepeatable`, no later delivery invokes it again, also after a restore. An answer with no canonical form (`NaN`, a key that is no text, a value of a driver's own), or nested more than 64 levels, is recorded too, as `{text}`, its numbers as they came. Nothing that `invoke` returns keeps the end of an invocation from being recorded; what is no answer at all (not one of `ok`, `refused`, `uncertain`) is an invocation that `failed`, its effect unknown |
| the Tool's record and its reply | an `ok` is cut: `ok {truncated, bytes}`. An `uncertain` stays `uncertain`, a refusal stays a refusal, with its reason cut |
| class `read` (`std.model`) | refused `result_too_large`: nothing was changed, and nothing is in the ledger |
| `U` | the answer of an Agent or a service above the room of the request is not kept: `U` says `result_too_large`. The request was dispatched, so whatever ran has run; each Tool call is in the ledger with its own outcome, found by `entelia-effects effects --all` under the session as `origin`. The effects the answer called uncertain are listed (`GET …/effects`) and can be resolved |

**What the Agent and `U` keep of uncertain effects.**
- An Agent starts a call only while its uncertain effects and its calls under way are fewer than its limit
  `uncertain`. The limit's ceiling is what one answer can name: a fifth of `answer()`, at 256 bytes each (88).
- An answer names every uncertain effect not reported yet, with its request where that fits.
- A `resolve` is read only with room for it four times over, 64 KiB: as asked, as decided, in the transcript, in its answer.
  A settled resolution keeps no `evidence` or `note` (the transcript and the ledger have them), and the last 64 are kept.
- `U` reserves 17 KiB for the answer to a `resolve`. Its list of unresolved effects grows by no more than the answer left of its own room.

Checked by `conformance` (`bounds`: `commit`, `state`, `reserved`, `outcome`, `content`, `result`) on every
history, and by `test_commit_bounds.py`, `test_session_bounds.py` and `test_effect_bounds.py`, which give each program more than
it can hold and measure each commit.

## 19. Numbers

The codec has integers from −2^64 to 2^64 − 1 and no fractions, and it does not change. Every other
JSON number is carried in SEL's data as an object of one entry, **the number's own text**
(`entelia_std.decimals`):

| JSON | in the data | written out |
|---|---|---|
| `3`, `18446744073709551615` | the integer | the same |
| `0.5`, `0.50`, `5e-1` | `{"$number": "0.5"}`, `{"$number": "0.50"}`, `{"$number": "5e-1"}` | `0.5`, `0.50`, `5e-1` |
| `1.0`, `1e2`, `-0` | `{"$number": "1.0"}`, … (no integer literal) | `1.0`, `1e2`, `-0` |
| `1e400`, `18446744073709551616` | the same way | as they came |
| `NaN`, `Infinity` | refused | never |
| `{"$number": "0.5"}` (an object) | `{"$$number": "0.5"}` | `{"$number": "0.5"}` |

- **Nothing is rounded.** No float is made on the way. A number has at most 256 characters.
- **It cannot be forged.** In every object read from outside, a key `$number`, `$$number`, … gets one
  more `$`, whatever else the object holds, and loses it when written. So a model, a server or a user
  that sends such an object gets it back unchanged, and it is never taken for a number; adding or
  removing other keys in between makes none either.
- **The boundaries.** `loads` reads: a model's answer, an MCP server's message, the body of a User API
  request, an exposed program's input, a user's settings file, an archived transcript. `dumps` writes:
  a model's request, an MCP call, a User API answer or stream event, an approval's question, a
  transcript, what `entelia-effects` prints. Between them data is only moved and compared. A carried number is a `dict` in Python:
  code that takes "an object" from outside asks `is_object`.
- **Equal numbers are one value** (`normal`): `0.5`, `0.50` and `5e-1`; `1`, `1.0` and `10e-1`; `0` and
  `-0`. The form is the integer if the codec has it, else `{"$number": "<digits>e<power>"}` with no zero
  at either end of the digits (`5e-1`). This is used for the digest of an effect (agent.md §5.6), of a
  request (R3) and of a call in the effect ledger (§5.1), never for what is sent. A digest without such numbers is what it was.
- **An integer parameter of a standard service** takes an integer: `4096.0` for `offset` is
  `bad_request`. An MCP server decides for itself.
- **`NaN` in an MCP answer** is kept out: a text beside it is still the answer; else the call that ran
  is answered cut to text, as any answer outside the data model.
- **A package of one's own.** A Tool's `invoke` gets the data and returns data. `decimals.plain(req)` gives
  Python numbers (it may round), `decimals.dumps(req)` exact JSON; JSON from outside is read with
  `decimals.loads`. A finite `float` in the answer is carried without more ado. An initialization
  parameter that may be a fraction has the schema `decimals.SCHEMA`.
- **A definition** (YAML) writes `temperature: 0.2` as it is. `std.model` has the option `temperature`; the
  Chat Completions adapter sends it, and the Claude adapter refuses the inference (`backend_error`), since
  the API takes none with adaptive thinking. No setting of `std.agent` is a fraction: its limits are
  counts.

Checked on every history by `effects/identity` (the ledger's calls, by value), `values/number` (an
object with the key is a number) and `agent/sent` (an MCP tool is sent the input the Model gave);
`tests/test_decimals.py`, `test_effect_tools.py`.
