# Sandbox runtime lifecycle (production.md C3; review 2026-12-14)

Status: **construction, before implementation**. This text changes no Formal semantics and adds no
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
| Disposal | when the Sandbox's last end closes, or on an admin `dispose`: `disposing` | `dispose(id)` | `disposed`; later runs refused `disposed` |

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
