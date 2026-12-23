# Package lifecycle and the rest of the User API (production.md D)

Status: **approved 2026-12-14** (§1 as written; §2; §3 including its side channel). It changes no Formal semantics and adds no Engine
primitive. Everything below is SEL data, SEL executors and deployment components.

What D still needs:
- upgrade, uninstall and restore of Worker Packages;
- user settings;
- streamed output, marked as not committed.

The rest of D is implemented and verified: artifacts, hosting, discovery, provisioning, files,
history, and the extensibility check (completion matrix).

## 1. The system's package lock (upgrade, uninstall, restore)

Today any Worker may host any version of a package. No one records which version a system runs,
or whether a new version can take over the states that exist.

**Proposal.** Package versions and compatibility are recorded by the Configurator:

1. **State versions.** Each program in a manifest gains `state: {version: N, accepts: [M, N]}`. The
   package declares which state versions its code reads. A program without it has version 1.
2. **The lock.** The Configurator's committed state holds the lock, `{package: {version, digest,
   types: {type: state_version}}}`. It is written at bootstrap from the plan. A Worker reads it
   (the Admin's data) and refuses to host a package whose version or wheel digest differs from the
   lock. A refusal is reported in the log; the Worker never runs unlocked code.
3. **Upgrade** is an Admin call to the Configurator, `upgrade {package, version, digest,
   manifest}`. It is committed only if:
   - for every type of the package that has executors, the new `accepts` contains the locked state
     version, which keeps the meaning of existing states;
   - its operations are a superset of the old ones, with input schemas that accept every input the
     old schemas did, which keeps the meaning of pending operations.

   Otherwise it is refused, with the reason. Workers of the old version stop taking executors of
   that package once the lock moves. Workers of the new version take them over. This is the same
   path as a Worker replacement (C2).
4. **Uninstall** is `uninstall {package}`. It is refused while any executor of its types exists,
   or while any registry description or plan names one. An artifact still in the lock is never
   removed.
5. **Restore** is an Engine restore of a generation. It brings back the lock committed in that
   generation. The restore check, run by the Admin before resuming Workers, refuses to resume if a
   locked version's wheel or digest is not installable. Resources come from the existing resource
   checks (C5 and the Workspace targets).

## 2. User settings

Settings are a file in the principal's own workspace, `/users/<p>/.entelia/settings.json`, written
with the User API's `file`. When `U` dispatches a task or opens a conversation, it reads the file
through its scoped Workspace end. It passes only the fields the agents provider's policy lets a
user override (`overrides`: today `model_source` and `limits`). This adds no new store, and the
policy decides what a user may change.

## 3. Streamed output (security trade-off: needs approval)

The committed answer stays the only result. A stream is a display aid, outside the model:

- The Model Worker posts inference deltas to the gateway, on `POST /v1/streams/{session}/{turn}`.
- It authenticates with a per-session stream credential that the Session Provider issues at
  session creation. It reaches the Model Worker as a scoped reference (C5), never as a raw secret
  in state.
- The gateway relays the deltas to the session's principal, as server-sent events on `GET
  /v1/sessions/{id}/stream`. Every event carries `committed: false`.
- Deltas are never stored, and losing them changes nothing.

The trade-off is a new path from a Worker to the gateway that carries model output. The output is
the principal's own, but it bypasses the committed record. The alternative is no streaming: the UI
polls the committed answer.

## 4. Implementation (2026-12-14)

- §1: `entelia_std/lock.py` holds the entries, the digests and the compatibility rules. The
  Configurator gains `lock`, `upgrade` and `uninstall`, and `run` may carry the lock.
  `entelia_std.runtime.serve` refuses unlocked packages at start and exits when the lock moves
  (`package_lock`, `package_lock_check_s`). `scripts/artifacts.py` writes `lock.json` and runs
  `check-lock` (the restore check). `uninstall`'s executor count is the caller's reading of the
  store; the Configurator records it as given.
- §2: implemented as written. The target's `overrides` lists what a user may set; the standard
  definition allows `limits` only.
- §3: `entelia_std/stream.py`. The reference is `stream:<session>:<conversation>` (since 2026-12-17; the session's alone before); U gives it to its Agents, and
  the contract checks that an Agent holds only its own session's. The credential is HMAC(reference)
  under the store's `stream_key` (no per-session issue, no secret in state). The Model posts deltas
  when its backend has `infer_stream`: the scripted one, and the OpenAI-compatible one with `stream:
  true`, reassembling tool-call fragments. The gateway checks and relays them (`POST /v1/streams`,
  `GET /v1/sessions/{id}/stream?from&wait`, server-sent events, in memory only, `committed: false`).

## 5. Implementation of `package-switch.md` (2026-12-16)

§1's upgrade and uninstall are replaced by `package-switch.md` revision 2 (C1–C6). Built on
`feature/package-lifecycle`, against the Engine's E-10 (`feature/e10-credentials`, 557509b).

- **C3, Option A: withdrawal is committed Provider state.**
  - `entelia_core/definitions.py`: every `std.provider` service of a definition gets an admin end
    at creation. The compiler adds two plan steps: the Configurator pairs a lookup of itself
    (`pair: true`), and registers the Provider's half as `<name>.admin`. The Provider is created
    with `admin: $grant:<name>.admin` and the entry moved into it. The Admin User keeps the dual
    through the run's `left` ends (`<run>:admin:<name>`).
  - `entelia_core/provider.py`: state `admin`, `withdrawn`, `policy_version`, `policy_log`, `subs`.
    `withdraw`, `allow` and `policy` are accepted only on the admin end (`not_admin` elsewhere)
    and carry a version: one already applied is acknowledged again, a gap is refused. `prov` of a
    withdrawn type is refused at intake and again before serving. A Provider created by a Provider
    inherits the policy, gets its own admin end from its parent, and receives each later change,
    in log order. The parent acknowledges only when every sub-provider has. `runtime.withdrawn`
    and its file read are gone.
  - `entelia_core/configurator.py`: the policy is `{version, withdrawn, log, complete, acked}`.
    `withdraw` and `allow` make a new version. `acknowledged {version, providers}` records
    completion. `uninstall` needs the withdrawal acknowledged (`not_acknowledged`). There is no
    query per provisioning.
- **C2: a switch is a committed lifecycle.** The lock entry carries `switch {id, phase, to, from}`.
  `prepare` needs the current `generation` (`stale_generation`) and no switch in progress
  (`switch_in_progress`). It checks compatibility and installs an absent or uninstalled package
  (re-hosting). `advance` moves one phase only and answers again a phase already reached. The
  entry becomes `to` at `fencing`. `activating` needs the fence evidence (the disabled
  credentials). `active` clears the switch. A withdrawal made before the switch or at `prepared`
  stays on the new version, with the types it adds. `abandon` works only at `prepared`. The legacy
  `upgrade` (no fencing) is refused during a switch.
- **C6: the platform tool `entelia-packages`** (`tools/packages`, its own distribution, the console
  script `entelia-packages`). Its `Supervisor`:
  - One Engine credential per `(package, version, digest)`, plus an epoch: `pkg-<slug>@<version>@<digest8>@<epoch>`.
    The token is written to the operator's home before the add, and hand-offs are files the
    deployment acts on.
  - `switch` runs `prepared → fencing → activating → active`. It is idempotent per phase and
    resumes from the committed one, under an exclusive lock. The new credential is issued only
    after every old one is confirmed disabled with no rights.
  - `withdraw` and `allow` replay the policy log to every managed Provider through the Admin
    User's ends, then commit the acknowledgements.
  - The other commands: `uninstall`, `unhostable`, `quiesce`, `purge`, `restore-reconcile`,
    `recover`, `check-lock` and `status`.
  - `scripts/packages.py` is removed. `scripts/artifacts.py` keeps its build steps; its `prune`
    and `check-lock` moved into the tool (`purge`, `check-lock`).
- **C4.**
  - `uninstall` disables the package's credentials, then the Configurator moves the entry to
    `uninstalled`. Nothing is deleted and no executor is ended. The Configurator is asked first
    without the disabled list: a package that is not withdrawn, not acknowledged, in a switch, or
    named by the system's plan (`in_plan`) is refused before anything is disabled. `--dry-run`
    shows the executors that would wait.
  - `unhostable` lists the executors of uninstalled types, with the requests they have read and the calls they made (`tasks`), and `executable: true` for one with something to take: a call sent to it waits in its channel, unread, so it is not among its `tasks`.
  - `purge` refuses outside a quiesced boundary: an enabled credential, or the unrestricted
    `worker_token_file` accepted (E10-08). Inside it, it stages the candidates, checks the
    boundary, the credential names and the executor types again, then deletes. A change seen
    meanwhile restores them.
  - Retained: the current lock; the lock at the horizon and every change after it; what executors
    of uninstalled types need, now and at the horizon; and the backups. A purge cannot see the
    backups: `references`, run when a backup is taken, writes what it needs, and `purge` takes
    those files (`--keep`) or the statement that there are none (`--no-backups`).
  - E-10 has no operation that forbids adding credentials. A credential added during a purge, by
    someone else holding the Engine's admin token, is detected before the deletion and everything
    is put back; one added between that check and the deletion itself is not.
- **C5.**
  - `restore-reconcile` quiesces, restores (guarded by the expected generation), runs the restore
    check, and only then issues new credentials for the restored lock's versions. It continues an
    unfinished switch from its restored phase and syncs the policy.
  - `recover` first runs the E-10 bootstrap (`disable-all`), deletes the old tokens, then resumes
    the same way. A credential disabled after the backup is enabled in it, so `entelia-server
    credentials disable-all` runs on the store before the Engine serves it; `recover` repeats it.
- **Tests** (`tests/test_package_lifecycle.py`, `tests/test_package_lock.py`;
  `@pytest.mark.supervised` runs a deployment with `server.unrestricted_worker_token = false`, all
  Workers under the tool's credentials, and skips without an E-10 server binary). Where
  `package-switch.md` §4 does not name a test below, it is not covered yet.
  - Without E-10:
    - Each Provider's admin end, withdrawal as committed policy, refusal on a service channel.
    - A delayed provisioning refused, and the policy brought back by a restore on both sides.
    - Sub-providers inherit the policy, propagation follows the log, acknowledgements.
    - The Configurator's decisions (unit).
    - The lock and the compatible upgrade.
  - With E-10 ("killed": the tool in its own process, SIGKILL at the step, then run again):
    - Boot with one credential per locked version.
    - A switch under load, killed at each of nine points. The Configurator's Worker is replaced
      mid-switch. Concurrent `prepare` is refused. The old Worker runs on until the hand-off: the
      Engine accepts nothing from it once the disable is answered.
    - The switch of `entelia/core` itself, killed at each point.
    - A switch while the Sandbox's Worker is inside a nonrepeatable run, that Worker running on
      afterwards: its result is refused, the call is `uncertain`, the command ran once.
    - A switch with no executors. Withdraw → uninstall, killed at each step → a direct spawn waits,
      listed `unhostable`. Installed again from the retained artifacts, it is served, nothing lost.
    - An uninstall the plan still needs is refused and fences nothing.
    - A restore during `activating`; a restore across a finished upgrade, killed after the Engine's
      restore and while issuing: new credentials only, every old token refused.
    - Purge: refused outside the boundary and with the unrestricted token; keeps what a backup
      needs; undone when a credential is added meanwhile; killed with the wheels set aside.
    - `recover`; and disaster recovery from a real backup of the store, after which the credential
      disabled since the backup stays refused.
