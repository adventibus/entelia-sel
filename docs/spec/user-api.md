# User-facing integration

**Status:** Phase 0 draft of [`plans/milestone-2.md`](../plans/milestone-2.md), for maintainer
approval. How applications reach logical services: through the External API and a User executor
(`sel.md` SEL1, SEL7.3), never through a Worker or the Admin API. Security: [`security.md`](security.md).

```
Management app ── Admin API ──────────────────────┐
User app ── gateway ── External API ── User executor ── SEL contracts ── Agent · Tool · Workspace
                                                   Engine · Store · Worker runtime (unchanged)
```

## 1. Boundary

- An application talks to the **gateway** (`entelia_session.gateway`), a deployment component outside
  the model (K4: the External API may be hosted in a gateway). It never commits, never holds a
  right, and never uses the Admin API.
- A user's requests become external inputs of **that user's User executor** `U`, which commits them
  under `BoundAuthorized` (SEL7.3). Results come back from `U`'s committed data (K4 egress), filtered
  to the items `Visible` to the authenticated user (SEL21.4).
- The Management App (Milestone 1.5) is unchanged and stays an operator tool.

## 2. Server additions (decisions G1, G2; not Engine changes)

### 2.1 `GET /v1/external/{alias}/data` [K4 egress]

Alias credential. `200 {generation, journal_length, data}`: the committed data of the executor the
alias is bound to, read in one transaction; `404 unknown_alias`; `410 ended` when the executor has
ended. It is a read: no transition, no effect on Executable. A later restore can roll back what was
observed (K4). It exposes exactly what K4 calls "observing committed data"; nothing else of the
executor (endpoints, payloads) is returned.

### 2.2 The exposure credential [I, access control]

`exposure_token_file` in the server configuration: a credential whose only operation is
`PUT /v1/exposure/{alias}` `{executor, worker, right}`. It binds the alias only if `(worker, right)`
is the executor's **current** right, and only if the alias is unbound or already bound to that
executor. It cannot rebind, unbind, list, revoke, restore or inspect. The Workers that host User
executors and the Session Provider bind their aliases with it, in the activation that holds the
right (the SDK's `on_activation` hook). The gateway does not hold it: G1 answers `404` for an
unbound alias.

**Trust assumption.** The exposure credential is given to the Workers that host exposed programs,
which are already trusted with the executors whose rights they hold (they commit for them). Its
authority is exactly that: a holder can expose an executor it holds the current right of, under an
alias no other executor has. It cannot take over another session's alias, remove it, or expose an
executor it does not run. Which alias a program binds is the program's (`alias_of`): a Worker
running a faulty program could bind a free alias such as another session's future
`session.<id>`; the gateway therefore checks, from the alias's committed data, that the executor
is a User executor of that session and principal before using it (§3).

## 3. Gateway API (v1)

| Operation | Meaning |
|---|---|
| `POST /v1/sessions` with `Authorization: Bearer <user credential>` → `202 {session}` | authenticates with the IdP adapter; mints a `sessions` assertion; submits `createSession` to the `sessions` alias; writes the token file of alias `session.<id>` |
| `GET /v1/sessions/{id}` → `{ready, ended}` | ready once `U` is exposed and its data shows the session accepted; `ended` (and not ready) once its `end` is admitted. `U` stays, to answer a repeated `end` and refuse new work `ended`, until the client has released every request (I0′: `release` past the last `seq`; requests without `seq` are never released, and the session then stays). Then `U` ends itself and every executor made for the session (its registry, UI, subagent provider and Sandbox), within the scheduler's idle offer interval, and this answers `404`. What the session wrote to the user's workspace stays |
| `POST /v1/sessions/{id}/requests` `{key, op, …}` → `202` | submits `{op, key, assertion, …}` to `session.<id>`; the key is the client's (I2) |
| — the requests `U` takes ([`agent.md`](agent.md) §8) | `task {text}` (the default op: a one-shot conversation), `open` → `{conversation}`, `message {conversation, text}`, `stop {conversation}`, `close {conversation}`, `refresh {conversation}`, `end`, `respond`, `delegate`, `file {action, path, …}`; each answered in the request's result |
| `GET /v1/sessions/{id}/requests/{key}` → `{status: accepted|dispatched|done|conflict|unknown, result?}` | reads `U`'s committed data (§2.1) and returns the item only if `Visible` to the authenticated user |
| `GET /v1/sessions/{id}/prompts` → `[{prompt, question, status, answer?, by?}]` | User Interaction prompts addressed to the user, from `U`'s record: `pending`, or `resolved` with its resolution |
| `POST /v1/sessions/{id}/prompts/{iota}` `{key, answer}` | a `respond` request to `U`; its result is the prompt's resolution (the recorded one if it was already resolved) |

**Files** (added 2026-12-14, production.md D). `file {action: read|write|list|stat|delete, path,
encoding?, text?, data?, exclusive?}` is the session principal's own (not delegable). `U` sends
exactly that call to the Workspace through its own scoped end of the session's workspace service, so
the Workspace answers within the principal's scope (`out_of_scope` otherwise). With `encoding:
base64`, `data` carries any bytes. The answer is committed in the request's record (as every answer
is), so text or data is bounded to 1 MiB characters per request. The contract checks verify that a
dispatched `file` request is one call, the admitted one, through that end.

**History.** A conversation's history is the transcript its Agent archives in the principal's own
workspace, `<home>/conversations/<session>/<c>/transcript/<seq>-<digest>.json` (by session: two
sessions may name a conversation alike; `agent.md`; a hash chain,
`entelia_agent.harness.transcript` reads it back). The user reads it with `file` (`list`, `read`).
`U`'s settled request records are not a history: T0′ may drop them.

**Settings.** `<home>/settings.json` in the principal's workspace, written with `file`. When `U`
dispatches a task or opens a conversation, it reads the file through its workspace end. It keeps
only the fields the target's `overrides` names, with their JSON types (the standard definition:
`limits`), commits them in the request as `settings`, and gives them to the Agent. The contract
checks verify that the Agent's parameters are the target's, overlaid only by those recorded
settings.

**Streamed output.** `GET /v1/sessions/{id}/stream?from=<n>&wait=<s>` → `text/event-stream`: the
session's inference deltas whose sequence number `id` is `n` or later, each `{id, turn, n, delta |
end, committed: false}`. `id` is the session's own counter, never reused; the gateway keeps the last
2,000. A reader behind them gets first `{id: n, gap: {from, to}, next, committed: false}`: the
deltas `from`…`to−1` are gone, the committed history covers them, and it reads on from `next`. It
is the principal's only, and is held in the gateway's memory, never stored. The committed answer is
the result; a delta may be missing or repeated (proposals/package-lifecycle.md §3).

**Releasing the record (I0′, approved 2026-12-14; proposals/ingress-record-release.md §2).**
- A request may carry `seq`, a non-negative integer that the client increases with each request
  of the session, alongside its `key`.
- The client may send `POST /v1/sessions/{id}/requests` `{op: "release", below: b}` once every
  request with `seq < b` is `done` and its result has been read; it never sends one with
  `seq < b` again.
- `U` then raises its watermark `low` to `max(low, b)` and drops the settled entries with
  `seq < low`. The release itself is not recorded, so it never grows the record.
- A request with `seq < low` is answered `409 {error: "released"}` by the gateway and is
  ignored by `U`: it is never executed again.
- `GET …/requests/{key}` also returns `low`: a key whose `seq` is below it was released (its
  status reads `unknown`).
- Requests without `seq` are never released. Only the session's principal releases.

**Status meanings.** `accepted`/`dispatched` are committed states of `U`'s ingress record;
`done` means a reply was committed by `U`; `unknown` means nothing is committed for the key (yet,
or after a restore). No status promises that a reply will come (no liveness). Every status is
"as of the generation and journal length returned".

## 4. Contracts for future user screens

User-facing screens are built in the application milestone on these contracts only. No user screen
is built before them; the Management App gains nothing from them.
