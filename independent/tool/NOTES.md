# indep.notes: where tool.md Part I was not enough

Written from `docs/spec/executors/tool.md` Part I, `README.md`, `docs/operations/`, `tests/contract/` and the Entelia
SDK only (no `std/`, `packages/`, `conformance/`). Each item: what was missing, what this Tool does. **B** marks the
three small omissions written into tool.md Part I on this branch; **C** is open.

## A. Contract defect (needs a decision; the Agent was not changed)

- **A1. A Tool bound as `tools.<name>` is never shown to the Model.** agent.md I.4.7: "`tools.<name>` → the binding of
  the role `<name>`; its tool entries, if any, from `descs.<name>`"; I.4.5 says a session's `descs` may carry the
  `{tools: [ToolEntry]}` offer document. Observed (composed test, std.agent unchanged): the end is bound as
  `listing:notes`, the Agent asks only `describe`, never `list`, and the Model sees no tool. Tried `descs.notes` as
  `{offer: {tools}}`, `{tools}` and `{operations}` (the Registry-candidate form, I.1.1), with the Tool's own
  `describe.offer` present each time. The only way left would be to turn the Tool into an MCP-like listing source (one
  `invoke` operation and a `describe.listing` rule), reshaping the Tool to fit the Agent. Either agent.md I.4.5/I.4.7
  must say that a `tools.<name>` end is a listing source needing a rule (and how a Tool with plain operations
  publishes one), or the Agent must register `descs.<name>`'s entries for a plain role. The shape of `descs.<name>`
  is also unstated. `test_general_agent_calls_the_tool_through_a_session_binding` is a strict xfail until then.

## B. Fixed in Part I (small omissions)

- **B1. The `Stop` notice's wire form and what follows.** §8 names `stop`/`Stop` but no message; README §6 neither
  (`tests/contract` uses `{"p": "stop"}`). Nothing said that new calls are then `refused(ending)` (not in §5's table),
  nor whether a Tool with unsettled calls may end. This Tool: `{"p": "stop"}` on the creator's end only; `ending` for
  new calls; settlement stays served; it ends only once nothing is unsettled (README §5 question 5), giving every end
  back. *For review (execution semantics):* "an unsettled call keeps the Tool".
- **B2. What `resolver`'s `ep` names.** README §6 says a lending service "transfers the new end"; with the SDK's
  `duplicate` the asker owns its end of the new channel directly. `ep` is the asker's own end.
- **B3. `reconcile` of a call already settled** had no refusal. This Tool: `already_resolved` with the `resolution`.

## C. Open (this Tool's choices, recorded)

- **C1. Refusal detail forms.** §5 writes `disallowed: <why>` and `refused("resolved: not_happened")` as text, while
  the G1 ruling (`tests/contract/GAPS.md`) moves details into `{"why": name, ...}`. Followed §5 literally (text); the
  map form needs field names for `<why>` and for the disposition, which Part I does not give.
- **C2. Effect-free operations under `nonrepeatable`.** "No per-operation class" and README §4 ("a nonrepeatable
  Workspace records an intent before reads too") mean get/list also go through intent and may answer `uncertain`
  (closed by `not_happened`, basis `no_effect`). §9 refuses only "a new call that may have an effect", so effect-free
  uncertain calls can push an end past 64. This Tool counts them but does not refuse get/list at the bound.
- **C3. `check_effect` basis `reconciled`.** §4.2: these operations invoke nothing outside except `reconcile`, and
  `reconcile` records the resolution itself; so `check_effect` can answer `reconciled` only from a backend answer a
  Tool kept without recording it. Not offered.
- **C4. `retain_results` and `result`.** An `uncertain` call has no result the Tool got; what "kept" means for basis
  `statement` is unclear. `retain_results: false`.
- **C5. `timed` for a Tool with no timed duty.** Is `effect_deadline_ms` (a backend deadline, not a wait) a timed
  setting (README §8b)? `timed: {}`; the deadline is in `effects`.
- **C6. Who may stop the Tool, which ends carry calls.** §2-§3 leave both to "the executor's own specification": no
  management end in Part I, and nothing on what a plain duplicate carries beyond "another end". This Tool: creation
  names `manage`; `ends: "open"` (every end calls) or `"bound"` (only named and narrowed ends; a duplicate is
  `unbound`). In `open` mode a duplicate of a narrowed end carries everything (`describe.ends` says which mode).
- **C7. Text keys are never released.** `release {below}` covers integer keys; a recorded answer under a text key
  leaves only when its end is given back.
- **C8. `too_large` has no number.** Chosen: a value over 16 KiB, or a request over 20 KiB.
- **C9. Initialization and hosting (SDK, not Part I).** No initialization descriptor (programmatic initialization only,
  so a creator needs the code). A package naming no Worker runtime cannot share a Worker with SEL's packages
  (`packages.hosted` refuses mixed runtimes): it runs on a Worker of its own. SEL's effect ledger (Worker configuration)
  is not used; this Tool keeps its reservation ledger in its own store.
- **C10. The deadline fence's trust boundary.** The store checks the deadline under its write lock and `reconcile` takes
  that lock, so `not_happened` after the deadline holds on one machine's clock (§9: kept by this Tool's code).
- **C11. No SEL Tool to compare with.** tool.md Part II's reference `Tool` is not a creatable type, so the contract
  tests run against this implementation only.
