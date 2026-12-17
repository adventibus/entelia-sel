# entelia-sel

The standard Agent System of Entelia (SEL): Core and SEL programs as **worker packages**, run by
Workers on an unchanged `entelia` Engine. Sessions, Agents, Model, Workspace, Sandbox, MCP, Auth
and Interaction services are ordinary programs on the public API; the Engine knows none of them.

Split from [`adventibus/entelia`](https://github.com/adventibus/entelia) at `02ce4aa` (Milestone 2,
M2-A). Boundaries: `entelia/docs/plans/platform-design.md` §12.

## Layout

| Path | What |
|---|---|
| `std/` | `entelia-std`, the shared library: SEL protocol, the bases `keyed.Service` and `tool.ToolService`, Tool record, the SEL Worker runtime (`entelia_std.runtime:serve`), adapters, contract checkers, initialization policies, the definition compiler, the standard bootstrap (`m0`, `bootstrap`) |
| `definitions/` | system definitions run by the configurator: `standard-agent-system.yaml` |
| `packages/<name>/` | the nine worker packages `entelia-<name>` (core, session, agent, model, workspace, sandbox, mcp, auth, interaction): manifest `entelia.yaml`, one entry point per program type in `entelia.programs`. A package never imports another; it creates another's type by name |
| `tests/` | contract checkers, runtime, Sandbox, provisioning, the end-to-end scenarios and the M2-A acceptance (three Worker pools on one Engine) |
| `docs/spec/` | `programs.md` (the packages as built), `security.md`, `user-api.md`, `integration-review.md` |
| `docs/plans/` | Milestone 2 plan and status |

## What it uses from `entelia`

Only the public SDK (`entelia`, Python) and the server's public API:

- `StandardExecutor`, the Worker runtime, the clients and the codec;
- `entelia.packages` and the `entelia-worker` command: finding installed packages by entry point
  and running a Worker for chosen packages (the manifests name `entelia_std.runtime:serve` as
  their Worker runtime);
- `entelia.testing`, the test harness: a real `entelia-server` per test behind a recorder, the
  whole history checked on the oracle.

Engine, API, SDK and verification specs (`engine.md`, `api.md`, `sdk.md`, `worker.md`,
`verification.md`, …) cited here are in `entelia/docs/spec/`.

## Develop

With an `entelia` checkout beside this one (`../entelia`, or set `ENTELIA`):

```sh
scripts/dev-setup.sh          # .venv, editable SDK + library + packages; builds the binaries
export ENTELIA_SERVER_BIN=../entelia/target/debug/entelia-server
export ENTELIA_ORACLE_BIN=../entelia/target/release/oracle-check
.venv/bin/python -m pytest -q
.venv/bin/entelia-worker --list   # the installed packages and their types
```

The real-backend tests run when their backend is present, and are skipped otherwise:

| Backend | Needs |
|---|---|
| S3 (MinIO) | `uv pip install boto3` and `ENTELIA_MINIO_BIN`: a MinIO server binary (MinIO ships source only: `go install github.com/minio/minio@latest`) |
| containers | `docker` with the `alpine:3` image |
| bubblewrap | `bwrap` (Linux) |
| MCP over Streamable HTTP, OAuth | `uv pip install mcp` (the official SDK's server plays the external server; the tests' own authorization server) |
| OpenID Connect sign-in (Dex) | `ENTELIA_DEX_BIN`: a Dex binary (`go build -o dex ./cmd/dex` in a Dex checkout, v2.46.1 used) |
| OpenBao credential store | `ENTELIA_BAO_BIN`: an OpenBao binary (`go build -o bao .` in an OpenBao checkout, v2.7.3 used) |
| a real model | `ENTELIA_REAL_MODEL=1` and `OPENROUTER_KEY` |
| packages installed from wheels | `scripts/artifacts.py all <out>` then `ENTELIA_ARTIFACTS=<out>` |

Packages as artifacts: `scripts/artifacts.py all <out>` builds a wheel for the SDK, the library and
every package; locks each Worker environment with hashes (native wheels among the dependencies);
installs each environment from its lockfile alone; and extracts each package's metadata (its
manifest and descriptors) into `<out>/catalog`. A Worker of an environment runs
`<out>/envs/<env>/bin/entelia-worker --packages $(cat <out>/envs/<env>/packages.txt)`.

A Worker pool: `entelia-worker --packages entelia/agent,entelia/model <engine-url> <token-file> [config.json] [worker-id]`.

Package lifecycle after the build: the platform tool `entelia-packages` (`tools/packages`, installed
by `scripts/dev-setup.sh`; `entelia-packages --help`). It switches a package's version through a
committed `prepared → fencing → activating → active` lifecycle, one Engine Worker credential per
locked version (Engine E-10); withdraws and allows provisioning (the committed policy of every
managed Provider, acknowledged); uninstalls (hosting ends, nothing is deleted; `unhostable` lists
what waits); purges artifacts inside a quiesced boundary only; and reconciles after a restore
(`restore-reconcile`) or a disaster recovery (`recover`). `check-lock` is the restore check.
Design: `docs/spec/proposals/package-switch.md`.

## Status

Milestone 2: M2-A (packages, type-aware acquire, Worker pools) and M2-B (configurator, system
definitions) done; M2-C next. The target and
its completion gate: `docs/plans/sel-target.md`; progress: `docs/plans/milestone-2-status.md`. No release yet: work stays on `develop`.
