# Proposal: one request identity, `(session, seq)` (SEL-02)

**Status:** proposed 2026-12-16, Phase 1 of directive F.7. The canonical identity
`(SessionIdentity, Sequence)` was approved on 2026-12-16 under six conditions. This document is
the construction for review, and nothing in it is built yet. It is checked against Formal 0.1.2 at
`entelia-formal` `306f678` (SEL7.3 I0–I4, SEL-16; `UserExecutor.retired`, `acknowledged`,
`acknowledges`, `RetireBound`, `retireBound_monotone`). It replaces the identity part of
[`ingress-record-release.md`](ingress-record-release.md).

## 1. Today's defect

- The User executor `U` deduplicates by the client's `key`, but it retires by `seq < watermark`.
- **One identity, two names.** One `seq` can hold several entries under different keys.
- **Readmission.** A retired key can be admitted again under a new `seq`, or under none.
- **Unbounded growth.** Unsequenced requests are never retired, so the record grows without limit.
- **No grounding.** The release is "not recorded". Formal I0 requires retirement to happen in a
  commit that records the acknowledgement, so `U` has no committed ground for retiring.
- **A shared blind spot.** The checker `ingress` checks none of these.

`tests/test_contract_regressions.py` (SEL-02, ACK) shows each point.

## 2. Identity

- **The identity is `(session, seq)`.** `seq ∈ ℕ`, and `session` is `U`'s session id. In Formal
  terms, `seq` is the ingress key κ, and the keys are ordered.
- **`key` is only a label.** A request may carry one, and `U` stores it, but no rule reads it:
  not retry, conflict, lookup, retirement or routing.
- **Retries and conflicts:**
  - The same `seq` with an equal request (the same digest of every field except the
    assertion, `key` and `lane`) is a retry. It writes nothing, and the answer comes from the record.
  - The same `seq` with another request is a conflict. Nothing about the entry changes. The
    conflict is marked for that `seq` and goes when the `seq` is retired.
- **`key=k, seq=1` retired, then `key=k, seq=2`:** this is a new request, `seq` 2. The key is not
  identity. A client that wants the old answer asks for `seq` 1 and is told `retired`.

## 3. Allocation: lanes

A client gets sequence numbers from `U` in blocks called **lanes**. A lane is never chosen by the
client alone, so two clients can never pick the same `seq`.

**Reserving.**
- The call is `POST /v1/sessions/{id}/lanes {count ≤ 1024}`. It answers
  `{lane: <128-bit random token>, from: a, to: b}`.
- The gateway draws the token. `U` records `[token, owner u, a, b)` and advances its counter
  `next_seq` to `b`.
- The owner is the authenticated principal: the session's principal, or a delegate admitted for
  the operation.
- A reserve is the one admitted input without a `seq`. It writes one lane, and each principal may
  hold at most 16 live lanes. A 17th is refused (`429 lanes`) until one is retired.

**Using a lane.**
- A request carries `{lane, seq}`, with `seq` in `[a, b)` of a live lane owned by the request's
  principal.
- An unknown lane, another principal's lane, or a `seq` outside the lane is refused, and nothing
  is recorded:
  - the gateway answers `409 lane`;
  - `U` counts it in `refused`.

**Lost replies.** If a reserve reply is lost and the client reserves again, the first lane is
never used. It is retired with the owner's next release past it (§5), and the 16-lane limit
bounds the leak.

## 4. Unsequenced requests

A request without `seq`, or without a live lane, is refused at both points:
- **Gateway:** `400 {error: "seq_required"}`, and nothing is submitted.
- **`U`:** a refused count, and no entry.

Every client must change; §8 lists them.

## 5. Retirement: a recorded acknowledgement

**The release request.**
- A release is an ordinary sequenced request in one of the owner's lanes:
  `{op: "release", lane, seq, below: b}`.
- It is admitted like every input (BoundAuthorized) and recorded as an entry
  `{op: release, by, below}`. That recorded entry is the Formal acknowledgement (`acknowledged`,
  `acknowledges`).

**What it retires.**
- In the commit that records it, the owner's own `seq`s below `b` are retired, both settled
  entries and unused numbers. The bound is first lowered to the owner's first unsettled entry, as
  today.
- The session's principal may retire any lane. A delegate may retire only its own.
- Accepted but undispatched entries are not cancelled (Formal allows it; v1 does not).

**Representation (bounded).**
- `low[u]` holds one bound per owner, and it never falls.
- A `seq` is retired if:
  - it is below `next_seq`,
  - it has no entry,
  - and it is outside every live lane, or in a lane of owner `u` and below `low[u]`.
- Once a lane lies wholly below `low[owner]`, it is dropped.
- The state is therefore O(principals + live lanes + unsettled entries + one last release entry
  per owner). The release entry is itself retired by the owner's next release.

**Retired requests.**
- A retired `seq` takes no new entry under any key or lane, and it is never dispatched
  (`retired_never_dispatched`).
- The gateway answers `409 released`.
- `GET …/requests/{seq}` answers `{status: "retired"}`, which never means "not executed".

## 6. Concurrency

- **In one view.** Inputs for one `seq` in a commit are taken in input order: the first is
  recorded, an equal later one is a retry, and a different later one is a conflict. One hundred
  clients retrying one request leave one entry (tested).
- **Across commits.** Retries read the record, and the Engine serializes the commits of `U`.
- **Lanes.** A lane has one owner, so different clients never race for the same `seq`.

## 7. Restore

`U`'s state is part of the restored prefix:
- Lanes, entries, `low`, and `next_seq` go back to the restore point.
- A lane reserved after the restore point is unknown afterwards, so its requests are refused
  `409 lane`. Its token is random and never drawn again, so a later lane with the same numbers
  cannot take its requests.

**What the client is told.**
- `409 lane` or `retired` means the outcome is **unknown**. The client never resends the same
  request on its own. Any new request is the client's own decision, under a new lane, and the
  client keeps the duplicate-effect risk (Formal: a restore does not undo external effects).
- The gateway also returns `generation` in every answer, so a client can tell that a restore
  happened.

**Workspace paths.** Conversation identities, and the paths built from them, never reuse a name
across a restore (§8, item 3).

## 8. Audit of every `key` use (approval condition 3)

| # | Where | Use today | Change |
|---|---|---|---|
| 1 | `user.py` `requests`, `take_input` | the record, keyed by `key`; I2 is per key | keyed by `seq`; `key` kept as a label |
| 2 | `user.py` `conflicts` | a list of keys | a list of `seq`s, dropped on retirement |
| 3 | `user.py` `conversations`, `open` | the conversation id is the opening request's `key` | the id is the name of the Agent's channel allocated by the `open` dispatch: allocated once, never again, restores included (CEM G3), like `prompt_id`. `open` answers `{conversation: <that name>}` |
| 4 | Workspace paths: `<home>/conversations/<session>/<c>/transcript` (`user.py` ~418, the Agent harness) | `c` is the opening request's key, chosen by the client, so it is reusable and can collide across restores | `c` is the conversation id from item 3: never reused, so an archived transcript is never overwritten |
| 5 | `user.py` `Caller.send(…, request=key)` (8 sites) | links calls to the request | `request=seq` |
| 6 | `gateway.py` `post_request`, `get_request`, route `/requests/{key}` | returns `{key}`; looks up by key | returns `{seq}`; route `/requests/{seq}`; `retired` status; `lane` checks; `400 seq_required` |
| 7 | `gateway.py` the prompts route (`/prompts/{p}` → `respond` with `key`) | the respond request is identified by a key | carries `lane` and `seq` like every request; the prompt's own identity (the channel name, SEL10 `IdentityInjective`) is unchanged |
| 8 | `gateway.py` the release body | `{below}`, unrecorded | `{lane, seq, below}`, recorded (§5) |
| 9 | Interaction service (`entelia_interaction`) | Tool keys of the Agent's calls (SEL3) | unchanged: those are SEL3 call keys, not ingress identity. Its T0 is SEL-01 |
| 10 | Core `admin.py` operator ingress | the operator's `key`; `results` are kept forever | not the User API, so not changed by SEL-02. **Finding:** the same unbounded growth; listed for F.6 lifecycle |
| 11 | SDK clients | none: the Engine's Python SDK has no User API client; entelia-app and entelia-console do not call it | — |
| 12 | Test and reference clients: `tests/deployment.py` (`done(token, sid, key)`, `session`), `deploy/reference/scenarios.py`, and 16 test files posting `key` (about 130 call sites) | `key` only | one client helper that reserves a lane and numbers requests; every call site goes through it |
| 13 | `docs/spec/user-api.md` §3 and "Releasing the record" | `key`, optional `seq`, unrecorded release | rewritten to this proposal |

## 9. Tests (approval condition 5)

These are already in `tests/test_contract_regressions.py`. They fail today, are marked `xfail`
strict, and the run with `--runxfail` shows the failures.

**Implementation:**
- unsequenced requests are refused by `U` and by the gateway;
- one `seq` makes one entry whatever its key, with retry and conflict;
- 100 clients retrying one request make one entry;
- a release is recorded as the principal's acknowledgement.

**Checker:**
- a retirement with no recorded acknowledgement is found;
- two entries for one `seq` are found;
- an unsequenced entry is found.

**Guards, passing today:**
- a release by someone else retires nothing;
- a retired `seq` is never admitted again, under any key;
- the checker finds a retired `seq` admitted several commits later;
- the gateway refuses a released `seq`.

**To add with the construction (Phase 3):**
- lanes: an unknown lane, another principal's lane, a `seq` outside its lane;
- the 16-lane limit;
- delegate retirement limited to the delegate's own lanes;
- after a restore, an old lane is refused and the old conversation's Workspace path is not reused;
- duplicate detection survives a restart;
- the checker's grounding rule for retirement checks `by`, `Allow` and the owner's lane.

## 10. Formal correspondence

| Formal (306f678) | Here |
|---|---|
| key κ, ordered | `seq` |
| `Accepted(q)`, `Dispatched(q, receipt)` | the entry `accepted` and later states, `dispatched` |
| `acknowledged` (data), `acknowledges` | the recorded `release` entries; release `below` covers the owner's `seq`s under the bound |
| `retired` | §5's predicate |
| `RetireBound`, `retireBound_monotone` | `low[u]`, which never falls (one bound per owner: the union of the owners' retired sets is what Formal's `retired` names; each owner's bound is monotone) |
| `retired_never_dispatched` | a retired `seq` takes no entry, so it is never dispatched |
| I2 | §2 retries and conflicts |

No Formal change is needed: Formal leaves which acknowledgements are kept to the representation.
