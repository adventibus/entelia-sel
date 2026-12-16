# Package lifecycle and the rest of the User API (production.md D)

Status: **approved 2026-12-14** (§1 as written; §2; §3 including its side channel). It changes no Formal semantics and adds no Engine
primitive. Everything below is SEL data, SEL executors and deployment components.

What D still needs:
- upgrade, uninstall and restore of Worker Packages;
- user settings;
- streamed output, marked as not committed.

The rest of D is implemented and verified: artifacts, hosting, discovery, provisioning, files,
history, and the extensibility check (completion matrix).

## 1. The system's package lock (upgrade, uninstall, restore)

Today any Worker may host any version of a package. No one records which version a system runs,
or whether a new version can take over the states that exist.

**Proposal.** Package versions and compatibility are recorded by the Configurator:

1. **State versions.** Each program in a manifest gains `state: {version: N, accepts: [M, N]}`. The
   package declares which state versions its code reads. A program without it has version 1.
2. **The lock.** The Configurator's committed state holds the lock, `{package: {version, digest,
   types: {type: state_version}}}`. It is written at bootstrap from the plan. A Worker reads it
   (the Admin's data) and refuses to host a package whose version or wheel digest differs from the
   lock. A refusal is reported in the log; the Worker never runs unlocked code.
3. **Upgrade** is an Admin call to the Configurator, `upgrade {package, version, digest,
   manifest}`. It is committed only if:
   - for every type of the package that has executors, the new `accepts` contains the locked state
     version, which keeps the meaning of existing states;
   - its operations are a superset of the old ones, with input schemas that accept every input the
     old schemas did, which keeps the meaning of pending operations.

   Otherwise it is refused, with the reason. Workers of the old version stop taking executors of
   that package once the lock moves. Workers of the new version take them over. This is the same
   path as a Worker replacement (C2).
4. **Uninstall** is `uninstall {package}`. It is refused while any executor of its types exists,
   or while any registry description or plan names one. An artifact still in the lock is never
   removed.
5. **Restore** is an Engine restore of a generation. It brings back the lock committed in that
   generation. The restore check, run by the Admin before resuming Workers, refuses to resume if a
   locked version's wheel or digest is not installable. Resources come from the existing resource
   checks (C5 and the Workspace targets).

## 2. User settings

Settings are a file in the principal's own workspace, `/users/<p>/.entelia/settings.json`, written
with the User API's `file`. When `U` dispatches a task or opens a conversation, it reads the file
through its scoped Workspace end. It passes only the fields the agents provider's policy lets a
user override (`overrides`: today `model_source` and `limits`). This adds no new store, and the
policy decides what a user may change.

## 3. Streamed output (security trade-off: needs approval)

The committed answer stays the only result. A stream is a display aid, outside the model:

- The Model Worker posts inference deltas to the gateway, on `POST /v1/streams/{session}/{turn}`.
- It authenticates with a per-session stream credential that the Session Provider issues at
  session creation. It reaches the Model Worker as a scoped reference (C5), never as a raw secret
  in state.
- The gateway relays the deltas to the session's principal, as server-sent events on `GET
  /v1/sessions/{id}/stream`. Every event carries `committed: false`.
- Deltas are never stored, and losing them changes nothing.

The trade-off is a new path from a Worker to the gateway that carries model output. The output is
the principal's own, but it bypasses the committed record. The alternative is no streaming: the UI
polls the committed answer.

## 4. Implementation (2026-12-14)

- §1: `entelia_std/lock.py` holds the entries, the digests and the compatibility rules. The
  Configurator gains `lock`, `upgrade` and `uninstall`, and `run` may carry the lock.
  `entelia_std.runtime.serve` refuses unlocked packages at start and exits when the lock moves
  (`package_lock`, `package_lock_check_s`). `scripts/artifacts.py` writes `lock.json` and runs
  `check-lock` (the restore check). `uninstall`'s executor count is the caller's reading of the
  store; the Configurator records it as given.
- §2: implemented as written. The target's `overrides` lists what a user may set; the standard
  definition allows `limits` only.
- §3: `entelia_std/stream.py`. The reference is `stream:<session>`; U gives it to its Agents, and
  the contract checks that an Agent holds only its own session's. The credential is HMAC(reference)
  under the store's `stream_key` (no per-session issue, no secret in state). The Model posts deltas
  when its backend has `infer_stream`: the scripted one, and the OpenAI-compatible one with `stream:
  true`, reassembling tool-call fragments. The gateway checks and relays them (`POST /v1/streams`,
  `GET /v1/sessions/{id}/stream?from&wait`, server-sent events, in memory only, `committed: false`).
