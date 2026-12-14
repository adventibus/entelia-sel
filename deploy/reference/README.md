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

```sh
python scripts/artifacts.py all ../.artifacts && python scripts/artifacts.py add ../.artifacts examples/acme-pdf
OPENROUTER_KEY=… python deploy/reference/launch.py up deploy/reference/reference.yaml
python deploy/reference/scenarios.py ../.reference/deployment.json      # every scenario; or name some: s3 s7
python deploy/reference/launch.py down deploy/reference/reference.yaml
```

Secrets come from the environment (`secrets`) or are generated. They are written owner-only into
the secrets file, never into `reference.yaml`. `down` stops exactly what `up` started, by process
id and container name.

**Not yet.** Workers on another machine: the container is another network host on the same
machine. Scenarios 8–11. Backend combinations other than this one.
