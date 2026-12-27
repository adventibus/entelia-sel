# Formats: which systems this code runs

A system's data is its committed states (in the Engine's store), its effect ledger and its files. SEL
converts none of it. Code runs a system whose format it reads, and refuses any other without touching it.

## 1. The first supported format

Each committed state says its own version in the field `format`. A package's manifest says which one its code
writes and which ones it reads, `state: {version, accepts}`. The first supported versions are:

| Version | Types |
|---|---|
| 8 | `std.sandbox` (2026-12-28: as its format 7, with the runtime and command records of both lifecycles (`Runtime` with `ready_ms`, `active_ms`, `cause`, `data`, `unsynced`; every command a `Command` with `kind`, `end`, `result`, `syncing`, `reply_to`, `found`, `seen_ms`), the release record (`release`: reason, phase, attempts, both facts), the timed settings `timed` (`idle_ms`, `lifetime_ms`, `release_retry_ms`) with `policy.data` in place of `idle_s`/`lifetime_s`, `capabilities` in place of `abilities`, `cancel_next_ms`/`cancel_attempts` in place of `retry_at`, and the control states `WAKE`, `ALLOCATE`, `EXECUTE`, `OBSERVE`, `SYNC`, `SUSPEND`, `RELEASE`, `REMOVE` in place of `DISPOSE`; sandbox.md Part II §9); `std.workspace` (2026-12-28: as its format 7, with the sweep setting `sweep_ms` committed at creation and the sweep woken by a `std.wait` its `SWEEP` keeps (no tick), and the control states `UPLOAD` and `ISSUE`; workspace.md Part II §9); `std.session` (2026-12-26: conversations that stop and leave, one Interaction each, handovers, the `ended` notices kept, its limits committed at creation; the control state `step`, one state per responsibility, `phase` only the stage, a start's pending record `needs`, no `joined`; session.md Part II-B) |
| 7 | `std.auth`, `std.mcp`, `std.sandbox`, `std.workspace` (2026-12-28: as their format 6 below, with their own `SERVE`, `RECOVER`, `ADOPT` on the shared library, no inherited state (tool.md §II.12 items 1–3), and the adoption woken by a `std.wait` the executor keeps (`adopt_ms`, `waits`, `wait_seq`, `last_spawn_ms`, `max_waits`; no `tick_ms`, no `adopt_wait_ms`)) |
| 6 | `std.agent` (2026-12-26: one logical step per activation (with `timing.tick_ms`, README §8a timed duties): four selectors, a state per responsibility and the duty states, `pending` entries with their deadlines (`due`, `abandoned`), the committed `clock`, the wait policies committed in `timing`, Sandbox dispose repeats; agent.md Part II); `std.auth` (2026-12-26: resource and scope grants, pending consents, the class and the end check (with its `next` round) in its state; auth.md; control field `step`, one state per responsibility (owner review of 26 December: `END_CHECK`, `END_LOOKUP`, `END_OPERATOR`, `ENDING`, `ENDED`, `stopping`)); `std.configurator` (2026-12-26: the control state `step`, one responsibility each, with `phase` only the published stage; lifecycle changes `queued` by their handler and decided by `CHANGE`; admin.md Part II-B); `std.mcp` (2026-12-26: bound ends, the management end, `STOPPING`, and its limits and wait committed at creation, mcp.md; control field `step`, one state per responsibility (owner review of 26 December: `ENDING`, `ENDED`, `stopping` in place of `phase`)); `std.sandbox` (2026-12-26: management and execution ends, `retry_at` of a failed backend `cancel` or `dispose`, `binding`, the runtime's generation and backend ID, committed policy; control field `step`, one state per responsibility (owner review of 26 December: `CHECK`, `ATTACH`, `CANCEL`, `DISPOSE`, `ENDING`, `ENDED` in place of `ended`)); `std.sessions` (2026-12-26: aliases from a counter, the lifetime policy and `retired_exp`, failed creations held until their clean-up is confirmed, `open_count`, `held_count`, `held_reserved`, limits committed; the control state `step`: `SELECT`, `ASK`, `BIND`, `CREATE`, `RETURN`, `RETIRE`; session.md Part II-A); `std.workspace` (2026-12-26: its effect class, conditional changes, limits, ending phases and upload sweep (`swept_at`, `staged`) are committed state, workspace.md Part II; control field `step`, one state per responsibility (owner review of 26 December: `SWEEP`, `CLOSING`, `HANDING`, `ENDED`, with `stage` in place of `phase`)); `std.model` (2026-12-28: as its format 5 below, with their own `SERVE`, `RECOVER`, `ADOPT` on the shared library, no inherited state (tool.md §II.12 items 1–3), and the adoption woken by a `std.wait` the executor keeps (`adopt_ms`, `waits`, `wait_seq`, `last_spawn_ms`, `max_waits`; no `tick_ms`, no `adopt_wait_ms`)) |
| 5 | `std.admin` (2026-12-26: the control states `serve`, `ending`, `ended` and `ending` taken; the notes ring, `limits`, `refused`, typed orders; admin.md Part II-A); `std.model` (2026-12-26: `limits`, `retry_s`, `fallback`, `manage`, `dedup_ttl_ms`, `effect_deadline_ms`, `phase`, `retrying`; model.md Part II; control field `step`, one state per responsibility (owner review of 26 December: `RETRY`, `ENDING`, `ENDED`, `stopping` in place of `phase`)); `std.provider` (2026-12-26: the control states `serve`, `detach`, `pass_on`, `answer`, `ending`, `ended`; a record per provider below, `next_id`, trimmed `changes`; provider.md Part II); `std.registry` (2026-12-26: the control states `serve`, `offer`, `consent`, `move`, `ending`, `ended`; the table's `version` and the approved types `approved`, `approved_at`; registry.md Part II) |
| 4 | `std.ui` (2026-12-26: control field `step` with `NOTIFY`, `WITHDRAW`, `ENDING`, `ENDED`, and `stopping` in place of `phase`; interaction.md Part II) |
| 1 | `std.wait` (2026-12-28: one `woke` after `until_ms`, the control state `step` `SLEEP`, `ANSWER`, `ENDED`, its `slice_ms`; timing.md Part II) |

Each reads that version only. A `std.sandbox` state of format 7 (before 2026-12-28) is refused like any other: its `DISPOSE` step and `retry_at` have no function here, and its runtime statuses (`dormant`, `disposing`, `uncertain`) and background-only command records are not the lifecycles this code keeps. A `std.workspace` state of format 7 (before the sweep setting of 2026-12-28) is refused like any other: it commits no `sweep_ms`, so the sweep's due would be taken from the code. A `std.model` state of format 5, or a `std.auth`, `std.mcp`, `std.sandbox` or `std.workspace` state of format 6 (before 2026-12-28), is refused like any other: its `step` names the shared Tool's states, which these types no longer inherit, and its adoption waits on a tick. A `std.registry` state of format 3 is refused: it names no approved types, so every `create` would be judged by a Worker's packages again. A `std.provider` state of format 3 keeps a bare version per provider below, with no id or refusal, so a refusal below could not be told apart from silence; a `std.admin` state of format 3 has no notes ring or limits; a `std.configurator` state of format 4 has no run end, so anyone could change the lock. Each is refused like any other. A `std.registry`, `std.provider` or `std.admin` state of format 4, or a `std.configurator` state of format 5 (before the one-step-per-activation states of 2026-12-26), is refused like any other: its control field names states this code has no function for. A `std.session` state of format 7, or a `std.sessions` state of format 5 (before the one-step-per-activation states of 2026-12-26), is refused like any other: its control field names states this code has no function for. A `std.agent` state of format 5 (before the one-step-per-activation states of 2026-12-26) is refused like any other: its control field names states this code has no function for. A `std.agent` state of format 4 (before 2026-12-28) is refused like any other: it keeps no binding records, no resolver ends for its unknown effects and no hand-over party, so it could not say who holds its duties. A `std.mcp` state of format 4 (before 2026-12-26) is refused like any other: it names no bound ends, so every end would lose its rights. A `std.sandbox` state of format 4 (before 2026-12-26) is refused: it names no management end and keeps its runtime without generation or backend ID, so no command could be told apart from one of a lost runtime. A `std.workspace` state of format 4 (before 2026-12-26) is refused like any other: it says neither its class nor its limits, which the Workspace would otherwise take from the Worker's configuration. A `std.session` state of format 6, or a `std.sessions` state of format 4 (before 2026-12-26), is refused like any other: it keeps no counter for aliases and no clean-up owed, and reads its limits from the Worker's configuration. A `std.session` state of format 4 or 5 (before 2026-12-23), or a `std.sessions` state of format 3, is refused like any other (so is a `std.model` state of format 3, which has no committed retry bound or management end). A state of the six services built on the shared Tool from before their control field `step` (`std.model` 4, `std.mcp`, `std.auth`, `std.workspace`, `std.sandbox` 5, `std.ui` 3) is refused like any other: its `phase` would be read as no control state at all: a target written before `session_fields` would otherwise lose the fields the session used to add on its own (`once`, `descs`, `home`).
it is of a development build, and no code converts it. The effect ledger says its format in its own record; the first is 1. States and ledgers made
before say no format, or a lower one. They are of development builds, and no later code reads them.

## 2. What a refusal looks like

| Who | When | What it does |
|---|---|---|
| a Worker with `package_lock` | at its start, before it asks the Engine for anything: the lock's versions are not among those it reads | exits; the reason is in its log and, as `package_lock`, in its health report |
| a Worker without it | at the first state it is offered that says another version, or none | hosts nothing from then on and commits nothing; `state_format` in its health report and its log; the process stays until it is stopped |
| the gateway | at each request that reads or would write the system | `503 {"error": "state_format", "type", "found", "accepts"}`; nothing is submitted |
| the Configurator | `upgrade` and `prepare` to a package that does not read the locked versions | `refused("incompatible: type …: state version N not accepted …")`; the lock stays |
| a Tool, and `entelia-effects`, at the ledger | at each use of a ledger of another format | `ledger_unavailable`: `it is of format N, this code reads 1; it is not changed` |
| `entelia-packages` | a command that asks the Configurator | stops with the reason; nothing is sent |
| `entelia-effects` | a command that reads the system's states | `… its states are of no recorded format …`; no ledger is made |

In the log and in `<health_dir>/<worker>.json`:

```json
{"worker": "control", "ok": false, "state_format": {"type": "std.admin", "found": null, "accepts": [3, 3],
 "executor": "gen:0", "detail": "std.admin: its states are of no recorded format, this code reads 3; the data is unchanged (docs/operations/formats.md)"}}
```

`found: null` means that the state says no format. A Worker that is offered no executor reports nothing: a system
that waits offers only the executors users reach. Nothing is lost by a refusal: the journal, the states, the files and the
ledger are what they were. The Engine only counts the right it offered.

**Without a lock** a Worker knows what it is offered, not the whole system. If a later release changes some types only, a
Worker without `package_lock` can serve the others before it meets one it does not read. A state is never
read by code that does not accept its version. Give the Workers the lock to have every package
checked before any work.

## 3. What an operator can do

- **Keep the system** with the build that made it: start that build again on the same store. It goes on where it was.
- **Start a new system** with this build: another store, another namespace, another effect ledger, another
  `sandbox_root` and another `vault_dir`. Files of the Workspace are not of any SEL format and can be used again.

Do not edit a state, a manifest, a lock or a ledger to get past a refusal.

## 4. Changing a state

Who changes a state class, or what a map in one of its fields holds, raises `format` in the class and `state` in the
manifest, runs `scripts/descriptors.py`, and adds the new digest to `tests/state_versions.json`.
`tests/test_state_formats.py` fails when a class changes and its version does not. It cannot see a change inside an untyped
map. `accepts` names an earlier version only if the code really reads it and a test shows it on a system made by that version.
