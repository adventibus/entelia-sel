# Proposal: releasing U's ingress record (SEL7.3 I0 extension)

Status: **approved 2026-12-14: construction §2 (ordered keys and a watermark); implemented in
entelia-sel (U, the `ingress` checker, the gateway).** The Lean draft for entelia-formal is
`IngressRelease.lean` beside this file. It compiles against entelia-formal v0.1.1 with Lean
4.35.0, adds `Entelia/SEL/IngressRelease.lean` and changes nothing existing. It states I0′
(`RecordMonotoneReleasing`) and proves:
- I0′ is I0 when the watermark stays 0;
- no entry is created below the watermark;
- only settled entries are removed.

That the watermark rises only through the principal's release is not in committed data, since
the release is never recorded. Like admission, it is shown by tests. The alternative (§3) is not
taken.

## 1. The problem, measured (200 turns, with SEL4 T0′ in place)

| | turn 50 | 100 | 150 | 200 |
|---|---|---|---|---|
| U's state | 34 KB | 66 KB | 97 KB | 129 KB (~640 B per turn, linear) |
| logical journal | 56 MB | 135 MB | 230 MB | 336 MB |
| recorded history (oracle input) | | | | 888 MB |

Every commit of U writes U's whole state. Because U's state grows linearly, the history grows
quadratically and goes over the oracle's 128 MB / 4 GB caps, so a long conversation cannot be
oracle-checked. Everything else is now bounded:

- the Agent's state stays at or below 2 × `context_chars` + `summary_chars` + 16 KB;
- the Model's record holds 1–3 entries;
- Tool records drop released keys (T0′).

U's record keeps one entry per client key forever (I0: monotone), so a retry is answered from
the record (I2).

## 2. Construction (recommended): ordered keys and a watermark, as T0′

- A request carries `seq`, a non-negative integer that the client increases with each request in
  the session. It sits alongside the client's `key`, which keeps its meaning.
- The client may send `release {below: b}`. It may do so only when every request with
  `seq < b` has a final status and the client has read its result. It never sends a request with
  `seq < b` afterwards.
- On a release, U records `low := max(low, b)` (it never decreases) and removes the entries with
  `seq < low`. A request with `seq < low` is refused `released`, without being recorded or
  dispatched.
- **I0′:** the record is monotone above `low`. An entry is removed only below `low`, and `low`
  rises only through a release request read from the client. I1–I4 are unchanged above `low`.
- **I2 below `low`:** a retry is refused, never executed again. The client gave up the key's
  replay when it released it.
- **User API:** `POST /v1/sessions/{id}/requests` accepts `seq`. The UI and SDK send `seq` and a
  release every N results read. Requests without `seq` behave as today and are never released.

## 3. Alternative

**Tombstones:** after a client-acknowledged release of explicit keys, U keeps only a 16-byte
digest of each released key, and refuses a retry of a released key.

- It needs no ordering and the API change is smaller.
- The record still grows, by about 16 B per request instead of 640 B: 16 KB per 1,000 turns.
- The oracle limit would come back in a much longer conversation.

## 4. Acceptance

- U's state is bounded over 200 turns.
- The opt-in 200-turn test passes, oracle-checked within the current caps (128 MB history,
  4 GB memory).
- Negative tests:
  - a request below `low` is refused and not dispatched;
  - the checker rejects a removal without a release or above `low`;
  - the checker rejects a `low` that falls;
  - a restore across a release leaves U and the client consistent.
