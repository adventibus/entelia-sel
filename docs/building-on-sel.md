# Building on SEL: the standard executors from outside

For a package author whose executors use SEL's, or are used by them. For each standard type, five answers:
how an outside package finds and creates it, its messages, how it takes and passes on rights, what happens
after a Worker failure, and how it ends and frees what it holds. Messages and operations are specified in
[`spec/programs.md`](spec/programs.md) §2; this page says where each one fits.

A package needs nothing of SEL to be installed and run: an Executor Package is installed and hosted by
entelia (entelia `docs/spec/worker-package.md`). SEL is what it composes with: Root, the registries, the
providers and the sessions.

## Rules for every type

- **Discovery** is by name in a registry (`lookup`, `list` by description) or by an end given to you. No type is
  found any other way; an end you were not given you cannot reach.
- **Creation** is by type name: Root's `create` (an operator's definition), a provider's `prov` (under its policy),
  or your own `spawn`. A type with a descriptor is created from its declared parameters only.
- **Messages:** `call {key, req}` and `reply {key, req, out}`; `out` is `ok`, `refused` or `uncertain`. Keys are
  yours: never reuse one with another request. **Send `release {below}`** once you have read answers, and **give
  ends back** (`transfer(e, e)`) when done: a shared service keeps what you leave, and every caller shares its room.
- **Recovery:** every committed state is a valid start for another Worker. A call you made is in your state until
  its reply is read; a Tool answers a repeat from its record; `uncertain` is never repeated by a Tool, so after it
  retry, if you still want the effect, under a new key.
- **Effects** outside the model get the record, the ledger and H_NR only through a Tool
  ([`spec/programs.md`](spec/programs.md) §5). Exactly-once execution and external rollback are not claimed.
- **Workspace files** are outside the model: a restore leaves them ahead. Write once, under content names, with
  `exclusive`, and commit the name ([`spec/programs.md`](spec/programs.md) §10.0).

## The types

| Type | Found and created | Protocol | Rights in and out | After a Worker failure | Ends and frees |
|---|---|---|---|---|---|
| `std.registry` | Root: only the admin and the Configurator hold ends. A session's registry `R`: the `env` an Agent or target gets. Created by `create`/`prov` of type `std.registry` | `lookup`, `resolve`, `list`; admin `register`, `unregister`, `grantAdmin`, `create`, `members`, `migrateOut`; `stop` | takes ends by `register`/`create` (`"$grant:<n>"` gives a child a new end to another entry); hands out only new ends (`duplicate` + `transfer`), never a registered end itself | each change is recorded by `(end, key)`: a repeat gets the same answer, no second spawn | on `stop` from an admin end, once no member and no work is left; every end goes back to its peer |
| `std.provider` | in `R` as `agents` (description `kind: agents`); made by Root `create` with `policies`, or per session by `prov` of a managed `std.provider` (`kind: provisioned`; never `kind: session`, session.md change 1) | `prov {type, def}`; admin `withdraw`, `allow`, `policy`; `stop` from its parent | gives a child duplicates of its grants and the requester the handover end; a caller can never put an end in `def` | the `prov` record answers a repeat; no second child | a session's provider when its handover end comes back (the session's registry gives its entry back); Root providers live on |
| `std.sessions` | the alias `sessions` (one per Engine); created only where `entelia-session` is installed (no descriptor) | external `createSession {assertion, session}` | gives each session the services its definition lists: `shared` (an entry in `R`), `scoped` (an end `U` holds), `provisioned` (a handover, bound once), `session` (a child of `U`); keeps no session end | the decision is recorded once; later steps read the record | never. Its record keeps every session (about 110 bytes each): above some 55 000 it creates no more, and an operator makes a new system |
| `std.session` (`U`) | the alias `session.<id>`; only the Session Provider makes one | external `task`, `open`, `message` (each with `text`, `input` or both, forwarded unchanged), `stop`, `close`, `refresh`, `resolve`, `respond`, `delegate`, `file`, `end`; lanes | per task: `derive` on each scoped end, then spawns the target with a new end to `R` and the derived ends, transferred | statuses only advance; a retry dispatches nothing; after a restore an outcome may be unknown, and is shown so | on `end`: conversations closed, closers run (`dispose`), `stop` to `R` and its children, ends given back, `terminate`. Its alias stays bound |
| `std.agent` (or the subagent type the `agents` description names) | not looked up: `U` spawns it as the target; a parent Agent gets one by `prov` from `agents` | `task`, `message`, `refresh`, `stop`, `close`, `resolve`, `unresolved` ([`spec/agent.md`](spec/agent.md) §5.2) | takes `env`, `tools`, ends from lookups and `prov`; to a child: its own registry, `narrow` on the workspace, `derive` on Auth; resolvers to its heir | `work` and `calls` are committed; `uncertain` is never repeated; unknown effects are listed with their resolvers | after `close`, or a one-shot answer: every end to the owner of its dual, resolvers to its heir, `terminate` |
| `std.model` | an `R` entry `model` (shared), or provisioned | `infer {system, messages, tools}` | none beyond the caller's end | a Tool: its record answers a repeat; its class is its target's | never (long-lived); a caller's entries go with its released keys or returned end |
| `std.workspace` | never in `R`: scoped ends only, passed on by whoever holds one | `read`, `list`, `stat`, `write {exclusive?}`, `delete`, parts, `narrow`, `derive`, `attach` | `narrow {prefix, mode}` and `derive` make new ends within your scope, never wider; `attach` gives a credential | idempotent: a repeat is harmless; see "Workspace files" above | never; a scope goes when its channel is closed |
| `std.auth` | scoped only, like the Workspace | `session` (admin end), `derive {resources?}`, `acquireCredential {resource}` | `derive` within your resources; credentials are references ι, never secrets | idempotent | never; a bound end goes when its channel is closed |
| `std.ui` | in `R` as `ui` (kind `interaction`); one per session, `U` its parent | `ask {question, responders?, observers?, kind, about?}`; `prompt`, `respond`, `resolved`, `not_admitted` on ι; `withdraw` | ι = a new end to its parent per question | an intent until a response; a withdrawn question is `uncertain` | on `stop` from its parent; ι given back |
| `std.sandbox` | in `R` as `sandbox` (the handover end); made by `prov` from the `sandbox` provider, then `bind {ws}` once | `run`, `start`, `poll`, `cancel`, `status`, `dispose` | takes one Workspace end by `bind`, only through its handover; `attach` before each run | nonrepeatable: a run whose outcome is unknown is `uncertain`, never run again | `dispose` from `U`'s closer, or when unreachable: runtime removed, ends returned |
| `std.mcp` | scoped (`ends: bound`, the default): `U` holds the session's end and gives each target a `derive`d one; an `R` entry only with `ends: open`; description `kind: mcp` | `list`, `invoke {operation, input, cred?}`, `describe`, `narrow {tools}`, `derive` | takes a credential reference ι in the request; `narrow`/`derive` make ends with your tools or fewer | its configured class (default `nonrepeatable`) | never; per-caller entries as for every Tool |
| `std.admin`, `std.configurator` | operator only: the alias `admin`; the Configurator is looked up by the admin | `call`, `deliver` / `run`, `status`, the lock operations | operator authority only; never reached by a package | each step is sent once; a refusal or `uncertain` fails the run, no retry | never |

## Limits a package should know

- **One Session Provider per Engine**: the alias `sessions` is fixed, so one system has one session entry point
  and one target type (`sessions.target`). An application that needs its own target configures that system's
  Session Provider; two applications with different targets are two systems.
- **Shared Tools.** A caller with 64 unsettled effects at a Tool gets `unresolved_effects` for new effects there;
  others are served. Entries that are settled, released or returned go; everything else counts against the
  Tool's state, which all callers share.
- **Subagents** are of the type the `agents` description names (`std.agent` by default); the type must take the
  child protocol ([`spec/agent.md`](spec/agent.md) §5.7).
  A subagent is given the model, a narrowed Workspace, a derived Auth end and MCP services. It is given no Sandbox and
  no service of your own: an end to one may reach further than the subagent's Workspace.

## A session target of your own

`sessions.target: {type: app.agent, init: {...}}` makes every task of the system's sessions go to your type. `U`
spawns one per `task` (a one-shot conversation) and one per `open` (a conversation that lasts until `close`), with:

| Field | What it is |
|---|---|
| `env` | `{endpoint: e}`: a new end to the session's registry `R`, delivered with the spawn. Look services up there by name (`lookup`, `list`) |
| `tools` | `{name: end}`: one derived end per `scoped` service of the session (for example `workspace`, `auth`), already within the user's scope |
| the target's `init` | whatever the definition's `target.init` sets |
| `home`, `descs`, `once`, `stream` | only those the definition names in `target.session_fields` (none by default): `home`, the conversation's folder under `target.init.home`; `descs`, the scoped services' descriptions; `once`, whether the conversation is a one-shot `task`; `stream`, the gateway stream reference. `std.agent` takes all four; the session never infers them from a field's name |

`U`'s initialization check (`packages.initial_payload`) runs against your type's descriptor: declare `env` and
`tools` there. Then `U` sends `{"op": "task", "text"?, "input"?}` (or `message` in an open conversation) as a keyed
call, and records your reply's `out` as the request's result.

Your type owes `U`, as every caller of SEL owes a service (`spec/programs.md` §2.1):

- answer each call once, with a `reply` echoing its key and request; take `stop`, `close` and `refresh` too
  (answer `ok {}` if they mean nothing to you);
- after a `task` is answered, end: give every end back (`transfer(e, e)`), then `terminate` in a later activation
  (`terminate` is taken only by an activation's first commit, from a view with no channel to anyone). After `close`
  do the same. An executor that waits after its answer stays forever;
- send `release {below}` to each service you call once you have read its answers, and give the service ends back
  when you are done.

`std.agent` is the reference for all of it (`spec/agent.md` §5.2, §5.8).

## The library: `entelia_std`

A package built on SEL may use these modules; they are the code the standard packages use:

| Module | What it gives |
|---|---|
| `entelia_std.protocol` | the messages of `spec/programs.md` §2.1 (`Call`, `Reply`, `Release`, `Stop`, …) and the helpers `ok(r)`, `refused(why)`, `UNCERTAIN`, `ref(end)` (an end in a message), `outcome(out)` |
| `entelia_std.tool` | `ToolService[ToolState]`: a Tool with `OPS`, `LOCAL`, `READS`, one `effect` class and `invoke(state, job)`; the record, the ledger and H_NR come with it (`examples/acme-pdf`) |
| `entelia_std.keyed` | `Job` (`via`, `key`, `req`): a request read and not answered yet |
| `entelia_std.runtime` | `serve`: the Worker runtime a SEL package names in `runtime.worker`; `config()`: the Worker's configuration |

A Tool's answer reaches a model as it is: a tool message's `content` is `{"ok": r}`, `{"refused": why}` or
`{"uncertain": null}`.

## Running a system

The reference deployment (`deploy/reference/launch.py`, `deploy/reference/README.md`) is the worked example of
every setting. In short:

- **Workers** of SEL packages read one JSON configuration: `assertion_key_file` (the key the gateway signs
  ingress assertions with), `policy` (`Allow`), `exposure_token_file` (the Engine's exposure token, for `U`),
  `effect_ledger` and `system_namespace` (needed by every Tool of a class other than `read`, §5.1), `health_dir`,
  `package_lock`, and each package's backend settings (the Workspace's `root` with its `.entelia-resource`
  identity file, `vault_dir`, `mcp_servers`, `sandbox_root`, `model_scripts`, …). `lease_ms` and the other Worker
  options are `entelia.worker_cli`'s.
- **The gateway** (`python -m entelia_session.gateway <config.json> <host:port>`): `engine`, `alias_dir` (the
  Engine's external token directory), `assertion_key_file`, one identity provider (`oidc {issuer, audience,
  principal_claim}`, or `users_file`: `{bearer token: principal}` for tests), optionally `policy`, and
  `effect_ledger` with `system_namespace` to report abandoned effects.
- **A package of your own** is installed with `entelia.host` like any package (entelia `worker-package.md` §11);
  if it depends on `entelia-std`, give the host where its wheels are (`index=["--find-links", <dir>]`). Or it goes
  through SEL's own package lifecycle with the standard packages (below). Workers that
  create your types without hosting them (the Configurator, providers) find their descriptors through
  `ENTELIA_CATALOG` (a directory holding your `entelia.yaml` and `init/`).
- **Tests without a paid model:** the Model's `scripted` driver answers from scripts: `model_scripts: [module]` in
  the Model Worker's configuration, each module with `SCRIPTS = {name: function(request) -> result}`, where
  `request` and `result` are the `infer` shapes of `spec/programs.md` §2.3; a Model executor made with `{model:
  <script name>, target: {driver: scripted}}` uses one. `echo` is built in.
- **Right after bootstrap** the gateway answers a new session `502 {"error": "submit_failed"}` until the Session
  Provider has bound the alias `sessions` (it then appears in the Engine's exposure): wait for that alias before
  the first `POST /v1/sessions`.
- **Inspecting a running system** for tests: read the admin snapshot through the Engine directly, not through the
  oracle's recorder (`entelia.testing` `Server.direct_url`), or the recorded history grows past what the oracle
  accepts.

## Your package in SEL's package lifecycle

The operator's path for an outside package, as for SEL's own: artifacts, then the platform tool
(`entelia-packages --help` names every command and option), then the Configurator. Graph Engineering's
`tests/test_sel_lifecycle.py` is a worked example on real Engines.

- **Artifacts.** `python scripts/artifacts.py all <out>`, then `python scripts/artifacts.py add <out> <project>`:
  the package's wheel (named by its distribution, whatever the package's name), its environment, its catalog
  entry and its entry in `<out>/lock.json`. A wheel is a package's by the manifest it carries.
- **A supervised system.** The Engine runs with `server.unrestricted_worker_token = false`, so every Worker runs
  under a scoped credential. `entelia-packages --artifacts <out> restore-reconcile --lock <lock.json>` brings up a
  new system from a lock: it makes each package's credential and writes one hand-off file per package into
  `--home`; `--on-handoff CMD` is run for each (the deployment starts or replaces that package's Workers). A
  Worker is started from a hand-off as `<env>/bin/python -m entelia.worker_cli --packages <package> <engine>
  <token file> <config> <credential>/<n>`; a Worker whose credential is disabled exits with code 75 (its
  replacement is under the new hand-off).
- **Install and upgrade.** `entelia-packages switch <package> --wheel <wheel>`: a package not yet in the lock is
  installed, one in it replaced; the switch goes `prepared → fencing → activating → active`, each phase committed,
  so `switch <package>` with no wheel continues one interrupted. A replacement must be the same package, keep
  every type and read every state version its executors may hold; else it is refused with nothing changed.
- **Uninstall.** `withdraw <package>` (the Configurator stops making its types, every managed provider
  acknowledges), then `uninstall <package>` (`--dry-run` lists the executors that would wait): its credentials are
  disabled and hosting ends; nothing is deleted and no executor ends. **A package the system's plan names cannot
  be uninstalled** (`in_plan`, nothing disabled): that includes the package of the sessions' target type, so an
  application whose own type is the target is withdrawn or upgraded, not uninstalled. `unhostable` lists the
  executors that wait, with `executable: true` for one that has something to take; a call sent to it waits in its
  channel (it is not listed among its tasks until read). Installing the package again (`switch --wheel`) lets them
  go on from their committed state; `allow <package>` ends the withdrawal.
- **Tests with the unrestricted token off.** `entelia.testing` settles a commit whose answer was lost with
  `worker.token`; add that token as a credential of its own before the test ends, as SEL's `tests/deployment.py`
  does.
