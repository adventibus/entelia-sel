# Contract test gaps

Places where Part I of `docs/spec/executors/*.md` is silent or ambiguous, or where SEL disagrees with it. Each
test is written from the spec; an `xfail(strict=True)` marks only a real spec/SEL disagreement (G4, G6, G7).

## Ambiguities in Part I (the tests accept every reading, and say which)

- **G1, refusal wire form.** README §5 / workspace.md §5: "A refusal is a reason name, then a typed detail"
  (`version_conflict {version}`, `wrong_order {next}`, `out_of_scope {prefix}`), with no encoding. SEL sends a bare
  string (`"read_only"`, also `"unsupported_policy: connection"`) or `{"why": name, ...detail}`. The second form
  collides with details whose own field is named `why` (sandbox `not_attachable {why}`). `contract_forms.reason`
  reads both.
- **G2, `write_part.data` encoding.** workspace.md §4.2 names `data` without an encoding; programs.md §10.1 and every
  other byte field use base64. The tests send base64.
- **G3, how `respond` names ι.** interaction.md §4.6: `respond {iota, request, answer, principal}` "naming ι", and
  programs.md §9 "naming ι", without the form. Only the channel's name (`{"alloc": ...}`, the form `resolved {iota}`
  echoes) is accepted by SEL; either endpoint reference (`{chan, sign}`) is silently counted as stray. The tests
  use the channel name.
- **G5, `/.entelia` in listings.** workspace.md §9 hides `/.entelia-resource` and `/.entelia/uploads`, not `/.entelia`.
  SEL lists `.entelia` at the root. The test allows it, but not the staging place inside it.
- **G8, MCP `digest` form.** mcp.md names the listing `digest` without saying whether it carries a `sha256:` prefix
  or which canonical JSON it hashes. The test strips a prefix and compares with canonical JSON.

## Disagreements (strict xfail)

- **G4, auth `describe.timed`.** auth.md §4 (`describe`): `timed: {end_retry_ms, operator_recheck_ms}`. SEL adds
  `adopt_ms` (which model.md §4 and mcp.md §4.1 do list for their own `timed`). Either auth.md misses it or SEL
  shows too much. `test_contract_auth.py::test_describe_timed_is_the_two_settings`.
- **G6, MCP `describe.timed`.** mcp.md §4.1 [v0.1]: "`timed`: the shared adoption setting `adopt_ms`". SEL's
  `describe` has no `timed`. `test_contract_mcp.py::test_describe_has_timed`.
- **G7, polling a returned end's run.** sandbox.md §2-§3: the management end may "see, `poll` and `cancel` every
  command"; §9: "the last 256 ended commands are kept". After the execution end that started a background run is
  given back, SEL answers the management end's `poll` with `unknown_run`, so the cancellation of §2 ("background runs
  started through a returned execution end are cancelled") cannot be observed.
  `test_contract_sandbox.py::test_background_run_of_a_returned_end_is_cancelled`.

## Configuration found only by trial (not a spec gap, recorded for an independent implementation)

- Sandbox creation needs `connection: null` with `mode: standalone` (sandbox.md Part II §4 "null iff standalone");
  otherwise every operation is refused `unsupported_policy`.
