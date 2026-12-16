# Production contract table (F-03)

**Pinned to:** `entelia-formal` `v0.1.2` (`1912d7b`, final release of 2026-12-16): `spec/sel.md` and
`lean/Entelia/SEL/`. Moved on 2026-12-16 from the preliminary release `a2ff65c`, which
`1912d7b` replaces: the SEL10, SEL11, SEL-6 and SEL-18 contracts change, so those two rows do; every
other contract of this table is unchanged. Directive F.7 G0, item F-03.
Written 2026-12-16. Update this table when the pin moves, and only then.

## How to read the table

Each row is one contract that the production release relies on. The columns are:
- **Lean:** the definitions and theorem in Formal at the pin.
- **Component:** the SEL part responsible for keeping the contract.
- **Allowed / forbidden:** the transitions the contract permits and the ones it rules out.
- **Hypotheses:** what the contract assumes from outside the Engine.
- **Code:** where it is implemented.
- **Checker:** the conformance function in `conformance/src/entelia_conformance/checks.py`.
- **Tests:** the tests that exercise it.

The **Status** column uses these values:
- **ok:** the implementation and an independent check agree with Formal at the pin.
- **defect:** the implementation, the checker, or both, disagree with Formal. The defect is
  covered by an `xfail(strict=True)` test in `tests/test_contract_regressions.py`.
- **gap:** no committed-history checker exists. The contract is covered only by program-level
  tests or e2e tests. Each gap is a G2 C-04 item.

The table covers every SEL statement and contract. Contracts outside production scope are marked
"not relied on".

## 1. Calls and Tools (SEL3, SEL4)

| Contract | Lean (v0.1.2) | Component | Allowed / forbidden | Hypotheses | Code | Checker | Tests | Status |
|---|---|---|---|---|---|---|---|---|
| SEL3 keyed call, caller discipline (one request per key on a channel) | `Call.Protocol`, `KeyedGrounded`; SEL-4 `call_correspondence` | every caller (Agent, Session `Caller`, Core) | allowed: a reply matched to a call by key; forbidden: one key with two requests on one channel | — | `std/src/entelia_std/fragments.py` (`Caller`), `protocol.py` | none | `test_agent.py`, `test_core_construction.py` | gap |
| SEL3 release (`Call.Release`) | `Call.Release`; `Tool.ReleaseBound`, `releaseBound_monotone`, `releaseBound_grounded` | the caller writes it; the Tool reads it | allowed: `release(b)` after the caller's keys below `b` are settled and read; the bound only rises, and only by a release it reads; forbidden: a bound that falls, or rises with no release read | — | `protocol.py` (`Release`), Agent `shared.py` | `tool_records` (bound) | `test_checks.py::test_tool_records_enforce_the_release_rule_exactly`, `test_agent.py::test_the_agent_releases_settled_keys…` | ok |
| **SEL4 T0, record retention** | `Tool.RecordMonotone`, `Tool.Blocked`, `blocked_forward`, `removed_next`; SEL-3 `tool_record_correctness` | `std/.../tool.py` `Tool` fragment (every Tool) | allowed: `intent(q) → done(q,r)`; `done` removed when its key is released or its end's channel is closed; forbidden: **removing `intent`** (SEL's `intent` and `uncertain`) by release or close; a new entry for a released key; a new entry after the end's channel closed; a changed request | $H_{\mathcal F_T}$, $H_{\mathrm{NR}}$ | `tool.py` `take_release` (~152–163), `released_call`, `take_call` | `tool_records` | `test_contract_regressions.py` SEL-01 tests (5, unmarked) | **SEL-01 fixed** (2026-12-16): `take_release` removes only `done` (its declared moves allow only `done → ABSENT`); `tool_records` reports an `intent` or `uncertain` removed by a release as `[tool/unsettled-removed]`. A `done` entry that settles below the bound after the release stays until a later release or the T0″ reclamation |
| SEL4 T0″, closed ends | `Tool.ClosesChannel`, `Tool.ClosedBy`, `close_realized_actual`, `closed_not_held_run`; SEL-3 item 7 | `Tool` fragment | allowed: drop a closed end's `done` entries and its bound; forbidden: drop its `intent`s; any new entry for that end | — | not implemented (`Forgets` forgets bindings, not records) | none | none | gap: the T0″ reclamation is not built (F.6, L-02) |
| SEL4 T1, grounded replies | `Tool.RepliesGrounded`, `Tool.RecordedResult` | `Tool` | allowed: `reply(κ, ok(r))` only with `rec = done(q,r)` at the end of the commit, and repeated only with the same `r`; forbidden: anything else | — | `tool.py` `done`, `answer`, `repeat` | none | `test_tool_construction.py` | gap |
| SEL4 T2, result introduction | `Tool.ResultIntroduced` | `Tool` | allowed: `done` only from no entry (the repeatable classes) or from `intent(q)` (the non-repeatable class), with $(s,q,s',r)\in\mathcal F_T$; forbidden: replacing a `done` | $H_{\mathcal F_T}$ | `tool.py` invocation edges | `tool_records` (entered as intent; done never changes) | `test_checks.py::test_tool_records` | ok, as far as committed data shows |
| SEL4 T3, uncertain only when uncertain | `Tool.UncertainJustified` | `Tool` | allowed: `reply(κ, uncertain)` only while `rec = intent`; forbidden: `uncertain` for a key that has no intent | $H_{\mathrm{NR}}$ | `tool.py` `invoke_intent`, `repeat` | none | `test_tool_construction.py::test_a_replaced_worker_never_invokes_an_earlier_intent` | gap |
| SEL4 $H_{\mathrm{NR}}$ (Worker side) | hypothesis, no Lean statement | the Worker runtime | allowed: invoke only in the activation that introduced the intent, at most once, never after the activation ended | external | `std/.../runtime.py` (`once`, `activation_live`) | — | `test_tool_contract.py` | ok (hypothesis, tested) |

| **SEL4 $H_{\mathrm{NR}}$, $H_{\mathcal F_T}$ across a restore** (external-effects.md, SEL-04) | hypotheses, no Lean statement: Formal's record goes back with the state, the world does not | the Tool runtime and the pool's effect ledger | allowed: an external invocation after its durable reservation, further attempts by class; `not_happened` on evidence of the backend; forbidden: any invocation without a usable ledger; a second attempt of a non-repeatable `call_id`; a resolution no Agent committed; `abandoned` from a missing record | one host, one ledger per pool; the ledger and its head file are not both put back to one earlier moment (a disk snapshot) without the operator's `recover`; a backend keeps the `effect_deadline_ms` and `dedup_ttl_ms` stated for it | `std/.../effects.py`, `effects_admin.py`, `tool.py`; Agent `resolution.py` | `effects.ledger` (the five rules, each mutation detected) | `test_effect_ledger.py`, `test_effect_tools.py`, `test_effect_resolution.py`, `test_external_effects.py`, `test_checks.py` | ok (hypothesis, tested and checked); no proof |

## 2. Environment, registry, provisioning (SEL5, SEL6)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL5.2 registry contract, SEL-14 admin authority provenance | `StandardRegistry.Contract`, `admin_authority_provenance` | Core registry | `packages/core/.../registry.py` | `registered_members` | ok |
| SEL5.3 resolution, SEL-11 | `ForwardWrite`, `forward_nonbranching`, `forwarding_chain_bounded` | Core registry | `registry.py` | `acyclic` (SEL-A, optional) | gap for (a)–(e); SEL-A ok |
| SEL5.4 member record, SEL-12 | `MemberRecordGrounding` | Core registry | `registry.py` | `member_records` | ok |
| SEL5.5 member migration, SEL-13 | `MigrationTransfer`, `AttachGrounding` | Core registry | `registry.py` | none | gap |
| SEL6 configured provisioning, SEL-9 | `ConfiguredProvider`, `provisioning_correctness`, `child_counterparts` | Core provider, configurator | `provider.py`, `configurator.py` | `table_granted` | ok |
| SEL7.2 Session provisioning, SEL-1 | `SessionProvider.prov`, `provisioning_correctness` | Session Provider | `packages/session/.../provider.py` | `table_granted` | ok |

## 3. Session and the User executor (SEL7.3)

| Contract | Lean (v0.1.2) | Component | Allowed / forbidden | Hypotheses | Code | Checker | Tests | Status |
|---|---|---|---|---|---|---|---|---|
| Principal binding, SEL-2 for U | `BoundAuthorized`, `authorized_of_boundAuthorized` | User executor, gateway | allowed: inputs whose assertion verifies for the principal or a covering delegation; forbidden: anything else committed | VerifiedAuth (assertion keys) | `user.py` `take_input`, `admitted` | `ingress` (Allow, delegation) | `test_session_construction.py`, `test_oidc.py` | ok |
| **I0, retention and retirement** | `UserExecutor` (`retired`, `acknowledged`, `acknowledges`), `RecordMonotone`, `retired_never_dispatched`; SEL-16 (i). `RetireBound` (one bound for all keys) does not apply to the lane construction | User executor | allowed: `Accepted → Dispatched` for the same request; removing an entry with its key retired; forbidden: retirement except in a commit that **records** an authorized acknowledgement input that is new to the view; a new entry for a retired key; a dispatch of a retired key | acknowledgement authenticity: External Authorization | `user.py` `release` (~67–82), `take_input` (~216–228) | `ingress` | `test_contract_regressions.py` SEL-02 and acknowledgement tests | **defect SEL-02**: (a) the release is not recorded, so retirement is not grounded, and `ingress` does not ask for grounding; (b) the identity is `key` while retirement goes by `seq`, so one `seq` can hold two entries and unsequenced entries are never retired; `ingress` checks neither |
| I1, dispatch from acceptance; SEL-16 (ii)–(iii) | `DispatchFromAcceptance`, `DispatchIn`; `ingress_record_correctness` | User executor | allowed: one dispatch per key, in the commit that introduces `Dispatched` | — | `user.py` dispatch rules | `ingress` (`_dispatch`) | `test_checks.py::test_ingress` | ok per key; **the key changes to `seq` under SEL-02** |
| I2, retries and conflict; SEL-16 (iv) | `UserExecutor.Contract` | User executor, gateway | allowed: the same key with an equal request is answered from the record; the same key with another request is a conflict and writes nothing | — | `user.py` (~235–238), `gateway.py` `get_request` | none for conflicts | `test_session_construction.py::test_ingress_record_conflict_and_bad_requests` | **defect SEL-02**: done per `key`, not per `(session, seq)` |
| I3, keyed lookups | SEL-4 | User executor | allowed: a lookup that U needs is a keyed call under the caller discipline | — | `user.py` `Caller.send` | none | — | gap |
| I4, principal stable, delegations granted | `PrincipalStable`, `DelegationsGranted` | User executor | forbidden: a changed principal or alias; a delegation that no admitted delegate request added | — | `user.py` | `ingress` | `test_checks.py::test_ingress` | ok |
| SEL-15, delivery conditional on a read | `ConditionalDelivery` | User executor | — | — | `user.py` | `session_flows` (with SEL-21) | `test_checks.py` | ok |
| Egress, results grounded | `TaskResults`, `ResultsGrounded`, `Visible` | gateway | — | — | `gateway.py` `get_request` (reads the committed record) | none | `test_user_api.py` | gap: a result may go only with its retired key, and a retired key takes no new result (SEL-02 gives the key its retirement); no checker or test yet |

## 4. Services (SEL8–SEL12, SEL15)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL8 listing, SEL-7 | `Describing.ListingContract`, `TableAgrees` | Core registry | `registry.py` | none | gap |
| SEL9 Auth answers, SEL-17 | `Auth.Sound`, `ToolWitness.authorized_sound` | Auth package | `packages/auth/...` | none | gap; T0 at the Tool base is **SEL-01** |
| SEL10 User Interaction, SEL-18 | `UserInteractionService`, `IdentityAllocated`, `IdentityInjective`, `KeptWithEntry`, `ResponseAdmitted`, `interaction_correctness`, `delegated_response_grounding`, `delegated_response_authorized`, `observed_resolution` | Interaction package, U (`respond`) | `packages/interaction/...`, `user.py` (`respond`) | none | gap; T0 is **SEL-01**; the `respond` identity is **SEL-02**; the lifecycle is SEL-03 (G3), **not yet checked against the final contracts**: the identity and responder go with the released entry, no separate status |
| SEL11 Workspace W0–W3, SEL-6, SEL-8 | `Workspace.ScopeRecordKept`, `NarrowingIntroduced`, `OperationsWithinScope`, `scope_attenuation` | Workspace package | `packages/workspace/...` | none | gap; T0 is **SEL-01**; W0 now lets a scope go once its channel is closed and sets none for a channel closed earlier, **not yet checked** |
| SEL12 Sandbox and attachment | SEL4 with the SEL12 clauses | Sandbox package | `packages/sandbox/...` | none | gap; T0 is **SEL-01** |
| SEL15 description soundness, SEL-20 | `Operations.Sound` | every Tool | `scripts/descriptors.py` | `declared_contracts` | ok |

## 5. Agent and confinement (SEL13, SEL14, SEL19)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL13 A1–A2, SEL-5 | `Agent.Contract`, `Agent.AdvanceOrStutter`, `Agent.TaskRepliesGrounded` | Agent package | `packages/agent/...` | none | gap |
| SEL13 A3, caller discipline | SEL-4 | Agent | `shared.py`, `invocation.py` | none | gap |
| SEL13 restoration by a commit | A1, unchanged | Agent | `context.py` | — | not used in production |
| SEL14 pure Agent, SEL-19 | hypotheses Pu1, $H_{\mathrm{pure}}$, $H_{\mathrm{svc}}$ | — | — | — | not relied on |
| SEL19 confinement, SEL-21 | `CapabilityFlow`, `capability_flow` | every package | — | `confinement`, `session_flows` | ok |

## 6. External hypotheses the release relies on (F-04 input)

- $H_{\mathcal F_T}$: a Tool's external function behaves as declared. For the `deduplicated`
  class, this includes that the external service honours the idempotency key.
- $H_{\mathrm{NR}}$: a Worker invokes a non-repeatable Tool only in the introducing activation,
  at most once.
- VerifiedAuth and External Authorization: assertions and acknowledgements are genuine.
- $H_{\mathrm{scope}}$ and $H_W$: the Workspace backend enforces the scopes.
- $H_{\mathrm{auth}}$: the Auth backend answers soundly.
- Formal 0.1.2 limitation: a released key's unsettled `intent` is kept. Reclaiming it needs a
  contract that is not in 0.1.2. Production keeps such intents; an operator's resolution (SEL-04,
  implemented) settles the effect, and does not remove the entry.

## 7. Summary at the pin

- **Defects:** two found; one fixed.
  - SEL-01: T0, implementation and checker — **fixed** 2026-12-16; its tests are guards now.
  - SEL-02: I0 and I2, implementation, checker and gateway, covered by failing tests. Its
    construction is `docs/spec/proposals/request-identity.md`, revision 5 (R0–R8 and R10
    approved; R9 corrected in revision 5).
- **Gaps:** contracts with no committed-history checker. They are the G2 C-04 work list: T1, T3,
  T0″, SEL-11 (a)–(e), SEL-13, I3, egress, SEL8–SEL12, and SEL13 A1–A3.
- **Unbuilt:** T0″ reclamation.
