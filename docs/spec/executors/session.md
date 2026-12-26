# Session Provider (`std.sessions`) and User Session (`std.session`)

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) (the shared
contract). **[now]** is the code at `entelia-sel` `2534320` (state formats: `std.sessions` 4, `std.session` 6);
**[new]** is proposed. Code references are to `packages/session/src/entelia_session/` unless another path is given;
`keyed.py` is `std/src/entelia_std/keyed.py`. Formal reference: `entelia-formal/spec/sel.md`, "Session and the User
executor". Nothing here changes Formal or the Engine. Revised 26 and 27 December with the owner's decisions
(`open-questions.md`, top), and to the implementation standard of README §8 and §8a.

Two executors, one file, because one makes the other:

- **Session Provider** `SP` (`std.sessions`, alias `sessions`): makes sessions for authenticated users.
- **User Session** `U` (`std.session`, alias `session.<id>` [now], `session.<id>-<n>` [new]): one per session; the
  only way a user's requests enter the system, and the only place their results are read from.

A third component, the **gateway** (`gateway.py`, `client.py`), is outside the model. It turns HTTP into the two
executors' external inputs and reads their published (committed) data back. Its HTTP form is
[`../user-api.md`](../user-api.md); this file states the executors' contract under it and refers there for status
codes.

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
- **A session's Providers are made under the managed Provider tree [new].** A Provider a session needs (its `agents`
  Provider, which also makes each Agent's Sandbox) is a `provisioned` service whose `call` is `prov` of a managed
  `std.provider`. It starts with that Provider's withdrawn types, and every later withdrawal is passed down to it and
  acknowledged by it (`provider.md`, `withdraw`); a withdrawal is not complete while it has not applied it. Its handover
  end `g` is its parent end (`provider.md`, parent end): `R` holds `g` as the entry and gives it back when `U` stops `R`, and
  that ends the Provider (no `end` call is configured for it; it ends no child). `SP` refuses a
  configuration with a `session` service whose type is a Provider. **[now]** such a Provider is a `session` service,
  spawned with `parent = U`, no `admin` end and an empty withdrawn list, so it never learns of
  a withdrawal.

**User Session.**
- Takes the requests of one principal `u₀` and of the users `u₀` delegated to, each numbered, recorded once, and
  answered once in published data.
- Sends each request to its counterpart: a **target** executor for tasks and conversations, the session's Workspace
  for `file`, the Interaction service for `respond`. It answers by itself only where the request is its own matter
  (`open`, `delegate`, `revoke`, `end`, refusals).
- Keeps the duty for unknown effects that an ended target handed to it (README §5, option (a)).
- Ends the session: closes conversations, tells provisioned services, stops the session's own executors, gives every
  end back.
- Does not: interpret task text or `input`, choose models or tools, run anything outside, decide approvals (the
  Interaction service and the asker do), or keep a history (the target archives one; `U`'s entries go on release).

**The target is any executor** that takes `env` and `tools` and answers `task` (Formal: "a target type takes `env` and
`tools` and answers `task`", `programs.md` §7.2). The standard Agent is only the default. Section 4.4 is the whole
contract a target must meet; nothing else of `U` is visible to it.

## 2. Endpoint

| Executor | End | Who holds it | How obtained, passed, given back |
|---|---|---|---|
| `SP` | ingress (alias `sessions`) | the gateway, by the Engine's alias token | bound by `SP`'s Worker; carries `createSession` inputs only ([new] and the operator's `acknowledge`, §4.1) |
| `SP` | egress (same alias, read) | the gateway | `SP`'s published session records |
| `SP` | its own end to each granted service | `SP`, from its definition | never given out as such |
| `U` | ingress (alias `session.<id>`; [new] `session.<id>-<n>`) | the gateway | read from `SP`'s record of the session (`alias`) [new]; carries numbered requests and lane operations |
| `U` | egress (same alias, read) | the gateway | `U`'s published data, filtered by the gateway |
| `U` | what a target gets | the target | at its spawn: a new, non-admin end to `R` (`env`) and one `derive`d end per scoped service (`tools`) [now]; [new] the ask end of the conversation's own Interaction (`tools.interaction`). The target gives each back to the owner of its dual when it ends |

- **[now]** neither `SP` nor `U` serves a keyed operation: any `call` to either is answered `refused(unknown_op)`. Executors that `U` made reach it only through the replies and notices of the protocols
  it started (task calls, prompts, [new] `admin_end`, `ended`).
- **Lending [now]:** for a `shared` service the session's `R` gets a duplicate of `SP`'s end;
  every holder of a shared service's end has the same rights, as that service states. For `scoped`, the service
  itself makes the end for the principal (`narrow`, `session`), so its authority is in the service's state. For `provisioned`, the end is a new executor's handover end. For
  `session`, `SP` spawns the executor with `U` as parent.
- `SP` never passes a scoped end to `R`: scoped ends go to `U` only. `U` never passes a plain
  duplicate of a scoped end: for each target it asks the service to `derive` a new one [now].
- **Answers carry no ends to clients:** `U`'s results are published data only. Resolver ends from a target stay with
  `U` and are hidden from the client view.
- **Giving back [now]:** `U` gives back derived ends of a target it did not make. [new] `SP` gives
  back every end it obtained for a session whose creation failed (§8).

## 3. Authority

- **`createSession`:** the signed assertion in the input verifies for the audience `sessions` and names the same
  session, and `Allow(u, createSession)` holds; holding the alias grants nothing. Which
  services the session gets: those with `Allow(u, use:<name>)`, decided once at admission.
- **A request to `U`:** the assertion verifies to `u` for the session's alias, `Allow(u, session:<op>)` holds, and
  `u = u₀` or a recorded delegation of `u` covers `op`. `file`, `delegate`, [new] `revoke`, and
  beginning `end` are the principal's only.
- **Delegation [now]:** `delegate {to, scope}` from `u₀` only, `scope ⊆ DELEGABLE`. It
  authorizes from the next request on (a delegation recorded with an input does not authorize the inputs taken with it).
  **[new]** `DELEGABLE` gains `steer`, `configure` and `inspect`.
- **Revocation [new, required before production]:** `revoke {to, scope?}` from `u₀` only removes the named operations
  (all, without `scope`) from `to`'s delegations, with the same timing as `delegate`. Requests already accepted from
  `to` go on and are answered; their entries stay readable by `u₀`. [now] there is none.
- **A response to a prompt:** the responder is the principal or holds a `respond` delegation at the time the prompt
  arrived, and passes the question's own `responders` (which the Interaction service checks again).
- **User session rights and system administration are never mixed [new, C2]:** `U`'s end to a target never carries
  the right to change its system instructions; `U` never calls `instruct` and has no user operation that reaches it
  (§4.4, "Administration").
- **Trust:** the assertion key and `Allow` policy are the Worker's configuration, trusted (Formal C3.7).

## 4. Operations

### 4.1 Session Provider: `createSession`

External input on `sessions` (gateway: `POST /v1/sessions`):

```
createSession { op: "createSession", session: str /^[a-z0-9]{8,32}$/, assertion: str }
```

- **Answer:** none on a channel. The outcome is the session's published record `{status, principal, allowed, alias?,
  left?, why?, cleanup?, held?}`, read by the gateway (`GET /v1/sessions`).

**[new, decision A7 of 28 December]** External input on `sessions`, from the operator:

```
acknowledge { op: "acknowledge", session: str, assertion: str }
```

- **Authority:** the assertion verifies for the audience `sessions` and `Allow(u, sessions:acknowledge)` holds (an
  operator's right, never a user's).
- **Meaning:** the operator takes over what a failed creation left unconfirmed (`held`, §8): the record's `held`
  becomes `false` and it names `acknowledged_by: u`. Taken only for a `failed` record that is `held` and has no end
  call still out; anything else is counted as refused. The gateway route is `user-api.md`'s to add (not this file).

**Configuration (set at creation only, [now]):** `grants`, `services`, `descriptions`, `target`; **[new]** `limits` (`session_limits` for every `U` it makes, and its own record limits, §9),
fixed at creation and copied into each `U` at its creation, so no Worker's configuration changes what an input
means. A configuration that fails the service check (each service well formed, each grant present) is not a valid initial
state. Each service is one of:

| `kind` | Fields | What the session gets |
|---|---|---|
| `shared` | `name, grant` | an `R` entry: a new end to the grant's service |
| `scoped` | `name, grant, call` | the end the service answers to `call` (`{principal}` filled in), held by `U` |
| `provisioned` | `name, grant, call, bind?, end?` | an `R` entry: the handover end the provider answers. `bind {grant, call, field, op?}`: a second end obtained and sent through the handover end. `end`: the call sent through the handover end when the session ends, or [new] when its creation fails |
| `session` | `name, type, init?` | a new executor of `type` with `parent = U`, made with the session; an `R` entry to it |

`target` is `{type, init?, session_fields?, overrides?, admin?}` (§4.4). `{principal}` is filled in everywhere in
it. **[new]** `admin: <grant name>` names the managing party that receives each target's separate `admin` end
(§4.4, "Administration"); `U` gets its own end to that grant at creation, like a closer's end.

### 4.2 User Session: what a request is

- **Request [now]:** an external input `{op, lane, seq, key?, …}` plus the gateway's `assertion` (never published). `seq` is a number in a lane the requester reserved; `(lane, seq)` names the request. `key` is the
  client's own label, compared by nothing.
- **Entry [now]:** one per `seq`, published with `op`, `by` (the admitted user), `digest`, `status`, `out`, `own`.
  `status` goes `accepted → making → dispatched → done` and never back.
  `making` is used only by `task` and `open`.
- **Answer [now]:** `out` in the entry once `done`: exactly one of `ok`, `refused`, `uncertain`. `own: true` means `U`
  answered by itself and nothing was dispatched. Without `own`, `out` is the counterpart's reply,
  unchanged (except that the gateway hides `resolvers`).
- **Lanes [now]:** `reserve {lane, at, kind}`, `lane_close {lane}`, `release {lane, below}`; work and control lanes. Control: `respond`, `stop`, `close`, `end`, `resolve`. **[new]** control also
  takes `steer` and `inspect`, so neither waits for room among work.
- **Not taken at all** (only the published `refused` count changes; the lane may show `refused: quota`): an input that
  fails authorization, is outside the requester's open lane, or has no room.

### 4.3 User Session: operations

`C` stands for `conversation: str`, the id `U` gave (`open`'s answer, or a task's `conversation` field). Every
operation may also be answered, as `U`'s own: `too_large` or `bad_request` (nothing of it kept),
`unresolved_effects` (for `task`, `open`, `message`: `U` holds 256 unsettled effects), and
**[now]** `result_too_large` after a dispatch (§5).

| `op` | Request | Dispatched to | Result | `U`'s own answers |
|---|---|---|---|---|
| `task` | `{text?: str, input?: object}`, at least one | a new target, as `task` | the target's reply | `bad_request`, `bad_target` |
| `open` | `{}` | (a new target, no call) | — | `ok {conversation: C}`, `bad_target` |
| `message` | `{C, text?, input?}`, at least one | the conversation's target | its reply | `unknown_conversation`, `closed`, `bad_request` |
| `stop` | `{C}` | the target | its reply | `unknown_conversation`, `already_stopped`, `closed` |
| `close` | `{C}` | the target | its reply; the conversation is then `closed` | `unknown_conversation`, `closed` |
| `refresh` | `{C}` | the target | its reply | `unknown_conversation`, `closed` |
| `resolve` | `{call_id, disposition: happened\|not_happened, evidence?, note?, C?}` | the target while it is open; else `U` decides | the target's reply, or `U`'s `ok {resolution}` | `unknown_effect`, `closed`, `already_resolved`, `bad_request`, and the Tool's refusals (`may_still_complete`, `evidence_required`, `contradicted`, …; `user-api.md` §3) |
| `file` | `{action, path, …}`; principal only | the session's Workspace, through `U`'s own scoped end, with `origin` | the Workspace's reply, `uncertain` included | `bad_request`, `no_files`, `quota` |
| `respond` | `{prompt, answer}`; **[new]** `answer` is `{choice, note?}` when the prompt has `choices` | `Respond` on the prompt's channel ι | the service's `Resolved` (`ok {answer, by}`) or `NotAdmitted` (`refused(why)`) | `unknown_prompt`, `not_permitted` [now `not_authorized`], `not_responder` |
| `delegate` | `{to: str, scope: [op]}`; principal only | — | — | `ok`, `not_permitted` [now `denied`], `bad_request` |
| **[new]** `revoke` | `{to: str, scope?: [op]}`; principal only | — | — | `ok {revoked: [op]}`, `not_permitted`, `bad_request` |
| `end` | `{}`; principal only to begin it | — | — | `ok {}` or `ok {cleanup_required: {…}}` |
| **[new]** `steer` | `{C, text?, input?}`, at least one | the target | its reply | `unknown_conversation`, `closed`, `bad_request` |
| **[new]** `configure` | `{C, settings: object}` | the target, with only fields the target's `overrides` allow | its reply | `unknown_conversation`, `closed`, `bad_request`, `not_settable: <field>` |
| **[new]** `inspect` | `{C}` | the target | its reply: `ok {progress}` (§4.4) | `unknown_conversation`, `closed` |
| any other op | | — | — | [now] `bad_request`; **[new]** `unknown_op` |

Notes per operation:

- **`task` [now]:** a one-shot conversation. **[new]** it also gets a conversation with `once: true`, so that
  `stop`, `steer`, `inspect` and `configure` reach it while it runs. Today they are answered `unknown_conversation`,
  and a running task cannot be stopped at all.
- **`respond` [now]:** the prompt the client answers is shown with its `kind`, `about` and, **[new]**, its `choices`
  (`interaction.md`, Operations). For a prompt with `choices` the answer is `{choice, note?}`, `choice` one of them; a
  decision is never read from free text. The service's notices become the result: `resolved` → `ok {answer, by}`;
  `not_admitted {why}` → `refused(why)`, with `why` one of `not_responder`, `unknown_prompt` and, **[new]**,
  `bad_answer` (not one of `choices`, or not `{choice, note?}`) and `too_long`. After a `refused` the prompt stays
  pending and may be answered again under a new `seq`.
- **`close` [now]:** the conversation is `closing` from the dispatch, `closed` when the reply comes, whatever it says.
- **`resolve` [now]:** while the target is open it decides (relayed with `by` and `under`). Once the
  target has ended and handed over the resolver, `U` asks the Tool `check_effect`, answers the user (that answer is
  the decision), then tells the Tool `record_resolution` until it takes it.
- **`configure` [new]:** `U` checks each field against the target's `overrides` (field → JSON type), as it does for
  the user's settings file. A field outside them is refused, never dropped silently: `overrides`
  is the operator's statement of what a user may change, and a target may take fields (such as `approve`) the
  operator did not open to users. What a setting does is the target's. It lasts for that conversation only; lasting
  settings are the settings file, written with `file`.
- **`steer` [new]:** guidance for the running work, which does not stop it. The target answers when it has recorded
  the guidance, not when it has acted on it.
- **`inspect` [new]:** a read of the target's committed progress (§4.4). It is recorded and released like every
  request; repeating it under a new `seq` is harmless.
- **`end` [now]:** begins the end of the session (§8). Answered once nothing runs and every closer has answered.

### 4.4 What `U` asks of its target (`session-target/v1`)

This is the whole contract between `U` and a target. A developer writing a target needs nothing else.

**Initialization [now]** (`building-on-sel.md` "A session target of your own"):

| Field | Type | Always | Meaning |
|---|---|---|---|
| `env` | `{endpoint: end}` | if the session has a registry | a new, non-admin end to the session's registry `R` |
| `tools` | `{name: end}` | yes | one `derive`d end per scoped service whose `derive` was answered `ok`; **[new]** and `interaction`, the ask end of the conversation's own Interaction (below) |
| the target's `init` | as configured | yes | from the definition, `{principal}` filled in, overlaid by the user's settings (only `overrides` fields) |
| `home` | str | if named in `session_fields` and `init.home` is a str | `<init.home>/conversations/<session>/<C>` |
| `descs` | object | if named | the scoped services' descriptions |
| `once` | bool | if named | `true` for a `task` |
| `stream` | object | if named | the gateway stream reference for this conversation (not a secret) |
| `admin` | `"separate"` | **[new]** if `target.admin` is configured and the descriptor takes it | the target makes a separate `admin` end and sends it in `admin_end` (below, "Administration") |

`U` checks this against the target type's descriptor before spawning; if it does not fit, nothing is spawned, the
derived ends are given back, and the request is `bad_target`. [new] Every service whose plain
duplicate carries nothing (a Workspace, Auth, an MCP with `ends: bound`) is configured `scoped`, never `shared`: an
`R` entry of it would give ends that are answered `no_scope` or `unbound`.

**A session without a Registry [new].** A `U` made directly by a definition may have no registry (`SP` always makes
one). Its targets are spawned without `env`; a target type whose descriptor requires `env` is then `bad_target`.
[now] `U` makes no target without a registry.

**Calls [now unless marked]:** each is a keyed `call {key, req}` from `U` through the spawn channel. The target answers
each once, with the standard `reply`.

| `req.op` | Must the target take it? | Request | What `U` does with the answer |
|---|---|---|---|
| `task` | yes, if `U` spawned it for a `task` | `{text?, input?}` | the request's result. The target ends after answering |
| `message` | yes, if spawned for `open` | `{text?, input?}` | the result |
| `close` | **yes, always** | `{}` | conversation `closed`. The target ends after answering |
| `stop` | may answer `unknown_op` | `{}` | the result |
| `refresh` | may answer `unknown_op` | `{}` | the result |
| `resolve` | may answer `unknown_op` | `{call_id, disposition, evidence?, note?, by, under}` | the result; the effect leaves `U`'s list on `ok` or `already_resolved` |
| `unresolved` | yes, if an answer of it had `more` | `{}` | read for more effects (below) |
| **[new]** `steer` | may answer `unknown_op` | `{text?, input?}` | the result |
| **[new]** `configure` | may answer `unknown_op` | `{settings: object}` (fields already checked) | the result |
| **[new]** `inspect` | may answer `unknown_op` | `{}` | the result: `ok {progress}` |

**Notices on the spawn channel:**

| Direction | Notice | Meaning |
|---|---|---|
| `U` → target | `Stop` [new] | during `end`, to a target that answered `close` and still holds its ends (below) |
| target → `U` | `admin_end {end}` [new] | the target's separate `admin` end, asked for with `admin: "separate"` (below) |
| target → `U` | `ended {unknown?, resolvers?, more?, leftovers}` [new] | what the target would have answered `close`, after `Stop` (`agent.md` I.8.2) |

- **[now]** `building-on-sel.md` asks a target to answer `stop`, `close` and `refresh` with `ok {}` if they mean nothing
  to it. **[new]** a target may answer `refused(unknown_op)` to every optional operation; `U` records that as the
  result, unchanged. Clients learn what a target supports this way; there is no `describe`. **[new, decision D of
  27 December]** a target's package manifest may list its optional operations (`session-target/v1` operations); that
  list is reference information only, for a client deciding what to show. The runtime contract decides: an operation
  the manifest lists may still be answered `unknown_op`, and `U` relays every operation of §4.3 whatever the
  manifest says.
- **Progress [new]:** a target that takes `inspect` answers from its committed state, without waiting for the current
  turn (it is not queued behind `message`):

  ```
  progress: { status: str,          # "idle" | "working" | "waiting" | "closing", or the target's own word
              summary: str,         # at most 2,048 characters, what the target committed last
              through: int }        # grows with each committed update; equal values mean the same summary
  ```

  Streamed text (the gateway's `stream`) is only a hint: it is never committed, may miss or repeat a delta, and is
  never a result (`user-api.md` §3 "Streamed output"). The committed answer and `progress` are what count.
- **Unknown effects [new]** (README §5, option (a)): any `ok` answer, and the `ended` notice, may carry README §5's
  `unknown`, `resolvers` (their ends transferred with that answer) and `more`. `U` lists each effect, keeps the
  resolvers, and asks `unresolved` until `more` is gone. An entry with `call_id: null` cannot be settled and is listed
  as the operator's (`resolvable: false`). A target that ends with unsettled effects must hand them over this way, or
  they become the operator's. **[now]** (format 6) `U` reads the older form `uncertain: [{call_id, tool?, req?}]`,
  `resolvers: [{ep, calls}]` and a truthy `more` (the standard Agent's `more` is a count), and skips
  entries with no string `call_id`.
- **Ending [now]:** after answering `task` (one-shot) or `close`, the target gives every end back (`transfer(e, e)`)
  and terminates. `stop` ends only the current turn. `U` closes the spawn channel when the target's end comes back.
- **`Stop` [new]:** answering `close` and ending are two facts. During `end`, a target that has answered `close` (with
  anything) and still holds its ends is sent the `Stop` notice on the spawn channel. A target should take it as
  `close` (the standard Agent does, reporting `leftovers` and transferring resolvers in an `ended` notice that `U`
  reads like an answer's `unknown`); Formal lets it refuse. `U` has no clock: `end` is answered with the conversation
  named in `cleanup_required.conversations` as `stopping`, and `U` waits for the target. A later `end` from `u₀` is
  the decision to leave it: `U` gives its own end of the spawn channel back over it and goes on ending; effects the
  target never handed over are the operator's. [now] `U` sends no `Stop` to a target, and a target that stays keeps
  the session from ending.
- **Where a stopped target's ending result goes [new, decision A8 of 28 December].** The `ended` notice may come after
  `end` was answered. `U` records it in two places: the conversation's record, which can be looked up
  (`conversations[C].ended: {leftovers, unknown: int, more?}` in `U`'s published data), and the `cleanup_required` of
  every later `end` (`conversations: {C: {ended: {leftovers, unknown}}}`; a conversation that this later `end` leaves
  is `"left"`). The first `end`'s entry is **settled** (and can be released) only once each conversation it named
  `stopping` has ended or been left, and the conversation's record stays while that entry is kept: so the outcome can
  always be looked up before the session goes. Unknown effects in `ended` are listed and settled as any target's
  (above).
- **Prompts [now]:** the target may ask the user through the session's Interaction service; it does not talk to `U`
  for that.
- **Interaction per conversation [new, decision E2 of 27 December].** A question withdrawn after it was shown stays
  in its Interaction until that service ends (`interaction.md`, Lifecycle). So `U` makes one Interaction (`std.ui`,
  `parent = U`) per conversation, together with the target, and passes its ask end as `tools.interaction` (the
  Agent's `interaction` binding). `U` stops it (`Stop` on its parent end) once the target has given its ends back,
  and the conversation's withdrawn questions end with it. A session-wide `ui` in `R` stays possible by
  configuration, a deliberate choice whose withdrawn questions live for the session. [now] one `ui` per session, a
  `session` service.
- **Administration [new, decision C2 of 27 December].** When `target.admin` names a managing party and the target's
  descriptor takes `admin`, `U` adds `admin: "separate"` to the target's `init`. The target then sends
  `admin_end {end}` on the spawn channel (the standard Agent does, `agent.md` I.2.1); `U` passes that end on, unused
  and without delay, to the managing party in a `managed {session, conversation, principal, end}` notice, and keeps
  nothing of it. The managing party calls `instruct` through it and gives it back to the target when done or when the
  target ends. Without `target.admin`, `U` does not ask for one, and the target's system instructions are those of its
  `init`. An `admin_end` that `U` did not ask for is a stray: its end is given back to the target over itself.

## 5. Results

**`createSession` outcomes:**

| Outcome | When | Promise |
|---|---|---|
| not recorded (`refused` count + 1) | assertion invalid or not for `sessions`, `session` malformed, already used, or the claims name another session; [new] the assertion expires no later than the latest expiry of the records that have left (§9); [now] or `SP`'s record is at its bound | nothing was asked of any service |
| `denied` | the principal is not one path segment, or `Allow(u, createSession)` fails | nothing was asked of any service |
| `asking` | admitted; `allowed` is fixed now: the services with `Allow(u, use:<name>)` | the session will become `created` or `failed` |
| `created` | every end came and every bind was answered `ok` | `R` and `U` exist; `U` is exposed at the record's `alias` ([now] `session.<id>`; [new] `session.<id>-<n>`, §7) |
| `failed` | a service's answer was not `ok` with an owned end | no `R` or `U` was made. `left` names the services whose ends had come. **[now]** those ends stay with `SP`, unused. **[new]** `why` names the failing service and its refusal; every obtained end is given back, a provisioned executor first sent its configured `end` call, whose answer is published in `cleanup` (§8). **[new, A7]** `held: true` while an end call is still out or one was answered other than `ok` and the operator has not acknowledged it |
| not recorded [new, A7] | no room left for a held record (`held` records plus the clean-up room reserved for creations in progress reach `keep_held`), or `max_open` sessions are `asking` or returning (§9) | nothing was asked of any service; the gateway reads `held` and `open` in `SP`'s data and answers that sessions cannot be made now |

**User Session results:**

| The client sees | Meaning | What to do |
|---|---|---|
| `accepted`, `making`, `dispatched` | in progress | wait; no status promises a reply will come |
| `done`, `ok` | carried out; this is the result | read it, then `release` |
| `done`, `refused` | nothing was done outside, by `U` or its counterpart | change the request, or not; a new `seq` is a new request |
| `done`, `uncertain` | the counterpart does not know what happened outside | do not resend; settle it with `resolve` (it is listed in `GET …/effects` if the target handed it over) |
| `done`, `ok {result_too_large}` [new] | carried out; the answer was too large to keep | read what was done another way (a file, the transcript) |
| `refused: quota` (lane mark) | `U` had no room; nothing was recorded | release read entries; send the same `seq` again |
| `unknown` after a generation change | a restore happened; outcome unknown | never assume "not done"; look at the effects and the transcript |
| `ok {cleanup_required}` to `end` | the session ended; these services or conversations did not confirm their end | tell the operator; a refused service is asked again by another `end`; a `stopping` conversation is left by another `end`; [new, A8] its later outcome is in its conversation record (`ended`), and in the `cleanup_required` of any later `end` |

- **`result_too_large` [now]:** a reply larger than the room `U` kept for it is replaced by
  `refused("result_too_large")` as `U`'s own. That breaks README §2: the counterpart has acted.
  **[new]** `U` answers `ok {result_too_large: {bytes: int}, unknown?: [Unknown], more?: bool}` (own, README §5's
  shape), saying the request was carried out and its answer could not be kept; the unknown effects in it are still
  listed.
- **What `uncertain` means:** `U` never says `uncertain` of its own. It appears only as a counterpart's answer
  (a target's, the Workspace's) or as a closer's answer named in `end`'s `cleanup_required`.

## 6. Effects

- **Neither executor calls an outside system.** `SP`'s calls go to services, as ordinary keyed calls; `U`'s go to
  targets, the Workspace, the Interaction service and Tools.
- **`SP`:** a `createSession` makes a session at most once; the same `session` again is counted as refused and
  changes nothing. The gateway makes a new random id for each `POST`, so a lost HTTP answer means one session may
  exist that the client never heard of; it is listed by `GET /v1/sessions`. A failed creation leaves nothing held by
  `SP` [new]: what a provisioned service was asked to make is ended by its configured `end` call, whose answer
  (`ok`, `refused`, `uncertain`) is published.
- **`U`:** a repeat of a recorded request is harmless; a new `seq` with the same content is a new request, and its
  counterpart may act twice. **At most one dispatch per `seq`** (Formal: ingress record correctness (ii)); a result
  only from a reply to that dispatch (`ResultsGrounded`).
- **Unknown effects:** `U` keeps every effect a target handed over until settled (README §5); the client settles it
  with `resolve`.

## 7. Concurrency

- **Order [now]:** `U` takes inputs in the order the Engine gives them (R0). Requests of one kind
  are dispatched in `seq` order. Answers come in any order and are matched by key.
- **Repeat [now]:** the same `seq` with an equal request changes nothing; with another request the `seq` is marked
  `conflict` and the first stays. Fields not compared: `assertion`, `key`, `generation`.
- **Release [now]:** `release {lane, below}` retires every entry under `below` once each is settled (done, or a
  `respond` with an observation; [new, A8] an `end` answered with `stopping` conversations once each has ended or
  been left) and no call of `U` names it. A retired `seq` is never taken
  again.
- **Several conversations** run in parallel; each target is independent. A request to one never waits for another.
- **No session id is ever used twice, and no repeat makes a second session** [new, decision E3 of 27 December],
  without `SP` keeping every past id:
  - **Aliases from a counter.** `SP` numbers each session it admits from a counter that only grows, and the session's
    alias is `session.<session>-<n>` (base 36), published in the record (`alias`). An `n` never recurs, so no alias
    `SP` makes was ever bound before, whatever records have left `SP`'s list. `SP` does not rely on the Engine for
    this: the Engine's alias `bind()` binds an alias "whatever it named before" (entelia #61), so a second bind of an old alias would re-point it. The
    gateway reads the alias from the record before it uses the session (`user-api.md` follows this).
  - **Repeats after a record has left.** While a record is kept, a repeat of its `session` is refused. A record leaves
    only by the lifetime policy (§9); `SP` then keeps one number for all that have left, the latest expiry of their
    assertions, and refuses (counted) every `createSession` whose assertion expires at or before it. A repeat carries
    its original's assertion, so it is refused; a new request carries a new assertion. A new request whose assertion
    happens to expire no later (assertion lifetimes differ) is refused the same way, and the gateway asks again with a
    new assertion and id. [new] Assertion verification gives `SP` the assertion's `exp` (today it drops it).

## 8. Lifecycle

Three lifetimes are kept apart:

- **Session:** `U`, from its creation by `SP` (or a definition) to its termination after `end`. `SP`'s record of the
  session has its own lifetime (§9) and may leave `SP` while the session lives at its alias.
- **Conversation:** from the spawn of its target (by `open`, or [new] the `once` conversation of a `task`) until the
  target's ends have come back, [new] its own Interaction has been stopped and is gone, and no entry or effect names
  it. `close` ends it from the user's side; `stop` ends only its current turn.
- **Task:** the `task` request's entry, `accepted → making → dispatched → done`, until released. Its `once`
  conversation is a different thing: it begins when the target is spawned (before `dispatched`) and may outlive the
  entry's release (the target may still be giving its ends back) or end before the client releases it.

- **Creation:** `SP` makes `R` and `U` atomically, with `U` holding every end the session needs. **Failure of a
  creation [new]:** nothing is made; every end obtained for it is given back, a provisioned executor first sent its
  configured `end` call (a Sandbox's `dispose`), a session's Provider ended by giving its handover end back (which
  `provider.md` counts as `Stop`), scoped ends given back so the service forgets the scope. The record then shows
  `failed` with `left`, `why` and `cleanup`. An end call never answered keeps its end listed in the record.
  **What is left has its own bound [new, decision A7 of 28 December].** A failed record is `held` while an end call is
  still out (its end stays with `SP`: no end is given back while a call uses it) or while an end call was answered
  `refused` or `uncertain` (the end is given back, but nobody has confirmed that the resource is gone, and `SP`
  cannot settle it). `SP` gives no time limit and treats no silence as an answer. A `held` record never retires; at
  most `keep_held` of them (§9) are kept. **The clean-up room is reserved when a creation is accepted** [owner
  decision of 26 December]: a creation that could owe an end call takes one place of `keep_held` at admission and
  keeps it while it is asking or returning, so held records never exceed `keep_held` even if every creation in
  progress fails; while held records and reserved places fill `keep_held`, no such session is admitted. It leaves `held` when
  its end call is answered `ok`, or by the operator's `acknowledge` once no call is out, which hands the unconfirmed
  clean-up to the operator.
- **Ending words (README §6):** `U` takes `stop {C}` (ends the conversation's current work; the target stays), `close
  {C}` (ends the conversation; the target hands over its duties and ends) and `end` (ends the session). It sends `close`
  to targets, the configured end call (for example `dispose`) to provisioned services, and the `Stop` notice to `R`, to
  its own children and [new] to each conversation's Interaction. **[new]** A target that answered `close` but has not
  given its ends back is sent `Stop` (§4.4).
- **`end`:** no new work is accepted (responses still are); every open conversation is sent `close`; once nothing
  runs, each provisioned service gets its end call; `end` is answered (with `cleanup_required` naming each service and
  conversation that did not confirm its end); [new, A8] a stopped target's later outcome goes to its conversation
  record and to any later `end`'s `cleanup_required` (§4.4); once every entry is released, `U` stops `R`, then its own
  children, gives every end back and terminates. Its alias stays bound in the Engine; no later session gets it (§7).
- **`SP`** lives with the system; it has no ending operation.

## 9. Limits

- **Bounds [now]:** `session_limits`: 16 open work lanes per owner, 64 work lanes, one open control
  lane per owner, 4 closed control lanes per owner, 4,096 entries, 256 entries kept for control, and a byte limit from
  the Engine's commit limit with `bytes_headroom` kept for control. 256 unsettled effects. 64 settled
  prompts kept. One request at most a fixed size per operation.
- **Room is never silent [now]:** a request refused for room is marked in its lane and reads `refused: quota`.
- **Admission at the gateway [new, decision C1 of 28 December].** The limit on how many inputs reach `SP` and `U` is
  **assumed of the gateway** (outside the model, `gateway.py`): it admits, per client, a bounded number of inputs not
  yet seen taken, each within one message, and refuses the rest itself (HTTP 429, `user-api.md`). `SP` and `U` store
  no rejection: a rejected input changes only the `refused` counter and, for `U`, a lane bit (`refused: quota`), both
  of fixed size. An input they take has room for its result reserved when taken: `U` admits a request only if its
  entry at `most(op)` bytes fits with the control headroom [now]; `SP` admits a `createSession` only while fewer than
  `max_open` (default 64) sessions are `asking` or returning and [new, owner decision of 26 December], when the
  configured services can owe an end call (`owes_end`: some `provisioned` service has an `end` call), only while
  `held_count + held_reserved < keep_held` (default 16): `held_reserved` counts the creations in progress or returning
  that are not `held` and could still become so, each holding one place reserved at admission. So `held_count +
  held_reserved ≤ keep_held` always, and held records can never exceed `keep_held`, even if every creation in
  progress fails. Its record and calls fit. No queue exists in the SDK, `SP` or `U`.
- **Lists [new]:** `GET …/effects` already says "the last 256". Every list the gateway returns states whether it was
  cut (README §7).
- **Limits are fixed at creation [new]:** `session_limits` and the record limits below are part of `SP`'s and each
  `U`'s initial state (F1). [now] they are read from the Worker's configuration.
- **Lifetime and clean-up [new].** Nothing in flight, pending or owed is dropped.
  - `SP`: an `asking` record stays until it is decided (at most `max_open` with returning ones [new]). A `denied` or
    `failed` record (with nothing left to give back and not `held`) stays among the newest `keep_finished` (default
    256); a `held` record stays until it leaves `held` (§8), at most `keep_held` (default 16) [new, A7]. A `created` record stays among its principal's newest
    `keep_created` (default 64) and among the newest `keep_created_total` (default 1,024) `created` records of all
    principals together [new]; an older one leaves `SP`'s list by the same rule, and the session itself is unaffected
    (still at its alias). So the number of principals does not raise the bound. **`keep_created_total` (1,024) bounds
    `created` records only, not all session records:** the whole of `sessions` is bounded by `keep_finished` +
    `keep_created_total` + `max_open` + `keep_held` (with the defaults 256 + 1,024 + 64 + 16). A retired id never makes a second session (§7). [now] `SP` keeps every record forever, up to half a
    commit's payload (about 55,000 sessions), then refuses every new session.
  - `U`: an entry until released [now]; a settled prompt while a response names it and among the last 64 [now]; an
    unsettled effect until settled [now]; [new] a closed conversation once its target and Interaction are gone and no
    entry or effect names it (an `end` entry names each conversation it answered `stopping`, A8); a conflict mark with
    its entry; a revoked delegation at once; at most 32 delegations.
- **Idle [now]:** neither holds a Worker while nothing arrives. `U` keeps its ends to the session's executors until
  the end.
- **Trust boundaries.** What a reader sees of `U`'s published data is filtered by the gateway's code, outside the model: a reader with the Engine's raw view sees all of it. A target trusts `U`'s
  `overrides` check; `U` trusts nothing a target says about itself.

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
    target: {type: app.summarize, init: {}, session_fields: [once]}
```

`app.summarize` declares `env`, `tools` and `once` in its descriptor, takes `task {text}`, looks `model` up through
`env`, reads files through `tools.workspace`, answers `ok {summary}`, and ends. It answers `close` with `ok {}` and
everything optional with `refused(unknown_op)`. A client:

```python
c = SessionClient(transport)
c.post("t1", {"op": "task", "text": "summarize /users/ann/report.md"})
while (st := c.status("t1"))["status"] != "done": time.sleep(0.2)
print(st["result"])          # {"ok": {"summary": ...}}
c.release("t1")
```

---

# Part II-A: reference implementation of the Session Provider

Code: `provider.py`, over the keyed bookkeeping of `keyed.py` (`Service`, `ServiceState`), reused as shared code;
the rows below are `SP`'s own. [now] One state function, `serve` (no control field); [new] control field `step`
(A.5).

## A.1 Contracts

- **Provided:** Part I §4.1, §5 (`createSession` outcomes), §6, §7 (ids and aliases), §8 (creation and failure),
  §9 (record lifetime).
- **Required (each other executor's Part I, by operation):**
  - a scoped service (Workspace `narrow`, Auth `session`, …): the configured `call`, answered `ok {ep}`; giving the end
    back (README §6).
  - a provider of a provisioned service (`provider.md` `prov`): `ok {ep: g}`; then through `g` the configured
    `bind` operation (e.g. Sandbox `bind`) and, [new] on failure, the configured `end` call (e.g. Sandbox `dispose`);
    giving `g` back (for a `std.provider` child, counted as `Stop`, `provider.md`, parent end).
  - Registry (`registry.md`): spawned with `table` and `admins`; nothing else is called.
  - User Session (Part II-B): spawned with its initial state.
  - outside the model: `authz.verify_assertion` and `authz.allow` (Worker configuration, C3.7).

## A.2 Message inventory

**Received:**

| Endpoint | Message | Kind |
|---|---|---|
| ingress `sessions` | `createSession {op, session, assertion}` | outside input |
| ingress `sessions` | [new] `acknowledge {op, session, assertion}` | outside input (operator) |
| ingress | any other JSON op, a malformed or unverified `createSession` or `acknowledge`, a repeat of a recorded `session`, [new] a `createSession` while `max_open` or `keep_held` is reached, an `acknowledge` of a record not `held` or with a call out, non-JSON bytes | outside input to count as refused |
| a grant end (`grants[g]`) | `reply` to a call of ours (`END`, `BIND_END`) | answer |
| a handover end | `reply` to a `BIND` call, [new] to a `RETURN` (end) call | answer |
| any end | `reply` to no call of ours, or with another request | uncorrelated answer |
| any end | `reply` for a session already failed | late answer |
| any end | `call` (any op: `SP` serves none) | request, unknown op |
| any end | `call` too large | request |
| any end | `call` while `SP`'s answers have no room | temporarily untakable |
| any end | `release`, `member`, `leave`, `Stop`, `env`, `prompt`, … (well-formed, no handler) | notice not for `SP` |
| any end | bytes that are no standard message | uninterpretable |

**Sent:**

| Endpoint | Message |
|---|---|
| `grants[svc.grant]` | `call {key, fill(call, principal)}` (`END`); `call` to `bind.grant` (`BIND_END`) |
| a handover end `g` | `call {op: bind.op or "bind", <field>: ref}` with the bind end transferred (`BIND`); [new] `call <svc.end>` (`RETURN`) |
| any end | `reply refused(unknown_op | too_large)` to a `call`; `release {below}` (keyed) |
| new channels | spawn of `session` children, `R`, `U`; transfers of `R`'s entries to `R`, of `R`, scoped ends, children, closers and `U`'s own spawn end to `U` |
| an obtained end [new] | `transfer(e, e)` (given back) |

## A.3 State schema

**`SessionsState`** (format 4 [now], `provider.py:72-81`; [new] format 6: format 5 had these fields with the
earlier control states, `docs/operations/formats.md`):

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `grants` | `dict[str, Endpoint]` | creator | `SP`'s ends to services | never | creation | every value owned | as configured |
| `services` | `list[dict]` | creator | the configuration | never | creation | `services_error(services, grants) is None`; [new] no `session` service of a Provider type | as configured |
| `descriptions` | `dict` | creator | descriptions per service | never | creation | — | as configured |
| `target` | `dict` | `{type: std.agent}` | what tasks go to | never | creation | has `type` | as configured |
| `limits` [new] | `{session_limits, keep_finished, keep_created, keep_created_total, keep_held, max_open}` | creator | limits copied into each `U`, the record policy (`keep_created` per principal, 64; `keep_created_total` across all principals, 1,024), and [new, A7/C1] the bound on held records (16) and on sessions in progress (64); every number is a default, committed here (README §8a) | never | creation | — | small |
| `sessions` | `dict[str, Session]` | `{}` | the published records | `take_input`, `answered`, `CREATE`, `RETIRE`, `RETURN` ([new] held) | by an admitted input; [new] removed by retire | `principal`, `allowed` never change; `status` changes only from `asking`; [new] an `asking` record, one whose `Making` remains, or a `held` one never leaves | [now] half a payload; [new] `keep_finished` + `keep_created_total` created (each principal also at most `keep_created`) + `max_open` asking or returning + `keep_held` held |
| `making` | `dict[str, Making]` | `{}` | what a session in progress or [new] a failed one still holds | `take_input`, `answered`, `CREATE`, `RETURN` | created at admission; removed at creation, or [new] once a failed session returns nothing and has no call out | [now] `sid ∈ making ⇔ status = asking`; [new] `status ∈ {asking, failed}` | one per `asking` or returning session |
| `refused` | `int` | 0 | inputs not taken | `take_input` | — | only grows | — |
| `held_count`, `open_count` [new] | `int` | 0 | published: records `held`; sessions `asking` or returning | `take_input`, `answered`, `CREATE`, `RETURN` | — | equal to the counts in `sessions` / `making` (`check`) | — |
| `held_reserved` [new, 26 December] | `int` | 0 | places of `keep_held` reserved for creations that could still become `held` | `take_input` (+1 at admission when `owes_end(services)`), `answered` (−1 when the record becomes `held`, its place taken by `held_count += 1`), `CREATE`, `RETURN` (−1 when `making[sid]` is removed from a record not `held`) | — | equal to the `sid`s in `making` whose record is not `held`, when `owes_end`, else 0; `held_count + held_reserved ≤ keep_held` | — |
| `next_n` [new] | `int` | 0 | the next session number | `take_input` | — | only grows | — |
| `step` [new] | `SELECT \| ASK \| BIND \| CREATE \| RETURN \| RETIRE` | `SELECT` | the control state (A.5) | `ctx.enter` in state functions | creation | — | — |
| `retired_exp` [new] | `int` | 0 | the latest assertion expiry among records that left | `RETIRE` | — | only grows | — |
| `calls`, `links`, `answers`, `next_key`, `strays` | keyed bookkeeping (`keyed.py:53-60`) | empty | calls out, release marks, answers owed, invalid messages | keyed handlers, `ASK`, `BIND`, `RETURN`, `tend` | per call | `calls` keys unique | bounded by `making` |

**`Session`** (`provider.py:57-62`):

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `status` | `asking \| created \| denied \| failed` | at admission | outcome | `answered` (failed), `CREATE` (created) | with the record | only from `asking` | — |
| `principal` | `str` | `sub` | who asked | never | — | one path segment (or as given, if denied) | 128 chars |
| `allowed` | `list[str]` | decision | the services granted | never | — | ⊆ service names | services |
| `left` | `list[str] \| None` | None | services whose ends had come, at failure | `answered` | at failure | — | services |
| `why` [new] | `str \| None` | None | failing service and its refusal | `answered` | at failure | — | small |
| `cleanup` [new] | `dict[str, Out]` | `{}` | answers to end calls of a failed session | `answered` (RETURN) | — | — | services × small |
| `held` [new, A7] | `bool` | False | a failed creation left something unconfirmed | `answered` (failure: true; RETURN not `ok`: stays true), `RETURN` (cleared when every end call answered `ok` and nothing is out), `acknowledge` handler (cleared) | at failure | `held` ⇒ `status = failed`; counted in `held_count` | — |
| `acknowledged_by` [new] | `str \| None` | None | the operator who took the clean-up over | `acknowledge` handler | — | set ⇒ `held = false` | 128 chars |
| `n`, `alias`, `exp` [new] | `int`, `str`, `int` | at admission | creation order, alias, assertion expiry | never | — | `alias = session.<sid>-<base36 n>` | small |

**`Making`** (`provider.py:65-69`):

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `ends` | `dict[str, Endpoint]` | `{}` | ends that came, by service | `answered` (END) | with `Making`; [new] emptied into `returning` at failure | owned | services |
| `to_bind` | `dict[str, Endpoint]` | `{}` | bind ends not yet sent | `answered` (BIND_END), `BIND` | — | owned | services |
| `bound` | `list[str]` | `[]` | services bound | `answered` (BIND) | — | — | services |
| `returning` [new] | `list[Return{name, end, call?, sent}]` | `[]` | ends of a failed session to end and give back | `answered` (failure, late `ok`), `RETURN` | at failure; each removed once given back | each `end` owned; `call` only for a provisioned handover end with `end` configured | services × 2 |

## A.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| §4.1 | input `createSession` | ingress | assertion verifies for `sessions`, claims name `session` | any | JSON; `session` matches the pattern, not in `sessions`; [new] `exp > retired_exp`; [new] `open_count < max_open` and, when `owes_end(services)`, `held_count + held_reserved < keep_held` (C1, A7, 26 December: room for the record, its calls and its failure clean-up reserved); [now] room in the record | `denied` record if principal malformed or `Allow` fails; else `asking` record with `allowed`, [new] `n = next_n`, `next_n += 1`, `alias`, `exp`, `open_count += 1`, [new] `held_reserved += 1` when `owes_end(services)`; `making[sid] = Making()` | consume | `ASK` |
| §4.1 [new, A7] | input `acknowledge` | ingress | assertion verifies for `sessions`; `Allow(u, sessions:acknowledge)` | any | JSON; the record exists, `held`, and `sid ∉ making` (no end call out) | `held = false`, `acknowledged_by = u`, `held_count -= 1` | consume | `RETIRE` may now take it |
| §4.1 | input, anything else (other op, malformed, unverified, repeat, non-JSON) | ingress | — | any | fails the above | `refused += 1` | consume | none |
| §4.1 | `reply` (END/BIND_END), `ok` with an owned end | grant end | the called end | any | keyed: key, end and request match a call (`keyed.py:168-175`) | end into `making[sid].ends` or `to_bind` | consume | `BIND` or `CREATE` |
| §4.1 | `reply` (BIND) `ok` | handover end | as above | any | as above | `bound += name` | consume | `CREATE` |
| §5 | `reply` not `ok`, or an END/BIND_END `ok` whose end is not owned | grant / handover end | as above | any | as above, session `asking` | `failed`, `left = sorted(ends)`, [new] `why`; [new] every end in `ends` and `to_bind` into `returning` (with the service's `end` call for a provisioned handover end); [new] `held = true`, `held_count += 1`, `held_reserved -= 1` if any `Return` has a `call` (an end call is owed: the reserved place becomes the held one); [now] `making[sid]` removed (ends left unnamed) | consume | [new] `RETURN` |
| §8 [new] | `reply` (any purpose) for a session already `failed` | any | as above | any | as above, session `failed` | an `ok` owned end into `returning` (with its end call if provisioned; [new] the record becomes `held` if it was not, `held_count += 1`, `held_reserved -= 1`); otherwise only the call settled. [now] settled only: the end is left owned and unnamed (`provider.py:165-166`) | consume | `RETURN` |
| §8 [new] | `reply` (RETURN) | handover end | as above | any | as above | `cleanup[name] = out` (bounded); the `Return` marked answered; [new, A7] `out` not `ok` → the record stays `held` (no silence or time ever clears it) | consume | `RETURN` gives back |
| README §8a | `reply` to no call, or with another request | any | — | any | no match | `strays += 1` (not if both ends ours) | consume | none |
| README §1 | `call` (any op) | any | — | any | too large → `too_large`; else `unknown_op` (`OPS` empty) | `answers += …` | consume | K sends it, in whatever state runs next |
| README §7 | `call` with no room for its answer | any | — | any | `full` (`keyed.py:161`) | — | defer until `tend` has sent the answers owed (a later activation) | K |
| README §8a | other well-formed notice (`release`, `Stop`, `member`, …) | any | — | any | no handler | [now] deferred with no condition (`keyed.py:187-191`); [new] `strays += 1` | [now] defer (gap); [new] consume | none |
| README §8a | uninterpretable bytes | any | — | any | not a standard message | `strays += 1` | consume | none |

## A.5 State functions

[now] one state function `serve` (`provider.py:178-204`) asks for ends, binds, creates, returns a failed session's
ends and retires records, in one activation. [new, README §8a] Control field `step`, one responsibility per state:
creating a session is several outside steps, each needing the answers of the one before, and a failed creation's
clean-up is a responsibility of its own. Every state, `SELECT` included, begins with K (`tend`: owed answers,
`release`, closing returned channels; it starts no request and no outside effect, and no state exists only to run it). Independent requests of all sessions in progress go out together;
their progress is the pending record of each session (`Making.ends`, `to_bind`, `bound`, `returning`, and the keyed
`calls`).

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SELECT` | selector: K, then enter the state that has work | — | K's only (replies, `release`) | the states below; rests when none has work |
| `ASK` | obtain each session's ends | an `asking` session with a service whose end (or bind end) is neither here nor asked | `END`, `BIND_END` calls | `SELECT` |
| `BIND` | attach/bind: bind a provisioned end over the obtained end | both ends of a `bind` service here, not bound, no `BIND` out | `BIND` calls, with the bind end transferred | `SELECT` |
| `CREATE` | make the session | an `asking` session with nothing to wait for | spawns of children, `R`, `U`; transfers | `SELECT` |
| `RETURN` | a failed session's clean-up: end calls, then ends given back | a failed session with `returning` to act on, or finished | `RETURN` calls; ends given back | `SELECT` |
| `RETIRE` | retire records beyond the policy | finished records beyond `keep_finished`, `keep_created`, `keep_created_total` | nothing | `SELECT` |

**`SELECT`** (selector)
1. **Meaning:** choose the one state that has work.
2. **Precondition:** committed state; handlers of this activation have run.
3. **Guards:** K first; then, in order: (a) per
   `sid` in `making` (key order): an `asking` session with a `scoped`/`provisioned` service with no end and no call
   out, or a `bind` service with no bind end and none asked → `ASK`; (b) a `bind` service with both ends here, not
   bound, no `BIND` out → `BIND`; (c) an `asking` session with every end here and every bind done → `CREATE`; (d) a
   failed session with a `Return` whose `call` is not `sent`, a `Return` with no `call` or whose `RETURN` was
   answered, or `returning` empty with no call of `sid` out → `RETURN`; (e) records beyond the policy, one with no
   `Making` and not `held` → `RETIRE`.
4. **Private state:** reads all; changes only `step` (and K's records).
5.–6. **Channel and backend operations:** K only; no request.
7. **Commits:** K's; then the `enter` (with K's last commit when it has one).
8. **Next control state:** as chosen.
9. **Rest:** none holds: K's commits stand, and with nothing of K's the activation makes no commit (`SP` takes
   external inputs, so it makes no empty commit, sdk.md §4.3); it is offered again on a new input or message.
10. **Recovery:** lost before a K commit: K is done again; nothing else to redo.

**`ASK`**
1. **Meaning:** ask, for every session in progress at once, for each end it still lacks.
2. **Precondition:** as `SELECT` (a).
3. **Guards:** K; then per `asking` `sid`, per service in configuration order.
4. **State:** keyed `calls` (`about = sid`), `links`, `next_key`.
5. **Channels:** a keyed `call` to the grant for each `scoped`/`provisioned` service with no end and no call out
   (`END`); for a `bind` service with no bind end and none asked, `call` to `bind.grant` (`BIND_END`). All sent
   together: they are independent.
6. **Backend:** none.
7. **Commits:** one per session's asks (paced if large); the last with `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before a session's commit → its calls are not sent; asked again (no call is recorded without
    its send). After → the answers arrive and handlers record them in `Making`.

**`BIND`**
1. **Meaning:** bind each provisioned handover end over the end it needs (e.g. Sandbox `bind {ws}`).
2. **Precondition:** as `SELECT` (b): both answers it needs are recorded (a later activation than their asks).
3. **Guards:** K; then each such service of each `asking` session.
4. **State:** `Making.to_bind` (the bind end leaves it), keyed `calls`.
5. **Channels:** `call {op: bind.op or "bind", <field>: ref}` through the handover end, with the bind end transferred
   (`BIND`); all such calls together.
6. **Backend:** none.
7. **Commits:** one, the calls with their pending records and the transfers, with `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before the commit → nothing sent, the bind end still in `to_bind`; sent again once. After →
    each `BIND` out once.

**`CREATE`**
1. **Meaning:** make each session whose ends have all come.
2. **Precondition:** as `SELECT` (c).
3. **Guards:** K; then each such `sid`, in key order.
4. **State:** `sessions[sid].status = created`; `making[sid]` removed; `open_count -= 1`; [new] `held_reserved -= 1`
   when `owes_end(services)`.
5. **Channels:** spawn `session` children, `R` (table, `admins = [me]`), transfer entries to `R`, spawn `U`, transfer
   `R`, scoped ends, children, closers' duplicates and `U`'s spawn end to `U`.
6. **Backend:** none; `info` for the target is not checked here (`U` does it).
7. **Commits:** one per session, alone; the last with `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before a session's commit → nothing spawned; created again from the same `making`. After →
    `R`, `U` exist, `created`.

**`RETURN`** [new]
1. **Meaning:** return what a failed session obtained: the configured end call for a provisioned handover end, then
   every end given back over itself; then release its `Making`.
2. **Precondition:** as `SELECT` (d).
3. **Guards:** K; then per failed `sid` with a `Making`.
4. **State:** `Making.returning` (`sent`; entries removed), `making`, `open_count`, `held`, `held_count`,
   `held_reserved`, keyed `calls`.
5. **Channels:** for each entry with a `call` not `sent`, a keyed `call` through its end (`RETURN`) and `sent = true`
   (all together); for each entry with no `call`, or whose `RETURN` was answered, `transfer(e, e)` and the entry
   removed.
6. **Backend:** none.
7. **Commits:** one after each session's returns: when `returning` is empty and no call of `sid` is out, `making[sid]`
   removed, `open_count -= 1`, and [new, A7] `held = false`, `held_count -= 1` if every `cleanup` answer is `ok`;
   [new] a record not `held` at that point gives its reserved place back (`held_reserved -= 1`). The last commit holds
   `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before a session's commit → no end call sent, no end given back; done again. After → each
    `RETURN` is out exactly once (`sent`), and each given-back end is gone from `returning`; an end call is never sent
    twice.

**`RETIRE`** [new]
1. **Meaning:** keep the record policy.
2. **Precondition:** as `SELECT` (e).
3. **Guards:** K; while finished records exceed `keep_finished`, a principal's `created` exceed `keep_created`, or all
   principals' `created` together exceed `keep_created_total`: the oldest such record by `n` (of that kind, that
   principal, or any principal) with no `Making` and not `held`.
4. **State:** `sessions` (the record leaves); `retired_exp = max(retired_exp, its exp)`.
5.–6. None.
7. **Commits:** one, with `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before the commit → retired again, the same records.

Each committed state is one the next activation can go on from: a session is asking with its calls recorded, created
and gone from `making`, or returning with each `sent` recorded.

## A.6 Backend interface

None. What `SP` reads outside committed state: `authz.verify_assertion` (the assertion key) and `authz.allow` (the
policy), from the Worker's configuration, in the input handler only (`provider.py:148-158`); Formal treats the policy
as an external hypothesis (C3.7). Nothing outside decides `SP`'s steps, its messages, any widening of an end's
authority, or when it commits.

## A.7 Lifetime, clean-up and trust boundaries

- Records: Part I §9. A failed record keeps its `Making` while it returns ends; it retires only after, and [new, A7]
  only once it is not `held`. Held records: at most `keep_held`, with the failure clean-up room reserved at admission
  (`held_reserved`); at that bound no session that could owe an end call is admitted, a stated back-pressure, never a
  dropped duty.
- **Trust boundary of admission [new, C1]:** the number of inputs reaching `SP` is bounded by the gateway, outside
  the model; `SP`'s own bounds are `max_open`, `keep_held` and the record policy, enforced in its handlers.
- Ends: `grants` for `SP`'s life; obtained ends only until the session is created (then `U`'s and `R`'s) or, [new],
  given back after a failure. `SP` never holds a created session's end.
- `retired_exp` and `next_n` are two numbers, whatever the number of sessions.
- Trust: the assertion key and policy (C3.7); the gateway reads the record's `alias`.

## A.8 Traces

- **Normal.** input `createSession` → `asking` (`n`, alias) → `SELECT` → `ASK`: calls to `workspace.narrow`,
  `agents.prov`, one commit → answers → `BIND`: `bind` through `g` with the Workspace end, commit → `ok` → `CREATE`:
  spawn `R`, `U`; `created`, commit.
- **Refused.** a repeat `createSession` of a kept id → `refused += 1`; nothing asked.
- **Partly failed [new].** `workspace` answers `ok {ep}`, `sandbox` provider answers `refused(not_allowed)` → handler:
  `failed`, `left: [workspace]`, `why: "sandbox: not_allowed"`, workspace end into `returning` → `RETURN`: gives it
  back → `Making` removed. With a provisioned `sandbox` already made and a refused `bind`: `RETURN` `dispose` through
  `g` → answer `ok` recorded in `cleanup` → `g` given back.
- **Late answer [new].** the `auth` call is still out when `sandbox` fails; `auth` later answers `ok {ep}` → handler
  adds it to `returning` → given back.
- **Held [new, A7].** the `dispose` sent through `g` answers `uncertain` → `cleanup[sandbox] = uncertain`, `g` given
  back, the record stays `held` → 16 such records → each later `createSession` is counted refused, `held_count` 16
  published → the operator reads `cleanup`, deals with the Sandbox backend, sends `acknowledge {session}` → `held`
  false → sessions are admitted again; the record retires by `keep_finished`.
- **Recovered.** Worker lost after the `RETURN` commit → the next Worker does not send it again; reads its answer;
  gives the end back.

## A.9 [now] versus [new], and gaps found in the code

| # | [now] | [new] |
|---|---|---|
| A1 | a failed session's ends stay with `SP`; a provisioned executor stays alive (`provider.py:168-171`) | `returning`: end call, then ends given back; `why`, `cleanup` recorded |
| A2 | a late `ok` for a failed session leaves its end owned and named nowhere (`provider.py:165-166`) | the end joins `returning` |
| A3 | `SP` keeps every record (`provider.py:149-152`) | retire by `keep_finished`, `keep_created`, `keep_created_total`; `retired_exp` |
| A4 | alias `session.<id>`; a retired id guarded only by keeping every record (`provider.py:237`) | `session.<id>-<n>` from `next_n` |
| A5 | the `agents` Provider is a `session` service with no `admin`, outside withdrawal (`provider.py:227-228`) | `provisioned` by `prov` of a managed `std.provider`; a `session` service of a Provider type refused |
| A6 | `session_limits` from the Worker | committed `limits`, copied into `U` |
| A7 | format 4 | format 6 (`Making.returning`, `Session.why/cleanup/n/alias/exp/held/acknowledged_by`, `next_n`, `retired_exp`, `limits`, `held_count`, `open_count`) |
| A8 | a failed creation's leftovers have no bound (`provider.py:165-171`) | `held` records, at most `keep_held`; admission stops at the bound; `acknowledge` by the operator (decision A7, 28 December) |
| A9 | `createSession` taken with no bound on sessions in progress | `max_open`; rejections only counted; the gateway's admission limit stated (decision C1, 28 December) |
| A10 | one state function `serve` asks, binds, creates, returns and retires (`provider.py:178-204`) | control field `step`: `SELECT`, `ASK`, `BIND`, `CREATE`, `RETURN`, `RETIRE`, one responsibility each; `SELECT` runs the bookkeeping K and starts no request (README §8a, 26 December) |

**Gaps found in the code:**
- A failed session's ends, and a late answer's end, stay owned and unnamed; a provisioned Sandbox is never disposed
  (A1, A2). `keyed.close_returned` cannot close them either, since nobody gives them back.
- `SP` keeps every session record (A3).
- `keyed.py:187-191` defers every well-formed message with no handler, with no condition: such a message blocks its
  channel's closing for ever (owner's gap, 27 December).

## A.10 Tests

- **Implementation tests (Part II-A):** each handler row: admission, denial, each refused input, `exp ≤ retired_exp`;
  an answer of each purpose; a refusal fails the session and moves its ends to `returning`; a late `ok` joins it; an
  uncorrelated reply counts in `strays`. Each state of A.5: a Worker lost after every commit of a normal creation and of
  a failed one (no session made twice, no end call sent twice, every end given back); `SELECT` sends nothing but K's replies and releases; `BIND`
  is never sent in the activation of the asks it needs; the asks of several sessions go out in one `ASK`. [new] A7: an end call answered
  `uncertain`, `refused`, or never answered keeps the record `held`; at `keep_held` held records a `createSession` is
  counted refused and nothing is asked; [new, 26 December] with 15 held records only one creation that could owe an
  end call is admitted, and when 16 creations in progress all fail with uncertain end calls, `held_count` reaches 16
  and never more (`held_count + held_reserved ≤ keep_held` checked after every commit); `acknowledge` is refused while the end call is out and clears `held` after;
  `max_open` sessions in progress refuse the next; with 2,000 principals each creating one session, `created` records
  stay at `keep_created_total` and a retired id is still refused (`retired_exp`). Long use: 10,000 sessions keep
  accepting; no `asking` record or returning `Making` leaves; `SP`'s state holds no retired id.
- **Protocol conformance (Part I alone):** a gateway-side test posts `createSession` and reads only the published
  record: outcomes of §5; a repeated id (same assertion) of a retired record is refused; no two sessions get the same
  alias; a failed creation leaves no live provisioned executor; a withdrawal at the managed Provider reaches a session's
  `agents` Provider before the admin's `ok`.
- **Isolation:** a second `std.sessions` written from Part I passes the same tests; `SP` with only `shared` services
  and a custom target (no Provider, no Agent).

---

# Part II-B: reference implementation of the User Session

Code: `user.py`, `state.py`, `lanes.py`, over `keyed.py`'s bookkeeping (shared code); the rows below are `U`'s own.
[now] Control field `phase`; [new] control field `step`, `phase` only the stage (B.5).

## B.1 Contracts

- **Provided:** Part I §3 (authority), §4.2–§4.4, §5, §6, §7, §8, §9.
- **Required (each other executor's Part I, by operation):**
  - target (`session-target/v1`, §4.4): `task`, `message`, `close`, `stop`, `refresh`, `resolve`, `unresolved`,
    [new] `steer`, `configure`, `inspect`; notices `Stop` (sent), `admin_end`, `ended` (received).
  - Registry (`registry.md`): `member`, `leave`, `Stop` on `r`; `r` given back by `R`.
  - Workspace (`workspace.md`): `derive`, `read` (settings file), every `file` action through the scoped end.
  - Auth and other scoped services: `derive`.
  - Interaction (`interaction.md`): `Prompt` (received), `Respond` (sent), `Resolved`, `NotAdmitted` (received);
    [new] spawned per conversation, stopped with `Stop` on its parent end.
  - Tool (`tool.md` §4.2), through a resolver: `check_effect`, `record_resolution`.
  - a provisioned service: its configured end call (e.g. Sandbox `dispose`).
  - session children (`std.provider`, `std.ui`): `Stop`.
  - managing party [new]: `managed {session, conversation, principal, end}` notice.
  - outside the model: `authz.verify_assertion`, `authz.allow` (C3.7).

## B.2 Message inventory

**Received:**

| Endpoint | Message | Kind |
|---|---|---|
| ingress `session.<id>` | `reserve`, `lane_close`, `release` | outside input, lane operation |
| ingress | `task`, `open`, `message`, `stop`, `close`, `refresh`, `resolve`, `file`, `respond`, `delegate`, `end`; [new] `revoke`, `steer`, `configure`, `inspect` | outside input, numbered request |
| ingress | an unknown `op` | outside input (own `bad_request` [now], `unknown_op` [new]) |
| ingress | not JSON, no text `op`, assertion unverified, not `Allow`ed, not delegated | unauthorized / malformed input |
| ingress | outside the requester's open lane, bad `key` | misplaced input |
| ingress | same `seq` again (equal or different) | repeat |
| ingress | no room | temporarily untakable (lane mark) |
| ingress | after `end`, anything but `respond` or a repeated `end` | input refused by phase |
| a new channel ι | `Prompt` | notice (a question) |
| ι | `Resolved`, `NotAdmitted` | notices answering a `Respond` |
| ι (end returned) | our own `Respond`, unread | returned message |
| scoped end, settings end, spawn channel, resolver end, closer end | `reply` to `DERIVE`, `SETTINGS`, `TASK`, `CONVERSATION`, `FILE`, `CLOSE`, `CLOSER`, `CHECK`, `RECORD`, `UNTOLD` | answer |
| any | `reply` to no call, or with another request | uncorrelated answer |
| spawn channel | [new] `admin_end {end}` | notice |
| spawn channel | [new] `ended {unknown?, resolvers?, more?, leftovers}` | notice |
| any | `call` | request (`unknown_op`, `too_large`; defer when full) |
| any | other well-formed notices (`Stop`, `member`, `env`, `withdraw`, …) | not for `U` |
| any | uninterpretable bytes | uninterpretable |

**Sent:**

| Endpoint | Message |
|---|---|
| `r` | `member`; at the end `leave`, `Stop` |
| `scoped[n]` | `call derive`; `call read` (settings); `call <file action>` with `origin` |
| a target's spawn channel | `call task / message / stop / close / refresh / resolve / unresolved`, [new] `steer / configure / inspect`; [new] `Stop` |
| ι | `Respond {iota, request, answer, principal}`; close ι or give our end back through it |
| a resolver | `call check_effect`, `call record_resolution` |
| `closers[n].end` | `call <configured end>` |
| `children[n]`, [new] `conversations[C].ui` | `Stop` |
| [new] `admin_to` | `managed {session, conversation, principal, end}` with the target's `admin` end transferred |
| [new] a target's spawn channel | a stray `admin_end`'s end given back over itself |
| new channels | spawn of a target with `env` and `tools`; [new] spawn of a conversation's Interaction |
| any | `release {below}`, `reply refused(unknown_op | too_large)` (keyed); finally `transfer(e, e)` of every end |

## B.3 State schema

**`SessionState`** (format 6 [now], `state.py:117-143`; [new] format 8: format 7 had these fields with the earlier
control states, `docs/operations/formats.md`):

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `phase` | `Phase` | `open` | session stage; [new] no longer the control state | `take_request` (`end` → `ending`), [new] `LEAVE` (→ `leaving`), `STOP_CHILDREN` (→ `stopping`), `GIVE_BACK` (→ `ended`) | — | `open → ending → leaving → stopping → ended`, never back | — |
| `step` [new] | `JOIN \| SELECT \| HAND_OVER \| RESPOND \| DROP_PROMPTS \| RETIRE \| FILES \| ASK_ENDS \| SPAWN \| RELAY \| SETTLE \| ASK_UNTOLD \| CLOSE_CONVERSATIONS \| STOP_TARGETS \| CLOSE_SERVICES \| ANSWER_END \| LEAVE_TARGETS \| LEAVE \| STOP_CHILDREN \| GIVE_BACK \| ENDED` | `JOIN` | the control state (B.5) | `ctx.enter` in state functions | creation | the `phase` each state requires (B.5 `SELECT`) | — |
| `principal`, `session`, `alias` | `str` | creator | whose session, its id and alias | never | creation | fixed (`check`) | small |
| `r` | `Endpoint \| None` | creator | `U`'s admin end of `R` | K3 (→ None) | creation; None when `R` gives it back | owned while `open`/`ending`; [new] may be None from creation | — |
| `joined` | `bool` | False | [now] `member` sent to `r`; [new] gone: the control state `JOIN` says it | `serve` | — | set once | — |
| `scoped` | `dict[str, Endpoint]` | creator | the session's scoped ends | K3 (removes one whose service gave it back) | creation; given back at `ended` | never duplicated | services |
| `descs` | `dict` | creator | scoped descriptions | never | creation | — | small |
| `children` | `dict[str, Endpoint]` | creator | session executors (parent `U`) | K3 (removes) | creation; each when its end comes back | — | services |
| `closers` | `dict[str, Closer]` | creator | provisioned end calls | `answered` (CLOSER), `CLOSE_SERVICES`, K3, `take_request` (repeat `end`) | creation | — | services |
| `target` | `dict` | creator | target type and init | never | creation | has `type` | small |
| `limits` [new] | dict | creator (from `SP`) | `session_limits` | never | creation | — | small |
| `admin_to` [new] | `Endpoint \| None` | creator | managing party's end | K3 (→ None) | creation; given back at `ended` | only `managed` sent on it | — |
| `delegations` | `list[Delegation]` | `[]` | who may act for `u₀` | `take` (`delegate`, [new] `revoke`) | per admitted input; [new] removed by `revoke` | added only by an admitted input | [new] 32 |
| `lanes` | `dict[str, Lane]` | `{}` | reserved number ranges | lane operations, `take_request` (marks), `drop_lanes` | `reserve`; removed one commit after finished | `start ≤ low ≤ to = start + 1024` | `work_lanes` + control lanes |
| `next_seq` | `int` | 0 | first number never given | `reserve` | — | only grows | — |
| `requests` | `dict[str, Request]` | `{}` | the ingress record | `take_request`, handlers, state steps | admitted input; removed by `release` | status only forward; `digest` fixed; `out` fixed once `done` | `entries` (4,096), `bytes` |
| `conflicts` | `list[str]` | `[]` | numbers that got another request | `take_request`, `release` | removed with their entry | each names an entry | entries |
| `refused`, `settled` | `int` | 0 | inputs not taken; prompts settled | handlers | — | only grow | — |
| `fresh` | `list[str]` | `[]` | marks of what this commit's inputs made | input handlers, K1 (every state, `SELECT` included) | cleared by the first state function after the handlers that made them | empty in every committed state that is not a handler's own intake commit | inputs of a commit |
| `prompts` | `list[Prompt]` | `[]` | mirrored questions | `on_prompt`, `on_resolved`, `on_not_admitted`, K3 (withdraw), `RESPOND`, `DROP_PROMPTS`, `GIVE_BACK` | by `Prompt`; removed by `DROP_PROMPTS` | `pending → resolved \| withdrawn`; `sent` only while a response is dispatched | 64 settled + pending within `bytes` |
| `conversations` | `dict[str, Conversation]` | `{}` | conversations | `SPAWN`, `RELAY`, reply handlers, K3, `RETIRE`, `CLOSE_CONVERSATIONS`, `STOP_TARGETS`, `LEAVE_TARGETS` | spawn; [new] removed once target and Interaction are gone and nothing names it | `open → closing → closed` | `work_lanes`-bounded by entries |
| `handovers` [new] | `list[Handover{end, conversation, to}]` | `[]` | received `admin` ends to pass on (`to = "managed"`) or give back (`to = "stray"`) | `on_admin_end`, `HAND_OVER` | by `admin_end`; removed when transferred | each `end` owned; empty in every commit of `HAND_OVER` | one per message read |
| `spawned` | `list[Endpoint]` | `[]` | targets not yet ended | `SPAWN`, K3, `LEAVE_TARGETS` | spawn; target's end back | — | conversations |
| `effects` | `list[Unresolved]` | `[]` | unsettled effects handed over | `note_effects`, `checked`, `recorded`, `answered`, K3, `SETTLE` | by an answer or [new] `ended`; removed when settled or its resolver's channel closes | ≤ 256 | 256 |
| `untold` | `list[Untold]` | `[]` | targets with `more` to name | `note_effects`, `ASK_UNTOLD`, K3 | — | — | conversations |
| `leftovers` [new] | `dict[C, Any]` | `{}` | what a stopped target reported not cleaned up, published as `conversations[C].ended` with the count of unknown effects (A8) | `on_ended` | removed with its conversation, which an `end` entry naming it keeps | — | 1 KiB per conversation (else `{bytes}`) |
| keyed bookkeeping | `calls`, `links`, `answers`, `next_key`, `strays` | empty | | | | | bounded by requests |

**`Request`** (`state.py:33-53`): `op, by, digest, seq, lane` (fixed at admission); `status` (forward only); `out`
(fixed once done); `key`; `own`; `text`, `input`, `file`, `resolve`, `prompt`, `answer` (what it asks; replaced by
digest and size once dispatched, `user.py:105-112`); `conversation`; `ends` (derived ends for its target, owned; given
to the target or back); `settings` (user settings, or [new] `configure`'s checked fields); [new] `needs: {name:
wanted | asked | ready | failed}`, the pending record of a start's outside requests (`derive:<n>` per scoped end,
`settings`), set by `ASK_ENDS`, advanced by the DERIVE and SETTINGS handlers, cleared by `SPAWN`; [new, A8] `names: [C]`, for
an `end` entry, the conversations its answer named `stopping` (set with the answer; such an entry is settled only once
none of them is `stopping`). Created by an admitted input; removed by `release`. Max: `most(op)` bytes.

**`Conversation`** (`state.py:74-76`; created by `SPAWN`, removed by `RETIRE`):

| Field | Type | Initial | Fact | Changed by | Removed / max |
|---|---|---|---|---|---|
| `end` | `Endpoint \| None` | the spawn channel | `U`'s end of the spawn channel | K3 (→ None when the target's end comes back), `LEAVE_TARGETS` (→ None when given back) | — |
| `status` | `open \| closing \| closed` | `open` | the conversation's stage | `RELAY`, `CLOSE_CONVERSATIONS` (`closing`), CLOSE/TASK reply handlers, K3 (`closed`) | forward only |
| `once` [new] | bool | at spawn | made for a `task` | never | — |
| `stopping` [new] | bool | False | `Stop` sent during `end` | `STOP_TARGETS`, in the commit that sends it | cleared by K3 |
| `left` [new] | bool | False | a second `end` decided to leave the target | the second-`end` handler | cleared when `LEAVE_TARGETS` gives the spawn end back, or by K3 when the target's end came back first (`left ⇒ stopping` kept) |
| `close_out` [new] | `Out \| None` | None | the target's `close` answer, for `cleanup_required` | CLOSE reply handler (bounded to 1 KiB, else `{bytes}`) | with the conversation |
| `ui` [new] | `Endpoint \| None` | its Interaction's parent end | the conversation's Interaction | K3 (→ None when that end comes back) | — |
| `ui_stopped` [new] | bool | False | `Stop` sent on `ui` | `RETIRE`, in the commit that sends it | — |
| `admin_asked` [new] | bool | at spawn: `admin: "separate"` was added | an `admin_end` is expected | the `admin_end` handler (→ False) | — |

Invariant: `stopping ⇒ status = closed ∧ end ≠ None`; `left ⇒ stopping`.

**`Prompt`** (`state.py:56-71`), **`Closer`** (`state.py:79-86`: `end, call, st: held → sent → settled | refused |
uncertain, out, retry`), **`Delegation`** (`to, scope`), **`Unresolved`** (`call_id, conversation, tool, req, end,
asked, decision, unrecorded`), **`Untold`** (`end, conversation`), **`Lane`** (`lanes.py:33-43`), **[new]
`Handover`** (`end, conversation, to`): as in the code, with the invariants above.

## B.4 Handlers

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| §4.2 | input `reserve` | ingress | admitted (R7) | any; work lanes only in `open` | lane id, `at = next_seq`, kind, lane limits (from committed `limits` [new]) | new `Lane`, `next_seq += 1024`, `fresh` mark; a repeat of a live lane: none | consume (refused → `refused += 1`) | none |
| §4.2 | input `lane_close` | ingress | owner or principal | any | lane in the view | `open = false` | consume | none |
| §4.2 | input `release` | ingress | owner or principal | any | `low < below ≤ to`; covered entries settled in the view ([new, A8] an `end` entry only once no conversation in its `names` is `stopping`); no call names them | `low`, `by`; entries and conflict marks under `below` removed | consume | K4 (`drop_lanes`) |
| §3 | input failing JSON / assertion / `Allow` / delegation | ingress | — | any | — | `refused += 1` | consume | none |
| §4.2 | input misplaced, bad `key` | ingress | admitted | any | `placed` fails | `refused += 1` | consume | none |
| §7 | input same `seq`, equal | ingress | admitted | any | digest equal | none | consume | none |
| §7 | input same `seq`, other | ingress | admitted | any | digest differs | `conflicts += seq` | consume | none |
| §9 | input without room | ingress | admitted | any | `room` fails (not the first `end`) | `refused += 1`, lane bit marked | consume | none |
| §8 | input after `end` (not `respond`, not a repeated `end` with refused closers) | ingress | admitted | `ending`… | — | `refused += 1` | consume | none |
| §4.3 | input too large / unrepresentable | ingress | admitted | any | `most(op)` | entry `done`, own `too_large` / `bad_request` | consume | none |
| §4.3 | input `task` | ingress | admitted | `open` | `asked_of`; effects < 256 | entry `accepted` with `text`, `input` | consume | `ASK_ENDS` |
| §4.3 | input `open` | ingress | admitted | `open` | effects < 256 | entry `accepted` | consume | `ASK_ENDS` |
| §4.3 | input `message`, `stop`, `close`, `refresh`, [new] `steer`, `inspect` | ingress | admitted | `open` | conversation known and open (`take_relayed`); `message`/`steer` text or input | entry `accepted` with `conversation`, text; or own `unknown_conversation` / `already_stopped` / `closed` / `bad_request` | consume | `RELAY` |
| §4.3 [new] | input `configure` | ingress | admitted | `open` | as above; each field in `overrides` with its type | entry with `settings`; or own `not_settable: <field>` | consume | `RELAY` |
| §4.3 | input `resolve` | ingress | admitted | `open` | `resolve_request`; effect / conversation | entry with `resolve`, for `relay` (target open) or `settle_effects` (target ended); or own `unknown_effect` / `closed` / `bad_request` | consume | `RELAY` or `SETTLE` |
| §4.3 | input `file` | ingress | principal | `open` | `file_request` | entry with `file` | consume | `FILES` |
| §4.3 | input `respond` | ingress | admitted | any phase | prompt known; `allowed`; `responders` | entry with `prompt`, `answer`; or own `unknown_prompt` / `not_permitted` / `not_responder` | consume | `RESPOND` |
| §3 | input `delegate` | ingress | principal | `open` | `Allow(delegate-to:to)`, scope ⊆ `DELEGABLE` | `delegations += …`, `fresh` mark; own `ok` / `not_permitted` / `bad_request` | consume | none |
| §3 [new] | input `revoke` | ingress | principal | `open` | `to` text, scope ⊆ `DELEGABLE` | delegations of `to` narrowed or removed; own `ok {revoked}` | consume | none |
| §8 | input `end` (first) | ingress | principal | `open` | — | entry `accepted`; `fresh = []`; `phase = ending` ([now] `ctx.enter(ending)`) | consume | `SELECT` → `CLOSE_CONVERSATIONS` |
| §8 | input `end` (again, refused closers) | ingress | principal | `ending` | no `end` entry accepted | entry; refused closers back to `held` | consume | `CLOSE_SERVICES` |
| §8 [new] | input `end` (again, `stopping` conversations) | ingress | principal | `ending` | a conversation `stopping` | entry; those conversations `left = true` (to give our spawn end back) | consume | `LEAVE_TARGETS` |
| §8 [new, A8] | input `end` (again, an outcome to report) | ingress | principal | `ending` | a conversation named `stopping` by an earlier `end` has since ended (`leftovers[C]` or its end came back) | entry (answered by `ANSWER_END` with that outcome) | consume | `ANSWER_END` |
| §4.3 | input, unknown `op` | ingress | admitted | any | — | entry `done`, own `bad_request` [now] / `unknown_op` [new] | consume | none |
| §4.4 | `Prompt` | a new ι | the asker (Interaction) | any | not a second prompt on ι; room beyond headroom | `prompts += Prompt(…, allowed from the view)`; [new] in `stopping` or `ended`: the prompt is added `withdrawn` (nobody can answer it any more), no room needed | consume; defer while no room (only in `open`, `ending`, `leaving`), until an answer arrives or entries are released; a second prompt on ι → `strays` | the phase's function: `respond`, or [new] giving ι back (`stop_own`, `ended`) |
| §4.3 | `Resolved` | ι | the service | any | names ι and its prompt | prompt `resolved`; the named dispatched response `done ok {answer, by}` | consume (unnamed → `strays`) | `DROP_PROMPTS` |
| §4.3 | `NotAdmitted` | ι | the service | any | as above | the named response `done refused(why)`; `prompt.sent = None` | consume | `RESPOND` |
| §4.4 | our own `Respond`, returned unread | ι (both ends ours) | — | any | its prompt held | [now] none | [now] defer while its prompt is held (gap, A.9); [new] consume, nothing resolved | [new] K3 (withdraw) |
| §4.4 | `reply` DERIVE | scoped end | the called end | any | keyed match | `r.ends[n] = end` (owned) or None; [new] `needs[derive:n]` → `ready` or `failed` | consume | `SPAWN` |
| §4.4 | `reply` SETTINGS | Workspace end | as above | any | keyed match | `r.settings = user_settings(…)`; [new] `needs[settings]` → `ready` or `failed` | consume | `SPAWN` |
| §4.3 | `reply` TASK, CONVERSATION, FILE | spawn channel / Workspace end | as above | any | keyed match | entry `done` with `out`, or own `result_too_large` ([new] `ok {result_too_large}`); `close` → conversation `closed`; `resolve` `ok` → effect removed; [new] `task` → `once` conversation `closed`; effects and resolver ends noted (`note_effects`) | consume | `SELECT` |
| §8 | `reply` CLOSE | spawn channel | as above | `ending` | keyed match | conversation `closed`; [new] `close_out = out` (bounded) for `cleanup_required`; effects noted | consume | `SELECT` (`STOP_TARGETS`, `ANSWER_END`) |
| README §1 | our own `call`, returned unread (the target's end came back first) | spawn channel (both ends ours) | — | any | matches a call of ours (`keyed.py:154-156`) | settled; a relayed request or `task` → entry `done`, own `closed`; CLOSE → `close_out` stays None (the target's end came back: confirmed, not in `cleanup_required`); UNTOLD → its `untold` removed | consume | K3 closes the channel |
| §8 | `reply` CLOSER | closer end | as above | `ending` | keyed match | `st`, `out`, `retry` | consume | `ANSWER_END` |
| §6 | `reply` CHECK | resolver | as above | any | keyed match | `checked`: own `ok {resolution}` (the decision) or refusal; effect removed on `already_resolved` | consume | `SETTLE` |
| §6 | `reply` RECORD | resolver | as above | any | keyed match | effect removed, or `unrecorded` | consume | none |
| §4.4 | `reply` UNTOLD | spawn channel | as above | any | keyed match | effects noted | consume | `SETTLE` |
| README §8a | `reply` to no call / another request | any | — | any | no match | `strays += 1` | consume | none |
| §4.4 [new] | `admin_end {end}` | spawn channel of `C` | the target | any | end owned; `C.admin_asked` and `admin_to` held | `handovers += Handover(end, C, "managed")`; `admin_asked = false`; otherwise `Handover(end, C, "stray")`, `strays += 1` | consume | `HAND_OVER` |
| §4.4 [new] | `ended {unknown?, resolvers?, more?, leftovers}` | spawn channel | the target | `ending` (any) | `C` known | effects and resolver ends noted as for an answer (README §5 shape); `leftovers[C]` recorded (bounded), published in the conversation's record as `ended {leftovers, unknown, more?}` (A8) | consume (unknown `C` → `strays`) | `ANSWER_END` |
| README §1 | `call` | any | — | any | too large / `unknown_op` | `answers += …` | consume; defer when full, until `tend` has sent answers | K |
| README §8a | other well-formed notice | any | — | any | no handler | [now] deferred with no condition (`keyed.py:187-191`); [new] `strays += 1` | [now] defer (gap); [new] consume | none |
| README §8a | uninterpretable bytes | any | — | any | — | `strays += 1` | consume | none |

No handler sends, transfers, closes or spawns, and [new] none enters a control state: the first `end` sets `phase =
ending`, which `SELECT` reads.

## B.5 State functions

[now] `serve` (`open`, `user.py:590-607`) runs thirteen work steps: returned ends, hand-over, conversation clean-up,
lanes, prompts, files, deriving ends, spawning targets, relaying, settling effects; `end` (`ending`,
`user.py:609-627`) runs them all and adds closing conversations, `Stop`s, closers, the `end` answer and leaving;
`leave` and `stop_own` run a prompt-only part of them. One activation carries many outside responsibilities, and both
halves of a conversation's start (derive, then spawn), so its recovery depends on where inside that chain it was lost.

[new, README §8a] **The control field is `step`; one state per responsibility.** The committed `phase` (`open → ending →
leaving → stopping → ended`, forward only) is no longer the control state: it says how far the session has gone, the
fact handlers and `SELECT` read, and is changed only where B.3 says. `SELECT` is a selector. Every state, `SELECT`
included, begins with K; no state exists only to run it. Each state starts outside requests only for its own
responsibility, and `SELECT` starts none; independent requests (the derives of one start, the
calls of several requests) are sent together, their progress kept as pending records (`Request.needs`, `status`,
`Conversation` flags, `Closer.st`, keyed `calls`), and a request that needs another's answer (spawning a target needs
its derived ends) is sent by another state in a later activation.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `JOIN` | join the session's Registry (SEL5.4) | creation | `member` on `r` | `SELECT` |
| `SELECT` | selector: K, then enter the state that has work | — | K's only (replies, `release`; closes) | the states below; rests when none has work |
| `HAND_OVER` | pass each received `admin` end on, or back | `handovers` (H `admin_end`) | `managed` with the end; strays back | `SELECT` |
| `RESPOND` | dispatch the first accepted response of each pending prompt | `respond` entries, pending prompts | `Respond` on ι | `SELECT` |
| `DROP_PROMPTS` | retire settled prompts beyond the kept ones | settled prompts no response names | ι closed or given back | `SELECT` |
| `RETIRE` | retire a conversation: stop its Interaction once its target is gone; remove it once both are gone and nothing names it | target end back | `Stop` on `ui` | `SELECT` |
| `FILES` | carry out `file` requests through the Workspace end | accepted `file` entries | Workspace calls (`FILE`) | `SELECT` |
| `ASK_ENDS` | obtain what a new target needs: derived ends and the settings file | accepted `task`/`open`; `needs` `wanted` | `derive` (`DERIVE`), settings `read` (`SETTINGS`), together | `SELECT` |
| `SPAWN` | start the target (Agent start) and its Interaction | a `making` entry with no `need` `asked` | spawns, transfers; `call task` | `SELECT` |
| `RELAY` | relay requests to a conversation's target | accepted relayed entries | `call message / stop / close / refresh / resolve / steer / configure / inspect` | `SELECT` |
| `SETTLE` | settle effects handed over by targets that ended | accepted `resolve` of an owned effect; decided effects | `check_effect`, `record_resolution` | `SELECT` |
| `ASK_UNTOLD` | ask an ended target for the effects it has not named yet | `untold`, with room | `unresolved` | `SELECT` |
| `CLOSE_CONVERSATIONS` | ask every open conversation's target to close | `phase = ending`, an open conversation | `call close` | `SELECT` |
| `STOP_TARGETS` | ask a target that answered `close` but holds its ends to end | `phase = ending` | `Stop` on the spawn channel | `SELECT` |
| `CLOSE_SERVICES` | tell each provisioned service its end call | `end` accepted, nothing running, a closer `held` | `call <end>` per closer | `SELECT` |
| `ANSWER_END` | answer `end` | `end` accepted, nothing running, every closer settled | nothing (the entry's answer) | `SELECT` |
| `LEAVE_TARGETS` | give our spawn end back over a target a later `end` left | a `left` conversation | `transfer(e, e)` | `SELECT` |
| `LEAVE` | leave the Registry and stop it | `phase = ending`, nothing left | `leave`, `Stop` on `r` | `SELECT` (`phase = leaving`) |
| `STOP_CHILDREN` | stop the session children | `phase = leaving`, `r` given back | `Stop` per child | `SELECT` (`phase = stopping`) |
| `GIVE_BACK` | withdraw what nobody can answer and give every end back | `phase = stopping`, no child, no response dispatched, `quiet` | own answers; every end | `ENDED` |
| `ENDED` | terminate | no end in view | late ι given back | — |

**Bookkeeping K** (a helper at the top of every state, `SELECT` included; it starts no request to another executor and
no outside effect: it sends only answers already decided and `release`, and closes or gives back ends that came back):
K1 `fresh = []` and revocations applied to the delegations (pure); if the state is above 1/16 of a payload,
**commit** (inputs apart from sends). K2 `tend`: owed answers, `release` (`send_answers` may **commit** per batch).
K3 returned ends [new as a stated step; today `close_returned` with the `closed()` callback, `user.py:663-671`]: for
each end `U` holds whose other end has come back with nothing unread, close the channel and clear the one field that
names it: `r` → None; `children[n]` removed; a target's spawn end → removed from `spawned`, its conversation `closed`
with `end = None`, `stopping = false`, `left = false`, and every `untold` of it removed; `conversations[C].ui` → None;
a resolver end → each effect it settles removed (README §5: the duty is the operator's once its resolver is gone) and
listed in no `untold`; a closer's end → `st = refused`, `out = refused("returned")` if not settled; a scoped end →
removed from `scoped` (a `file` then answers own `no_files`); `admin_to` → None (a `Handover` to `managed` then becomes
a `stray`); a pending prompt whose ι is wholly ours with nothing unread → `withdrawn` (R4: the asker gave its end
back). The closes and the field changes are in one commit: the state's next marked commit, or its final one. K4
`drop_lanes`: finished lanes marked `over`, **commit**, then removed. Recovery: lost before a K commit, nothing of it is
committed, the ends are still in view, and the step is done again.

**`SELECT`** (selector)
1. **Meaning:** choose the one state that has work.
2. **Precondition:** handlers of this activation have run.
3. **Guards:** K first (a pending prompt whose ι came back is K3's); then, in priority order: (1) `handovers` →
   `HAND_OVER`; (2) a pending prompt with nothing sent
   and an accepted response for it → `RESPOND`; (3) settled prompts beyond the kept ones that no response names →
   `DROP_PROMPTS`. With `phase ∈ {open, ending}`: (4) a conversation with `end = None`, `ui` set and not `ui_stopped`,
   or `closed` with `end = None`, `ui = None` and named by no entry or effect → `RETIRE`; (5) an accepted `file` →
   `FILES`; (6) (`r` owned or none configured) an accepted `task`/`open`, or a `making` entry with a need `wanted` →
   `ASK_ENDS`; (7) a `making` entry with no need `wanted` or `asked` → `SPAWN`; (8) an accepted relayed entry →
   `RELAY`; (9) an accepted `resolve` whose effect `U` owns and has not asked, or a decided effect not recorded with
   no `RECORD` out → `SETTLE`; (10) `untold`, with room → `ASK_UNTOLD`. With `phase = ending`: (11) an `open`
   conversation (a running `once` one included) → `CLOSE_CONVERSATIONS`; (12) a conversation `closed` with `end ≠
   None`, not `stopping`, no call out on it → `STOP_TARGETS`; (13) `end` accepted, nothing running (B.5 `running`),
   a closer `held` → `CLOSE_SERVICES`; (14) `end` accepted, nothing running, every closer settled → `ANSWER_END`; (15)
   a conversation with `left`, no `end` entry accepted, no call out on it → `LEAVE_TARGETS`; (16) no request, no
   spawned target, nothing untold, no handover, `quiet`, every conversation closed with `ui = None` → `LEAVE`. With
   `phase = leaving`: (17) `r` given back (not owned) → `STOP_CHILDREN`. With `phase = stopping`: (18) no child, no
   response `dispatched` (its `Resolved` or `NotAdmitted` still to come), `quiet` → `GIVE_BACK`.
4. **Private state:** reads all; changes `step` and K's records (K1 clears `fresh`, the marks of this commit's own
   intake, R0: they must not outlive the commit that made them; no decision).
5.–6. **Channel and backend operations:** K only; no request.
7. **Commits:** K's; then the `enter` (with K's last commit when it has one).
8. **Next control state:** as chosen.
9. **Rest:** none holds: nothing accepted to carry out, no call to send, no prompt to send, no handover, or waiting
   for answers, the target's ends or releases. K's commits stand; with nothing of K's the activation makes no commit
   (`U` takes external inputs, so it makes no empty commit, sdk.md §4.3).
10. **Recovery:** lost before a K commit: K is done again; nothing else to redo.

**`JOIN`** (initial): (1) join `R` as its environment (SEL5.4). (2) Creation. (3) K; `r` owned → `member` on `r`.
(4) None ([new]: `joined` is gone; the control state says it). (5) `member`. (6) None. (7) One commit with
`ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Lost before the commit: `member` not sent; sent again once.

**`HAND_OVER`** [new]: (1) Pass each received `admin` end on unused, or back. (2) `handovers` not empty. (3) K; each
`Handover`. (4) `handovers` emptied. (5) `managed` → `transfer(end, admin_to)` and `managed {session, C, principal,
end}` on `admin_to`; `stray` (or `admin_to` gone) → `transfer(end, end)`. (6) None. (7) One commit with
`ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Lost before the commit: the ends are still owned and recorded;
passed on once. After: the end is with the managing party and gone from `handovers`.

**`RESPOND`**: (1) R2, R3: for each pending prompt one `Respond`, the first accepted response's, with its responder;
the next only if the service refuses it. (2) As `SELECT` (2). (3) K; per pending prompt with nothing sent and ι held,
the first accepted `respond` (by `seq`). (4) `prompt.sent`, the entry `dispatched`. (5) `Respond {iota, request,
answer, principal}` on ι. (6) None. (7) One commit per prompt (the send with its record); the last with
`ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Lost before a prompt's commit: nothing sent; sent again once.
Taken in every phase (responses are taken in every phase, §8; a session-wide Interaction, a child, may still ask).

**`DROP_PROMPTS`**: (1) R5: a settled prompt no unreleased response names, outside the last `settled_prompts` (within
half the bytes headroom, always the last one), goes, and ι with it. (2) As `SELECT` (3). (3) K; each such prompt.
(4) `prompts`. (5) ι closed when wholly ours with nothing unread, or `U`'s end given back through ι; a prompt with
something unread on ι stays. (6) None. (7) One commit with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests.
(10) Lost before the commit: done again.

**`RETIRE`** [new]: (1) Retire conversations. (2) As `SELECT` (4). (3) K; each such conversation. (4) `ui_stopped`;
`conversations`, `leftovers`. (5) `Stop` on `ui` for a conversation whose target's end is back (`end = None`) and whose
Interaction is not yet stopped, `ui_stopped = true`; a conversation `closed` with `end = None`, `ui = None` and named
by no entry or effect → removed with its `leftovers`. (6) None. (7) One commit with `ctx.enter(SELECT)`. (8) `SELECT`.
(9) Never rests. (10) Each `Stop` recorded (`ui_stopped`) in the commit that sends it: sent once.

**`FILES`**: (1) A file of the session's workspace scope, through the session's own end: the Workspace answers within
the principal's scope only. (2) An accepted `file`. (3) K; per accepted `file`, by `seq`: no Workspace end → own
`no_files`; a read with no room for its answer → waits while another read is out, else own `quota`; else send.
(4) The entry `dispatched`, its `file` replaced by its digest. (5) `call` to the Workspace end with `origin` (`FILE`).
(6) None. (7) One commit per request; the last with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests.
(10) Lost before a request's commit: not sent; sent again once.

**`ASK_ENDS`** (first half of starting a conversation)
1. **Meaning:** obtain what a new target needs: a new end of each scoped service (`derive`, or its `lend` call) and the
   user's settings file.
2. **Precondition:** `r` owned or none configured; an accepted `task`/`open`, or a `making` entry with a need `wanted`.
3. **Guards:** K; each accepted `task`/`open` becomes `making` with its `needs`: `derive:<n>` per owned scoped end,
   `settings` when a settings path and a Workspace end exist, each `wanted`; then every `wanted` need of every
   `making` entry.
4. **State:** `Request.status`, `Request.needs` (`wanted` → `asked`), keyed `calls`.
5. **Channels:** `derive` per scoped end (`DERIVE`), `read` of the settings file (`SETTINGS`), all sent together.
6. **Backend:** none.
7. **Commits:** paced commits (`paced`), each holding its sends with their `asked` records; the last with
   `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. The answers are recorded by the DERIVE and SETTINGS handlers (`ready` with the end or the
   settings, `failed`); `SPAWN` acts on them in a later activation.
9. **Rest:** never.
10. **Recovery:** lost before a commit: those needs are still `wanted`, nothing sent; asked again once. After: each
    need `asked` once; its answer is read later.

**`SPAWN`** (Agent start; second half)
1. **Meaning:** start the conversation's target with the ends that came, and its Interaction.
2. **Precondition:** a `making` entry with no need `wanted` or `asked` (every derive and settings answer recorded).
3. **Guards:** K; each such entry, by `seq`: the target's descriptor refuses the initialization (with `admin:
   "separate"` if configured and `admin_to` held, else without) → derived ends given back over themselves, own
   `bad_target`; else start it.
4. **State:** `spawned`, `conversations[C] = Conversation(end, once = (op == task), ui, admin_asked)`, `Request`
   (`conversation`; `open` → own `ok {conversation}`; `task` → `dispatched`, text and input replaced by digests),
   `needs` cleared.
5. **Channels:** spawn the conversation's Interaction (its parent end `ui`); spawn the target with `env` (a duplicate
   of `r`, when held), `tools` (the ready derived ends, and a duplicate of the Interaction as `tools.interaction`),
   the settings and [new] `admin: "separate"` where configured; transfer `env` and `tools` to it; a `task` → `call
   task` (`TASK`).
6. **Backend:** the target's descriptor (`packages.initial_payload`, `takes`), a pure read of the package set.
7. **Commits:** one per entry, alone: the spawns, transfers, the conversation and the entry's answer or call; the last
   with `ctx.enter(SELECT)`.
8. **Next:** `SELECT`. 9. **Rest:** never.
10. **Recovery:** lost before an entry's commit: nothing spawned; spawned again from the same needs. After: the target
    exists with its task and the entry is `dispatched` or answered (never spawned twice).

**`RELAY`**: (1) Relay a conversation's request to its target; answered with its answer. (2) An accepted relayed
entry. (3) K; per entry by `seq`: a `resolve` whose conversation is gone is `SETTLE`'s (skipped); the conversation not
open or its target not there → own `closed`; else send. (4) `close` marks the conversation `closing`; the entry
`dispatched`, its text, input and resolve replaced by digests. (5) `call` to the target with `{op, …}` (`message`/
`steer` text and input; `configure` the checked `settings`; `resolve` with who decides) (`CONVERSATION`). (6) None.
(7) One commit per entry; the last with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Lost before an
entry's commit: not sent; sent again once.

**`SETTLE`**: (1) Settle an effect a target handed over and whose target ended. (2) As `SELECT` (9). (3) K; each
accepted `resolve` whose effect `U` owns: already decided → own `already_resolved`; its resolver gone → own `closed`;
not yet asked → ask; then each decided effect not recorded with no `RECORD` out. (4) `Unresolved.asked`; keyed
`calls`. (5) `check_effect` through the effect's resolver (`CHECK`); `record_resolution` with the decision
(`RECORD`); sent together (different effects). (6) None. (7) One commit per send (with its record); the last with
`ctx.enter(SELECT)`. (8) `SELECT`. The `record_resolution` of an effect needs its `check_effect` answer, recorded by
its handler (`decision`), so it is sent in a later activation. (9) Never rests. (10) Lost before a commit: not sent;
sent again once.

**`ASK_UNTOLD`**: (1) Ask a target that ended with `more: true` for the effects it has not named. (2) `untold` not
empty, with room for an answer. (3) K; while room: pop the first `untold`. (4) `untold`. (5) `unresolved` on its end
(`UNTOLD`), if there. (6) None. (7) One commit per ask; the last with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never
rests. (10) Lost before a commit: still in `untold`; asked again once.

**`CLOSE_CONVERSATIONS`**: (1) Ask every open conversation's target to close (§4.4), a running `once` one included (it
answers the `task` and the `close`; if it ends first, the `close` comes back unread, B.4). (2) `phase = ending`; an
open conversation. (3) K; each open conversation: target there → `close`, `closing`; else `closed`. (4)
`conversations[C].status`. (5) `call close` per conversation (`CLOSE`), together. (6) None. (7) Paced commits, each
with its `closing` records; the last with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Each `close`
recorded (`closing`) in the commit that sends it: sent once.

**`STOP_TARGETS`** [new]: (1) A target that answered `close` and still holds its ends is asked to end. (2) As `SELECT`
(12). (3) K; each such conversation. (4) `stopping = true`. (5) `Stop` on its spawn channel. (6) None. (7) One commit
with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Recorded with its send: sent once.

**`CLOSE_SERVICES`**: (1) Each provisioned service's configured end call (a Sandbox's `dispose`). (2) As `SELECT`
(13). (3) K; each `held` closer: its end owned → send; else `st = refused`, `out = refused(not_held)`, `retry =
false`. (4) `closers[n].st`. (5) `call <end>` per closer (`CLOSER`), together. (6) None. (7) Paced commits with the
`st = sent` records; the last with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Each call recorded
(`st = sent`) in the commit that sends it: sent once. A second `end` puts refused closers back to `held` (B.4); an
`uncertain` one is not asked again.

**`ANSWER_END`**: (1) Answer the accepted `end`. (2) As `SELECT` (14). (3) K; then act. (4) The `end` entry `done` with
`ok {cleanup_required: {services?, conversations?: {C: close_out | "stopping" | "left" | {ended: {leftovers,
unknown}}}}}` naming each closer not settled `ok`, each conversation whose `close_out` is not `ok`, each `stopping`
one, [new, A8] each one an earlier `end` named `stopping` that has since ended (`ended`, from `leftovers[C]`) or that
this `end` leaves (`"left"`) ([now] services only); the entry's `names` set to the `stopping` ones. (5)–(6) None.
(7) One commit with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) The answer is in the entry once
committed; decided again from the same state before.

**`LEAVE_TARGETS`** [new]: (1) Give our spawn end back over a target a later `end` decided to leave. (2) As `SELECT`
(15). (3) K; each such conversation. (4) `end = None`, removed from `spawned`, `left = stopping = false`. (5)
`transfer(e, e)` of the spawn end. (6) None. (7) One commit (the give-back with the field changes) with
`ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Given back in the commit that sets `end = None`: never twice.

**`LEAVE`**: (1) Leave `R` and stop it. (2) As `SELECT` (16). (3) K; then act. (4) `phase = leaving`. (5) `leave`,
`Stop` on `r` (when held). (6) None. (7) One commit with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests. (10) Lost
before the commit: done again; after: sent once (`phase` says so).

**`STOP_CHILDREN`** (was `leave`, `leaving`, `user.py:629-636`): (1) Stop the session's children once `R` has given
`r` back. (2) `phase = leaving`; `r` not owned (K3 set it None). (3) K; each child still there. (4) `phase =
stopping`. (5) `Stop` per child. (6) None. (7) One commit with `ctx.enter(SELECT)`. (8) `SELECT`. (9) Never rests; the
wait for `r` is `SELECT`'s rest. (10) Lost before the commit: done again; after: children have `Stop` once.

**`GIVE_BACK`** (was `stop_own`, `stopping`, `user.py:638-643`): (1) Give everything back once the children have
ended. (2) As `SELECT` (18). (3) K; then act. (4) `phase = ended`; every prompt not settled → `withdrawn`; every `respond` still
`accepted` → own `unknown_prompt`. (5) Each withdrawn prompt's ι given back over itself, and `transfer(e, e)` of every
end. (6) None. (7) One commit with `ctx.enter(ENDED)`, holding the withdrawals, the own answers and the transfers.
(8) `ENDED`. (9) Never rests; the wait for children and dispatched responses is `SELECT`'s rest. (10) Lost before:
again; after: every end given back.

**`ENDED`** (`user.py:645-648`): (1) terminate; (2) every end given back; (3) no end in view; (4) `prompts`; (5) [new]
a ι that arrived after `GIVE_BACK` (its prompt recorded `withdrawn` by the handler) is given back over itself; then
`terminate`, in the first commit of an activation with no end in view; (6) none; (7) the terminating commit, or the
commit of the give-back; (8) —; (9) rest while ends are still to be closed by their holders; (10) lost before → done
again in the next activation.

`running` (a pure function, as today): a conversation not `closed`, or a request other than `end`
not settled for release (a `respond` only while `dispatched`). A `stopping` target is not running: `ANSWER_END` names
it.

## B.6 Backend interface

None. Read outside committed state: `authz.verify_assertion` and `authz.allow` (input handler, `user.py:137-147`);
**[now]** `session_limits` from the Worker's configuration in handlers (`lanes.py:55-65`, `user.py:224-228`): two
Workers with different values decide the same input differently; **[new]** committed `limits` only. The stream of
inference deltas lives in the gateway's memory, written by Model Workers (`gateway.py:546`, `:597`), never in a
commit. Nothing outside decides `U`'s control state, its messages, any widening of an end's authority, or when it
commits.

## B.7 Lifetime, clean-up and trust boundaries

- **Session (`U`):** from its spawn to `terminate` (`ended`, no end). Independent of `SP`'s record.
- **Conversation:** created by `SPAWN` (spawn of target and, [new], Interaction); `closing` on `close`; `closed`
  when the `close`/`task` answer comes or the target's end comes back (K3); [new] its Interaction is sent
  `Stop` once the target's end has come back, and `ui` is cleared when the Interaction's end comes back; removed
  only after both, and when no entry (`conversation`) and no effect names it. A `stopping` conversation stays until
  its target ends or a second `end` leaves it.
- **Task:** the entry; `accepted → making → dispatched → done`; removed by `release` once settled and no call names
  it. Its `once` conversation lives by the rule above, independently of the entry's release.
- **Other records:** prompts by `DROP_PROMPTS` (last 64 settled kept); effects until settled or their resolver's
  channel closes; `handovers` [new] until the next `HAND_OVER`; delegations by `revoke` [new], at most 32;
  lanes one commit after finished.
- **Trust boundaries:** Part I §9; the gateway's filter is outside the model.

## B.8 Traces

- **Normal task.** input `task` → `accepted` → `ASK_ENDS`: `making`, `derive(workspace)`, `derive(auth)`, `read
  settings` sent together, `needs` asked, commit → answers (`needs` ready) → `SPAWN`, commit: spawn `std.agent` (+ [new] its Interaction), `call task`, `dispatched` → reply `ok {text}` →
  `done` → client reads → `release` → entry gone; target returns its ends → channel closed; [new] Interaction stopped
  → conversation removed.
- **Refused.** `message {C}` for an unknown `C` → `done`, own `refused(unknown_conversation)`, with the input.
- **Target refused.** a target whose descriptor lacks `tools` → `SPAWN` gives the derived ends back → own
  `refused(bad_target)`.
- **Administration [new].** the target sends `admin_end {e}` → handler records `Handover(e, C, managed)` →
  `HAND_OVER`: `e` transferred to `admin_to` with `managed {…}`; `U` keeps nothing.
- **Partly failed end.** `end` → `CLOSE_CONVERSATIONS`: `closing` → all `closed` → `CLOSE_SERVICES`: `dispose` to
  the Sandbox closer answers `uncertain` → `ANSWER_END`: `end` answered `ok {cleanup_required: {sandbox: {uncertain: …}}}`; a later `end` does not ask again
  (only refused ones are, `user.py:302-304`).
- **Stopped.** `stop {C}` (control lane) → relayed → the target answers `ok` → the turn ends; the conversation stays.
  [new] A target answers `close` and stays → `Stop` → its `ended` notice lists `leftovers` and resolvers → noted.
- **Ending result after `end` [new, A8].** `end` → `C` answered `close` and stays → `Stop`; `end` answered `ok
  {cleanup_required: {conversations: {C: "stopping"}}}`, entry `names: [C]` → client's `release` of it is not applied
  (not settled) → the target sends `ended {leftovers: {sandbox: …}}` → `leftovers[C]` and `conversations[C].ended`
  published → the target gives its ends back → the `end` entry is settled; the client looks the conversation up,
  or sends `end` again and reads `{C: {ended: …}}`, then releases → conversation removed → `LEAVE`: `leaving`.
- **Recovered effect.** a target answers `close` with `ok {unknown: [{call_id: x, what: {tool: …}}], resolvers: [{ep,
  calls: [x]}]}` ([now] `uncertain: [{call_id: x}]`) → `U` lists `x` with its resolver → target ends → `resolve
  {call_id: x, disposition: happened}` → `check_effect` → allowed → own `ok {resolution}` → `record_resolution` →
  `ok` → `x` leaves the list.
- **Recovered Worker.** lost after `SPAWN`'s commit → the next activation finds the entry `dispatched`; no second
  target. Lost after `ASK_ENDS`'s commit → `needs` asked; the answers are read and `SPAWN` runs; no derive is sent
  twice.
- **[new] Unknown op.** `inspect {C}` to a target without it → relayed → `refused(unknown_op)` → the request's result.

## B.9 [now] versus [new], and gaps found in the code

| # | [now] | [new] |
|---|---|---|
| 1 | `steer`, `configure`, `inspect` are `bad_request` (`user.py:349`) | relayed; the target may answer `unknown_op` |
| 2 | no `configure`; only the settings file applies `overrides` (`user.py:177-190`) | `configure` checked against `overrides`, `not_settable` |
| 3 | a running `task` has no conversation (`user.py:819-823`) | `Conversation(once=True)` |
| 4 | an unknown op is `bad_request` | `unknown_op` |
| 5 | `result_too_large` is `refused` (`user.py:512-513`) | own `ok {result_too_large: {bytes}}` |
| 6 | `close` answered by anything marks `closed`; the session may wait for ever (`user.py:496-497`) | `cleanup_required.conversations`; `Stop`; a second `end` leaves it |
| 7 | control lane: `respond, stop, close, end, resolve` (`lanes.py:29`, `client.py:22`) | plus `steer`, `inspect` (both places, and `lanes.kind_of`) |
| 8 | `DELEGABLE` (`user.py:69`) | plus `steer`, `configure`, `inspect` |
| 9 | target contract only in `building-on-sel.md` | §4.4 |
| 10 | no committed progress | `inspect` → `ok {progress}` |
| 11 | lists do not all say when cut | every list states it (README §7) |
| 12 | format 6 | format 8 (`once`, `stopping`, `left`, `close_out`, `ui`, `ui_stopped`, `admin_asked`, `limits`, `admin_to`, `handovers`, `leftovers`); old format refused (`docs/operations/formats.md`) |
| 13 | older unknown-effects form (`user.py:528-557`) | README §5's `unknown`, `resolvers`, `more: bool`; `call_id: null` listed as the operator's |
| 14 | `respond` passes any `answer` (`user.py:701-714`) | `{choice, note?}`; `bad_answer`, `too_long` |
| 15 | `session_limits` from the Worker (`lanes.py:61`, `user.py:227`) | committed `limits` |
| 16 | closed conversations stay (`user.py:497`, `:519`) | removed by B.7 |
| 17 | no `revoke` | `revoke` |
| 18 | no target without `r` (`user.py:777-778`) | `r` optional |
| 19 | one Interaction per session (`provider.py:18,228`) | one per conversation |
| 20 | no `admin` end for targets | `admin_end` recorded by a handler, passed on by `HAND_OVER` |
| 21 | `end` calls `serve` (`user.py:612`) | [superseded by 23] the steps are a plain helper `work`, called by both state functions |
| 22 | — | a stopped target's ending result in `conversations[C].ended` and in later `end`s' `cleanup_required`; an `end` entry naming `stopping` conversations settled only once they end or are left (decision A8, 28 December) |
| 23 | `serve`/`end` run thirteen work steps and the ending steps in one activation (`user.py:590-627`); `leave`, `stop_own` run part of them | control field `step`, one state per responsibility (B.5): `JOIN`, `SELECT` (a selector, running K), `HAND_OVER`, `RESPOND`, `DROP_PROMPTS`, `RETIRE`, `FILES`, `ASK_ENDS`, `SPAWN`, `RELAY`, `SETTLE`, `ASK_UNTOLD`, `CLOSE_CONVERSATIONS`, `STOP_TARGETS`, `CLOSE_SERVICES`, `ANSWER_END`, `LEAVE_TARGETS`, `LEAVE`, `STOP_CHILDREN`, `GIVE_BACK`, `ENDED`; `phase` only the stage; `Request.needs` the start's pending record; `joined` gone (README §8a, 26 December) |

**Where Part I's [now] statements are in the code** (moved out of Part I; `provider.py` is the Session Provider's):
- §1: `provider.py:227-228`.
- §2: `provider.py:128-129`, `gateway.py:60-75`, `keyed.py:94, :158`, `provider.py:230-231`, `provider.py:187-190`, `provider.py:223-226`, `provider.py:227-229`, `provider.py:221-222`, `gateway.py:54-57`, `user.py:804-805`.
- §3: `provider.py:148-157`, `provider.py:158`, `user.py:137-147`, `user.py:69, :392-403`.
- §4.1: `provider.py:125`, `provider.py:95-120, :135-137`, `gateway.py:219-246`.
- §4.2: `state.py:26-30`, `user.py:246-254`, `user.py:405-409`, `lanes.py:142-185`, `lanes.py:29`, `user.py:269-314`, `user.py:308`, `gateway.py:54-57`.
- §4.3: `user.py:72-73`, `user.py:349`, `user.py:819-823, :361-367`, `user.py:517-519`, `user.py:849-866`, `user.py:177-190`, `user.py:317-318`, `user.py:333-334`, `user.py:841-843`.
- §4.4: `user.py:801-806`, `user.py:777-778`, `user.py:539`, `user.py:663-671`, `provider.py:18,228`, `user.py:212-221, :793-824`, `user.py:528-557`.
- §5: `provider.py:149-152`, `provider.py:155-157`, `provider.py:158`, `provider.py:168-171`, `user.py:510-513`, `user.py:523-524`.
- §7: `user.py:650-653`, `user.py:298-301`, `user.py:70`, `lanes.py:188-206`, `lanes.py:9-14`, `crates/entelia-engine/src/external/exposures.rs:17-36`, `std/src/entelia_std/authz.py:63-64`.
- §9: `lanes.py:45-65`, `user.py:76`, `user.py:75`, `state.py:174-177`, `lanes.py:99-107`, `lanes.py:55-65`, `user.py:224-228`, `gateway.py:60-75`, `provider.py:149-152`.

Documents that disagree with the code [now], to fix with this change:
- `master-plan.md` C.4.11 and `programs.md` §7.2 give request stages `accepted → deriving → ready → dispatched → done`;
  the code has `accepted → making → dispatched → done` (`state.py:26-30`). `user-api.md` §3 lists `deriving, ready,
  reading` in one table and omits `making` from the status list, though the gateway shows it (`gateway.py:71`).
- `programs.md` §7.2 says `σ ⊆ {task, respond}`; the code allows eleven operations (`user.py:69`).
- `agent.md` §8 says a conversation's id is its `open` request's key; the code uses the spawn channel's name
  (`user.py:818`, `state.py:146-150`).

**Gaps found in the code:**
- A running `task` cannot be stopped, steered or inspected (`user.py:819-823`).
- `close` answered with anything marks `closed` (`user.py:496-497`); a target that then does not end keeps `end` from
  reaching `leaving` (`user.py:623`); `U` sends no `Stop`.
- `refused("result_too_large")` after a dispatch says "nothing changed" about a request carried out (`user.py:512-513`).
- Handlers depend on the Worker's `session_limits` and policy (`lanes.py:61`, `user.py:227`); `on_prompt` and
  `drop_prompts` too (`user.py:419`, `:722`, `settled_prompts()` at `:229-235`).
- `U` keeps every closed conversation (`user.py:497`); a delegation cannot be revoked (`user.py:401`).
- `CONTROL` is defined twice, in `lanes.py:29` and `client.py:22`; they must change together.
- **New:** `on_respond` (`user.py:463-468`) defers our returned `Respond` while its prompt is held, but `withdraw` and
  `drop_prompts` act only when nothing is unread on ι (`whole`, `user.py:687-692`, `:728-733`): if the service can
  give its end of ι back with our `Respond` unread, the prompt is never withdrawn and the message never read. To
  verify against the Engine's transfer rule; [new] the handler consumes it.
- **New:** `keyed.py:187-191` defers every well-formed message without a handler (`Stop`, `member`, `env`, …) with no
  condition; on `U` this blocks closing that channel, and so `ended`. [new] consumed, counted in `strays`.
- **New:** `end` calls `serve` (`user.py:612`), a state function used as a helper; harmless today, but against README
  §8a's "never chained" reading; [new] gone: each responsibility its own state (row 23).

## B.10 Tests

- **Implementation tests (Part II-B):** every handler row of B.4 (each input op, each refusal, repeats and conflicts,
  each reply purpose, `Prompt`/`Resolved`/`NotAdmitted`, uncorrelated replies counted, [new] `admin_end` asked /
  unasked, `ended`, other notices consumed); each state of B.5 with the Worker lost before and after every
  commit of a task, a conversation, a resolve, a hand-over and an `end` (no target spawned twice, no request
  dispatched twice, no `admin` end kept); two Workers with different configured `session_limits` decide alike
  (committed `limits`); a returned `Respond` is consumed and the prompt withdrawn; a conversation's Interaction is
  stopped after its target ends and the conversation then removed; [new] each end K3 handles clears its
  field in one commit (recovery before it); `SELECT` sends nothing but K's and commits only K's records and its `enter`; no state exists only to run K; `SPAWN` never runs
  in the activation of its `derive`s; the derives of one start and the calls of several requests go out together; a
  `respond`, a `release` and a returned end are served in `ending`, `leaving` and `stopping` alike; a request read
  while `CLOSE_SERVICES` runs is served after it without blocking the closers; `end` during a running `task` sends `close`, and a `close` returned unread
  confirms the conversation; a `respond` taken in `leaving` is dispatched and one left `accepted` in `stopping` is
  answered `unknown_prompt`; a `Prompt` arriving in `ended` is given back and `U` terminates; [new, A8] an `ended`
  notice after `end` was answered is published in the conversation's record, a release of the first `end` entry is
  not applied until that conversation ends or is left, and a later `end` reports `{ended: …}` or `"left"`; long use: 1,000 conversations through one `U` keep
  accepting work, no open entry or unsettled effect leaves.
- **Protocol conformance (Part I alone, through the gateway):** every row of §4.3: own answers, dispatch, result;
  `configure` outside `overrides` refused and nothing dispatched; `steer`/`inspect` taken while work lanes are full;
  a task's conversation can be stopped and inspected, `end` waits for it; `result_too_large` is `ok` with its effects;
  `revoke` stops `to`'s next request, one accepted is answered; a target that answers `close` and stays gets `Stop`,
  and a second `end` ends the session; [new, A8] its `ended` outcome is readable in the conversation record before the
  session goes; [new, A7] a failed creation whose `dispose` answers `uncertain` is published `held`, sixteen such
  block admission until `acknowledge`; with `target.admin` the managing party receives the `admin` end and `U`'s end
  to the target is refused `instruct`; without it no `admin_end` is asked, and an unasked one goes back.
- **Isolation:** a new target written only from §4.4 (`task`, `close`, the rest `unknown_op`) runs a session to its
  end (extends `tests/test_user_api.py:392-410`); the standard Agent replaced by another implementation of §4.4, same
  client statuses; a second `std.session` written from Part I passes the same client and gateway tests; `U` created
  by a definition with no `SP`, no registry, no `std.agent`; failure through published answers only (a target that
  answers `uncertain`, one that never answers, one whose Worker is replaced mid-turn, a closer that refuses).

---

## Open questions

None. Settled on 26, 27 and 28 December and now contract text: `Stop` to a target, `U` without a Registry, committed
limits, `configure` per conversation, `createSession` as external input only, `revoke` before production, a session's
Providers under the managed tree, the lifetime policy, D (manifest operations reference only), E3 (aliases from a
counter), E2 (an Interaction per conversation), C2 (the target's separate `admin` end); and on 28 December A7 (a
failed creation's leftovers bounded by `keep_held`, §8, §9), A8 (a stopped target's ending result, §4.4) and C1
(admission at the gateway, §9).
