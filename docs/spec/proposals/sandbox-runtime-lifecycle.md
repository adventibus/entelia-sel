# Sandbox runtime lifecycle (production.md C3; review 2026-12-14)

Status: **partly implemented** (§5). This text changes no Formal semantics and adds no
Engine primitive. The Sandbox stays a Tool (SEL4) with the non-repeatable effect class (H_NR). It
is still bound once to a Workspace end (SEL12).

## 1. What is wrong today

Each `run` materializes the attached scope into a temporary directory, runs the command, and throws
the directory away. As a result:

- nothing a command writes is seen by the Workspace or by the next run;
- the runtime has no identity, so a replacement Worker cannot reach "the same runtime";
- nobody can observe or cancel a run;
- the per-run copy stands in for a runtime that is never provisioned or disposed.

## 2. The runtime is part of the Sandbox's committed state

```
SandboxState.runtime = {id, driver, status}      # status: provisioning | ready | lost | disposing | disposed
```

### 2.1 The fields

- **`id`** is chosen by a transition and committed **before** any external effect. It is a
  random token from the transaction's entropy and is never derived from a Worker. Every external
  call carries it. Each driver's operations are idempotent by `id`:
  - `ensure(id, attachment)` creates the runtime if it is absent, otherwise attaches to it;
  - `dispose(id)` removes it if present.

  So a retry, or a replacement Worker, reaches the same runtime.
- **`driver`** is the executor's selection (`process`, `bwrap`, `container`, later `pod`), resolved
  by the Worker's configuration like the Model and Workspace targets. An unresolvable driver is
  **no answer, no fallback**.

### 2.2 The transitions

| Step | Transition (committed) | External call (activation, after the commit) | Observed result |
|---|---|---|---|
| Provisioning | after `bind` and the Workspace `attach` reply: `runtime = {id, driver, provisioning}` | `ensure(id, attachment)`: the scope materialized into the runtime's own filesystem | reply → `ready`; refused (`not_attachable`, `unavailable`) → `lost`, runs refused |
| Execution | a `run` takes the existing H_NR path: the intent is recorded with the right, the invocation is made in a later commit | `exec(id, argv, dir)` inside the persistent runtime | `{exit, stdout, stderr}`; a Worker lost mid-run → **uncertain**, never re-run |
| Write-back (rw scope) | part of the run's answer | after `exec`: `sync(id)` writes changed files back to the bound scope through the Worker's storage binding and the scope check, and removes deleted ones | the run's answer carries `synced: {written, deleted}`; a failed sync means the run is answered `uncertain` (the command ran, its effect on the Workspace is unknown) |
| Observation | `status`, a local op: the committed `runtime.status` and the ids of runs in progress | a `probe` activation records `lost` when `ensure` finds the runtime gone | committed observations only |
| Cancellation | `cancel(key)`, recorded as a request against a run in progress | `kill(id, run)` | the run is answered `uncertain` (it may have had effects) and is never reported as not run |
| Recovery | none: the state is already committed | the replacement Worker calls `ensure(id, …)`: the runtime is reused if it still exists, otherwise re-materialized from the Workspace (the durable store) and recorded `lost` → `ready` | runs in flight are answered `uncertain` |
| Disposal | at the session's end (implemented 2026-12-14: the Session Provider's `end: {op: dispose}` on the provisioned Sandbox, called by `U` through its own end once its conversations are closed, before `end` is answered), or on an admin `dispose`: `disposing`. Not yet: when the Sandbox's last end closes without an `end` | `dispose(id)`: every started run's process group killed, then the runtime removed | `disposed`; later runs refused `disposed` |

### 2.3 Authority

Physical access stays apart from logical authority:

- the runtime sees only the attached scope;
- write-back goes through the same storage binding and scope check as the Workspace's Workers, and
  only for `mode: rw`;
- a read-only scope is never written back.

## 3. Drivers

| Driver | Identity | Isolation |
|---|---|---|
| `process` | a directory `<sandbox_root>/<id>` | none (stated, security.md §5) |
| `bwrap` | the same directory, bound at `/work` in every run | H_S on Linux |
| `container` | a named container `entelia-sbx-<id>` kept running (`docker run -d`), commands run through `docker exec` | no network, read-only root, no capabilities, unprivileged |
| `pod` (later) | a named pod in a namespace | as `container`, through the cluster |

## 4. Acceptance

- **A runtime keeps its files between runs** on every driver.
- **Write-back works**: an `rw` run's changes are in the Workspace, seen through its read, and a
  read-only scope is never written back.
- **A Worker replacement** reaches the same runtime, by its id in committed state. If the runtime
  was destroyed, it is re-provisioned from the Workspace and recorded `lost`, then `ready`.
- **Cancelling a running command** stops it and answers `uncertain`.
- **Disposal** removes the runtime, and later runs are refused.
- **An unresolvable driver** gets no answer.
- **Every deployment history** conforms on the oracle.

## 5. Implementation status (2026-12-14)

### 5.1 Implemented and tested

- **The runtime's identity** is committed at `bind`: `sbx-<sha256(executor, bind call)>`, recomputed
  identically.
- **The driver is selected by the executor** (`SandboxState.driver`, the definition's
  `sandbox_driver`). An unresolvable driver is detected before any intent: no answer.
- **Persistent runtimes on `process`, `bwrap` and `container`**, with `ensure`, `exec` and
  `dispose` idempotent by id:
  - a refresh before each run and a write-back after it, three-way against a manifest;
  - conflicts reported, never overwritten;
  - a read-only scope never written back;
  - a runaway command killed with its process group.
- **Every combination** of driver and storage (`filesystem`, `s3`/MinIO) is covered by
  `test_a_persistent_runtime_keeps_its_files_and_writes_back`.
- **Deployments**: a session's runtime keeps its files between runs and writes back to the
  Workspace, on bwrap over the filesystem and on a container over S3. Histories are oracle-checked.
- **`status`** answers from committed state. **`dispose`** works through the H_NR path, and later
  runs are refused `disposed`.
- **A failed write-back** of an `rw` run is answered `uncertain`.

- **Asynchronous runs** (`start`, `poll`, `cancel`, all non-repeatable through the same attach
  and H_NR path as `run`):
  - `start` launches the command under a detached waiter and answers its run id at once (from
    the call's key, so the same on every Worker; idempotent).
  - `poll` answers `running`, or the end: `exited` or `cancelled`, written back once and kept.
    It answers `lost` when the waiter is gone without an exit.
  - `cancel` kills the run's process group (inside the container for `container`); the run is
    then answered `cancelled` with what it did, never as not run.
  - Tested on every driver (`test_an_asynchronous_run_is_observed_written_back_and_cancelled`).
  - In a deployment, a run is cancelled while it runs, and another outlives its tools Worker
    and is polled to its end by the replacement.
- **Recovery recorded.** A run's answer says what it found of the runtime (`created`,
  `reused`, `recreated`). The transition `observed` commits `provisioned` and each loss in
  `runtime.lost`. In a deployment, the tools Worker is killed with its runtime destroyed; the
  replacement recreates it from the Workspace, and the loss is committed.

### 5.2 Open

Done since 2026-12-14 (checked 2026-12-16):
- a stopped turn cancels its started runs: `start` declares `on_stop: {op: cancel, field: run}`,
  and the Agent's Stop calls it (`test_agent.py` gate item 11, `test_conversations.py`);
- a waiter is identified by its pid together with the host's boot and its start time
  (`runtimes.py`, `process_identity`), so a reused pid is never read as running.

Still open:

- **Disposal at session end.** No session end exists yet. Deployment tests remove their own
  runtimes.
- **The `pod` driver.**
- **A runtime on another host than its Worker.** The runtime root is the Worker's local disk, so a
  replacement Worker on another host does not see it: it recreates the runtime (now recorded
  `lost`), and a started run there is `unknown` to it.
