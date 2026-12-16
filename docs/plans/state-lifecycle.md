# Program working state: growth and reclamation (directive F.1)

An audit of every standard Program's state collections at 79f2b4a (read-only).

For each collection it records:
- what drives its growth;
- what removes entries today;
- the contract any reclamation must keep.

Reclamation is each Program's own construction: its handlers and transitions, never a central
manager. Pending requests, held authority and unsettled external effects are never removed because
they are old.

## Grows without bound today, fastest first

| # | Collection | Growth | Removed today | Contract to keep | Plan |
|---|---|---|---|---|---|
| 1 | SessionState.requests | per user request; holds text, file payloads up to 1 MiB, answer | never | a retry of a key gets the same result (I0–I2); answers are read from here (K4) | per-key acknowledgement by the client (a release watermark per session, as T0′); file payloads never kept after the answer is taken |
| 2 | Tool `record` tail and `low` row of a closed caller end (Model, Workspace, Auth, Sandbox, Interaction) | ≤7 entries + 1 row per closed end, so per task or conversation | never: the caller forgets without a final Release | a released key is refused | once the end is closed (the caller can send nothing more on it), the entries and the row are dead: reclaimed |
| 3 | AdminState.results, AdminState.ends | per operator operation | never | a used key is refused | acknowledgement watermark by the operator |
| 4 | AuthState.bound, WorkspaceState.scopes | per task/open (derive, narrow) | never (KEPT) | binding and scope of a live end | reclaimed when the bound end is closed |
| 5 | SessionState.prompts, InteractionState.ids | per question | never | a late respond gets the resolution; ι never reused | resolved prompts reclaimed at acknowledgement; ι uniqueness by a counter, not a list |
| 6 | ProviderState.record | per provisioned executor | never; ignores Release | no second spawn on a repeated key | T0′ release (a `low` per end), as the Tools |
| 7 | SessionState.conversations; SessionsState.sessions | per open; per session | never | messages to a closed conversation refused; a session id never reused | closed conversations reduced to their id set or a counter; ended sessions to a reuse guard that does not grow (ids from a counter or a digest) |
| 8 | RegistryState.record, retired | per admin register/unregister/create | never | idempotent repeat; retired ends stay owned (spec) | record: T0′ release; retired: kept (spec), bounded by registrations |
| 9 | SessionState.conflicts, delegations; RegistryState.mig; ConfiguratorState.changes; Sandbox runtime.seen/lost | slow | never | — | conflicts: a counter; seen/lost: only entries not yet released, keyed by (end, key); changes: bounded log |

Notes:
- AgentState.uncertain is bounded at 64 but never shrinks. When it is full, the Agent stops
  invoking tools for the rest of its life. Plan: an entry is reclaimed once the user has
  acknowledged it (asked, answered), or archived with the transcript; past the bound, the turn is
  refused with a reason.
- Bounded today: StdState calls, work, answers, released; Agent events (archive before discard),
  inbox, invocations, subagents.

## Tests to add

- A test per row: run the workload that grows the collection, settle it, and assert the state
  returns to its bound.
- The 200-turn measurement (`test_conversations.py`, `ENTELIA_LONG=1`, "OPEN release-blocking")
  becomes a pass line: U's state is constant once turns are acknowledged.

## Retiring a package: three separate operations (directive F.2 #8)

Planned 2026-12-14, built 2026-12-15. Each operation is apart from the others, has its own guard,
and is recorded.

**Superseded 2026-12-16** by `docs/spec/proposals/package-switch.md` revision 2, built as described
in `package-lifecycle.md` §5. The withdrawal is now each Provider's committed policy, received
through its admin end and acknowledged (no lock file read). Uninstall disables the package's
credentials and deletes nothing; it counts no executors, since an executor that waits is listed
`unhostable`. Deleting artifacts is `entelia-packages purge`, inside a quiesced boundary. The text
below records the 2026-12-15 state.

**As built (2026-12-15).** `withdraw {package}` and `allow {package}` are Configurator operations: they mark
the lock entry `withdrawn` (recorded in `changes`). A provider reads the lock its Worker follows
(`package_lock`, the exported lock) and refuses `prov` of a withdrawn package's types `withdrawn`.
An unreadable lock refuses every type. An upgrade keeps the mark. `uninstall` is refused
`not_withdrawn` before a withdrawal. That way the executor count the operator gives is read when
no new executor can appear. The count is still the caller's (recorded as given). Having the Admin
count from the Engine remains open. `scripts/artifacts.py prune <out> <lock>…` deletes the
package wheels that no given lock names by package and digest. The SDK's and `entelia-std`'s are
never deleted, and with no lock it refuses.

| Operation | Who | What changes | Guard | What it never does |
|---|---|---|---|---|
| **Withdraw provisioning** of a type | operator, through the Admin to the Session Provider | the provider refuses new `prov` of the type (`withdrawn`); `allow` undoes it | none: it only stops new children | end, change or delete an existing child |
| **Uninstall** a package | operator, through the Configurator (`uninstall`, exists) | the lock entry goes; Workers stop hosting it | no plan step names its types, and **no executor of its types exists, counted by the Admin from the Engine** (today the caller states the count: to be replaced) | delete artifacts or any history |
| **Delete an artifact** (a wheel) | operator, `scripts/artifacts.py prune` (to be written) | the file goes | not named by the current lock, nor by the lock of any retained backup or restorable generation | touch the store |

The order is: withdraw, then wait until the type's executors have ended (sessions end, §session
end), then uninstall, then prune once no retained backup names the artifact. A restore to a
generation whose lock names an uninstalled package needs its artifact again
(`restore_problems`, exists). That is why pruning is held back by the retained backups.

Tests to add:
- a withdrawn type is refused while its existing child keeps serving;
- an uninstall with a live executor is refused even when the request claims none;
- pruning refuses an artifact named by a backup's lock.

## A session's own executors end with it (F.4, decided 2026-12-15)

The first scale measurement found every ended session leaving 5 executors and about 14 channels
for good. Decision (the user, 2026-12-15): **after `end` and the release of every request**. A
retry still gets its result until the client releases it; then nothing of the session can be
asked for again, and it ends.

**As built.** U's `retire` fires when the session is over: `ending`, no request left, no Agent,
nothing in flight. The order is chosen so that no two executors ever hand back the two ends of
one channel at once:

1. U sends `leave` (its member notice withdrawn: `member: left`) and `stop` to R through its admin
   end. R (existing `take_stop`) gives every end back: each service closes its table entry
   (`Returned`), and U gets R's admin end back and closes the channel.
2. U sends `stop` to its own children (UI, subagent provider) through their spawn ends.
   `fragments.Stoppable(parent)` accepts `stop` only through that end. Once idle, the child gives
   every end back and terminates, and U closes the returned spawn channels.
3. U gives every remaining end back (its scoped ends, its closer ends) and terminates.
4. The Sandbox, disposed by U's closer before the session's `end` was answered, now has no end
   left but its own spawn end (`spawn`, given by the provider's template `{$ref: self}`) and its
   Workspace end. Nobody can reach it, so it gives both back and terminates. The provider closes
   the returned spawn channel.

A `term` is taken only as an activation's first commit. U is exposed (its alias stays bound,
engine.md §13), so it is offered again within `idle_offer_interval_ms` (60 s). The test
`test_a_session_over_and_released_ends_what_was_made_for_it` checks that no executor and no
channel of the session is left.

**Still per session, for good:** the Engine's exposure row for `session.<id>`, which an operator
unbinds (`DELETE /v1/admin/exposure/{alias}`; the gateway holds no Engine admin credential), and
the Provider's `sessions` entry (the guard against reusing an id; table row 7).

**Bindings of closed ends (row 4, built 2026-12-15).** `fragments.Forgets(fields)`, used by every
`ToolService` that declares `BINDINGS`: Auth `bound` and Workspace `scopes`. Once the
service no longer holds a binding's end (the caller's end came back and `Returned` closed the
channel), the entry goes. Nothing can arrive through a closed end, because a channel's identity is
never reused. A Tool's `record` and `low` rows of closed ends (row 2) are **not** removed:
SEL4 T0′ allows an entry to go only below its end's `low`. Removing them changes the approved release
contract, so that needs its own decision.
