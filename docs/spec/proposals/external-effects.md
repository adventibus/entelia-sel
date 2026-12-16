# External effects across restore (SEL-04), revision 1

Status: **proposal, for approval**. It finishes G3's last item: directive F.7 §6.4 and
`request-identity.md` §5. Its requirements:
- effect classes;
- a stable external call identity;
- an operator procedure for `uncertain`;
- no deduplication claimed across generations until verified;
- live restore of SEL sessions restricted until this passes.

No Engine change and no Formal change. What is added is a Worker-side record outside the
restorable state. It belongs to `H_NR` and `H_F_T`, the hypotheses about Workers and the outside
world that the model leaves open (SEL4).

## 1. Today, from the code

| Class | Today (`entelia_std/tool.py`) | After a restore to before the call |
|---|---|---|
| `read`, `idempotent` | invoked in the reading commit | invoked again: harmless by the class |
| `deduplicated` | external idempotency key `sha256(type, end, κ)` (line 125) | **D1.** The channel survives the restore and the caller's key counter goes back. A *different* request `q′` under the same `(end, κ)` gets the same key, so the external service answers `q′` with `q`'s result. |
| `nonrepeatable` | intent, then `runtime.once(x, …)`: marks in memory, per right (`runtime.py` 230) | **D2.** The intent went back with the Tool's state, so the call is invoked again and the effect repeats. **D3.** Nothing reports that the effect of the abandoned history happened. |
| any, `uncertain` | the Agent keeps it, by digest, and refuses to repeat it (`invocation.py` 62–65), at most 64 | **D4.** No one can resolve it. After 64, the Agent invokes no tool at all. |

## 2. Construction

**X1. The external call identity.**
- `call_id = sha256(executor, end, κ, digest(q))`.
  - The channel name is never reissued.
  - The request's digest separates the different calls that a rolled-back key counter can produce
    under one `(end, κ)`.
- The `deduplicated` idempotency key becomes `call_id` (fixes D1):
  - the same request again, in any generation, is deduplicated by the external service;
  - a different request is a new call.
- The Tool's view of a call, `(end, κ)` and its T0–T3 record, does not change.

**X2. The effect ledger (nonrepeatable class).**
- The Tool's Worker keeps a durable ledger: a SQLite file named by the Worker setting
  `effect_ledger`. It sits outside the Engine's store, so no restore changes it.
- Before an invocation, `invoke_intent` writes `started(call_id, generation, x, at)` and syncs
  it. After the invocation it writes `finished(call_id, out digest)`. The in-memory `once` marks
  stay for recomputation within a right.
- Before invoking, `invoke_intent` reads the ledger:
  - **no entry:** it invokes, as today;
  - **an entry for `call_id`** (the same call, made in some generation): the intent is completed
    `uncertain`, never invoked again (fixes D2). This satisfies T3, because the view holds the
    intent.
- The class requires a ledger. A Worker serving a `nonrepeatable` Tool without `effect_ledger`
  refuses to start. `serve` checks this, as it checks the package lock.

**Why `uncertain` and not the recorded result.**
- A ledger entry from another history was computed from that history's Tool state. T2 grounds
  `done(q, r)` in `F_T` at the *view's* state, which may differ.
- `uncertain` is always justified. The recorded result goes to the operator instead (X4).

**X3. Effects of an abandoned history (D3).**
- The ledger keeps `generation` with every entry. The Admin's view `effects` lists the ledger
  entries that the current history does not contain: their `(end, κ)` has no record entry, or
  holds a different request.
- These are effects that happened in a history a restore abandoned. They are reported, never
  undone and never repeated. External rollback is never claimed.
- The Session reports them to the owning principal (`effects_abandoned` in the session's status),
  as it reports `uncertain` today.

**X4. Resolving `uncertain` (D4).**
- New request: `resolve {tool, digest, as: happened | not_happened, note}`. It goes from the
  principal (or a delegate granted `resolve`) through `U` to the conversation's Agent.
  - `happened`: the Agent removes the entry and appends the note and the tool's recorded result
    (when the ledger has one) to the transcript as an operator statement, never as a tool
    result.
  - `not_happened`: the Agent removes the entry. A later call is a new call with a new key, never
    an automatic repeat.
- The Tool's record keeps its `intent` (T0: never removed), until SEL-01 reclaims the closed
  channel.
- The operator's statement is a hypothesis about the outside world, recorded with its author. The
  checker requires that every resolution names a principal allowed to make it.
- Runbook `docs/operations/uncertain.md`:
  1. list (`effects`, the sessions' `uncertain`);
  2. check the external system;
  3. resolve.

**X5. Restore.**
- The restore runbook gains two steps:
  - before: every `nonrepeatable` Tool's ledger is reachable from the Workers that will serve it;
  - after: list `effects` and report them.
- When X1–X4 and §4 pass, the restriction on live restore of SEL sessions is lifted for
  deployments whose ledgers meet X6.

**X6. Where the ledger lives.**
- Every Worker that may host a given Tool executor must see one ledger:
  - single host (Platform v0.1, desktop): one file per Tool pool on local disk;
  - several hosts: a shared ledger service, which is out of scope here. Until it exists, a
    `nonrepeatable` Tool pool runs on one host.
- A lost ledger loses only X2 and X3 for the calls it held. The runbook then keeps live restore
  restricted for that system.

## 3. Effect classes, stated

| Class | The external function | Within a generation | Across a restore |
|---|---|---|---|
| `read` | changes nothing | may run again | may run again |
| `idempotent` | the same request has the same effect | may run again | may run again |
| `deduplicated` | the service honours `call_id` (`H_F_T`) | at most one effect per `call_id` | the same: the key is stable (X1) |
| `nonrepeatable` | no assumption | at most once (`H_NR`); a crash leaves it `uncertain` | at most once per `call_id`, given an intact ledger (X2) |

A Tool fronting a service whose class is unknown is `nonrepeatable`, as MCP's default is today.

## 4. Tests

| Test | Passes when |
|---|---|
| D1 | restored before a `deduplicated` call; a different request under the same key is answered by a new effect, not by the old result (a fake service counting keys) |
| D2 | restored before a `nonrepeatable` call that ran; the same call again: one external effect in total, answered `uncertain` |
| D2, crash | Worker killed between `started` and the commit; restored: no second effect |
| D3 | restored before a call that ran; a different call made instead: the first is listed in `effects` and in the session's status |
| D4 | `resolve` of each kind by the principal and by a delegate with and without `resolve`; a refused one changes nothing; at the uncertainty limit, resolving one frees a slot |
| ledger required | a `nonrepeatable` Tool Worker without `effect_ledger` refuses to start |
| checker | a resolution without an allowed principal and an invocation with a ledger entry are each detected (mutation tests) |
| Agent restore | an Agent restored to before a Sandbox command that ran, driven by a scripted model that issues the same command: no second run |

## 5. Decisions asked

- Approve X1–X6.
- Agree that a ledger hit answers `uncertain` rather than the recorded result (§2).
- Agree that `nonrepeatable` Tool pools are single-host until a ledger service exists.
