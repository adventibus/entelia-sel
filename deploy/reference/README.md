# The reference deployment (production.md E)

The standard system without UI, built from a minimal M0 on independent processes, with real
backends:

| Part | How it runs |
|---|---|
| Engine | the `entelia-server` binary: init from `M0`, then `serve` |
| Workers | one per artifact environment (`scripts/artifacts.py all`, `add examples/acme-pdf`), each from its own environment; the `model` pool in a container (`python:3.12-slim`), installed there from its hashed lockfile and reaching the engine through the host's address |
| Gateway | `python -m entelia_session.gateway`, OIDC from Keycloak |
| Identity | Keycloak 26.4 (container), realm `keycloak-realm.json` |
| Storage | MinIO (process), the `users` bucket; the Workspace on S3 |
| Model | OpenRouter, `openai/gpt-oss-20b` |
| MCP | the official SDK's server over Streamable HTTP (`tests/mcp_http_server.py`) |
| Sandbox | bubblewrap, with the session's scoped Workspace |
| Package | `acme/pdf`, an independent package |

Two backend combinations, each its own configuration (ports, directory, container names), so both
can run at once:

| | `reference.yaml` | `reference-2.yaml` |
|---|---|---|
| storage | MinIO (S3) | a local directory |
| Sandbox | bubblewrap | containers (`alpine:3`, docker) |
| model | `openai/gpt-oss-20b` | `qwen/qwen3-235b-a22b-2507` |
| identity, MCP, package, Worker in a container | the same | the same |

```sh
python scripts/artifacts.py all ../.artifacts && python scripts/artifacts.py add ../.artifacts examples/acme-pdf
OPENROUTER_KEY=… python deploy/reference/launch.py up deploy/reference/reference.yaml
python deploy/reference/scenarios.py ../.reference/deployment.json      # every scenario; or name some: s3 s7
python deploy/reference/launch.py kill  deploy/reference/reference.yaml worker-agent minio   # as a crash would
python deploy/reference/launch.py start deploy/reference/reference.yaml worker-agent minio
python deploy/reference/launch.py down deploy/reference/reference.yaml
```

Secrets come from the environment (`secrets`) or are generated. They are written owner-only into
the secrets file, never into `reference.yaml` or `pids.json`. A process gets only the secret
variables it is given (the S3 keys for Workers, MinIO's root for MinIO), never the operator's.
`down` stops exactly what `up` started, by process id and container name.

## The scenarios (production.md E)

| | Scenario | Checked by |
|---|---|---|
| s1 | built from a minimal M0 | the Admin's committed bootstrap result: every step done |
| s2 | a session through real user authentication | Keycloak password grant; a bad token refused |
| s3 | the Agent obtains its Workspace and Model | `workspace__read` in the archived transcript |
| s4 | Skills discovered in the Workspace | a `SKILL.md` written, found after a refresh |
| s5 | an independent package's tool and a remote MCP tool | `docs__text` and `mcp__word_stats` in the transcript |
| s6 | the Sandbox with the scoped Workspace | `sandbox__run` on the session's files |
| s7 | a subagent doing delegated work | `agent__delegate` with `workspace__read`; its count answered |
| s8, s9 | Workers and a backend killed during execution; work resumes; uncertain effects | the Agent, Sandbox and Model Workers (SIGKILL; the container docker-killed) and MinIO killed while a Sandbox command runs, then started: the message completes, the command ran once (by `/proc`), the uncertain call reported |
| s10 | a long conversation stays bounded | 30 turns with tools, the user's settings lowering the window: the Agent's state (the Engine's executors) without trend, every Model request (from the journal) under the bound, the journal per turn steady |
| s11 | the contracts hold after a package update, an Engine restart and a restore | acme/pdf 0.2.0 upgraded (the 0.1.0 Worker leaves, one from the new environment serves); the Engine killed and started; a restore to before the upgrade (the lock 0.1.0 again, the Workers follow); the tool serves the same session after each; the contract checks over the journal window from the restore |

The model is real and varies. A scenario never checks its wording. Where the model must copy data
between tools (base64 into `docs__text`), up to three attempts are made and counted. The
scenarios must run on a deployment as built: s11 refuses one already upgraded.

**Not yet.** Workers on another machine: the container is another network host on the same
machine. The security, performance, failure-injection and backup sections of E.
