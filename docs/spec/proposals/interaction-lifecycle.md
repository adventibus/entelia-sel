# Interaction responses in the request lifecycle (SEL-03), revision 2

Status: **proposal, for approval**. Defect SEL-03 (G3, P0). Formal: SEL10
(`lean/Entelia/SEL/UserInteraction.lean`, `v0.1.2`, read-only here), SEL7.3 (U's ingress record),
SEL-02 (`request-identity.md` revision 5).

Revision 2 answers the review of revision 1 (2026-12-16):
- R1–R3 are approved in principle.
- R4–R6 are tightened.
- A1–A7 are each answered (§4).
- The Formal changes that Q1 and Q2 need are given as text for Formal (§5): `IdentityKept` and
  `ResponseAdmitted` together, and observation split into the service's status, the mirror and
  what is observed.
- The acceptance criteria are I-01…I-11 (§7).

No Engine change is needed.

## 1. The defect, from the code

A prompt goes from the Interaction service (`std.ui`) to `U` on a channel ι that the service makes
(`dup`) for the question. `U` holds the far end. Today:

1. **`U` resolves before the service does.**
   - `user.py` 284–286: at intake, `U` marks its copy of the prompt `resolved`.
   - 344–353: its `respond` transition marks the request `done`, then writes `Respond` on ι only
     if it still owns ι.
   - The service's entry is still `intent`, and its identity pending.
2. **A resolution nothing can deliver is reported.** A `respond` is `{ok: resolution}` even when
   `U` no longer owns ι.
3. **A prompt whose asker is gone stays `pending`** and can still be "answered".
4. **Nothing is reclaimed.**
   - `U.prompts` names ι, so `U`'s `Returned` never closes it.
   - The service keeps every ι in `ids`.

## 2. Construction

States, in `U`, per prompt (keyed by ι):

```
pending ──(Resolved read on ι)──▶ resolved(u, r) ──┐
   │                                               ├──(R5)──▶ dropped
   └──(ι whole in U, nothing unread: R4)──▶ withdrawn ──┘
```

**R1. The service's resolution is the resolution.**
- `U`'s prompt status is what `U` has **read from the service** through ι: `pending`,
  `resolved(u, r)`, or `withdrawn` (R4).
- `U` never resolves a prompt itself.
- The service is the authority. `U` keeps a mirror (§5, Q2).

**R2. A `respond` is accepted, dispatched, then done from the service's answer.**
- An admitted `respond` (SEL-02 R3: a `seq` in the responder's control lane) to a `pending`
  prompt is `accepted`.
- The **dispatching** transition writes `Respond(answer, principal)` on ι and moves the entry to
  `dispatched` (I1). It does so only if `U` owns ι in its view and no `respond` for this prompt
  has been dispatched yet (R3).
- The service reads `Respond` in a handler (`take_response`) and turns its entry `intent → done`
  with `ok({answer, by})`. That is SEL10's resolution: `ResultFromIdentity`, `StatusFromRecord`.
- The handler queues `Resolved(answer, by)` for ι in the service's outbox. A transition writes it
  (`send_answers`), in the same commit or a later one (SDK C9.2: handlers write nothing; A5).
- The outbox is committed state, so the notice is never lost. It is written once.

**R3. One `Respond` per prompt; every response answered with the one resolution.**
- `U` dispatches at most one `Respond` per prompt: the first `accepted` one in `U`'s input order
  (SEL-02 R0; the lowest `seq` among those taken in one commit).
- The others stay `accepted`.
- When `U` reads `Resolved(r, u)` on ι, in that commit:
  - the prompt becomes `resolved(u, r)`;
  - **every** `respond` entry for it, dispatched or accepted, becomes `done` with
    `ok({answer: r, by: u})`.
- A `respond` taken while the prompt is already `resolved` in the view is `done` at intake with
  the resolution. No write.
- Because only one message is ever written on ι, the service never has to order messages
  (payloads are multisets). "First" is `U`'s input order, which is deterministic and committed
  (A2).

**R4. Withdrawn: the asker is gone.**
- A `pending` prompt becomes `withdrawn` when `U` holds **both** ends of ι (the service ended and
  returned its end, C6.5) **and nothing is unread on either end**.
- A `Resolved` already written is therefore read first, and resolves the prompt instead (A3).
- In the commit that withdraws it, every `respond` entry for it, `accepted` or `dispatched`,
  becomes `done` with `refused("withdrawn")`. None is left waiting (A4).
- A `respond` taken for a `withdrawn` prompt is `done` at intake with `refused("withdrawn")`.
- Nothing reports a resolution for it.
- At the session's end, `U` stops the service, which returns its ends. Its pending prompts are
  then withdrawn by this rule.

**R5. Reclamation, never before the result can be read.**
A settled prompt (`resolved` or `withdrawn`) is dropped from `U.prompts` only when:
- no unreleased `respond` entry names it (a result stays readable until its lane is released,
  SEL-02 R4); and
- it is not among the last `settled_prompts` settled prompts of the session (a deployment
  setting, default 64), so that a user reading the prompt list sees recent outcomes (A7).

When it is dropped, ι is closed:
- by `U`, if `U` holds both ends (`Returned`);
- otherwise `U` returns its end through ι (`xfer ῑ ι`) in the dropping commit, so that the
  service holds both ends and closes ι.

The service:
- removes ι from `ids` when it closes ι;
- removes the `done` entry with it, if the entry has not already gone by T0 release.

An unsettled entry (`intent`) and its identity are never removed (§5 Q1).

**R6. Observation.**
- The gateway lists prompts from `U`'s committed data: `pending`, `resolved(u, r)` or
  `withdrawn`, as `U` last read them.
- A `pending` it shows is "not resolved as of `U`'s last read", never "not resolved". The
  service may have resolved it in a commit `U` has not read yet (§5 Q2).
- A `resolved` it shows is always one the service committed.
- Every read carries the generation and journal length (SEL-02 §4).

**R7. Responders and observers (A1).**
- The prompt message carries only the question.
- The standard composition realizes SEL10's `A` and `Obs` from `U`'s session binding:
  - `U` records, in the commit that takes the prompt, `A = Obs = {u₀} ∪ {u | (u, σ) ∈ Del, respond ∈ σ}`
    for that prompt, as of that commit's view.
  - A `respond` is admitted only from `u ∈ A` of the prompt, with `Allow(u, session:respond)`.
  - Its result, and the prompt in the list, are visible only to `u ∈ Obs`.
- A delegation added later does not widen an existing prompt's `A`. Delegations only grow (I4),
  so a fixed snapshot is the exact set.
- The service is not told `A`. It accepts a response only through ι, which only `U` writes
  (F2), and `U` admits only `u ∈ A`. This is SEL10's delegated path
  (`DelegatedResponseGrounding`).

**R8. Restore (A6).**
- A response input is fenced by its generation (SEL-02, E-09). A `respond` submitted before a
  restore is never taken after it.
- A `Respond` written by a rolled-back commit is gone with that commit.
- A prompt restored to `pending` takes a new response under a new `seq`. The client never resends
  an unknown outcome on its own (SEL-02 §5).

## 3. Commit composition (SDK)

| Executor | Commit | Handler (intake) | Transition |
|---|---|---|---|
| `U` | response taken | `respond` → `accepted`, or `done` at intake (R3, R4) | — |
| `U` | dispatch | — | the first `accepted` → `dispatched`, `Respond` written on ι |
| service | resolution | `Respond` read on ι: entry `intent → done`; `Resolved` queued | `send_answers` (this or a later commit) writes `Resolved` and the Agent's reply |
| `U` | settle | `Resolved` read on ι: prompt `resolved`; its `respond` entries `done` | — |
| `U` | withdraw | — | ι whole in `U`, nothing unread: `withdrawn`; its `respond` entries `done` refused |
| `U` | reclaim | — | prompt dropped; ι closed, or its end returned through ι |

## 4. The review's additions

| | Answer |
|---|---|
| A1 responders and observers | R7: a per-prompt snapshot of `A = Obs`, taken in the commit that takes the prompt |
| A2 several responses at once | R3: one `Respond` per prompt, the first in `U`'s input order; all answered with the service's one resolution |
| A3 resolution against the return of ι | R4: withdrawn only when nothing is unread on ι; a written `Resolved` always wins |
| A4 an accepted response when the prompt ends | R4: `done` with `refused("withdrawn")` in the withdrawing commit |
| A5 handler writes | §3: the service's handler queues; `send_answers` writes |
| A6 restore | R8: fenced inputs; tests I-08 |
| A7 reclaimed before it is read | R5: kept while a `respond` entry names it, and among the last `settled_prompts` |

## 5. Formal changes asked (SEL10; for entelia-formal, not made here)

**Q1. Reclamation: `IdentityKept` and `ResponseAdmitted` together.**

Today:
- `IdentityKept` keeps a call's identity for every commit that does not end the service.
- `ResponseAdmitted` keeps a resolved status unchanged.
- T0 (SEL-01) already lets a `done` entry be released.

Proposed replacement clauses (the pattern of `ResultsGrounded` for request retirement):

- **`IdentityKept′`.** For every commit, if the view records identity ι for `(c̄, κ)`, then at its
  end either:
  - ι is still recorded for `(c̄, κ)`; or
  - the view's entry for `(c̄, κ)` is `done(q, r)` with ι `resolved`, and the commit removes the
    entry, the identity and the status together, as a T0 release or because ι is closed in that
    commit.

  An `intent` entry's identity is never removed. Hence no unresolved identity is removed.
- **`ResolvedKept′`** (the first conjunct of `ResponseAdmitted`). A `resolved(u, r)` status is
  unchanged in every commit that keeps the identity. It is removed only with its identity, by
  `IdentityKept′`.
- **`RemovedStaysRemoved`.** A removed identity is never recorded again and takes no status. This
  holds because ι is a channel name, never reused (CEM G3, CanonicalNames), and only the intent
  commit allocates (`IdentityAllocated`).

Theorems affected (SEL-18 (a), (c)): their per-key statements gain "while the identity is
retained", as SEL-16 did with "or removed with its key retired".

**Q2. Observation: three statuses.**

- **`ServiceStatus`**: `UI.status` in the service's state. Authoritative, as today.
- **`MirrorStatus(U, ι)`**: what `U`'s data records for ι. Its contract:
  - **`MirrorGrounded`**: a commit of `U` sets `resolved(u, r)` for ι only by reading a
    `Resolved(ι, u, r)` written by the service's commit that resolved ι. Hence
    `MirrorStatus = resolved(u, r)` implies `ServiceStatus = resolved(u, r)` in some earlier
    commit of the service.
  - **`MirrorMonotone`**: `pending → resolved | withdrawn`, never back. `withdrawn` only when
    `U` holds both ends of ι with nothing unread.
  - **Lag allowed**: `MirrorStatus = pending` while `ServiceStatus = resolved` is permitted.
- **`Visible`**, restated over the mirror:
  - an observation `resolved(ι, u, r)` is visible only if `MirrorStatus = resolved(u, r)` (so,
    by `MirrorGrounded`, the service resolved it so);
  - `pending(ι, q)` only if `MirrorStatus = pending`, which claims nothing about the service's
    later commits;
  - `u ∈ Obs` of the prompt, by R7.

This model applies to any service observed through its caller's committed data, not only User
Interaction.

## 6. Checker (independent, written from this document)

`interaction(h, taken=None)`, with tags `[interaction/<rule>]`:

| Tag | Checks |
|---|---|
| `mirror` | `U`'s prompt turns `resolved(u, r)` only in a commit that reads `Resolved(r, u)` on its ι; never changes once resolved; `withdrawn` only with ι whole in `U` and nothing unread |
| `respond` | a `respond` entry turns `done` with an `ok` resolution only in such a commit (or at intake for a prompt resolved in the view), with that resolution; at most one `Respond` written per ι; none for a prompt not `pending` |
| `withdrawn` | in the withdrawing commit, no `respond` entry for the prompt stays `accepted` or `dispatched`; each is `refused("withdrawn")` |
| `responder` | a `respond` entry's `by` is in the prompt's recorded `A` |
| `service` | the service's entry turns `done` only by reading `Respond` on that entry's ι; `Resolved` with that result written exactly once, in that commit or a later one, before ι closes |
| `reclaim` | a prompt is dropped only if settled, unnamed by any `respond` entry, and outside the last `settled_prompts`; an `intent` entry and its identity are never removed |

Mutation tests: one per row, each asserting its tag (I-11).

## 7. Acceptance (I-01…I-11)

| ID | Test | Passes when |
|---|---|---|
| I-01 | approval | the `respond` is `done` only after the service's resolving commit; `dispatched` before |
| I-02 | the same request retried | no second `Respond`; the same result |
| I-03 | approve and refuse at once | one resolution; both answered with it; no conflicting result |
| I-04 | unauthorized response (not in `A`, or no Allow) | no state change, no write |
| I-05 | delegated response | admitted for `u ∈ A`; the recorded responder is `u` |
| I-06 | Interaction ends with a pending prompt | `withdrawn`; every `accepted`/`dispatched` response `refused("withdrawn")`; nothing waits |
| I-07 | Worker faults at each step (U, service) | no answer lost or applied twice |
| I-08 | restore across a response | the pre-restore `respond` never taken after it; a new response under a new `seq` resolves |
| I-09 | release | no `intent` entry or unsettled prompt removed |
| I-10 | 10 000 prompts, answered and released | `U.prompts`, the service's record and `ids`, and the open channels stay within `settled_prompts` plus what is unreleased |
| I-11 | independent checker | every mutation in §6 caught, by its tag |

## 8. Decisions asked

- Approve R1–R8.
- Approve the Formal changes of §5 (`IdentityKept′`, `ResolvedKept′`, `RemovedStaysRemoved`;
  `ServiceStatus`/`MirrorStatus`/`Visible` with `MirrorGrounded` and `MirrorMonotone`), to be made
  in entelia-formal. SEL-03 counts as complete only against those definitions.
- `settled_prompts` default 64.
