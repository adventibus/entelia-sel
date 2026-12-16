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
| `GET /v1/sessions/{id}` → `{ready, ended}` | ready once `U` is exposed and its data shows the session accepted; `ended` (and not ready) once its `end` is admitted. `U` stays, to answer a repeated `end` and refuse new work (`409 ended`), until every request is released (the last release ends the session). Then `U` ends itself and every executor made for the session (its registry, UI, subagent provider and Sandbox), within the scheduler's idle offer interval, and this answers `404`. What the session wrote to the user's workspace stays |
| `GET /v1/sessions/{id}/lanes`, `PUT …/lanes/{lane}`, `POST …/lanes/{lane}/close` | the caller's lanes: number ranges reserved for one client (below) |
| `POST /v1/sessions/{id}/requests` `{lane, seq, generation, op, key?, …}` → `202 {seq}` | submits `{op, lane, seq, key?, assertion, …}` to `session.<id>`, fenced by `generation`; a request is identified by its `seq` (I2); `key` is the client's own label, compared by nothing |
| — the requests `U` takes ([`agent.md`](agent.md) §8) | `task {text}` (the default op: a one-shot conversation), `open` → `{conversation}`, `message {conversation, text}`, `stop {conversation}`, `close {conversation}`, `refresh {conversation}`, `end`, `respond`, `delegate`, `file {action, path, …}`; each answered in the request's result |
| `GET /v1/sessions/{id}/lanes/{lane}/requests/{seq}` → `{status: accepted|dispatched|done|retired|unknown, result?, conversation?, conflict?, generation, journal_length}` | reads `U`'s committed data (§2.1) and returns the item only if `Visible` to the authenticated user (the lane's owner, and the principal) |
| `GET /v1/sessions/{id}/prompts` → `[{prompt, question, status, answer?, by?}]` | User Interaction prompts the authenticated user may answer (both restrictions, below), from `U`'s mirror: `pending`, `resolved` with the service's resolution, or `withdrawn` |
| `POST /v1/sessions/{id}/prompts/{iota}` `{lane, seq, generation, answer}` | a `respond` request to `U` on a control lane: `accepted`, `dispatched` (its one `Respond` written on ι), then `done` with the service's resolution `{answer, by}`; `done` at once with the resolution if the prompt is already resolved, `refused("withdrawn")` if it is withdrawn, `refused("not_authorized")` from a user `U`'s policy does not allow, `refused("not_responder")` from a user outside the asker's restriction, `refused("unknown_prompt")` for a prompt `U` does not hold |

**Files** (added 2026-12-14, production.md D). `file {action: read|write|list|stat|delete, path,
encoding?, text?, data?, exclusive?}` is the session principal's own (not delegable). `U` sends
exactly that call to the Workspace through its own scoped end of the session's workspace service, so
the Workspace answers within the principal's scope (`out_of_scope` otherwise). With `encoding:
base64`, `data` carries any bytes. The answer is committed in the request's record (as every answer
is), so text or data is bounded to 1 MiB characters per request. The contract checks verify that a
dispatched `file` request is one call, the admitted one, through that end.

**History.** A conversation's history is the transcript its Agent archives in the principal's own
workspace, `<home>/conversations/<session>/<c>/transcript/<seq>-<digest>.json`. `<c>` is the
conversation id `U` gave (`open`'s answer, or a `task`'s `conversation`): the name of the Agent's
spawn channel, never reused, so a restore never writes over an older transcript (`agent.md`; a hash chain,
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

**Lanes, numbers and release** ([`proposals/request-identity.md`](proposals/request-identity.md),
revision 5: the contract in full, with every answer code).
- A client reserves a **lane**, 1,024 consecutive numbers of the session, with `PUT …/lanes/{id}`
  `{at: next_seq, generation, kind}`; `id` is 32 random hex digits of its own. A `work` lane takes
  work (`task`, `open`, `message`, `refresh`, `file`, `delegate`); a `control` lane takes
  `respond`, `stop`, `close` and `end`. Each owner has at most one open control lane, so approving,
  stopping and ending never wait for room among work.
- Every request names its lane and a `seq` in it. The same `seq` with the same request is a retry
  and changes nothing; with another request it is a conflict (`conflict: true`; the first result
  stays readable). The same `key` under two numbers is two requests.
- `POST …/requests` `{op: "release", lane, below, generation}`, by the lane's owner or the
  principal, once every entry under `below` is `done` and read: the entries go, and the lane
  records `low = below` and who released it. A released `seq` reads `retired` and is never taken
  again (`409 released`). A lane released to its end is dropped.
- `POST …/lanes/{id}/close` fences a lost client's lane: no new request is taken in it; its entries
  settle and stay readable until released. It closes no conversation.
- Delegates act in their own lanes: a delegation names `reserve` (and `release`, `lane_close`) as
  well as the operations it allows. Allow grants them as `session:reserve`, `session:release` and
  `session:lane_close`.
- Session limits (`session_limits` in the deployment configuration) bound lanes, entries and bytes;
  work stops below them, so control, release and `lane_close` always have room.
- Every mutating call carries the `generation` the client read; the Engine refuses the input if a
  restore has changed it (E-09). After a generation change, `unknown` and `retired` are unknown
  outcomes, never "not executed".

**Prompts** ([`proposals/interaction-lifecycle.md`](proposals/interaction-lifecycle.md), SEL-03
revision 2, approved 2026-12-16):
- The User Interaction service resolves a prompt; `U` keeps a mirror of what it has read from the
  service. A `pending` prompt is "not resolved as of `U`'s last read", never "not resolved"; a
  `resolved` one is always the service's committed resolution, and never changes.
- One `Respond` is written per prompt, for the first response in `U`'s input order; every response
  to the prompt is answered with the one resolution. `by` is the user who answered: a delegate's
  response records the delegate, not the session's principal.
- Two restrictions decide who may answer a prompt, and a response must pass both: `U`'s policy
  (the principal and the users holding a `respond` delegation when `U` takes the prompt; a later
  delegation does not widen it), and the asker's optional `responders` list, carried with the
  prompt. Only users both admit see the prompt.
- `withdrawn`: the asker no longer waits (its turn was stopped, its Agent closed, or the service
  ended) and nothing was resolved. Responses waiting for it are `refused("withdrawn")`. A
  resolution the service committed is always delivered first: it is never shown `withdrawn`.
- A settled prompt (`resolved` or `withdrawn`) stays listed while a response naming it is
  unreleased, and among the last `session_limits.settled_prompts` settled prompts of the session
  (default 64); then it is dropped and its channel closed. A pending prompt is never dropped.

**Status meanings.** `accepted`/`dispatched` are committed states of `U`'s ingress record;
`done` means a reply was committed by `U`; `retired` means the `seq` was released; `unknown` means
nothing is committed for the `seq` in that lane (yet, or after a restore). No status promises that a reply will come (no liveness). Every status is
"as of the generation and journal length returned".

## 4. Contracts for future user screens

User-facing screens are built in the application milestone on these contracts only. No user screen
is built before them; the Management App gains nothing from them.
