# indep.notes: where tool.md Part I was not enough

Written from `docs/spec/executors/tool.md` Part I, `README.md`, `docs/operations/`, `tests/contract/` and the Entelia
SDK only (no `std/`, `packages/`, `conformance/`). Each item: what was missing, what this Tool does. **B** marks the
three small omissions written into tool.md Part I on this branch; **C** is open.

## A. Contract defect (resolved in SEL's Agent)

- **A1. A Tool bound as `tools.<name>` was never shown to the Model. Resolved.** std.agent mapped every non-basic,
  non-MCP name to `listing:<name>` and asked only `describe`. Now (agent.md I.4.5, I.4.7; `flows.role_of`,
  `Agent.on_describe`): `listing:<name>` only for a listing source (`kind: mcp`, or a description carrying a `listing`
  rule); any other `tools.<name>` is `service:<name>`, its entries from its published `describe.offer` (else the
  description's `offer` or `operations`), registered as `<name>__<entry>` with an offer's checks. This Tool unchanged;
  `test_general_agent_calls_the_tool_through_a_session_binding` passes (the Model sees `notes__notes_put`); quick test
  `tests/test_agent.py::test_a_session_service_publishing_its_offer_is_shown_to_the_model_and_called`.

## B. Fixed in Part I (small omissions)

- **B1. The `Stop` notice's wire form and what follows.** §8 names `stop`/`Stop` but no message; README §6 neither
  (`tests/contract` uses `{"p": "stop"}`). Nothing said that new calls are then `refused(ending)` (not in §5's table),
  nor whether a Tool with unsettled calls may end. This Tool: `{"p": "stop"}` on the creator's end only; `ending` for
  new calls; settlement stays served; it ends only once nothing is unsettled (README §5 question 5), giving every end
  back. **Pending owner review (execution semantics):** "an unsettled call keeps the Tool from ending" — left as
  written.
- **B2. What `resolver`'s `ep` names.** README §6 says a lending service "transfers the new end"; with the SDK's
  `duplicate` the asker owns its end of the new channel directly. `ep` is the asker's own end.
- **B3. `reconcile` of a call already settled** had no refusal. This Tool: `already_resolved` with the `resolution`.

## C. Open items, sorted

**Fixed in Part I (plain omissions):**

- **C1. Refusal detail forms. Resolved** by the G1 rulings (README §1, §5; tool.md §5): `disallowed {cause}` →
  `{"why": "disallowed", "cause": <why>}`, `resolved {disposition}` → `{"why": "resolved", "disposition":
  "not_happened"}`. This Tool now sends those forms.
- **C5. `timed` for a Tool with no timed duty. Resolved** (tool.md §4.3, README §8b): `timed` lists exactly the timed
  settings committed, `{}` for none; `effect_deadline_ms` is a backend deadline, stated in `effects`. This Tool's
  `timed: {}` is right.

**Listed for a decision (execution semantics or rights; Part I not changed):**

- **C2. Effect-free operations under `nonrepeatable`** (semantics): whether get/list go through an intent, may be
  `uncertain`, and count toward the 64-call bound of §9.
- **C3. `check_effect` basis `reconciled`** (semantics): when it can be answered if `reconcile` records itself.
- **C4. `retain_results` and the `result` of an `uncertain` call** (semantics): what "kept" means for basis
  `statement`.
- **C6. Who may stop a Tool, which ends carry calls** (rights): no management end in the generic Part I; what a plain
  duplicate carries (`ends: open | bound`) is left to each executor's spec.
- **C7. Text keys are never released** (semantics): `release {below}` covers integer keys only.
- **C8. `too_large` has no stated bound** (contract surface): whether a Tool must publish its size bounds in
  `describe`.

**Not Part I (recorded only):**

- **C9. Initialization and hosting (SDK).** No initialization descriptor; a package naming no Worker runtime cannot share
  a Worker with SEL's packages (`packages.hosted`); the reservation ledger is the Tool's own.
- **C10. The deadline fence's trust boundary.** Held on one machine's clock by this Tool's store lock (§9).
- **C11. No SEL Tool to compare with.** tool.md Part II's reference `Tool` is not a creatable type; the contract tests
  run against this implementation only.
