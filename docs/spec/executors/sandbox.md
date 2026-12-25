# Sandbox (`std.sandbox`)

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)). **[now]** is `entelia-sel` `2534320`, with a file and line; **[new]** is proposed.
How a Sandbox binds to a Workspace end is its own contract, [`attachment.md`](attachment.md); this file uses only
that contract and never the Workspace's internals. Formal and the Engine are not changed.

Paths in references: `sb/` is `packages/sandbox/src/entelia_sandbox/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it does.** It runs commands (`argv`, no shell) in an isolated runtime, one at a time or in the background,
  and reports what they did. A Sandbox is **standalone** (its own files only) or **attached** to one Workspace scope,
  read-only (`r`) or read-write (`rw`), for its whole life.
- **What the caller writes:** `self.call(ctx, sandbox, {"op": "run", "argv": ["python", "main.py"], "cwd":
  "/project"}, "run")`. Inside, the Sandbox attaches, creates or reuses the runtime, checks limits, runs, writes
  changes back and recovers, as its own state and transitions. The caller orchestrates none of it.
- **What it does not do.**
  - It is not a shell session: `cd` and `export` do not carry over. Every command states its `cwd` and `env`.
  - It is not where files of record live; the Workspace is. Installed packages, temporary files and processes live
    in the runtime, only as long as the runtime does.
  - It does not undo a command's file changes when the command fails.
  - It does not know Agents, prompts, Skills or conversations. It knows no other caller's commands.
  - It is not a scheduler: it never starts a command by itself, and never repeats one.
  - It does not count runtimes per user; the backend does (§5.3, decided 27 December).

## 2. Ends and authority

**[now]** every end can do everything: `run`, `start`, `poll`, `cancel`, `status` and `dispose`; `poll` and `cancel`
check the run ID but not who asks (`sb/__init__.py:198-199`, `:261-267`). Any holder can stop the Sandbox for everyone.

**[new] Running and managing are separate rights, carried by different ends,** as Workspace scopes are:

| End | May | Obtained |
|---|---|---|
| **management** | everything an execution end may; `bind`, `suspend`, `dispose`, `narrow`; see and `poll`/`cancel` every command | the creator's handover end: the Sandbox records the role for its side of it at creation |
| **execution** | `describe`, `run`, `start`; `poll` and `cancel` only commands started through this same end; `status` of its own commands | `narrow {}` through a management end |
| any other end (a duplicate from a Registry `lookup` or a provider grant) | nothing: `refused(no_scope)` (README §6; `unbound` is kept for a Sandbox with no Workspace end) | — |

- **`narrow` makes an execution end from a management end, never the reverse.** An execution end cannot `narrow`.
- **A run ID is a name, not a right.** A `poll` or `cancel` of a run started through another end is answered
  `unknown_run`, as for one that never existed. To let someone follow a command, pass on the end that started it.
- **Authority over files is the attachment's** ([`attachment.md`](attachment.md)): a command sees only the scope
  the Workspace attached, in the Sandbox's mode, never more.
- **Sharing.** A Sandbox is shared only by passing an execution end. Whoever passes one gives every holder of it
  the right to run commands over the whole attached scope in its mode. So an execution end is passed only to a holder
  whose own Workspace scope and mode are at least as wide as the Sandbox's (§5.5).

## 3. Operations

### 3.1 Common types

| Type | Definition |
|---|---|
| `Mode` | `"standalone"`, `"r"`, `"rw"`, fixed at creation [new] |
| `RunId` | `run-` and 16 hex digits, the same on every Worker and retry [now, `sb/__init__.py:78-83`] |
| `Output` | `{text: str, cut: bool, bytes: int}`: the last `output_bytes` of a stream, whether more was printed, how much [new; now a bare string, the last 8 KiB, `sb/runtimes.py:54-55`] |
| `Changes` | `{written: [str], deleted: [str], not_deleted: [str], conflicts: [str], pulled: [str], complete: bool}` [new `complete`; now the lists, cut with `"(n more)"`, `sb/attachment.py:341-355`] |
| `Found` | `{generation: int, found: "created" | "reused" | "resumed" | "recreated"}` [now `runtime: created/reused/recreated`, `sb/__init__.py:268-270`] |
| `RunResult` | `{exit: int | null, timed_out: bool, stdout: Output, stderr: Output, changes: Changes | null, runtime: Found}` |

- `changes` is null for a standalone or `r` Sandbox, and for a `direct` connection, where nothing is synchronised.
- `changes.complete` is true only when every list is whole and the connection is `copy` ([`attachment.md`](attachment.md) §6).
- Paths in `Changes` are relative to the attached prefix [now].

**Common refusals:** `unknown_op`, `too_large`, `released`, `conflict` (same key, other request) [now];
`bad_request {field}` [now without the field]; `no_scope` (the end carries no role), `not_permitted` (the end's role
does not allow the operation) [new]; `unresolved_effects` (64 unsettled effects through this end) [now,
`std/tool.py:202`].

**Effect class: `nonrepeatable`, one class for the executor** [now, `sb/__init__.py:106`]. Every operation runs at
most once. If the Sandbox's Worker is lost while one may have run, the answer is `uncertain`; nothing is run again by
itself. Per-operation `repeat_safe` (§3.3, `describe.effects`) says only whether the caller may send again under a
new key; it never settles the first call (§6).

### 3.2 Operations, one by one

**`describe {}` [new]** → `{mode, connection: "copy" | "direct" | null, isolation, mount: str, policy, abilities,
effects, ops, offer}`

- `effects`: as [`tool.md`](tool.md) §4: class `nonrepeatable`, the repeat-safe and `effect_free` operations, and
  the `fences` of §3.3.
- `ops`: `{<op>: {revision: str}}` for every operation offered (README §6).
- `offer`: `{tools: [ToolEntry]}` (`agent.md` I.3, "Standard bindings"): `run`, and where `background`, `start`,
  `poll` and `cancel`, each with its `operation`, `input_schema`, `answer: "result"`, `paths` (`cwd`), `files:
  "changes"` in an `rw` mode, `stop: {op: "cancel", field: "run"}` for `start`, and `revision` from `ops`. Data
  only.
- `isolation`: `none`, `namespaces`, `container`, `vm` (what the backend gives).
- `mount`: where the attached scope appears inside the runtime (`/work` [now, `sb/runtimes.py:315`]).
- `policy`: the effective limits (§5.4). `abilities`: `background`, `suspend`, `reclaim`, `proves_ended`
  (`always` | `when_stopped` | `never`), `network` (what can be allowed).
- Any role. Changes nothing outside.

**`bind {ws: endpoint}`** (the Workspace end transferred with the call) → `{}` [now, `sb/__init__.py:226-232`]

- [now] the first `bind` through any end holds; later ones are `not_bindable`.
- [new] **management end only, and once** (decided 27 December): an execution end or any other end is refused
  (`not_permitted`, `no_scope`), and once `ws` is set, by `bind` or at creation, every later `bind` is
  `not_bindable`. Not in a standalone Sandbox (`standalone`). The Sandbox asks the Workspace for an
  attachment at once ([`attachment.md`](attachment.md) §3) to check mode and kind; on refusal it gives the
  Workspace end back over the caller's end and answers `refused(not_attachable {why})`.
- Refusals: `not_bindable` (already bound, or the end not transferred), `standalone`, `not_attachable`, `no_scope`,
  `not_permitted`.
- A Sandbox may also be created already bound (`ws` in its initial state) [now, `INIT`, `sb/__init__.py:109`]; that
  creation counts as its one binding. Either way the Workspace end arrives by transfer after the handover (Formal),
  and a Sandbox is never rebound (§5.1).

**`run {argv: [str], cwd?: str, timeout_s?: number, env?: {str: str}}`** → `RunResult`

- [now] `run {argv, dir?}` (`sb/__init__.py:200-202`, `:252-259`). [new] `cwd` replaces `dir`; `timeout_s` and `env`
  are new.
- `cwd`: attached, an absolute Workspace path within the attached prefix (default: the prefix), mapped into the
  runtime; standalone, a path relative to the runtime's work directory (default: its root).
- `timeout_s` at most `policy.command_s` (default it). `env` adds variables to a fixed base [now base `PATH`, `LANG`,
  `ENTELIA_CALL`, `sb/runtimes.py:44-51`]; `ENTELIA_CALL` cannot be set. **Secrets never go in `env`:** requests are
  committed.
- Before the command: attach (attached only), create or resume the runtime, pull Workspace changes (`copy`).
  After: write changes back (`rw`, `copy`).
- **A failed command is `ok` with its exit code** [now], and undoes no file change. `exit: null, timed_out: true`
  when the time limit killed it [new; now `exit: -1` with "killed after" in `stderr`, `sb/runtimes.py:87-88`].
- Refusals (nothing ran): `unbound` (attached mode, no Workspace end), `disposed`, `attach_failed` (the Workspace
  refused the attachment) [now, `sb/__init__.py:157`], `not_attachable {why}` (the attachment cannot be used: size,
  kind, storage away) [now, `:276-277`], `out_of_scope` (`cwd` outside the prefix) [now, `:256-258`], `limit {name,
  max}` [new], `runtime_unknown` (the runtime's existence cannot be told, §5.2) [new], `runtime_lost {generation}`
  (standalone only, §5.2: the runtime is gone and is never re-created by the Sandbox) [new], `unsupported_policy
  {name}` (§5.4) [new].
- `uncertain {call_id}`: the Worker was lost once the command may have started [now]; the write-back failed or could not finish [now,
  `sb/__init__.py:278-279`]; the runtime stopped answering during the command and the backend cannot prove the
  command ended [new; now `ok` with `exit: -1`, `sb/runtimes.py:414`].
- Repeat: **no.** A command may have run; see §6.

**`start {argv, cwd?, timeout_s?, env?}`** → `{run: RunId, runtime: Found}` [now, `sb/__init__.py:271-274`]

- Launches the command in the background and answers at once. `timeout_s` at most `policy.background_s`
  [now fixed 3600 s, `sb/runtimes.py:201`].
- Refusals: as `run`, and [new] `too_many_runs {max}` when `policy.parallel` background runs are running.
- `uncertain`: the Worker was lost once the run may have started. Repeat: no.

**`poll {run: RunId}`** → `{status: "running"}` or `{status: "exited" | "cancelled", …RunResult}` or
`{status: "lost"}` [now, `sb/runtimes.py:230-259`]

- **Not a plain read.** The first `poll` that finds the run ended writes its changes back to the Workspace (`rw`,
  `copy`) and keeps the answer; later polls return it. A poll of a running run, or of an `r` or `direct` Sandbox,
  writes nothing.
- `lost`: the run's waiter is gone with no exit (its host restarted); its effects are unknown.
- Refusals: `unknown_run` [new: also for another end's run; now `{status: "unknown"}` as an `ok`,
  `sb/runtimes.py:235-236`].
- `uncertain`: the Worker was lost during the poll (the write-back may have happened in part), or the write-back
  failed [now, `sb/__init__.py:261-265`].
- Repeat: **yes, on two conditions** to be shown by the tests of Part II §9 before `describe.effects` lists it:
  every write-back file change is conditional on the version pulled before the command ([`attachment.md`](attachment.md)
  §6), and the copy's manifest is saved only after the whole write-back [now, `sb/attachment.py:429`]. A repeated poll
  then finishes what the first left; a late write of the first poll fails its condition. **Fenced** only where the
  storage's versions never recur: once a later poll has finished the write-back, every file the first could still
  write is at another version. Neither `filesystem/v1` nor `s3/v1` gives that (their versions can recur,
  [`attachment.md`](attachment.md) §4), so on both the first poll's entry stays until decided from evidence
  (README §5).

**`cancel {run: RunId}`** → `{cancelled: bool}` [now, `sb/__init__.py:266-267`]

- `true` if it was running and is stopped now; a cancelled run may have had effects: poll it for what it left.
- Refusals: `unknown_run` [new]. Repeat: yes. Fenced once the run has ended and the backend proves it
  (`proves_ended`; a lost cancel can stop nothing more).

**`status {}`** → `{mode, runtime: {status, generation, backend_id?}, commands: [{run, status}]}`

- [now] `{driver, runtime, running}` from committed state (`sb/__init__.py:222-225`). [new] an execution end sees only
  its own commands; a management end all.

**`suspend {}` [new]** → `{status: "dormant"}`

- Management end. Writes back what is unwritten, then stops the runtime's processes; files and installed packages
  stay where the backend keeps them. The next `run` resumes it (`found: resumed`).
- Refusals: `busy {runs}` (a background run is running), `unsupported` (the backend cannot suspend), `disposed`.
- `uncertain`: the Worker was lost during it; the runtime may be stopped or not; the next command checks (§5.2).
  Repeat: yes, because the backend suspends only under the exclusion of §5.3, so a late suspend cannot stop a
  running command. Its entry closes by the backend's evidence, or fenced only where the backend declares
  `effect_deadline_ms`.

**`dispose {}`** → `{disposed: bool}` [now, `sb/__init__.py:248-249`]

- [new] management end only. Cancels every started run, removes the runtime; later runs are `disposed`
  [now, `sb/runtimes.py:279-288`].
- `uncertain`: the Worker was lost during it. Repeat: yes (removal is idempotent by the runtime's ID). Fenced once
  the runtime is `DISPOSED` (no runtime of that ID is made again); the first entry then closes as `superseded {by}`.

**`narrow {}` [new]** → `{ep}`: a new execution end, transferred in the same commit. Management end only.

**`check_effect`, `record_resolution`, `resolver`** [now, `std/tool.py`]: settling an `uncertain` command (README §5).
`reconcile` and `unsettled` [new, [`tool.md`](tool.md)]: `check_effect` reports a fence (`fenced`) for a `cancel` of
a run the backend proves ended, a `dispose` of a `DISPOSED` runtime and a `poll` whose write-back a later poll
finished (only on a storage whose versions never recur); nothing is `happened` or `not_happened` from a later call's
success. `describe`, `status`, `bind` and `narrow` are `effect_free` (closed with `no_effect`). A command's own
outcome is never reconciled by the Sandbox.

**Superseding (README §5, decided 27 December).** A lost call closes as `superseded {by}` only when all hold: it is
fenced; the later call came through the **same end** and names the same run (for `poll`, `cancel`) or the same
runtime (`suspend`, `dispose`); the later answer shows the requested effect achieved; and this specification says
superseding is safe for the operation. It says so only for: `poll`, when the later poll answers the run ended with its
write-back finished (`changes.complete` true, or every file written or a recorded conflict); `cancel`, when the later
answer is `ok` (`cancelled` true or false: either way the run no longer runs); `suspend`, when the later answer is
`dormant`; `dispose`, when the later answer is `disposed: true`. **Never** for `run` or `start`: a later command is
another command.

### 3.3 Summary

| Operation | Role | Outside effect | `repeat_safe` | Fenced when (fence) |
|---|---|---|---|---|
| `describe`, `status` | any | none | yes | — |
| `bind`, `narrow` | management | none (state) | yes | — |
| `run`, `start` | execution | a command | **no** | never by the Sandbox |
| `poll` | execution (own runs) or management | the first write-back of an ended run | yes, once tested (§3.2) | a later poll finished the write-back (`version`), only where versions never recur: not on `filesystem/v1` or `s3/v1` |
| `cancel` | as `poll` | stops a run | yes | the run has ended, proven by the backend (`process_gone`) |
| `suspend` | management | stops processes | yes (backend exclusion) | where `effect_deadline_ms` is declared (`deadline`) |
| `dispose` | management | removes the runtime | yes | the runtime is `DISPOSED` (`process_gone`) |

## 4. Capabilities

`describe` reports them. What differs by backend:

| | `process` [now] | `bwrap` [now] | `container` [now] | OpenSandbox [new] |
|---|---|---|---|---|
| isolation | `none`: runs as the Worker's user, sees the host | `namespaces` (Linux) | `container` | `container` or `vm`, by its runtime |
| proves a command ended | `never` [now, `sb/runtimes.py:299-302`] | `always` [now, `:322-340`] | `when_stopped` [now, `:419-426`] | to be shown by the trial |
| connections | `copy` | `copy`, [new] `direct` | `copy`, [new] `direct` | `copy`, [new] `direct` (read-only volumes) |
| mode `r` with `direct` | refused: cannot enforce `r` | yes, read-only bind | yes, read-only volume | yes |
| background runs | yes, on the same host | yes | yes | yes, with status and logs |
| suspend | no (nothing to stop) | no | [new] yes (`docker stop`) | yes (pause, resume) |
| reclaim by the backend | no | no | no | only where its runtime pauses idle ones, and only if the exclusion rule holds (§5.3) |
| network | the host's | none | none [now, `sb/runtimes.py:358`] | by its policy |
| limits it can enforce | command time, output | command time, output, processes (namespace) | memory, processes, command time, output [now 512 MB, 128] | per its API |

A caller states the isolation it needs (`policy.isolation`); a driver that cannot give it is refused at setup
(§5.4). `isolation` names only what the backend enforces physically; limits kept by the Sandbox Worker's own code
are named apart (§5.7).

## 5. Guarantees and limits

### 5.1 Lifetimes

Three lifetimes, kept apart:

| What | Lives | Holds |
|---|---|---|
| the caller (an Agent, any executor) | its own conversation or work | its working directory, which files it read and their versions |
| the Sandbox executor | from creation to its end | its ends, its mode and binding, the runtime's identity and generation, the command record |
| the runtime | from the first command to `dispose`, or until lost | files of the copy, installed packages, temporary files, processes |

- **The runtime starts at the first command** [now, `sb/runtimes.py:108-123`] and is reused by later ones; never one
  per call or per turn.
- **Default [new]: one Sandbox per Agent,** made by `prov` through a Provider in the managed tree when first needed
  ([`provider.md`](provider.md) §5); the Agent holds the management end. A User Session hands out execution ends only,
  never a Registry entry (a `lookup` gives a duplicate with no role). [now: one per session, shared by its
  conversations, made by the Session Provider and bound once,
  `packages/session/src/entelia_session/provider.py:186-197`.]
- **A Sandbox is attached to one Workspace scope for life.** When its owner's Workspace changes, the owner disposes
  of the Sandbox it owns and makes a new one for the new Workspace; it never rebinds.
- **Who ends it:** the owner, the holder of the management end, disposes of it. A caller that was only lent an
  execution end gives that end back. [now: the User Session's closer calls `dispose` at the session's end,
  `packages/session/src/entelia_session/user.py:873-881`.]
- **Lifetime and clean-up [new]:** a finished command's record goes when its key is released (an ended background
  run's, after its poll is released); when the last management end is given back, the Sandbox disposes of the runtime
  itself, as nobody else can, once no background run is running (or after its `timeout_s`); the backend removes the
  runtime after `lifetime_s` where the policy sets one. A command in flight, an unsettled entry or unwritten changes
  are never dropped: the runtime is not disposed while a write-back is owed. [now: a runtime whose owner never
  disposes lives forever, Gaps.]

### 5.2 The runtime's states

```
UNALLOCATED --first command--> PROVISIONING --> READY <--> DORMANT
READY, DORMANT --gone--> LOST --rebuilt from the Workspace--> READY (generation + 1)
PROVISIONING, DISPOSING --no clear outcome--> UNCERTAIN --looked up by our ID--> READY | LOST | DISPOSED
any --dispose--> DISPOSING --confirmed--> DISPOSED
```

- **Two identities.** Our creation ID, fixed and committed before anything outside is done; the backend's own ID,
  committed when known [new: today only ours, `sb/__init__.py:45-53`].
- **`PROVISIONING` or `DISPOSING` with no clear outcome is `UNCERTAIN`:** the next command looks the runtime up by our
  own ID. If the backend cannot tell, the command is refused `runtime_unknown` and the runtime stays `UNCERTAIN`;
  **a second runtime is never created.**
- **A lost attached runtime** is rebuilt from the Workspace and reported `found: recreated`, `generation + 1`
  [now as `lost` count, `sb/__init__.py:234-243`]. What it held besides the Workspace's files (installed packages,
  temporary files, unwritten changes of a lost command) is gone.
- **A lost standalone runtime is reported `runtime_lost` and never re-created by the Sandbox** (decided 27
  December): the command that finds it, and every later `run` or `start`, is refused `runtime_lost {generation}`; its
  files are not invented again and no new empty runtime is made in their place. The runtime stays `LOST`. Its owner
  decides: `dispose` through the management end, then a new Sandbox (from its Provider, §5.1) if it still wants
  one [new].
- **The next command checks that it reached the same runtime,** by backend ID and `generation`. If not, the `LOST`
  rule applies.

### 5.3 Idle runtimes, without a scheduler

- **Who may stop an idle runtime:** the backend's own idle rule or expiry, an explicit `suspend` from the owner, or a
  Worker's background sweep. No new Engine or SDK timer. [now: a container runs until `dispose`.]
- **The danger:** one Worker finds the runtime idle while another is about to start a command in it; stopping it then
  leaves that command with an unknown result.
- **So starting a command and reclaiming a runtime exclude each other, per runtime** (a backend contract, Part II §5).
  A backend may reclaim only when:
  - no command is running, and none has an unknown outcome;
  - no command can begin between that check and the stop;
  - every file change has been written back to the Workspace, or recorded as a conflict;
  - the backend confirms that the runtime is stopped.
- **A backend that cannot exclude the two does not offer reclaim,** and says so in `describe`. Then runtimes stop only
  on `suspend` or `dispose`.
- **`suspend` is served by the Sandbox in order** with its other calls, so it cannot overlap a `run` of the same
  Sandbox. A sweep runs outside that order, which is why the rule is needed.
- **The number of runtimes per user** cannot be kept by one Sandbox's state. **The backend limits it** (decided 27
  December, [`provider.md`](provider.md) §5); a Provider counts nothing per user. A creation the backend refuses for
  that reason is a `Rejected` (README §3): the command is refused `limit {name: "runtimes"}` and nothing ran.

### 5.4 Policy and limits [new]

The policy is in the Sandbox's initial state, decided by its creator's Provider policy (Formal: "runtime
configuration in its initial data"). Fields, each `null` for "the backend's default, stated in `describe`":

| Field | Meaning | [now] |
|---|---|---|
| `isolation` | the least isolation required | none: the driver decides |
| `cpu`, `memory_mb`, `disk_mb`, `processes` | runtime resources | container: 512 MB, 128 processes (`sb/runtimes.py:355-359`) |
| `command_s` | the longest `run` | 30 s per Worker (`sandbox_timeout_s`, `sb/runtimes.py:63`) |
| `background_s` | the longest `start` | 3600 s per Worker (`sb/runtimes.py:201`) |
| `parallel` | background runs at once | unbounded |
| `output_bytes` | kept of each stream | 8 KiB (`sb/bounded.py:11`) |
| `copy_bytes` | largest attached scope for `copy` | 64 MiB per Worker (`sb/runtimes.py:64`) |
| `idle_s`, `lifetime_s` | idle time before `DORMANT`; total runtime life | none |
| `network` | `none`, `{allow: [host]}` or `open` | none (bwrap, container); the host's (process) |

- **No network means no package install and no Git fetch.** Network access is an explicit, allowed choice.
- **Committed, not per Worker (F1):** every field above, and the backend chosen for the driver, are in the state at
  creation; no Worker reads a limit from its own configuration [new; now `command_s`, `background_s`, `copy_bytes`
  are per Worker].
- **A limit a backend cannot enforce is refused at setup, not ignored. Two cases, kept apart** (decided 27
  December):
  - **This Worker is unfit (`NotHere`).** A Worker whose own backend for the committed `driver` cannot enforce the
    policy takes no step and commits nothing (`NotHere`, as for a Worker that cannot reach the backend [now, `reachable`, `std/tool.py:112-114`]);
    another Worker whose backend can will serve the Sandbox. Nothing is refused, and calls wait meanwhile.
  - **The guarantee is known impossible (`unsupported_policy`).** When the committed `driver`'s published abilities
    (Part II §5, `describe()`, the same for every Worker that hosts that driver) say a limit cannot be enforced,
    for instance `isolation: container` on `process`, or `r` with `direct` on `process`, the first activation
    commits `setup = <name>`, and every later operation but `describe`, `status` and `dispose` is refused
    `unsupported_policy {name}`. No Worker's own configuration can cause this answer.
- A request beyond a limit (`timeout_s`, `env` size) is refused `limit {name, max}`.

### 5.5 Subagents and sharing

- **Research needs no Sandbox,** and a subagent never receives the parent's by default [now since #7: no end to any
  service but model, narrowed Workspace, derived Auth and MCP is made for a child,
  `packages/agent/src/entelia_agent/harness.py:199-205`; `docs/spec/agent.md` §5.7].
- **[new] A subagent that must run commands gets its own Sandbox,** bound to its narrowed Workspace end.
- **Sharing the parent's is explicit,** through an execution end, and only if the subagent's Workspace scope and mode
  are at least as wide as the Sandbox's attached scope and mode. Otherwise a command would reach files the subagent
  may not.

### 5.6 What lasts

| What | Where | How long |
|---|---|---|
| project files | the Workspace's storage | until deleted there |
| working directory | the caller's state | the caller's |
| command record, runtime identity, generation | the Sandbox's state | until released or the Sandbox ends |
| installed packages, temporary files, processes | the runtime | while the backend keeps the runtime; lost with it, and `generation` shows that |
| secrets | Auth's store | never in a request, state or the runtime's `env` by request |

### 5.7 Trust boundaries

- **What the backend enforces:** the runtime's isolation (`describe.isolation`), and for `direct` the mount (read-only
  for `r`). `process` enforces nothing: its commands run as the Worker's user and see the host; `r` holds only because
  nothing is written back.
- **What the Sandbox's own Worker code keeps (trusted-Worker limits, not isolation):** in `copy`, the Worker reaches
  the storage with its own configuration ([`attachment.md`](attachment.md) §5), so the scope, the excluded paths and
  the conditional write-back are kept by trusted Sandbox Workers, not by the storage; the output cap; and on
  `process`, the command time. These limits are allowed (decided 27 December, C4) and are always named as trusted-
  Worker limits (`describe`: the attachment's `enforced: holder`), never reported in `isolation`. Runtime isolation
  limits what a **command** reaches; it does not limit what the Sandbox's Worker itself reaches.

### 5.8 Other guarantees and bounds

- **Order:** the Sandbox serves its calls one at a time, oldest first [now, `std/tool.py:164-168`]; a `run` holds the
  Worker for the command's time. Background runs proceed in parallel.
- **A command is never run twice** by the Sandbox, also not after a Worker failure or with the same key [now, H_NR].
- **Output:** the last `output_bytes` of each stream, the rest dropped while it is read; a command is never blocked
  on a full pipe [now, `sb/bounded.py:1-3`].
- **Finished background runs:** the last 256 are kept on the runtime's host; an older one polls as `unknown_run`
  [now, `sb/runtimes.py:171-179`].
- **State bound:** the Tool record, the commands table (at most `parallel` running, ended ones until their poll is
  released) and the ends table.

## 6. Failure and recovery, as the caller sees it

| Answer | Meaning | What to do |
|---|---|---|
| `ok {exit: 0}` | ran and succeeded | go on |
| `ok {exit ≠ 0}` or `timed_out` | ran and failed; its file changes stay | read the output; fix and run again under a new key |
| `ok` with `changes.conflicts` | a file changed on both sides; the Workspace kept its version, the runtime has the command's | read both, decide |
| `ok` with `runtime.found: recreated` | the old runtime was lost; installed packages and temporary files are gone | install again if needed |
| `refused(...)` | the command did not run | correct the request; `attach_failed`, `not_attachable`: check the Workspace end |
| `refused(runtime_lost)` | standalone: the runtime and its files are gone; the Sandbox makes no new one | the owner disposes of this Sandbox and gets a new one; a holder of only an execution end tells its owner |
| `refused(unsupported_policy {name})` | the committed driver can never enforce that limit | the creator makes a Sandbox with another driver or policy |
| `refused(runtime_unknown)` | the runtime's state cannot be told now | try later; the owner may `dispose` |
| `uncertain {call_id}` after `run`/`start` | the command may have run, and may have changed files | do not run it again blindly: read the files it would change, or poll; then settle the `call_id` (README §5) |
| `uncertain` after `poll`, `cancel`, `suspend`, `dispose` | not known whether it took effect | send it again through the same end under a new key. The later `ok` does not settle the first call: it closes as `superseded {by}` only under all the conditions of §3.2 (*Superseding*); otherwise it stays, listed by `unsettled`, until decided from evidence (README §5) |
| `poll → lost` | the background run's host restarted; effects unknown | inspect the files; start again if wanted |

**Files after any `rw` command:** the caller marks files it read before as stale, unless `changes.complete` lists
every change; a background command keeps them stale until it has ended ([`attachment.md`](attachment.md) §6).

## 7. Endpoint rules

- **Lending:** a management end makes execution ends by `narrow`; each is a new channel [new].
- **Giving back:** a holder gives an end back by transferring it over itself; the Sandbox closes the channel. Started
  runs of that end are cancelled when its last open call is answered [new]; their record stays until settled.
- **The Workspace end** is held by the Sandbox alone; it is never passed on or shown [now].
- **Ending:** the Sandbox ends by itself once no end is left but its spawn end and its Workspace end, the runtime is
  disposed or was never made, nothing is in flight and no effect is unsettled; it gives both ends back and terminates
  [now, `sb/__init__.py:188-193`, `:172-174`]. An unsettled effect holds it [now, tested
  `tests/test_sandbox_calls.py:201`].
- **What answers carry:** only `narrow` and `resolver` answers carry an end.
- **Ending words** (README §6): the Sandbox accepts `dispose` (removes the runtime, management end) and `suspend`;
  it takes no `stop`, `Stop` or `close`. The executor itself ends only as stated above.

## 8. Use with no Agent

A standalone computation, with only a Sandbox end (management or execution):

```python
self.call(ctx, s.box, {"op": "run", "argv": ["python3", "-c", "print(2**64)"], "timeout_s": 10}, "calc")
# answered(...): ok {exit: 0, stdout: {text: "18446744073709551616\n", cut: false, ...}} -> done
#                uncertain -> it may have run: do not repeat blindly
```

Attached, over a Workspace scope given at creation: `examples/compositions/script_runner.py` writes a script
through the Workspace, runs it with `{"op": "run", "argv": ["sh", "job.sh"], "dir": folder}` and reads its output
back. It holds two ends and nothing else of SEL [now].

---

# Part II: internal design

## 1. State

[now] `SandboxState` (`sb/__init__.py:66-74`): `format` 4, `ws`, `driver`, `runtime {id, disposing, provisioned,
lost, last_lost}`, `attaching`, `spawn`, `ended`, and the Tool state.

[new] `SandboxState` (format 5), extending `ToolState`:

| Field | Type | Set by | Invariant |
|---|---|---|---|
| `mode` | `"standalone" \| "r" \| "rw"` | creator | never changes |
| `connection` | `"copy" \| "direct" \| null` | creator | null iff standalone |
| `policy` | `Policy` (§5.4) | creator | never changes |
| `driver` | str | creator | [now, `:70`] |
| `ends` | dict[Endpoint, `"manage" \| "execute"`] | creator (its handover end: manage), `narrow` | an end is in it only while its channel is open; at least one `manage` entry until the creator gives it back |
| `ws` | Endpoint \| null | creator or `bind` | set at most once; null if standalone [now, `:69`] |
| `runtime` | `Runtime` | first transition | `id` set before any outside call; never changes |
| `commands` | dict[RunId, `Command`] | `start` | each `via` is an end in `ends` or one with an unsettled entry; running ones ≤ `policy.parallel` |
| `attaching` | list[`Attaching {job, asked, answer}`] | `run`, `start`, `bind` | [now, `:59-63`] each job is in `attaching` or `work`, never both |
| `setup` | `"unchecked" \| "ok" \| str` | first activation | once not `unchecked`, never changes |
| `spawn` | Endpoint \| null | creator | [now, `:73`] |
| `ended` | bool | ending | [now, `:74`] |

`Runtime`: `id: str` (our creation ID, `sbx-` + 20 hex from the executor's creation identity [new; now from the
executor and the `bind` call, `sb/__init__.py:230-231`]), `status: UNALLOCATED | PROVISIONING | READY | DORMANT |
LOST | UNCERTAIN | DISPOSING | DISPOSED`, `generation: int`, `backend_id: str | null`, `lost: int`,
`last_lost: Call | null` [now].

`Command`: `via: Endpoint`, `key`, `call_id: str`, `generation: int`, `status: "running" | "ended" | "cancelled" |
"lost" | "uncertain"`.

- **Initial states:** any creator fields with `runtime.status = UNALLOCATED`, empty tables.
- **Rest:** no work, no attaching, no answers owed, no intent. A running background command does not keep a Worker:
  it is observed by `poll`.
- **Termination:** as Part I §7: `ended` set, then `terminate` once no end is left [now, `sb/__init__.py:164-167`].

## 2. Handlers

| Message | Accept | Refuse (answered later) | Defer |
|---|---|---|---|
| `call` | `op ∈ OPS`, room, in turn [now, `std/keyed.py:146-165`] | `too_large`, `unknown_op`, `released`; resolver beyond rights [now]; [new] typed fields: `bad_request {field}`; [new] end not in `ends`: `no_scope`; role lacks the operation: `not_permitted`; `poll`/`cancel` of a run in `commands` with another `via` (execution end): `unknown_run` | full, same call waiting, out of turn [now] |
| `call` of `run`/`start` (attached), accepted | moved from `work` to `attaching` when it has no record entry and is not unfit [now, `sb/__init__.py:142-147`] | — | — |
| `reply` to our `attach` | `ok`: `answer` set, job back in `work` [now, `:149-155`] | otherwise: job answered `refused(attach_failed)` [now, `:156-157`] | — |
| `reply` to anything else | — | `strays` | — |
| `release` | shared [now] | — | a waiting call below it |

## 3. Transitions and control states

**One control state, `serve`** [now, `sb/__init__.py:161-174`]:

1. if `ended`: terminate when no end is left [now];
2. [new] if `setup == "unchecked"`: compare `policy` with the committed driver's published abilities; commit
   `setup` (`ok`, or the name of a limit the driver can never enforce); a Worker whose own backend cannot enforce
   the policy raises `NotHere` here and commits nothing (Part I §5.4);
3. send `attach` for each attaching job not yet asked [now, `:176-179`];
4. the shared Tool loop: recover open intents (`uncertain`), serve each call (§3 table), one commit each [now];
5. send `attach` for calls read with the `bind` they needed [now, `:170`];
6. if unreachable: give back every end, set `ended` [now, `:172-174`].

**Serving one call** (after `repeated` and the unfit check [now, `:195-205`]):

| Operation | Guard | Intent commit also | Invocation (once, same activation) | Result commit | Postcondition |
|---|---|---|---|---|---|
| `describe`, `status`, `narrow` | role | — | none (local) | answer; `narrow`: duplicate, record `execute`, transfer | — |
| `bind` | manage; `ws` null; not standalone; end owned [now, `:226-229`] | `ws` set | none; an `attach` call follows | answered when the `attach` answers: `ok`, or the end transferred back and `not_attachable` | `ws` set iff `ok` |
| `run` | execute; `setup ok`; attached: attachment read; runtime not `DISPOSING`/`DISPOSED` | runtime `UNALLOCATED → PROVISIONING` if first | `ensure`/`lookup` (§5); `exec` | `RunResult`; runtime `READY`, `backend_id`, `generation` | `exit` is the command's; `changes` written or `uncertain` |
| `start` | as `run`; running commands < `parallel` | as `run` | `ensure`; `launch` | `{run, runtime}`; `commands[run] = running` | the run is started at most once |
| `poll` | own run or manage | — | `poll` (writes back once at the end) | answer; `commands[run].status` updated | an ended run's answer is the same on every poll |
| `cancel` | own run or manage | — | `cancel` | `{cancelled}`; status `cancelled` | — |
| `suspend` | manage; no running command | — | `suspend` | runtime `DORMANT` | the backend confirmed the stop |
| `dispose` | manage | runtime `DISPOSING` [now, `:211-214`] | `dispose` | runtime `DISPOSED` | later runs `disposed` |

**Runtime status, per transition:**

| From | Event (in a result commit) | To |
|---|---|---|
| `UNALLOCATED` | first command's intent | `PROVISIONING` |
| `PROVISIONING` | `ensure` → created, `backend_id` | `READY` |
| `PROVISIONING`, `UNCERTAIN` | `lookup` → found | `READY` |
| `PROVISIONING`, `UNCERTAIN` | `lookup` → absent (definite) | create: `READY` (attached, or standalone whose runtime was never `READY`), or `LOST` then refused (standalone that had a runtime) |
| `PROVISIONING`, `UNCERTAIN` | `lookup` → `Unknown` | `UNCERTAIN`; the command refused `runtime_unknown` |
| `READY`, `DORMANT` | `ensure` found it gone | attached: `READY`, `generation + 1`, `found: recreated`; standalone: `LOST`, command refused `runtime_lost` |
| `LOST` (standalone) | any later `run` or `start` | stays `LOST`; refused `runtime_lost {generation}`; never re-created |
| `READY` | `suspend` confirmed, or a command finds it stopped by the backend | `DORMANT` |
| `DORMANT` | `ensure` resumed it | `READY`, `found: resumed` |
| any | `dispose` intent | `DISPOSING` |
| `DISPOSING` | `dispose` confirmed | `DISPOSED` |
| `DISPOSING` | Worker lost | stays; `dispose` again under a new key |

**Intents** (moved from Part I §3.1): each operation commits its intent with a ledger reservation, runs once, then
commits its result [now, `std/tool.py:199-216`]. Local operations (`describe`, `status`, `bind`, `narrow`) also
commit an intent first and are simply completed by a later activation [now, `std/tool.py:363-364`].

**Which runs when several could:** calls are served oldest first [now, `std/tool.py:175-183`]; an attaching call
waits for its attachment and does not block later calls.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `ends` keys | our end of each caller channel | the other end: the creator's handover; `narrow` | when the holder transfers it back: closed, entry dropped |
| `ws` | our end to the Workspace | never | at the Sandbox's end, over itself [now, `std/keyed.py:296-299`]; on a refused `bind`, over the binder's end [new] |
| `spawn` | our spawn end | never | at the end [now] |
| `resolvers` keys | resolver channels | `resolver` | when settled [now] |

## 5. Backend contract

**[now] `SandboxBackend`** (`sb/backend.py:11-48`): `isolated`; `ensure(rid, attached) → created`; `exec(rid, argv,
rel, attached, tag) → {exit, stdout, stderr, pulled, conflicts, synced}`; `launch`, `poll`, `cancel`, `dispose`;
`ended(rid, call_id) → bool | None`; `unwritten(rid)`; one-shot `run`. `NotAttachable` before running. Every operation
is idempotent by the runtime ID [now, `sb/runtimes.py:1-13`].

**[new] `SandboxBackend`, version 2:**

| Operation | Must guarantee |
|---|---|
| `describe() → {isolation, connections, modes, proves_ended, background, suspend, reclaim, network, enforces: [limit]}` | the truth; a limit not listed is not enforced. The driver's published abilities (what decides `unsupported_policy`) are the same on every Worker; a Worker whose installation gives less is unfit and raises `NotHere` |
| `lookup(creation_id) → backend_id \| None` | `None` only when it is sure none exists; otherwise `Unknown` |
| `ensure(creation_id, generation, attachment \| None, policy) → {backend_id, found}` | create-if-absent by `creation_id`; never two runtimes for one ID; resumes a dormant one |
| `exec(backend_id, generation, argv, cwd, env, timeout_s, attachment) → {exit, timed_out, stdout, stderr, changes}` | the command runs at most once per call; `changes` per [`attachment.md`](attachment.md) §6; `WrongRuntime` if the runtime reached is not that generation |
| `launch`, `poll`, `cancel` | as [now]; `launch` idempotent by run ID |
| `suspend(backend_id)` | stops only under the exclusion conditions of §5.3 |
| `dispose(backend_id \| creation_id)` | idempotent; ends every process first |
| `ended(backend_id, call_id) → bool \| None` | `True` only with proof by identity [now] |
| `unwritten(backend_id)` | [now] |

- **Failure kinds** (README §3): `NotSent`, `Rejected(kind)`, `Unknown`. `NotAttachable` is a `Rejected` before
  running [now]. A command whose runtime stopped answering is `Unknown` unless `ended` proves it finished.
- **The reclaim exclusion** (§5.3) is a backend guarantee: a per-runtime lock or the backend's own state, held across
  "no command running" and "stopped", and taken by `exec` and `launch` before they start.
- **Tests at three levels:** the common part on every backend; each declared ability; each backend's own limits
  [now `tests/test_sandbox_runtime.py`].

**Per backend:**

- **`process`** [now `LocalRuntime`, `sb/runtimes.py:58-302`]: a directory `<sandbox_root>/<id>`; no isolation;
  cannot prove that a command's processes have all ended (a child can leave its session); refuses `r` with
  `direct`.
- **`bwrap`** [now, `:305-340`]: every namespace unshared, read-only system directories, the copy at `/work`, a
  private `/tmp`; proves the end of a command by its pid namespace. [new] `direct`: the scope's directory bound at
  `/work` (`--ro-bind` for `r`), excluded paths masked with a tmpfs.
- **`container`** [now, `:343-442`]: a named container kept running; commands through `exec` under `timeout -s KILL`;
  proves an end only once the container is stopped. [new] `suspend` by stop; `direct` by a volume (`:ro` for `r`).
- **OpenSandbox [new]:** its published API has listing by our own metadata, pause and resume, expiry renewal,
  read-only volumes, and background commands with status and logs. Idle pausing works only on some of its runtimes.
  No idempotency key for creation was found, so `lookup` by metadata (`entelia.creation = <id>`) must be enough.
  **The trial must show, before OpenSandbox is offered:** (1) no duplicate runtime: a creation lost before its
  answer, then `ensure` again, leaves exactly one runtime for the ID, also when two Workers race; (2) recovery: that
  lookup finds the lost creation, and how soon (until then `lookup` answers `Unknown`, so the command is refused
  `runtime_unknown`, never duplicated); (3) a Worker lost during a command, a write-back and a `dispose`, each
  recovered by §6.

## 6. Worker realization

**`run`** [now, `std/tool.py:199-216`, `:309-328`; `sb/runtimes.py:131-156`]:

| Worker lost | Then |
|---|---|
| before the intent commit | nothing happened; the call is served from the start (attach again) |
| after the intent, before the ledger reservation | the next activation closes the reservation; `uncertain`; nothing ran |
| after the reservation, during `ensure` | `uncertain`; runtime `PROVISIONING`; the next command looks it up |
| during the pull | `uncertain`; the runtime's copy may be partly refreshed; the manifest is saved only at the end, so the next pull repeats [now, `sb/attachment.py:429`] |
| while the command runs | `uncertain`; the command may still run; the bwrap one dies with its parent [now `--die-with-parent`]; its changes stay unwritten in the copy and the next command writes them back [now, `sb/runtimes.py:144-148`; tested `tests/test_sandbox_runtime.py:37`] |
| during the write-back | `uncertain`; some files written; the next command's write-back finishes the rest, conditionally |
| after the result commit | the recorded answer is sent again |

**`poll` of an ended run (`rw`, `copy`)** [now, `sb/runtimes.py:230-259`; `sb/attachment.py:443-474`]:

| Worker lost | Then |
|---|---|
| after the intent, before any write-back | `uncertain`; nothing written; the next poll writes back |
| during the write-back | `uncertain`; some files written, each conditionally; the manifest is not yet saved, so the next poll compares again, skips files that already hold the command's content and writes the rest |
| after the write-back, before the result commit | `uncertain`; the next poll finds every file already equal and answers the run's result |

A late write of the lost poll (an S3 PUT still in flight) fails its condition once the next poll changed the file;
where versions can return, it can still land with the command's own content, which the write-back promises anyway.

**`dispose`, `suspend`:** lost after the intent → `uncertain`; idempotent by ID, so a new call finishes it.

**The reclaim race:** a sweep and a command each take the backend's per-runtime exclusion; whichever is first wins;
the loser is a sweep that skips the runtime, or a command that finds it `DORMANT` and resumes it.

## 7. Traces

S is a commit of the Sandbox, W of the Workspace, C of the caller.

1. **Normal attached run.** C: `call {1, run [make]}`. S: to `attaching`; `call attach`. W: `ok {attachment}`. S: intent
   (runtime `PROVISIONING`), reserved; `ensure` → created; pull; run; write back; result: `ok {exit 0, changes,
   runtime {generation 0, found created}}`, runtime `READY`.
2. **Refused.** C: `run` with `cwd` outside the prefix. S: `refused(out_of_scope …)`; nothing ran.
3. **Attachment refused.** W answers `refused(no_scope)` to `attach`. S: `refused(attach_failed)` [now].
4. **Partly failed.** The command exits 2 after changing two files; one conflicts. S: `ok {exit 2, changes {written:
   [a], conflicts: [b], complete: true}}`.
5. **Stopped.** C: `start`; S: `ok {run}`. C: `cancel {run}`; S: `ok {cancelled: true}`. C: `poll`; S: `ok {status:
   cancelled, exit: -9, changes}`.
6. **Recovered.** S (W1): intent of `run`, reserved, the command runs; W1 dies. S (W2): finds the intent; `uncertain
   {call_id}`. C keeps the `call_id`. Next `run`: S writes back the lost command's changes before its own (`unwritten`).
7. **Lost runtime.** The runtime was removed outside. S: `ensure` creates it again from the Workspace; `ok {…, runtime
   {generation 1, found recreated}}`.
8. **Standalone lost.** S: `ensure` finds it gone; `refused(runtime_lost {generation 0})`, runtime `LOST`. Next run:
   `refused(runtime_lost {generation 0})` again; nothing is created. The owner: `dispose`; S: `ok {disposed: true}`;
   the owner asks its Provider for a new Sandbox.
9. **Another end's run.** An execution end E2 polls a run started through E1. S: `refused(unknown_run)` [new].

## 8. [now] versus [new]

| # | Today | Proposed |
|---|---|---|
| 1 | every end may `poll`, `cancel`, `status`, `dispose` (`sb/__init__.py:198-205`, `:248-249`) | management and execution ends; `unknown_run` for another end's run |
| 2 | no standalone mode: a run without a Workspace is `unbound` (`:203-204`) | `mode: standalone`; never attaches |
| 3 | `requires: [workspace/v1]` in the package (`sb/entelia.yaml:37`) | optional: only an attached Sandbox needs a Workspace end |
| 4 | `run {argv, dir}` | `run {argv, cwd, timeout_s, env}` |
| 5 | exit -1 and text for a timeout (`sb/runtimes.py:87-88`) | `exit: null, timed_out: true` |
| 6 | container command whose runtime stopped answering: `ok` with exit -1, then write-back (`sb/runtimes.py:414`, `:150`) | `uncertain` unless `ended` proves it finished; no write-back while it may run |
| 7 | output a bare string, cut silently (`sb/runtimes.py:54-55`) | `Output {text, cut, bytes}` |
| 8 | change lists cut with a `"(n more)"` entry (`sb/attachment.py:345-355`) | `complete: false` and a count |
| 9 | runtime ID from executor and `bind` call (`sb/__init__.py:230-231`) | from the executor's creation identity alone (also standalone) |
| 10 | runtime `{disposing, provisioned, lost}`, no backend ID | `status`, `generation`, `backend_id` |
| 11 | no `describe`, `suspend`, `narrow`, policy; limits per Worker | added; policy in the state |
| 12 | `poll` of an unknown run is `ok {status: unknown}` (`sb/runtimes.py:235-236`) | `refused(unknown_run)` |
| 13 | the Sandbox reads the Workspace's storage configuration, identity entry, writers' lock and `.entelia` rule itself (`sb/attachment.py:1-32`) | only the attachment and its kind's published rules ([`attachment.md`](attachment.md)) |
| 14 | `attach` asked with no arguments for the end's whole scope (`sb/__init__.py:179`) | `attach {mode, connection, kinds}` with the Sandbox's own mode |
| 15 | one Sandbox per session, in the session's Registry under `sandbox` | one per Agent by default, through a Provider; the Registry entry would give `no_scope` |
| 16 | the driver table is written twice (`sb/__init__.py:22-23`, `sb/runtimes.py:454-458`) | once |
| 17 | `status` lists only `run` intents as running (`sb/__init__.py:223`) | own `commands` with their status |
| 18 | policy limits read from each Worker's configuration (`sb/runtimes.py:63-64`, `:201`) | committed `policy` (F1) |
| 19 | a runtime lives until someone calls `dispose` (`sb/__init__.py:192`) | disposed by the Sandbox when the last management end is given back; `lifetime_s` |
| 20 | `poll` described and treated as a read | an effect (first write-back); `repeat_safe` only once the tests of §9 pass |
| 21 | a lost runtime is recreated by the next command (`sb/__init__.py:234-243`); no standalone mode exists | attached: rebuilt from the Workspace, `found: recreated`; standalone: `runtime_lost`, never re-created |
| 22 | any end's first `bind` holds (`sb/__init__.py:226-232`) | management end only, once |

## 9. Tests that prove it

- **Each handler and transition:** every refusal; roles; `unknown_run`; deferral; attach answer in any order with
  other calls; every runtime status change of §3.
- **Decided 27 December:** a second `bind`, and a `bind` through an execution end, are refused; a lost standalone
  runtime refuses every later command `runtime_lost` and no runtime is created; a Worker without a backend that
  enforces the policy commits nothing (`NotHere`) while another Worker serves; a policy the driver can never enforce
  is `unsupported_policy`; a `poll` on `filesystem/v1` and `s3/v1` is never `fenced` or `superseded`.
- **The proof list of the plan (C.5.9):**
  - a read-only Agent with no Sandbox, and a Python executor with a standalone Sandbox and no Workspace;
  - a real project built and changed in Docker, and the same on a remote Sandbox (OpenSandbox) with file sync;
  - an edit seen by the Sandbox and a script's change seen by the Workspace, for `copy` and `direct`; two writers on
    one file;
  - an idle runtime reclaimed, then used again; a Worker lost during a long command and just after an edit;
  - links that lead outside the scope; writes through a read-only attachment; a subagent held to its scope by every
    route;
  - many Agents created and ended with no runtime, folder or process left over.
- **No `refused` hides an effect:** each backend fails before, during and after a command; the container whose CLI
  stops answering is `uncertain`.
- **Reclaim exclusion:** a sweep and a `run` raced many times on one runtime; no command ends `uncertain` because of
  the sweep.
- **Poll repeat safety (correction 1):** a Worker killed at each row of the `poll` table of §6, on `filesystem` and
  `s3`, with another writer changing one of the files in between; the repeated poll never overwrites that change and
  the run's changes end in the Workspace or as conflicts.
- **Lifetime:** many Agents with Sandboxes created and ended; no runtime, folder, process or record left over.
- **Isolation:**
  - an outside executor written from Part I alone runs a standalone computation and an attached build;
  - the Sandbox's internal state is changed (runtime fields, commands table) with no caller change;
  - an independently written Sandbox of this contract (an in-memory fake that records argv) is swapped in under
    `script_runner` with no caller change; and the backend is swapped (`bwrap` for `container`) with no caller change;
  - used without Registry, Provider or Agent (`tests/test_compositions.py:90-95` [now]);
  - the Workspace refuses or restarts, and the Worker dies at each row of §6; the caller handles each through §6 only.

---

## Open questions

None left by the 27 December decisions (standalone runtime lost: `runtime_lost`, never re-created, §5.2; `NotHere`
apart from `unsupported_policy`, §5.4; `bind` through the management end, once, §3.2; runtimes per user limited by
the backend, §5.3).

## Gaps found in the code

- `poll`, `cancel`, `dispose` and `status` check no caller (`sb/__init__.py:261-267`, `:248-249`): any holder of any
  end stops runs and the runtime for everyone.
- The container driver answers `ok` with exit -1 when the CLI timed out (`sb/runtimes.py:414`), and `exec` then writes
  back while the command may still run inside (`:143-150`).
- A command that could not start (`OSError`) is `ok` with exit -1 (`sb/runtimes.py:85-86`), indistinguishable from a
  failed command.
- `unreachable` requires the runtime to be disposed (`sb/__init__.py:192`): a Sandbox whose owner never disposes never
  ends, and its runtime is never removed.
- The runtime root is the Worker's local disk; a replacement Worker on another host recreates the runtime and cannot
  see started runs (`docs/spec/proposals/sandbox-runtime-lifecycle.md` §5.2).
- `write_back` on S3 reads each whole object to compare digests (`sb/attachment.py:234-240`), though the ETag is known.
- The `process` driver runs commands as the Worker's user with the host's whole filesystem; `r` is not enforced for
  them, only by skipping the write-back.
