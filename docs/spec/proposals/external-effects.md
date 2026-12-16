# External effects across restore (SEL-04), revision 2

Status: **revision 2, approved for implementation on 2026-12-16 with the conditions of §6** (production.md §8.6). On 2026-12-16 the user approved the
direction of revision 1's X1–X6. That includes two choices:
- `uncertain`, never a result reused from an abandoned history;
- `nonrepeatable` Tool pools on a single host in the first release.

The user asked for this revision first (production.md §8.5).

Not claimed: exactly-once external execution, external rollback, or unrestricted live restore.
No Engine change and no Formal change. The ledger is part of `H_NR` and `H_F_T`, the hypotheses
SEL4 leaves outside the model.

## 1. Defects (from revision 1)

| # | Defect |
|---|---|
| D1 | `deduplicated` key `sha256(type, end, κ)`: after a restore, a different request under the same `(end, κ)` is answered with the old one's result |
| D2 | a `nonrepeatable` call that ran is invoked again after a restore: its intent went back with the state |
| D3 | effects of an abandoned history are not reported |
| D4 | `uncertain` can never be resolved; at 64 the Agent invokes no tool |

## 2. Construction

### X1. The external call identity

`call_id = sha256(JCS(I))`. JCS is the canonical JSON encoding of RFC 8785. `I` is:

| Field | Value |
|---|---|
| `v` | `1`, the identity version; a new version never equals an old one |
| `ns` | the system namespace: a random id made at bootstrap, committed in the Configurator, given to every Worker |
| `tool` | the Tool executor's channel-derived name, stable for its life and never reissued |
| `end` | the caller's end: the channel name, never reissued |
| `key` | κ |
| `op` | the operation |
| `target` | the target resource identity, from the program's `target(state, call)`: for example the Workspace root and scope, the Sandbox runtime id, the MCP server URL and account. Default: the Tool's configured backend identity |
| `req` | the request, canonical |

**Scope of the guarantee.** It prevents duplicate execution of *the same call identity*. The same
external action made through a new channel, a new key or another target is another call, and is
not detected. A rolled-back key counter gives a different request a different id. The *same*
request under the same `(end, κ)` after a restore is the same call, and is deduplicated.

The `deduplicated` class sends `call_id` as its idempotency key (fixes D1).

### X2. The effect ledger: atomic reservation, fail-closed

- A SQLite file per Tool pool, named by the Worker setting `effect_ledger`. It is outside the
  Engine's store and is never restored with it. Writes are `synchronous=FULL`.
- The ledger has an identity: `{ledger_id, ns}`, made at creation. The Tool's committed state
  holds the `ledger_id` it was bound to and `ledger_seq`, the highest reservation sequence it has
  committed.
- **Reservation is one atomic, durable operation:** `INSERT` under `UNIQUE(call_id)`, in a write
  transaction that also checks the fence (X5) and takes the next `seq`. It commits before the
  invocation starts.
  - the insert succeeds: this activation owns the call, and invokes;
  - `call_id` exists: never invoked again (D2). The intent completes `uncertain` (T3 holds: the
    view has the intent), except as in the class table (§3).
- **The row:**
  - `call_id`, `I`, `class`;
  - the intent's commit `(x, n)`;
  - `generation`;
  - the owning Worker process (pid, boot, start time);
  - `reserved_at`;
  - `state`: `reserved`, then `finished` or `failed`;
  - the result: a digest, and the body up to 64 KiB (X4).
- **A crash after the reservation and before the call** leaves the effect `uncertain`. This is
  accepted as the conservative choice.
- **Fail closed.** The Worker refuses to invoke, and leaves the intent open with no answer and
  `ledger_unavailable` in its health report, when:
  - the ledger is missing;
  - its `ledger_id` or `ns` differs from the committed one;
  - it fails its integrity check (SQLite `integrity_check` and a hash chain over rows);
  - its highest `seq` is below the Tool's committed `ledger_seq`, which means a stale copy, for
    example restored from an older backup.

  Nothing is invoked until an operator repairs the ledger. A new empty ledger is never made
  automatically: making one is an explicit operator command, refused while any intent is open.
- One Worker process or several on one host share the file. SQLite's write lock makes the
  reservation atomic across them.

### X3. Effects of an abandoned history: by provenance

A missing Tool record proves nothing: it is also the result of a normal release, of reclamation
(SEL-01) and of forget. The classification uses the intent commit `(x, n)` that the row records,
and the Engine's commit outcome (`GET /v1/engine/commits/{x}/{n}`, api.md §3.5):

| Outcome | Classified |
|---|---|
| `applied` | in the current history: a normal effect, whether or not its record has since been reclaimed |
| `rolled_back` | **abandoned**: the restore removed the commit that intended it |
| unavailable (beyond retention, or the ledger damaged) | **unknown**, never `abandoned` |

- Covered: every class that changes the outside world (`idempotent`, `deduplicated`,
  `nonrepeatable`; §3).
- The Tool pool's command `effects` lists abandoned and unknown rows.
- The Session reports those of the principal's own sessions (`effects_abandoned`, with their
  `call_id`).
- An abandoned or unknown effect is reported, never undone, never repeated.

### X4. Resolving `uncertain`, by exact call identity

`resolve {call_id, generation, disposition, evidence, note}`:
- it goes from the principal, or a delegate granted `resolve`, through `U`, to the Agent that
  holds the uncertainty;
- `generation` is the one the caller read. A different generation is refused, as with every
  generation-fenced request (SEL-02);
- `disposition` is `happened` or `not_happened`.

**Durable.** The resolution is committed in the Agent's state, and the Tool pool's ledger records
it too. Each holds:
- the resolving principal, and the delegation or assertion that allowed it;
- the time and `call_id`;
- the evidence (bounded text, no secrets);
- the retry policy that results.

One resolution per `call_id`. A second one is refused `already_resolved`, whatever its
disposition (EF-07).

**`not_happened` permits a new call only when the earlier invocation cannot still complete.**
That needs one of:
- the ledger row is `finished` or `failed`;
- the owning process is proven gone (pid with boot and start time) and its right has ended;
- the Tool's declared `call_deadline_ms` has passed since `reserved_at`.

Otherwise the resolution is refused `may_still_complete`, and the call stays uncertain. A new
call is always a new call, with a new key and a new `call_id`, made by the Agent's own decision.
Nothing is ever repeated automatically.

**`happened`** puts the operator's statement and the ledger's recorded result body (if any) in
the transcript, as a statement, never as the tool's answer.

**Results for the operator.** The body is kept up to 64 KiB, beyond that only a digest. It is
readable only through the Tool pool's admin command, under the pool's operator credential, and
it is kept for as long as the row is kept. Results are already subject to the rule that secrets
never enter results.

### X5. Restore with external effects: an administered procedure

For a system with `nonrepeatable` or `deduplicated` Tools, a restore is an administered
procedure. Unrestricted live restore is not claimed.

1. **Fence.** Set the ledger fence. From then on, every reservation is refused `fenced`, checked
   in the reservation's own transaction, and no new effect starts. Intents stay open and
   unanswered.
2. **Drain.** Wait until every `reserved` row is `finished` or `failed`, or its process is proven
   gone. A row that stays reserved is listed and then counted `uncertain`.
3. **Check the ledger:** identity, integrity and `seq` (X2). Take a backup of the ledger.
4. **Engine restore,** with `expected_generation`.
5. **Reconcile effects:** classify the rows by provenance (X3); report abandoned, unknown and
   uncertain effects.
6. **Reconcile packages and Worker credentials** (package switch, C5).
7. **Unfence.** Workers resume.

Effects stay fenced until step 7. The runbook is `docs/operations/restore.md`.

### X6. Single host, one ledger

- A pool of `nonrepeatable` or `deduplicated` Tools runs on one host in the first release.
- Every Worker of the pool binds to the same ledger. A Worker whose ledger identity differs from
  the Tool's committed `ledger_id` refuses the executor (X2).
- Several processes on the host share the ledger through X2's atomic reservation.
- A distributed ledger is later work.

### X7. Retention and disaster recovery

- **Retention.** A row is needed while a restore could still bring back a state before its
  intent. Once the Engine's horizon (forget) is past the intent's commit, no restore can do that.
  The row is then removed after `ledger_audit_days` (default 90), with its resolution. Unresolved
  and `reserved` rows are never removed.
- **Disaster recovery.** Back up the ledger **after** the store's backup, never before.
  - A ledger ahead of its store is safe: extra rows only refuse calls.
  - A ledger behind its store fails closed (X2): the operator must use a newer ledger backup, or
    accept the gap explicitly, by a command that records the decision and marks every intent
    above the gap `uncertain`.

## 3. Effect classes

| Class | Reserved in the ledger | A second reservation of the same `call_id` | Reported by X3 |
|---|---|---|---|
| `read` | no | not applicable | no |
| `idempotent` | yes, without refusing an existing row | invoked again (harmless by the class) | yes |
| `deduplicated` | yes | invoked again with the same `call_id`, which the service deduplicates, while `reserved_at` is within the declared `dedup_ttl_ms`; past it, `uncertain` (EF-09) | yes |
| `nonrepeatable` | yes | never invoked: `uncertain` | yes |

A Tool whose class is unknown is `nonrepeatable`.

An operation that changes nothing outside, of a Tool that is `idempotent` or `deduplicated` for its others
(`READS`: a Workspace's `read`, `list`, `stat`, `write_status`), is treated here as `read`: there is no effect to
report after a restore, and none that needs the ledger first. Its class in SEL4 stays the Tool's
(programs.md §5). It is served while the ledger is lost or fenced.

## 4. Tests

| ID | Test | Passes when |
|---|---|---|
| EF-01 | the same `call_id` reserved by two Worker processes at once | the external call starts at most once |
| EF-02 | a crash after the reservation, before the call | no automatic second call; `uncertain` |
| EF-03 | a crash right after the external success, before the commit | the row survives; `uncertain`; never repeated |
| EF-04 | a normal record released and reclaimed | classified normal (`applied`), never abandoned |
| EF-05 | a restore during an external call (X5) | fenced: no new effect; no duplicate; no result reused |
| EF-06 | ledger missing, foreign, damaged, or restored from an older backup | the Worker refuses to invoke; nothing is made automatically |
| EF-07 | two resolutions of one `call_id`, the same and opposite | the first is kept; the second refused `already_resolved` |
| EF-08 | the same request in another system namespace, another target, another principal | different `call_id`s; no result or permission crosses |
| EF-09 | a `deduplicated` row older than `dedup_ttl_ms` | `uncertain`, never sent again |
| EF-10 | 100 000 rows over a long run with forget | rows past the horizon and the audit period removed; open ones kept; the file stays bounded |
| EF-11 | an external call that completes after a `not_happened` attempt | the resolution is refused `may_still_complete` until it cannot complete; no second call |
| D1–D4 | revision 1's tests, kept | as in revision 1 |
| checker | mutation tests: an invocation without a reservation; a second invocation of one `call_id`; an unauthorized resolution; an abandoned classification from a missing record | each is detected, by tag |

## 5. Decisions asked

- Approve X1–X7 and the class table of §3.
- The defaults: a 64 KiB result body, `ledger_audit_days` 90, `call_deadline_ms` declared by each
  Tool (no default: without it, `not_happened` needs proof that the process is gone).

## 6. Conditions of the approval (2026-12-16), part of this specification

**C-a. Remote effects (amends X4).**
- A dead Worker, an expired client timeout or a ledger row `failed` is no proof that a remote
  effect cannot still complete.
- `not_happened` permits a new call only with backend evidence:
  - **remote:** an authoritative check by the service (`Tool.reconcile(call_id, row)` → `happened
    | not_happened | unknown`, declared per Tool; without it, `not_happened` is refused);
  - **local process effects:** the whole process tree is gone (by identity) and the external
    resource it changed has been checked.
- Each Tool declares two limits, kept apart: `client_wait_ms`, how long the Worker waits, and
  `effect_deadline_ms`, after which the backend guarantees the operation can no longer complete.
  Only the second, and only when the backend guarantees it, counts as evidence.

**C-b. Ledger completeness (amends X2 and X7).**
- The committed `ledger_seq` cannot detect a reservation that was made, invoked and lost before
  its commit when the ledger is put back to the watermark, nor a loss caused by a rollback. So
  the ledger keeps a **completeness proof**:
  - a hash chain over all rows;
  - its head and `seq` written to a second file (`<ledger>.head`), synced after each reservation;
  - at each backup, a **recovery range** recorded with the Engine backup: the Engine journal
    length and the ledger `seq` and head.
- **A backup set** is taken only with effects fenced (X5 step 1). Its ledger then covers every
  reservation the store's history can name.
- **Fail closed:** a Worker invokes only when the ledger's chain verifies and its head equals the
  head file, or a recorded recovery range. Otherwise completeness is unproven and every
  `nonrepeatable` or `deduplicated` invocation is refused (`ledger_incomplete`).
- **Recovery from an unproven gap** is an operator decision, recorded with its author. It must
  account for:
  - the current open intents, made `uncertain`;
  - effects that a restore may have removed: everything after the recovery range is reported
    `unknown`.

  A new empty ledger never restores safety by itself.

**C-c. One authoritative resolution (amends X4).**
- The **Agent's commit** is the decision point. The resolution carries a `resolution_id` (from
  the call, so identical on every retry) and is committed first.
- An outbox entry in the Agent's state then delivers it to the ledger, through the Tool's
  `record_resolution` operation, idempotent per `resolution_id`.
- After a failure, the outbox resends until it is acknowledged. The ledger never decides one by
  itself.
- Until the ledger acknowledges, the call stays blocked: no new call for that identity.

**C-d. Separate provenance (amends X3).**

The `effects` report gives three things separately:
- the **intent** (`applied` / `rolled_back` / unknown), from the intent commit;
- the **effect**, from the ledger's attempts;
- the **result**: the commit that recorded `done` or `uncertain` (`applied` / `rolled_back` /
  none).

An intent that remains while its result commit was rolled back is reported as such.

**C-e. Retention (amends X7).** A call identity is kept while it can become executable again:
through a supported restore point (above the horizon, or a retained backup's range), or through a
live executor's retry path (an open intent, a channel whose key counter can still produce it).
90 days alone never removes one.

**C-f. Classes in the ledger (amends §3).** Two tables:
- `reservations`, `UNIQUE(call_id)`: one per identity;
- `attempts`, one row per invocation: `call_id`, n, time, owner, outcome.

| Class | Reservations and attempts |
|---|---|
| `nonrepeatable` | at most one attempt per identity |
| `deduplicated` | further attempts only within the verified service contract and its `dedup_ttl_ms` |
| `idempotent` | further attempts allowed, every one recorded |
| `read` | nothing recorded: no external change |

**C-g. Confidentiality.**
- Retained result bodies are restricted operational data.
- A package may set `retain_results: false`, which keeps digests only.
- Bodies are removed with their row, and never logged.

**Added tests:**
- C-a: a remote call still running after the Worker dies: `not_happened` refused without
  reconcile evidence;
- C-b: the reserved-invoked-lost reservation, then a ledger restored to the watermark: detected,
  invocations refused;
- C-c: a crash between the Agent's commit and the ledger's update: resent, applied once;
- C-d: an intent kept while its result commit is rolled back: reported as such;
- C-e: a 91-day-old identity still reachable by a retained restore point: kept;
- C-f: idempotent attempts all recorded; a `nonrepeatable` second attempt impossible;
- C-g: `retain_results: false` stores no body.
