# Contract test gaps

Places where Part I of `docs/spec/executors/*.md` was silent or ambiguous, or where SEL disagreed with it. All are
resolved (owner's rulings, Phase 3): Part I now says it, SEL does it, and the tests check it strictly (no `xfail`).

- **G1, refusal wire form. Resolved.** README §1 "Refusal form": the reason's name alone as a string when it has no
  detail, `{"why": name, ...detail}` when it has one; no detail field is named `why`, no free text after a name. SEL:
  `P.refused(name, **detail)` / `P.why(...)`, `Rejected(kind, **detail)`; free-text refusals of the six contract
  executors made typed: Sandbox `unsupported_policy {policy}`, `not_attachable {cause}` (was `{why}`; attachment.md,
  sandbox.md), `bad_request {field}`, `limit {name, max}`, `runtime_lost {generation}`, `too_many_runs {max}`,
  `busy {runs}`, `out_of_scope {prefix}`; Model `unsupported {what}`, `rejected {status}`; MCP `invalid_params
  {message}`, `rejected {code}`, `tool_changed {digest}` (`null` when the tool is gone). `contract_forms.reason`
  accepts only the two forms.
- **G2, `write_part.data` encoding. Resolved.** workspace.md §4.2: base64 (RFC 4648 standard alphabet), as every byte
  field; anything else `bad_request {field: "data"}`. SEL already did this.
- **G3, how `respond` names ι. Resolved.** interaction.md §4.4: ι's channel name (`{"alloc": …}` / `{"init": k}`), the
  form `resolved {iota}` echoes; an endpoint reference of ι is told `not_admitted {why: "bad_request"}` (no longer a
  silent stray). SEL: `P.names_end`, `on_respond`. Tests: `test_respond_naming_iota_by_an_end_is_a_bad_request`,
  `tests/test_interaction_executor.py::test_h12_…endpoint_reference…`.
- **G4 / G6, `describe.timed`. Resolved.** README §8b: `timed` lists exactly the timed settings an executor commits,
  `adopt_ms` included where it adopts. auth.md §4: `{end_retry_ms, operator_recheck_ms, adopt_ms}`; mcp.md §4.1:
  `{adopt_ms}`, and SEL's MCP `describe` now has it. Tests: `test_describe_timed_is_exactly_the_committed_settings`,
  `test_describe_has_timed`.
- **G5, `/.entelia` in listings. Resolved.** workspace.md §9: all of `/.entelia` is hidden (never listed or matched,
  `out_of_scope` when named). SEL: `targets.HIDDEN` covers `/.entelia`.
- **G7, polling a returned end's run. Resolved.** sandbox.md §2: a returned execution end's commands stay in the record;
  the management end polls each until it is settled and after, as an ended command kept (§9). SEL: `closed()` no
  longer drops them. Test: `test_background_run_of_a_returned_end_is_cancelled`.
- **G8, MCP `digest` form. Resolved.** mcp.md §4.1: `"sha256:"` + hex SHA-256 of the JCS form of the entry without
  `digest` (SEL already did this); the test requires the prefix.

## Configuration (was found only by trial)

- Sandbox creation: `connection` is `null` exactly when `mode` is `standalone`; otherwise every operation but
  `describe`, `status`, `dispose` is refused `unsupported_policy {policy: "connection"}`. Now in sandbox.md §8
  (Creation).
