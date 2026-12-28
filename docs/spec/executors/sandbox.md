# Sandbox (`std.sandbox`)

**Status: Phase 0 final design (base `d0172a4`), for the owner's review before any code changes.** Builds on the
shared contract ([`README.md`](README.md): §8a the standard, §8b timed duties, §8c late
answers, §8d backend capabilities) and on the shared library ([`tool.md`](tool.md)). Part I is binding on every
compatible implementation; a Part I change against `d0172a4` is marked **[v0.1]**. Part II is SEL's design: each
table row is **[now]** (the code at `d0172a4` does this, in the named function) or **[change n]** (Part II §9, item
n). How a Sandbox uses a Workspace scope is [`attachment.md`](attachment.md); this file never uses the Workspace's
internals. Formal and the Engine are unchanged.

Paths in Part II: `sb/` is `packages/sandbox/src/entelia_sandbox/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose

- **What it does.** It runs commands (`argv`, no shell) in an isolated runtime, synchronously (`run`) or in the
  background (`start`, `poll`, `cancel`), and reports what they did. A Sandbox is **standalone** (its own files
  only) or **attached** to one Workspace scope, `r` or `rw`, for its whole life.
- **Who uses it.** Any executor holding an end: an Agent (one Sandbox per Agent), a build or script runner, an outside
  program. `{"op": "run", "argv": ["python", "main.py"], "cwd": "/project"}` is all a caller writes; attaching,
  making or resuming the runtime, limits, writing changes back and recovery are the Sandbox's.
- **What it does not do.**
  - It is not a shell session: `cd` and `export` do not carry over; every command states its `cwd` and `env`.
  - It is not where files of record live (the Workspace is); installed packages, temporary files and processes live
    only as long as the runtime does.
  - It does not undo a failed command's file changes. It never starts or repeats a command by itself.
  - It knows no Agent, prompt, Skill or conversation, and no other caller's commands.
  - It does not count runtimes per user; the backend does.

## 2. Endpoint

- **The management end** is the creator's handover end. **Execution ends** are made by `narrow {}` through it; each is
  a new channel lent with the `ok`. Only `narrow` and `resolver` answers carry an end.
- **A duplicate** made by anyone else carries no role (§3).
- **Giving back** (README §6): the holder transfers its end back; the Sandbox closes the channel. Background runs
  started through a returned execution end are cancelled once its last open call is answered. Its commands stay in
  the record: the management end can `poll` each until it is settled (`cancelled` or otherwise ended), and after that
  as one of the ended commands kept (§9). When the last
  management end is given back, the Sandbox releases the runtime itself (§8).
- **The Workspace end** arrives by transfer after the handover: in the initial state, or with `bind`. The Sandbox alone
  holds it; never passed on or shown.

## 3. Authority

| End | May |
|---|---|
| **management** | everything an execution end may; `bind`, `suspend`, `dispose`, `narrow`; see, `poll` and `cancel` every command |
| **execution** | `describe`, `run`, `start`; `poll` and `cancel` only commands started through this end; `status` of its own commands |
| any other end | nothing: `refused(no_scope)` |

- `narrow` makes an execution end from a management end, never the reverse.
- **A run ID is a name, not a right:** a `poll` or `cancel` of another end's run is `unknown_run`, as one that never
  existed.
- **Authority over files is the attachment's** ([`attachment.md`](attachment.md)): a command sees only the attached
  scope, in the Sandbox's mode.
- **Sharing.** Passing an execution end lets its holder run commands over the whole attached scope in its mode, so it
  is passed only to a holder whose own scope and mode are at least as wide. A subagent never receives the parent's
  Sandbox by default; one that must run commands gets its own, bound to its narrowed Workspace end.

## 4. Operations

### 4.1 Common types

| Type | Definition |
|---|---|
| `Mode` | `"standalone"`, `"r"`, `"rw"`, fixed at creation |
| `RunId` | `run-` and 16 hex digits, the same on every Worker and retry |
| `Output` | `{text, cut: bool, bytes: int}`: the last `output_bytes` of a stream, whether more was printed, how much |
| `Changes` | `{written, deleted, not_deleted, conflicts, pulled: [str], complete: bool, pending: bool}` **[v0.1: `pending`]** |
| `Found` | `{generation: int, found: "created" \| "reused" \| "resumed" \| "recreated"}` |
| `RunResult` | `{exit: int \| null, timed_out: bool, stdout: Output, stderr: Output, changes: Changes \| null, runtime: Found}` |

`changes` is null for a standalone or `r` Sandbox and for `direct`. `complete` is true only when every list is whole
and the write-back was not interrupted. `pending` **[v0.1]**: changes of the command stay in the runtime's copy, not
yet written back (the write-back failed and it is known that nothing was written back); the next write-back of this
Sandbox takes them along. Paths are relative to
the attached prefix.

### 4.2 Requests and answers

| Operation | Role | Request | `ok` answer |
|---|---|---|---|
| `describe` | any | `{}` | `{mode, connection, policy, capabilities, worker_limits, timed, effects, ops, offer, sizes}` **[v0.1: `capabilities`, `worker_limits`, `timed`, `sizes` ([`tool.md`](tool.md) §4.3)]** |
| `bind` | management | `{ws: endpoint}`, transferred with the call | `{}` |
| `run` | execution | `{argv, cwd?, timeout_s?, env?}` | `RunResult` |
| `start` | execution | as `run` | `{run: RunId, runtime: Found}` |
| `poll` | own run, or management | `{run}` | `{status: "running"}`, `{status: "exited" \| "cancelled", …RunResult}`, or `{status: "lost"}`: the committed record **[v0.1]** |
| `cancel` | as `poll` | `{run}` | `{cancelled: bool}` |
| `status` | any role | `{}` | `{mode, runtime: {status, generation, backend_id?, release?}, commands: [{run, status, end?}]}` **[v0.1: lifecycle names, §8]** |
| `suspend` | management | `{}` | `{status: "suspended"}` **[v0.1: was `dormant`]** |
| `dispose` | management | `{discard?: bool}` **[v0.1]** | `{disposed: bool, processes: "ended" \| null, home: "deleted" \| "kept" \| null, discarded?: [str]}` **[v0.1]** |
| `narrow` | management | `{}` | `{ep}` |
| `check_effect`, `record_resolution`, `resolver`, `reconcile`, `unsettled` | [`tool.md`](tool.md) Part I | | as there |

**Notes per operation:**

- `describe`: `effects` as [`tool.md`](tool.md) (class `nonrepeatable`, `repeat_safe`, `effect_free`, fences of §6;
  `reconcile: true`, for `dispose` only **[v0.1]**). `offer`: `{tools: [ToolEntry]}` (`agent.md` "Standard
  bindings"): `run`, and where `capabilities.background`, `start`, `poll`, `cancel`, each with `operation`,
  `input_schema`, `answer: "result"`, `paths` (`cwd`), `files: "changes"` in `rw`, `stop: {op: "cancel", field:
  "run"}` for `start`, and `revision`. `capabilities` **[v0.1]** are the backend's, each claimed only where the backend
  enforces it (README §8d; the table of §4.3); `worker_limits` are kept by the Sandbox Worker's own code (§9);
  `policy` is the policy in force; `timed` repeats the timed settings (§8).
- `bind`: management end only, once. The Sandbox asks the Workspace for an attachment at once to check mode and kind;
  on refusal `refused(not_attachable {cause})`. The Workspace end of a refused `bind` goes back to the requester that
  sent it, over the end the `bind` came through, whatever the reason; only if that channel already came back does it
  go back over itself to the Workspace. The Sandbox keeps no end of a refused `bind`. Until the `bind` is answered,
  `run` and `start` are refused `unbound`. A Sandbox is never rebound.
- `run`: `cwd` attached is an absolute Workspace path within the attached prefix (default the prefix), mapped into the
  runtime; standalone, a path relative to the runtime's work directory. `timeout_s` at most `policy.command_s`. `env`
  adds variables to a fixed base (`PATH`, `LANG`); `ENTELIA_CALL` cannot be set; **secrets never go in `env`**. A
  failed command is `ok` with its exit code; a command killed by its time limit is `exit: null, timed_out: true`.
- `start`: launches in the background and answers once the backend has launched it; `timeout_s` at most
  `policy.background_s`.
- `poll` **[v0.1: effect-free in fact]**: reads only the run's committed record; it never calls the backend and
  never writes back. The run stays `running` until the Sandbox itself has noticed its end and synced its changes
  (§8, command lifecycle); then `poll` gets the recorded result, the same every time. Noticing the end and writing
  back are the started command's own lifecycle, tagged with its `call_id`, never a result of a `poll`. `lost`: the
  run's waiter is gone with no exit (its host restarted); its effects are unknown. A run whose write-back had an
  unknown outcome is `exited` with `changes.complete: false`, and its `start`'s `call_id` stays unsettled (§5).
- `cancel`: `true` if it was running and is stopped now; a cancelled run may have had effects: poll it.
- `suspend`: stops the runtime's processes, its files kept where the backend keeps them; only where
  `capabilities.suspend`. The next command resumes it (`found: resumed`).
- `dispose` **[v0.1]**: cancels every started run and releases the runtime (§8). **`ok` only when absence is
  confirmed:** every process of the runtime proven ended (`processes: "ended"`) and its home dealt with. Otherwise
  the answer is `uncertain {call_id}` and the duty is kept (§8). Two facts are kept apart, in the answer and in
  `status.runtime.release`: `processes` (proven ended, or not) and `home` (`deleted`; `kept`: moved aside, standalone
  data that is not `disposable`). A backend claims only what it can prove (`capabilities.release`, §4.3): Docker can
  prove the container absent; bwrap can prove each command's pid namespace gone; Local can prove nothing, so its
  `dispose` answers `uncertain` (its home may be deleted all the same, and says so). Attached, the runtime's copy is
  first written back; if that leaves conflicts, `refused(unsynced {paths, complete})` and the runtime is untouched,
  unless `discard: true` (then the unsynced paths are named in `discarded`). `disposed: false` (with `processes` and
  `home` null): no runtime was ever made (the Sandbox is disposed all the same).

### 4.3 What each backend supports (said once)

Claimed only where enforced by the backend itself (README §8d). Idle suspension, runtime lifetime and every other
lifecycle decision are the Sandbox's, timed by its own Waits (§8), never a backend feature.

| | `process` (Local) | `bwrap` | `container` (Docker CLI) | OpenSandbox (interface only, not offered in v0.1) |
|---|---|---|---|---|
| isolation | `none`: the Worker's user, sees the host | `namespaces` (Linux), read-only system dirs | `container`: read-only root, no capabilities, no new privileges, unprivileged user | `container` or `vm`, by its runtime |
| network | the host's (`open`) | `none` | `none` | by its policy |
| `memory_mb`, `cpu`, `processes` | no | no | yes (`--memory`, `--cpus`, `--pids-limit`) | per its API, once tested |
| `disk_mb` | no | no | no (the copy is a bind mount; quotas depend on the daemon's storage driver) | per its API, once tested |
| `suspend` | no | no | yes (`stop`, then checked stopped) | pause and resume |
| `release` (dispose): what it can prove | `home` only: known runs' groups killed, the home removed and seen absent; an escaped process can never be proven gone, so `dispose` is always `uncertain` | `per_command`: processes proven ended once no `bwrap` of any of the runtime's commands is left (`ended` per `call_id`); the home removed after the known runs are killed | `confirmed`: `container inspect` answers "no such container"; only then the home is removed | delete, then a lookup that shows absence, once tested |
| proves a command ended | `never` | `always` (its pid namespace) | `when_stopped` | to be shown |
| background runs | yes, on the same host | yes | yes | yes, with status and logs |
| connections | `copy` | `copy` | `copy` | `copy`; `direct` by read-only volume |
| kept data on release | moved aside on the Worker's host | as Local | as Local (the container is removed) | its volume, once tested |
| reached from another host | no | no | no (a local daemon) | yes, if its API is remote |

`direct` is defined by [`attachment.md`](attachment.md) and offered by no v0.1 driver. OpenSandbox is offered only
after a trial shows: no duplicate runtime when a creation is lost before its answer (also with two Workers racing),
since it has no creation key and `lookup` by our own metadata must suffice; a lost creation found again, and how
soon; a Worker lost during a command, a write-back and a release, each recovered as Part II §5 says.

## 5. Results

**Common refusals** (nothing ran): `unknown_op`, `too_large`, `released`, `conflict`, `bad_request {field}`,
`no_scope`, `not_permitted`, `unresolved_effects` (64 unsettled effects through this end), `unsupported_policy
{policy}` (every operation but `describe`, `status` and `dispose`, once the committed driver is known unable to
enforce the policy, §9).

| Operation | Its own refusals |
|---|---|
| `bind` | `not_bindable` (already bound, or the end not transferred), `standalone`, `not_attachable {cause}` |
| `run`, `start` | `unbound`, `disposed` (a release is under way or done, §8), `attach_failed` (the Workspace refused), `not_attachable {cause}` (size, kind, storage away), `out_of_scope {prefix}` (`cwd` outside the attached scope), `limit {name, max}`, `runtime_unknown` (the runtime's state cannot be told now), `runtime_lost {generation}` (standalone); `start` also `too_many_runs {max}` |
| `poll`, `cancel` | `unknown_run` |
| `suspend` | `busy {runs}` (a command is in flight), `unsupported`, `disposed` |
| `dispose` | `unsynced {paths, complete}` **[v0.1]** |

**`uncertain {call_id}`:**

- `run`, `start`: the Worker was lost once the command may have started; or the runtime stopped answering during the
  command and the backend cannot prove it ended; or the write-back was cut short with an unknown outcome (a write may
  have landed) **[v0.1]**: the write-back duty is kept and the next write-back finishes it (convergent). A write-back
  that failed with nothing written back is **not** `uncertain`: the command's outcome is known, so the answer is `ok`
  with `changes.pending`.
- `cancel`, `suspend`: the Worker was lost during it, or the backend gave no usable answer.
- `dispose`: absence was not confirmed at the first attempt (Local: never; bwrap: a command's `bwrap` still seen;
  Docker: the container not observed absent). The duty is kept: the Sandbox tries again where proof can still come
  (§8), else hands it over at once. The `call_id` names the release; `reconcile` answers `happened` once absence is
  confirmed.

| Answer | Meaning | What to do |
|---|---|---|
| `ok {exit ≠ 0}` or `timed_out` | ran and failed; its changes stay | read the output; fix, run again under a new key |
| `ok` with `changes.conflicts` | a file changed on both sides; the Workspace kept its version, the runtime has the command's | read both, decide |
| `ok` with `changes.pending` | the command ran; its changes are not yet written back (nothing of them was) | treat every file it may touch as stale; the next command writes them back |
| `ok` with `runtime.found: recreated` | the runtime was lost or released; installed packages and temporary files are gone | install again if needed |
| `refused(runtime_lost)` | standalone: runtime and files gone; no new one is made | the owner disposes and makes a new Sandbox |
| `refused(unsupported_policy {policy})` | the driver can never enforce that | make a Sandbox with another driver or policy |
| `refused(runtime_unknown)` | the runtime's state cannot be told now; nothing ran | try later; the owner may `dispose` |
| `refused(unsynced)` | the copy holds changes the Workspace has changed too | run a command to inspect or keep them, or `dispose {discard: true}` |
| `uncertain` after `run`/`start` | it may have run and changed files | do not repeat blindly; read the files or poll; settle the `call_id` (README §5) |
| `uncertain` after `cancel`, `suspend` | not known whether it took effect | send again under a new key; the later `ok` supersedes as §6 says |
| `uncertain` after `dispose` | absence not confirmed; `status.runtime.release` says whether the home is deleted and whether processes are proven ended | `check_effect` later; it settles by itself if absence is confirmed, else the duty is handed over (§8) |

**Files after an `rw` command:** the caller marks files it read before as stale, unless `changes.complete` (then only
the listed ones); a background command keeps them stale until its `poll` answered `exited` or `cancelled`
([`attachment.md`](attachment.md) §6).

## 6. Effects

**Effect class: `nonrepeatable`**, one class for the executor. A command runs at most once, also after a Worker
failure or with the same key (H_NR); if the Worker is lost once it may have run, the answer is `uncertain` and nothing
is run again by itself.

| Operation | Outside effect | `repeat_safe` | Fenced when (fence) |
|---|---|---|---|
| `describe`, `status`, `bind`, `narrow`, `poll` **[v0.1]** | none (`effect_free`, closed with `no_effect`) | yes | — |
| `run`, `start` | a command, and its write-back | **no** | every process of the call proven ended by its identity (on the host it ran on; a driver that proves ends) and nothing it changed left unwritten in the copy (`process_gone`); `effect_deadline_ms` (`deadline`) |
| `cancel` | stops a run | yes | the run proven ended (`process_gone`) |
| `suspend` | stops processes | yes | `effect_deadline_ms` (`deadline`) |
| `dispose` | releases the runtime | yes (idempotent by the runtime's creation ID) | every process of the runtime proven ended (`process_gone`) |

A fence is never evidence by itself ([`tool.md`](tool.md)): a fenced command still needs `not_happened` with the
caller's evidence. `effect_deadline_ms` is the creator's (null: none), fixed at creation.

- **The write-back** of a command is conditional per file and convergent ([`attachment.md`](attachment.md) §5): a
  repeated write-back finishes what an interrupted one left and never overwrites another writer.
- **Settling:** [`tool.md`](tool.md). A command's own outcome is never reconciled by the Sandbox; `reconcile` answers
  only for `dispose` **[v0.1]** (`happened` once the release confirmed absence).
- **Superseding:** only under README §5, where "the same resource" is the same run (`cancel`) or runtime (`suspend`,
  `dispose`): `cancel` by a later `ok`; `suspend` by a later `suspended`; `dispose` by a later `disposed: true`.
  Never for `run` or `start`.

## 7. Concurrency

- **Order:** calls are accepted in any order; commands start one at a time, oldest first; a `run` holds the runtime
  for its time. Background runs proceed in parallel, at most `policy.parallel`.
- **Repeat:** the same key and request gets the recorded answer; nothing runs again.
- **Lifecycle steps exclude commands, by the Sandbox alone [v0.1]:** a suspend or release starts only when no command
  is accepted, started, running or waiting for its write-back; a command accepted meanwhile waits for the runtime to
  be resumed or made again. No backend reclaims a runtime by itself. [`d0172a4`: `reclaim` was a backend ability.]

## 8. Lifecycle

**Five lifetimes, kept apart [v0.1]:**

| Lifetime | From → to | Holds | Ended by |
|---|---|---|---|
| the caller (an Agent) | its own work | its working directory, which files it read and their versions | itself; it gives its ends back |
| the Sandbox executor | creation → `ENDED` | its ends, mode and binding, the runtime record, the command records | itself, once nobody can reach it (below) |
| the physical runtime | first command → released | processes, installed packages, temporary files | `dispose`, the owner gone, `lifetime`, or loss |
| the persistent data | first command → deleted | standalone: the runtime's own files; attached: a copy of the scope and its manifest | attached: deleted at release, only after its changes are written back; standalone: deleted only when `policy.data` is `disposable`, else kept |
| a background command | `start` → result synced | its process, its output, its result | its end, `cancel`, or the runtime's release |

**Runtime lifecycle** (the `runtime.status` of `status`): `unallocated → allocating → ready ⇄ suspended → disposed`.
`allocating` lasts while the backend makes or resumes it; a release in progress is shown as `runtime.release`
(`{reason, phase, attempts, processes, home}`), the status staying `ready` or `suspended` until absence is confirmed. A lifetime
release of an attached runtime returns to `unallocated` (the next command makes generation + 1, `found:
recreated`); `disposed` is final.

**Command lifecycle** (per command in `status`): `accepted → started → running → finished → synced`. A `run` passes
from `started` to `finished` inside one backend call; a `start` is answered at `running`; `finished` holds the end
(`exited`, `cancelled`, `lost`, or `unknown` after a lost Worker); `synced` means the write-back is done (or there was
none, or its outcome is unknown and the changes stay in the copy for the next write-back) and the answer is
recorded. **[v0.1]** The Sandbox notices a background command's end by itself, when the command can have finished:
at any activation, and at the command's own due (its time limit plus 5 s, when its waiter has ended it), brought by
a Wait spawned for that due. It reads the backend at no other time: no observation polling. Once noticed, the end
is written back (`finished` → `synced`) in a later step; a `poll` only reads the record.

- **Creation:** mode, connection, policy, driver, `effect_deadline_ms` and the timed settings are the
  creator's. `mode` and `connection` are the type's public parameters a provider's policy may let a requester choose.
  `connection` is `null` exactly when `mode` is `standalone` (there is no Workspace to connect to), and `copy` or
  `direct` otherwise. A Sandbox created otherwise (a standalone one must name `connection: null`, not leave the field
  out) refuses every operation but `describe`, `status` and `dispose` `unsupported_policy {policy: "connection"}` (§9).
  **One Sandbox per Agent**, made by the Agent's `prov` through a Provider when first needed
  ([`provider.md`](provider.md)); the Agent holds the management end; a User Session hands out execution ends only.
- **The runtime is made at the first command** and reused; never one per call or turn. Each has a `generation`.
- **A lost attached runtime** is made again from the Workspace (`found: recreated`, generation + 1). **A lost
  standalone runtime** is `runtime_lost {generation}` for that and every later command; never made again.
- **A runtime with no clear outcome** is looked up by the Sandbox's creation ID; if the backend cannot tell, the
  command is refused `runtime_unknown`; **a second runtime is never made**.
- **Timed behaviour [v0.1]** (README §8b; executor decisions, never backend features). Three settings, each in
  milliseconds or `null` (off); `describe.timed` repeats them. A wake is never proof: the Sandbox checks each due
  itself. A due is acted on not before its time; no latency is promised (`timing.md`: a Wait notifies once after
  its time when it is given a chance to run).
  - `idle_ms` (default `null`): a `ready` runtime with no command in flight for `idle_ms` is suspended (needs
    `capabilities.suspend`, else `unsupported_policy {policy: "idle_ms"}`). [`d0172a4`: `policy.idle_s`, kept by the
    backend's `reclaim`.]
  - `lifetime_ms` (default `null`): a runtime `ready` or `suspended` for `lifetime_ms` since it was made or resumed is
    released at the first moment no command is in flight: attached, written back then released (`unallocated`);
    standalone `disposable`, released (`disposed`); standalone `kept`, only suspended (needs `suspend`, else
    `unsupported_policy {policy: "lifetime_ms"}`). [`d0172a4`: `policy.lifetime_s`.]
  - `release_retry_ms` (default 60,000): after a release attempt that did not confirm absence, the next waits
    `release_retry_ms`, then 5, 15 and 60 times it; after the fifth failed attempt the Sandbox **gives up and hands the
    duty over** (below). `null`: the first such attempt gives up. A backend that can never prove absence (Local)
    gives up at its first attempt: retrying could not change the answer.
- **Release** (by `dispose`, by the last management end given back, by `lifetime`) has three phases, each its own
  step with its own commit, **each in its own activation [v0.1]**: never waiting, writing back and removing in one
  activation.
  1. **Wait** (the owner gone only): runs still within their `timeout_s` are waited for, since an execution end may
     still poll them; their due brings the next activation.
  2. **Write back** (attached `rw`): the copy is written back; the runtime is released only after that write-back
     left nothing unwritten. Conflicts: `dispose` is refused `unsynced`, unless `discard`; the owner gone: the duty is
     handed over with the copy kept; `lifetime`: skipped, reported in `status`, tried again after the next command.
  3. **Remove**: every started run is cancelled and the backend removes the runtime. Two facts are recorded apart:
     whether the home is deleted (or, standalone `kept`, moved aside) and whether every process is proven ended.
     Docker removes the home only after "no such container"; a daemon that cannot be reached, or any other failure,
     proves nothing and leaves the home. Local and bwrap delete the home once the known runs are killed, and prove
     processes ended only as §4.3 says. The release succeeds only when processes are proven ended; otherwise it is
     tried again at its due where proof can still come.
  **Giving up never counts as success:** the release is recorded as an unsettled effect of the Sandbox in the
  effect ledger, with the runtime's identity, both facts and where its data is, for the operator
  ([`tool.md`](tool.md), operator resolution); the Sandbox keeps nothing more of it.
- **Who ends it:** the holder of the management end disposes of it; a caller lent an execution end gives it back.
- **The executor ends by itself** once no end is left but its spawn and Workspace ends, its runtime is
  `unallocated`, `disposed`, or its release handed over, nothing is in flight and no effect is unsettled; it gives
  those ends back and terminates. An unsettled effect holds it.
- **Ending words** (README §6): `dispose` and `suspend`. A `Stop` is read and ignored.

## 9. Limits

**Policy**, fixed at creation; a null field is the driver's default, stated in `describe`:

| Field | Meaning | Kept by |
|---|---|---|
| `isolation` | the least isolation required | the backend (capability) |
| `memory_mb`, `cpu`, `processes`, `disk_mb` | runtime resources | the backend, only where a capability (§4.3) |
| `network` | `none` or `open` | the backend |
| `command_s`, `background_s` | the longest `run`, `start` | the Sandbox Worker (`worker_limits`) |
| `parallel` | background runs at once | the Sandbox Worker |
| `output_bytes` | kept of each stream | the Sandbox Worker |
| `copy_bytes` | the largest attached scope for `copy` | the Sandbox Worker |
| `idle_ms`, `lifetime_ms`, `release_retry_ms` **[v0.1: timed settings beside the policy, replacing `idle_s`, `lifetime_s`]** | §8 | the Sandbox, woken by its own Waits |
| `data` **[v0.1]** | standalone: `kept` (default) or `disposable` | the Sandbox |

- **A limit a backend cannot enforce is never ignored.** A Worker whose installation cannot give what the driver
  publishes does not serve the Sandbox, and another Worker does. When the driver's published capabilities say a choice
  can never be met, every operation but `describe`, `status` and `dispose` is refused `unsupported_policy {policy}`.
- A request beyond a limit (`timeout_s`, `env` size) is refused `limit {name, max}`. A creation the backend refuses for
  its per-user count refuses the command `limit {name: "runtimes"}`.
- **No network means no package install and no Git fetch.**
- **Output:** the last `output_bytes` of each stream; a command is never blocked on a full pipe.
- **Finished background runs:** the last 256 ended commands are kept in the Sandbox's record; an older one polls as
  `unknown_run`.
- **Waiting calls:** at most 32 accepted and unanswered; past that a request is left unread until there is room.
- **Trust boundaries:** the backend enforces the runtime's isolation and its capabilities; `process` enforces
  nothing. The Sandbox Worker keeps, as trusted-Worker limits never reported as isolation: in `copy`, the scope, the
  excluded paths and the conditional write-back (the attachment's `enforced: holder`); the `worker_limits`. Runtime
  isolation limits what a **command** reaches, not what the Sandbox's Worker reaches.

## 10. Example (no Agent)

```python
self.call(ctx, s.box, {"op": "run", "argv": ["python3", "-c", "print(2**64)"], "timeout_s": 10}, "calc")
# ok {exit: 0, stdout: {text: "18446744073709551616\n", ...}} -> done;  uncertain -> it may have run: do not repeat
```

Attached: `examples/compositions/script_runner.py` writes a script through a Workspace end, runs it with
`{"op": "run", "argv": ["sh", "job.sh"], "cwd": folder}` and reads its output back; it holds two ends and nothing else
of SEL.

---

# Part II: reference implementation

## 1. What it provides

SEL's Sandbox is a service of class `nonrepeatable` over one `SandboxBackend` (`sb/backend.py`, drivers in
`sb/runtimes.py`) and the holder side of an attachment (`sb/attachment.py`). `SERVE` only accepts and records; every
backend operation kind has exactly one state that performs it, so making the runtime, running a command, noticing
its end, writing its changes back and removing the runtime are separate steps with separate recovery points.

**It owns its states [change 14].** Every state below, its order, its retries and its ending are the Sandbox's own
code. From the shared library ([`tool.md`](tool.md) Part II) it reuses only these functions, by name: keyed-call
handling and stray counting (`Service.on_call`, `Service.on_reply`, `Service.on_other`, `Recorded.on_release`),
effect-ledger access (`ToolService.reserve`, `ToolService.ledger_call`, `ToolService.invoke_once`,
`ToolService.recover`), settlement and resolvers (`ToolService.asked` for resolver calls, `ToolService.settle`,
`ToolService.adopt`, `ToolService.list_unsettled`, `ToolService.make_resolver`, `ToolService.end_resolvers`), end
checks and give-back (`Service.give_back`, `ToolService.closed`), result forms (`P.ok`, `P.refused`, `P.uncertain`)
and, for its Waits, `timing.wait_plan` (`timing.md` Part III). The names are those of `d0172a4`; if
[`tool.md`](tool.md) renames a library function, the Sandbox uses the new name and nothing else changes.

## 2. Message inventory

| # | Message | From (end) | Keyed | Answer forms |
|---|---|---|---|---|
| R1 | `call` `run`, `start`, `poll`, `cancel`, `describe`, `status` | manage, execute | yes | `reply ok \| refused \| uncertain` (S1), from the state that does the work |
| R2 | `call` `bind {ws}`, `suspend`, `dispose`, `narrow` | manage | yes | as R1 |
| R3 | `call` through an end without the role | execute, other | yes | refusal |
| R4 | `call` settlement | the call's own end, resolver | yes | [`tool.md`](tool.md) |
| R5 | `call` malformed, unknown, too large, released, repeat, out of turn | any | — | refusal, recorded answer, deferral |
| R6 | `reply` to our `attach` | ws, or `binding` | ours | digested (H10, H11) |
| R7 | `woke {id}` **[change 11]** | a Wait it spawned | no | none (H14) |
| R8 | any other `reply`, `release`, notice, bytes | any | — | none |
| R9 | a returned end (view change) | manage, execute, resolver | — | — |
| S1 | `reply {key, req, out}` | the caller's end | — | — |
| S2 | `call attach {mode, connection, kinds}` | ws, or `binding` | yes | `ok {attachment} \| refused` |
| S3 | spawn of a `std.wait`; its end given back to cancel it **[change 11]** | by `WAKE`, `ENDING` | — | `woke {id}` (R7) |
| S4 | a new execution end with `narrow`; a resolver end with `resolver` | the caller's end | — | — |
| S5 | the Workspace end of a refused `bind`, back to its requester over the `bind`'s end; over itself if that came back | the `bind`'s end; itself | — | — |
| S6 | a settled resolver given back; a returned channel closed; at the end every end given back | itself | — | — |

## 3. Handlers

Every handler only changes state; re-checks happen again in the state that acts.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| H1 [now; change 9] | R1 `run`/`start` | role; typed fields; `timeout_s`, `env` within policy; `setup` not failed; attached: `ws` set; no dispose or owner-gone release under way, runtime not `disposed`; standalone runtime not lost | attached: `attaching += Attaching(job)`; standalone: `work += job`; else `answers += refused(bad_request {field} \| limit \| unsupported_policy \| unbound \| disposed \| runtime_lost)` | `Sandbox.asked`, `Sandbox.form`, `Sandbox.command_form`, `Sandbox.attaches` |
| H2 [change 5] | R1 `poll`/`cancel` | `run` a `RunId` in `commands`, own end or manage | `work += job` (a `poll` never attaches); or `refused(unknown_run \| bad_request)` | `Sandbox.asked`, `Sandbox.form` |
| H3 [now] | R1/R2 `describe`, `status`, `suspend`, `dispose`, `narrow` | role; typed fields | `work += job` | `Sandbox.asked` |
| H4 [now] | R2 `bind` | not standalone; `ws` and `binding` null; the named end transferred with the call | `binding =` that end; `attaching += Attaching(job)` | `Sandbox.asked`, `Sandbox.given_end` |
| H5 [now] | R2 `bind` failing H4 | — | refusal; `returns += {end, via: job.via}` | `Sandbox.asked` |
| H6 [now] | R3 | — | `refused(no_scope)` or `refused(not_permitted)` | `Sandbox.asked`, `Sandbox.role` |
| H7 [now] | R4 | resolver rights and calls | `work += job`; or refusal | `Sandbox.asked`, `ToolService.asked` |
| H8 [now] | R5 | shared | `strays += 1`; refusals; a repeat to `work`, answered from the record | `Service.on_call`, `Sandbox.asked` |
| H9 [now] | R5 no room, same call waiting, earlier key unread | — | **defer** until room, the waiting copy served, the earlier key read | `Service.on_call` |
| H10 [now; change 9] | R6 `ok` that passes the check (kind asked, mode ours, connection asked) | correlated | the `Attaching` gets `answer`, its job to `work`; for the release's attach: `release.attachment` set | `Sandbox.answered`, `Sandbox.unusable` |
| H11 [now] | R6 `ok` failing the check, `refused`, `uncertain` | correlated | the `Attaching` removed; `run`/`start`/`poll`: `refused(attach_failed \| not_attachable {cause})`; `bind`: `refused(not_attachable {cause})`, `returns += {binding, via}`, `binding = null`; the release's attach: `release.attach_failed += 1` | `Sandbox.answered` |
| H12 [now] | R8 uncorrelated `reply`; notice; bytes | — | `strays += 1` | `Service.on_reply`, `Service.on_other` |
| H13 [now] | R8 `release {below}` | own keys | `low` raised; released `DONE` dropped; **defer** while a call below waits | `Recorded.on_release` |
| H14 [change 11] | R7 `woke {id}` | `id` in `waits` | that Wait's record dropped (its end has come back with the answer); nothing else: the duty's state re-checks its due | `Sandbox.woke` |

R9 is seen by the selectors of `SERVE` (d) and by `Sandbox.upkeep`.

## 4. Private state

`SandboxState` extends `ToolState` (the library's record of calls, keys and ledger rows only; [`tool.md`](tool.md)
Part II). **Format 7 [change 1]** (`d0172a4`: 6).

| Field | Type, initial | Fact | Invariant |
|---|---|---|---|
| `mode`, `connection`, `driver`, `effect_deadline_ms` | creator's | as Part I | constant; `connection` null iff standalone |
| `policy` | `Policy` (+`data`, −`idle_s`, −`lifetime_s` [change 1]) | the committed limits | constant |
| `timed` [change 1] | `{idle_ms, lifetime_ms, release_retry_ms}`, each `int \| null`; defaults §8 | the timed settings (README §8b) | constant; each > 0 when set |
| `handover`, `spawn` | creator's | the management end; its own spawn end | `handover` cleared when its channel closes |
| `ws`, `binding`, `returns`, `attaching` | as `d0172a4` | the Workspace end; a `bind`'s end; ends to give back; calls waiting for an attachment | `ws` set at most once; `binding` null whenever `ws` set; each job in `attaching` or `work`, never both |
| `ends` | dict[Endpoint, `"execute"`] | execution ends made by `narrow` | an end only while its channel is open; ≤ 64 |
| `setup`, `capabilities` [change 12], `effective` | set in `CHECK` (C0) | whether the driver can meet the policy; its published capabilities; the policy in force | `setup` never changes once not `unchecked` |
| `runtime` [change 1] | `{id, status, generation, backend_id, ready_ms, active_ms, cause, data, lost, last_lost}` | the one runtime | `id` fixed in C0, before any outside call; `status ∈ UNALLOCATED, ALLOCATING, READY, SUSPENDED, DISPOSED`; `DISPOSED` final; `cause ∈ disposed, lost, lifetime` iff `DISPOSED` |
| `commands` [change 1, 5] | dict[RunId, `Command {via, key, call_id, kind: run \| start, generation, status, end, result, syncing, reply_to: Job \| null, found, started_ms, timeout_s, seen_ms}`] | every command (`run` too) and its lifecycle | `status ∈ ACCEPTED, STARTED, RUNNING, FINISHED, SYNCED`; `result` set from `FINISHED` on, and from `SYNCED` on it is the recorded answer a `poll` reads; `reply_to` only for a `run` (its call, answered at `SYNCED`); `seen_ms` the last time `OBSERVE` read a `RUNNING` command; `STARTED` never committed at the end of an activation that completed; running ≤ `parallel`; ended entries ≤ 256 |
| `release` [change 1, 9] | `Release {reason: dispose \| owner_gone \| lifetime, jobs: [Job], discard, phase: WAIT \| SYNC \| REMOVE \| GIVEN_UP, attempts, next_ms, call_id, attachment, attach_failed, unsynced, home: deleted \| kept \| null, processes: ended \| unconfirmed \| null}` \| null | the release under way, and the two facts of its last removal attempt | at most one; `GIVEN_UP` final; `call_id` the Sandbox's own ledger call; `home` and `processes` set only by `REMOVE`, each on its own; done only with `processes = ended` |
| `cancel_next_ms`, `cancel_attempts` [change 7] | int, 0 | the back-off of a failed cancel of a returned end's runs | 0 after a success |
| `waits`, `wait_seq` [change 11] | [`WaitRec`] (`timing.md`), 0 | the live Waits it spawned and the next Wait id | ≤ `max_waits`, as `timing.md` bounds it |
| `step` | `CHECK \| SERVE \| RECOVER \| ADOPT \| WAKE \| ATTACH \| ALLOCATE \| EXECUTE \| OBSERVE \| SYNC \| CANCEL \| SUSPEND \| RELEASE \| REMOVE \| ENDING \| ENDED` | the control state | `ENDED` never left |

**Derived, not stored:** the dues of the timed duties (§7), listed by `Sandbox.due_times` [change 11] for
`WAKE`. **Removed [change 7, 11]:** `retry_at`. **Rest:** no `work`, `attaching`, `answers`, `returns`, no
`INTENT` of a local operation, no `STARTED` command. Checked by `Sandbox.check` [now; change 1].

## 5. State functions

Every state is the Sandbox's own (§1). Each begins with `Sandbox.upkeep` (send owed replies, give back settled
resolvers through `ToolService.end_resolvers` and `returns`, drop `Attaching` entries of refused calls, tidy ended
commands). Calls are **accepted** in `SERVE` (intent committed) and **answered** by the state that does their work.

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery if the Worker dies | Code function |
|---|---|---|---|---|---|---|---|
| `CHECK` [now; change 12] | check once that the driver's published capabilities can meet the policy and the timed settings | first activation | backend `describe()`, `installed()` (`NotHere`: nothing committed) | **C0** `setup`, `capabilities`, `effective`, `runtime.id`, `ctx.enter(SERVE)` | `SERVE` | before C0: checked again | `Sandbox.checking`, `Sandbox.check_setup` |
| `SERVE` [change 2, 14] | accept and record each call once; answer local and settlement calls | a call in `work`, an owed answer | the effect ledger only (rows, settlement); **no backend call** | per call: a re-check refusal **C3** the reply; local (`describe`, `status`, `narrow`, `bind`, and `poll` from the committed record [change 5]) **C3** intent, **C4** `DONE` + reply; `run`/`start` **C3** intent with `call_id` and ledger row + `commands[run] = ACCEPTED`; `cancel`, `suspend` **C3** intent with ledger row; `dispose` **C3** intent with the release's `call_id` + `release` set (or joined) | `RECOVER`; by guard (d) below; else rest, no hint | before C3: read again; after C3: the work is the named state's | `Sandbox.serving` [change 14], `Sandbox.serve_call` [change 2], `Sandbox.serve_once`, `Sandbox.unfit`, `Sandbox.local`, `Sandbox.prepare`, `Sandbox.select_own` [change 11]; library: `ToolService.reserve`, `ToolService.settle`, `ToolService.list_unsettled`, `ToolService.make_resolver` |
| `RECOVER` [now; change 2] | close what a lost activation left: a local operation's intent (done again); a `STARTED` command (`uncertain`) | such an entry at activation start | ledger `unsettled` | **C2** per entry: `uncertain {call_id}` reply, the command `FINISHED` with `end: unknown` (its changes stay in the copy, unwritten) | `SERVE` | before C2: again | `Sandbox.recovering` [change 14], `Sandbox.lost_intents` [change 2], `Sandbox.recover`; library: `ToolService.recover` |
| `ADOPT` [change 14] | take the operator's ledger resolution for each orphaned entry, and fix the next look | the orphan due (`adopt_next`, [`tool.md`](tool.md) setting) passed | the ledger: one row read per orphan (no write) | **C1** the adopted entries, the next `adopt_next` | `SERVE` | before C1: nothing changed, read again; after: entries `DONE` | `Sandbox.adopting` [change 14]; library: `ToolService.adopt`, `ToolService.ledger_call` |
| `WAKE` [change 11] | keep the Waits: spawn one for the earliest uncovered due, give back those no due needs | `timing.wait_plan(due_times, waits, max_waits)` is not `timing.NOTHING` (a spawn, a give-back, or a Wait moved earlier, `timing.md` rule B3) | spawn of a `std.wait {until_ms, id}`; give-back of each unneeded Wait's end | **C15** the spawn, the give-backs, `waits`, `wait_seq` | `SERVE`, or rest after a release phase (below) | before C15: nothing spawned, again; after: the Waits are as recorded | `Sandbox.waking` [change 11]; library: `timing.wait_plan` |
| `ATTACH` [now; change 5, 9] | ask the Workspace for the attachments that calls or the release wait for; refuse what waits on a channel that came back | an `Attaching` (`run`, `start`, `bind`; never a `poll`) not asked or whose channel came back; a release in `SYNC` with no attachment asked | `call attach` (S2), all together | **C5** the calls, the refusals, `ctx.enter(SERVE)` | `SERVE` | before C5: nothing sent; asked again | `Sandbox.attaching_` |
| `ALLOCATE` [change 3] | make, resume or find the runtime | an `ACCEPTED` command and the runtime not `READY` (none `DISPOSED`; no release but a finished lifetime one) | `lookup(id)` when `ALLOCATING` is found at activation start; else `ensure(id, generation, attachment, policy, create)` | **C6a** `status = ALLOCATING`; **C6b** `READY`, `backend_id`, `generation`, `found` on the waiting commands, `ready_ms = active_ms = now`; or the oldest waiting command refused (`not_attachable`, `runtime_unknown`, `runtime_lost`), status back or `DISPOSED (lost)` | `SERVE` | `ALLOCATING` at activation start: `lookup` decides (found: reuse; definitely absent: make, or standalone lost; unknown: `runtime_unknown`); never a second runtime | `Sandbox.allocating` [change 3] (from `Sandbox.reach`) |
| `EXECUTE` [change 4] | start the oldest accepted command | an `ACCEPTED` command, runtime `READY` | attached: `refresh` (pull into the copy); `run`: `exec`; `start`: `launch` | **C7a** `STARTED`; then the ledger reservation; **C7b** `run`: `FINISHED` with `result` (and, with nothing to write back, `SYNCED` + reply); `start`: `RUNNING` + reply `{run, runtime}`; a refusal before running (`not_attachable`, `too_many_runs`) ends the command with its reply | `SERVE` | after C7a: `RECOVER` (`uncertain`); a reservation already made by the lost activation is never made again | `Sandbox.executing` [change 4], `ToolService.reserve` |
| `OBSERVE` [change 5] | notice which background commands have ended | a `RUNNING` command whose `seen_ms` is before this activation's start (any activation, also the one its own due brings) | `poll(backend_id, run)` per such command, a read; no write-back, no reply | **C8** all together: `seen_ms = now`; ended → `FINISHED` with `end` and `result`; waiter gone with no exit → `FINISHED (lost)`, result `{status: lost}`, `SYNCED` | `SERVE` | before C8: read again (a read) | `Sandbox.observing` [change 5] (from the read part of `Sandbox.follow`) |
| `SYNC` [change 6] | write back the copy: for a finished command, or for the release | the oldest `FINISHED` command; a release in `SYNC` with its attachment, its phase entered in an earlier activation | `write_back(backend_id, attachment, tag)` with the attachment committed with the command's intent (`Kept.given`) or the release's; for a background run `keep_result` | **C9a** `syncing = true` (once); **C9b** `SYNCED`, `result.changes`, `active_ms`, a `run`'s reply to `reply_to`: `changes.pending` on a write-back that failed with nothing written back; on an unknown outcome a `run` answers `uncertain {call_id}`, a `start`'s result gets `changes.complete: false` and its ledger row is left unsettled, and the changes stay in the copy (`unwritten`) for the next write-back; `complete: false` also when C9a was found at activation start; release: `phase = REMOVE`, or `unsynced` and its outcome (below) | `SERVE`; after a release phase, `WAKE` then rest | after C9a: written back again (convergent, conditional); the answer says `complete: false` | `Sandbox.syncing` [change 6] |
| `CANCEL` [now; change 7] | stop background runs | a `cancel` intent; a returned execution end's running runs with `cancel_next_ms` passed | `cancel(backend_id, run)` per run, idempotent by its ID | **C10** per `cancel` intent (its ledger reservation, then the call): `ok {cancelled}` or `uncertain`; returned ends: runs `FINISHED (cancelled)`, or a failure: `cancel_next_ms` from the back-off, after 3 attempts left to their own `timeout_s` | `SERVE` | before C10: a `cancel` intent whose reservation the lost activation made is `uncertain`; a returned end's runs are cancelled again | `Sandbox.cancelling` [change 7], `ToolService.invoke_once` |
| `SUSPEND` [change 8] | stop the runtime's processes, files kept | a `suspend` intent; the idle due; the lifetime due of a standalone `kept` runtime; and no command in flight | `suspend(backend_id)` (stop, then checked stopped) | **C11** `SUSPENDED` and the replies; `suspend` intents use their reservation; a failed idle suspend sets `active_ms = now` | `SERVE` | before C11: a `suspend` intent already reserved is `uncertain`; an own suspend is tried again | `Sandbox.suspending` [change 8], `Sandbox.suspend` |
| `RELEASE` [change 9] | start a release, and decide its next phase while it waits | a release to start (the owner gone, or the lifetime due, with no command in flight; a `dispose` set by `SERVE`), or one in `WAIT` past its due | `alive(backend_id, run)` (reads, owner gone only); `unwritten(backend_id, attachment)` (a read: is there anything to write back; none known or the read failing → `SYNC`) | **C12** `release` recorded with its phase: `WAIT` (with `next_ms` the latest alive run's end), `SYNC` (attached `rw` with `unwritten` changes, unless `discard`) or `REMOVE`; `next_ms = now` for `SYNC` or `REMOVE` | `WAKE`, then rest | before C12: decided again (reads only) | `Sandbox.releasing` [change 9] (replaces `Sandbox.disposing`, `Sandbox.still_running`) |
| `REMOVE` [change 9, 10] | remove the runtime and record what is proven | a release in `REMOVE`, entered in an earlier activation, with `next_ms` passed | the ledger: its own `release` call, reserved once; `dispose(id, keep_data)` | **C13** `home`, `processes`; `processes = ended`: `DISPOSED` (or `UNALLOCATED` for an attached lifetime release), running commands `FINISHED (cancelled)`, replies `ok {disposed, processes, home}`, ledger `done`; else `attempts + 1`, `next_ms` from `release_retry_ms`, the first time replies `uncertain {call_id}`; attempts used up, or a backend that can never prove (Local): `GIVEN_UP`, ledger `uncertain` with both facts (the hand-over) | `WAKE`, then rest | before C13: tried again (idempotent by the creation ID); Docker's home is never removed before absence is observed | `Sandbox.removing` [change 9], `Sandbox.release_call` [change 9] |
| `ENDING` [now; change 13] | give every end back once nobody can reach the Sandbox | Part I §8, *ends by itself* | none | **C14** give-backs, `ctx.enter(ENDED)` | `ENDED`, or `SERVE` | before C14: again | `Sandbox.ending`, `Sandbox.unreachable` |
| `ENDED` [now] | terminate | no end left | none | `terminate` in the first commit of an activation | — | — | `Sandbox.ended` |

**`SERVE` (d), in order** (`Sandbox.select_own` [change 2, 11]): `ATTACH`; `RELEASE`; `REMOVE`; `CANCEL`;
`SUSPEND`; `OBSERVE`; `SYNC`; `ALLOCATE`; `EXECUTE`; `ENDING`; an orphan due → `ADOPT`; a Wait to spawn or give back
→ `WAKE`. Each duty is looked at in every activation; the Wait kept for the earliest due guarantees an activation at
that due. Nothing rests with a hint. Finished work is synced before new work starts; a release refuses or holds new
commands (H1, §7). **One release phase per activation [v0.1]:** after a commit of `RELEASE`, `REMOVE`, or `SYNC` for
the release, the activation goes only to `WAKE` (which keeps a Wait for the next phase's due, `next_ms`) and rests;
the next phase runs in the activation that Wait or any message brings. So waiting, writing back and removing are
never chained in one activation.

**Why `run` is three steps, and `start` four.** `ensure` (the runtime), `exec` (the command) and `write_back` (its changes) were one
backend call chain inside one invocation in `d0172a4` (`Sandbox.invoke` → `reach`, `LocalRuntime.exec` → `refresh`,
run, `_changes`). Now each has its own commit: a Worker lost after `FINISHED` no longer makes a finished command
`uncertain`; `SYNC` finishes its write-back and answers `ok`. Only a Worker lost between `STARTED` and `FINISHED` (the
command may be running) gives `uncertain`, which nothing can avoid. A `start` adds `OBSERVE`: its end is noticed by
the Sandbox (at any activation, and at its own due: `started_ms + timeout_s + 5 s`, by its own Wait), never by a
`poll`, which only reads what `OBSERVE` and `SYNC` committed.

**The release in detail.** Start (`RELEASE`): reason `dispose` (from `SERVE`), `owner_gone` (no management end,
runtime not `UNALLOCATED`/`DISPOSED`), `lifetime` (attached or standalone `disposable`; the `kept` case is
`SUSPEND`'s). Phase `WAIT` (owner gone only, `RELEASE`): while a background run is alive and within its `timeout_s` +
5 s, wait (the `release` due is the latest such end); past it, `RELEASE` decides the next phase. Phase `SYNC`
(attached `rw` `copy` with `unwritten` changes, unless `discard`): `ATTACH` asks an attachment, `SYNC` writes back;
nothing left → `REMOVE`; conflicts → `dispose`: jobs `refused(unsynced)`, release cleared; `owner_gone`: `GIVEN_UP`
with the copy kept; `lifetime`: release cleared, `unsynced` in `status`; a failed write-back or attach: retried at
`next_ms` as a failed removal. Phase `REMOVE` (`REMOVE`): the own ledger call (class `idempotent`, identity: this
executor, `op: release`, the runtime ID and generation) is reserved once; each attempt is `dispose(id, keep_data =
standalone and policy.data == "kept")`, which returns the two facts. A later attempt after the home is gone finds it
gone (`home: deleted` again) and only checks the processes.

## 6. Ends

- **Obtained:** `handover`, `spawn` and (attached) `ws` from the creator; the parent end of each Wait it spawns
  (`WAKE`); `ws` alternatively by an accepted `bind` (moved from `binding` in that call's C4).
- **Made and lent:** an execution end per `narrow` (`Sandbox.local`); a resolver end per `resolver`
  (`ToolService.make_resolver`).
- **Narrowed:** execution ends carry fewer rights than the management end (§3); runs are visible only to their end.
- **Given back:** a refused `bind`'s Workspace end to its requester (`Sandbox.send_answers`, from `returns`); settled
  resolvers and returned channels (upkeep, `Sandbox.closed`); a live Wait's end, to cancel it (`WAKE`, `ENDING`); in
  `ENDING`, `spawn` and `ws` (`Service.give_back`).
- **Never passed on:** `ws`, the management end.

## 7. Lifecycle and ending; timed behaviour; late answers

- **Lifecycle:** `CHECK` → serving and its work states → (release) → `ENDING` → `ENDED` (Part I §8).
- **Timed duties and their dues** (`timing.md` Pattern B: each due is listed by `due_times` while it exists; `WAKE`
  keeps a Wait for the earliest and gives back a Wait no due needs; `woke` is only a wake):

| Duty | Due | Acted on by | Leaves `due_times` when |
|---|---|---|---|
| `idle_ms` | `active_ms + idle_ms` while `READY`, no command in flight, no release | `SUSPEND` | a command is accepted, or the runtime leaves `READY` |
| `lifetime_ms` | `ready_ms + lifetime_ms` while `READY` or `SUSPENDED`, no release | `RELEASE` or `SUSPEND` (§5) | the release starts, or the runtime is released |
| a background command | `started_ms + timeout_s + 5 s` while `RUNNING` (its waiter has ended it by then) | `OBSERVE` | the command is `FINISHED` |
| `release` | in `WAIT`, the latest alive run's end; after a phase change, now (the next phase in a later activation); after a failed attempt, `next_ms` | `RELEASE`, `SYNC`, `REMOVE` (by phase) | the release ends or is given up |
| `cancel` | `cancel_next_ms` | `CANCEL` | the runs are cancelled or left to their `timeout_s` |
| orphans | `adopt_next` ([`tool.md`](tool.md) setting) | `ADOPT` | no orphan is left |

  A due is acted on not before it; no latency is promised (`timing.md`). `ENDING` gives back every live Wait.
- **Late answers (README §8c).** As a callee, the Sandbox sets no deadline on a call: a command runs to its own
  `timeout_s`, and its answer is sent when it is synced, whatever the caller's deadline; the caller digests it late.
  As a caller, its `attach` has no deadline (it waits for the answer or for the channel to come back; a late answer
  to a call already refused is digested by H10/H11 and dropped); a `woke` from a Wait already given back is digested
  and dropped by H14.

## 8. Replaceability

An independent Sandbox must honour Part I only: roles and `unknown_run`; the operations, answers and refusals; at
most once per command and `uncertain` exactly as §5 says; the write-back's conditional, convergent rule and the
attachment contract as holder; the five lifetimes, the two published lifecycles, `poll` reading only the record,
`dispose` `ok` only after confirmed absence (else `uncertain`, the duty kept), home and processes as separate facts
and never deleting standalone data unless `disposable`; capabilities claimed only where enforced. It need not share
SEL's states, records, backend interface, runtime layout or way of waiting. An in-memory Sandbox written from Part I
replaces this one under `script_runner` with no caller change (plan Phase 3).

**Backend interface (version 3) [change 4, 5, 6, 10, 12].** `describe() → {capabilities, defaults}`; `installed()`
(`NotHere`); `lookup(id) → backend_id | None` (None only when sure; else raises); `ensure(id, generation,
attachment, policy, create) → {backend_id, found} | None` (never two runtimes for one ID); `refresh(backend_id,
attachment, policy) → {pulled, conflicts, complete}`; `exec(backend_id, argv, rel, env, timeout_s, policy) → {exit,
timed_out, stdout, stderr}` (no pull, no write-back); `launch(…) → bool` (idempotent by run ID); `poll(backend_id,
run) → {status, …}` (a read; a kept result as kept); `write_back(backend_id, attachment, tag) → Changes`;
`keep_result(backend_id, run, result)`; `alive`, `cancel`, `run_ended`, `ended(backend_id, call_id)`, `unwritten`;
`suspend(backend_id)` (returns only once the stop is checked; else `Unknown`); `dispose(id, keep_data) → {processes:
"ended" | "unconfirmed", home: "deleted" | "kept"}`, two facts found apart: `processes` is `ended` only when proven
(container: `inspect` says "no such container"; bwrap: `ended` true for every command's `call_id`; Local: never);
`home` is removed (or moved aside) only after the known runs are killed, and for a container only after absence is
observed. A container whose absence cannot be observed raises `Unknown` with the home untouched. Failures: `NotSent`,
`Rejected(kind)`/`NotAttachable` (nothing done), `Unknown` (README §3). A backend never decides the control state, a
retry, any message or end, or when Entelia commits.

## 9. Changes from `d0172a4`

1. **State format 7.** `SandboxState` (+`timed`, `release`, `cancel_next_ms`, `cancel_attempts`, `waits`, `wait_seq`; −`retry_at`; the
   shared `ToolState` fields of [`tool.md`](tool.md) change 3), `Runtime` (five statuses; `ready_ms`, `active_ms`, `cause`, `data`), `Command`
   (every command; lifecycle `status`, `end`, `result`, `syncing`, `reply_to`, `kind`, `found`, `seen_ms`), `Policy` (+`data`,
   −`idle_s`, −`lifetime_s`, now `timed`), `Sandbox.INIT`, `Sandbox.check`, `Sandbox.local` (`status` answer). Tests:
   `test_status_shows_the_runtime_and_command_lifecycles`; `test_describe_repeats_the_timed_settings`;
   `state_versions.json`, `formats.md`.
2. **`SERVE` accepts; states answer.** `Sandbox.serve_call` (new override: intents for `run`, `start`,
   `cancel`, `suspend`, `dispose` without invoking; `poll` answered locally, change 5), `Sandbox.lost_intents` (new:
   local intents and `STARTED` commands only), `Sandbox.recover` (a `STARTED` command ends `FINISHED (unknown)`),
   `Sandbox.select_own` (the order of §5, with one release phase per activation). Tests: `test_serve_calls_no_backend_operation`;
   `test_an_attached_run_lost_after_any_commit_is_answered_once_and_never_run_twice` extended to C6–C9.
3. **`ALLOCATE`.** `Sandbox.allocating` (new) from `Sandbox.reach`; an `ensure` failure refuses the command
   (`runtime_unknown`, nothing ran) instead of `uncertain`. Tests: the runtime-transition tests of
   `tests/test_sandbox_calls.py` moved to it; `test_an_unknown_allocation_refuses_runtime_unknown_and_nothing_ran`.
4. **`EXECUTE`; `exec` without pull or write-back.** `Sandbox.executing` (new), `Sandbox.invoke` (commands leave it),
   `LocalRuntime.exec`, `LocalRuntime.refresh` (new), `ContainerRuntime.run_in`. Test:
   `test_a_run_whose_worker_is_lost_after_finished_is_synced_and_answered_ok`.
5. **`poll` reads only the record; `OBSERVE` notices ends as the command's own lifecycle [v0.1].** `Sandbox.local`
   (answers `poll` from `commands[run]`: `running` until `SYNCED`, then `result`), `Sandbox.observing` (new: reads
   every `RUNNING` command once per activation, `seen_ms`; no reply, no write-back), `Sandbox.follow` (its poll part
   goes to `observing`, its cancel part to `cancelling`), `Sandbox.attaches` (`poll` never attaches),
   `Sandbox.due_times` (each `RUNNING` command's due), `LocalRuntime.poll` (a read; no attachment, no write-back),
   `LocalRuntime.keep_result` (new), `Sandbox.EFFECT_FREE` (+`poll`). Tests:
   `test_poll_calls_no_backend_and_answers_the_committed_record`;
   `test_a_background_end_is_noticed_and_synced_with_no_poll_at_its_own_wait`;
   `test_a_background_end_is_noticed_at_any_activation_before_its_due`;
   `test_observe_reads_the_backend_at_most_once_per_activation`;
   `test_a_repeated_poll_finishes_a_lost_write_back_and_never_overwrites_another_writer` becomes
   `test_a_lost_sync_is_finished_by_the_next_activation_and_never_overwrites_another_writer`.
6. **`SYNC`; `ok` with `changes.pending` only when nothing was written back; an unknown outcome `uncertain`, duty
   kept in the copy [v0.1].** `Sandbox.syncing` (new; uses the attachment committed with the command, `Kept.given`),
   `LocalRuntime.write_back` (from `LocalRuntime._changes`). Tests:
   `test_a_write_back_that_fails_makes_the_command_unknown_never_refused` becomes
   `test_a_write_back_refused_before_any_write_answers_ok_with_changes_pending_and_the_next_sync_finishes`;
   `test_a_write_back_cut_short_with_an_unknown_outcome_answers_uncertain_and_keeps_the_duty`;
   `test_a_sync_found_begun_answers_complete_false`.
7. **`CANCEL` with a back-off woken by a Wait.** `Sandbox.cancelling` (cancel calls through
   `ToolService.invoke_once`; returned ends with a back-off whose due is in `due_times`), `Sandbox.attempt` removed.
   Test: `test_a_returned_ends_failed_cancel_is_tried_again_on_a_waits_woke_then_left_to_its_timeout`.
8. **`SUSPEND`; idle woken by a Wait.** `Sandbox.suspending` (new), `Sandbox.suspend`. Tests:
   `test_an_idle_container_is_suspended_on_a_waits_woke_with_no_other_traffic`;
   `test_a_command_accepted_before_the_idle_wake_keeps_the_runtime_ready`;
   `test_suspend_stops_the_runtime_and_the_next_command_resumes_it` kept.
9. **`RELEASE` and `REMOVE`: one phase per activation, confirmed absence, retry woken by a Wait, hand-over, data
   rules.** `Sandbox.releasing` (new: start and `WAIT`; replaces `Sandbox.disposing`, `Sandbox.still_running`),
   `Sandbox.removing` (new: `REMOVE`, the two facts; replaces `Sandbox.dispose`, `Sandbox.disposed`), `Sandbox.release_call`
   (new: the own ledger call, allowed by [`tool.md`](tool.md) §II.5.4 and change 5), `Sandbox.reconcile` (new: `dispose` → `happened` once absent), `Sandbox.form`
   (`disposed` while a release is under way), `Sandbox.answered` (the release's attach). Tests:
   `test_docker_refusing_rm_keeps_the_home_and_answers_uncertain`;
   `test_a_daemon_that_cannot_be_reached_is_uncertain_and_retried_at_its_due`;
   `test_a_hanging_cli_is_uncertain`; `test_a_late_success_is_observed_and_reconciled_happened`;
   `test_giving_up_hands_the_release_to_the_operator_report_never_ok`;
   `test_standalone_data_is_kept_on_dispose_and_owner_gone_unless_disposable`;
   `test_an_attached_release_writes_back_first_and_conflicts_refuse_unsynced`;
   `test_a_lifetime_release_of_an_attached_runtime_is_made_again_at_the_next_command`;
   `test_a_failed_disposal_is_tried_again_at_its_time_alone_and_new_input_waits_a_tick_at_most` replaced by
   `test_a_failed_release_is_tried_again_on_a_waits_woke_with_no_other_traffic`;
   `test_wait_sync_and_remove_each_run_in_their_own_activation`;
   `test_local_dispose_answers_uncertain_and_hands_over_at_once_with_the_home_deleted`;
   `test_bwrap_dispose_is_ok_only_once_every_commands_namespace_is_gone`.
10. **The backends' `dispose` checks absence.** `ContainerRuntime.stop` becomes `ContainerRuntime.remove`: `rm -f`,
    then `container inspect`; a non-zero exit whose message says "no such container" is absence; a daemon that cannot
    be reached, a CLI that times out, or any other answer raises `Unknown`; `ContainerRuntime._cli`'s `NotAttachable`
    is not used for it. `LocalRuntime.dispose(cid, keep_data)`: kills every known run's group, calls the driver's
    removal, then removes the home (or first moves `work/` to `<sandbox_root>/kept/<cid>-g<generation>`, so no later
    `ensure` removes it) and checks it absent; an absent home is `home: deleted` again. It returns the two facts:
    `processes` `unconfirmed` (Local), `ended` when `BwrapRuntime.ended` is true for every command's `call_id`
    (bwrap, which needs the runtime's call IDs passed in), `ended` only after `remove` (container); a container
    failure raises `Unknown` and leaves the home. [`d0172a4`:
    `ContainerRuntime.stop()` ignores the `rm -f` result and `LocalRuntime.dispose()` then deletes the home and
    returns True, `sb/runtimes.py` 297–311, 493–494.] Tests in `tests/test_sandbox_runtime.py`:
    `test_container_dispose_returns_only_after_inspect_says_no_such_container`;
    `test_container_dispose_with_the_daemon_down_raises_unknown_and_keeps_the_home`;
    `test_local_dispose_never_claims_processes_ended`; `test_bwrap_dispose_reports_processes_ended_only_when_proven`;
    `test_home_and_processes_are_reported_apart`; `test_kept_data_survives_a_later_ensure`.
11. **Dues through the Sandbox's own `WAKE`; no tick.** `Sandbox.due_times` (new: the dues of §7's table),
    `Sandbox.waking` (new: `WAKE`, with `timing.wait_plan`), `Sandbox.woke` (new: H14), `Sandbox.after_serving`
    (renamed `select_own`, no `ARM`), `Sandbox.ending` (gives back live Waits); `Sandbox.dues`, the `tick_ms` field
    and every `RetryLater` in `sb/__init__.py` removed. Tests:
    `test_each_due_is_woken_by_one_wait_and_a_wait_no_due_needs_is_given_back`; `test_ending_gives_back_every_live_wait`;
    `grep RetryLater packages/sandbox` is empty.
12. **Capabilities apart from executor decisions [v0.1].** `LocalRuntime.ABILITIES`, `BwrapRuntime.ABILITIES`,
    `ContainerRuntime.ABILITIES` (capabilities as §4.3, `release`, no `reclaim`, no `idle_s`/`lifetime_s` in
    `enforces`), `backend.POLICY` (−`idle_s`, −`lifetime_s`), `backend.unenforceable` (`idle_ms` and a `kept` `lifetime_ms` need
    `suspend`),
    `Sandbox.check_setup`, `Sandbox.described` (`capabilities`, `worker_limits`, `timed`). Test:
    `test_each_driver_states_what_it_enforces_and_a_limit_it_cannot_is_named` updated.
13. **Ending after a hand-over.** `Sandbox.unreachable` (a release `GIVEN_UP` counts; live Waits are given back).
    Test: `test_a_sandbox_whose_release_was_handed_over_ends`.
14. **The Sandbox owns its states; the library is functions only.** `Sandbox.serving` (new: replaces the inherited
    `ToolService.serve`), `Sandbox.recovering` (new: replaces `ToolService.recovering`), `Sandbox.adopting` (new:
    replaces `ToolService.adopting`); each calls only the library functions named in §1. The class still inherits
    `ToolService` for those functions; no inherited state function is entered. Tests:
    `test_every_sandbox_step_is_a_sandbox_function` (each `step` maps to a `Sandbox` method);
    the existing settlement and adoption tests of `tests/test_sandbox_calls.py` kept.
15. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
    `Kept.target`, `Kept.req_digest` in `SandboxState`'s `record`. Its calls name them where the library does
    (`Kept.named`), so an operator's recovery of a lost ledger rebuilds an open call's row as the call its `call_id`
    names. Format 8 → 9 (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the
    conformance layout). Tests: tool.md change 7's.
16. **`describe.sizes`; `check_effect` asks no hook [v0.1]** ([`tool.md`](tool.md) §II.12 changes 9, 10). `sizes` from the
    library's `described`; the Sandbox's `reconcile` hook is asked only by `reconcile`. No state changes, so no format
    bump. Tests: tool.md changes 9 and 10.
