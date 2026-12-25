# Session Provider (`std.sessions`) and User Session (`std.session`)

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) (the shared
contract). **[now]** is the code at `entelia-sel` `2534320` (state formats: `std.sessions` 4, `std.session` 6);
**[new]** is proposed. Code references are to `packages/session/src/entelia_session/` unless another path is given.
Formal reference: `entelia-formal/spec/sel.md`, "Session and the User executor". Nothing here changes Formal or the
Engine. Revised 26 and 27 December with the owner's decisions (`open-questions.md`, top).

Two executors, one file, because one makes the other:

- **Session Provider** `SP` (`std.sessions`, alias `sessions`): makes sessions for authenticated users.
- **User Session** `U` (`std.session`, alias `session.<id>`): one per session; the only way a user's requests enter
  the system, and the only place their results are read from.

A third component, the **gateway** (`gateway.py`, `client.py`), is outside the model. It turns HTTP into `U`'s
external inputs and reads `U`'s committed data back. Its HTTP form is [`../user-api.md`](../user-api.md); this file
states the executors' contract under it and refers there for status codes.

---

# Part I: public contract

## 1. Purpose and boundary

**Session Provider.**
- Takes `createSession` from an authenticated user, decides once which configured services that user may use, collects
  one end per service, and then, in one commit, makes the session: its registry `R` and its User Session `U`.
- Keeps a record of the sessions it was asked for (`asking`, `created`, `denied`, `failed`), within its lifetime
  policy (§5). It keeps none of a session's ends.
- Does not: serve a session's requests, run tasks, know what any service does (its configuration says how to get each
  end), change the services of a session after creation, or end sessions.
- **A session's Providers are made under the managed Provider tree [new].** A Provider a session needs (its `agents`
  Provider, which also makes each Agent's Sandbox) is a `provisioned` service whose `call` is `prov` of a managed
  `std.provider`. It starts with that Provider's withdrawn types, and every later withdrawal is passed down to it and
  acknowledged by it (`provider.md` §3.3); a withdrawal is not complete while it has not applied it. Its handover
  end `g` is its parent end (`provider.md` §2): `R` holds `g` as the entry and gives it back when `U` stops `R`, and
  that ends the Provider (no `end` call is configured for it; it ends no child). `SP` refuses a
  configuration with a `session` service whose type is a Provider. **[now]** such a Provider is a `session` service,
  spawned with `parent = U`, no `admin` end and an empty withdrawn list (`provider.py:227-228`), so it never learns of
  a withdrawal.

**User Session.**
- Takes the requests of one principal `u₀` and of the users `u₀` delegated to, each numbered, recorded once, and
  answered once in committed data.
- Sends each request to its counterpart: a **target** executor for tasks and conversations, the session's Workspace
  for `file`, the Interaction service for `respond`. It answers by itself only where the request is its own matter
  (`open`, `delegate`, `end`, refusals).
- Keeps the duty for unknown effects that an ended target handed to it (README §5, option (a)).
- Ends the session: closes conversations, tells provisioned services, stops the session's own executors, gives every
  end back.
- **Ending words (README §6):** `U` takes `stop {C}` (ends the conversation's current work; the target stays), `close
  {C}` (ends the conversation; the target hands over its duties and ends) and `end` (ends the session). It sends `close`
  to targets, the configured end call (for example `dispose`) to provisioned services, and the `Stop` notice to `R` and
  to its own children. **[new]** A target that answered `close` but has not given its ends back is sent `Stop` (§3.4,
  "Ending").
- Does not: interpret task text or `input`, choose models or tools, run anything outside, decide approvals (the
  Interaction service and the asker do), or keep a history (the target archives one; `U`'s records go on release).

**The target is any executor** that takes `env` and `tools` and answers `task` (Formal: "a target type takes `env` and
`tools` and answers `task`", `programs.md` §7.2). The standard Agent is only the default. Section 3.4 is the whole
contract a target must meet; nothing else of `U` is visible to it.

## 2. Ends and authority

### 2.1 Session Provider

| End | Who holds it | What it carries |
|---|---|---|
| ingress (alias `sessions`) | the gateway, by the Engine's alias token | `createSession` inputs only. Authority comes from the signed assertion in the input and `Allow`, never from holding the alias |
| `grants[name]` | `SP`, from its definition | `SP`'s own end to each service it may draw on; never given out as such |

- **[now]** `SP` has no keyed operations: `OPS` is empty, so any `call` to it is answered `refused(unknown_op)`
  (`std/src/entelia_std/keyed.py:94`, `:158`).
- **Lending [now]:** for a `shared` service the session's `R` gets a duplicate of the grant
  (`provider.py:230-231`); every holder of a shared service's end has the same rights, as that service states.
  For `scoped`, the service itself makes the end for the principal (`narrow`, `session`), so its authority is in the
  service's state (`provider.py:187-190`). For `provisioned`, the end is a new executor's handover end
  (`provider.py:223-226`). For `session`, `SP` spawns the executor with `U` as parent (`provider.py:227-229`).
- `SP` never passes a scoped end to `R`: scoped ends go to `U` only (`provider.py:221-222`).

### 2.2 User Session

| End | Who holds it | What it carries |
|---|---|---|
| ingress (alias `session.<id>`) | the gateway | external inputs: numbered requests and the lane operations. Authority: the assertion verifies to `u`, `Allow(u, session:<op>)`, and `u = u₀` or a recorded delegation of `u` covers `op` (`user.py:137-147`) |
| egress (same alias, read) | the gateway | `U`'s committed data, filtered by the gateway to what the reader may see (`gateway.py:60-75`) |
| what a target gets | the target | a new, non-admin end to the session's registry `R`, and one end per scoped service that the service itself `derive`d for this target (section 3.4). Nothing `U` holds is passed as a plain duplicate of a scoped end |

The ends `U` itself holds (to `R`, to scoped services, to the session's children, to targets, prompts and resolvers)
are internal; Part II §4 lists them by field.

- **[now]** `U` has no keyed operations either (`OPS` empty): no executor calls `U`. Executors that `U` made reach it
  only through the replies and notices of the protocols it started (task calls, prompts).
- **Delegation [now]:** `delegate {to, scope}` from `u₀` only, `scope ⊆ DELEGABLE` (`user.py:69`, `:392-403`). It
  authorizes from the next commit on.
- **Revocation [new, required before production]:** `revoke {to, scope?}` from `u₀` only removes the named operations
  (all, without `scope`) from `to`'s delegations from the next commit on. Requests already accepted from `to` go on and
  are answered; their entries stay readable by `u₀`. [now] there is none.
- **[new]** `DELEGABLE` gains `steer`, `configure` and `inspect`.

## 3. Operations

### 3.1 Session Provider: `createSession`

External input on `sessions` (gateway: `POST /v1/sessions`):

```
createSession { op: "createSession", session: str /^[a-z0-9]{8,32}$/, assertion: str }
```

- **Answer:** none on a channel. The outcome is `sessions[session].status` in `SP`'s committed data, read by the
  gateway (`GET /v1/sessions`, `gateway.py:219-246`).

| Outcome | When | Promise |
|---|---|---|
| not recorded (`refused` count + 1) | assertion invalid or not for `sessions`, `session` malformed, already used, or the claims name another session; or `SP`'s record is at its bound (`provider.py:149-152`) | nothing was asked of any service |
| `denied` | the principal is not one path segment, or `Allow(u, createSession)` fails (`provider.py:155-157`) | nothing was asked of any service |
| `asking` | admitted; `allowed` is fixed now: the services with `Allow(u, use:<name>)` (`provider.py:158`) | the session will become `created` or `failed` |
| `created` | every end came and every bind was answered `ok` | `R` and `U` exist; `U` will expose the record's `alias` ([now] `session.<id>`; [new] `session.<id>-<n>`, below) |
| `failed` | a service's answer was not `ok` with an owned end (`provider.py:168-171`) | no `R` or `U` was made. `left` names the services whose ends had come. **[now]** those ends stay with `SP`, unused. **[new]** they are given back (Part II §3.1) |

- **Repeat:** the same `session` again is counted as refused and changes nothing; the first stays. The gateway makes a
  new random id for each `POST`, so a lost HTTP answer means one session may exist that the client never heard of; it
  is listed by `GET /v1/sessions`.
- **No session id is ever used twice, and no repeat makes a second session** [new, decision E3 of 27 December],
  without `SP` keeping every past id:
  - **Aliases from a counter.** `SP` numbers each session it admits from a committed counter `n` that only grows,
    and the session's alias is `session.<session>-<n>` (base 36), kept in the record (`alias`). An `n` never recurs,
    so no alias `SP` makes was ever bound before, whatever records have left `SP`'s list. `SP` does not rely on the
    Engine for this: the Engine's alias `bind()` binds an alias "whatever it named before" (entelia #61,
    `crates/entelia-engine/src/external/exposures.rs:17-36`), so a second bind of an old alias would re-point it, and
    the Engine gives no such guarantee. The gateway reads the alias from the record before it uses the session
    (`user-api.md` follows this).
  - **Repeats after a record has left.** While a record is kept, a repeat of its `session` is refused as above. A
    record leaves only by the lifetime policy (§5); `SP` then keeps one number for all that have left, `retired_exp`,
    the latest expiry of their assertions, and refuses (counted) every `createSession` whose assertion expires at or
    before it. A repeat carries its original's assertion, so it is refused; a new request carries a new assertion. A
    new request whose assertion happens to expire no later than `retired_exp` (assertion lifetimes differ) is
    refused the same way, and the gateway asks again with a new assertion and id. [new] `verify_assertion` gives
    `SP` the assertion's `exp` (today it strips it, `std/src/entelia_std/authz.py:63-64`).
- **Effect class:** `SP` calls no outside system. Its calls go to services, as ordinary keyed calls.
- **Only the external input.** A session request as a channel request through `ρ` (Formal sel.md "Entry") is not
  offered now; it may be added later with the same record.

**Configuration (set at creation only, [now]):** `grants`, `services`, `descriptions`, `target`
(`provider.py:125`); **[new]** `limits` (`session_limits` for every `U` it makes, and its own record limits, §5),
committed in `SP`'s state and copied into each `U`'s state at creation, so no Worker's configuration changes what an
input means. A configuration that `services_error` rejects is not a valid initial state
(`provider.py:95-120`, `:135-137`). Each service is one of:

| `kind` | Fields | What the session gets |
|---|---|---|
| `shared` | `name, grant` | an `R` entry: a new end to the grant's service |
| `scoped` | `name, grant, call` | the end the service answers to `call` (`{principal}` filled in), held by `U` |
| `provisioned` | `name, grant, call, bind?, end?` | an `R` entry: the handover end the provider answers. `bind {grant, call, field, op?}`: a second end obtained and sent through the handover end. `end`: the call `U` sends it at the session's end |
| `session` | `name, type, init?` | a new executor of `type` with `parent = U`, made in the creation commit; an `R` entry to it |

`target` is `{type, init?, session_fields?, overrides?, admin?}` (section 3.4). `{principal}` is filled in everywhere
in it. **[new]** `admin: <grant name>` names the managing party that receives each target's separate `admin` end
(section 3.4, "Administration"); `SP` gives `U` a duplicate of that grant at creation, like a closer's end.

### 3.2 User Session: what a request is

- **Request [now]:** an external input `{op, lane, seq, key?, …}` plus the gateway's `assertion` (never committed,
  `user.py:308`). `seq` is a number in a lane the requester reserved; `(lane, seq)` names the request. `key` is the
  client's own label, compared by nothing.
- **Record [now]:** one entry per `seq`, with `op`, `by` (the admitted user), `digest`, `status`, `out`, `own`.
  `status` goes `accepted → making → dispatched → done` and never back (`state.py:26-30`, `user.py:246-254`).
  `making` is used only by `task` and `open`.
- **Answer [now]:** `out` in the entry once `done`: exactly one of `ok`, `refused`, `uncertain`. `own: true` means `U`
  answered by itself and nothing was dispatched (`user.py:405-409`). Without `own`, `out` is the counterpart's reply,
  unchanged (except that the gateway hides `resolvers`, `gateway.py:54-57`).
- **Repeat [now]:** the same `seq` with an equal request changes nothing; with another request the `seq` is marked
  `conflict` and the first stays (`user.py:298-301`). Fields not compared: `assertion`, `key`, `generation`
  (`user.py:70`).
- **Release [now]:** `release {lane, below}` retires every entry under `below` once each is settled (done, or a
  `respond` with an observation) and no call of `U` names it (`lanes.py:188-206`). A retired `seq` is never taken
  again.
- **Lanes [now]:** `reserve {lane, at, kind}`, `lane_close {lane}`; work and control lanes (`lanes.py:142-185`).
  Control: `respond`, `stop`, `close`, `end`, `resolve` (`lanes.py:29`). **[new]** control also takes `steer` and
  `inspect`, so neither waits for room among work.
- **Not taken at all** (only the `refused` count changes; the lane may show `refused: quota`): an input that fails
  authorization, is outside the requester's open lane, or has no room (`user.py:269-314`).

### 3.3 User Session: operations

`C` stands for `conversation: str`, the id `U` gave (`open`'s answer, or a task's `conversation` field). Every
operation may also be answered, as `U`'s own: `too_large` or `bad_request` (nothing of it kept, `user.py:317-318`),
`unresolved_effects` (for `task`, `open`, `message`: `U` holds 256 unsettled effects, `user.py:333-334`), and
**[now]** `result_too_large` after a dispatch (below).

| `op` | Request | Dispatched to | Result | `U`'s own answers |
|---|---|---|---|---|
| `task` | `{text?: str, input?: object}`, at least one | a new target, as `task` | the target's reply | `bad_request`, `bad_target` |
| `open` | `{}` | (a new target, no call) | — | `ok {conversation: C}`, `bad_target` |
| `message` | `{C, text?, input?}`, at least one | the conversation's target | its reply | `unknown_conversation`, `closed`, `bad_request` |
| `stop` | `{C}` | the target | its reply | `unknown_conversation`, `already_stopped`, `closed` |
| `close` | `{C}` | the target | its reply; the conversation is then `closed` | `unknown_conversation`, `closed` |
| `refresh` | `{C}` | the target | its reply | `unknown_conversation`, `closed` |
| `resolve` | `{call_id, disposition: happened\|not_happened, evidence?, note?, C?}` | the target while it is open; else `U` decides | the target's reply, or `U`'s `ok {resolution}` | `unknown_effect`, `closed`, `already_resolved`, `bad_request`, and the Tool's refusals (`may_still_complete`, `evidence_required`, `contradicted`, …; `user-api.md` §3) |
| `file` | `{action, path, …}` (`user.py:72-73`); principal only | the session's Workspace, through `U`'s own scoped end, with `origin` | the Workspace's reply, `uncertain` included | `bad_request`, `no_files`, `quota` |
| `respond` | `{prompt, answer}`; **[new]** `answer` is `{choice, note?}` when the prompt has `choices` | `Respond` on the prompt's ι | the service's `Resolved` (`ok {answer, by}`) or `NotAdmitted` (`refused(why)`) | `unknown_prompt`, `not_permitted` [now `not_authorized`], `not_responder` |
| `delegate` | `{to: str, scope: [op]}`; principal only | — | — | `ok`, `not_permitted` [now `denied`], `bad_request` |
| **[new]** `revoke` | `{to: str, scope?: [op]}`; principal only | — | — | `ok {revoked: [op]}`, `not_permitted`, `bad_request` |
| `end` | `{}`; principal only to begin it | — | — | `ok {}` or `ok {cleanup_required: {service: out}}` |
| **[new]** `steer` | `{C, text?, input?}`, at least one | the target | its reply | `unknown_conversation`, `closed`, `bad_request` |
| **[new]** `configure` | `{C, settings: object}` | the target, with only fields the target's `overrides` allow | its reply | `unknown_conversation`, `closed`, `bad_request`, `not_settable: <field>` |
| **[new]** `inspect` | `{C}` | the target | its reply: `ok {progress}` (section 3.4) | `unknown_conversation`, `closed` |
| any other op | | — | — | [now] `bad_request` (`user.py:349`); **[new]** `unknown_op` |

Notes per operation:

- **`task` [now]:** a one-shot conversation. **[new]** it also gets a conversation entry with `once: true`, so that
  `stop`, `steer`, `inspect` and `configure` reach it while it runs. Today they are answered `unknown_conversation`,
  and a running task cannot be stopped at all (`user.py:819-823`, `:361-367`).
- **`respond` [now]:** the prompt the client answers is shown with its `kind`, `about` and, **[new]**, its `choices`
  (`interaction.md` §3.1). For a prompt with `choices` the answer is `{choice, note?}`, `choice` one of them; a
  decision is never read from free text. The service's notices become the result: `resolved` → `ok {answer, by}`;
  `not_admitted {why}` → `refused(why)`, with `why` one of `not_responder`, `unknown_prompt` and, **[new]**,
  `bad_answer` (not one of `choices`, or not `{choice, note?}`) and `too_long`. After a `refused` the prompt stays
  pending and may be answered again under a new `seq`.
- **`close` [now]:** the conversation is `closing` from the dispatch, `closed` when the reply comes, whatever it says
  (`user.py:517-519`).
- **`resolve` [now]:** while the target is open it decides (relayed with `by` and `under`, `user.py:841-843`). Once the
  target has ended and handed over the resolver, `U` asks the Tool `check_effect`, answers the user (that commit is
  the decision), then tells the Tool `record_resolution` until it takes it (`user.py:849-866`).
- **`configure` [new]:** `U` checks each field against the target's `overrides` (field → JSON type), as it does for
  the user's settings file (`user.py:177-190`). A field outside them is refused, never dropped silently: `overrides`
  is the operator's statement of what a user may change, and a target may take fields (such as `approve`) the
  operator did not open to users. What a setting does is the target's. It lasts for that conversation only; lasting
  settings are the settings file, written with `file`.
- **`steer` [new]:** guidance for the running work, which does not stop it. The target answers when it has recorded
  the guidance, not when it has acted on it.
- **`inspect` [new]:** a read of the target's committed progress (section 3.4). It is recorded and released like every
  request; repeating it under a new `seq` is harmless.
- **`result_too_large` [now]:** a reply larger than the room `U` kept for it is replaced by `refused("result_too_large")`
  as `U`'s own (`user.py:510-513`). That breaks README §2: the counterpart has acted. **[new]** `U` answers
  `ok {result_too_large: {bytes: int}, unknown?: [Unknown], more?: bool}` (own, README §5's shape), saying the request
  was carried out and its answer could not be kept; the unknown effects in it are still listed (`user.py:523-524`).
- **Effect class:** `U` calls no outside system. A repeat of a recorded request is harmless; a new `seq` with the same
  content is a new request, and its counterpart may act twice.
- **What `uncertain` means:** `U` never says `uncertain` of its own. It appears only as a counterpart's answer
  (a target's, the Workspace's) or as a closer's answer named in `end`'s `cleanup_required`.

### 3.4 What `U` asks of its target (`session-target/v1`)

This is the whole contract between `U` and a target. A developer writing a target needs nothing else.

**Initialization [now]** (`user.py:212-221`, `:793-824`; `building-on-sel.md` "A session target of your own"):

| Field | Type | Always | Meaning |
|---|---|---|---|
| `env` | `{endpoint: end}` | if `U` has `r` | a new, non-admin end to the session's registry `R` |
| `tools` | `{name: end}` | yes | one `derive`d end per scoped service whose `derive` was answered `ok`; **[new]** and `interaction`, the ask end of the conversation's own Interaction (below) |
| the target's `init` | as configured | yes | from the definition, `{principal}` filled in, overlaid by the user's settings (only `overrides` fields) |
| `home` | str | if named in `session_fields` and `init.home` is a str | `<init.home>/conversations/<session>/<C>` |
| `descs` | object | if named | the scoped services' descriptions |
| `once` | bool | if named | `true` for a `task` |
| `stream` | object | if named | the gateway stream reference for this conversation (not a secret) |
| `admin` | `"separate"` | **[new]** if `target.admin` is configured and the descriptor takes it | the target makes a separate `admin` end and sends it in `admin_end` (below, "Administration") |

`U` checks this against the target type's descriptor before spawning; if it does not fit, nothing is spawned, the
derived ends are given back, and the request is `bad_target` (`user.py:801-806`). [new] Every service whose plain
duplicate carries nothing (a Workspace, Auth, an MCP with `ends: bound`) is configured `scoped`, never `shared`: an
`R` entry of it would give ends that are answered `no_scope` or `unbound`.

**A session without a Registry [new].** `r` is optional: a `U` made directly by a definition may have none (`SP`
always makes one). Its targets are spawned without `env`; a target type whose descriptor requires `env` is then
`bad_target`. [now] `U` makes no target without `r` (`user.py:777-778`).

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

- **[now]** `building-on-sel.md` asks a target to answer `stop`, `close` and `refresh` with `ok {}` if they mean nothing
  to it. **[new]** a target may answer `refused(unknown_op)` to every optional operation; `U` records that as the
  result, unchanged. Clients learn what a target supports this way; there is no `describe`. **[new, decision D of
  27 December]** a target's package manifest may list its optional operations (`session-target/v1` operations); that
  list is reference information only, for a client deciding what to show. The runtime contract decides: an operation
  the manifest lists may still be answered `unknown_op`, and `U` relays every operation of section 3.3 whatever the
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
- **Unknown effects [new]** (README §5, option (a)): any `ok` answer may carry README §5's one shape:

  ```
  unknown:   [{call_id: str | null, what: {tool?: str, op?: str, request?: object}}]
  resolvers: [{ep: <end>, calls: [call_id]}]      # the ends transferred in the commit of that answer
  more:      bool                                 # present and true when the list was cut
  ```

  `U` lists each effect, keeps the resolvers, and asks `unresolved` until `more` is gone. An entry with `call_id:
  null` cannot be settled and is listed as the operator's (`resolvable: false`). A target that ends with unsettled
  effects must hand them over this way, or they become the operator's. **[now]** (format 6) `U` reads the older form
  `uncertain: [{call_id, tool?, req?}]`, `resolvers: [{ep, calls}]` and a truthy `more` (`user.py:528-557`;
  `agent.py`'s `more` is a count), and skips entries with no string `call_id` (`user.py:539`).
- **Ending [now]:** after answering `task` (one-shot) or `close`, the target gives every end back (`transfer(e, e)`)
  and terminates. `stop` ends only the current turn. `U` closes the spawn channel when the target's end comes back
  (`user.py:663-671`).
- **`Stop` [new]:** answering `close` and ending are two facts. During `end`, a target that has answered `close` (with
  anything) and still holds its ends is sent the `Stop` notice on the spawn channel. A target should take it as
  `close` (the standard Agent does, reporting `leftovers` and transferring resolvers in an `ended` notice that `U`
  reads like an answer's `unknown`); Formal lets it refuse. `U` has no clock: `end` is answered with the conversation
  named in `cleanup_required.conversations` as `stopping`, and `U` waits for the target. A later `end` from `u₀` is
  the decision to leave it: `U` gives its own end of the spawn channel back over it and goes on ending; effects the
  target never handed over are the operator's. [now] `U` sends no `Stop` to a target, and a
  target that stays keeps the session from ending.
- **Prompts [now]:** the target may ask the user through the session's Interaction service (found in `env`); it does
  not talk to `U` for that.
- **Interaction per conversation [new, decision E2 of 27 December].** A question withdrawn after it was shown stays
  in its Interaction until that service ends (`interaction.md` §5). So `U` makes one Interaction (`std.ui`,
  `parent = U`) per conversation, in the commit that spawns the target, and passes its ask end as `tools.interaction`
  (the Agent's `interaction` binding). `U` stops it (`Stop` on its parent end) once the target has given its ends
  back, and the conversation's withdrawn questions end with it. A session-wide `ui` in `R` stays possible by
  configuration, a deliberate choice whose withdrawn questions live for the session. [now] one `ui` per session, a
  `session` service (`provider.py:18,228`).
- **Administration [new, decision C2 of 27 December].** User session rights and system administration are never
  mixed: `U`'s end to a target never carries the right to change its system instructions. When `target.admin` names
  a managing party and the target's descriptor takes `admin`, `U` adds `admin: "separate"` to the target's `init`.
  The target then sends `admin_end {end}` on the spawn channel (the standard Agent does, `agent.md` I.2.1); in the
  commit that reads it, `U` transfers that end, unused, to the managing party in a `managed {session, conversation,
  principal, end}` notice, and keeps nothing of it. The managing party calls `instruct` through it and gives it back
  to the target when done or when the target ends. Without `target.admin`, `U` does not ask for one, and the target's
  system instructions are those of its `init`. An `admin_end` from a target `U` did not ask is a stray, and its end
  is given back to the target over itself. `U` never calls `instruct` and has no user operation that reaches it.

## 4. Capabilities

- **[now]** neither executor has a `describe` operation. What a session offers is its configuration: the names in `R`
  (a target lists them through `env`), the scoped `tools`, and `descs`.
- **May differ by deployment:** which services a principal gets (`Allow(u, use:<name>)`), the target type, the
  target's optional operations, `limits` (fixed per session at creation).
- **Do not differ:** the request record, its statuses, the answer meanings, the end of a session.

## 5. Guarantees and limits

- **Order [now]:** `U` takes inputs in the commit's order (R0, `lanes.py:9-14`). Requests of one kind are dispatched in
  `seq` order (`user.py:650-653`). Answers come in any order and are matched by key.
- **At most one dispatch per `seq`** (Formal: ingress record correctness (ii)); a result only from a reply to that
  dispatch (`ResultsGrounded`).
- **Bounds [now]:** `session_limits` (`lanes.py:45-65`): 16 open work lanes per owner, 64 work lanes, one open control
  lane per owner, 4,096 entries, 256 entries kept for control, and a byte limit from the Engine's commit limit with
  `bytes_headroom` kept for control. 256 unsettled effects (`user.py:76`). 64 settled prompts kept
  (`user.py:75`). One request at most `most(op)` bytes (`state.py:174-177`).
- **Room is never silent [now]:** a request refused for room is marked in its lane and reads `refused: quota`
  (`lanes.py:99-107`).
- **Lists [new]:** `GET …/effects` already says "the last 256". Every list the gateway returns states whether it was
  cut (README §7).
- **Limits are committed state [new]:** `session_limits` and the record limits below are in `SP`'s state and in each
  `U`'s state from creation (F1). [now] handlers read them from the Worker's configuration (`lanes.py:55-65`,
  `user.py:224-228`).
- **Lifetime and clean-up [new].** Nothing in flight, pending or owed is dropped.
  - `SP`: an `asking` record stays until it is decided. A `denied` or `failed` record (with nothing left to give back)
    stays among the newest `keep_finished` (default 256). A `created` record stays among its principal's newest
    `keep_created` (default 64); an older one leaves `SP`'s list, and the session itself is unaffected (still at its
    alias). A retired id never makes a second session: aliases come from the counter `n` and repeats are refused by
    `retired_exp` (§3.1); `SP`'s state keeps two numbers for every record that has left, not the ids. [now] `SP`
    keeps every record forever, up to half a commit's payload (`provider.py:149-152`; about 55,000 sessions), then
    refuses every new session.
  - `U`: an entry until released [now]; a settled prompt while a response names it and among the last 64 [now]; an
    unsettled effect until settled [now]; [new] a `closed` conversation once no entry or effect names it; a `conflicts`
    mark with its entry; a revoked delegation at once; at most 32 delegations. `U` ends with the session.
- **Trust boundaries.** The assertion key and `Allow` policy are read from the Worker's configuration and trusted (a
  Formal hypothesis, C3.7). What a reader sees of `U`'s committed data is filtered by the gateway's code
  (`gateway.py:60-75`), outside the model: a reader with the Engine's raw view sees all of it. A target trusts `U`'s
  `overrides` check; `U` trusts nothing a target says about itself.
- **Idle [now]:** neither holds a Worker while nothing arrives. `U` keeps its ends to the session's executors until
  the end.

## 6. Failure and recovery as the caller sees it

| The client sees | Meaning | What to do |
|---|---|---|
| `accepted`, `making`, `dispatched` | in progress | wait; no status promises a reply will come |
| `done`, `ok` | carried out; this is the result | read it, then `release` |
| `done`, `refused` | nothing was done outside, by `U` or its counterpart | change the request, or not; a new `seq` is a new request |
| `done`, `uncertain` | the counterpart does not know what happened outside | do not resend; settle it with `resolve` (it is listed in `GET …/effects` if the target handed it over) |
| `done`, `ok {result_too_large}` [new] | carried out; the answer was too large to keep | read what was done another way (a file, the transcript) |
| `refused: quota` (lane mark) | `U` had no room; nothing was recorded | release read entries; send the same `seq` again |
| `unknown` after a generation change | a restore happened; outcome unknown | never assume "not done"; look at the effects and the transcript |
| `ok {cleanup_required}` to `end` | the session ended; these services did not confirm their end | tell the operator; a refused one is asked again by another `end` |
| `SP`: `failed` | a service refused; no session | create another session; tell the operator if it repeats |

## 7. Endpoint rules

- **`SP` lends, never keeps [now]:** the creation commit transfers `R`'s entries to `R`, and `R`, the scoped ends, the
  children's ends and the closers' ends to `U`; then `U`'s own spawn end to `U` itself (`provider.py:234-241`).
- **`U` to a target [now]:** a duplicate of `r` and the derived ends, transferred in the spawn commit
  (`user.py:808-816`). A target gives every end back to the owner of its dual when it ends.
- **`U` gives back what it did not use [now]:** derived ends of a refused target (`user.py:804-805`).
- **Answers carry no ends to clients:** `U`'s results go to committed data only. Resolver ends from a target stay
  with `U` and are hidden from the client view.
- **Closing [now]:** at the end `U` stops `R` (`Leave`, `Stop`), then its children (`Stop`), gives every end back and
  terminates (`user.py:609-648`). Its alias stays bound in the Engine; no later session gets it, because `SP` never
  makes the same alias twice (§3.1), not because the Engine would refuse it.

## 8. Use with no Agent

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

# Part II: internal design

## 1. State

### 1.1 `SessionsState` (format 4 [now], `provider.py:72-81`)

| Field | Type | Invariant |
|---|---|---|
| `grants` | `dict[str, Endpoint]` | fixed at creation; every value is owned |
| `services` | `list[dict]` | fixed; `services_error(services, grants) is None` |
| `descriptions` | `dict` | fixed |
| `target` | `dict` | fixed; has `type` |
| `sessions` | `dict[str, Session{status, principal, allowed, left?}]` | `principal` and `allowed` never change; `status` changes only from `asking` (`provider.py:138-139`). [now] never loses a key; [new] a finished record leaves by §5's policy, never an `asking` one |
| `making` | `dict[str, Making{ends, to_bind, bound}]` | `sid ∈ making ⇔ sessions[sid].status = asking` |
| `refused` | `int` | only grows |
| `calls`, `links`, `answers`, `next_key`, `strays` | from `ServiceState` | the keyed-call bookkeeping (`keyed.py:53-60`) |

- **Initial:** the four configured fields; everything else empty.
- **Rest:** `making` empty and no call outstanding. **Termination:** none; `SP` lives with the system.
- **[new] format 5:** `Making.returning: list[Endpoint]` (ends of a failed session being given back),
  `Session.why: str | None` (the failing service and its refusal), `Session.n: int` (creation order, for retirement
  and the alias), `Session.alias: str` (`session.<session>-<n>`), `Session.exp: int` (its assertion's expiry),
  `next_n: int` (only grows), `retired_exp: int` (only grows: the latest `exp` among records that have left), and
  `limits: {session_limits, keep_finished, keep_created}` fixed at creation.

### 1.2 `SessionState` (format 6 [now], `state.py:117-143`)

| Field | Type | Invariant |
|---|---|---|
| `phase` | `Phase` | `open → ending → leaving → stopping → ended`, never back (`state.py:18-23`) |
| `principal`, `session`, `alias` | `str` | never change (`user.py:250`) |
| `r` | `Endpoint \| None` | owned while `open`/`ending`; `None` once `R` gave its end back; [new] may be `None` from creation (no Registry) |
| `joined` | `bool` | `Member` sent to `r` once |
| `scoped`, `descs`, `children`, `closers`, `target` | from creation | `children` shrinks as each child ends |
| `delegations` | `list[Delegation{to, scope}]` | added only by an admitted `delegate`; [now] only grows; [new] narrowed or removed by `revoke`, at most 32 |
| `lanes` | `dict[str, Lane]` | `Lane{owner, kind, start, low, to, by, open, over, full}`; `start ≤ low ≤ to = start + 1024` |
| `next_seq` | `int` | only grows; lanes do not overlap |
| `requests` | `dict[str(seq), Request]` | status only forward; `digest` fixed; `out` fixed once `done` |
| `conflicts` | `list[str]` | each names an entry in `requests` |
| `refused`, `settled` | `int` | only grow |
| `fresh` | `list[str]` | empty at the end of each transition's first step (`user.py:593`) |
| `prompts` | `list[Prompt]` | status `pending → resolved \| withdrawn`; `sent` set only while a response is dispatched |
| `conversations` | `dict[C, Conversation{end, status}]` | status `open → closing → closed` |
| `spawned` | `list[Endpoint]` | ends to targets that have not given their end back |
| `effects` | `list[Unresolved]` | at most `EFFECTS` (256); an entry leaves only as settled or when its resolver channel closes |
| `untold` | `list[Untold]` | targets with `more` effects to name |

`Request` (`state.py:33-53`): `op, by, digest, seq, lane, status, out, key, own, text, input, file, resolve, prompt,
answer, conversation, ends, settings`. Once dispatched, long texts are replaced by their digest and size
(`user.py:105-112`, `:824`, `:846`).

- **Initial:** the `INIT` fields from `SP` (`user.py:237`); `phase = open`.
- **Rest:** nothing accepted, no call outstanding, no prompt to send.
- **Termination:** `ended` with no end held (`user.py:645-648`).
- **[new] format 7:**
  - `Conversation.once: bool = False` (a task's conversation);
  - `Request.settings` used also by `configure`;
  - `Closer` unchanged; `Phase` unchanged;
  - `ops` of the control lane gain `steer`, `inspect`; `DELEGABLE` gains `steer`, `configure`, `inspect`;
  - `limits` (copied from `SP` at creation; read instead of the Worker's `session_limits`);
  - `Conversation.stopping: bool` (sent `Stop` during `end`); closed conversations removed once nothing names them;
  - `revoke` taken like `delegate`;
  - `Conversation.ui: Endpoint | None` (the conversation's own Interaction, its parent end held by `U`), stopped and
    cleared once the target's end has come back;
  - `admin_to: Endpoint | None` (the managing party's end, from `target.admin`), and `Conversation.admin_asked: bool`.

## 2. Handlers

### 2.1 Session Provider

| Message | Accept | Refuse | Defer |
|---|---|---|---|
| external input (`take_input`, `provider.py:144-159`) | `createSession` with a verified assertion for `sessions`, a new well-formed `session` equal to the claims', room in the record, [new] the assertion's `exp > retired_exp`: `asking` with `allowed`, `n = next_n`, `next_n += 1`, `alias` set; or `denied` | anything else: `refused += 1` | never |
| `reply` to a call of ours (`answered`, `provider.py:161-176`) | `END`: the end is stored in `making[sid].ends`; `BIND_END`: in `to_bind`; `BIND`: the name in `bound` | not `ok`, or an `END`/`BIND_END` answer whose end is not owned: the session `failed`, `left = sorted(ends)`, `making[sid]` removed | never |
| a reply for a session already failed | settles the call only | — | — |
| `call` | — | `unknown_op` (`OPS` empty) | when full (`keyed.py:160-162`) |

### 2.2 User Session

| Message | Accept | Refuse (state change) | Defer |
|---|---|---|---|
| external input (`take_input`, `user.py:263-328`) | lane operations; a numbered, placed request with room: an entry, possibly done at once as `U`'s own | not authorized, misplaced, no room: `refused += 1`, the lane's mark for no room; same `seq` with another request: `conflicts` | never |
| `Prompt` on a new channel (`user.py:413-430`) | recorded with `allowed` fixed from the view | a second prompt on the same ι: `strays` | no room beyond the headroom |
| `Resolved` (`user.py:440-451`) | the named prompt `resolved`; the dispatched response `done` | not on the named prompt's ι: `strays` | — |
| `NotAdmitted` (`user.py:453-461`) | the dispatched response `done` with `refused(why)`; the prompt free for another | as above | — |
| `Respond` on our own ι returned (`user.py:463-468`) | read (nothing resolved) | — | while its prompt is still held |
| `reply` (`answered`, `user.py:486-508`) | by purpose: `DERIVE`, `SETTINGS`, `TASK`/`CONVERSATION`/`FILE`, `CLOSE`, `CLOSER`, `CHECK`, `RECORD`, `UNTOLD` | a reply to no call: `strays` | — |
| **[new]** `admin_end {end}` on a spawn channel | the conversation has `admin_asked` and `admin_to` is held: in the same commit the end is transferred to `admin_to` in `managed {session, conversation, principal, end}`; `admin_asked` cleared | otherwise: `strays`, the end given back to the target over itself | — |
| `call` | — | `unknown_op` | when full |

`take` (`user.py:330-349`) decides each request's own answer or keeps what it asks. **[new]** `steer`, `configure`,
`inspect` go through `take_relayed` like `message`; `configure` also through the `overrides` check; an unknown `op`
gets `unknown_op`.

## 3. Transitions and control states

### 3.1 Session Provider: one control state, `serve` (`provider.py:178-204`)

For each `sid` in `making`, in key order:

| Step | Guard | Sends | Commit | Postcondition |
|---|---|---|---|---|
| ask | a `scoped`/`provisioned` service with no end and no call out | keyed `call` to its grant with `fill(call, principal)` | one commit for the session's asks | every missing end has one call out |
| bind | `bind` given, the handover end and the bind end both here | `call {op, field: ref}` through the handover end; the bind end transferred through it | same | the new executor is bound to that end alone |
| ask bind end | `bind` given, no bind end, none asked | keyed call to `bind.grant` | same | |
| create | nothing to wait for | spawns `session` executors, `R`, `U`; transfers (`create`, `provider.py:210-243`) | **one** commit | `created`; `making[sid]` gone; `SP` holds none of the session's ends |

**[new] retire.** After a decision, when finished records exceed `keep_finished`, or a principal's `created`
records exceed `keep_created`, the oldest (by `n`) leave `sessions` in the same commit, and `retired_exp` becomes the
largest of itself and their `exp`. A failed record leaves only once `returning` is empty.

**[new] return on failure.** When a session fails, the ends it had (`ends`, `to_bind`) go to `returning`. The next
`serve` sends the configured `end` call through each provisioned handover end that has one (as `U`'s closer would),
then gives every end in `returning` back over itself (`transfer(e, e)`), so each service closes that channel. The
record keeps `left` and `why`. Today those ends stay with `SP` for ever, and a provisioned Sandbox stays alive.

### 3.2 User Session: control states (`control_field = "phase"`)

| State | Function | Leaves when |
|---|---|---|
| `open` | `serve` (`user.py:590-607`) | an `end` from `u₀` is accepted: the handler enters `ending` (`user.py:326-328`) |
| `ending` | `end` (`user.py:609-627`): `serve`, then close conversations, answer `end` when nothing runs and closers settled | no request, no spawned target, nothing untold, quiet, every conversation closed → `Leave`, `Stop` to `R`, enter `leaving` |
| `leaving` | `leave` (`user.py:629-636`) | `R`'s end came back → `Stop` to each child, enter `stopping` |
| `stopping` | `stop_own` (`user.py:638-643`) | no child left and quiet → give every end back, enter `ended` |
| `ended` | `ended` (`user.py:645-648`) | no end in view → `terminate` |

`serve` runs these steps in this order; each sends only what its guard allows, and commits where noted:

| Step | Guard | Sends | Commit | Postcondition |
|---|---|---|---|---|
| intake commit | state above 1/16 of a payload | — | yes | inputs committed apart from sends |
| join | `r` owned, not `joined` | `Member` to `r` | with the next | `joined` |
| `tend` | answers owed, keys to release, returned channels | replies, `release`, closes | inside | |
| `drop_lanes` (`:676-685`) | a lane released to its end | — | marks `over`, commits, then removes | |
| `withdraw` (`:694-699`) | a pending prompt whose ι is wholly ours, nothing unread | — | — | prompt `withdrawn` |
| `respond` (`:701-714`) | an accepted response to a pending prompt with nothing sent | `Respond` on ι (the first in `seq` order) | one per prompt | response `dispatched`, `prompt.sent` |
| `drop_prompts` (`:716-740`) | settled prompts beyond the kept ones and named by no response | close ι, or give our end back through it | yes | |
| `ask_files` (`:751-770`) | an accepted `file` | call to the workspace scoped end | one per request | `dispatched`, or own `no_files`/`quota`; a read waits while another read is out and there is no room |
| `make_agents` (`:774-791`) | `r` owned; accepted `task`/`open` | `derive` to each scoped end; `read` of the settings file | per batch | `making`; when no `DERIVE`/`SETTINGS` call is out: `make_agent` |
| `make_agent` (`:793-824`) | — | spawn target; transfer dup of `r` and derived ends; `task` call | **one** commit | `open`: own `ok {conversation}`; `task`: `dispatched` |
| `relay` (`:826-847`) | an accepted relayed request whose conversation is open and whose target is there | call to the target | one per request | `dispatched`; `close` marks `closing` |
| `settle_effects` (`:849-871`) | an accepted `resolve` whose effect `U` owns; decided effects not yet recorded; untold targets | `check_effect`; `record_resolution`; `unresolved` | one per call | |

**[new] steps:**
- `make_agent` also spawns the conversation's own Interaction (`parent = U`), keeps its parent end in
  `Conversation.ui` and gives the target a duplicate as `tools.interaction`; with `admin_to` held and the descriptor
  taking `admin`, it adds `admin: "separate"` to `init` and sets `admin_asked`. All in the spawn commit.
- when a target's end has come back, `U` sends `Stop` to that conversation's Interaction; the Interaction's end
  coming back clears `Conversation.ui`. A conversation is removed only after both.
- `make_agent` for a `task` also records `conversations[C] = Conversation(end, once=True)`; the `TASK` answer marks it
  `closed`. `end` does not send `close` to a `once` conversation; it waits for it, as today, and the user may `stop` it.
- `relay` takes `steer`, `configure`, `inspect` like `message`. `configure` carries the checked `settings`.
- `end` answers `ok {cleanup_required: {services?: {...}, conversations?: {C: out | "stopping"}}}`, naming each
  conversation whose `close` was not answered `ok`, and each whose target answered but kept its ends: that target is
  sent `Stop` (`stopping`). A second `end` gives `U`'s end of each `stopping` spawn channel back over it; `ending` then
  goes on (today such a conversation is marked `closed` and the session waits for ever for its target's end,
  `user.py:496-497`, `:623`).
- `serve` takes `revoke` as its own answer, in the intake commit, like `delegate`.

**Which step runs when several could:** `serve` always runs all steps in the order above in one activation; the
order puts sending answers and freeing room first, prompts before work, and new targets before relays.

## 4. Ends held, lent and given back, by field

What each of `U`'s ends carries:

| End | What it carries |
|---|---|
| `r` | an admin end of `R` (`e⁺`, Formal step 4). `U` gives each target a duplicate, which `R` treats as an ordinary end |
| `scoped[name]` | the session's scoped ends. `U` never duplicates them: for each target it asks the service to `derive` a new one |
| `children[name]` | ends to the executors made for the session (`ui`, `agents`); used only to stop them at the end |
| `closers[name].end` | a duplicate of a provisioned service's handover end, used once, for its configured end call |
| `prompts[i].iota` | one channel per question, from the Interaction service |
| `conversations[c].end`, `spawned` | the spawn channel to each target `U` made |
| `conversations[c].ui` [new] | the parent end of the conversation's own Interaction; duplicates go to the target as `tools.interaction` |
| `admin_to` [new] | the managing party's end; only `managed` notices are sent on it, each transferring a target's `admin` end |
| `effects[i].end` | resolvers an ended target handed over |

| Field | Obtained | Lent | Given back / closed |
|---|---|---|---|
| `SP.grants` | definition | duplicates to `R` (shared) | never |
| `SP.making[*].ends`, `to_bind` | answers | to `R`/`U`/the new executor at creation | [new] given back on failure |
| `U.r` | creation | duplicates as each target's `env` | `R` gives its end back after `Stop`; `U` then holds both |
| `U.scoped` | creation | never; `derive` answers are lent as `tools` | at `ended` (`give_back`) |
| `U.requests[*].ends` | `derive` answers | to the target | to the service if the target was not made |
| `U.children` | creation | — | `Stop` in `leaving`; each gives its end back |
| `U.closers[*].end` | creation | — | used for the end call; given back at `ended` |
| `U.prompts[*].iota` | `Prompt` | — | closed, or our end given back through it, when dropped |
| `U.conversations[*].end`, `spawned` | spawn | — | the target returns its end; `U` closes the channel |
| `U.conversations[*].ui` [new] | spawn | a duplicate to the target | `Stop` once the target has ended; closed when the Interaction gives its end back |
| `U.admin_to` [new] | creation (a duplicate of `SP`'s grant) | each target's `admin` end passes through, never kept | at `ended` |
| target `admin` ends [new] | `admin_end` notices | to the managing party at once | — (never held past the reading commit) |
| `U.effects[*].end` | a target's answer | — | when the Tool gives its end back (all settled) |

## 5. Backend contract

Neither executor has a backend. `SP` and `U` call only Entelia executors. What they read outside committed state:

- `authz.verify_assertion` (the assertion key) and `authz.allow` (the policy) from the Worker's configuration
  (`provider.py:148-158`, `user.py:137-147`). Formal treats the policy as an external hypothesis (C3.7).
- **[now]** `session_limits` from the Worker's configuration in handlers (`lanes.py:55-65`, `user.py:224-228`). Two
  Workers with different values decide the same input differently. **[new]** read from committed `limits` only.
- The stream of inference deltas lives in the gateway's memory, written by Model Workers (`gateway.py:546`,
  `:597`); never in a commit.

## 6. Worker realization

No outside call, so the README §4 table reduces to: a Worker lost before a commit leaves nothing; the next Worker
reruns the transition from committed state. A Worker lost after a commit leaves the sends of that commit delivered.

| Commit | Lost before | Lost after |
|---|---|---|
| `SP` ask (calls to grants) | calls not sent; asked again | answers arrive; handlers record them |
| `SP` create | nothing spawned; created again from the same `making` | `R`, `U` exist; `created` |
| `U` intake (handler commit) | the input stays unread; read again | recorded |
| `U` `make_agents` (`making`, `derive` calls) | asked again | answers arrive |
| `U` `make_agent` (spawn + task call) | nothing spawned | target exists and has its task; at most one target per request |
| `U` relay / file / respond | not sent; sent by the next Worker | sent once; the reply makes it `done` |
| `U` `check_effect` | asked again | answer arrives; the answering commit is the decision |
| `U` decision (handler commit with own `ok {resolution}`) | the check answer stays unread; decided again from it | decided; `record_resolution` follows |
| `U` `record_resolution` | sent by the next Worker | the Tool keeps the first decision; a repeat is `already_resolved` |

A target spawned in one commit cannot be spawned twice: the request's status moves to `dispatched` (or `done`) in
that same commit.

## 7. Traces

- **Normal task.** input `task` → `accepted` → `making`, `derive(workspace)`, `derive(auth)`, `read settings` →
  answers → one commit: spawn `std.agent`, transfer `env`/`tools`, call `task` → `dispatched` → reply `ok {text}` →
  `done` → client reads → `release` → entry gone; target returns its ends → channel closed.
- **Refused.** `message {C}` for an unknown `C` → `done`, own `refused(unknown_conversation)`, in the intake commit.
- **Target refused.** a target type whose descriptor lacks `tools` → `make_agent` gives the derived ends back → own
  `refused(bad_target)`.
- **Partly failed end.** `end` → conversations `closing` → all `closed` → `dispose` to the Sandbox closer answers
  `uncertain` → `end` answered `ok {cleanup_required: {sandbox: {uncertain: …}}}`; a later `end` does not ask again
  (only refused ones are, `user.py:302-304`).
- **Stopped.** `stop {C}` (control lane) → relayed → the target answers `ok` → the turn ends; the conversation stays
  open.
- **Recovered effect.** a target answers `close` with `ok {unknown: [{call_id: x, what: {tool: …}}], resolvers: [{ep,
  calls: [x]}]}` ([now] `uncertain: [{call_id: x}]`)
  → `U` lists `x` with its resolver → target ends → user `resolve {call_id: x, disposition: happened}` →
  `check_effect` → allowed → own `ok {resolution}` → `record_resolution` → `ok` → `x` leaves the list.
- **[new] Unknown op.** `inspect {C}` to a target without it → relayed → `refused(unknown_op)` → the request's result.
- **`SP` failed.** `scoped workspace` answers `ok`, `provisioned sandbox` answers `refused(not_allowed)` → `failed`,
  `left: [workspace]`; [new] the workspace end is given back, `why: "sandbox: not_allowed"`.

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| 1 | `steer`, `configure`, `inspect` are `bad_request` at `U` (`user.py:349`) | relayed to the target; the target may answer `unknown_op` |
| 2 | `configure` does not exist; only the settings file applies `overrides` (`user.py:177-190`) | `configure` checked against `overrides`, `not_settable: <field>` |
| 3 | a running `task` has no conversation entry; `stop` is `unknown_conversation` (`user.py:819-823`) | `Conversation(once=True)` for a task |
| 4 | an unknown op is `bad_request` | `unknown_op` |
| 5 | `result_too_large` is `refused`, though the counterpart acted (`user.py:512-513`) | own `ok {result_too_large: {bytes}}` |
| 6 | `close` answered by anything marks `closed`; the session may wait for ever (`user.py:496-497`) | `end`'s answer names those conversations under `cleanup_required.conversations` |
| 7 | a failed session's ends stay with `SP`; a provisioned executor stays alive (`provider.py:168-171`) | end call, then ends given back; `why` recorded |
| 8 | control lane: `respond, stop, close, end, resolve` (`lanes.py:29`, `client.py:22`) | plus `steer`, `inspect` (both places, and the gateway through `lanes.kind_of`) |
| 9 | `DELEGABLE` (`user.py:69`) | plus `steer`, `configure`, `inspect` |
| 10 | target contract only in `building-on-sel.md`; `stop`/`close`/`refresh` must be answered `ok {}` | section 3.4: `close` required, the rest optional with `unknown_op`; `progress` shape |
| 11 | no committed progress | `inspect` → `ok {progress}` from the target's committed state |
| 12 | lists from the gateway do not all say when they were cut | every list states it (README §7) |
| 13 | formats `std.sessions` 4, `std.session` 6 | 5 and 7; the old formats refused, as `docs/operations/formats.md` says |
| 14 | a target's unknown effects read as `uncertain: [{call_id, tool?, req?}]`, `more` truthy (`user.py:528-557`) | README §5's `unknown`, `resolvers`, `more: bool`; `call_id: null` entries listed as the operator's |
| 15 | `respond` passes any `answer` (`user.py:701-714`) | `{choice, note?}` for prompts with `choices`; `bad_answer`, `too_long` from the service |
| 16 | the `agents` Provider is a `session` service with no `admin`, outside withdrawal (`provider.py:227-228`) | `provisioned` by `prov` of a managed `std.provider`; withdrawals passed down and acknowledged; a `session` service of a Provider type refused |
| 17 | `session_limits` read from the Worker's configuration (`lanes.py:61`, `user.py:227`) | committed `limits` in `SP` and `U` |
| 18 | `SP` keeps every record (`provider.py:149-152`); closed conversations stay in `U` (`user.py:497`, `:519`) | §5's lifetime policy |
| 19 | no revocation of a delegation | `revoke`, before production |
| 20 | no `Stop` to a target; a target that stays blocks `end` | `Stop` after `close`; a second `end` leaves it |
| 21 | no target without `r` (`user.py:777-778`) | `r` optional; targets without `env` |
| 22 | alias `session.<id>`; a retired id is guarded only by keeping every record (`provider.py:149-152`, `:237`) | alias `session.<id>-<n>` from a counter; repeats refused by `retired_exp` |
| 23 | one Interaction per session (`provider.py:18,228`); withdrawn questions live for the session | one per conversation, stopped after its target ends |
| 24 | no way to change a session Agent's system instructions | the target's separate `admin` end passed to the managing party (`target.admin`) |
| 25 | a target's optional operations: none declared | the manifest may list them, as reference only |

Documents that disagree with the code [now], to fix with this change:
- `master-plan.md` C.4.11 and `programs.md` §7.2 give request stages `accepted → deriving → ready → dispatched → done`;
  the code has `accepted → making → dispatched → done` (`state.py:26-30`). `user-api.md` §3 lists `deriving, ready,
  reading` in one table and omits `making` from the status list, though the gateway shows it (`gateway.py:71`).
- `programs.md` §7.2 says `σ ⊆ {task, respond}`; the code allows eleven operations (`user.py:69`).
- `agent.md` §8 says a conversation's id is its `open` request's key; the code uses the spawn channel's name
  (`user.py:818`, `state.py:146-150`).

## 9. Tests that prove it

Contract tests (each handler's guard and postcondition, each transition's commit):
- Every row of section 3.3: its own answers, its dispatch, its result; repeats and conflicts (extends
  `tests/test_session_construction.py`, `tests/test_request_identity.py`).
- `configure` with a field outside `overrides` is refused and nothing is dispatched; a field inside reaches the target
  with its type.
- `steer` and `inspect` on a control lane are taken while work lanes are full.
- A task's conversation can be stopped and inspected; `end` waits for it and does not close it.
- `result_too_large` is `ok`, own, and its effects are listed.
- A failed session gives back every end it had and disposes a provisioned executor; a Worker lost between the end
  call and the give-back sends the end call once.
- The Worker is lost after every commit of a task, a conversation, a resolve and an `end` (as
  `tests/test_compositions.py` does for the examples): no target spawned twice, no request dispatched twice.
- Two Workers with different configured `session_limits` decide the same inputs alike (committed `limits`).
- Long use: 10,000 sessions through `SP` and 1,000 conversations through one `U` keep accepting work; no `asking`
  record, open entry or unsettled effect leaves.
- `revoke` stops `to`'s next request; one already accepted is answered.
- A target that answers `close` and stays: `Stop` is sent; a second `end` leaves it and the session ends.
- A withdrawal at the managed Provider reaches a session's `agents` Provider and is acknowledged only after it.
- Ids and repeats: after 10,000 sessions with records retired, a repeated `createSession` of a retired id (same
  assertion) is refused; no two sessions ever get the same alias, even when a new request reuses a retired id; `SP`'s
  state holds no retired id.
- A conversation's Interaction is stopped after its target ends; a question withdrawn in it leaves with it.
- With `target.admin`, the target's `admin_end` reaches the managing party in the reading commit and `U` keeps
  nothing; `U`'s end to the target is refused `instruct`; without `target.admin`, no `admin_end` is asked for, and an
  unasked one is a stray given back.

Isolation tests (README §8 Part II §9; master plan Part 0):
- **From Part I alone:** a new target type written only from section 3.4 (`task`, `close`, everything else
  `unknown_op`) runs a session to its end, including `end` and release (extends `tests/test_user_api.py:392-410`,
  which already checks `session_fields` for a target of one's own).
- **Internals changed, no caller change:** the standard Agent's internal state and transitions replaced by a different
  implementation of section 3.4; the same client script gives the same statuses.
- **Independent implementation swapped in:** a second `std.session` written from Part I (lanes, record, relay) passes
  the same client and gateway tests; the gateway reads only the fields Part I names.
- **Without Registry, Provider or Agent:** `U` created directly by a definition with a custom target (no `SP`); a
  target that never uses `env`; no `std.agent` installed; `U` with no `r` at all.
- **Failure through published answers only:** a target that answers `uncertain`, one that never answers (the request
  stays `dispatched`, other conversations go on), one whose Worker is replaced mid-turn, and a provisioned service
  whose end call is refused: each client sees only the answers of section 6.

---

## Open questions

Settled on 26 December and now contract text: `Stop` to a target (§3.4), `U` without a Registry (§3.4), committed
limits (§5), `configure` per conversation (§3.3), `createSession` as external input only for now (§3.1), `revoke`
before production (§2.2), a session's Providers under the managed tree and how they end (§1), the lifetime policy (§5).

Settled on 27 December and now contract text: D (a manifest's optional operations are reference only, §3.4), E3
(aliases from a counter and `retired_exp`, §3.1; no Engine guarantee is relied on), E2 (an Interaction per
conversation, §3.4), C2 (the target's separate `admin` end to the managing party, §3.4 "Administration").

None left.

## Gaps found in the code

- A running `task` cannot be stopped, steered or inspected: it has no conversation entry (`user.py:819-823`).
- `close` answered with anything marks the conversation `closed` (`user.py:496-497`); with a target that then does
  not end, `end` never reaches `leaving` (`user.py:623`).
- A failed session leaves its obtained ends with `SP`, unused, for ever; a provisioned Sandbox made for it is never
  disposed (`provider.py:168-171`).
- `refused("result_too_large")` after a dispatch says "nothing changed" about a request that was carried out
  (`user.py:512-513`; acknowledged in `user-api.md` §3 but not consistent with README §2).
- Handlers depend on the Worker's `session_limits` and policy (`lanes.py:61`, `user.py:227`).
- `SP` keeps every session record, and `U` every closed conversation, for ever (`provider.py:149-152`, `user.py:497`).
- A delegation cannot be revoked (`user.py:401`).
- `U` sends no `Stop` to a target; a target that stays keeps the session in `ending` (`user.py:623`).
- `CONTROL` is defined twice, in `lanes.py:29` and `client.py:22`; they must change together.
- Status `making` is shown to clients but not documented in `user-api.md`.
- The per-session `agents` Provider is outside the withdrawal policy (`provider.py:227-228`).
- The master plan's and `programs.md`'s request stages, `programs.md`'s delegation scope, and `agent.md`'s
  conversation id disagree with the code (Part II §8).
