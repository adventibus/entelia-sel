# Interaction responses in the request lifecycle (SEL-03), revision 1

Status: **proposal, for approval**. Defect SEL-03 (G3, P0). Formal: SEL10
(`lean/Entelia/SEL/UserInteraction.lean`, read-only), SEL7.3 (U's ingress record).

## 1. The defect, from the code

A prompt goes from the Interaction service (`std.ui`) to `U` on a channel ι that the service makes
(`dup`) for the question; `U` holds the far end. Today:

1. **`U` resolves before the service does.** At intake, `U` marks its copy of the prompt
   `resolved` (`user.py`, `intake`: `prompt.update(status="resolved", …)`); its `respond`
   transition then marks the request `done` with that resolution and writes `Respond` on ι. The
   service's record entry is still `intent`, and its identity still pending, until a later commit
   of the service reads the message. SEL10 places the status in the **service's** state
   (`ResultFromIdentity`, `StatusFromRecord`) and `Visible` reads it from the service's committed
   data; the gateway reads it from `U`'s.
2. **A resolution is reported that nothing can deliver.** If `U` no longer holds ι (the service
   ended and its ends went back), `respond` still answers `{ok: resolution}`: the user is told
   the question was answered when the asking Agent never reads it.
3. **A prompt whose asker is gone stays `pending` forever**, and can still be "answered".
4. **Nothing is reclaimed.** `U.prompts` names ι, so `U`'s `Returned` never closes ι; the
   service keeps every ι in `ids`. Both grow with every question for the life of the session.

## 2. Construction

**R1. The service's resolution is the resolution.** `U` keeps, per prompt, the status it has
*read from the service*: `pending → resolved(u, r)`, or `withdrawn`. `U` never resolves a prompt
itself.

**R2. A `respond` is dispatched, then done from the service's answer.** An admitted `respond` to a
pending prompt is `accepted`; its transition writes `Respond(answer, principal)` on ι and moves
it to `dispatched` (I1). The service, when it reads the response (`take_response`), writes
`Resolved(answer, by)` back on ι, in the same commit that turns its entry `intent → done`; for a
response to an identity already resolved it writes the recorded resolution. `U` reading
`Resolved` on ι sets the prompt `resolved(by, answer)` and every `dispatched` `respond` for it
`done` with that resolution: the first responder's answer for all, as SEL10 requires.

**R3. Several responses.** Responses to one prompt before its resolution is read are each
dispatched (each is the user's own request); the service resolves with the first it reads and
answers the rest with the recorded resolution. A `respond` to a prompt already `resolved` in
`U` is `done` at intake with the resolution (no write).

**R4. Withdrawn.** When `U` holds both ends of ι (the service ended and returned its end, C6.5),
a `pending` prompt becomes `withdrawn`: no answer can reach the asker. Its `dispatched`
responses are `done` with `refused("withdrawn")`; a later `respond` to it is `done` at intake
with `refused("withdrawn")`. Nothing reports a resolution for it.

**R5. Reclamation.** A prompt is dropped from `U.prompts` once it is `resolved` or `withdrawn`
and no unreleased `respond` entry names it; ι is then closed by `U`'s `Returned` if `U` holds
both ends, or `U` returns its end through ι (`xfer ι̅ ι`) so the service holds both and closes
it. The service drops a `done` entry's ι from `ids` when ι is closed. Identities are channel
names, never reused (CEM G3), so dropping them reuses nothing (`IdentityInjective`).

**R6. Observation.** The gateway lists prompts from `U`'s committed data, which now holds only
what `U` read from the service: `pending` (the question, as the service wrote it) or
`resolved(u, r)` (as the service resolved it), plus `withdrawn`. A prompt dropped by R5 is no
longer listed; its resolution stays readable in the `respond` entries until they are released.

## 3. Correspondence with SEL10

| SEL10 clause | Construction |
|---|---|
| `IdentityAllocated`, `IdentityInjective` | unchanged: ι made by `dup` in the intent commit |
| `ResultFromIdentity`, `StatusFromRecord` | the status `U` shows is the service's, read through ι (R1, R2); `U` creates none |
| `ResponseAdmitted` (delegated) | the service resolves only from `Respond` read on ι, written by `U` for an admitted `respond` (BoundAuthorized; `DelegatedResponseGrounding`) |
| `IdentityKept` | **open question (Q1)**: the clause keeps a call's identity for every commit that does not end the service; the T0 release of a `done` entry (SEL-01) drops it with the entry. R5 does not add to this; it is the existing tension between T0 and `IdentityKept`, to be settled in Formal (F-0x) or by keeping a tombstone `(c̄, κ) ↦ ι` |
| `Visible` | R6; the gateway's `Obs` reads `U`'s mirror of the service's data. **Q2**: is a mirror read through ι acceptable as the observation, or must the gateway read the service's data? |

## 4. Checker (independent)

`interaction(h)`: in every commit, a prompt of `U` turns `resolved(u, r)` only by reading
`Resolved(r, u)` on its ι; every `respond` entry turns `done` with an `ok` resolution only in such a
commit, or at intake for a prompt already resolved in the view; `withdrawn` only when `U` holds
both ends of ι; a prompt is dropped only when settled and unnamed. Tags `[interaction/<rule>]`.
And on the service: `done` only from a `Respond` read on that entry's ι, and `Resolved` written in
that commit.

## 5. Tests

Construction: R2 (resolution only after the service's answer; the gateway shows `dispatched`
meanwhile), R3 (two responses, one resolution, both answered with it), R4 (service stopped with a
pending prompt: withdrawn, refused, never resolved), R5 (prompts and ι reclaimed after release:
`U.prompts` and `ids` bounded across 100 questions). Checker: one failing history per rule, each
asserting its tag. Deployment: an approval answered, the session's prompt list and the service's
record agree at every commit.

## 6. Decisions asked

- Approve R1–R6.
- Q1 (`IdentityKept` vs T0 release) and Q2 (observation through `U`'s mirror).
