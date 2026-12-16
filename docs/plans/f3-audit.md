# F.3 code audit (2026-12-15)

The directive's F.3 audit over `packages/*/src` and `std/src`: shared mutable state, exception
handling, unbounded collections, repeated full scans, blocking I/O, secret handling and
platform-specific assumptions. Every finding was read in the code before it was acted on.

## Fixed

| # | Where | Defect | Fix | Test |
|---|---|---|---|---|
| 1 | `session/gateway.py` `alias_token`, `data` | asking about a made-up session id minted and kept an alias token (file and cache): unbounded growth by any user; token files took the umask (often 0644) | a 404 drops the token again; token files are created 0600 | `test_asking_about_made_up_sessions_leaves_no_alias_token_behind` |
| 2 | `session/gateway.py` handler | no socket timeout: a client that announces a body and never sends it held a request slot forever (64 of them: every request 503) | `request_timeout_s` (default 30) on the connection | `test_the_gateway_bounds_request_bodies_and_requests_at_once` (stalled clients) |
| 4 | `mcp/client.py` `_call` | `select` on the pipe under a buffered `readline`: an answer written together with a notification sat in the buffer, reported lost (`Uncertain`); a partial line blocked past the deadline; Windows has no `select` on pipes | one reader thread per server process feeding a bounded queue, waited on with the deadline | `test_a_stdio_answer_written_together_with_a_notification_is_read` (fails on the old code) |
| 5 | `sandbox/bounded.py`, `runtimes.py`, `waiter.py` | a command that left a background child holding its output blocked the caller forever (the pipe never ended); the waiter's time limit killed only the direct child | pipes are drained at most `DRAIN_S` after the command ends; a synchronous command's process group and the waiter's group (but the waiter) are killed when the command ends or times out | checked by hand: `sh -c 'sleep 30 & echo done'` returns at once, a timed-out waiter leaves no process |
| 6 | `std/oauth.py` `token` | any refresh failure deleted the tokens: an endpoint outage or 429 forced a new authorization, and a lost refresh race (rotating refresh tokens) deleted the winner's token | no answer or a transient status raises `StoreUnavailable` (refused before anything is sent) and keeps the tokens; a refusal takes the store's newer token if another Worker rotated it, and deletes only the token it refused | `test_a_refresh_that_fails_for_a_while_keeps_the_tokens_and_a_lost_race_takes_the_winners` |
| 10 | `session/gateway.py` `stream_post` | `stream_key` read from the store at every token delta (a file parse, or an OpenBao round trip) | cached 30 s; a credential the cached key does not verify reads it again (at most once a second), so rotation needs no wait | existing stream tests |
| 12 | `mcp/http.py` `session` | a pooled session taken but not yet locked could be closed by a concurrent `_expire` | marked used under the pool lock when taken | — |
| 13 | `session/oidc.py` `_key` | while the issuer was down, every request with an unknown `kid` refetched the JWKS under the gateway lock | one attempt per `REFETCH_S`, answered or not | — |
| 15 | `std/runtime.py` `withdrawn` | the cache's key and types were updated in two steps, read unlocked by concurrent activations | one tuple, replaced whole | `test_package_lock` |

## Open, with the retention spec (state-lifecycle.md; questions 2–4 with the user)

These grow with use and are bounded only by a retention rule. Removing entries
would change what the programs guarantee (an id never reused, a principal's binding kept), so
the retention spec decides them; none is changed here.

- **3** Session Provider `sessions`: one entry per `createSession` ever (denied ones included),
  scanned by `in_status` and the invariant at every step. The entry is what refuses a reused id.
- **8** Auth `bound`: one entry per session and derivation, scanned per `acquireCredential`.
- **9** U `prompts` (resolved prompts kept), User Interaction `ids` (never reused), Tool `low` and
  the record entries of callers that ended without a Release.

## Open, Phase II (platform)

- **7** Windows: `fcntl` imported at module top (`sandbox/attachment.py`, `workspace/storage.py`),
  `O_DIRECTORY`/`dir_fd`, `os.killpg`, `WNOHANG`; `BASE_ENV`/`ENV` set a POSIX `PATH` and drop
  `SystemRoot`. macOS: the minimal `PATH` misses Homebrew; the default Sandbox driver is `bwrap`.
  The desktop packaging (Phase II) chooses the drivers per platform; the stdio MCP read no longer
  needs `select` (#4).

## Not changed

- **11** `std/stream.py`: a delta is a synchronous POST with a 5 s timeout. Deltas are best
  effort; an unreachable gateway costs at most 5 s per delta. To revisit with the stream's
  measurements (F.4).
- **14** the OAuth authorization URL (with its one-use `state`) is in Auth's record and messages:
  it is what the user is sent to. The `state` binds the flow to a principal and is one-use with a
  10-minute expiry; the PKCE verifier and the code never reach state. A reader of the journal who
  completes the flow first binds their own account's token to the victim's principal (the victim
  then uses the attacker's account, not the reverse). Recorded as a security trade-off for the
  user, not changed.

## F.4 first measurement (small, 2026-12-15)

`tests/test_scale.py` (opt-in, `ENTELIA_SCALE=1`; no oracle recorder). A first small run
(100 turns, 50 sessions) before the run was stopped by the host's memory pressure (other
processes; not the run's own cap):

- **One conversation, 100 turns:** 15 executors throughout; p50 0.32 s, p95 0.43–0.64 s (polled at
  0.1 s); journal about 20 records per turn; store about 0.55 MB per turn; RSS flat (engine 42 MB,
  Agent Worker 58 MB).
- **Sessions created, used once and ended (50):** **every ended session leaves 5 executors** (its
  User executor, UI, Sandbox, provider and registry) and about 14 channels; the store grows about
  1.6 MB per session; p50 rises from 1.3 s to 1.9 s by session 50. At the directive's 10,000
  sessions that is about 50,000 executors and 16 GB. The Agents of a session do end. Its other
  executors are kept for good, because nothing ends them. This is an F.4 blocker and needs a
  decision on session lifecycle (with the user).

## F.4 second measurement (small, after the session ending; 2026-12-15)

100 turns, 100 sessions created, used, ended and released one after another, then 8 and 32
concurrent sessions. Capped at 10 GB. The run was stopped during the 32-session level (below).

- **Live executors bounded:** per tenth 23, 33, 43, 53, 50, 47, 45, 41, 39, 36 (baseline 9).
  The sessions of the last minute are still ending (the scheduler's idle offer interval). Channels
  stay at about 25.
- **Shared services' state still grows per session:**
  - Model: 47 KB at 10 sessions, 473 KB at 100;
  - Workspace: 5 KB, then 85 KB;
  - Auth: 2.6 KB, then 19.5 KB;
  - Session Provider: 6.3 KB, then 19.1 KB.

  This is the T0′ record of closed caller ends (a `low` row and the entries above it per end),
  plus the Provider's id guard. The Engine records the actor's whole state in every step that
  carries data, so the store grows faster than linearly: 13 MB at 10 sessions, 275 MB at 100.
  The median latency rises with it, from 1.3 s to 2.9 s. Proposal: SEL4 T0″
  (`docs/spec/proposals/tool-record-closed.md`, for approval).
- **One conversation, 100 turns:** 15 executors, p50 0.32 s, journal about 21 records per
  turn, store 0.56 MB per turn, RSS flat.
- **32 concurrent sessions:** the test process, which also hosts the gateway, grew past 10 GB
  (616 MB during the sequential phase) and the run was stopped. The cause is open, and the next
  thing to find: the gateway, or the test's own polling and measurement.

### F.4 concurrency diagnosis (2026-12-15)

8 and 16 concurrent sessions, 2 messages each, capped at 6 GB:

| Level | Harness | Messages | Errors | Wall | Throughput | p50 | p95 |
|---|---|---|---|---|---|---|---|
| 8 | client per call | 16 | 0 | 68.6 s | 0.23 msg/s | 26.5 s | 36.5 s |
| 16 | client per call | 32 | 0 | 203.7 s | 0.16 msg/s | 72.4 s | 149.1 s |
| 8 | one shared client | 16 | 0 | 3.4 s | 4.66 msg/s | 1.0 s | 1.9 s |
| 16 | one shared client | 32 | 0 | 9.8 s | 3.27 msg/s | 2.9 s | 5.9 s |

- **The cause was the test harness, not the system.** `Deployment.call` made a new `httpx`
  client, with a new TLS context, on every poll: 10 polls a second per session thread. That is
  native memory (traced Python allocations stayed near 20 MB while RSS passed 1 GB, and 10 GB at
  32 sessions). It also took the GIL from the gateway, which runs in the test's process. With one
  shared client, latency and throughput are those of the system.
- **Teardown checks bounded.** The contract checks held the state after every journal prefix in
  memory (records × state size). They now keep it in a temporary SQLite file, compressed, and
  read it back a few states at a time (`checks.Spilled`). The per-session SEL-21 flows run in one
  pass instead of one pass per session. The secret scan reads the recorded history line by
  line. None of the checks changed.
