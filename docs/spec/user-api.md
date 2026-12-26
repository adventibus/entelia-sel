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
| `POST /v1/sessions` with `Authorization: Bearer <user credential>` → `202 {session}` | authenticates with the IdP adapter; mints a `sessions` assertion; submits `createSession` to the `sessions` alias. `429 {error: "no_room"}`, nothing submitted, when the Session Provider's committed record shows it full (`open_count` at `max_open`, or no room left for a failed creation's clean-up: `held_count + held_reserved` at `keep_held`); `429 {error: "too_many_inputs"}` when the caller already has `max_pending_inputs` (16) inputs submitted to the Session Provider and not yet taken (the gateway's admission, session.md C1). The session's alias is `session.<id>-<n>`, `n` the Provider's counter in base 36, read from its record; the gateway writes its token file once the record names it |
| `POST /v1/sessions/{id}/acknowledge` → `202` | an operator (`sessions:acknowledge`) takes over the clean-up a failed creation left unconfirmed (session.md A7): submits `acknowledge` to the `sessions` alias. `404` for no such record, `409 {error: "not_held"}` for a record that is not `held`, `409 {error: "end_call_out"}` while its end call is still out |
| `GET /v1/me` → `{principal, home}` | who the credential names, and their folder in the Workspace |
| `GET /v1/sessions` → `{sessions: [{session, ready, ended, held?}], open, held}` | the caller's own sessions that still exist, from the Session Provider's record; not those delegated to the caller. `held`: a failed creation whose clean-up is not confirmed; `open` and `held` (top level) the Provider's counts |
| `GET /v1/sessions/{id}` → `{ready, ended, alias, conversations}` | ready once `U` is exposed and its data shows the session accepted; `ended` (and not ready) once its `end` is admitted. `U` stays, to answer a repeated `end` and refuse new work (`409 ended`), until every request is released (the last release ends the session). Then `U` ends itself and every executor made for the session (its registry, UI, subagent provider and its Agents' Sandboxes), within the scheduler's idle offer interval, and this answers `404`. What the session wrote to the user's workspace stays |
| `GET /v1/sessions/{id}/lanes`, `PUT …/lanes/{lane}`, `POST …/lanes/{lane}/close` | the caller's lanes: number ranges reserved for one client (below) |
| `POST /v1/sessions/{id}/requests` `{lane, seq, generation, op, key?, …}` → `202 {seq}` | submits `{op, lane, seq, key?, assertion, …}` to the session's alias `session.<id>-<n>`, fenced by `generation`; a request is identified by its `seq` (I2); `key` is the client's own label, compared by nothing |
| — the requests `U` takes ([`agent.md`](agent.md) §8) | `task {text?, input?}` (the default op: a one-shot conversation), `open` → `{conversation}`, `message {conversation, text?, input?}`, `stop {conversation}`, `close {conversation}`, `refresh {conversation}`, `steer {conversation, text}`, `configure {conversation, settings}` (only the target's `overrides`: else `refused("not_settable: <field>")`), `inspect {conversation}`, `end`, `respond`, `delegate`, `revoke {to, scope}`, `file {action, path, …}`; each answered in the request's result; another op is `refused("unknown_op")`. `end` answers `ok {}` or `ok {cleanup_required: {services?, conversations?}}`: a conversation still `stopping` (its target answered `close` and stays: told to `Stop`), `left` (a later `end` gave its end back), or `{ended: …}` (its target's own ending result, session.md A8). The entry of an `end` naming a `stopping` conversation is not released before it ends |
| `GET /v1/sessions/{id}/lanes/{lane}/requests/{seq}` → `{status: accepted|dispatched|done|refused|retired|unknown, result?, own?, reason?, observation?, conversation?, conflict?, generation, journal_length}` | reads `U`'s committed data (§2.1) and returns the item only if `Visible` to the authenticated user (the lane's owner, and the principal). `result` and `observation` are two things: see "Request records" below |
| `GET /v1/sessions/{id}/prompts` → `[{prompt, kind, conversation, question, …, status, answer?, by?}]` | User Interaction prompts the authenticated user may observe (below), from `U`'s mirror: `pending`, `resolved` with the service's resolution, or `withdrawn`. `kind` says what is asked, with fields of its own ("Prompts" below) |
| `POST /v1/sessions/{id}/prompts/{iota}` `{lane, seq, generation, answer}` | a `respond` request to `U` on a control lane: `accepted`, `dispatched` (its `Respond` written on ι), then `done` with the service's reply to it: the resolution `{answer, by}`. A response that was not dispatched gets no result; once the prompt is settled it shows an `observation`. `done` at once, as `U`'s own answer, with `refused("not_permitted")` from a user `U`'s policy does not allow, `refused("not_responder")` from a user the question excludes, `refused("unknown_prompt")` for a prompt `U` does not hold |
| `GET /v1/sessions/{id}/effects` → `{unresolved, effects_abandoned, generation, journal_length}` | external effects whose outcome is not known (below); the principal, and a delegate granted `resolve` |
| `POST /v1/sessions/{id}/effects/{call_id}` `{lane, seq, generation, disposition, evidence?, note?}` → `202 {seq}` | a `resolve` request to `U` on a control lane: what the user says became of the effect (below) |

**Structured input** (added 2026-12-22). A `task` or `message` carries a `text`, an `input` (a JSON object) or
both. `U` checks only their form and size (a request's bound, as for a text) and gives them to the session's
target unchanged, in the same op: `{op: task|message, text?, input?}`. What `input` means is the target's: an
application that configures its own target type (`sessions.target`) reads it there and refuses what it does not
take; `std.agent` takes a text only. Authorization is unchanged (`session:task`, `session:message`). Once
dispatched, `U` keeps only the input's digest and size.

**Files** (added 2026-12-14, production.md D). `file {action: read|write|list|stat|delete|…, path,
encoding?, text?, data?, exclusive?, offset?, length?}` is the session principal's own (not delegable). `U` sends
exactly that call to the Workspace through its own scoped end of the session's workspace service, so
the Workspace answers within the principal's scope (`out_of_scope` otherwise). With `encoding:
base64`, `data` carries any bytes. The answer is committed in the request's record (as every answer
is), so both are bounded: one request carries at most 1.1 MiB, within a body of 1 MiB (`413
too_large`), and so does one answer. A `read` of a larger file is refused, `too_large: <size> bytes,
at most <n> in one read: read it in parts with offset and length`. With `offset` or `length` (bytes) a
`read` answers that part, `{text | data, size, next}`: the file's size, and the `offset` of the next
part (text is cut between characters). A `list` above the bound is refused `too_large`. The contract checks verify that a
dispatched `file` request is one call, the admitted one, through that end. A `read` and a `stat` of a file also
answer its `version`: a client that reads in parts starts again when it is another one.

**Files larger than one request** are written in parts (added 2026-12-17; programs.md §10.1). The client chooses an
id for the upload (`upload`, 1 to 128 characters, random) and sends, in every request of it, `path`, `upload`, and the
whole file's `size` in bytes and `sha256` (64 lower-case hexadecimal digits):

| `action` | Further fields | `ok` |
|---|---|---|
| `write_status` | — | `{next, ended, part_bytes, max_bytes}`: where the next part starts (0: nothing is there), the largest part, the largest file |
| `write_part` | `offset`, `data` (base64, at most `part_bytes` bytes) | `{next, size}` |
| `write_end` | `exclusive?` | `{size, version}`: the file is at `path` |
| `write_cancel` | — | `{}` |

1. `write_status`; 2. `write_part` from `next` on, one after another, each with the `next` of the answer before it;
3. `write_end`. Until then the old file, or none, is at `path`. **After any failure** (a lost answer, an
`unknown` outcome, a new session, a reload of the page) the client begins again at 1 with the same `upload`, and
continues; every one of these requests can be made again. It releases each request once read.

| Refusal | What the client does |
|---|---|
| `wrong_order: the next part starts at N`, `missing_part: the next part starts at N` | continues at `N` |
| `too_large: …` | the file, or the part, is above the limit it names: tells the user |
| `wrong_sha256: …` | the parts are gone: starts again at 0 (the file changed while it was read) |
| `conflict: …`, `beyond_size: …`, `bad_request` | a fault of the client: cancels |
| `exists` | `exclusive`, and another file is there: this upload is over |
| `ended` | this upload is done: another one needs another `upload` |
| `quota: …`, `too_many_uploads: …` | cancels or ends another upload, or waits: abandoned ones go after a day |
| `out_of_scope`, `read_only`, `not_a_file`, `unavailable` | as for `write` |

`entelia_session.client.SessionClient` has both directions: `upload(path, data)` and `download(path)`. Files are read
and listed also while the effect ledger cannot be used; writing waits for it.

**History.** A conversation's history is the transcript its Agent archives in the principal's own
workspace, `<home>/conversations/<session>/<c>/transcript/<seq>-<digest>.json`. `<c>` is the
conversation id `U` gave (`open`'s answer, or a `task`'s `conversation`): the name of the Agent's
spawn channel, never reused, so a restore never writes over an older transcript (`agent.md`; a hash chain,
`entelia_agent.harness.transcript` reads it back). The user reads it with `file` (`list`, `read`).
`U`'s settled request records are not a history: a release drops them (SEL7.3 I0).

**Numbers.** Bodies and answers carry any JSON number, fractions and large ones too, digit for digit
(programs.md §19): the `answer` of a `respond` may be `0.1`. Fields that count (`seq`, `at`, `below`,
`offset`, `length`) are integers, written without a fraction or exponent. `NaN` and the infinities are
no JSON: `400 bad_body`.

**Another format.** `503 {error: "state_format", type, found, accepts}` to a request about sessions: the
system's states are of a version this gateway's code does not read. Nothing is submitted, and repeating
the request does not help: the operator has to act ([`../operations/formats.md`](../operations/formats.md)).

**Settings.** `<home>/settings.json` in the principal's workspace, written with `file`. When `U`
dispatches a task or opens a conversation, it reads the file through its workspace end. It keeps
only the fields the target's `overrides` names, with their JSON types (the standard definition:
`limits`), commits them in the request as `settings`, and gives them to the Agent. The contract
checks verify that the Agent's parameters are the target's, overlaid only by those recorded
settings.

**Streamed output.** `GET /v1/sessions/{id}/stream?from=<n>&wait=<s>` → `text/event-stream`: the
session's inference deltas whose sequence number `id` is `n` or later, each `{id, conversation, turn,
n, delta | end, committed: false}`. `turn` counts within its `conversation`. `id` is the session's own counter, never reused; the gateway keeps the last
2,000. A reader behind them gets first `{id: n, gap: {from, to}, next, committed: false}`: the
deltas `from`…`to−1` are gone, the committed history covers them, and it reads on from `next`. It
is the principal's only, and is held in the gateway's memory, never stored. The committed answer is
the result; a delta may be missing or repeated (proposals/package-lifecycle.md §3).

**Lanes, numbers and release** ([`proposals/request-identity.md`](proposals/request-identity.md),
revision 5: the contract in full, with every answer code).
- A client reserves a **lane**, 1,024 consecutive numbers of the session, with `PUT …/lanes/{id}`
  `{at: next_seq, generation, kind}`; `id` is 32 random hex digits of its own. A `work` lane takes
  work (`task`, `open`, `message`, `refresh`, `file`, `delegate`); a `control` lane takes
  `respond`, `stop`, `close`, `end` and `resolve`. Each owner has at most one open control lane, so approving,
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
  work stops below them, so control, release and `lane_close` always have room. The bytes follow from
  the Engine's limit for one commit: a session holds about 2.7 MiB, with the room reserved for
  answers not there yet. **A client releases what it has read, and sends large files one after another.**
- A refusal for room is always told. `POST` answers `429 {error: "quota"}` when the committed state
  already shows it (nothing was submitted). After a `202`, the status of the request becomes
  `{status: "refused", reason: "quota"}`: nothing was done. Either way, the same `seq` may be sent
  again once something was released, and a lane is released past it like past a number never used. A
  request too large for any session is answered `413 {error: "too_large", max_bytes}`.
- Every mutating call carries the `generation` the client read; the Engine refuses the input if a
  restore has changed it (E-09). After a generation change, `unknown` and `retired` are unknown
  outcomes, never "not executed".

**Prompts** ([`proposals/interaction-lifecycle.md`](proposals/interaction-lifecycle.md), SEL-03
revision 2, approved 2026-12-16):
- `kind` says what is asked, and only the code that asks sets it: a question of the Model's is always
  `question`, whatever its words. A client decides by `kind`, never by the text, and shows the fields:

  | `kind` | Fields beside `question` | Asked by |
  |---|---|---|
  | `question` | — | the Model (`ui__ask`), or any program that asks in words |
  | `approve` | `tool`, `input` (the call waiting for the user's yes), `cut: true` if a long text in `input` was cut | the Agent, for a tool the operator's `approve` names |
  | `plan` | `plan: [{tool, reason}]` | the Agent, for a plan the Model proposed; `reason` and the tools' names are the Model's words |
  | `authorize` | `service`, `url` (`http:` or `https:`) | the Agent, for a service that needs the user's consent |

  `question` says the same in words, for a client that only shows text.

  Numbers in `input` are plain JSON numbers, digit for digit as the Model wrote them (`0.5`, `1e-7`,
  `0.30000000000000004`). `JSON.parse` rounds one of more than 17 digits; `question` has its text.
- `conversation` is the conversation the asker works for, the same id as in `open`'s answer and a
  `task`'s `conversation`; `null` if the asker names none.
- The User Interaction service resolves a prompt; `U` keeps a mirror of what it has read from the
  service. A `pending` prompt is "not resolved as of `U`'s last read", never "not resolved"; a
  `resolved` one is always the service's committed resolution, and never changes.
- The first response in `U`'s input order is dispatched: one `Respond` on the prompt's channel,
  naming the channel and the request. The service's reply names them too, and is that request's
  result. `by` is the user who answered: a delegate's response records the delegate, not the
  session's principal.
- A response that was not dispatched stays `accepted` and has no result. Once the prompt is settled
  it shows `observation: {status: "already_resolved", resolution: {answer, by}}` or
  `{status: "withdrawn"}`. A dispatched response whose prompt was withdrawn stays `dispatched` and
  shows `{status: "withdrawn"}`: nobody replied to it. Either is settled for `release`.
- Two restrictions decide who may answer a prompt, and a response must pass both: `U`'s policy
  (the principal and the users holding a `respond` delegation when `U` takes the prompt; a later
  delegation does not widen it), and the question's optional `responders` list. The service checks
  `responders` again, from the question it recorded, and refuses a response it excludes
  (`not_responder`): nothing changes, and nothing more is told.
- Who may see a prompt and its resolution: a user `U`'s policy allows and the question's `observers`
  list names; without one, its `responders`. Anyone else is shown neither, not even in the
  `result` or `observation` of a request (the responder still sees the result of their own).
- `withdrawn`: the asker no longer waits (its turn was stopped, its Agent closed, or the service
  ended) and nothing was resolved. A
  resolution the service committed is always delivered first: it is never shown `withdrawn`.
- A settled prompt (`resolved` or `withdrawn`) stays listed while a response naming it is
  unreleased, and among the last `session_limits.settled_prompts` settled prompts of the session
  (default 64; fewer if they are large, always the last one); then it is dropped and its channel closed. A pending prompt is never dropped.

**Uncertain effects** ([`proposals/external-effects.md`](proposals/external-effects.md), SEL-04). A
tool call may have acted outside and its answer be lost: its effect is `uncertain`. The system never
repeats it, and does not make the same call again, until a person says what became of it.

- A `message` or `task` result lists its uncertain calls: `ok {text, uncertain: [{tool, req,
  call_id}]}`. `req` is left out where the answer has no room for it. An answer too large to keep
  (`result_too_large`) still has its uncertain calls in the list below.
- `GET …/effects`:
  - `unresolved`: `[{call_id, conversation, tool, req, resolvable}]`, as of `U`'s last read, the last
    256. `req` is the request, shortened, its numbers as they were sent, or `null` if there was no room for it. An Agent that ends gives the session the right to settle what it
    leaves (agent.md §5.6a), so the effects of a `task` or a closed conversation can still be settled.
    `resolvable: false`: there is no such right (the tool gave none), and only the operator can settle it
    (`entelia-effects`).
  - `effects_abandoned`: `[{call_id, op, intent, effect}]`, or `null` if this gateway cannot tell.
    After a restore, what the session's removed history had done outside. `intent` is `rolled_back`
    (abandoned) or `unknown`; `effect` is `finished`, `failed`, `running`, `unknown` or `none`. It
    is a report: nothing is undone and nothing is repeated. An effect is the session's by the end its call came
    through: the operator's reconciliation (X5 step 5) finds who holds that end's other side in the present
    history, and records the session if it is the session's `U`, a target `U` spawned for one of its conversations, or a
    subagent made through the session's agents provider for one of those, or for another such subagent, by the end
    chain: the end its parent Agent keeps for it (agent.md §5.7, `helpers[id].end`) (`provenance.session`). The ends are per session (each session derives its own end of a service, session.md
    §4.4, and makes its own Sandboxes), so no end is held for two sessions; no Agent writes an attribution field
    into a tool call (agent.md I.6.3). A call whose end nobody of a session holds any more is listed to the
    operator only (`entelia-effects effects`).
- `POST …/effects/{call_id}`, or `POST …/requests` with `{op: "resolve", call_id, …}`:
  - `disposition`: `happened` or `not_happened`. `evidence` and `note`: text of at most 1,024
    characters each, kept in the records and shown to the Model: no secrets.
  - It is numbered, retried and released like every request. Its result:

| Result | Meaning |
|---|---|
| `ok {resolution}` | decided, once. `resolution` is `{resolution_id, call_id, disposition, by, under, at, evidence, note, basis, retry}`; `under` is `principal` or `delegation`; `retry` is `new_call_allowed` (`not_happened`) or `none`. The Model is told what the person said, as a statement. A new call is the Model's own, under a new `call_id` |
| `refused("may_still_complete")` | `not_happened` cannot be accepted: nothing shows that the call can no longer complete. The effect stays uncertain; ask again later, or say `happened`. For a sandbox command this is also the answer while files it changed wait in the sandbox: the next command in it writes them to the Workspace, where they can be looked at |
| `refused("evidence_required")` | `not_happened` is possible: the processes of the call are gone and left nothing to be written. Say in `evidence` what was looked at |
| `refused("contradicted")` | the service itself says otherwise |
| `refused("already_resolved")` | it has a resolution; the first stands |
| `refused("unknown_effect")` | no such unresolved effect (never, or settled before the conversation's last 64) |
| `refused("closed")` | its conversation is ending; ask again once it has ended |
| `refused("no_service")` | the conversation no longer holds the tool |
| `refused("unknown_call")` | the tool's ledger has no such call made by this conversation |
| `refused("bad_request")` | malformed |

  - While the tool's ledger cannot be used the request stays `dispatched`: the answer comes when it can.
  - `basis` says on what it was accepted: `statement`, `reconciled`, `never_started`, `deadline` or
    `process_gone`.
- `resolve` is granted as `session:resolve`, and may be delegated. After `end` it is refused (`409 ended`).

**Status meanings.** `accepted`/`dispatched` are committed states of `U`'s ingress record;
`done` means an answer was committed by `U` (`own: true`: its own, no reply to a dispatch); `refused` means `U` had no room for it and did nothing; `retired` means the `seq` was released; `unknown` means
nothing is committed for the `seq` in that lane (yet, or after a restore). No status promises that a reply will come (no liveness). Every status is
"as of the generation and journal length returned".

**Request records** (Formal v0.1.2 SEL7.3). A request `m` with key κ (its `seq`) has, in Formal, a
`record` (`accepted(m)` or `dispatched(m, route)`), possibly a `result`, and κ may be `retired`,
`acknowledged` by an input. A `result` exists only if `m` was dispatched and a reply naming κ was
read (`ResultsGrounded`). `U`'s entry maps to it so:

| `U`'s entry | `record` | `result` | `retired`, `acknowledged` |
|---|---|---|---|
| none, `seq ≥ low` (never taken, or the input refused before it was recorded: unauthorized, misplaced, over a limit; the last is shown `refused`) | — | — | no |
| `accepted`, `deriving`, `ready`, `reading` | `accepted(m)` | — | no |
| `dispatched` | `dispatched(m, route)` | — | no |
| `done` without `own` | `dispatched(m, route)` | `out` | no |
| `done` with `own: true` | `accepted(m)` | — (`out` is `U`'s own answer) | no |
| a `respond` with an `observation` | `accepted(m)` or `dispatched(m, ι)`, as its status says | — | no |
| removed, `seq < low` (`retired`) | — | — | yes, by the `release` input whose `low` covers it (lane field `by`) |

`U`'s own answers are the executor's refusal, or the outcome of something `U` did itself. They are
never a task result: the request was dispatched to nobody, and stays so (but for `result_too_large`,
where the operation may have taken effect: it ran, and the effect ledger has its outcome, programs.md §18).

| `op` | dispatched as | result | `U`'s own answers (`own: true`) |
|---|---|---|---|
| `task` | the call to the Agent made for it | the Agent's reply | `bad_request`, `bad_target` |
| `open` | — (`U` makes the Agent itself) | — | `ok {conversation}`, `bad_target` |
| `message`, `stop`, `close`, `refresh` | the call to the conversation's Agent | the Agent's reply | `unknown_conversation`, `closed`; `message`: `bad_request`; `stop`: `already_stopped` |
| `resolve` | the call to the conversation's Agent | the Agent's reply | `unknown_effect`, `closed`, `bad_request` |
| `file` | the call to the session's Workspace | the Workspace's reply | `bad_request`, `no_files`, `quota` (a read whose answer has no room) |
| `respond` | `Respond` on ι | `Resolved`, or `NotAdmitted` (`refused`), naming it | `unknown_prompt`, `not_authorized`, `not_responder` |
| `delegate` | — | — | `ok`, `denied`, `bad_request` |
| `end` | — | — | `ok {cleanup_required?}`, `bad_request` |
| any other | — | — | `bad_request` |
| any of them | — | — | `too_large`, `bad_request`: refused before anything of it was kept; `result_too_large`: it was dispatched and answered, and the answer was above its room (R9) |

`release`, `reserve` and `lane_close` are not requests: they have no `seq` and no entry. A `release`
retires only entries that are settled: `done`, or a `respond` with an `observation`. Formal's I0
would let an acknowledgement retire any entry; `U` takes one only when nothing more will happen.

**A question nobody answers.** SEL has no cancellation of a question, and the service removes no
`intent`. Formal SEL10 gives two ways to end one, and both are ordinary here:
- *an answer that means it:* a user the question and `U`'s policy admit answers with whatever the
  asker reads as "withdrawn". It is admitted, recorded, told and released like any answer;
- *the end of the service:* at the session's end `U` stops it. It gives its ends back and ends with
  the intent recorded; a new session has a new service, and the asker asks anew.

`Withdraw` (an asker's turn stopped, or its Agent closing) is neither and ends no question: the
service stops taking answers for it (it gives ι back), tells the asker `uncertain`, and keeps the
intent for its life. That `U` then shows `withdrawn` is an observation of the channel, not a
resolution.

## 4. Contracts for future user screens

User-facing screens are built in the application milestone on these contracts only. No user screen
is built before them; the Management App gains nothing from them.
