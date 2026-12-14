# Proposal: releasing Tool record entries (SEL4 T0 extension)

Status: **approved 2026-12-14; implemented in entelia-sel f961d88.** The Lean draft for entelia-formal is `ToolRelease.lean` beside this file (it compiles against entelia-formal v0.1.1 with Lean 4.35.0; it adds `Entelia/SEL/ToolRelease.lean` and changes nothing existing). Originally: Nothing is implemented. This changes a Formal law
(SEL4 T0) and a conformance checker (`tool_records`), so it needs the user's approval and a
matching change in entelia-formal before any code.

## 1. The problem, measured

SEL4 T0 (`Entelia/SEL/Tool.lean`, `RecordMonotone`) says the Tool record only grows: a `done(q, r)`
is kept forever, request `q` included. A conversation keeps its Workspace channel open for its
whole life, and every transcript write (and, with requests by reference, every staged request)
is a Workspace call whose whole text `q` stays in the record. So the Workspace's state grows
linearly with the conversation. The Engine records the actor's whole data in every step that
carries data (`Comp.data`, `Write.d0`, `Read.u`), so the journal grows quadratically:

| 100 turns | Model state | Journal (logical) |
|---|---|---|
| inline requests (`d2ef667`) | 1.73 MB | 648 MB, 1,934 records |
| requests by reference (`62d04de`) | 63 KB | 1.67 GB, 2,244 records |

A 200-turn conversation does not fit in 10 GB. Releasing the entries of closed channels does
not help, because the channel never closes. A physical encoding in the store (Engine change,
approved separately) reduces disk, not the logical journal, which readers and the oracle consume.

## 2. Construction

A caller may **release** the keys below a bound on one of its ends. A released key is never
reused, and a request that carries one is refused, never executed.

- The Tool state gains `low : Endpoint ⇀ Key`, empty in `Init`. Keys have a linear order
  (`[LinearOrder Key]`). SDK keys are the caller's counter `ctr`, which only increases.
- **Release message (SEL3 Call):** `release(b)` through end `c`. The caller may send it only if
  every key `κ < b` it ever sent on `c` has been answered or abandoned. It never sends a call
  with a key below a bound it has released.
- **The Tool on reading `release(b)` through `c̄`:**
  - it sets `low(c̄) := max(low(c̄), b)`;
  - it may then remove any entry `(c̄, κ)` with `κ < low(c̄)`, `intent` or `done`.
- **The Tool on a call `(κ, q)` with `κ < low(c̄)`:** it answers `refused(released)` and records
  nothing.

**T0′, replacing T0.** For a commit with view `(s, rec, low)` and final state
`(s', rec', low')`:

1. `low'` extends `low` pointwise (it never decreases). It increases on `c̄` only through a read
   of `release(b)` through `c̄` in that commit, to `max(low(c̄), b)`.
2. For `κ ≥ low'(c̄)`, the T0 laws are unchanged: a `done` entry is kept; an `intent` is kept or
   becomes `done` with the same `q`; a new entry needs a read of `call(κ, q)`.
3. For `κ < low'(c̄)`:
   - an entry may be removed;
   - no new entry is created;
   - an existing entry is never changed into another.

**What stays as it is:**

- **T1 (replies grounded):** unchanged. Each reply was grounded by the final record of the
  commit that replied, and the retained history still holds that commit. Grounding is never
  re-evaluated against a later record.
- **T2 (result introduced):** unchanged. No entry is created below `low`, so a released key
  can never run its effect a second time; the non-repeatable class keeps "only from `intent(q)`".
- **T3 (uncertain justified):** unchanged. `uncertain` is answered only for an existing
  `intent`, and a released key is answered `refused(released)`.
- **SEL19 / SEL-21:** unaffected; releasing creates no spawns and moves no ends.

## 3. Proof obligations, for entelia-formal

- (a) T0′ ∧ T2 ⇒ for every `(c̄, κ)`, at most one `done` is ever introduced (no re-execution),
  across removals. This holds because nothing is created below `low` and `low` never decreases.
- (b) T0′ ⇒ for `κ ≥ low`, the existing witnesses for T0 still hold (restriction).
- (c) The caller's obligation (§2) ⇒ no call that is still outstanding is refused `released`.

## 4. Engine restore

Restore replaces the whole resource state at a prefix: the Tool's `low` and `rec` and the
caller's `ctr` roll back together, so they stay consistent. External effects are not rolled
back (as today, and never claimed). A caller restored to before a release simply releases again.

## 5. What changes if approved

| Where | Change |
|---|---|
| entelia-formal `SEL/Tool.lean` | `low`, `RecordMonotone′`, proof obligations (a)–(c) |
| entelia-formal `SEL/Call.lean` | the `release(b)` message and the caller's obligation |
| entelia-std `ToolService` | `low` in the state; handling `release`; refusing below `low` |
| entelia-std `Caller` | sends `release(b)` once a prefix of its keys on an end is settled (every `k` steps, configurable) |
| conformance `tool_records` | checks T0′ exactly: a removal only below `low`; `low` raised only by a read of `release`; a call below `low` refused and not recorded |
| docs | `programs.md` §5, `conformance.md` SEL4 row, `agent.md` §5.5a and the bounds |

**Acceptance:**

- A Workspace state stays bounded over 200 turns.
- The journal grows linearly with the number of records.
- The opt-in 200-turn deployment test passes within 10 GB, with the oracle at its current
  4 GB cap.
- Negative tests:
  - a call below `low` is refused and not recorded;
  - a removal without a release, or above `low`, is rejected by the checker;
  - a release that would cover an outstanding call is never sent;
  - restore across a release leaves the Tool and the caller consistent.

## 6. Alternatives rejected

- **Delete the entries of settled calls** (what `Returned` did before `d2ef667`): breaks T0, and
  a key could run twice under redelivery after restore.
- **Archive and keep a digest in the record:** still grows linearly, only more slowly, and adds a
  storage dependency to every Tool.
- **Rotate the channel** (close it and open a new one per N calls): needs no Formal change, but
  it moves the Workspace end in every conversation, the end-move machinery is costly, and every
  caller (Agent, U, subagents) needs rotation logic. It is a fallback if this proposal is
  rejected.
