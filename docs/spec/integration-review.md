# Unified Core and SEL program-level review

**Status:** Phase 0 of [`plans/milestone-2.md`](../plans/milestone-2.md), condition 3 of the
integration gate ([`milestone-1.md`](https://github.com/adventibus/entelia/blob/develop/docs/plans/milestone-1.md#after-milestone-1-the-integration-gate)).
Baseline: `entelia-formal` `v0.1.1` (`157f1ae`): `spec/core.md`, `spec/sel.md`, `lean/Entelia/Core/`,
`lean/Entelia/SEL/`, read together with the Engine and SDK of Milestone 1 (`develop` at `b30bc21`).
Paths below are those of `adventibus/entelia` before the repository split (`programs/python/` is now
`sel/` and `tests/` here; `milestone-2-status.md`, "repository split").

The question: for every Core and SEL contract, who supplies it in a real system, and what kind of
statement backs it. The implementation specifications ([`programs.md`](programs.md),
[`security.md`](security.md), [`user-api.md`](user-api.md)) follow from the answers.

## 1. Kinds of backing, kept apart

| Kind | Meaning | What the implementation may claim |
|---|---|---|
| **Mechanized** | a Lean statement and proof (`Proofs/`, `…_satisfies_contract_throughout`) | the conclusion, **for a program meeting the stated contract, under the stated hypotheses**; the implementation's conformance is shown by tests, never proved |
| **Derived** | an application of mechanized theorems recorded in the specification | the same, under the hypotheses of each theorem applied |
| **Definitional** | true by a definition (`DetachTransfer`, SEL-13 (b)) | the definition, as the program's own check |
| **External hypothesis** | about Workers or the outside world ($H_{\mathrm{NR}}$, $H_{\mathrm{cred}}$, $H_W$, VerifiedAuth, …) | nothing by itself; the implementation states **how** it meets it ([`security.md`](security.md)) and tests what can be tested |
| **Tested realization** | a Lean run (Core runs A–E, SEL runs S5-A–S5-H) or a Milestone 1 scenario | that the contracts are jointly satisfiable in that configuration; not that every case works |
| **Optional** | SEL-A, SEL17's patterns | a property of a chosen pattern, never a library guarantee |

**Rule for every document and test of Milestone 2.** A conditional theorem is never stated as an
unconditional product guarantee. A user-facing statement names its hypotheses, or is not made.
In particular: no liveness (a reply, a resolution, a completion happening), no exactly-once
external effect, no physical isolation, no revocation of granted authority, no undo of external
effects by restore (`sel.md` SEL20 "Limits", SEL21.6).

## 2. Who supplies what

Five places. The Engine is unchanged by SEL (SEL0); every row below it is ordinary program code a
developer could replace.

| Place | What | Where |
|---|---|---|
| **E — Engine and SDK (Milestone 1)** | DEM transitions, legality, canonical names, Executable, journal, restore, External API inbox/outbox, Standard Program Model C9, Worker runtime | `crates/`, `sdk/python` (`entelia`) |
| **C — production Core library** | the shared protocol (C3.4 answers, C3.5 Stop, C6.1 `env`), Generic Registry with Root, Generic Provider, environment clauses E0–E3 and acceptance, User (C11.1), bootstrap `{u, Root}` | new distribution `entelia-sel`: `entelia_std.registry`, `.provider`, `.admin`, `.standard` (`programs.md` §1) |
| **S — SEL library** | SEL1–SEL19 programs and contracts | `entelia_std.session`, `.services`, `.agent`, `.tool` |
| **X — external implementation** | IdP and policy, credential vault, models, MCP servers, storage, sandbox runtime, the human | adapters in `the packages' backends`; the services themselves are outside |
| **P — product / Example System** | identity provider choice, `Allow` rules, UI, harness prompts, workflows, packaging | `entelia-app` (later milestone), deployments, `examples/` |

### 2.1 Core (`core.md`)

| Item | Place | Backing | Notes for the implementation |
|---|---|---|---|
| C3.1–C3.3 request/answer, no order, handover by `xfer` | E | derived from the CEM | SDK already enforces legality; the library writes the endpoint and its name in one commit |
| C3.4 X1 policy-conforming answers (`AnswersGrounded`, `answer_accepted`) | C | mechanized | one shared `ans`: the reply carries its request (§3.2 below), so X1's stateless `ans` and SEL3's keyed association are one message |
| C3.5 X2 Stop | C | definitional | one encoding; acting on it is each program's policy |
| C3.6 return, close | E | derived | `xfer e e`, Rule 4.14; library helpers only |
| C3.7 external contracts $\mathcal B_\tau[\mathcal F]$ | C/S/X | form | every adapter is an $\mathcal F$; its correctness is a Worker hypothesis |
| C4.1/C4.2 Generic Provider, contract P, V-0–V-2′ | C | mechanized (V-1, V-2, V-2′ under no-later-move), V-0 recorded | one provisioning commit shape; refusal commits transfer nothing |
| C5.1/C5.2 Generic Registry, contract R, R-1–R-6 | C | mechanized; R-2 recorded; R-5′, R-6 conditional | R-1 needs CanonicalNames for the registry's commits: the SDK's canonical names are always used |
| C6.0–C6.4 environments, E0–E3, acceptance, X4 | C | mechanized (`environment_delivery_correctness`, `persistent_access_of_retention`), conditional on H1–H3 and retention | one `env` per handover end (H2) is a requester obligation the library's requester helper keeps |
| C6.5 reconfiguration, dismantling | C | derived | no atomic replacement claimed |
| C7 bootstrap `{u, Root}`, `u` the only initial exposure | C | definitional | `entelia_core.bootstrap.m0()`; the `M0` file `entelia-server init` takes |
| C8 guarantees C-1–C-7, C8.2 | — | mechanized/derived as labelled | cited, never restated as unconditional |
| C9 Standard Program Model | E | mechanized (P-1–P-7) | Milestone 1 SDK, unchanged |
| C11.1 User | C | mechanized for the bootstrap run | production User: administrator's entry; `H_admin` is the deployment's control of the `admin` alias credential |
| C11.2 Root | C | Root = Generic Registry instance | `Allow_r`: create, register, unregister only through `e₀⁻` |

### 2.2 SEL (`sel.md`)

| Item | Place | Backing | Implementation consequence |
|---|---|---|---|
| SEL1 interfaces, $H_{\mathrm{if}}$ | E/P | external | Worker effect and observation interfaces change no logical state; the gateway never commits |
| SEL2 Auth, Allow, `Authorized`; VerifiedAuth | X (relations), S (use) | external relations; SEL-2 derived | `Auth` and `Allow` are adapter interfaces evaluated in Compute; VerifiedAuth is conformance of the Worker that evaluates them |
| SEL3 call protocol, keyed grounding, caller discipline | S | definitional; SEL-4 mechanized | one envelope for every standard request; keys from a counter in the caller's data |
| SEL4 Tool T0–T3, effect classes, $H_{\mathrm{NR}}$ | S + X | SEL-3 mechanized; $H_{\mathrm{NR}}$ external | the Tool base records intent/done; the invocation rule of $H_{\mathrm{NR}}$ is implemented in the program by recording the right of the introducing commit (`programs.md` §5) |
| SEL5.1 parent, `EnvKept` | C/S | definitional; hypothesis | standard programs keep their environment by their contracts |
| SEL5.2 standard registry, `Mgmt`, effect obligation, SEL-14 | S (extends C) | SEL-14 mechanized | one registry program, Root is an instance with SEL features off |
| SEL5.3 resolution, forwarding, Pv1–Pv3, SEL-11 | S | (a)–(c) mechanized, (d)–(e) derived; **no liveness** | forward keys from the counter; at most one forward per read request |
| SEL5.4 member record, SEL-12 | S | grounding mechanized; soundness derived under EnvKept | member/leave notices by standard members |
| SEL5.5 member migration, SEL-13 | S | (a),(d),(e) mechanized; (b) definitional | registries never migrate (refused); consent bound to a dup-allocated id |
| SEL5.6 acyclicity SEL-A | — | optional | not implemented as a check; resolution is safe without it |
| SEL6 configured provisioning, `InitLinked`, SEL-9 | S | derived | the configured provider builds $v$ from the names it allocates |
| SEL7.1–7.2 Session $(R,U,\mathcal P)$, Session Provider, SEL-1 | S | derived; readiness mechanized | `TableGranted`, `AdminInitial` checked by tests on every spawning commit |
| SEL7.3 User executor I0–I4, `BoundAuthorized`, egress, SEL-2/15/16 | S | SEL-15, SEL-16 mechanized; SEL-2 derived | ingress record keyed by the gateway's request key; egress from committed data only |
| SEL8 discovery, listing D1, SEL-7 | S | derived | listing sound and complete over the committed table of the replying commit |
| SEL9 Auth Service, credential mediation, $H_{\mathrm{auth}}$, $H_{\mathrm{cred}}$, SEL-17 | S + X | SEL-17 derived; hypotheses external | **$H_{\mathrm{cred}}$ is an implementation obligation** (`security.md` §2), never Engine-enforced |
| SEL10 User Interaction, SEL-18 | S | (b) mechanized; others derived | identity $\iota$ = a channel allocated and closed in the intent commit |
| SEL11 Workspace, scopes, W0–W3, $H_{\mathrm{scope}}$, SEL-6 | S + X | SEL-6 mechanized for committed results | scopes as path prefixes × mode; fail-closed; storage is $H_W$ |
| SEL12 attachment, Sandbox, $H_K$, $H_S$, SEL-8 | S + X | derived; external | the sandbox runtime is configured only with credentials read in attach replies; **no physical isolation claimed** for the local runtime |
| SEL13 Agent A1–A3, SEL-5, SEL-10 | S + P | SEL-10.1 mechanized; others derived | the harness adapter is $\mathcal F_A$; the library gives the A1/A2 bookkeeping |
| SEL14 pure Agent, Pu1, $H_{\mathrm{pure}}$, SEL-19 | S | external | the standard Agent takes no external input and its Worker calls nothing but the Engine |
| SEL15 descriptions, $H_{\mathrm{ops}}$, MCP adapter, file interface, SEL-20 | S + X | SEL-20 derived | described Tools check $\mathrm{In}_o$ / $\mathrm{Out}_o$ on every accepted call and result |
| SEL16 Model and Tool patterns | S | derived | long-lived Model service invoked by keyed calls (the S5-G pattern) |
| SEL17 optional execution patterns | S | optional | the standard Agent follows $P_{\mathrm{step}}$ and $P_{\mathrm{act}}$; nothing depends on it |
| SEL18 standard configuration | C/S | derived | `entelia_core.bootstrap.configure()` builds it by ordinary commits from `{u, Root}` |
| SEL19 confinement, SEL-21 | S | mechanized, conditional | a run check, not a runtime mechanism |
| SEL21.4 authorized observation | S + P | mechanized on U's history | the gateway shows only `Visible` items, read from committed data |
| SEL23 Example System | P | design goals | only the slices the acceptance runs need |

## 3. Findings and decisions

### 3.1 Findings against the Milestone 1 implementation

1. **No Engine change is needed for any SEL contract.** Every standard program is a Standard
   Program over the existing Engine API and SDK (checked item by item in §2). The two server
   additions of [`user-api.md`](user-api.md) §2 are interface reads and an access-control scope of the
   existing External and Admin APIs; neither touches `entelia-engine`.
2. **K4 egress by observing committed data is missing from the External API.** Milestone 1's
   User witness posted outputs, which are lost when the right ends before the post, so its tests
   read `u`'s answers through admin inspection (`core-realization.md` §3, row User). SEL7.3 requires
   user-visible results to come from committed data, never from a Worker's memory, and SEL21.4
   requires the deployment to reveal only `Visible` items. Admin inspection is not a user-facing
   path. Decision **G1**: a read-only `GET /v1/external/{alias}/data` on the alias credential
   (`user-api.md` §2.1). It is K4's egress, not a new semantics; a later restore can roll observed
   data back, as K4 says.
3. **Exposure of executors created at run time needs a narrower credential than admin.** A
   Session's User executor is created by ordinary commits and must then be exposed (K4: exposure
   is configuration). Only the admin credential can bind aliases today, and it also restores and
   revokes. Decision **G2**: an `exposure` credential whose only operation binds a free alias to an
   executor under its current right (`user-api.md` §2.2), held by the Workers that host exposed
   programs; never rebinding, unbinding or listing.
4. **One envelope** (`programs.md` §2) satisfies both Core's `ans` and SEL's keyed calls.
5. **Witnesses are not production code.** The Milestone 1 witnesses (`tests/system/witnesses.py`)
   and the Lean witnesses fix choices that are conditions on themselves only (`sel.md` SEL21.3:
   one transition per commit, FIFO intake, ignoring as refusal, `Cleared`). The production library
   is written against the contracts and reuses no witness protocol; the witnesses stay as tests.

### 3.2 Decisions (proposed for approval)

| # | Decision | Why |
|---|---|---|
| D1 | Production libraries are a separate Python distribution **`entelia-sel`** (`programs/python/`), depending only on the SDK `entelia`; packages `entelia_std.protocol`, `.core`, `.sel`, `.sel.adapters`, `.gateway` | the SDK stays program-agnostic (`overview.md` §3); Core and SEL are replaceable programs; no dependency on `entelia-app` or Worker identity |
| D2 | **One message envelope** for every request of a standard program: `call(κ, q)` and `reply(κ, q, out)` with `out ∈ {ok(r), refused(why), uncertain}`; the reply carries its request | Core's `ans` is then a function of the reply alone (X1), and SEL3's keyed grounding holds per key; refusals are never ok-replies, so grounding constrains only what it should |
| D3 | Deterministic CBOR (`architecture.md` §3.7), maps with text keys, endpoint references `Endpoint.to_json()`, typed state `{"type", "state"}` | already normative for program data |
| D4 | One registry program (Core Generic Registry + SEL5 protocols); Root is its instance with `Mgmt = {e₀⁻}`, `Fwd = ⊥`, no members, no migration | `sel.md` SEL5.2: "No other registry type exists" |
| D5 | `Auth`, `Allow`, the credential vault, models, MCP servers, workspace storage and sandbox runtimes are **adapters** (Python protocols) evaluated in Compute; the library ships one local implementation of each for development and tests | C3.7; SEL is contracts, not implementations |
| D6 | The user-facing **gateway** (`entelia_std.gateway`) is a deployment component outside the model: it authenticates users, submits inputs to User executors through the External API, and serves `Visible` items read from committed data (G1). It never commits and never uses the Admin API for observation | K4 ("may host it in a gateway"), SEL7.3 egress, SEL21.4 |
| D7 | Secrets never enter committed data or the inbox: the gateway exchanges a user's credential for a short-lived signed **ingress assertion** bound to one session; U commits the verified principal, never the assertion | `security.md` §2 ($H_{\mathrm{cred}}$) |
| D8 | $H_{\mathrm{NR}}$ is implemented in the Tool program: an intent records the right `x` of its introducing commit; the external call happens only in a later commit of that same activation | `programs.md` §5; rights are never reissued (D-2) |
| D9 | The standard Agent is pure (SEL14) and step-local ($P_{\mathrm{step}}$); its harness is an adapter $(h,\iota)\mapsto(h',o)$; the library's default harness is a model-driven tool loop | SEL13–SEL17 |
| D10 | Phase order of `milestone-2.md`, with Auth relations moved before the User executor and the Tool base before the standard registry's keyed protocols | §4 dependency analysis |

### 3.3 Open questions for the maintainer

1. **G1 and G2** (server additions, `user-api.md` §2). Alternative to G1: Worker-posted outputs
   filtered by the gateway (no server change, but restores are invisible and an output can be lost).
   Alternative to G2: the gateway holds the admin credential (rejected here: it can restore).
2. **Gateway placement.** Alias tokens are files the server reads per request
   (`architecture.md` §3.11), so the gateway writes them and runs where the server's token
   directory is. Remote gateways would need token provisioning through an API; deferred.
3. **Real model and MCP servers.** The library ships the adapter interfaces, a deterministic model
   for tests, and an MCP stdio client tested against a small local MCP server. A hosted LLM adapter
   is product work (the app milestone).

## 4. Dependency order of the contracts

```
SDK (C9) ── protocol envelope (D2) ── Core: Provider ── Registry/Root ── environments ── bootstrap
                    │                                        │
                    └─ SEL3 calls ── SEL4 Tool ──────────────┼─ SEL5 standard registry, SEL8 listing
                                         │                   └─ SEL6 configured provider
                    SEL2 Auth/Allow (adapters) ── SEL9 Auth Service
                                         └─ SEL7 Session Provider, User executor ── gateway (G1, G2)
                                                   └─ SEL10 User Interaction
                         SEL11 Workspace ── SEL12 Sandbox ── SEL15 descriptions, MCP, file interface
                                                   └─ SEL13/14 Agent ── SEL18 standard configuration
                                                                     └─ SEL19 confinement (run check)
```

The Tool base (SEL4) precedes the standard registry's keyed protocols because `resolve`, `list` and
the Auth Service are keyed calls grounded the same way; the Auth relations (SEL2) precede the User
executor because ingress needs them. `milestone-2.md` follows this order.

## 5. Notes for the formal maintainers (no change requested)

1. `sel.md` SEL-5 cites `state_follows_graph`, the 0.0.2 agent model's name; here P-2 is
   `history_follows_graph` / `expansion_follows_graph`.
2. `core.md` C12.3's table says `observed_ownership` is applied in run C; no run applies it.
3. SEL22.1 S5-B asks for E0 or E2 and only E0 is run; S5-D shows a wrong target, not a wrong
   action (both disclosed in SEL22.2).
4. The release notes count `Runs/ExternalAuthorization.lean`, which has no transition sequence,
   among 17 realization runs.
5. SEL11: stray space in "not the workspace .".
