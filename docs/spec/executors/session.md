# Session Provider (`std.sessions`) and User Session (`std.session`)

It builds on the shared contract in [`README.md`](README.md): requests and answers (§1, §2), settling unknown outcomes
(§5), ends (§6), limits (§7), the implementation standard (§8a), timed duties (§8b), late
answers (§8c). Code references are to `packages/session/src/entelia_session/` at `d0172a4` unless another path is
given; `keyed.py` is `std/src/entelia_std/keyed.py`. State formats at `d0172a4`: `std.sessions` 6, `std.session` 8.
Formal reference: `entelia-formal/spec/sel.md`, "Session and the User executor". Nothing here changes Formal or the
Engine. A change from `d0172a4` is marked **[v0.1]** in Part I and **[change n]** in Part II (the list is Part III);
everything else is what the code does. Owner decisions already in the contract: 26–28 December (`open-questions.md`):
`Stop` to a target, `U` without a Registry, committed limits, `configure` per conversation, `revoke`, a session's
Providers under the managed tree, the lifetime policy, D, E2, E3, C1, C2, A7, A8.

Two executors, one file, because one makes the other:

- **Session Provider** `SP` (`std.sessions`, alias `sessions`): checks a user's rights, composes the services a session
  gets, and makes the session.
- **User Session** `U` (`std.session`, alias `session.<id>-<n>`): one per session; the only way a user's requests enter
  the system and the only place their results are read from. It keeps the conversations' lifetime, delivers messages
  to their targets and ends the session. It knows no service's internals: it uses each service only through the
  operations this file names.

A third component, the **gateway** (`gateway.py`, `client.py`), is outside the model. It turns HTTP into the two
executors' external inputs and reads their published (committed) data back. Its HTTP form is
[`../user-api.md`](../user-api.md).

---

# Part I: public contract

## 1. Purpose

**Session Provider.**
- Takes `createSession` from an authenticated user, decides once which configured services that user may use, collects
  one end per service, and then makes the session atomically: its registry `R` and its User Session `U`.
- Publishes a record of the sessions it was asked for (`asking`, `created`, `denied`, `failed`), within its lifetime
  policy (§9). It keeps none of a created session's ends.
- Does not: serve a session's requests, run tasks, know what any service does (its configuration says how to get each
  end), change the services of a session after creation, or end sessions.
- **Placement is the composition's decision, not `SP`'s.** Which services are shared by all sessions and which are made
  per session (an Interaction, a Provider) is in `SP`'s configuration (§4.1); `SP` applies it and adds no rule
  of its own.
- **A session's Providers are made under the managed Provider tree.** A Provider a session needs (its `agents`
  Provider, the Provider of each Agent's Sandbox) is a `provisioned` service whose `call` is `prov` of a managed
  `std.provider`: it starts with that Provider's withdrawn types and acknowledges every later withdrawal
  (`provider.md` §4.3). Its handover end `g` is its parent end: `R` holds `g` as the entry and gives it back when `U`
  stops `R`, and that ends the Provider. **[v0.1]** `SP` refuses a configuration with a `session` service whose type is
  a Provider (`session_provider_type`). The managed Provider's policy for `std.provider` gives the child only
  `parent: {"$ref": "handover"}`; the child's own policies are written as a `$template` (`provider.md` §2), so they
  reach it unresolved and it fills them, with its own ends, for each Agent or Sandbox it makes: no right of the managed
  Provider moves into a session's Provider. The session's Provider is a session member (its `R` entry leads to it),
  and so is every executor it spawns (SEL19).

**User Session.**
- Takes the requests of one principal `u₀` and of the users `u₀` delegated to, each numbered, recorded once, and
  answered once in published data.
- Sends each request to its counterpart: a **target** executor for tasks and conversations, the session's Workspace for
  `file`, the Interaction service for `respond`. It answers by itself only where the request is its own matter (`open`,
  `delegate`, `revoke`, `end`, refusals). Users hold no ends, so `U` carries their requests; it never carries a call
  between two executors.
- Keeps the duty for unknown effects that an ended target handed to it (README §5, option (a)).
- Ends the session: closes conversations, tells provisioned services, stops the session's own executors, gives every
  end back.
- Does not: interpret task text or `input`, choose models or tools, run anything outside, decide approvals (the
  Interaction service and the asker do), keep a history (the target archives one), or keep time (§8).

**The target is any executor** that takes `env` and `tools` and answers `task` (Formal: "a target type takes `env` and
`tools` and answers `task`", `programs.md` §7.2). The standard Agent is only the default. §4.4 is the whole contract a
target must meet.

## 2. Endpoint

| Executor | End | Who holds it | How obtained, passed, given back |
|---|---|---|---|
| `SP` | ingress (alias `sessions`) | the gateway, by the Engine's alias token | bound by `SP`'s Worker; carries `createSession` and the operator's `acknowledge` |
| `SP` | egress (same alias, read) | the gateway | `SP`'s published session records |
| `SP` | its own end to each granted service | `SP`, from its definition | never given out as such |
| `U` | ingress (alias `session.<id>-<n>`) | the gateway | read from `SP`'s record of the session (`alias`); carries numbered requests and lane operations |
| `U` | egress (same alias, read) | the gateway | `U`'s published data, filtered by the gateway |
| `U` | what a target gets | the target | at its spawn: a new, non-admin end to `R` (`env`), one end per scoped service made by that service (`tools`), the ask end of the conversation's own Interaction (`tools.interaction`) The target gives each back to the owner of its dual when it ends |

- Neither `SP` nor `U` serves a keyed operation: any `call` to either is answered `refused(unknown_op)`. Executors that
  `U` made reach it only through the replies and notices of the protocols it started (task calls, prompts,
  `admin_end`, `ended`).
- **Lending:** for a `shared` service the session's `R` gets a duplicate of `SP`'s end; every holder of a shared
  service's end has the same rights, as that service states. For `scoped`, the service itself makes the end for the
  principal (`narrow`, `session`, `derive`), so its authority is in the service's state. For `provisioned`, the end is
  a new executor's handover end. For `session`, `SP` spawns the executor with `U` as parent.
- `SP` never passes a scoped end to `R`: scoped ends go to `U` only. `U` never passes a plain duplicate of a scoped
  end: for each target it asks the service for a new one (`derive`, or the configured `lend` call).
- **Answers carry no ends to clients:** `U`'s results are published data only. Resolver ends from a target stay with
  `U` and are hidden from the client view.
- **Giving back:** `U` gives back derived ends of a target it did not make; `SP` gives back every end it obtained for a
  session whose creation failed (§8).

## 3. Authority

- **`createSession`:** the signed assertion in the input verifies for the audience `sessions` and names the same
  session, and `Allow(u, createSession)` holds; holding the alias grants nothing. Which services the session gets:
  those with `Allow(u, use:<name>)`, decided once at admission.
- **A request to `U`:** the assertion verifies to `u` for the session's alias, `Allow(u, session:<op>)` holds, and
  `u = u₀` or a recorded delegation of `u` covers `op`. `file`, `delegate`, `revoke` and beginning `end` are the
  principal's only.
- **Delegation:** `delegate {to, scope}` from `u₀` only, `scope ⊆ DELEGABLE` (`task`, `respond`, `open`, `message`,
  `stop`, `close`, `refresh`, `resolve`, `steer`, `configure`, `inspect`). It authorizes from the next request on (a
  delegation recorded with an input does not authorize the inputs taken with it). At most 32.
- **Revocation:** `revoke {to, scope?}` from `u₀` only removes the named operations (all, without `scope`) from `to`'s
  delegations, with the same timing as `delegate`. Requests already accepted from `to` go on and are answered.
- **A response to a prompt:** the responder is the principal or holds a `respond` delegation at the time the prompt
  arrived, and passes the question's own `responders` (which the Interaction service checks again).
- **User session rights and system administration are never mixed (C2):** `U`'s end to a target never carries the
  right to change its system instructions; `U` never calls `instruct`.
- **Trust:** the assertion key and `Allow` policy are the Worker's configuration, trusted (Formal C3.7).

## 4. Operations

### 4.1 Session Provider: `createSession`, `acknowledge`, configuration

External inputs on `sessions`:

```
createSession { op: "createSession", session: str /^[a-z0-9]{8,32}$/, assertion: str }   # gateway: POST /v1/sessions
acknowledge   { op: "acknowledge",   session: str, assertion: str }                       # the operator (A7)
```

- **Answer:** none on a channel. The outcome is the session's published record `{status, principal, allowed, n, alias?,
  exp, left?, why?, cleanup?, held?, acknowledged_by?}`, read by the gateway.
- **`acknowledge`:** the assertion verifies for `sessions` and `Allow(u, sessions:acknowledge)` holds (an operator's
  right). Taken only for a `failed` record that is `held` and has no end call out: `held` becomes `false` and the record
  names `acknowledged_by: u`. Anything else is counted as refused.

**Configuration** (set at creation only): `grants`, `services`, `descriptions`, `target`, `limits` (`session_limits`
for every `U`, and `SP`'s own record limits, §9). A configuration that fails its checks (each service well formed,
each grant present, no `session` service of a Provider type (`session_provider_type`), the target's and the Interaction's creation checks,
below) is not a valid initial state. Each service is one of:

| `kind` | Fields | What the session gets |
|---|---|---|
| `shared` | `name, grant` | an `R` entry: a new end to the grant's service |
| `scoped` | `name, grant, call` | the end the service answers to `call` (`{principal}` filled in), held by `U` |
| `provisioned` | `name, grant, call, bind?, end?, lend?` | an `R` entry: the handover end the provider answers. `bind {grant, call, field, op?}`: a second end obtained and sent through the handover end. `end`: the call sent through the handover end when the session ends, or when its creation fails. `lend`: the handover end goes to `U` instead of `R`, and each target gets its own end by this call through it (a Sandbox's `narrow`) |
| `session` | `name, type, init?` | a new executor of `type` with `parent = U`, made with the session; an `R` entry to it. Not a Provider type (`session_provider_type`) |

`target` is `{type, init?, session_fields?, overrides?, admin?, interaction?}`; `{principal}` is filled in
everywhere in it.
- `admin: <grant>` names the managing party that receives each target's separate `admin` end (§4.4).
- `interaction: <type> | null`: the type of each conversation's own Interaction (default `std.ui`; `null`: none).
- **[v0.1] Timed duties** of a target or an Interaction are their own (README §8b): each spawns its own Waits, so a
  session passes no timing end. `U` checks each Interaction's initialization against its descriptor before the spawn,
  as it does a target's (`bad_target`).

### 4.2 User Session: what a request is

- **Request:** an external input `{op, lane, seq, key?, …}` plus the gateway's `assertion` (never published). `seq` is a
  number in a lane the requester reserved; `(lane, seq)` names the request. `key` is the client's own label, compared by
  nothing.
- **Entry:** one per `seq`, published with `op`, `by` (the admitted user), `digest`, `status`, `out`, `own`. `status`
  goes `accepted → making → dispatched → done` and never back; `making` is used only by `task` and `open`.
- **Answer:** `out` in the entry once `done`: exactly one of `ok`, `refused`, `uncertain`. `own: true` means `U` answered
  by itself and nothing was dispatched. Without `own`, `out` is the counterpart's reply, unchanged (the gateway hides
  `resolvers`).
- **Lanes:** `reserve {lane, at, kind}`, `lane_close {lane}`, `release {lane, below}`; work and control lanes. Control
  lanes take `respond`, `stop`, `close`, `end`, `resolve`, `steer`, `inspect`, so none waits for room among work.
- **Not taken at all** (only the published `refused` count changes; the lane may show `refused: quota`): an input that
  fails authorization, is outside the requester's open lane, or has no room.

### 4.3 User Session: operations

`C` stands for `conversation: str`, the id `U` gave (`open`'s answer, or a task's `conversation` field). Every operation
may also be answered, as `U`'s own: `too_large` or `bad_request` (nothing of it kept), `unresolved_effects` (for
`task`, `open`, `message`: `U` holds 256 unsettled effects).

| `op` | Request | Dispatched to | Result | `U`'s own answers |
|---|---|---|---|---|
| `task` | `{text?: str, input?: object}`, at least one | a new target, as `task` | the target's reply | `bad_request`, `bad_target` |
| `open` | `{}` | (a new target, no call) | — | `ok {conversation: C}`, `bad_target` |
| `message` | `{C, text?, input?}`, at least one | the conversation's target | its reply | `unknown_conversation`, `closed`, `bad_request` |
| `steer` | `{C, text?, input?}`, at least one | the target | its reply | as `message` |
| `configure` | `{C, settings: object}` | the target, with only fields the target's `overrides` allow | its reply | `unknown_conversation`, `closed`, `bad_request`, `not_settable: <field>` |
| `inspect` | `{C}` | the target | its reply: `ok {progress}` (§4.4) | `unknown_conversation`, `closed` |
| `stop` | `{C}` | the target | its reply | `unknown_conversation`, `already_stopped`, `closed` |
| `close` | `{C}` | the target | its reply; the conversation is then `closed` | `unknown_conversation`, `closed` |
| `refresh` | `{C}` | the target | its reply | `unknown_conversation`, `closed` |
| `resolve` | `{call_id, disposition: happened\|not_happened, evidence?, note?, C?}` | the target while it is open; else `U` decides | the target's reply, or `U`'s `ok {resolution}` | `unknown_effect`, `closed`, `already_resolved`, `bad_request`, and the Tool's refusals (`user-api.md` §3) |
| `file` | `{action, path, …}`; principal only | the session's Workspace, through `U`'s own scoped end, with `origin` | the Workspace's reply, `uncertain` included | `bad_request`, `no_files`, `quota`, `not_permitted` |
| `respond` | `{prompt, answer}`; `answer` is `{choice, note?}` when the prompt has `choices` | `Respond` on the prompt's channel ι | the service's `Resolved` (`ok {answer, by}`) or `NotAdmitted` (`refused(why)`) | `unknown_prompt`, `not_permitted`, `not_responder` |
| `delegate` | `{to: str, scope: [op]}`; principal only | — | — | `ok`, `not_permitted`, `bad_request`, `quota` |
| `revoke` | `{to: str, scope?: [op]}`; principal only | — | — | `ok {revoked: [op]}`, `not_permitted`, `bad_request` |
| `end` | `{}`; principal only to begin it | — | — | `ok {}` or `ok {cleanup_required: {…}}` |
| any other op | | — | — | `unknown_op` |

- **`task`:** a one-shot conversation with `once: true`, so `stop`, `steer`, `inspect` and `configure` reach it while it
  runs; it is `closed` with the task's answer.
- **`respond`:** for a prompt with `choices` the answer is `{choice, note?}`; a decision is never read from free text.
  `not_admitted {why}` → `refused(why)`, `why` one of `not_responder`, `unknown_prompt`, `bad_answer`, `too_long`.
  After a `refused` the prompt stays pending and may be answered again under a new `seq`.
- **`close`:** the conversation is `closing` from the dispatch, `closed` when the reply comes, whatever it says.
- **`resolve`:** while the target is open it decides (relayed with `by` and `under`). Once the target has ended and
  handed over the resolver, `U` asks the Tool `check_effect`, answers the user (that answer is the decision), then
  tells the Tool `record_resolution` until it takes it.
- **`configure`:** each field is checked against the target's `overrides` (field → JSON type); a field outside them is
  refused, never dropped. It lasts for that conversation only; lasting settings are the settings file, written with
  `file`.
- **`steer`:** guidance for the running work, which does not stop it; answered when recorded, not when acted on.
- **`inspect`:** a read of the target's committed progress; repeating it under a new `seq` is harmless.
- **`end`:** begins the end of the session (§8). Answered once nothing runs and every closer has answered.
- **A result too large to keep:** `ok {result_too_large: {bytes}, unknown?: [Unknown], more?: bool}` (own): the
  request was carried out and its answer could not be kept; the unknown effects in it are still listed.

### 4.4 What `U` asks of its target (`session-target/v1`)

This is the whole contract between `U` and a target.

**Initialization:**

| Field | Type | Always | Meaning |
|---|---|---|---|
| `env` | `{endpoint: end}` | if the session has a registry | a new, non-admin end to `R` |
| `tools` | `{name: end}` | yes | one end per scoped service whose `derive` (or `lend`) was answered `ok`; `interaction`, the ask end of the conversation's own Interaction |
| the target's `init` | as configured | yes | from the definition, `{principal}` filled in, overlaid by the user's settings file (only `overrides` fields). It is where the configuration says what the target may do with each `tools` end, e.g. the Agent's `delegation` (`agent.md` I.4.7); `U` passes it unread; the target checks it (the Agent refuses a `same` that does not meet its strict conditions at creation, and checks them again at each delivery, `agent.md` I.3.3) |
| `home` | str | if named in `session_fields` and `init.home` is a str | `<init.home>/conversations/<session>/<C>` |
| `descs` | object | if named | the scoped services' descriptions |
| `once` | bool | if named | `true` for a `task` |
| `stream` | object | if named | the gateway stream reference for this conversation (not a secret) |
| `admin` | `"separate"` | if `target.admin` is configured and the descriptor takes it | the target makes a separate `admin` end and sends it in `admin_end` |

`U` checks this against the target type's descriptor before spawning (and **[v0.1]** the Interaction's initialization
against its type's); if either does not fit, nothing is spawned, the derived ends are given back, and the request is
`bad_target`. Every service whose plain duplicate carries nothing (a Workspace, Auth, an MCP with `ends: bound`) is
configured `scoped`, never `shared`. A `U` made with no registry spawns targets without `env`; a target type that
requires `env` is then `bad_target`.

**Calls:** each is a keyed `call {key, req}` from `U` through the spawn channel; the target answers each once.

| `req.op` | Must the target take it? | Request | What `U` does with the answer |
|---|---|---|---|
| `task` | yes, if spawned for a `task` | `{text?, input?}` | the request's result. The target ends after answering |
| `message` | yes, if spawned for `open` | `{text?, input?}` | the result |
| `close` | **yes, always** | `{}` | conversation `closed`. The target ends after answering |
| `stop`, `refresh`, `steer`, `inspect` | may answer `unknown_op` | `{}` / `{text?, input?}` (`steer`) | the result (`inspect`: `ok {progress}`) |
| `configure` | may answer `unknown_op` | `{settings: object}` (fields already checked) | the result |
| `resolve` | may answer `unknown_op` | `{call_id, disposition, evidence?, note?, by, under}` | the result; the effect leaves `U`'s list on `ok` or `already_resolved` |
| `unresolved` | yes, if an answer of it had `more` | `{}` | read for more effects |

**Notices on the spawn channel:** `U` → target `Stop` (during `end`, to a target that answered `close` and still holds
its ends); target → `U` `admin_end {end}` (the separate `admin` end, when asked for); target → `U` `ended {unknown?,
resolvers?, more?, leftovers}` (what it would have answered `close`, after `Stop`, `agent.md` I.8.2).

- A target may answer `refused(unknown_op)` to every optional operation; `U` records that as the result, unchanged. A
  target's package manifest may list its optional operations, for reference only (decision D).
- **Progress:** a target that takes `inspect` answers from its committed state, without waiting for the current turn:
  `progress: {status: "idle" | "working" | "waiting" | "closing" | <own word>, summary: str (≤ 2,048), through: int}`.
  Streamed text is only a hint, never a result.
- **Unknown effects** (README §5, option (a)): any `ok` answer, and the `ended` notice, may carry `unknown`,
  `resolvers` (their ends transferred with that answer) and `more`. `U` lists each effect, keeps the resolvers, and asks
  `unresolved` until `more` is gone. An entry with `call_id: null` is listed as the operator's (`resolvable: false`).
- **Ending:** after answering `task` (one-shot) or `close`, the target gives every end back and terminates. `U` closes
  the spawn channel when the target's end comes back.
- **`Stop`:** answering `close` and ending are two facts. During `end`, a target that has answered `close` and still
  holds its ends is sent `Stop`. A target should take it as `close` and report in an `ended` notice; Formal lets it
  refuse. `U` has no clock: `end` is answered with the conversation named `stopping`, and `U` waits. A later `end` from
  `u₀` is the decision to leave it: `U` gives its own end of the spawn channel back over it and goes on ending; effects
  the target never handed over are the operator's.
- **A stopped target's ending result (A8)** may come after `end` was answered. `U` records it in the conversation's
  record (`conversations[C].ended: {leftovers, unknown: int, more?}`) and in the `cleanup_required` of every later `end`
  (`conversations: {C: {ended: …}}`, or `"left"`). The first `end`'s entry is settled only once each conversation it
  named `stopping` has ended or been left.
- **Prompts:** the target asks the user through its conversation's Interaction; it does not talk to `U` for that.
- **Interaction per conversation (E2).** `U` makes one Interaction (`parent = U`) per conversation, with the target, and
  passes its ask end as `tools.interaction`; it stops it (`Stop` on its parent end) once the target has given its ends
  back. A session-wide `ui` in `R` stays possible by configuration.
- **Administration (C2).** When `target.admin` names a managing party and the target's descriptor takes `admin`, `U`
  adds `admin: "separate"`; the target sends `admin_end {end}`; `U` passes that end on, unused, to the managing party in
  a `managed {session, conversation, principal, end}` notice, and keeps nothing of it. An `admin_end` `U` did not ask
  for is given back to the target over itself.

## 5. Results

**`createSession` outcomes:**

| Outcome | When | Promise |
|---|---|---|
| not recorded (`refused` + 1) | assertion invalid or not for `sessions`, `session` malformed or already used, the claims name another session, the assertion expires no later than `retired_exp` (§7), `max_open` sessions in progress, or no room for a record that could become `held` (§9) | nothing was asked of any service |
| `denied` | the principal is not one path segment, or `Allow(u, createSession)` fails | nothing was asked of any service |
| `asking` | admitted; `allowed` is fixed now | the session will become `created` or `failed` |
| `created` | every end came and every bind was answered `ok` | `R` and `U` exist; `U` is exposed at the record's `alias` |
| `failed` | a service's answer was not `ok` with an owned end | no `R` or `U` was made. `left` names the services whose ends had come; `why` the failing service and its refusal; every obtained end is given back, a provisioned executor first sent its `end` call, whose answer is in `cleanup`. `held: true` while an end call is out or one was answered other than `ok`, until the operator acknowledges it |

**User Session results:**

| The client sees | Meaning | What to do |
|---|---|---|
| `accepted`, `making`, `dispatched` | in progress | wait |
| `done`, `ok` | carried out; this is the result | read it, then `release` |
| `done`, `refused` | nothing was done outside, by `U` or its counterpart | change the request, or not; a new `seq` is a new request |
| `done`, `uncertain` | the counterpart does not know what happened outside | do not resend; settle it with `resolve` |
| `done`, `ok {result_too_large}` | carried out; the answer was too large to keep | read what was done another way |
| `refused: quota` (lane mark) | `U` had no room; nothing was recorded | release read entries; send the same `seq` again |
| `unknown` after a generation change | a restore happened | never assume "not done"; look at the effects and the transcript |
| `ok {cleanup_required}` to `end` | these services or conversations did not confirm their end | tell the operator; another `end` asks refused services again and leaves `stopping` conversations |

`U` never says `uncertain` of its own; it appears only as a counterpart's answer or a closer's answer in
`cleanup_required`.

## 6. Effects

- **Neither executor calls an outside system.** `SP`'s calls go to services; `U`'s go to targets, the Workspace, the
  Interaction service and Tools (through resolvers).
- **`SP`:** a `createSession` makes a session at most once. A lost HTTP answer means one session may exist that the
  client never heard of; it is listed by `GET /v1/sessions`. A failed creation leaves nothing held by `SP`.
- **`U`:** a repeat of a recorded request is harmless; a new `seq` with the same content is a new request. **At most
  one dispatch per `seq`**; a result only from a reply to that dispatch (`ResultsGrounded`).
- **Unknown effects:** `U` keeps every effect a target handed over until settled; the client settles it with `resolve`.
- **Attribution of effects to a session** (`user-api.md` §4, `std/src/entelia_std/effects_admin.py:acting_for`): an
  effect is the session's by the end its call came through, followed in the present history through `U`
  (`std.session`, its `session`), each target on the other side of a conversation's spawn end (`conversations[C].end`),
  and each subagent on the other side of an acting Agent's `helpers[id].end`, at any depth. `U`'s published state keeps
  these two names (`session`, `conversations[C].end`) for that reason; a target `U` left (§4.4) is no longer followed.

## 7. Concurrency

- **Order:** `U` takes inputs in the order the Engine gives them (R0). Requests of one kind are dispatched in `seq`
  order. Answers come in any order and are matched by key.
- **Repeat:** the same `seq` with an equal request changes nothing; with another request the `seq` is marked
  `conflict` and the first stays. Not compared: `assertion`, `key`, `generation`.
- **Release:** `release {lane, below}` retires every entry under `below` once each is settled (done; a `respond` with an
  observation; an `end` whose `stopping` conversations have each ended or been left) and no call of `U` names it. A
  retired `seq` is never taken again.
- **Several conversations** run in parallel; a request to one never waits for another.
- **No session id is ever used twice, and no repeat makes a second session (E3).** Aliases come from a counter that only
  grows (`session.<session>-<n>`, base 36), so no alias was ever bound before. While a record is kept, a repeat of its
  `session` is refused; a record leaves only by the lifetime policy (§9), and `SP` then keeps one number, the latest
  expiry of the assertions that have left (`retired_exp`), and refuses every `createSession` whose assertion expires at
  or before it.
- **Creation races.**
  - The gateway may send inputs to `U` from the commit that made it (the record says `created` in that commit). `U`
    takes them before it has joined `R`; they wait in its record like any other.
  - A service's end whose executor has already given its other end back when `SP` makes the session is still entered or
    passed; using it is answered `unavailable` by the Registry, or the call comes back unread.
  - An answer for a session that has failed is digested: its end is given back (§8).
- **Ending races.**
  - A `task` or `open` accepted before `end` is carried out: its target is made and then closed with the others; one
    arriving after `end` is not taken.
  - A request relayed to a target before `end` is answered by the target (or own `closed` if its `close` came first).
  - A target whose ends come back while a call to it is out: the call returns unread and the request is answered own
    `closed`; a `close` returned so confirms the conversation.
  - `respond` is taken in every phase of the ending; a prompt that arrives once `U` is stopping is recorded `withdrawn`
    and its channel given back.
  - A second `end` before the first is answered is not taken; after it, only as §8 says.

## 8. Lifecycle

Three lifetimes are kept apart:

- **Session:** `U`, from its creation by `SP` (or a definition) to its termination after `end`. `SP`'s record has its
  own lifetime (§9) and may leave `SP` while the session lives at its alias.
- **Conversation:** from the spawn of its target (by `open`, or the `once` conversation of a `task`) until the target's
  ends have come back, its Interaction has been stopped and is gone, and no entry or effect names it. `close` ends it
  from the user's side; `stop` ends only its current turn.
- **Task:** the `task` request's entry, until released. Its `once` conversation begins when the target is spawned and
  may outlive the entry or end before it.

- **Creation:** `SP` makes `R` and `U` atomically, `U` holding every end the session needs. **Failure:** nothing is
  made; every end obtained for it is given back, a provisioned executor first sent its `end` call (a Sandbox's
  `dispose`), a session's Provider ended by giving its handover end back, scoped ends given back. A failed record is
  `held` while an end call is out or was answered other than `ok`; `SP` gives no time limit and treats no silence as an
  answer. At most `keep_held` such records exist, the room reserved at admission; the operator's `acknowledge` takes
  one over once no call is out.
- **Ending words (README §6):** `U` takes `stop {C}`, `close {C}` and `end`. It sends `close` to targets, the configured
  end call to provisioned services, `Stop` to a target that answered `close` and stays, to each conversation's
  Interaction, to `R` and to its own children.
- **`end`:** no new work is accepted (responses still are); every open conversation is sent `close`; a target that
  answered and stays is sent `Stop`; once nothing runs, each provisioned service gets its end call; `end` is answered
  (with `cleanup_required`); once every entry is released, `U` leaves and stops `R`, then stops its own children, gives
  every end back and terminates. Its alias stays bound in the Engine; no later session gets it.
- **`SP`** lives with the system; it has no ending operation.
- **No timed behaviour.** Neither `SP` nor `U` has a timed duty: nothing they decide depends on time (a silent
  target, closer or service is named in `cleanup_required` and left by another `end`, never presumed by time).
- **Late answers** (README §8c): an answer after its request was answered (a target's `close` answer after its ends came
  back, an `ended` after `end` was answered, a service's answer for a failed session) is still digested: effects and
  resolvers noted, ends given back, the outcome recorded where §4.4 says; it never changes an answer already given.

## 9. Limits

- **Bounds:** `session_limits` (in `U`'s committed `limits`): 16 open work lanes per owner, 64 work lanes, one open
  control lane per owner, 4 closed control lanes per owner, 4,096 entries, 256 entries kept for control, a byte limit
  from the Engine's commit limit with `bytes_headroom` kept for control; 256 unsettled effects; 64 settled prompts; 32
  delegations; one request at most a fixed size per operation.
- **Room is never silent:** a request refused for room is marked in its lane and reads `refused: quota`.
- **Admission at the gateway (C1).** The limit on how many inputs reach `SP` and `U` is assumed of the gateway (outside
  the model): it admits, per client, a bounded number of inputs not yet seen taken and refuses the rest itself (HTTP
  429). `SP` admits a `createSession` only while fewer than `max_open` (64) sessions are `asking` or returning and, when
  some `provisioned` service has an `end` call, only while `held_count + held_reserved < keep_held` (16).
- **Limits are fixed at creation:** `session_limits` and the record limits are part of `SP`'s and each `U`'s initial
  state; no Worker's configuration changes what an input means.
- **Lifetime and clean-up.** Nothing in flight, pending or owed is dropped.
  - `SP`: an `asking` record stays until decided; a `denied` or `failed` record (nothing left to give back, not `held`)
    stays among the newest `keep_finished` (256); a `held` record until it leaves `held`, at most `keep_held`; a
    `created` record among its principal's newest `keep_created` (64) and the newest `keep_created_total` (1,024) of all
    principals. The whole of `sessions` is bounded by `keep_finished + keep_created_total + max_open + keep_held`.
  - `U`: an entry until released; a settled prompt while a response names it and among the last 64; an unsettled
    effect until settled; a closed conversation once its target and Interaction are gone and nothing names it; a
    revoked delegation at once.
- **Idle:** neither holds a Worker while nothing arrives.
- **Trust boundaries.** What a reader sees of `U`'s published data is filtered by the gateway, outside the model. A
  target trusts `U`'s `overrides` check; `U` trusts nothing a target says about itself.

## 10. Examples

A system whose sessions run a summarizer of its own (`app.summarize`), with no Agent anywhere:

```yaml
sessions:
  type: std.sessions
  init:
    grants: {model: "$grant:model", workspace: "$grant:workspace"}
    services:
      - {name: model, kind: shared, grant: model}
      - {name: workspace, kind: scoped, grant: workspace, call: {op: narrow, prefix: "/users/{principal}", mode: r}}
    descriptions: {model: {kind: model}, workspace: {kind: workspace}}
    target: {type: app.summarize, init: {}, session_fields: [once], interaction: null}
```

`app.summarize` takes `task {text}`, looks `model` up through `env`, reads files through `tools.workspace`, answers
`ok {summary}`, and ends; it answers `close` with `ok {}` and everything optional with `refused(unknown_op)`. A
client:

```python
c = SessionClient(transport)
c.post("t1", {"op": "task", "text": "summarize /users/ann/report.md"})
while (st := c.status("t1"))["status"] != "done": time.sleep(0.2)
print(st["result"])          # {"ok": {"summary": ...}}
c.release("t1")
```

---

# Part II-A: reference implementation of the Session Provider

`SessionProvider` (`provider.py`) over the keyed bookkeeping of `keyed.py`; the rows below are `SP`'s own.

## A.1 What it provides

Session creation for authenticated users: one admission decision, the ends each allowed service gives, then `R` and
`U` in one commit; a bounded, published record of every session asked for. Used by the gateway (inputs) and the
operator (`acknowledge`). Required of others, by Part I only: a scoped service answers its configured `call` with
`ok {ep}`; a provider answers `prov` with `ok {ep: g}`, and the handover end takes the configured `bind` and `end`
calls; the Registry and `U` are spawned with their initial states; `authz.verify_assertion` and `authz.allow` are the
Worker's configuration (C3.7).

## A.2 Message inventory

| In / out | Message | End | Keyed | Answer forms |
|---|---|---|---|---|
| in | `createSession`, `acknowledge`; anything else | ingress `sessions` | — (external input) | the published record; otherwise `refused` + 1 |
| in | `reply` to `END` (a service's end), `BIND_END` (the end to bind) | a grant end | yes (ours) | `ok {ep}`, a refusal, `uncertain` |
| in | `reply` to `BIND`, `RETURN` (a failed session's end call) | a handover end | yes (ours) | `ok`, a refusal, `uncertain` |
| in | `reply` for a session already failed; to no call | any | — | digested / counted |
| in | `call` (any op), too large or without room | any | — | `unknown_op`, `too_large`; deferred while no room |
| in | any other well-formed message, or bytes that are no message | any | — | counted |
| out | `call` (`END`, `BIND_END`) | `grants[...]` | yes | — |
| out | `call {op: bind.op or "bind", <field>: ref}` with the bind end transferred (`BIND`); `call <svc.end>` (`RETURN`) | a handover end | yes | — |
| out | spawns of `session` children, `R`, `U`; transfers of `R`'s entries, of `R`, scoped ends, children, closers, `admin_to`, and `U`'s spawn end, to `U` | new channels | — | — |
| out | an obtained end given back over itself (failed session) | that end | — | — |
| out | `reply refused(...)`, `release {below}` | any | keyed | — |

## A.3 Handlers

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| SH1 [now] | input `createSession` | JSON; assertion verifies for `sessions` and names `session`; pattern; not in `sessions`; `exp > retired_exp`; `open_count < max_open`; when `owes_end`, `held_count + held_reserved < keep_held` | `next_n += 1`; principal malformed or not allowed → `denied` record; else `asking` record (`allowed`, `n`, `alias`, `exp`), `making[sid]`, `open_count += 1`, `held_reserved += owes_end`; failing a check → `refused += 1` | `take_input` |
| SH2 [now] | input `acknowledge` | assertion verifies; `Allow(u, sessions:acknowledge)`; the record `held`, `sid ∉ making` | `held = false`, `acknowledged_by`, `held_count -= 1`; else `refused += 1` | `take_input`, `acknowledge` |
| SH3 [now] | `reply` `END` / `BIND_END`, `ok` with an owned end, session `asking` | keyed match | end into `making[sid].ends` / `to_bind` | `answered` |
| SH4 [now] | `reply` `BIND` `ok`, session `asking` | keyed match | `bound += name` | `answered` |
| SH5 [now] | `reply` not `ok`, or `ok` without an owned end, session `asking` | keyed match | `failed`, `left`, `why`; every end into `returning` (a provisioned handover end with its `end` call); a refused `BIND`'s end back to its sender; an end call owed → `held = true`, `held_count += 1`, the reserved place used | `answered`, `fail`, `to_return`, `bind_end_back` |
| SH6 [now] | `reply` for a session already `failed` | keyed match | an owned end into `returning` (with its end call if provisioned; `held` if owed); a refused `BIND`'s end back | `answered`, `to_return`, `bind_end_back` |
| SH7 [now] | `reply` `RETURN` | keyed match | `cleanup[name] = out` (bounded); the `Return` marked answered (not `ok`: stays `held`) | `answered` |
| SH8 [now] | `reply` to no call | — | `strays += 1` | `keyed.on_reply` |
| SH9 [now] | `call` (any op) | too large → `too_large`; else `unknown_op`; no room → defer until answers are sent | `answers += …` | `keyed.on_call` |
| SH10 [now] | any other well-formed message; bytes | — | `strays += 1` | `keyed.on_other` |

## A.4 Private state

`SessionsState`, **format 6** (unchanged).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `step` | `SELECT \| ASK \| BIND \| CREATE \| RETURN \| RETIRE` | the control state | — |
| `grants`, `services`, `descriptions`, `target`, `limits` | creation | the configuration | `services_error`, `target_error`, `limits_error` are None ([change 1] stricter) |
| `sessions` | sid → `Session{status, principal, allowed, n, exp, alias?, left?, why?, cleanup, held, acknowledged_by?}` | the published records | `principal`, `allowed`, `n` never change; `status` only from `asking`; `held ⇒ failed`; an `asking`, `held` or still-returning record never leaves |
| `making` | sid → `Making{ends, to_bind, bound, returning, reserved}` | what a session in progress, or a failed one still returning, holds | sid in `sessions`; every end owned |
| `refused` | int | inputs not taken | only grows |
| `held_count`, `open_count`, `held_reserved` | int | published counts | equal to the counts of `sessions` / `making`; `held_count + held_reserved ≤ keep_held` |
| `next_n`, `retired_exp` | int | the next session number; the latest assertion expiry among records that left | only grow |
| `next_key`, `calls`, `links`, `answers`, `strays` | as `keyed.py` | our calls (`about = "<sid> <name>"`) | — |

`Return{name, end, call?, sent, answered}`: an end a failed session obtained, its end call first.

## A.5 State functions

Every state begins with K (`tend`: owed answers, `release`, returned channels closed; it starts no request) and ends
by entering `SELECT`. The pure `*_due` functions say what each state has to do; `SELECT` reads the same ones.

| State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery (Worker lost) | Code function |
|---|---|---|---|---|---|---|---|
| `SELECT` [now] | selector: enter the state that has work | — | none (K only) | K's | `ASK`, `BIND`, `CREATE`, `RETURN`, `RETIRE`; rests with none (takes inputs, so no empty commit) | K redone | `select` |
| `ASK` [now] | ask, for every session in progress at once, for each end it lacks | `asks_due` | `END`, `BIND_END` calls, together | one per session (calls with their records) | `SELECT` | before a session's commit: not sent; asked again once | `ask`, `asks_due` |
| `BIND` [now] | bind each provisioned handover end to the end it needs | `binds_due` (both answers recorded, in a later activation than their asks) | `BIND` with the bind end transferred | one | `SELECT` | before: nothing sent, the end still in `to_bind`; after: each `BIND` out once | `bind`, `binds_due` |
| `CREATE` [now] | make each session whose ends have all come | `creations_due` | spawns of `session` children, `R`, `U`; transfers | one per session | `SELECT` | before a session's commit: nothing spawned; after: `R`, `U` exist, `created`, `making` gone | `create`, `creations_due` |
| `RETURN` [now] | a failed session's clean-up: end calls, then ends given back | `returns_due` | `RETURN` calls; ends given back | one per session | `SELECT` | each `RETURN` sent once (`sent` in its commit); each given-back end gone from `returning` in its commit | `give_back_failed`, `returns_due` |
| `RETIRE` [now] | keep the record policy | `retirements_due` | none | one | `SELECT` | retired again, the same records | `retire`, `retirements_due` |

**`CREATE`.** For each allowed service: `scoped` → to `U`; `provisioned` with `lend` → to `U` (with a closer on the
same end if it has `end`); `provisioned` → an `R` entry (and a duplicate for `U`'s closer if it has `end`); `session` →
spawned with `parent = U`, an `R` entry to it; `shared` → a duplicate of the grant into `R`. Then `R` (table,
`admins = [me]`), then `U` with the scoped ends, children, closers, `admin_to`, and `next_key` (keys on a lent end start above every key `SP` used). `SP`
keeps none of the session's ends.

## A.6 Ends

- **Obtained:** `grants` (creation); each service's end and bind end (answers); `session` children's spawn ends.
- **Passed:** to `R` (entries), to `U` (scoped, lent and closer ends, children, `admin_to`, `R`'s admin
  end, `U`'s own spawn end over itself), to a handover end (the bind end).
- **Given back:** every end a failed session obtained, after its end call (`RETURN`).
- **Narrowed:** never by `SP`; a scoped service narrows its own end.

## A.7 Lifecycle, timed behaviour, late answers

No ending, no timed duty (Part I §8). Late answers: SH6 (an end for a failed session goes back; its end call is still
sent if it is a provisioned handover end); a `RETURN` answer never clears `held` unless every end call was `ok`.

## A.8 Replaceability

An independent `std.sessions` needs Part I §4.1, §5, §7 (ids, aliases, races), §8 (creation and failure), §9 (record
lifetime). The published record is what the gateway reads; how it orders its asks, binds and creations is its own.

---

# Part II-B: reference implementation of the User Session

`UserSession` (`user.py`, state in `state.py`, lanes in `lanes.py`) over `keyed.py`; the rows below are `U`'s own.

## B.1 What it provides

A user's numbered requests carried to the session's targets, Workspace, Interaction and resolvers, each answered once
in published data; the conversations' lifetime; the session's end. Usable with any target meeting §4.4, with or
without a Registry, an Agent or `SP` (a definition may create `U` directly). Required of others, by Part I only:
targets (`session-target/v1`); the Registry (`member`, `leave`, `Stop`); the Workspace (`derive`, `read`, the `file`
actions); other scoped services (`derive` or the configured `lend` call); the Interaction (`Prompt`, `Respond`,
`Resolved`, `NotAdmitted`; `Stop` on its parent end); a Tool through a resolver (`check_effect`, `record_resolution`);
provisioned services (their `end` call); session children (`Stop`); the managing party (`managed`).

## B.2 Message inventory

| In / out | Message | End | Keyed | Answer forms |
|---|---|---|---|---|
| in | `reserve`, `lane_close`, `release` | ingress | — | lane state; else `refused` + 1 |
| in | a numbered request (§4.3 ops; any other op) | ingress | — | the entry |
| in | `Prompt`; `Resolved`, `NotAdmitted` | a new ι; ι | no | — |
| in | our own `Respond` returned unread | ι (both ends ours) | no | — |
| in | `reply` to `DERIVE`, `SETTINGS`, `TASK`, `CONVERSATION`, `FILE`, `CLOSE`, `CLOSER`, `CHECK`, `RECORD`, `UNTOLD` | scoped / Workspace / spawn / closer / resolver end | yes (ours) | per §4.3, §4.4 |
| in | our own call returned unread | a channel both of whose ends are ours | — | settled `refused(returned)` |
| in | `admin_end {end}`, `ended {…}` | a spawn channel | no | — |
| in | `call` (any op); other well-formed messages; bytes | any | — | `unknown_op`, `too_large`; counted |
| out | `member`; `leave`, `Stop` | `r` | no | — |
| out | `call derive` / `lend`; `call read` (settings); `call <file action>` with `origin` | scoped ends, Workspace end | yes | — |
| out | target and Interaction spawns with `env`, `tools`; `call task / message / steer / configure / inspect / stop / close / refresh / resolve / unresolved`; `Stop` | spawn channels | yes / no | — |
| out | `Respond`; ι closed or given back | ι | no | — |
| out | `call check_effect`, `call record_resolution` | a resolver | yes | — |
| out | `call <configured end>` | a closer end | yes | — |
| out | `Stop` | `children[n]`, `conversations[C].ui` | no | — |
| out | `managed {…}` with an `admin` end transferred; a stray `admin` end given back | `admin_to`; the spawn channel | no | — |
| out | `release`, `reply refused(...)`; every end over itself at the end | any | keyed | — |

## B.3 Handlers

No handler sends, transfers, closes, spawns or enters a control state; the first `end` sets `phase = ending`, which
`SELECT` reads.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| UH1 [now] | any input | JSON, text `op`; assertion and `Allow`; principal or delegation (`admitted`) | failing → `refused += 1` | `take_input`, `admitted` |
| UH2 [now] | `reserve`, `lane_close`, `release` | lane rules, committed `limits`; `release`: covered entries settled (`settled_for_release`), no call names them | the lane changed; entries under `below` removed; failing → `refused += 1` | `lane_operation`, `lanes.reserve`, `lanes.lane_close`, `lanes.release` |
| UH3 [now] | a numbered request outside its lane, bad `key` | `lanes.placed` | `refused += 1` | `take_request` |
| UH4 [now] | the same `seq` again | digest equal / different | none / `conflicts += seq` | `take_request` |
| UH5 [now] | a request after `end` (not `respond`, not a later `end` with work, §8) | `phase` | `refused += 1` | `take_request` |
| UH6 [now] | a request without room | `lanes.room` (not the first `end`) | `refused += 1`, lane bit | `take_request` |
| UH7 [now] | a request too large / unrepresentable | `most(op)` | entry `done`, own `too_large` / `bad_request` | `take_request`, `say` |
| UH8 [now] | `task`, `open` | effects < 256; `task` text or input | entry `accepted` (text, input) | `take` |
| UH9 [now] | `message`, `steer`, `configure`, `inspect`, `stop`, `close`, `refresh`, `resolve` | conversation known and open; `configure` fields in `overrides`; `resolve` form and effect | entry `accepted` with its conversation (or, for an effect whose target ended, for `SETTLE`); or own `unknown_conversation` / `already_stopped` / `closed` / `not_settable` / `unknown_effect` / `bad_request` | `take`, `take_relayed` |
| UH10 [now] | `file` | principal; `file_request` | entry with `file`; else own `not_permitted` / `bad_request` | `take`, `file_request` |
| UH11 [now] | `respond` | prompt known; `allowed`; `responders` | entry with `prompt`, `answer`; or own `unknown_prompt` / `not_permitted` / `not_responder` | `take_response` |
| UH12 [now] | `delegate`, `revoke` | principal; `Allow(delegate-to:to)`; scope ⊆ `DELEGABLE`; at most 32 | delegation added (own `ok`), or a revocation mark applied by `INTAKE` (own `ok {revoked}`) | `delegate`, `revoke` |
| UH13 [now] | `end` (first) | principal, `phase = open` | entry `accepted`; `phase = ending` | `take_request` |
| UH14 [now] | `end` (later, in `ending`) | no `end` accepted; refused closers, `stopping` conversations, or an outcome to report | entry; refused closers back to `held`; `stopping` ones `left = true` | `take_request`, `reportable` |
| UH15 [now] | unknown op | — | entry `done`, own `unknown_op` | `take` |
| UH16 [now] | `Prompt` | not a second prompt on ι; room beyond headroom (only in `open`, `ending`, `leaving`) | `prompts += Prompt(…, allowed from the view's delegations, choices)`; in `stopping`/`ended` recorded `withdrawn`; no room → **defer** until an answer arrives or entries are released; second prompt → `strays` | `on_prompt` |
| UH17 [now] | `Resolved` | names ι and its prompt | prompt `resolved`; the named dispatched response `done ok {answer, by}` | `on_resolved`, `named`, `responded` |
| UH18 [now] | `NotAdmitted` | as above | the named response `done refused(why)`; `prompt.sent = None` | `on_not_admitted` |
| UH19 [now] | our own `Respond` returned | — | none (consumed, so `WITHDRAW` can withdraw the prompt) | `on_respond` |
| UH20 [now] | `reply DERIVE` / `SETTINGS` | keyed match | `r.ends[n]`; `needs[derive:n]` / `needs[settings]` → `ready` or `failed`; settings via `user_settings` | `answered` |
| UH21 [now] | `reply TASK`, `CONVERSATION`, `FILE` | keyed match | entry `done` (or own `ok {result_too_large}`); `close` / `task` → conversation `closed`; `resolve ok` → effect removed; effects and resolvers noted; returned unread → own `closed` | `answered`, `request_answered`, `note_effects` |
| UH22 [now] | `reply CLOSE` | keyed match | conversation `closed`; `close_out` (bounded) and effects noted, unless it came back unread | `answered`, `note_effects` |
| UH23 [now] | `reply CLOSER` | keyed match | `st` settled / uncertain / refused, `out`, `retry` | `answered` |
| UH24 [now] | `reply CHECK` | keyed match | own `ok {resolution}` (the decision) or the refusal; `already_resolved` removes the effect | `answered`, `checked` |
| UH25 [now] | `reply RECORD` | keyed match | effect removed, or `unrecorded` | `answered`, `recorded` |
| UH26 [now] | `reply UNTOLD` | keyed match | effects noted | `answered`, `note_effects` |
| UH27 [now] | `admin_end {end}` | end owned; `admin_asked` and `admin_to` held | `handovers += (end, C, managed)`; else `(end, C, stray)`, `strays += 1` | `on_admin_end` |
| UH28 [now] | `ended {…}` | `C` known | effects and resolvers noted; `leftovers[C]` (bounded) | `on_ended`, `note_effects` |
| UH29 [now] | `reply` to no call; `call`; other well-formed messages; bytes | — | `strays += 1`; `answers += unknown_op / too_large` (defer while full) | `keyed.on_reply`, `keyed.on_call`, `keyed.on_other` |

## B.4 Private state

`SessionState`, **format 9** [change 3, 5] (8 at `d0172a4`: `Step.RECORD`, `INTAKE`, `WITHDRAW`,
`DROP_LANES` added; a format-8 state is
refused, not converted).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `step` | `INTAKE \| WITHDRAW \| DROP_LANES \| JOIN \| SELECT \| HAND_OVER \| RESPOND \| DROP_PROMPTS \| RETIRE \| FILES \| ASK_ENDS \| SPAWN \| RELAY \| SETTLE \| RECORD \| ASK_UNTOLD \| CLOSE_CONVERSATIONS \| STOP_TARGETS \| CLOSE_SERVICES \| ANSWER_END \| LEAVE_TARGETS \| LEAVE \| STOP_CHILDREN \| GIVE_BACK \| ENDED` | the control state | a call is started only by the state that owns it (`STARTS_CALLS`) |
| `phase` | `open → ending → leaving → stopping → ended` | how far the session has gone | never back |
| `principal`, `session`, `alias`, `limits` | creation | whose session, its id and alias, `session_limits` | fixed |
| `r` | Endpoint \| None | `U`'s admin end of `R` | None once `R` gave it back, or none configured |
| `scoped`, `lend`, `descs` | creation | scoped ends; the `lend` call per scoped end where it is not `derive`; their descriptions | scoped ends never duplicated |
| `children`, `closers` | creation | session executors (parent `U`); provisioned end calls `Closer{end, call, st, out, retry}` | — |
| `target`, `admin_to` | creation | target type and init; the managing party's end | only `managed` sent on `admin_to` |
| `delegations`, `lanes`, `next_seq`, `requests`, `conflicts`, `refused`, `fresh` | | the ingress record (R0–R10) | `fresh` names only the last intake's inputs; no state but `INTAKE` runs while it is not empty |
| `prompts`, `settled` | | mirrored questions | `pending → resolved \| withdrawn` |
| `conversations` | C → `Conversation{end, status, once, stopping, left, close_out, ui, ui_stopped, admin_asked}` | conversations; `end` is read by effects attribution (§6) | `stopping ⇒ closed ∧ end ≠ None`; `left ⇒ stopping` |
| `spawned`, `handovers`, `leftovers` | | targets not yet ended; received `admin` ends; what stopped targets reported | — |
| `effects`, `untold` | | unsettled effects (`Unresolved{call_id, conversation, tool, req, end, asked, decision, unrecorded}`); targets with more to name | ≤ 256 effects |
| keyed bookkeeping | | | |

`Request`: `op, by, digest, seq, lane` (fixed); `status` (forward only); `out` (fixed once done); `key`, `own`; what
it asks (`text`, `input`, `file`, `resolve`, `prompt`, `answer`, replaced by digests once dispatched); `conversation`;
`ends`; `settings`; `needs: {name: wanted | asked | ready | failed}` (a start's pending record); `names` (an `end`'s
`stopping` conversations).

## B.5 State functions

**K** is `upkeep`, at the top of every state, `SELECT` included, and does only README §8a's five things: owed answers
and `release` (`tend`), and channels whose other end came back closed with the one field naming them (`closed`);
strays are counted by the handlers. It makes no commit [change 5]. Applying revocations, withdrawing prompts and
dropping finished lanes are states of their own (`INTAKE`, `WITHDRAW`, `DROP_LANES`, below). `SELECT` enters the first
state `next_step` names, `INTAKE` first; every other state does its one step and enters `SELECT` (`GIVE_BACK` enters
`ENDED`).

| State | One responsibility | Entry condition (`next_step`) | Outside calls | Commits | Next | Recovery (Worker lost) | Code function |
|---|---|---|---|---|---|---|---|
| `INTAKE` [change 5] | apply the revocations the last intake recorded, then clear `fresh` | `fresh` not empty | none | one | `SELECT` | applied again from the same `fresh` marks (idempotent) | `take_intake` (new), `revoked` |
| `WITHDRAW` [change 5] | withdraw each pending prompt whose asker gave ι back: its dispatched responses observe `withdrawn` | `withdrawals_due` (a pending prompt with ι whole) | none (the responses' answers, sent by K) | one | `SELECT` | done again from the same state | `withdraw_prompts` (new), `settle_prompt` |
| `DROP_LANES` [change 5] | drop each lane finished by an earlier commit | `lanes_due` (a finished lane) | none | two: `over` marked (the acknowledgement), then the lane removed | `SELECT` | lost between: `over` lanes removed at the next entry | `drop_lanes`, `lanes_due` (new) |
| `JOIN` [now] | join `R` (SEL5.4) | creation | `member` on `r` | one | `SELECT` | before: sent again once | `join` |
| `SELECT` [now] | selector | — | none (K only) | K's | as chosen; rests with none | K redone | `select`, `next_step` |
| `HAND_OVER` [now] | pass each received `admin` end on, or back | `handovers` | `managed` with the end; strays back | one | `SELECT` | before: still owned and recorded; passed once | `hand_over` |
| `RESPOND` [now] | dispatch the first accepted response of each pending prompt | `responses_due` | `Respond` on ι | one per prompt | `SELECT` | before a prompt's commit: sent again once | `respond`, `responses_due` |
| `DROP_PROMPTS` [now] | retire settled prompts beyond the kept ones | `prompts_due` | ι closed or given back | one | `SELECT` | done again | `drop_prompts`, `prompts_due` |
| `RETIRE` [now] | stop a conversation's Interaction once its target is gone; remove the conversation once both are gone and nothing names it | `retirements_due` (`phase` open/ending) | `Stop` on `ui` | one | `SELECT` | `ui_stopped` in the commit that sends: once | `retire`, `retirements_due` |
| `FILES` [now] | carry out `file` requests through the Workspace end | `files_due` | `FILE` calls | one per request | `SELECT` | before a request's commit: sent again once | `ask_files`, `files_due` |
| `ASK_ENDS` [now] | obtain what a new target needs: its ends and the settings file | `asks_due` | `DERIVE` (or `lend`), `SETTINGS`, together | paced, each with its `asked` records | `SELECT` | before a commit: those needs still `wanted`; asked again once | `ask_ends`, `asks_due` |
| `SPAWN` [change 2] | start the conversation: its Interaction, its target, and a task's `task` call | `spawns_due` | spawns; `env`, `tools` transferred; `TASK` call | one per entry | `SELECT` | before an entry's commit: nothing spawned; after: never spawned twice | `spawn`, `spawns_due`, `takes` |
| `RELAY` [now] | relay requests to a conversation's target | `relays_due` | `CONVERSATION` calls | one per entry | `SELECT` | before an entry's commit: sent again once | `relay`, `relays_due` |
| `SETTLE` [change 3] | ask the Tool whether an effect whose target ended may be settled as the user says | an accepted `resolve` of an effect `U` owns, not asked | `check_effect` (`CHECK`) per effect | one per send | `SELECT` | before a commit: sent again once | `settle`, `settles_due` |
| `RECORD` [change 3] | tell the Tool each decision committed and not recorded | `records_due` | `record_resolution` (`RECORD`) per effect | one per send | `SELECT` | before a commit: sent again once (the Tool takes a repeat) | `record_resolutions` (new), `records_due` |
| `ASK_UNTOLD` [now] | ask an ended target for effects not named yet | `untold`, with room | `UNTOLD` | one per ask | `SELECT` | still in `untold`; asked again once | `ask_untold`, `untold_room` |
| `CLOSE_CONVERSATIONS` [now] | ask every open conversation's target to close | `phase = ending`, an open conversation | `CLOSE` calls, together | paced, with `closing` records | `SELECT` | each `close` recorded in its commit: once | `close_conversations` |
| `STOP_TARGETS` [now] | ask a target that answered `close` and holds its ends to end | `stops_due` | `Stop` on the spawn channel | one | `SELECT` | `stopping` in the commit that sends: once | `stop_targets`, `stops_due` |
| `CLOSE_SERVICES` [now] | send each provisioned service its end call | `end` accepted, nothing `running`, a closer `held` | `CLOSER` calls | paced, `st = sent` recorded | `SELECT` | once each | `close_services` |
| `ANSWER_END` [now] | answer `end` | `end` accepted, nothing `running`, every closer settled | none (the entry's answer) | one | `SELECT` | decided again from the same state | `answer_end` |
| `LEAVE_TARGETS` [now] | give our spawn end back over a target a later `end` left | `leavings_due` | `transfer(e, e)` | one | `SELECT` | given back in the commit that sets `end = None`: never twice | `leave_targets`, `leavings_due` |
| `LEAVE` [now] | leave `R` and stop it | `phase = ending`, nothing left (no request, target, untold, handover; `quiet`; conversations closed with `ui = None`) | `leave`, `Stop` on `r` | one (`phase = leaving`) | `SELECT` | `phase` says it was sent | `leave` |
| `STOP_CHILDREN` [now] | stop the session's children | `phase = leaving`, `r` given back | `Stop` per child | one (`phase = stopping`) | `SELECT` | once | `stop_children` |
| `GIVE_BACK` [now] | withdraw what nobody can answer and give every end back | `phase = stopping`, no child, no response dispatched, `quiet` | every end over itself | one (`phase = ended`) | `ENDED` | again before; after, every end given back | `give_back_all` |
| `ENDED` [now] | terminate | no end in view | a late ι given back | the terminating commit | — | again | `ended` |

**`SPAWN`.** Per entry with every need answered: the probe initialization of the target (with `admin: "separate"`
when configured) and **[change 2]** of the Interaction (its `parent`) are checked against their
descriptors (`takes`); a refusal gives the derived ends back and answers own `bad_target`. Otherwise one commit spawns
the Interaction, then the target with `env` (a duplicate of `r`), `tools` (the ready ends, the Interaction's ask end), transfers them, records the conversation (named by the spawn channel), and
answers `open` (`ok {conversation}`) or sends `task`.

**Ordering in `end`.** In `ending`, `SELECT` still serves the open-phase states first (`RETIRE`, `FILES`, `ASK_ENDS`,
`SPAWN`, `RELAY`, `SETTLE`, `RECORD`, `ASK_UNTOLD`), so work accepted before `end` is carried out (§7); then
`CLOSE_CONVERSATIONS`, which runs again for a conversation spawned meanwhile; then the rest in table order.

## B.6 Ends

- **Obtained:** creation (`r`, scoped and lent ends, children, closers, `admin_to`); derived ends (answers);
  resolver ends (with a target's answer or `ended`); a target's `admin` end; ι with a `Prompt`; spawn ends of targets
  and Interactions.
- **Passed:** to a target, a duplicate of `r` (`env`), its derived ends, a duplicate of the Interaction's end (`tools`); an `admin` end to `admin_to`.
- **Given back:** derived ends of a refused spawn; a stray `admin` end; our spawn end over a left target; ι of dropped
  or late prompts; every end at `GIVE_BACK`.
- **Narrowed:** never by `U`; each service makes its own narrower end (`derive`, `lend`).

## B.7 Lifecycle, timed behaviour, late answers

Part I §8. `U` has no timed duty: no state rests with a hint, and `U` spawns no Wait. Late answers: UH21 (a returned call → own `closed`; a too-large answer →
`ok {result_too_large}` with its effects), UH22 (a `close` returned unread confirms the conversation), UH28 (`ended`
after `end` was answered, published per A8), UH24–UH25 (a check or record answered after the effect's resolver went:
the effect already left by K3).

## B.8 Replaceability

An independent `std.session` needs Part I only: the ingress record and lanes (§4.2, §7), the operations and own answers
(§4.3), the target contract (§4.4), the ending (§8), and the two published names effects attribution reads (§6). A
target needs only §4.4.

---

# Part III: changes from `d0172a4`

1. **A session's Providers are under the managed tree.** `services_error` refuses a `session` service whose type is
   `std.provider` (`PROVIDERS`, the package set's Provider types), naming `session_provider_type`;
   `definitions/standard-agent-system.yaml` adds two managed Providers, `session_sandboxes` and `session_agents`
   (Root entries moved into `SP` as its grants `sandboxes`, `agents`), whose one policy, for `std.provider`, is
   `{parent: {$ref: handover}, policies: {$template: …}}`, and makes `sandbox` and `agents` `provisioned` services whose
   `call` is `prov {type: std.provider}` of them, with no `end` call (giving `g` back ends them). Blocked until
   `provider.md` change 5: before it, the managed Provider filled the nested templates' `self` and `handover` with its
   own ends (and kept the spawn end for `self`), so a session's Provider would have made Sandboxes holding ends of the
   managed one. Safe under it: the template reaches the session's Provider unresolved and is filled only there; the
   managed Provider passes no grant down; the session's Provider is a member (`session_members` counts a `provisioned`
   entry's peer), so SEL19 holds for its children as before. `definitions.types` reads a `$template` policies map,
   and a definition's policies inside a `$template` are checked when loaded. Tests:
   `tests/test_session_steps.py::test_a_session_service_of_a_provider_type_is_refused`;
   `tests/test_package_lifecycle.py::test_a_withdrawal_reaches_a_sessions_agents_provider_before_the_admins_ok`.
2. **An Interaction's initialization is checked before its spawn.** `spawn` checks the Interaction's probe
   initialization against its descriptor with `takes`, as for the target, and answers `bad_target` with nothing
   spawned. No state change. Test:
   `test_an_interaction_refused_by_its_descriptor_is_bad_target_and_nothing_is_spawned`.
3. **Settling an effect and recording the decision are two states.** At `d0172a4`, `settle` sends both
   `check_effect` and `record_resolution`. New `Step.RECORD`, state function `record_resolutions`; `settle` sends
   `check_effect` only; `STARTS_CALLS` maps `RECORD` to `For.RECORD`; `next_step` adds `RECORD` after `SETTLE`. Test:
   `tests/test_session_steps.py::test_check_and_record_of_an_effect_are_sent_by_their_own_states` (with a crash before
   and after each commit).
4. **Withdrawn at implementation (28 December).** Moving the OAuth callback out of the session gateway needs a
   replacement HTTP endpoint, and an executor runs no listener of its own; `auth.md` names none. The gateway keeps
   `gateway.oauth_callback`, an HTTP adapter that forwards `resolveAuthorization` to Auth through the protocol. Open
   for a later version: a separate OAuth callback adapter.

5. **`upkeep` does only README §8a's five things.** At `d0172a4`, `upkeep` also applies revocations and clears
   `fresh` (with a commit when large), withdraws prompts whose asker is gone (settling responses), and drops finished
   lanes (with a commit). New states: `INTAKE` (`take_intake`, uses `revoked`), `WITHDRAW` (`withdraw_prompts`,
   `withdrawals_due`), `DROP_LANES` (`drop_lanes`, `lanes_due`); `next_step` puts `INTAKE` first, then `WITHDRAW` and
   `DROP_LANES` before the other open-phase states; `upkeep` keeps `tend` and `closed` only. Lane dropping is not done
   in the handler that finishes the lane (`lane_close`, `release`) because the finished lane must survive that commit
   as the recorded acknowledgement (R5); no state ends a lane, so it is a state of its own. Tests
   (`tests/test_session_steps.py`): `test_upkeep_makes_no_commit_and_starts_nothing`;
   `test_a_revocation_applies_from_the_next_request_after_intake` (Worker lost before and after `INTAKE`'s commit);
   `test_a_prompt_whose_asker_left_is_withdrawn_by_its_own_state`; `test_a_finished_lane_is_dropped_after_its_acknowledging_commit`.

Everything else at `d0172a4` (the control states of both executors, A7, A8, C1, C2, E2, E3, `revoke`, `once`
conversations, committed limits, `Stop` to targets) stays as it is.

## Tests

- **`SP` (Part II-A):** each row of A.3; each state of A.5 with the Worker lost before and after every commit of a
  normal and a failed creation (no session made twice, no end call sent twice, every end given back); `held` records
  never above `keep_held` (`check` after every commit); 10,000 sessions keep being admitted; changes 1–2. Existing:
  `tests/test_session_steps.py`, `tests/test_session_construction.py`, `tests/test_session_bounds.py`.
- **`U` (Part II-B):** each row of B.3; each state of B.5 with the Worker lost before and after every commit of a task,
  a conversation, a resolve, a hand-over and an `end`; the races of §7 (inputs before `JOIN`, a start accepted before
  `end`, a call returned unread, a prompt in `stopping`); 1,000 conversations through one `U`; changes 2, 3, 5. Existing:
  `tests/test_session_steps.py`, `tests/test_session_lifecycle.py`, `tests/test_conversations.py`,
  `tests/test_request_identity.py`.
- **Protocol (Part I only, through the gateway):** every row of §4.3; §5's outcomes; a failed creation whose `dispose`
  answers `uncertain` is `held`; the A8 outcome readable before the session goes; change 4.
- **Isolation:** a target written only from §4.4 runs a session to its end; `U` created by a definition with no `SP`,
  no registry and no `std.agent`; a second `std.session` from Part I passes the client and gateway tests; effects
  attribution (`tests/test_effect_ledger.py`) unchanged.
