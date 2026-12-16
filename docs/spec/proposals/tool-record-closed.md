# Proposal: reclaiming the Tool record of closed ends (SEL4 T0″)

Status: **proposed 2026-12-15 for the user's approval; nothing is implemented.** It amends SEL4
T0′ (`tool-record-release.md`, approved 2026-12-14) and its conformance checker (`tool_records`).
The Lean draft for entelia-formal is `ToolClosed.lean` beside this file. It builds on
`ToolRelease.lean` and changes nothing that exists.

## 1. The problem

T0′ lets a Tool drop an entry only below its end's release bound `low`, and it never drops a
bound. Every caller end that ever reached a Tool therefore leaves its `low` row and its entries
above `low` in the Tool's state for good. That is at most `RELEASE_EVERY` (8) entries and one row
per end. Every Agent, every subagent and every session makes such ends toward the Model, the
Workspace, Auth, the MCP service and the Sandbox (state-lifecycle.md row 2). Since sessions now
end (2026-12-15), the ends close, but these rows stay. The shared services' state, and with it
every journal record that carries it, grows with the number of sessions ever run.

## 2. Construction

A caller end `c̄` is **closed** once its channel has been closed. Under CEM a closed channel is
gone, and its name is never reused, so no message can be read through `c̄` again. The standard
`Returned` closes a channel only when both ends are the Tool's, nothing is unread and no entry of
the end is unsettled.

**T0″, replacing T0′.**
- For an end whose channel is still open, T0′ unchanged.
- For a closed end `c̄`:
  1. its settled entries (`done`) may be removed; an `intent` is never removed (its effect is not
     yet known);
  2. its `low` may be removed (it never changes otherwise);
  3. no entry is created for `c̄`, and no entry of `c̄` becomes another.

**SEL4 T1–T3, SEL19 and SEL-21** are unchanged:
- **T1:** a reply was grounded in its own commit, and the retained history still holds that commit.
- **T2:** nothing is ever created for a closed end, so no key of it runs again
  (`no_entry_created_after_close`).
- **T3:** an `intent` is never removed (`intent_kept_after_close`).

## 3. Proof obligations, for entelia-formal

- (a) For an end never closed, T0″ is T0′ (`releasing_of_never_closed`, proved in the draft).
- (b) No entry is created after the close (proved in the draft).
- (c) An `intent` is never removed (proved in the draft).
- (d) CEM: no read through an end after its channel's close, and channel names are never reused.
  This is needed to show that T0″ loses nothing a later commit could ask for. It is stated by the
  CEM channel laws; the link to SEL is the obligation for entelia-formal.

## 4. What changes if approved

| Where | Change |
|---|---|
| entelia-formal `SEL/Tool*.lean` | `ToolClosed.lean`: `RecordMonotoneClosing`, (a)–(d) |
| entelia-std `Tool` | a transition removing a closed end's settled entries and `low` row: the end is not in the view, and no `work`, `calls` or `answers` names it |
| conformance `tool_records` | an entry or `low` removed only below `low`, or for an end whose channel the history has closed (a `close` step in a commit up to this one), and then only `done` entries |
| docs | programs.md §5, conformance.md SEL4 row, state-lifecycle.md row 2 |

**Acceptance:**
- After N sessions are created, used and ended, the Model's, Workspace's, Auth's and MCP
  service's records are the same size as before them.
- The scale workload's journal bytes per session stay constant as N grows.
- Negative tests:
  - a removal for an end whose channel is open, and not below `low`, is rejected;
  - an `intent` removed after a close is rejected;
  - an entry created for a closed end is rejected.

## 5. Alternatives rejected

- **Release everything before closing** (the caller sends `release(∞)` before it returns its
  end): it needs no Formal change, but the `low` row stays, so this only bounds the entries,
  not the rows. Every caller would also need it (Agents, U, subagents, the registry).
- **Keep T0′:** the services' records grow with the number of sessions, at about one row and
  a few entries per caller end.
