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
| `std.provider` | in `R` as `agents` (description `kind: agents`); made by Root `create` with `policies`, or per session (`kind: session`) | `prov {type, def}`; admin `withdraw`, `allow`, `policy`; `stop` from its parent | gives a child duplicates of its grants and the requester the handover end; a caller can never put an end in `def` | the `prov` record answers a repeat; no second child | a session's provider on `stop` from its parent (`give_back`); Root providers live on |
| `std.sessions` | the alias `sessions` (one per Engine); created only where `entelia-session` is installed (no descriptor) | external `createSession {assertion, session}` | gives each session the services its definition lists: `shared` (an entry in `R`), `scoped` (an end `U` holds), `provisioned` (a handover, bound once), `session` (a child of `U`); keeps no session end | the decision is recorded once; later steps read the record | never. Its record keeps every session (about 110 bytes each): above some 55 000 it creates no more, and an operator makes a new system |
| `std.session` (`U`) | the alias `session.<id>`; only the Session Provider makes one | external `task`, `open`, `message` (each with `text`, `input` or both, forwarded unchanged), `stop`, `close`, `refresh`, `resolve`, `respond`, `delegate`, `file`, `end`; lanes | per task: `derive` on each scoped end, then spawns the target with a new end to `R` and the derived ends, transferred | statuses only advance; a retry dispatches nothing; after a restore an outcome may be unknown, and is shown so | on `end`: conversations closed, closers run (`dispose`), `stop` to `R` and its children, ends given back, `terminate`. Its alias stays bound |
| `std.agent` (or the subagent type the `agents` description names) | not looked up: `U` spawns it as the target; a parent Agent gets one by `prov` from `agents` | `task`, `message`, `refresh`, `stop`, `close`, `resolve`, `unresolved` ([`spec/agent.md`](spec/agent.md) §5.2) | takes `env`, `tools`, ends from lookups and `prov`; to a child: its own registry, `narrow` on the workspace, `derive` on Auth; resolvers to its heir | `work` and `calls` are committed; `uncertain` is never repeated; unknown effects are listed with their resolvers | after `close`, or a one-shot answer: every end to the owner of its dual, resolvers to its heir, `terminate` |
| `std.model` | an `R` entry `model` (shared), or provisioned | `infer {system, messages, tools}` | none beyond the caller's end | a Tool: its record answers a repeat; its class is its target's | never (long-lived); a caller's entries go with its released keys or returned end |
| `std.workspace` | never in `R`: scoped ends only, passed on by whoever holds one | `read`, `list`, `stat`, `write {exclusive?}`, `delete`, parts, `narrow`, `derive`, `attach` | `narrow {prefix, mode}` and `derive` make new ends within your scope, never wider; `attach` gives a credential | idempotent: a repeat is harmless; see "Workspace files" above | never; a scope goes when its channel is closed |
| `std.auth` | scoped only, like the Workspace | `session` (admin end), `derive {resources?}`, `acquireCredential {resource}` | `derive` within your resources; credentials are references ι, never secrets | idempotent | never; a bound end goes when its channel is closed |
| `std.ui` | in `R` as `ui` (kind `interaction`); one per session, `U` its parent | `ask {question, responders?, observers?, kind, about?}`; `prompt`, `respond`, `resolved`, `not_admitted` on ι; `withdraw` | ι = a new end to its parent per question | an intent until a response; a withdrawn question is `uncertain` | on `stop` from its parent; ι given back |
| `std.sandbox` | in `R` as `sandbox` (the handover end); made by `prov` from the `sandbox` provider, then `bind {ws}` once | `run`, `start`, `poll`, `cancel`, `status`, `dispose` | takes one Workspace end by `bind`, only through its handover; `attach` before each run | nonrepeatable: a run whose outcome is unknown is `uncertain`, never run again | `dispose` from `U`'s closer, or when unreachable: runtime removed, ends returned |
| `std.mcp` | an `R` entry `mcp` (shared); description `interface: mcp` | `list`, `invoke {operation, input, cred?}` | takes a credential reference ι in the request | its configured class (default `nonrepeatable`) | never; per-caller entries as for every Tool |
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
