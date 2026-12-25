# Production contract table (F-03)

**Pinned to:** `entelia-formal` `v0.1.2` (labels of `1912d7b`; the final `b43a0f2` has the same contracts under names, `reports/naming/labels.tsv`): `spec/sel.md` and
`lean/Entelia/SEL/`. Moved on 2026-12-16 from the preliminary release `a2ff65c`, which
`1912d7b` replaces: the SEL10, SEL11, SEL-6 and SEL-18 contracts change, so those two rows do; every
other contract of this table is unchanged. Directive F.7 G0, item F-03.
Written 2026-12-16; statuses brought up to date the same day, when the checkers of the final
contracts were built. Update a status only with the check that shows it.

## How to read the table

Each row is one contract that the production release relies on. The columns are:
- **Lean:** the definitions and theorem in Formal at the pin.
- **Component:** the SEL part responsible for keeping the contract.
- **Allowed / forbidden:** the transitions the contract permits and the ones it rules out.
- **Hypotheses:** what the contract assumes from outside the Engine.
- **Code:** where it is implemented.
- **Checker:** a function of `conformance/src/entelia_conformance/checks.py`, or a contract checker
  `a/b` (rule `b` of contract `a`, in its own module of that package). All run on every deployment
  history; every rule `a/b` has a mutation of a real
  history that it reports, in `tests/test_contract_mutations.py`.
- **Tests:** the tests that exercise it.

The **Status** column uses these values:
- **ok:** the implementation and an independent check agree with Formal at the pin.
- **open:** not shown at the pin. The row says what is missing.

The table covers every SEL statement and contract. Contracts outside production scope are marked
"not relied on".

## 1. Calls and Tools (SEL3, SEL4)

| Contract | Lean (v0.1.2) | Component | Allowed / forbidden | Hypotheses | Code | Checker | Tests | Status |
|---|---|---|---|---|---|---|---|---|
| SEL3 keyed call, caller discipline (one request per key on a channel) | `Call.Protocol`, `KeyedGrounded`; SEL-4 `call_correspondence` | every caller (Agent, Session `Caller`, Core) | allowed: a reply matched to a call by key; forbidden: one key with two requests on one channel | — | `std/src/entelia_std/fragments.py` (`Caller`), `protocol.py` | `caller/key-reused`, `call-released`, `release-unsettled`, `reply-ungrounded`, `call-dropped`, `call-unsent` | `test_contract_mutations.py`, `test_agent.py` | ok |
| SEL3 release (`Call.Release`) | `Call.Release`; `Tool.ReleaseBound`, `releaseBound_monotone`, `releaseBound_grounded` | the caller writes it; the Tool reads it | allowed: `release(b)` after the caller's keys below `b` are settled and read; the bound only rises, and only by a release it reads; forbidden: a bound that falls, or rises with no release read | — | `protocol.py` (`Release`), Agent `shared.py` | `tool_records` (bound), `tool-contract/released-fell`, `released-unread` | `test_checks.py::test_tool_records_enforce_the_release_rule_exactly`, `test_contract_mutations.py` | ok |
| **SEL4 T0, record retention** | `Tool.RecordMonotone`, `Tool.Blocked`, `blocked_forward`, `removed_next`; SEL-3 `tool_record_correctness` | `std/.../tool.py` `Tool` fragment (every Tool) | allowed: `intent(q) → done(q,r)`; `done` removed when its key is released or its end's channel is closed; forbidden: **removing `intent`** (SEL's `intent` and `uncertain`) by release or close; a new entry for a released key; a new entry after the end's channel closed; a changed request | $H_{\mathcal F_T}$, $H_{\mathrm{NR}}$ | `tool.py` `take_release` (~152–163), `released_call`, `take_call` | `tool_records`, `tool-contract/entry-removed`, `intent-removed`, `entry-changed`, `new-entry`, `decode` | `test_contract_regressions.py` SEL-01 tests, `test_contract_mutations.py` | ok (SEL-01 fixed 2026-12-16: a release removes only `done`). A `done` that settles below the bound after the release stays until a later release or its channel closes |
| SEL4 T0″, closed ends | `Tool.ClosesChannel`, `Tool.ClosedBy`, `close_realized_actual`, `closed_not_held_run`; SEL-3 item 7 | `ReturnedEnds` fragment (every Tool) | allowed: drop a closed end's `done` entries and its bound; forbidden: drop its `intent`s; any new entry for that end | — | `tool.py` `ReturnedEnds.close_returned`: in the commit that closes a returned channel, once its results are told (`untold`, as for a release) | `tool-contract/intent-removed`, `new-entry`, `entry-removed`; `tool_records` | `test_tool_construction.py` (closed end, open intent, uncertain), `test_contract_mutations.py`; `test_interaction_lifecycle.py` (an ended asker, the bound over 100 askers, I-11 `ended`) | ok |
| SEL4 T1, grounded replies | `Tool.RepliesGrounded`, `Tool.RecordedResult` | `Tool` | allowed: `reply(κ, ok(r))` only with `rec = done(q,r)` at the end of the commit, and repeated only with the same `r`; forbidden: anything else | — | `tool.py` `done`, `answer`, `repeat` | `tool-contract/reply` | `test_tool_construction.py`, `test_contract_mutations.py` | ok |
| SEL4 T2, result introduction | `Tool.ResultIntroduced` | `Tool` | allowed: `done` only from no entry (the repeatable classes) or from `intent(q)` (the non-repeatable class), with $(s,q,s',r)\in\mathcal F_T$; forbidden: replacing a `done` | $H_{\mathcal F_T}$ | `tool.py` invocation edges | `tool-contract/result`; `tool_records` | `test_checks.py::test_tool_records`, `test_contract_mutations.py` | ok: Sandbox `bind` and `status`, done with no intent, were a defect (fixed 2026-12-16). That a result is in $\mathcal F_T$ is the hypothesis |
| SEL4 T3, uncertain only when uncertain | `Tool.UncertainJustified` | `Tool` | allowed: `reply(κ, uncertain)` only while `rec = intent`; forbidden: `uncertain` for a key that has no intent | $H_{\mathrm{NR}}$ | `tool.py` `invoke_intent`, `repeat` | `tool-contract/uncertain` | `test_tool_construction.py::test_a_replaced_worker_never_invokes_an_earlier_intent`, `test_contract_mutations.py` | ok: an invocation that answered `uncertain` was recorded `done` (fixed 2026-12-16) |
| SEL4 $H_{\mathrm{NR}}$ (Worker side) | hypothesis, no Lean statement | the Worker runtime | allowed: invoke only in the activation that introduced the intent, at most once, never after the activation ended | external | `std/.../runtime.py` (`once`, `activation_live`) | — | `test_tool_contract.py` | ok (hypothesis, tested) |

| **SEL4 $H_{\mathrm{NR}}$, $H_{\mathcal F_T}$ across a restore** (external-effects.md, SEL-04) | hypotheses, no Lean statement: Formal's record goes back with the state, the world does not | the Tool runtime and the pool's effect ledger | allowed: an external invocation after its durable reservation, further attempts by class; `not_happened` on evidence of the backend; forbidden: any invocation without a usable ledger; a second attempt of a non-repeatable `call_id`; a resolution no Agent committed; `abandoned` from a missing record | one host, one ledger per pool; the ledger and its head file are not both put back to one earlier moment (a disk snapshot) without the operator's `recover`; a backend keeps the `effect_deadline_ms` and `dedup_ttl_ms` stated for it | `std/.../effects.py`, `effects_admin.py`, `tool.py`; Agent `resolution.py` | `effects.ledger` (the five rules, each mutation detected) | `test_effect_ledger.py`, `test_effect_tools.py`, `test_effect_resolution.py`, `test_external_effects.py`, `test_effect_bounds.py` (room reserved before an operation starts, results above a bound), `test_checks.py` | ok (hypothesis, tested and checked); no proof |

## 2. Environment, registry, provisioning (SEL5, SEL6)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL5.2 registry contract, SEL-14 admin authority provenance | `StandardRegistry.Contract`, `admin_authority_provenance` | Core registry | `packages/core/.../registry.py` | `registry/admin`, `registry/members`; `registered_members` | ok: a grant was made in a later commit than its read, and `members` could answer a notice of its own commit (fixed 2026-12-16) |
| SEL5.3 resolution, SEL-11 | `ForwardWrite`, `forward_nonbranching`, `forwarding_chain_bounded` | Core registry | `registry.py` | `registry/resolve`, `forward`, `forward-record`, `forward-key`, `chain`; `acyclic` (SEL-A, optional) | ok: forwards and upstream answers went in later commits than their reads (fixed 2026-12-16) |
| SEL5.4 member record, SEL-12 | `MemberRecordGrounding` | Core registry | `registry.py` | `registry/member`, `registry/notice`; `member_records` | ok: a member wrote its notice in the commit that accepted the environment, and a stopping registry gave a member end back in the commit that read its leave (fixed 2026-12-16) |
| SEL5.5 member migration, SEL-13 | `MigrationTransfer`, `AttachGrounding` | Core registry | `registry.py` | `registry/offer`, `consent`, `detach`, `moved`, `member` | ok: `create` could `move` a member end without Detach (now refused) |
| SEL6 configured provisioning, SEL-9 | `ConfiguredProvider`, `provisioning_correctness`, `child_counterparts` | Core provider, configurator | `provider.py`, `configurator.py` | `table_granted` | ok |
| SEL7.2 Session provisioning, SEL-1 | `SessionProvider.prov`, `provisioning_correctness` | Session Provider | `packages/session/.../provider.py` | `table_granted` | ok |

## 3. Session and the User executor (SEL7.3)

| Contract | Lean (v0.1.2) | Component | Allowed / forbidden | Hypotheses | Code | Checker | Tests | Status |
|---|---|---|---|---|---|---|---|---|
| Principal binding, SEL-2 for U | `BoundAuthorized`, `authorized_of_boundAuthorized` | User executor, gateway | allowed: inputs whose assertion verifies for the principal or a covering delegation; forbidden: anything else committed | VerifiedAuth (assertion keys) | `user.py` `take_input`, `admitted` | `ingress` (Allow, delegation) | `test_session_construction.py`, `test_oidc.py` | ok |
| **I0, retention and retirement** | `UserExecutor` (`retired`, `acknowledged`, `acknowledges`), `RecordMonotone`, `retired_never_dispatched`; SEL-16 (i). `RetireBound` (one bound for all keys) does not apply to the lane construction | User executor | allowed: `Accepted → Dispatched` for the same request; removing an entry with its key retired; forbidden: retirement except in a commit that **records** an authorized acknowledgement input that is new to the view; a new entry for a retired key; a dispatch of a retired key | acknowledgement authenticity: External Authorization | `user.py` `release` (~67–82), `take_input` (~216–228) | `ingress` (`counter`, `lane`, `release`, `entry-removed`, `results`), with input evidence | `test_contract_regressions.py` rules 1–9, `test_request_identity.py` | ok: SEL-02 fixed. A request is `(session, seq)` on its user's lane; a release is recorded as who acknowledged, and the checker asks for the input that made it |
| I1, dispatch from acceptance; SEL-16 (ii)–(iii) | `DispatchFromAcceptance`, `DispatchIn`; `ingress_record_correctness` | User executor | allowed: one dispatch per key, in the commit that introduces `Dispatched` | — | `user.py` dispatch rules | `ingress` (`_dispatch`, `existing`) | `test_checks.py::test_dispatch_grounding`, `test_ingress` | ok, per `(session, seq)` |
| I2, retries and conflict; SEL-16 (iv) | `UserExecutor.Contract` | User executor, gateway | allowed: the same key with an equal request is answered from the record; the same key with another request is a conflict and writes nothing | — | `user.py` (~235–238), `gateway.py` `get_request` | `ingress` (`existing`: an entry keeps its request; `placement`) | `test_checks.py::test_ingress`, `test_request_identity.py::test_one_seq_with_other_content_is_a_conflict_whatever_key_it_carries` | ok: SEL-02 fixed. Done per `(session, seq)` |
| I3, keyed lookups | `RoutesFromBindings`; SEL-4 | User executor | allowed: a lookup that U needs is a keyed call under the caller discipline | — | `user.py` `derive`, `open` | `session/binding`; `caller` | `test_contract_mutations.py` | ok: `U` binds no service by name; its binding calls are the keyed `derive`s |
| I4, principal stable, delegations granted | `PrincipalStable`, `DelegationsGranted` | User executor | forbidden: a changed principal or alias; a delegation that no admitted delegate request added | — | `user.py` | `ingress` | `test_checks.py::test_ingress` | ok |
| SEL-15, delivery conditional on a read | `ConditionalDelivery` | User executor | — | — | `user.py` | `session_flows` (with SEL-21) | `test_checks.py` | ok |
| Egress, task results | `TaskResults`, `ResultsGrounded` | User executor | allowed: a result read as the answer to the request's own dispatch, in that commit; forbidden: another one, a changed one, one for a retired number | — | `user.py` `task_done` | `session/result`, `session/result-kept`; `ingress` (`results`) | `test_contract_mutations.py` | ok |
| Egress, results of `respond` | `ResultsGrounded` with the responses of SEL10 | User executor | — | — | `user.py` (`respond`, `own`) | `interaction/result`, `respond`, `responder`, `message` | `test_interaction_lifecycle.py` (I-11), `test_request_identity.py` | ok: a result only for the response dispatched; `U`'s own answers marked `own` (`user-api.md` §3) |
| Egress, observation | `Visible` | gateway | allowed: a recorded item, to the principal or the request's own user; forbidden: anything else | — | `gateway.py` `get_request`, `get_lanes` | none: a read is not a commit (CEM K4), so no history shows who read what | `test_egress.py`: the gateway's answers equal the Lean relation for every user and item, and differ for two wrong gateways | ok |

## 4. Services (SEL8–SEL12, SEL15)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL8 listing, SEL-7 | `Describing.ListingContract`, `TableAgrees` | Core registry | `registry.py` | `registry/list` | ok |
| SEL9 Auth answers, SEL-17 | `Auth.Sound`, `ToolWitness.authorized_sound` | Auth package | `packages/auth/...` | `auth/initial`, `binding`, `credential` | ok, under $H_{\mathrm{auth}}$ |
| SEL10 User Interaction, SEL-18 | `UserInteractionService`, `IdentityAllocated`, `IdentityInjective`, `KeptWithEntry`, `ResponseAdmitted`, `interaction_correctness`, `delegated_response_grounding`, `delegated_response_authorized`, `observed_resolution` | Interaction package, U (`respond`) | `packages/interaction/...`, `user.py` (`respond`) | `interaction` (`identity`, `admitted`, `announced`, `mirror`, `service`, `reclaim`); `tool-contract`, `tool_records` | ok |
| SEL11 Workspace W0–W3, SEL-6, SEL-8 | `Workspace.ScopeRecordKept`, `NarrowingIntroduced`, `OperationsWithinScope`, `scope_attenuation` | Workspace package | `packages/workspace/...` | `workspace/W0/*`, `W1`, `W2`, `W2/told`, `W3` | ok |
| SEL12 Sandbox and attachment | SEL4 with the SEL12 clauses | Sandbox package | `packages/sandbox/...` | `sandbox/bound`, `credential`, `attached`; `tool-contract` | ok, under $H_K$, $H_S$ |
| SEL15 description soundness, SEL-20 | `Operations.Sound` | every Tool | `scripts/descriptors.py` | `declared_contracts` | ok |

## 5. Agent and confinement (SEL13, SEL14, SEL19)

| Contract | Lean | Component | Code | Checker | Status |
|---|---|---|---|---|---|
| SEL13 A1–A2, SEL-5 | `Agent.Contract`, `Agent.AdvanceOrStutter`, `Agent.TaskRepliesGrounded` | Agent package | `packages/agent/...` | `agent/A1/*`, `agent/A2` | ok; which step the harness chooses is $F_A$'s |
| SEL13 A3, caller discipline | SEL-4 | Agent | `shared.py`, `invocation.py` | `caller` | ok |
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

- **Open:** none. Every contract of this table is ok, under the hypotheses of §6.
- **Defects found and fixed:** SEL-01 (T0); SEL-02 (I0, I2); and, by the checkers of the final
  contracts (2026-12-16), T2 and T3 in the Tool and the Sandbox, and the registry's SEL5.2–SEL5.5:
  each is named in its row.
- **Reclaimed:** a closed end's results and bound (T0″), in every Tool, once they are told.
