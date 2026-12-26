# Sandbox (`std.sandbox`)

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)). **[now]** is `entelia-sel` `2534320` (its file and line references are in Part II §9); **[new]** is proposed.
How a Sandbox binds to a Workspace end is its own contract, [`attachment.md`](attachment.md); this file uses only
that contract and never the Workspace's internals. Formal and the Engine are not changed.

Paths in references (Part II): `sb/` is `packages/sandbox/src/entelia_sandbox/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose

- **What it does.** It runs commands (`argv`, no shell) in an isolated runtime, one at a time or in the background,
  and reports what they did. A Sandbox is **standalone** (its own files only) or **attached** to one Workspace scope,
  read-only (`r`) or read-write (`rw`), for its whole life.
- **What the caller writes:** `{"op": "run", "argv": ["python", "main.py"], "cwd": "/project"}`. Attaching, creating
  or reusing the runtime, checking limits, writing changes back and recovering are the Sandbox's own; the caller
  orchestrates none of it.
- **What it does not do.**
  - It is not a shell session: `cd` and `export` do not carry over. Every command states its `cwd` and `env`.
  - It is not where files of record live; the Workspace is. Installed packages, temporary files and processes live
    in the runtime, only as long as the runtime does.
  - It does not undo a command's file changes when the command fails.
  - It does not know Agents, prompts, Skills or conversations. It knows no other caller's commands.
  - It is not a scheduler: it never starts a command by itself, and never repeats one.
  - It does not count runtimes per user; the backend does (§9, decided 27 December).

## 2. Endpoint

- **The management end** is the creator's handover end [new].
- **Execution ends** are made by `narrow {}` through a management end; each is a new channel, lent with the `ok`
  [new]. Only `narrow` and `resolver` answers carry an end.
- **A duplicate** made by anyone else (a Registry `lookup`, a provider grant) carries no role (§3).
- **Passing on:** a Sandbox is shared only by passing an execution end (§3, *Sharing*).
- **Giving back** (README §6): the holder transfers its end back; the Sandbox closes the channel. Background runs
  started through that end are cancelled once its last open call is answered [new]; their record stays until settled.
  When the last management end is given back, the Sandbox disposes of the runtime itself (§8).
- **The Workspace end** arrives by transfer after the handover (Formal): in the initial state, or with `bind`. The
  Sandbox alone holds it; it is never passed on or shown [now].

## 3. Authority

**[now]** every end can do everything; `poll` and `cancel` check the run ID but not who asks. Any holder can stop the Sandbox for everyone.

**[new] Running and managing are separate rights, carried by different ends,** as Workspace scopes are:

| End | May |
|---|---|
| **management** | everything an execution end may; `bind`, `suspend`, `dispose`, `narrow`; see, `poll` and `cancel` every command |
| **execution** | `describe`, `run`, `start`; `poll` and `cancel` only commands started through this same end; `status` of its own commands |
| any other end | nothing: `refused(no_scope)` (README §6) |

- **`narrow` makes an execution end from a management end, never the reverse.**
- **A run ID is a name, not a right.** A `poll` or `cancel` of a run started through another end is answered
  `unknown_run`, as for one that never existed. To let someone follow a command, pass on the end that started it.
- **Authority over files is the attachment's** ([`attachment.md`](attachment.md)): a command sees only the scope the
  Workspace attached, in the Sandbox's mode, never more.
- **Sharing.** Whoever passes an execution end gives every holder of it the right to run commands over the whole
  attached scope in its mode. So an execution end is passed only to a holder whose own Workspace scope and mode are
  at least as wide. Research needs no Sandbox, and a subagent never receives the parent's by default [now since #7]; [new] a subagent that must run commands gets its own
  Sandbox, bound to its narrowed Workspace end.

## 4. Operations

### 4.1 Common types

| Type | Definition |
|---|---|
| `Mode` | `"standalone"`, `"r"`, `"rw"`, fixed at creation [new] |
| `RunId` | `run-` and 16 hex digits, the same on every Worker and retry [now] |
| `Output` | `{text: str, cut: bool, bytes: int}`: the last `output_bytes` of a stream, whether more was printed, how much [new; now a bare string, the last 8 KiB] |
| `Changes` | `{written: [str], deleted: [str], not_deleted: [str], conflicts: [str], pulled: [str], complete: bool}` [new `complete`; now the lists, cut with `"(n more)"`] |
| `Found` | `{generation: int, found: "created" \| "reused" \| "resumed" \| "recreated"}` [now `runtime: created/reused/recreated`] |
| `RunResult` | `{exit: int \| null, timed_out: bool, stdout: Output, stderr: Output, changes: Changes \| null, runtime: Found}` |

`changes` is null for a standalone or `r` Sandbox and for `direct`; `changes.complete` is true only when every list is
whole and the connection is `copy`. Paths in `Changes` are relative to the attached prefix [now].

### 4.2 Requests and answers

| Operation | Role | Request | `ok` answer |
|---|---|---|---|
| `describe` [new] | any | `{}` | `{mode, connection: "copy" \| "direct" \| null, isolation, mount, policy, abilities, effects, ops, offer}` |
| `bind` | management | `{ws: endpoint}`, the Workspace end transferred with the call | `{}` [now] |
| `run` | execution | `{argv: [str], cwd?: str, timeout_s?: number, env?: {str: str}}` | `RunResult` |
| `start` | execution | as `run` | `{run: RunId, runtime: Found}` [now] |
| `poll` | own run, or management | `{run: RunId}` | `{status: "running"}`, `{status: "exited" \| "cancelled", …RunResult}` or `{status: "lost"}` [now] |
| `cancel` | as `poll` | `{run: RunId}` | `{cancelled: bool}` [now] |
| `status` | any role | `{}` | `{mode, runtime: {status, generation, backend_id?}, commands: [{run, status}]}` |
| `suspend` [new] | management | `{}` | `{status: "dormant"}` |
| `dispose` | management | `{}` | `{disposed: bool}` [now] |
| `narrow` [new] | management | `{}` | `{ep}` |
| `check_effect`, `record_resolution`, `resolver` | [`tool.md`](tool.md) §4.2 | [now] | as there |
| `reconcile`, `unsettled` [new] | [`tool.md`](tool.md) §4.2 | | as there |

**Notes per operation:**

- `describe`: `effects` as [`tool.md`](tool.md) §4.3 (class `nonrepeatable`, the repeat-safe and `effect_free`
  operations, the fences of §6); `ops`: `{<op>: {revision}}` (README §6); `offer`: `{tools: [ToolEntry]}` (`agent.md`
  I.3): `run`, and where `background`, `start`, `poll`, `cancel`, each with `operation`, `input_schema`, `answer:
  "result"`, `paths` (`cwd`), `files: "changes"` in `rw`, `stop: {op: "cancel", field: "run"}` for `start`, and
  `revision`. `isolation`: `none`, `namespaces`, `container`, `vm`. `mount`: where the attached scope appears
  (`/work` [now]). `policy`: the effective limits (§9). `abilities`: `background`, `suspend`,
  `reclaim`, `proves_ended` (`always` | `when_stopped` | `never`), `network`.
- `bind` [new]: **management end only, and once** (decided 27 December). Once a Workspace end is set, at creation or
  by `bind`, every later `bind` is `not_bindable`. The Sandbox asks the Workspace for an attachment at once
  ([`attachment.md`](attachment.md) §4.1) to check mode and kind; on refusal it answers `refused(not_attachable
  {why})`. [new] (decision B6 of 28 December) **The Workspace end of a refused `bind` goes back to the requester that
  sent it**: it is transferred over the end the `bind` came through, with the refusal, whatever the reason
  (`not_attachable`, and before any `attach`: `not_bindable`, `not_permitted`, `standalone`). The Sandbox keeps no end
  from a refused `bind`. Only if that end's channel has already come back (the requester gave it back, so nobody is
  there to receive it) does the Sandbox give the Workspace end back over itself, to the Workspace. Until the `bind` is
  answered, `run` and `start` are refused `unbound`. A Sandbox is never rebound.
- `run`: [now] `run {argv, dir?}`; [new] `cwd` replaces `dir`, `timeout_s` and `env` are
  new. `cwd`: attached, an absolute Workspace path within the attached prefix (default: the prefix), mapped into the
  runtime; standalone, a path relative to the runtime's work directory. `timeout_s` at most `policy.command_s`.
  `env` adds variables to a fixed base [now base `PATH`, `LANG`, `ENTELIA_CALL`];
  `ENTELIA_CALL` cannot be set. **Secrets never go in `env`.** Before the command: attach (attached only), create or
  resume the runtime, pull Workspace changes (`copy`). After: write changes back (`rw`, `copy`). A failed command is
  `ok` with its exit code [now]; `exit: null, timed_out: true` when the time limit killed it [new; now `exit: -1`].
- `start`: launches the command in the background and answers at once; `timeout_s` at most `policy.background_s`
  [now fixed 3600 s].
- `poll`: **not a plain read.** The first `poll` that finds the run ended writes its changes back (`rw`, `copy`) and
  keeps the answer; later polls return it. A poll of a running run, or in an `r`, `direct` or standalone Sandbox,
  writes nothing. `lost`: the run's waiter is gone with no exit (its host restarted); its effects are unknown.
- `cancel`: `true` if it was running and is stopped now; a cancelled run may have had effects: poll it.
- `status`: [now] `{driver, runtime, running}`; [new] an execution end sees only its own
  commands.
- `suspend`: writes back what is unwritten, then stops the runtime's processes; files and installed packages stay
  where the backend keeps them. The next `run` resumes it (`found: resumed`).
- `dispose`: cancels every started run and removes the runtime [now].

### 4.3 Abilities by backend

| | `process` [now] | `bwrap` [now] | `container` [now] | OpenSandbox [new] |
|---|---|---|---|---|
| isolation | `none`: runs as the Worker's user, sees the host | `namespaces` (Linux) | `container` | `container` or `vm`, by its runtime |
| proves a command ended | `never` [now] | `always` [now] | `when_stopped` [now] | to be shown by the trial |
| connections | `copy` | `copy`, [new] `direct` | `copy`, [new] `direct` | `copy`, [new] `direct` (read-only volumes) |
| mode `r` with `direct` | refused: cannot enforce `r` | yes, read-only bind | yes, read-only volume | yes |
| background runs | yes, on the same host | yes | yes | yes, with status and logs |
| suspend | no | no | [new] yes (`docker stop`) | yes (pause, resume) |
| reclaim by the backend | no | no | no | only where its runtime pauses idle ones, and only under §7's exclusion |
| network | the host's | none | none [now] | by its policy |
| limits it can enforce | command time, output | command time, output, processes | memory, processes, command time, output [now 512 MB, 128] | per its API |

## 5. Results

**Common refusals** (nothing ran): `unknown_op`, `too_large`, `released`, `conflict` (same key, other request) [now];
`bad_request {field}` [now without the field]; `no_scope` (the end carries no role), `not_permitted` (the role does
not allow the operation) [new]; `unresolved_effects` (64 unsettled effects through this end) [now]; `unsupported_policy {name}` for every operation but `describe`, `status` and `dispose` once the
committed driver is known unable to enforce the policy (§9) [new].

| Operation | Its own refusals |
|---|---|
| `bind` | `not_bindable` (already bound, or the end not transferred), `standalone`, `not_attachable {why}` |
| `run`, `start` | `unbound` (attached mode, no Workspace end yet, also while a `bind` is unanswered), `disposed`, `attach_failed` (the Workspace refused the attachment) [now], `not_attachable {why}` (the attachment cannot be used: size, kind, storage away) [now], `out_of_scope` (`cwd` outside the prefix) [now], `limit {name, max}` [new], `runtime_unknown` (§8) [new], `runtime_lost {generation}` (standalone only, §8) [new]; `start` also `too_many_runs {max}` [new] |
| `poll`, `cancel` | `unknown_run` [new: also for another end's run; now `{status: "unknown"}` as an `ok`] |
| `suspend` | `busy {runs}` (a background run is running), `unsupported`, `disposed` |

**`uncertain {call_id}`:**

- `run`, `start`: the Worker was lost once the command may have started [now]; the write-back failed or could not
  finish [now]; the runtime stopped answering during the command and the backend cannot
  prove it ended [new; now `ok` with `exit: -1`].
- `poll`: the Worker was lost during it (the write-back may have happened in part), or the write-back failed [now].
- `cancel`, `suspend`, `dispose`: the Worker was lost during it.

| Answer | Meaning | What to do |
|---|---|---|
| `ok {exit: 0}` | ran and succeeded | go on |
| `ok {exit ≠ 0}` or `timed_out` | ran and failed; its file changes stay | read the output; fix and run again under a new key |
| `ok` with `changes.conflicts` | a file changed on both sides; the Workspace kept its version, the runtime has the command's | read both, decide |
| `ok` with `runtime.found: recreated` | the old runtime was lost; installed packages and temporary files are gone | install again if needed |
| `refused(...)` | the command did not run | correct the request; `attach_failed`, `not_attachable`: check the Workspace end |
| `refused(runtime_lost)` | standalone: the runtime and its files are gone; no new one is made | the owner disposes of this Sandbox and gets a new one; a holder of only an execution end tells its owner |
| `refused(unsupported_policy {name})` | the committed driver can never enforce that limit | the creator makes a Sandbox with another driver or policy |
| `refused(runtime_unknown)` | the runtime's state cannot be told now | try later; the owner may `dispose` |
| `uncertain {call_id}` after `run`/`start` | the command may have run and changed files | do not run it again blindly: read the files it would change, or poll; then settle the `call_id` (README §5) |
| `uncertain` after `poll`, `cancel`, `suspend`, `dispose` | not known whether it took effect | send it again through the same end under a new key; the later `ok` closes the first only as §6 *Superseding* says; otherwise it stays, listed by `unsettled` |
| `poll → lost` | the background run's host restarted; effects unknown | inspect the files; start again if wanted |

**Files after any `rw` command:** the caller marks files it read before as stale, unless `changes.complete` lists
every change; a background command keeps them stale until it has ended ([`attachment.md`](attachment.md) §6).

## 6. Effects

**Effect class: `nonrepeatable`, one class for the executor** [now]. Every operation runs at
most once; if the Sandbox's Worker is lost while one may have run, the answer is `uncertain` and nothing is run again
by itself. A command is never run twice, also not after a Worker failure or with the same key [now, H_NR].

| Operation | Outside effect | `repeat_safe` | Fenced when (fence) |
|---|---|---|---|
| `describe`, `status`, `bind`, `narrow` | none (`effect_free`, closed with `no_effect`) | yes | — |
| `run`, `start` | a command | **no** | every process of the call proven ended by its identity (`ENTELIA_CALL`, on the host it ran on; a driver that `proves_ended`) and nothing it changed left unwritten in the copy (`process_gone`); where `effect_deadline_ms` is declared (`deadline`) |
| `poll` | the first write-back of an ended run | yes, once tested (below) | a later poll finished the write-back (`version`), only where versions never recur: not on `filesystem/v1` or `s3/v1` |
| `cancel` | stops a run | yes | the run has ended, proven by the backend (`process_gone`) |
| `suspend` | stops processes | yes (the backend's exclusion, §7) | where `effect_deadline_ms` is declared (`deadline`) |

A fence is never evidence by itself (`tool.md` §4.2): a fenced command still needs `not_happened` with the caller's
`evidence` (`inspected`), and without one it is refused `evidence_required`; unfenced, `may_still_complete`.
`effect_deadline_ms` is the creator's (null: none), fixed at creation, and recorded with each call in the ledger.
| `dispose` | removes the runtime | yes (idempotent by the runtime's ID) | the runtime is disposed (`process_gone`) |

- **`poll` is repeat-safe on two conditions**, to be shown by tests before `describe.effects`
  lists it: every write-back file change is conditional on the version pulled before the command
  ([`attachment.md`](attachment.md) §5), and the copy's manifest is saved only after the whole write-back [now]. A repeated poll then finishes what the first left; a late write of the first poll fails
  its condition, or lands the command's own content, which the write-back promises anyway.
- **Settling:** `check_effect`, `record_resolution`, `resolver` [now], `reconcile`, `unsettled` [new]
  ([`tool.md`](tool.md) §4.2). `check_effect` reports a fence only as the table says; nothing is `happened` or
  `not_happened` from a later call's success. A command's own outcome is never reconciled by the Sandbox, and no
  backend answers about one call by its `call_id`: `describe.effects.reconcile` is false and `reconcile` is refused
  `unsupported`.
- **Superseding (decided 27 December):** only under all the conditions of README §5, where "the same resource" means
  the same run (`poll`, `cancel`) or the same runtime (`suspend`, `dispose`), and only for: `poll`, when the later
  poll answers the run ended with its write-back finished (`changes.complete` true, or every file written or a
  recorded conflict); `cancel`, when the later answer is `ok`; `suspend`, when the later answer is `dormant`;
  `dispose`, when the later answer is `disposed: true`. **Never** for `run` or `start`.

## 7. Concurrency

- **Order:** calls are served one at a time, oldest first [now]; a `run` holds the Sandbox for
  the command's time. Background runs proceed in parallel, at most `policy.parallel`.
- **Repeat:** the same key and request gets the recorded answer; the command is not run again.
- **`suspend` is served in order** with the other calls, so it cannot overlap a `run` of the same Sandbox.
- **Starting a command and reclaiming a runtime exclude each other, per runtime.** A backend may reclaim an idle
  runtime only when no command is running and none has an unknown outcome; no command can begin between that check
  and the stop; every file change has been written back or recorded as a conflict; and the backend confirms the stop.
  A backend that cannot exclude the two does not offer reclaim (`describe.abilities.reclaim`); then runtimes stop
  only on `suspend` or `dispose`. [now: a container runs until `dispose`.]

## 8. Lifecycle

**Three lifetimes, kept apart:**

| What | Lives | Holds |
|---|---|---|
| the caller | its own conversation or work | its working directory, which files it read and their versions |
| the Sandbox executor | from creation to its end | its ends, its mode and binding, the runtime's identity and generation, the command record |
| the runtime | from the first command to `dispose`, or until lost | files of the copy, installed packages, temporary files, processes |

- **Creation:** mode, connection, policy, driver and `effect_deadline_ms` are fixed by the creator (its Provider
  policy; Formal: "runtime configuration in its initial data"). `mode` and `connection` are the type's public
  parameters (`PARAMS`): a provider's policy may let a requester choose them (an Agent's `prov {def: {mode}}`). **Default [new]: one Sandbox per Agent,** made by `prov` through a Provider in
  the managed tree when first needed ([`provider.md`](provider.md) §8); the Agent holds the management end. A User
  Session hands out execution ends only. [now: one per session, made by the Session Provider and bound once.]
- **The runtime starts at the first command** [now] and is reused by later ones; never one
  per call or per turn. Each runtime has a `generation`; the next command checks that it reached the same one.
- **A lost attached runtime** is rebuilt from the Workspace and reported `found: recreated`, `generation + 1`
  [now as a `lost` count]; what it held besides the Workspace's files is gone.
- **A lost standalone runtime** is reported `runtime_lost {generation}` to that command and every later `run` or
  `start`; it is never re-created by the Sandbox (decided 27 December). Its owner disposes of the Sandbox and gets a
  new one if it still wants one [new].
- **A runtime whose creation or removal had no clear outcome** is looked up by the Sandbox's own creation ID; if the
  backend cannot tell, the command is refused `runtime_unknown`; **a second runtime is never created.**
- **Idle runtimes:** stopped only by the backend's own idle rule (under §7's exclusion), an explicit `suspend`, or a
  Worker's background sweep (the same exclusion). No new Engine or SDK timer.
- **A Sandbox is attached to one Workspace scope for life.** When its owner's Workspace changes, the owner disposes
  of the Sandbox and makes a new one; it never rebinds.
- **Who ends it:** the holder of the management end disposes of it. A caller lent an execution end gives that end
  back. [now: the User Session's closer calls `dispose`.]
- **The executor ends by itself** once no end is left but its spawn end and its Workspace end, the runtime is
  disposed or was never made, nothing is in flight and no effect is unsettled; it gives both ends back and terminates
  [now]. An unsettled effect holds it [now].
- **Ending words** (README §6): `dispose` and `suspend`; no `stop`, `Stop` or `close`. A `Stop` sent to a Sandbox is
  ignored.

## 9. Limits

**Policy [new]**, fixed at creation; each field `null` for "the backend's default, stated in `describe`":

| Field | Meaning | [now] |
|---|---|---|
| `isolation` | the least isolation required | none: the driver decides |
| `cpu`, `memory_mb`, `disk_mb`, `processes` | runtime resources | container: 512 MB, 128 processes |
| `command_s` | the longest `run` | 30 s per Worker |
| `background_s` | the longest `start` | 3600 s per Worker |
| `parallel` | background runs at once | unbounded |
| `output_bytes` | kept of each stream | 8 KiB |
| `copy_bytes` | largest attached scope for `copy` | 64 MiB per Worker |
| `idle_s`, `lifetime_s` | idle time before dormant; total runtime life | none |
| `network` | `none`, `{allow: [host]}` or `open` | none (bwrap, container); the host's (process) |

- **No network means no package install and no Git fetch.** Network access is an explicit, allowed choice.
- **Fixed, not per Worker (F1):** every Worker serves one Sandbox with the same policy and driver [new; now
  `command_s`, `background_s`, `copy_bytes` are per Worker].
- **A limit a backend cannot enforce is never ignored. Two cases** (decided 27 December): a Worker whose installation
  cannot enforce the policy does not serve the Sandbox, and another Worker does (calls wait meanwhile, nothing is
  refused); when the committed driver's published abilities say a limit can never be enforced (for instance
  `isolation: container` on `process`, or `r` with `direct` on `process`), every operation but `describe`, `status`
  and `dispose` is refused `unsupported_policy {name}`. No Worker's own configuration can cause that answer.
- A request beyond a limit (`timeout_s`, `env` size) is refused `limit {name, max}`.
- **Runtimes per user** are limited by the backend (decided 27 December, [`provider.md`](provider.md) §9); a creation
  it refuses for that reason refuses the command `limit {name: "runtimes"}` and nothing ran.
- **Output:** the last `output_bytes` of each stream, the rest dropped while it is read; a command is never blocked
  on a full pipe [now].
- **Finished background runs:** the last 256 are kept on the runtime's host; an older one polls as `unknown_run`
  [now].
- **Waiting calls:** at most 32 accepted and unanswered; past that a request is left unread until there is room.
- **What lasts:** project files in the Workspace; the working directory in the caller; command record, runtime
  identity and generation in the Sandbox until released or its end; installed packages, temporary files and processes
  in the runtime while the backend keeps it; secrets only in Auth's store.
- **Lifetime and clean-up [new]:** a finished command's record goes when its key is released (an ended background
  run's, after its poll is released); when the last management end is given back, the Sandbox disposes of the runtime
  itself once no background run is running (or after its `timeout_s`); the backend removes the runtime after
  `lifetime_s` where set. A command in flight, an unsettled entry or unwritten changes are never dropped: the runtime
  is not disposed while a write-back is owed. [now: a runtime whose owner never disposes lives for ever.]
- **Trust boundaries:** the backend enforces the runtime's isolation (`describe.isolation`) and, for `direct`, the
  mount (read-only for `r`); `process` enforces nothing (`r` holds only because nothing is written back). The
  Sandbox's own Worker code keeps, as trusted-Worker limits and never reported in `isolation` (C4 of 27 December): in
  `copy`, the scope, the excluded paths and the conditional write-back (the attachment's `enforced: holder`); the
  output cap; on `process`, the command time. Runtime isolation limits what a **command** reaches, not what the
  Sandbox's Worker reaches.

## 10. Examples (no Agent)

A standalone computation, with only a Sandbox end (management or execution):

```python
self.call(ctx, s.box, {"op": "run", "argv": ["python3", "-c", "print(2**64)"], "timeout_s": 10}, "calc")
# answered: ok {exit: 0, stdout: {text: "18446744073709551616\n", cut: false, ...}} -> done
#           uncertain -> it may have run: do not repeat blindly
```

Attached, over a Workspace scope given at creation: an executor writes a script
through the Workspace, runs it with `{"op": "run", "argv": ["sh", "job.sh"], "dir": folder}` and reads its output
back. It holds two ends and nothing else of SEL [now].

---

# Part II: reference implementation

SEL's Sandbox is a `ToolService` (`std/tool.py`) of class `nonrepeatable` with its own state, handlers, runtime
transitions and backend. The shared code gives the keyed bookkeeping, the intent/ledger path and the settlement
operations; the rows and steps below are nonetheless the Sandbox's own.

## 1. Contracts

**Provided:** Part I; [`tool.md`](tool.md) §4.1 and §4.2; the holder side of [`attachment.md`](attachment.md).

**Required:** [`workspace.md`](workspace.md) Part I `attach` only, through `ws` (attached mode), and the published rules
of the attachment kinds it asks for ([`attachment.md`](attachment.md) §4.3). Outside: its `SandboxBackend` (§6) and
SEL's effect ledger (README §4).

## 2. Message inventory

**Received** (*manage* and *execute* ends are in `ends`; *resolver* ends in `resolvers`; *ws* is the Workspace end;
*other* is any other end, the spawn end included):

| # | Message | Ends |
|---|---|---|
| R1 | `call` `run`, `start`, `poll`, `cancel`, `describe`, `status` | manage, execute |
| R2 | `call` `bind {ws}`, `suspend`, `dispose`, `narrow` | manage |
| R3 | `call` of any operation through an end without the role | execute (management ops), other |
| R4 | `call` `check_effect`, `record_resolution`, `resolver`, `reconcile`, `unsettled` | the call's own end, resolver |
| R5 | malformed `call`; unknown `op`; too large; released key; repeat (same or other request) | any |
| R6 | `call` that cannot be taken now (full, same call waiting, earlier key unread) | any |
| R7 | `reply` to our `attach`: `ok` (checked: kind, mode, connection), `ok` failing the check, `refused`, `uncertain` | ws, or `binding` |
| R8 | `reply` that correlates with no call of ours (late, unknown key, other request) | any |
| R9 | `release {below}`, well formed or not | any |
| R10 | `Stop`, `withdraw`, `env`, `member` and other protocol notices | any |
| R11 | bytes that are no protocol message | any |
| R12 | a returned end (view change): an execution end, the last management end, a resolver end | manage, execute, resolver |

**Sent:**

| # | Message | Through |
|---|---|---|
| S1 | `reply {key, req, out}` | the caller's end |
| S2 | `call {key, attach {mode, connection, kinds}}` | ws, or `binding` |
| S3 | `release {below}` for our `attach` keys | ws |
| S4 | a new execution end with the `narrow` reply; a resolver end with the `resolver` reply | the caller's end |
| S5 | a Workspace end transferred back to the requester that sent it, over the end its `bind` came through (refused `bind`, B6); over itself only if that channel already came back | the `bind`'s `via`; else itself |
| S6 | a settled resolver given back; a returned channel closed | itself |
| S7 | at the end, the spawn end and the Workspace end given back | themselves |

## 3. State schema

[now] `SandboxState` (`sb/__init__.py:66-74`): `format` 4, `ws`, `driver`, `runtime {id, disposing, provisioned, lost,
last_lost}`, `attaching`, `spawn`, `ended`, and the Tool state. [new] format 5 (`ended` replaced by the control states `ENDING`, `ENDED`):

| Field | Type, initial | Fact it represents | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|
| `mode` | `"standalone" \| "r" \| "rw"`, creator's | the Sandbox's mode | — | creation | never changes | — |
| `connection` | `"copy" \| "direct" \| null`, creator's | the attachment's connection | — | creation | null iff standalone | — |
| `policy` | `Policy` (Part I §9), creator's | the committed limits | — | creation | never changes | ~1 KB |
| `driver` | str, creator's | the backend | — | creation | [now, `:70`] | 64 B |
| `effect_deadline_ms` | int \| null, creator's, null | after it the backend guarantees a call can land no more (§6 `deadline`) | — | creation | never changes | — |
| `retry_at` | int, 0 | a failed backend `cancel` or `dispose` is tried again from then on (ms) | SF `CANCEL`, `DISPOSE` | a backend failure | 0 after a success | — |
| `setup` | `"unchecked" \| "ok" \| str`, `"unchecked"` | whether the driver's published abilities can enforce the policy | SF `CHECK` | first activation | once not `unchecked`, never changes | 64 B |
| `ends` | dict[Endpoint, `"manage" \| "execute"`], `{handover: manage}` | each caller end's role | SF (`narrow` adds; a closed channel removes) | creation, `narrow` / channel closed | an end only while its channel is open | state bound |
| `ws` | Endpoint \| null, creator's | the Workspace end | only SF `SERVE`, in the result commit (C5) of an accepted `bind`: `ws = binding` | creation or `bind` | set at most once; null iff standalone or unbound; never passed on | — |
| `binding` [new] | Endpoint \| null, null | the end transferred with an accepted `bind`, held until its `attach` is answered | H4 (set); SF `SERVE` at the `bind`'s C5 (moved to `ws`); H11 (moved to `returns`); SF `ATTACH` (cleared when its channel came back) | accepted `bind` / `bind` answered | set only while that `bind` is in `attaching` or `work`; null whenever `ws` is set; never in `returns` at the same time | — |
| `returns` [new] | list[`{end, via}`], [] | Workspace ends of refused `bind`s, to go back to the requester (B6 of 28 December): `via` is the end the `bind` call came through (`job.via`), never the Workspace channel | H5, H11 (append), SF (transfer, remove) | refused `bind` / transferred | each `end` owned and in no other field; `via` the `bind`'s own end | 32 |
| `runtime` | `Runtime`, `{id, status: UNALLOCATED, generation: 0}` | the one runtime | SF (intent and result commits; self-dispose) | creation | `id` fixed before any outside call; transitions only as §5.2 | ~200 B |
| `commands` [new] | dict[RunId, `Command {via, key, call_id, generation, status}`], {} | background runs started | SF (`start` result adds; `poll`, `cancel`, `CANCEL` update; `dispose` and `DISPOSE` set every `running` one `cancelled`; removed when its poll is released, or cancelled with its end gone) | `start` / as said | running ones ≤ `policy.parallel`; each `via` in `ends` or holding an unsettled entry | `parallel` running + 256 ended |
| `attaching` | list[`Attaching {job, asked, answer}`], [] | calls waiting for an attachment | H R1, R2 (append), H R7 (answer), SF (ask; remove when served) | read / served or refused | each job in `attaching` or `work`, never both [now, `:59-63`] | 32 (with `work`) |
| `spawn` | Endpoint \| null, creator's | its own end of its spawn channel | — | creation | [now, `:73`] | — |
| `step` [new] | `CHECK \| SERVE \| RECOVER \| ADOPT \| ATTACH \| CANCEL \| DISPOSE \| ENDING \| ENDED`, `CHECK` | the control state (§5); replaces `ended` | `ctx.enter` in SF | creation | `ENDED` ⇒ every end given back; only `terminate` remains | — |
| `work`, `answers`, `record`, `low`, `resolvers`, `ledger_id`, `ledger_seq`, `strays` | as [`workspace.md`](workspace.md) II §3 | the shared Tool record | as there | as there | `record`: `Kept.given` holds the attachment a command was run with, committed with its intent | as there |
| `calls`, `links`, `next_key` | {}, {}, 0 | our own `attach` calls | SF (`call`), H R7 (settled) | per `attach` | each pending call names an `attaching` job | 32 |

`Runtime`: `id: str` (`sbx-` + 20 hex from the executor's creation identity [new; now from the executor and the `bind`
call, `sb/__init__.py:230-231`]), `status: UNALLOCATED | PROVISIONING | READY | DORMANT | LOST | UNCERTAIN | DISPOSING |
DISPOSED`, `generation: int`, `backend_id: str | null`, `lost: int`, `last_lost: Call | null` [now].

**Rest:** no `work`, `attaching`, `answers`, `returns`, no `INTENT`. A running background command keeps no Worker: it
is observed by `poll`. **Termination:** `ENDED`, then `terminate` once no end is left [now, `sb/__init__.py:164-167`].

## 4. Handlers

All rows change state only. The checks marked [new] are pure reads of the state; the state function checks them again
before an intent, since an earlier call may have changed the state meanwhile (e.g. `dispose`).

| # | Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|---|
| H1 | Part I §4 | `call run \| start` (R1) | execute, manage | role allows | not `ENDED` | typed fields [new]; `timeout_s`, `env` within policy [new]; `setup` not failed; attached mode: `ws` set (a pending `binding` is still unbound); runtime not `DISPOSING`/`DISPOSED`; standalone runtime not `LOST` | attached: `attaching += Attaching(job)` [now, `sb/__init__.py:142-147`]; standalone: `work += job`; else `answers += refused(bad_request {field} \| limit \| unsupported_policy \| unbound \| disposed \| runtime_lost)` | consume | `SERVE` |
| H2 | Part I §4 | `call poll \| cancel` (R1) | execute, manage | own run, or manage [new] | not `ENDED` | `run` a `RunId`; in `commands` with `via` = this end, or manage | `rw` + `copy` `poll`: `attaching += Attaching(job)`; `cancel`, other `poll`: `work += job` [new; now every `poll` and `cancel` attaches, Gaps]; else `answers += refused(unknown_run \| bad_request)` | consume | `SERVE` |
| H3 | Part I §4 | `call describe \| status \| suspend \| dispose \| narrow` (R1, R2) | per role | role allows | not `ENDED` | typed fields | `work += job` | consume | `SERVE` |
| H4 | Part I §4 | `call bind {ws}` (R2) | manage | management, once | not `ENDED` | not standalone; `ws` and `binding` null; the end named by `ws` was transferred with the call | `binding =` that end; `attaching += Attaching(job)` | consume | `ATTACH` (S2 through `binding`) |
| H5 | Part I §4 | `call bind` refused | any | — | not `ENDED` | H4 failed | `answers += refused(not_permitted \| no_scope \| standalone \| not_bindable)`; if an end came with it: `returns += {end, via: job.via}` (back to the requester, B6) [new] | consume | K (S5) |
| H6 | Part I §3 | `call` without the role (R3) | execute, other | none | not `ENDED` | — | `answers += refused(no_scope)` (other) or `refused(not_permitted)` | consume | `SERVE` |
| H7 | [`tool.md`](tool.md) §4.2 | settlement `call` (R4) | own end, resolver | rights and calls [now, `std/tool.py:149-153`] | not `ENDED` | `beyond(r, req)` | `work += job`; or `answers += refused(not_permitted \| unknown_call)` | consume | `SERVE` (§5.3) |
| H8 | README §1, §7 | malformed, unknown op, too large, released, repeat (R5) | any | — | any | shared [now, `std/keyed.py:146-165`] | `strays += 1`; `answers += refused(unknown_op \| too_large \| released)`; a repeat goes to `work` and is answered from the record | consume | `SERVE` |
| H9 | README §7 | `call` that cannot be taken now (R6) | any | — | any | — | none | **defer**, until room is made (an answer sent, a call served), the waiting copy is served, or the earlier key is read | `SERVE` |
| H10 | [`attachment.md`](attachment.md) | `reply` to our `attach`, `ok`, check passes (R7) | the call's end | correlated: key in `calls`, same end and request | not `ENDED` | kind ∈ asked; `scope.mode` = `mode`; `connection` as asked [new] | `answer` set (the checked attachment); job to `work` [now, `:149-155`]; `ws` is not touched here | consume | `SERVE` |
| H11 | [`attachment.md`](attachment.md) | `reply` to our `attach`, `ok` failing the check, `refused` or `uncertain` (R7) | the call's end | correlated | not `ENDED` | — | remove the `Attaching`; `run`/`start`/`poll`: `answers += refused(attach_failed)` (not `ok`) or `refused(not_attachable {why})` (failed check) [now: `attach_failed`, `:156-157`]; `bind`: `answers += refused(not_attachable {why})`, `returns += {binding, via: the bind job's via}` (the requester's end, not the Workspace channel the reply came on; B6 of 28 December), `binding = null` [new] | consume; never answered | K (S5) |
| H12 | README §8a | uncorrelated `reply` (R8) | any | — | any | — | `strays += 1` | consume; never answered | none |
| H13 | README §1 | `release` (R9) | any | the end's own keys | any | shared [now, `std/record.py:70-81`] | `low` raised; released `DONE` entries dropped; malformed: `strays += 1` | consume; **defer** while a call of that end below `below` waits, until it is answered | `SERVE` |
| H14 | Part I §8 | notices (R10) | any | — | any | — | `strays += 1` [new; now deferred for ever, `std/keyed.py:187-191`] | consume; never answered | none |
| H15 | README §8a | bytes (R11) | any | — | any | — | `strays += 1` | consume | none |

R12 (a returned end) is a view change, seen by `SERVE` (d) (`CANCEL`, `DISPOSE`, `ENDING`) and by K.

## 5. State functions

[now] one state function, `serve` (`sb/__init__.py:161-174`), with the `ended` flag as its first guard: it checks the
policy, asks for attachments, serves calls, cancels runs of returned ends, disposes of the runtime itself and ends, all
in one function. [new, README §8a] Control field `step` (the shared Tool field): the shared `SERVE`, `RECOVER`,
`ADOPT` (`tool.md` §II.5) and the Sandbox's own states, one responsibility each.

| State | Responsibility | Waits for | Sends / outside | Next |
|---|---|---|---|---|
| `CHECK` | check once that the driver can enforce the policy | first activation | backend `describe()` | `SERVE` |
| `SERVE` | serve each call in `work` once (§5.1) | calls, checked attachments | replies (S1), new ends (S4), `returns` (S5) | `RECOVER`, `ADOPT`; `ATTACH`, `CANCEL`, `DISPOSE`, `ENDING` by guard (d); else stays |
| `ATTACH` | attach/bind: ask the Workspace for the attachments calls wait for; refuse what waits on a closed channel | `Attaching` with `asked` null; a `ws`/`binding` channel back | `call attach` (S2) | `SERVE` |
| `CANCEL` | cancel the background runs of a returned execution end | that end returned, no open call | backend `cancel` per run | `SERVE` |
| `DISPOSE` | runtime lifecycle: dispose of the runtime when no owner is left | last management end gone; no run running (or past `timeout_s`); no write-back owed | backend `dispose` | `SERVE` |
| `ENDING` | give every end back once nobody can reach the Sandbox | Part I §8, *ends by itself* | give-backs (S7) | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

K (`tool.md` §II.5) runs at the top of each, with the Sandbox's own addition: each `returns` end transferred over its
`via` (S5), in the same commit as the refusal it goes with; [new] if `via`'s channel has come back (the Sandbox holds
both its ends), over itself instead (back to the Workspace). This is the giving back of an end a handler released,
never a request.

### 5.1 `SERVE`

1. **Meaning.** Answer every accepted call once, running its backend operation at most once.
2. **Precondition.** `setup ≠ unchecked`; the committed state meets §3's invariants.
3. **Guards, in priority order.**
   (a) an `INTENT` entry at activation start → enter `RECOVER`;
   (b) K (answers, `returns`, released entries, settled resolvers, returned channels);
   (c) `work` not empty → serve the oldest call (the per-operation table below);
   (d) the Sandbox's own, in order: an `Attaching` with `asked` null, or one whose `attach` went through `ws` or
   `binding` and that channel came back unanswered → `ATTACH`; a returned execution end with running commands and no
   open call → `CANCEL`; no management end left and the runtime neither `UNALLOCATED` nor `DISPOSED`, with no
   background run running (or past its `timeout_s`) and no write-back owed, or the runtime `DISPOSING` with no
   `dispose` call open → `DISPOSE`; unreachable (Part I §8, *ends by itself*) and nothing owed → `ENDING`;
   (e) an orphan due (`tool.md` §II.5.1 (e)) → `ADOPT`.
   None holds → return unchanged (Rest).
4. **Private state.** Reads all of §3; changes `answers`, `returns`, `work`, `record`, `runtime`, `commands`, `ends`,
   `resolvers`, `ws`, `binding`.
5. **Channel operations, in order.** K's; per call: its reply; `narrow`: `duplicate(via)`, `ends[new] = execute`, the
   reply carrying it (S4); `resolver`: as [`workspace.md`](workspace.md) II §5.1.
6. **Backend operations.** Once per call, after its intent: by the table below. Each idempotent by its ID.
7. **Commit positions.**
   - **C1** (K): replies and transfers, a commit of their own if large; what was read, if large.
   - Per call: a refusal found on re-check: **C3** the reply, nothing recorded. Local (`describe`, `status`,
     `narrow`, `bind`): **C4** the intent, then **C5** `DONE`, any new end and the reply [now, `std/tool.py:363-364`].
     Effectful (`run`, `start`, `poll`, `cancel`, `suspend`, `dispose`): **C4** the intent with `call_id`,
     `Kept.given` (the attachment) and the runtime change of the table (`PROVISIONING` if first, `DISPOSING` for
     `dispose`); the ledger reservation; the backend operation once; **C5** the result: `DONE` or `UNCERTAIN`, the
     runtime status, `backend_id`, `generation`, `commands`, the reply.
   - **C7**, by the SDK at return: K's tidying and the `ctx.enter` of (d) or (e).
8. **Next control state.** `RECOVER`, `ATTACH`, `CANCEL`, `DISPOSE`, `ENDING`, `ADOPT`, or `SERVE`.
9. **Rest or release.** Rest when no guard holds; with a timed duty pending (the orphans' lookup, the next attempt of a
   failed backend `cancel` or `dispose` at `retry_at`), `RetryLater(min(earliest due − now, tick_ms))` (README §8a);
   while the ledger cannot be used, the Worker's retry. `NotHere` before an intent: nothing committed, another Worker
   serves. `Unresolvable` driver [now, `sb/__init__.py:26-37`] is a `NotHere`.
10. **Recovery if the Worker is lost** (by commit position; C0, C2, C6 are the other states'):

| Lost | Then |
|---|---|
| before C0 (`CHECK`) | `setup` checked again |
| before C4 | nothing happened; the call is served from the start (attach again) |
| after C4, before the reservation | `RECOVER` closes the reservation; `uncertain`; nothing ran |
| after the reservation, during `ensure` | `uncertain`; C2 (`RECOVER`) also sets a runtime found `PROVISIONING` to `UNCERTAIN`; the next command looks it up (§5.2) |
| `run`, during the pull | `uncertain`; the copy partly refreshed; the manifest is saved only at the end, so the next pull repeats [now, `sb/attachment.py:429`] |
| `run`, while the command runs | `uncertain`; the bwrap command dies with its parent [now `--die-with-parent`]; its changes stay unwritten in the copy and the next command writes them back [now, `sb/runtimes.py:144-148`; `tests/test_sandbox_runtime.py:37`] |
| `run`, during the write-back | `uncertain`; the next command's write-back finishes, conditionally |
| `poll` of an ended run, before, during or after the write-back, before C5 | `uncertain`; the next poll compares again, skips files that already hold the command's content, writes the rest, then answers the run's result |
| `dispose`, `suspend`, `cancel`, after C4 | `uncertain`; idempotent by ID: a new call finishes it |
| between C6a and C6b (`DISPOSE`) | `SERVE` finds `DISPOSING` with no `dispose` call open and enters `DISPOSE`, which calls `dispose` again |
| after C5 | the recorded answer is sent again on a repeat |

### 5.1a The Sandbox's other states [new as states]

**`CHECK`** (initial). (1) Check the policy once. (2) `setup = unchecked`. (3) K; then act. (4) `setup`. (5) K's.
(6) `describe()` of the driver (a pure read of its published abilities); a Worker whose own installation cannot meet
the policy raises `NotHere` here. (7) **C0**: `setup = ok | <limit name>` with `ctx.enter(SERVE)`. (8) `SERVE`.
(9) Never rests. (10) Lost before C0: checked again.

**`RECOVER`** (`tool.md` §II.5.2), with the Sandbox's addition: **C2** per recovered intent holds `UNCERTAIN`, its
reply (S1), and a runtime still `PROVISIONING` made `UNCERTAIN`; a local operation's intent (§5.3) is done again.

**`ATTACH`.** (1) Ask for the attachments that calls wait for (attach/bind, [`attachment.md`](attachment.md)).
(2) An `Attaching` with `asked` null, or one whose channel came back. (3) K; then each such `Attaching`. (4)
`attaching`, `calls`, `binding`. (5) For each with `asked` null: `call attach {mode, connection, kinds}` (S2) through
`ws`, or through `binding` for a `bind` [now, `:176-179`], all sent together (independent), `asked` set; for each
whose `attach` went through `ws` or `binding` and that channel came back unanswered: its job refused
`attach_failed` (a `bind`: `not_attachable {why: closed}`, the channel closed, `binding = null`), its pending call
dropped from `calls`. (6) None. (7) One commit (paced if large) holding the calls with their `asked` and the
refusals, with `ctx.enter(SERVE)`. (8) `SERVE`; the answers are taken by H10, H11. (9) Never rests. (10) Lost before
the commit: nothing sent; asked again. After: each `attach` out once.

**`CANCEL`.** (1) Cancel the background runs of a returned execution end. (2) Such an end with `running` commands and
no open call. (3) K; then each such run. (4) `commands`. (5) K's. (6) `cancel(backend_id, run)` per run, idempotent
by its ID. (7) **C6**: each cancelled run's status `cancelled`, `retry_at = 0`, with `ctx.enter(SERVE)`. A backend
failure: `retry_at = now + 60 s` committed, the activation ends with `RetryLater(min(60 s, tick_ms))`; until
`retry_at` the state enters `SERVE` at once and `SERVE` (d) selects neither `CANCEL` nor `DISPOSE`. (8) `SERVE`. (9)
Never rests. (10) Lost before C6: cancelled again (idempotent).

**`DISPOSE`.** (1) Runtime lifecycle: dispose of the runtime when no owner is left. (2) As `SERVE` (d) says; guard:
something read meanwhile, or `retry_at` ahead → `ctx.enter(SERVE)`. (3) K; a background run still running and not past
its `timeout_s` → it **waits in `DISPOSE`**: what is done is committed and the activation ends with
`RetryLater(min(wait, tick_ms))` (README §8a), so anything read meanwhile is `SERVE`'s first (the guard); else act.
(4) `runtime`, `commands`. (5) K's. (6) `dispose(creation_id)`. (7) **C6a** `runtime.status = DISPOSING` (unless
already), then `dispose`, then **C6b** `DISPOSED`, every `commands` entry still `running` set `cancelled`, `retry_at =
0`, and `ctx.enter(SERVE)`. `dispose` fails (`Unknown` or another error): stays `DISPOSING`, `retry_at = now + 60 s`
committed, `RetryLater(min(60 s, tick_ms))`; the next attempt is made at `retry_at`. (8) `SERVE`. (9) Rests only
while it waits for a background run, as (3). (10) As the table above.

**`ENDING`.** (1) Give every end back once nobody can reach the Sandbox (Part I §8). (2) Unreachable; nothing owed.
(3) K; a job, answer or `INTENT` → `SERVE`; else act. (4)–(5) The spawn end and the Workspace end, and every other end
held, given back (S7). (6) None. (7) **C8**: the give-back with `ctx.enter(ENDED)`. (8) `ENDED`. (9) Never rests.
(10) Lost before C8: `ENDING` again.

**`ENDED`.** `terminate` once no end is left [now, `sb/__init__.py:164-167`], in the first commit of an activation;
else Rest.

A late write of a lost poll (an S3 PUT still in flight) fails its condition once the next poll changed the file; where
versions can return, it can still land with the command's own content, which the write-back promises anyway.

**Per operation, inside `SERVE` (c)** (after `repeated` [now, `:195-205`]):

| Operation | Guard (re-checked; else refused) | Intent commit also | Backend operation | Result commit | Postcondition |
|---|---|---|---|---|---|
| `describe`, `status`, `narrow` | role | — | none | answer; `narrow`: new `execute` end | — |
| `bind` | the attachment read and checked (H10) | — | none | `ws = binding`, `binding = null`; `ok {}` | `ws` set iff `ok` |
| `run` | `setup ok`; attached: attachment read; `cwd` within the attached prefix, else `out_of_scope`; runtime not `DISPOSING`/`DISPOSED`/`LOST`-standalone | runtime `UNALLOCATED → PROVISIONING` if first | `lookup` where `UNCERTAIN`; `ensure`; `exec` | `RunResult`; runtime per §5.2 | `exit` is the command's; `changes` written or `uncertain` |
| `start` | as `run`; running commands < `parallel`, else `too_many_runs` | as `run` | `ensure`; `launch` | `{run, runtime}`; `commands[run] = running` | started at most once |
| `poll` | own run or manage | — | `poll` (writes back once at the end) | answer; `commands[run].status` | an ended run's answer is the same on every poll |
| `cancel` | own run or manage | — | `cancel` | `{cancelled}`; status `cancelled` | — |
| `suspend` | no running command, else `busy`; ability, else `unsupported` | — | `suspend` | runtime `DORMANT` | the backend confirmed the stop |
| `dispose` | manage | runtime `DISPOSING` [now, `:211-214`] | `dispose` (ends every process, background runs included) | runtime `DISPOSED`; every `commands` entry `running` → `cancelled` | later runs `disposed`; a later `poll` of a run it ended answers `cancelled` |
| settlement | §5.3 | §5.3 | ledger only | §5.3 | — |

### 5.2 Runtime status transitions

```
UNALLOCATED --first command's intent--> PROVISIONING --ensure: created--> READY <--> DORMANT
PROVISIONING --lost or no clear outcome--> UNCERTAIN --looked up by our ID--> READY | (created) READY | LOST
READY, DORMANT --gone--> attached: READY (generation + 1) | standalone: LOST
any but DISPOSED --dispose--> DISPOSING --confirmed--> DISPOSED
```

"Had a runtime" means `backend_id` is set: some `ensure` or `lookup` confirmed one. The first creation is the same
in both modes: `generation` 0, `found: created`.

| From | Event (in a result commit) | To |
|---|---|---|
| `UNALLOCATED` | first command's intent (C4) | `PROVISIONING` |
| `PROVISIONING` | `ensure` → created, `backend_id` (either mode) | `READY`, `generation` 0, `found: created` |
| `PROVISIONING` | `ensure` → `Unknown`, or the Worker lost after the reservation | `UNCERTAIN`; the command `uncertain` |
| `UNCERTAIN` | the next command: `lookup` → found | `READY`, `backend_id` set, `found: reused` |
| `UNCERTAIN` | `lookup` → absent (definite), `backend_id` null (none was ever confirmed) | `ensure` creates it: `READY`, `generation` 0, `found: created` (either mode) |
| `UNCERTAIN` | `lookup` → absent (definite), `backend_id` set | attached: `ensure`, `READY`, `generation + 1`, `found: recreated`; standalone: `LOST`, refused `runtime_lost` |
| `UNCERTAIN` | `lookup` → `Unknown` | stays; the command refused `runtime_unknown` (nothing ran) |
| `READY`, `DORMANT` | `ensure` found it gone | attached: `READY`, `generation + 1`, `found: recreated`; standalone: `LOST`, refused `runtime_lost` |
| `LOST` (standalone) | any later `run` or `start` | stays `LOST`; refused `runtime_lost {generation}` |
| `READY` | `suspend` confirmed, or a command finds it stopped by the backend | `DORMANT` |
| `DORMANT` | `ensure` resumed it | `READY`, `found: resumed` |
| any but `DISPOSED` | `dispose` intent, or C6a (`DISPOSE`) | `DISPOSING` |
| `DISPOSING` | `dispose` confirmed (also "nothing there") | `DISPOSED`; every `running` command `cancelled` |
| `DISPOSING` | Worker lost, or `dispose` → `Unknown` | stays `DISPOSING`; `dispose` again (by a new call, or by `DISPOSE`); `dispose` is idempotent by the creation ID |

**The reclaim race:** a sweep and a command each take the backend's per-runtime exclusion; the first wins; the loser
is a sweep that skips the runtime, or a command that finds it `DORMANT` and resumes it.

### 5.3 Settlement operations

Served in `SERVE` (c) on the local path: **C4** the intent (no `call_id`, no ledger reservation), the ledger
operation, **C5** the entry `DONE`, its reply and the changes below. A ledger that cannot be used: nothing past C4,
`RetryLater`; the intent is served again by `RECOVER`, which does a local operation again rather than answering
`uncertain` (`std/tool.py:360-367`).

| Operation | Between C4 and C5 | C5 also holds | Lost between C4 and C5 |
|---|---|---|---|
| `check_effect` | ledger `row`; fences per Part I §6 (`ended` for `process_gone`); reads only | — | `RECOVER` reads again |
| `record_resolution` | `Ledger.resolve(call_id, resolution)` (`effects.py:481-494`): the first `resolution_id` is kept | the settled entry `DONE` with the resolved answer ([`tool.md`](tool.md) §4.2); the `call_id` removed from every `resolvers` entry; reply `ok {recorded}` or `refused(already_resolved)` by what the ledger kept | `RECOVER` writes again; the same `resolution_id` is kept once, so the reply is the same |
| `reconcile` | none | reply `refused(unsupported)` | `RECOVER` answers again |
| `resolver` | none | the new `resolvers` entry and its duplicate end (S4) | `RECOVER` duplicates again; the earlier duplicate was never committed |
| `unsettled` | ledger `unsettled` | — | `RECOVER` reads again |

A resolution of a `start` whose result commit never happened leaves no `commands` entry to tidy; of a `dispose`, the
runtime stays as §5.2 has it (a new `dispose` settles the runtime, not the entry).

## 6. Backend interface

**[now] `SandboxBackend`** (`sb/backend.py:11-48`): `isolated`; `ensure(rid, attached) → created`; `exec(rid, argv,
rel, attached, tag)`; `launch`, `poll`, `cancel`, `dispose`; `ended(rid, call_id) → bool | None`; `unwritten(rid)`;
one-shot `run`. `NotAttachable` before running. Every operation is idempotent by the runtime ID [now,
`sb/runtimes.py:1-13`].

**[new] version 2:**

| Operation | Must guarantee |
|---|---|
| `describe() → {isolation, connections, modes, proves_ended, background, suspend, reclaim, network, enforces: [limit]}` | the truth; a limit not listed is not enforced; the driver's published abilities are the same on every Worker; a Worker whose installation gives less raises `NotHere` |
| `lookup(creation_id) → backend_id \| None` | `None` only when sure none exists; otherwise `Unknown` |
| `ensure(creation_id, generation, attachment \| None, policy) → {backend_id, found}` | create-if-absent by `creation_id`; never two runtimes for one ID; resumes a dormant one |
| `exec(backend_id, generation, argv, cwd, env, timeout_s, attachment) → {exit, timed_out, stdout, stderr, changes}` | the command runs at most once per call; `changes` per [`attachment.md`](attachment.md) §5; `WrongRuntime` if the runtime reached is not that generation |
| `launch`, `poll`, `cancel` | as [now]; `launch` idempotent by run ID |
| `suspend(backend_id)` | stops only under §7's exclusion |
| `dispose(backend_id \| creation_id)` | idempotent; ends every process first |
| `ended(backend_id, call_id) → bool \| None` | `True` only with proof by identity [now] |
| `unwritten(backend_id)` | [now] |

- **Failure kinds** (README §3): `NotSent`, `Rejected(kind)`, `Unknown`. `NotAttachable` is a `Rejected` before
  running [now]. A command whose runtime stopped answering is `Unknown` unless `ended` proves it finished.
- **The reclaim exclusion** is a backend guarantee: a per-runtime lock or the backend's own state, held across "no
  command running" and "stopped", taken by `exec` and `launch` before they start.
- **A backend never decides** the control state, an answer beyond its result and failure kind, a retry, any message
  or end, the role of an end, or when Entelia commits.

**Per backend:**

- **`process`** [now `LocalRuntime`, `sb/runtimes.py:58-302`]: a directory `<sandbox_root>/<id>`; no isolation;
  cannot prove that a command's processes have all ended; refuses `r` with `direct`.
- **`bwrap`** [now, `:305-340`]: every namespace unshared, read-only system directories, the copy at `/work`, a
  private `/tmp`; proves the end of a command by its pid namespace. [new] `direct`: the scope's directory bound at
  `/work` (`--ro-bind` for `r`), excluded paths masked with a tmpfs.
- **`container`** [now, `:343-442`]: a named container kept running; commands through `exec` under `timeout -s KILL`;
  proves an end only once the container is stopped. [new] `suspend` by stop; `direct` by a volume (`:ro` for `r`).
- **OpenSandbox [new]:** listing by our own metadata, pause and resume, expiry renewal, read-only volumes, background
  commands with status and logs; idle pausing only on some runtimes. No idempotency key for creation was found, so
  `lookup` by metadata (`entelia.creation = <id>`) must be enough. **The trial must show, before it is offered:** no
  duplicate runtime (a creation lost before its answer, then `ensure` again, leaves exactly one runtime, also with two
  Workers racing); recovery (the lookup finds the lost creation, and how soon; until then `Unknown` →
  `runtime_unknown`); a Worker lost during a command, a write-back and a `dispose`, each recovered by §5.1 item 10.

## 7. Lifetime, clean-up, trust boundaries

| Record | Leaves when | Never dropped while |
|---|---|---|
| `ends` entry | its channel is closed | it has an open call |
| `commands` entry | ended and its poll released; or cancelled by `CANCEL` with its end gone | running; its write-back owed |
| `record` entry | as [`workspace.md`](workspace.md) II §7 | unsettled |
| `attaching` entry | its job is served or refused | its `attach` call is open |
| `returns` entry | transferred | — |
| the runtime | `dispose`, self-dispose, or the backend's `lifetime_s` | a command runs, a write-back is owed |

Trust boundaries: Part I §9.

## 8. Traces

S is a commit of the Sandbox, W of the Workspace, C of the caller.

1. **Normal attached run.** C: `call {1, run [make]}`. S: H1 → `attaching`; `SERVE` → `ATTACH`: `call attach`. W: `ok {attachment}`.
   S: H10 → `work`; C4 intent (runtime `PROVISIONING`); reserved; `ensure` → created; pull; run; write back; C5 `ok
   {exit 0, changes, runtime {generation 0, found created}}`, runtime `READY`.
2. **Refused.** C: `run` with `cwd` outside the prefix. S: `SERVE` (c) re-check after the attachment: C3 `refused(out_of_scope
   …)`; nothing ran. Attachment refused: W `refused(no_scope)`; S: H11 `refused(attach_failed)` [now].
3. **Partly failed.** The command exits 2 after changing two files; one conflicts. C5 `ok {exit 2, changes {written:
   [a], conflicts: [b], complete: true}}`.
4. **Stopped.** C: `start`; S: `ok {run}`. C: `cancel {run}` (H2 → `work`, no attach); S: `ok {cancelled: true}`. C:
   `poll` (attach, write back); S: `ok {status: cancelled, exit: -9, changes}`.
5. **Recovered.** S (W1): C4 intent of `run`, reserved, the command runs; W1 dies. S (W2): `SERVE` (a) → `RECOVER`: C2 `uncertain
   {call_id}`. Next `run`: the write-back takes the lost command's changes along (`unwritten`).
6. **Lost runtime.** Attached: `ensure` creates it again; `ok {…, runtime {generation 1, found recreated}}`.
   Standalone: `refused(runtime_lost {generation 0})`, runtime `LOST`; again on the next run; the owner: `dispose`.
7. **Refused bind** [new]. Manage: `bind {ws: E}`. S: H4 → `binding = E`, `attaching`; `ATTACH`: `call attach` on E. W:
   `refused(no_scope)`. S: H11 `answers += not_attachable {why: no_scope}`, `returns += {E, via: M}` (M, the
   management end the `bind` came through), `binding = null`; K: C1 reply and E transferred over M, back to the
   requester (B6). Had the requester given M back first, E would go back over itself to the Workspace. Accepted instead: H10 keeps the attachment; `SERVE` (c) C5
   `ws = E`, `binding = null`, `ok {}`.
8. **Owner gone** [new]. The last management end is given back while one execution end remains. S: `SERVE` (d) → `DISPOSE`: C6a
   `DISPOSING`; `dispose`; C6b `DISPOSED`; later `run` through the execution end: `refused(disposed)`.

## 9. [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §3: `poll` and `cancel` check only the run ID: `sb/__init__.py:198-199`, `:261-267`; no Sandbox for a subagent
  (since #7): `packages/agent/src/entelia_agent/harness.py:199-205`.
- §4.1: `RunId` `sb/__init__.py:78-83`; `Output` `sb/runtimes.py:54-55`; `Changes` `sb/attachment.py:341-355`; `Found`
  `sb/__init__.py:268-270`.
- §4.2: `bind` `sb/__init__.py:226-232`; `run` `sb/__init__.py:200-202`, base `env` `sb/runtimes.py:44-51`, `exit: -1`
  `sb/runtimes.py:87-88`; `start` `sb/__init__.py:271-274`, 3600 s `sb/runtimes.py:201`; `poll`
  `sb/runtimes.py:230-259`; `cancel` `sb/__init__.py:266-267`; `status` `sb/__init__.py:222-225`; `dispose`
  `sb/__init__.py:248-249`, `sb/runtimes.py:279-288`; settlement `std/tool.py`; mount `sb/runtimes.py:315`.
- §4.3: proving an end `sb/runtimes.py:299-302`, `:322-340`, `:419-426`; container network `sb/runtimes.py:358`.
- §5: `unresolved_effects` `std/tool.py:202`; `attach_failed` `sb/__init__.py:157`; `not_attachable` `:276-277`;
  `out_of_scope` `:256-258`; `unknown` status `sb/runtimes.py:235-236`; `uncertain` on a failed write-back
  `sb/__init__.py:278-279`, `exit: -1` `sb/runtimes.py:414`, `poll` `sb/__init__.py:261-265`.
- §6: class `sb/__init__.py:106`; the manifest saved last `sb/attachment.py:429`; the tests that show `poll`
  repeat-safe are §10 below.
- §7: one at a time `std/tool.py:164-168`.
- §8: one per session `packages/session/src/entelia_session/provider.py:186-197`; first command
  `sb/runtimes.py:108-123`; `lost` count `sb/__init__.py:234-243`; the closer's `dispose`
  `packages/session/src/entelia_session/user.py:873-881`; ending by itself `sb/__init__.py:188-193`, held by an
  unsettled effect `tests/test_sandbox_calls.py:201`.
- §9: container resources `sb/runtimes.py:355-359`; `command_s` `sb/runtimes.py:63`; `background_s`
  `sb/runtimes.py:201`; `output_bytes` `sb/bounded.py:11`, never blocked `sb/bounded.py:1-3`; `copy_bytes`
  `sb/runtimes.py:64`; finished runs `sb/runtimes.py:171-179`.
- §10: the attached example is `examples/compositions/script_runner.py`.

| # | Today | Proposed |
|---|---|---|
| 1 | every end may `poll`, `cancel`, `status`, `dispose` (`sb/__init__.py:198-205`, `:248-249`) | management and execution ends; `unknown_run` for another end's run |
| 2 | no standalone mode (`:203-204`) | `mode: standalone`; never attaches |
| 3 | `requires: [workspace/v1]` (`sb/entelia.yaml:37`) | only an attached Sandbox needs a Workspace end |
| 4 | `run {argv, dir}` | `run {argv, cwd, timeout_s, env}` |
| 5 | exit -1 and text for a timeout (`sb/runtimes.py:87-88`) | `exit: null, timed_out: true` |
| 6 | container command whose CLI stopped answering: `ok` exit -1, then write-back (`sb/runtimes.py:414`, `:150`) | `uncertain` unless `ended` proves it finished |
| 7 | output a bare string, cut silently | `Output {text, cut, bytes}` |
| 8 | change lists cut with `"(n more)"` (`sb/attachment.py:345-355`) | `complete: false` |
| 9 | runtime ID from executor and `bind` call (`sb/__init__.py:230-231`) | from the creation identity alone |
| 10 | runtime `{disposing, provisioned, lost}`, no backend ID | `status`, `generation`, `backend_id` |
| 11 | no `describe`, `suspend`, `narrow`, policy | added; policy in the state |
| 12 | `poll` of an unknown run is `ok {status: unknown}` | `refused(unknown_run)` |
| 13 | the Sandbox reads the Workspace's configuration, identity entry, lock and `.entelia` rule itself (`sb/attachment.py:1-32`) | only the attachment and its kind's rules |
| 14 | `attach` with no arguments (`sb/__init__.py:179`) | `attach {mode, connection, kinds}` |
| 15 | one Sandbox per session, in the session's Registry | one per Agent by default, through a Provider |
| 16 | the driver table written twice (`sb/__init__.py:22-23`, `sb/runtimes.py:454-458`) | once |
| 17 | `status` lists only `run` intents (`sb/__init__.py:223`) | own `commands` |
| 18 | limits per Worker (`sb/runtimes.py:63-64`, `:201`) | committed `policy` |
| 19 | a runtime lives until someone calls `dispose` (`sb/__init__.py:192`) | self-dispose when no management end is left; `lifetime_s` |
| 20 | `poll` treated as a read | an effect; `repeat_safe` only once tested |
| 21 | a lost runtime is always recreated (`sb/__init__.py:234-243`) | attached: recreated; standalone: `runtime_lost` |
| 22 | any end's first `bind` holds, unchecked (`:226-232`) | management end only, once, checked by an `attach` |
| 23 | role, typed-field and state checks in `unfit`, in the state function | in the handler, re-checked before the intent |
| 24 | one state function `serve` checks the policy, attaches, serves, cancels, disposes and ends (`sb/__init__.py:161-174`) | `CHECK`, `SERVE`, `RECOVER`, `ADOPT`, `ATTACH`, `CANCEL`, `DISPOSE`, `ENDING`, `ENDED`, one responsibility each (README §8a, 26 December) |

**Gaps found in the code:**

- `poll`, `cancel`, `dispose` and `status` check no caller (`sb/__init__.py:261-267`, `:248-249`).
- The container driver answers `ok` with exit -1 when the CLI timed out (`sb/runtimes.py:414`), and `exec` then writes
  back while the command may still run inside (`:143-150`).
- A command that could not start (`OSError`) is `ok` with exit -1 (`sb/runtimes.py:85-86`).
- `unreachable` requires the runtime to be disposed (`sb/__init__.py:192`): a Sandbox whose owner never disposes never
  ends, and its runtime is never removed.
- [new] A refused `bind` (`not_bindable`, `sb/__init__.py:227-228`) keeps the Workspace end transferred with it: it is
  in no field, so it is never given back, and `unreachable` (`:193`) never holds again because that end is neither
  `spawn` nor `ws`. The Sandbox can then never end. Fix: H5, `returns`, S5.
- [new] `cancel` (and `poll` in `r` mode) asks the Workspace for an attachment first (`RUNS`, `:77`, `:142-147`),
  though it uses none: a Workspace that refuses or no longer answers makes a running command impossible to cancel.
  Fix: H2.
- [new] A run waiting in `attaching` whose `attach` call is never answered (the Workspace channel closed) waits for
  ever, with nothing to end it. Fix: when the channel of `ws` or `binding` is closed (its far end came back), `ATTACH`
  refuses every job waiting on it.
- [new] A `Stop` or other protocol notice sent to a Sandbox is deferred for ever (`std/keyed.py:187-191`), with no
  condition, so that channel can never be closed. Fix: H14.
- The runtime root is the Worker's local disk; a replacement Worker on another host recreates the runtime and cannot
  see started runs (`docs/spec/proposals/sandbox-runtime-lifecycle.md` §5.2).
- `write_back` on S3 reads each whole object to compare digests (`sb/attachment.py:234-240`), though the ETag is known.
- The `process` driver runs commands as the Worker's user with the host's whole filesystem; `r` is not enforced for
  them, only by skipping the write-back.

## 10. Tests

**Implementation tests** (against this Part II):

- every handler row H1–H15: each refusal, each role, `unknown_run`, deferral with its condition, an `attach` answer in
  any order with other calls, a refused `bind` (each reason, before and after its `attach`) sending its Workspace end
  back to the requester over the `bind`'s own end in the commit of the refusal, and over itself when that end's
  channel already came back (B6), notices and stray replies consumed;
- each state (`CHECK`, `SERVE`, `RECOVER`, `ATTACH`, `CANCEL`, `DISPOSE`, `ENDING`, `ENDED`) per guard, with the Worker
  killed at each commit position C0–C8 and at each row of §5.1 item 10; `SERVE` never sends `attach` nor calls
  `cancel`/`dispose` of its own (only for a served call); independent `attach` calls sent together by `ATTACH`;
  every runtime transition of §5.2;
- `bind`: `binding` set by H4 and moved to `ws` only at C5 or to `returns` by H11; a `run` while the `bind` is open
  refused `unbound`; the binding channel closed before the answer; `dispose` with background runs leaves them
  `cancelled`; a standalone first run creates generation 0; each row of §5.3 killed between C4 and C5;
- decided 27 December: a second `bind`, and a `bind` through an execution end, refused; a lost standalone runtime
  refuses every later command `runtime_lost` and none is created; a Worker unable to enforce the policy commits
  nothing (`NotHere`) while another serves; a policy the driver can never enforce is `unsupported_policy`; a `poll` on
  `filesystem/v1` and `s3/v1` never `fenced` or `superseded`;
- no `refused` hides an effect: each backend fails before, during and after a command; the container whose CLI stops
  answering is `uncertain`;
- reclaim exclusion: a sweep and a `run` raced many times; no command ends `uncertain` because of the sweep;
- poll repeat safety (correction 1): a Worker killed at each `poll` row, on `filesystem` and `s3`, with another writer
  changing one of the files in between; the repeated poll never overwrites that change;
- lifetime: many Agents with Sandboxes created and ended; no runtime, folder, process or record left over; the last
  management end given back disposes of the runtime.

**Protocol conformance** (from Part I alone): a standalone computation and an attached build by an outside executor;
roles and `unknown_run`; every answer of §5 provoked; the plan's proofs (C.5.9): a read-only Agent with no Sandbox; a
Python executor with a standalone Sandbox; a real project built in Docker and on OpenSandbox with file sync; an edit
seen by the Sandbox and a script's change seen by the Workspace, for `copy` and `direct`; two writers on one file; links
leading outside the scope; writes through a read-only attachment; a subagent held to its scope by every route. An
in-memory Sandbox written from Part I replaces this one under `script_runner` with no caller change; the backend
swapped (`bwrap` for `container`) and the internal state reshaped with no caller change; used without Registry,
Provider or Agent (`tests/test_compositions.py:90-95` [now]).

---

## Open questions

Settled by the 27 December decisions: standalone runtime lost: `runtime_lost`, §8; `NotHere` apart from
`unsupported_policy`, §9; `bind` through the management end, once, §4.2; runtimes per user limited by the backend,
§9.
Settled 28 December and written in above: B6 (the Workspace end of a refused `bind` goes back to the requester that sent
it, over the `bind`'s own end; H5, H11, `returns`, S5).
