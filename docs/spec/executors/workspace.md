# Workspace (`std.workspace`)

**Status: Phase 0 final design (base `d0172a4`), for the owner's review before any code changes.** Builds on the
shared contract ([`README.md`](README.md): §8a the standard, §8b timed duties, §8c late
answers) and on the shared service base ([`tool.md`](tool.md)). Part I is binding on every compatible
implementation; a Part I change against `d0172a4` is marked **[v0.1]**. Part II is SEL's design: each table row is
**[now]** (the code at `d0172a4` does this, in the named function) or **[change n]** (Part II §9, item n). How a
Sandbox uses a Workspace scope is [`attachment.md`](attachment.md); nothing here names a Sandbox's internals.

Paths in Part II: `ws/` is `packages/workspace/src/entelia_workspace/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose

- **What it does.** Scoped access to the files of one storage resource: read (whole, by bytes, by lines), list,
  glob, search, stat, write, delete, and where the backend can, conditional changes (`expected_version`, `edit`,
  `move`) and `mkdir`. Files larger than one request are written in parts. It makes narrower ends of a scope, and it
  issues attachments, so that a Sandbox that reaches the storage itself stays within a scope.
- **Who uses it.** Any executor that holds a scoped end: an Agent, an analyst program, a Sandbox (through
  attachments), a provider handing scopes on. It works the same with none of them present.
- **What it does not do.**
  - It knows nothing of prompts, Skills, conversations or working directories. Every path is absolute and checked
    against the end's scope; a caller's working directory grants nothing.
  - No bulk edits, data processing, Git or formatting: those run in a Sandbox.
  - It does not know who holds an attachment and never presumes that a Sandbox exists.
  - No snapshot of a tree: a list, glob or search page is a view at the moment it ran.
  - No lock for callers, no undo.
  - It deletes no caller's file on its own; it removes only the staged parts of abandoned uploads (§8).

## 2. Endpoint

- **A scoped end is obtained** from the creator (the initial scopes are the creator's, never a requester's; with a
  provider, the requester's handover end is the first scoped end), by `narrow` or `derive` (§4) through a scoped end,
  or by transfer of a scoped end, whose scope moves with it.
- **Lending** (README §6): `narrow`, `derive` and `resolver` lend the new end with their `ok`; the answer's `ep` names
  it. `attach` carries no end.
- **Passing on:** whoever holds a scoped end may transfer it; to keep one's own access, `derive` first.
- **Duplicating:** a duplicate made by anyone but the Workspace (a Registry `lookup`, a provider grant) carries no
  scope (§3).
- **Giving back** (README §6): the holder transfers the end back over itself; the Workspace closes the channel and
  the scope ends. Its settled results go with it; an unsettled one stays (README §5).
- **The management end** is the creator's, named at creation; it is never lent, and `narrow`/`derive` never make it.

## 3. Authority

- **Scoped ends** `{prefix, mode}`, `mode` `r` or `rw`, for using the files. **The management end** for what affects
  every holder (§4, *Management*); it reads and writes no file.
- **Authority is the end the call came through.** Nothing in a request grants anything. A path outside the end's
  `prefix`, and every hidden path (§9), is refused `out_of_scope`.
- **A duplicate carries nothing:** every operation through it is `refused(no_scope)` (Formal "fail-closed").
- **Narrower ends are made only by the Workspace:** `narrow {prefix, mode?}` gives an end with `prefix` within the
  caller's and `mode` no wider; `derive {}` an end with exactly the caller's scope.
- **A resolver end** (README §5) may only `check_effect` and `record_resolution` for the calls it names.
- **No revocation:** a scope ends only when its channel is closed.

## 4. Operations

### 4.1 Common types

| Type | Definition |
|---|---|
| `Path` | text, absolute, normalized (`/a/b`, no `..`, no NUL); `/` is the resource's root |
| `Version` | opaque text; a different one means the file may have changed; compared only for equality |
| `Mode` | `"r"` or `"rw"` |
| `Cursor` | opaque text given as `next` by a cut list, passed back as `cursor`; valid only with the same request fields (README §7) |
| `Edit` | `{old: str, new: str}` |

### 4.2 Requests and answers

| Operation | Request | `ok` answer |
|---|---|---|
| `describe` | `{}` | `{scope: {prefix, mode} \| null, effects, ops, abilities, limits, timed, offer, sizes}` (`sizes`: [`tool.md`](tool.md) §4.3 [v0.1]) |
| `stat` | `{path}` | `{kind: "file" \| "dir", size?, version?}` |
| `read` | `{path, encoding?: "base64", offset?, length?}` or `{path, line ≥ 1, lines ≥ 1}` | `{text \| data, version?, size?, next?}`; by lines `{text, version, next_line: int \| null}` |
| `list` | `{path, limit?, cursor?}` | `{names: [str], next?}` |
| `glob` | `{pattern, path?, limit?, cursor?}` | `{paths: [Path], next?}` |
| `search` | `{query, path?, glob?, regex?: bool, case?: bool, limit?, cursor?}` | `{matches: [{path, line, text}], next?, skipped: [{path, why}]}` |
| `write` | `{path, text \| (data, encoding: "base64"), exclusive?: bool, expected_version?: Version \| null}` | `{version?}` |
| `delete` | `{path, expected_version?}` | `{deleted: bool}` |
| `mkdir` | `{path}` | `{created: bool}` |
| `move` | `{from, to, expected_version?, to_version?: Version}` **[v0.1]**, replacing `replace` | `{version?}` |
| `edit` | `{path, expected_version, edits: [Edit]}` | `{version}` |
| `write_part` | `{path, upload, size, sha256, offset, data}` | `{next, size}` |
| `write_end` | `{path, upload, size, sha256, exclusive?}` | `{size, version?}` |
| `write_status` | `{path, upload, size, sha256}` | `{next, ended, part_bytes, max_bytes}` |
| `write_cancel` | `{path, upload, size, sha256}` | `{}` |
| `narrow` | `{prefix, mode?}` | `{ep}` |
| `derive` | `{}` | `{ep}` |
| `attach` | `{prefix?, mode, connection: "copy" \| "direct", kinds: [str]}` | `{attachment}` ([`attachment.md`](attachment.md) §4.1) |
| `check_effect`, `record_resolution`, `resolver`, `reconcile`, `unsettled` | [`tool.md`](tool.md) Part I | as there |
| `holders` (management) | `{limit?, cursor?}` | `{scopes: [{prefix, mode, count}], next?}` (no end named) |
| `uploads` (management) | `{limit?, cursor?}` | `{uploads: [{id, prefix: Path \| null, bytes, age_s}], next?}` |
| `cancel_upload` (management) | `{id}` | `{cancelled: bool}` |
| `close` (management) | `{}` | `{unknown, resolvers, more?}` (README §5 shape) |
| `unsettled`, `resolver` (management, only after a `close` answered with `more`) | as [`tool.md`](tool.md) | over the rest of every end's unsettled calls (§8) |

**Notes per operation:**

- `describe`: `effects` as [`tool.md`](tool.md) (class, `repeat_safe`, `effect_free`, `supersedable`, `fences`).
  `ops`: `{<op>: {revision}}` (README §6). `offer`: `{tools: [ToolEntry]}` (`agent.md`, "Standard bindings"), one
  entry per file operation this end may use (`read`, `list`, `glob`, `search`; for `rw` also `write`, `edit`,
  `delete`, as offered), with `operation`, `input_schema`, `answer: "result"`, `paths`, `files: "changes" | "none"`
  and `revision`. `abilities`: `versions`, `versions_return`, `conditional`, `proof` (§6.3), `mkdir`, `move: "atomic"
  | "none"`, `parts: {part_bytes, max_bytes} | null`, `search`, `attachment: {kinds, connections}`. `limits`:
  `read_bytes`, `list_page`, `glob_limit`, `search_limit`, `search_bytes`, `max_file_bytes`, `upload_bytes`,
  `upload_ttl_s`, fixed at creation. `timed` **[v0.1]**: the sweep setting and its policy (§8; README §8b).
- **Large files.** `read` gives the whole file, or the byte range `offset`, `length` with `next` where the next part
  starts; text cut inside a character starts the next part at that character. By lines, `next_line` is null at the
  end. Lines and bytes are never mixed in one request. Bytes, size and version come from one storage answer. A file
  over `read_bytes` is refused `too_large {size, most}` before anything is read: read it in parts.
- **Writing a large file in parts.** A client names an upload: `path`, its own `upload` id, the whole file's `size`
  and `sha256`; every part call carries all four, so two uploads, also to one path, never mix. `write_part` stages
  the bytes `data` (base64, as every byte field: RFC 4648 standard alphabet with padding; anything else is
  `bad_request {field: "data"}`) at `offset`, in order, without gaps (the same part again is `ok`). `write_end` publishes the whole file at
  `path` in one atomic step if the parts are exactly `size` bytes with that `sha256`, else nothing changes at `path`;
  the same `write_end` again finds its kept answer. `write_end` replaces like a plain `write` (last-writer-wins), or
  with `exclusive: true` creates only where nothing is. `write_status` says where the next part starts (a client
  continuing after a failure asks this). `write_cancel` forgets the parts. Staged parts are no caller's file and are
  never listed (§9).
- `list`: at most `limit` (default and maximum `list_page`) names, in name order, `next` iff more follow. `glob`:
  `pattern` relative to `path` (default the scope's prefix), with `*`, `**`, `?`, `[...]`; never leaves the scope;
  path order; it matches files only **[v0.1]**. `search`: text files below `path`; `next` when `limit` matches or `search_bytes` were read; `skipped`
  names files of this page not searched (`too_large`, `not_text`); only where `abilities.search`.
- `write`: replaces the whole file atomically; parent directories are made. `exclusive: true` creates only where
  nothing is; the same content again is `ok`. `expected_version`: only if the file is at that version; `null`: only
  if absent (§6.3). The answer carries the new `version` where the backend gives it.
- `delete`: a file, never a directory; `deleted: false` when nothing was there. `expected_version` as for `write`.
- `mkdir`: only where `abilities.mkdir`.
- `move` **[v0.1]**: only where `abilities.move == "atomic"` (one rename on one filesystem). `expected_version`:
  `from` must be at it. Without `to_version`, `to` must be absent (else `exists`); with it, `to` must be at that
  version (else `version_conflict`). So a `move` never replaces a file silently. [`d0172a4`: `replace: true` replaced
  `to` unconditionally.] No non-atomic move: a caller writes the new file and deletes the old one.
- `edit`: every `old` matches the file **as it was at `expected_version`** exactly once, no two matches overlapping;
  the replacements are applied together to that original. No fuzzy matching, no whitespace folding.
- `narrow`, `derive`, `attach`: no storage call; `attach`'s `prefix` defaults to the end's.
- `uploads`: `prefix` is the scope the upload was staged under, or `null` when no scope the Workspace still holds
  stages there. `id` is an identifier for management, never authority: only `cancel_upload` through the management
  end takes it, and knowing one reaches no file.
- `close`: the normal ending (§8); one answer; with `more: true` the rest is taken through the management end's
  `unsettled` and `resolver` before the Workspace ends.

### 4.3 Abilities by backend

| | `filesystem` | `s3` | a Worker's own driver |
|---|---|---|---|
| `versions` | yes | yes (ETag) | as declared |
| `versions_return` | yes: inode, times and size can recur | yes: the same bytes give the same ETag | as declared |
| fences | none (§6.3) | none (§6.3) | only those declared and tested |
| ranged reads | yes | yes | optional |
| `conditional`, `proof` | yes; `proof` only where the filesystem has extended attributes | yes (object metadata) | as declared |
| conditional delete | yes | only where the store honours `If-Match` on DELETE; else `unsupported` | as declared |
| conditional changes cover | Workspace Workers and `copy` attachment holders; not outside programs, not `direct` commands | every writer that uses conditions | as declared |
| `mkdir` | yes | no | as declared |
| `move` | `atomic` within one filesystem | `none` | as declared |
| `parts` | yes | yes (one PUT, at most 5 GiB) | only with `place` |
| links | never followed; a link on the way is `out_of_scope` | none | must refuse a physical target outside the scope |
| `search` | yes | no | optional |

## 5. Results

`ok` is the operation's answer of §4.2. **Common refusals** (any operation, nothing done): `unknown_op`,
`too_large`, `released`, `conflict` (same key, other request), `no_scope`, `not_permitted` (the end's role lacks the
operation), `bad_request {field}`, `ending` (after `close`). A refusal is a reason name, then a typed detail.

| Operation | Its own refusals (nothing changed) |
|---|---|
| `stat` | `out_of_scope`, `not_found`, `unavailable` |
| `read` | `out_of_scope`, `not_found`, `not_a_file` **[v0.1]** (a directory), `too_large {size, most}`, `not_text`, `unavailable` |
| `list`, `glob`, `search` | `out_of_scope`, `unavailable`; `list` **[v0.1]**: `not_found` (no such directory), `not_a_directory` (a file); `glob`, `search`: `bad_request`; `search`: `unsupported` |
| `write`, `delete` | `read_only`, `out_of_scope`, `not_a_file` **[v0.1]** (the path is a directory), `not_a_directory` **[v0.1]** (`write`: a parent is a file), `exists` (exclusive write, other content), `version_conflict {version}` (current version, or null if absent), `unsupported`, `unavailable` (only when nothing was sent or the storage said it did nothing) |
| `mkdir` | `read_only`, `out_of_scope`, `not_a_directory`, `unsupported` |
| `move` | `read_only`, `out_of_scope` (either path), `not_found`, `not_a_file` **[v0.1]** (`from` is a directory), `exists`, `version_conflict {version}`, `unsupported` |
| `edit` | `no_match {index}`, `ambiguous {index, count}`, `overlap {a, b}`, `version_conflict {version}`, `not_found`, `not_text`, `too_large`, `read_only`, `out_of_scope`, `unsupported` |
| parts **[v0.1: typed details]** | `wrong_order {next}`, `missing_part {next}`, `beyond_size {size}`, `part_conflict {offset}`, `wrong_sha256`, `exists`, `ended`, `too_large {size, most}`, `too_many_uploads {most}`, `quota {staged, most}`, `not_a_file`, `unsupported` [`d0172a4`: free text after the name; `not_supported`] |
| `narrow` | `beyond_scope` |
| `attach` | [`attachment.md`](attachment.md) §5 |

**`uncertain {call_id}`**: a change was sent and the storage gave no usable answer; or, only in a `nonrepeatable`
Workspace, any storage operation, reads included, was cut off by a lost Worker. Never for `narrow`, `derive`,
`attach`, `holders`, `close` or the settlement operations.

| Answer | Meaning | What to do |
|---|---|---|
| `refused(no_scope)` | this end carries no scope | ask a scope holder for `narrow` or `derive` |
| `refused(out_of_scope {prefix})` | the path is outside the end's prefix | correct the path |
| `refused(read_only)` | an `r` end | ask for an `rw` end |
| `refused(version_conflict {version})` | a conditional change found another version | read again, rebuild, send under a new key |
| `refused(no_match \| ambiguous \| overlap)` | an `edit` that cannot apply | read again, make each `old` unique |
| `refused(unavailable)` | nothing was sent, or the storage said it did nothing | send again later; a new key is fine |
| `refused(unsupported)` | not offered here | see `describe` |
| `uncertain {call_id}` on a change | it may or may not have landed | keep the `call_id`; `check_effect` (a conditional change answers `happened` where the file carries the proof; looking at the file decides nothing by itself, §6.3); repeat under a new key only where §6.2 says it is safe for you. A later `ok` does not settle the first call (README §5) |
| `uncertain` on a read | cut off by a lost Worker (`nonrepeatable` only) | read again under a new key; the entry closes with basis `no_effect` |

## 6. Effects

### 6.1 Effect class

One class for the executor (Formal `Tool.effectClass`), fixed at creation, named in `describe.effects`, chosen by
the creator from the backend's **verified** statements and the sharing of paths:

- `idempotent`: only where the creator states that no two writers share a path (a Worker's re-run of a plain write
  can overwrite another writer's later change). It offers no conditional change.
- `deduplicated`: only on a backend whose tests show that it honours the `call_id` as a key for plain changes;
  neither `filesystem` nor `s3` does.
- `nonrepeatable`: every other case, and required where paths are shared or conditional changes are offered. Every
  storage operation, reads included, runs at most once.

### 6.2 Outside effects and repeat safety

"Repeat safe" (README §5): the same request sent again under a **new** key does no harm even if the first lands late.

| Operation | Changes storage | `repeat_safe` | `uncertain` possible |
|---|---|---|---|
| `describe`, `stat`, `read`, `list`, `glob`, `search`, `write_status`, `uploads` | no | yes | only in a `nonrepeatable` Workspace, after a lost Worker |
| plain `write`, plain `delete`, plain `write_end` | yes | only with no other writer of the path | yes |
| exclusive `write`, exclusive `write_end`, `mkdir`, `write_part`, `write_cancel`, `cancel_upload` | yes (staged parts only, for the last two) | yes | yes |
| conditional `write`/`delete`/`move`, `edit` | yes | yes only where versions never recur (not `filesystem`, not `s3`) | yes |
| `narrow`, `derive`, `attach`, `holders`, `close`, settlement | no | yes | no |

### 6.3 Conditional changes

`write`/`delete` with `expected_version`, `move`, and `edit` are conditional, **not idempotent**: sent again after
the first landed, the version no longer matches and the answer would be `version_conflict` although the change
happened.

- `ok {version}`: this request made the change. At one moment the file was at `expected_version` (absent, for `null`)
  and this request replaced it, with nothing written in between by a **covered** writer (§4.3). Nothing is promised
  against an uncovered one. Where `versions_return`, an old version can match again.
- `refused(...)`: nothing was written. `version_conflict` after the change was sent comes only when the storage
  itself said it did not write.
- `uncertain {call_id}`: anything else once the change may have been sent. The Workspace never applies it again.
- **Proof.** Content cannot prove that our change landed. `reconcile` answers `happened` (and records it, basis
  `reconciled`) only where `abilities.proof` and the current file carries the request's `call_id`; `check_effect` only
  reports what is kept and never reads the file ([`tool.md`](tool.md) §5); `not_happened` only when the change
  was never sent; otherwise it stays `uncertain` until a resolver holder decides (README §5).
- **Fences** only by a guarantee the backend states and tests show: `version` (another version **and** versions never
  recur), `deadline` (`effect_deadline_ms`). On `filesystem` and `s3` nothing is fenced, superseded or inspected; a
  lost change closes only by the proof, by the ledger (never sent) or by a resolver holder's decision.

### 6.4 Superseding

A later call closes a lost one as `superseded {by}` only under README §5, where "the same resource and scope" is the
same path within the same scope, and only for a plain or exclusive `write` or `delete` whose later call is the same
request answered `ok`, and `mkdir`. Never for a conditional change. On the standard backends nothing is fenced, so
nothing is superseded there.

### 6.5 Settling

[`tool.md`](tool.md) Part I. Reads are `effect_free`: a recovered read closes with basis `no_effect`.

## 7. Concurrency

- **Parallel requests** from any number of ends are accepted; each is answered once, matched by end and key, in any
  order (a read and a write waiting together have no promised order).
- **Repeat:** the same key and request gets the recorded answer; the same key with another request is
  `refused(conflict)`.
- **Atomic whole-file replace:** a reader sees the old file or the new one, never a mix.
- **Per file, not across files:** an acknowledged change is seen by every later operation on that file, through any
  end or attachment (Formal's minimum `H_W`). No order across files or callers.
- **Pages are not snapshots:** a name added or removed between pages may be missed or shown once more.
- **Who writes, and what is protected** (the only silent overwrite is a plain change, stated here):

| Writer | Method | Against another writer's change | Visible to others |
|---|---|---|---|
| a caller's plain `write`, plain `delete`, plain `write_end` | unconditional replace or remove | **last-writer-wins**: may overwrite any change, also an attachment holder's, also when a Worker repeats it after a failed commit or a restore | at once |
| a caller's exclusive `write` or `write_end` | create only where nothing is | never overwrites | at once |
| a caller's conditional change (`expected_version`, `edit`, `move`) | the kind's conditional method ([`attachment.md`](attachment.md) §4.3) | atomic against every covered writer; of two expecting one version at most one is `ok` | at once |
| a Sandbox's `copy` write-back | per changed file, conditional on what its copy last agreed with the storage | atomic: a conflict, never a lost update | when the write-back is done |
| a command under a `direct` attachment | plain filesystem writes | not covered: can race and lose a conditional change | at once |
| an outside program | none (the filesystem lock is advisory) | not covered | — |

Files a program's state depends on are written once with `exclusive: true` under a name made from their content.

## 8. Lifecycle

- **Creation:** the creator gives `resource`, `driver`, the initial scopes, the effect class, `conditional`, the
  management end, `limits` and the sweep setting **[v0.1]**; none changes afterwards.
- **Use:** the Workspace holds no Worker while idle and may live as long as the system.
- **Timed behaviour [v0.1]: the sweep of abandoned uploads** (README §8b). An upload with no new part for
  `upload_ttl_s` (default 24 h) is removed by a sweep at most every `sweep_ms` (default 3,600,000; `null` is off: staged
  parts stay until `write_cancel` or `cancel_upload`). A due sweep runs with no other traffic, never before its time
  (`timing.md` Pattern B). `describe.timed.sweep_ms` repeats the setting. A wake is never taken
  as proof: the sweep looks at the parts' age itself. [`d0172a4`: a rest with a 5 s hint while a sweep is pending.]
- **Ending:** `close {}` through the management end. New calls are refused `ending`, except that until the hand-over
  is complete a repeat of a recorded key still gets its answer, and the settlement operations through scoped and
  resolver ends are still served; calls already accepted are answered. The resolvers of unsettled entries go to the
  management end's holder in the `close` answer (README §5). A pending sweep is dropped. Files are
  untouched.
- **Many unsettled entries.** `close` has one answer. If they do not all fit (at most 64 and the answer's room), it
  carries the oldest with their resolvers and `more: true`; the Workspace **does not end until the rest is handed
  over**: the management end's holder takes them with `unsettled {limit?, cursor?}` and `resolver {calls, rights}`
  (at most 64 calls of any ends per resolver). Meanwhile callers may still settle their own entries. If the
  management end's channel closes first, the Workspace stays, holding no Worker, the entries still settleable by
  their callers or the operator ([`tool.md`](tool.md)), and ends only when none is left unhanded.
- **After the hand-over:** every call is refused `ending` (a repeat still gets its answer); every end is given back
  and the executor terminates.
- **Ending words** (README §6): only `close`. A `Stop` or other notice is read and ignored.
- **A restore leaves the storage ahead:** restoring the Engine takes back commits, not files.

## 9. Limits

- **Answer size:** at most the content bound (about 1 MB). **Cut lists:** `list`, `glob`, `search` page as README
  §7; the next page starts after the last name shown.
- **Parts:** `max_file_bytes` (256 MiB) per file, `upload_bytes` (512 MiB) staged per scope, 16 uploads under way per
  scope, 32 ended answers kept per scope.
- **Waiting calls:** at most 32 accepted and unanswered; past that, or past the state bound, a request is left
  unread until there is room, never lost. At 64 unsettled effects of one end, new effects through it are refused
  `unresolved_effects`.
- **Hidden paths:** `/.entelia-resource` (the resource's identity) and all of `/.entelia` (the Workspace's own place;
  the staging place `/.entelia/uploads` is inside it) are no caller's path, whatever the scope: never listed, never
  matched by `glob` or `search`, and refused `out_of_scope` when named.
- **Clean-up:** files stay until someone deletes them; a scope goes with its channel; a recorded answer when its key
  is released or its end given back; abandoned staged parts by the sweep (§8). An unsettled entry, an upload being
  written and a call in flight are never dropped.
- **Trust boundary (README §7):** the scope check is the Workspace Worker's own code (Formal `H_scope`); its storage
  configuration reaches the whole resource. The limit between scopes is a **trusted-Worker limit**, not isolation;
  the backend also refuses a physical target outside the prefix it is given, and the filesystem writers' lock is
  advisory. An attachment's credential reference names no holder ([`attachment.md`](attachment.md) §4.2).

## 10. Example (no Agent)

```python
class NotesState(ServiceState):
    files: Endpoint | None = None   # a scoped Workspace end, given at creation

# in a state function: read, then change one line only if nobody changed the file meanwhile
self.call(ctx, s.files, {"op": "read", "path": "/users/a/notes.md"}, "read")
# ... the reply's handler records out["ok"]["text"] and out["ok"]["version"]; a later state function sends:
self.call(ctx, s.files, {"op": "edit", "path": "/users/a/notes.md", "expected_version": version,
                         "edits": [{"old": "status: draft", "new": "status: final"}]}, "edit")
# ok {version} -> done;  refused(version_conflict) -> read again;  uncertain -> check_effect, or settle
```

`examples/compositions/analyst.py` is a full executor that uses a Workspace end and nothing else of SEL.

---

# Part II: reference implementation

## 1. What it provides

SEL's Workspace (`Workspace`, `__init__.py`) works over one `StorageBackend` (`backend.py`). It serves scoped file
calls, multi-part uploads and attachment issuing, each in a state of its own; it sweeps abandoned uploads, woken by a
Wait its `SWEEP` state keeps (`timing.md` Pattern B); it ends by `close` with a hand-over of unsettled entries. It
calls no other executor. It is built from the [`tool.md`](tool.md) library (Part II §II.2) and owns every state below
**[change 8]**.

**Library functions it uses** (`tool.md` §II.2): the envelope handlers H1–H11, H14–H16 (with its own checks in
`Workspace.asked`, `managed`); `keep_what_came`, `repeated`, `settle`, `upkeep`, `next_call` (narrowed by
`Workspace.next_call`), `serve_call` (extended by `Workspace.serve_call`), `lost_intents` (narrowed by
`Workspace.lost_intents`), `recover`; the ledger path; `orphans`, `adopt_due`, `adopt_found`; `act_local` with
`effects.serve`, `make_resolver`, `list_unsettled`; `described`, `revision`, `bounds.fit`; `timing.wait_plan`.

## 2. Message inventory

| # | Message | From (end) | Keyed | Answer forms |
|---|---|---|---|---|
| R1 | `call {key, req}`, a file, scope, upload, attach or settlement op | scoped, resolver | yes | `reply ok \| refused \| uncertain` (S1) |
| R2 | `call`, a management op | manage | yes | as R1 |
| R3 | `call` malformed, unknown op, too large, released key, repeat, out of turn | any | — | refusal, recorded answer, or deferral |
| R4 | `release {below}` | any | — | none |
| R5 | `woke {id}` **[change 2]** | a Wait it spawned | no | none (the library's H16, [`tool.md`](tool.md) §II.2.1) |
| R6 | any other `reply`, notice (`withdraw`, `stop`, `env`, …), or bytes | any | — | none (strays) |
| R7 | a returned end (view change: the holder transferred its end back) | scoped, resolver, manage | — | — |
| S1 | `reply {key, req, out}` | the caller's end | — | — |
| S2 | a new scoped end with the `narrow`/`derive` reply; a resolver end with `resolver`, the `close` reply or a hand-over `resolver` | caller's end; manage | — | — |
| S3 | spawn of a `std.wait`; its end given back to cancel it **[change 2]** | by `SWEEP`, `ADOPT`; given back also by `ENDED` | — | `woke {id}` (R5) |
| S4 | a settled resolver given back; a returned channel closed; at the end every end given back | itself | — | — |

## 3. Handlers

Every handler only changes state (README §8a). "Served by" names the state whose function takes the job.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| H1 [now] | R1 file/scope op through a scoped end | key ≥ `low`; typed request (`fault`); each path normalized, within `prefix`, not hidden; `rw` for a change; in stage ≠ `open` only settlement | `work += job` (served by SERVE, UPLOAD or ISSUE by kind); else `answers += refused(bad_request {field} \| out_of_scope \| read_only \| ending)` | `Workspace.asked`, `requests.fault`, `requests.changes` |
| H2 [now] | R2 management op | the management role; stage `open` (else `ending`); typed request | `work += job`; else `answers += refused(not_permitted \| bad_request)` | `Workspace.managed` |
| H2a [now] | R2 `unsettled`/`resolver` in stage `handing` | `resolver`: 1–64 distinct unsettled calls, none handed over; rights of the settlement contract | `work += job`; or refusal; **defer** while 256 resolvers are live, until one is given back | `Workspace.managed`, `Workspace.unhandable` |
| H3 [now] | R1/R2 through an end with no role for it | — | `answers += refused(no_scope)` (no scope) or `refused(not_permitted)` | `Workspace.asked` |
| H4 [now] | settlement op through a resolver end | its rights and calls | `work += job`; or `refused(not_permitted \| unknown_call)` | `Workspace.asked`, `ToolService.beyond` |
| H5 [now] | R3 malformed call; bytes | — | `strays += 1` | `Service.on_call` |
| H6 [now] | R3 unknown op, too large | — | `answers += refused(unknown_op \| too_large)` | `Service.on_call` |
| H7 [now] | R3 released key | — | `answers += refused(released)` | `Workspace.asked` |
| H8 [now] | R3 repeat of a recorded key | — | `work += job` (answered from the record or `conflict`); in `ENDED` `answers +=` that answer | `Workspace.asked` |
| H9 [now] | R3 no room, same call waiting, earlier key unread | — | **defer** until an answer is sent or a call served, the waiting copy served, the earlier key read | `Service.on_call` |
| H10 [now] | any call in `ENDED` that is not a repeat | — | `answers += refused(ending)` | `Workspace.asked` |
| H11 [now] | R4 `release {below}` | the end's own keys | `low[via]` raised; told `DONE` entries below dropped; **defer** while a call of that end below `below` is in `work`/`answers` | `Recorded.on_release` |
| H12 [now] | R6 | — | `strays += 1` (not when both ends are ours) | `Service.on_reply`, `Service.on_other` |

R7 is no message: the shared upkeep finds it in the view (S4).

## 4. Private state

`WorkspaceState` extends the library's `ToolState` ([`tool.md`](tool.md) §II.2.7: `work`, `answers`, `record`, `low`,
`resolvers`, `ledger_id`, `ledger_seq`, `calls`, `links`, `next_key`, `strays`, `adopt_ms`, `adopt_next`, `waits`,
`wait_seq`, `last_spawn_ms`, `max_waits`). **Format 7 [change 1]** (`d0172a4`: 6): adds `sweep_ms` and its own `step`;
the library's `ToolState` changes too.

| Field | Type, initial | Fact | Invariant |
|---|---|---|---|
| `resource`, `driver` | str, creator's | the storage's identity; the backend | constant; `resource` non-empty, ≤ 256 B |
| `effect_class` | `idempotent \| nonrepeatable`, creator's | the Formal class | constant; `idempotent` only with the creator's one-writer statement |
| `conditional` | bool, false | conditional changes offered | constant; true ⇒ `nonrepeatable` |
| `limits` | `Limits`, creator's | §4.2 `describe.limits` | constant; every value > 0 |
| `attach_excluded` | list[str], `["**/.entelia"]` | paths no attachment gives | constant; ≤ 16 × 256 B |
| `manage` | Endpoint \| null, creator's | the management end | never in `scopes`; cleared when its channel closes in stage `open` |
| `sweep_ms` [change 1] | int \| null, 3,600,000 | the sweep setting (README §8b); `null`: off | constant; > 0 when set |
| `stage` | `open \| closing \| handing`, `open` | how far ending has gone | only advances |
| `closer` | Job \| null | the accepted `close` | set iff `stage ≠ open` |
| `scopes` | list[`Scope {end, prefix, mode}`], creator's | who may use which files | each `end` once; `prefix` normalized; entry only while its channel is open; a narrowed entry within its parent's when made |
| `swept_at` | int (s), 0 | when the last sweep ran | only grows |
| `staged` | bool, false | an upload may be staged | set in a `write_part`'s commit; cleared by a sweep that left none |
| `step` [change 8] | `SERVE \| RECOVER \| ADOPT \| UPLOAD \| ISSUE \| SWEEP \| CLOSING \| HANDING \| ENDED` | the control state (its own, no longer the library's) | `CLOSING` only in stage `closing`, `HANDING` only in `handing`; `ENDED` never left |

**Derived, not stored:** the sweep is *due* when `sweep_ms` is set, stage `open`, `staged`, and the Worker clock ≥
`swept_at · 1000 + sweep_ms`; while `staged` in stage `open`, that time is the sweep's due, for which `SWEEP` keeps a
Wait [change 2]. **Not in state:** file
contents, parts, versions (parts are staged in the storage). **Rest:** `work`, `answers` empty, no `INTENT`, nothing
to give back. Checked by `Workspace.check` [now; change 1 for the new fields].

## 5. State functions

Every state function begins with the library's `upkeep` ([`tool.md`](tool.md) §II.2.1) and, where it serves calls,
with guard (a): an `INTENT` left by a lost activation → `RECOVER`, then `keep_what_came`.

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery if the Worker dies | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [now; change 3, 4, 8] | serve each accepted call of its kind once: file reads, searches, simple changes (`write`, `delete`, `mkdir`, `move`, `edit`), `narrow`, `derive`, `describe`, `holders`, `close`, settlement | a call of its kind in `work`, or an owed answer | the storage op of each call (table below); the effect ledger | per call, by class ([`tool.md`](tool.md)): local or `idempotent` **C2** (entry `DONE` + reply; after `Unknown` **C2a** entry, **C2b** `uncertain`); `nonrepeatable` **C3** intent with `call_id`, then reservation, one invoke, **C4** `DONE`/`UNCERTAIN` + reply; a repeat **C2** the recorded answer | `RECOVER`; then what `Workspace.select` names (d); else rest, no hint | before C2/C3: the call is read again and served anew; `idempotent` between invoke and C2: invoked again (correct only under the one-writer statement); `nonrepeatable` after C3: `RECOVER` answers `uncertain`, never invoked again; after C2/C4: the recorded answer | `Workspace.serving` [change 8], `Workspace.next_call` [change 3], `Workspace.serve_call`, `Workspace.invoke`, `operate`, `Workspace.local`, `Workspace.act_local`, `Workspace.select` [change 2, 3, 4, 8] |
| `RECOVER` [change 8] | answer `uncertain` once for each intent a lost activation left (an accepted `close` excepted: `Workspace.lost_intents`) | an `INTENT` at `SERVE`'s start | the ledger | one per intent, with its reply; the last holds `enter(SERVE)` | `SERVE` | as [`tool.md`](tool.md) §II.8 | `Workspace.recovering` → `lost_intents`, `recover` |
| `ADOPT` [change 8] | adopt the operator's resolutions for orphans; keep the adoption Wait | `Workspace.select`: `adopt_due`, or `wait_plan` for the adoption due asks for a change | the ledger (read); a Wait spawned or given back | one, with `enter(SERVE)` | `SERVE` | as [`tool.md`](tool.md) §II.8 | `Workspace.adopting` → `orphans`, `adopt_due`, `adopt_found`, `timing.wait_plan` |
| `UPLOAD` [change 3] | serve the multi-part upload calls: `write_part`, `write_end`, `write_status`, `write_cancel`, and the management `uploads`, `cancel_upload` | an upload call in `work` | staging storage: `tree`; a part: `create` of one immutable part; the end: read parts, `place`, write the `ended` answer, remove the parts; cancel: `remove` | per call as `SERVE`; a `write_part` commit also sets `staged` | `SERVE` | as `SERVE`; a part is immutable and a repeated `write_end` finds the `ended` answer; between `place` and `ended` a repeat publishes the same bytes again | `Workspace.uploading` [change 3], `parts.operate`, `Workspace.uploads`, `Workspace.serve_call` |
| `ISSUE` [change 4] | issue attachments | an `attach` call in `work` | none; a credential reference is sealed from the Worker's own key (`NotHere` if this Worker lacks it: nothing committed) | **C3** intent (no ledger row), **C4** `DONE` + reply (`nonrepeatable`), or **C2** (`idempotent`) | `SERVE` | after C3: `RECOVER` issues again (local); the reference first made was never committed | `Workspace.issuing` [change 4], `attachment.issue`, `attachment.minted` |
| `SWEEP` [now; change 2] | the abandoned-upload sweep, and the Wait for its next due | `Workspace.select`: the sweep due (§4), or `wait_plan` for the sweep's due asks for a change | when due: storage `tree`, `remove` of each upload untouched for `upload_ttl_s`; a Wait (named `sweep`) spawned or given back | **C5s**: `swept_at`, `staged`, the Waits and `last_spawn_ms`, `ctx.enter(SERVE)`; a failed `tree`/`remove` stops the sweep, `swept_at` committed all the same | `SERVE` | before C5s: swept again (removing again finds nothing), the Wait planned again | `Workspace.sweeping` [change 2], `parts.sweep`, `parts.staged`, `timing.wait_plan` |
| `CLOSING` [now] | answer `close`, handing unsettled entries over | stage `closing`, nothing left in `work`/`answers`, no lost intent (else `SERVE`) | the ledger `unsettled` (read) | **C6** resolvers + `close` reply + `ctx.enter(ENDED)`, or `stage = handing` + `ctx.enter(HANDING)` with `more` | `SERVE`, `HANDING`, `ENDED` | before C6: run again (the resolvers are duplicated again; the first duplicates were never committed) | `Workspace.closing`, `Workspace.answer_closer` |
| `HANDING` [now; change 5] | keep the rest until handed over or settled | stage `handing` | none | **C9** `ctx.enter(ENDED)` once no entry is unhanded | `SERVE` (work or `Workspace.select`), `ENDED`; else rest, no hint | before C9: checked again | `Workspace.handing` |
| `ENDED` [now] | answer what is owed, give every end back, terminate | step `ENDED` | none | **C8** replies and give-backs; `terminate` in the first commit of a later activation with no end left | — | before C8: repeated from committed state | `Workspace.ended` |

**SERVE (d), in order** [change 2, 3, 4, 8] (`Workspace.select`, a pure lookup, replacing `after_serving`): an upload
call → `UPLOAD`; an `attach` → `ISSUE`; `SWEEP` under its entry condition (stage `open` only); stage `closing` →
`CLOSING`; `handing` → `HANDING`; `ADOPT` under its entry condition. Nothing rests with a hint: a pending sweep and an
orphan's lookup are woken by a Wait's `woke`; an unusable ledger ends the activation with `NotHere`.

**Per operation** (the work of `SERVE` and `UPLOAD`, after the handler's checks):

| Operation | Guard (else the refusal) | Backend call | Postcondition |
|---|---|---|---|
| `stat`, `read`, `list` | in scope | `stat`, `read_version`, `list` | the answer from one storage observation |
| `glob`, `search` | pattern valid; `search` offered | a bounded walk (`files.glob`, `files.search`) | `next` exactly when a limit stopped it |
| plain `write`, `delete`; `mkdir` | `rw` | `write`/`create`/`delete`/`mkdir` | durable on `ok` |
| conditional change | `conditional` and the backend's `replace_if` | `replace_if`/`delete_if`/`move_if` with `call_id` as `tag` | `ok` ⇔ `Done`; `version_conflict` ⇔ `Conflict`; else `uncertain` |
| `edit` | as above | read at `expected_version`; compute; `replace_if(expected_version, new, call_id)` | the original with exactly those replacements |
| `move` [change 6] | `move == "atomic"`; both paths in scope | `move_if(src, dst, expected_version, to_version, call_id)` | `ok` ⇔ `Done`; `Exists` → `exists`; `Conflict` → `version_conflict`; `Rejected(not_found)` → `not_found` |
| parts | `place` offered, else `unsupported`; `rw` (not `write_status`) | `parts.operate` | a part durable on `ok`; the end whole or nothing |
| `uploads`, `cancel_upload` | management | `tree`; `remove` of that upload | no caller's file touched |
| `narrow`, `derive`, `holders`, `describe`, `close` | as §3 | none | `close`: `closer` set, `stage = closing` (C2) |
| settlement | [`tool.md`](tool.md) | the effect ledger; `reconcile` also `tag_of` | [`tool.md`](tool.md) |

**`reconcile`** (`Workspace.reconcile` [now]): `happened` if `tag_of` the current file is the call's `call_id` (a
conditional change on a backend with `proof`); else `unknown`. A read closes `no_effect`.

## 6. Ends

- **Obtained:** scoped ends and `manage` from the creator; the parent end of each Wait `SWEEP` or `ADOPT` spawns.
- **Made and lent:** a scoped end per `narrow`/`derive` (`ctx.duplicate(via)`, in the reply's commit); a resolver end
  per `resolver`, per `close` answer, per hand-over `resolver` (`Workspace.local`, `ToolService.make_resolver`,
  `Workspace.answer_closer`, `Workspace.hand_over`).
- **Narrowed:** a `narrow` end's prefix is within, and mode no wider than, its parent's when made.
- **Given back:** a settled resolver end (upkeep); a returned channel closed, removing its scope and settled entries
  (`Workspace.closed`); a Wait's end, to cancel it (`SWEEP` or `ADOPT` when no due needs it; `ENDED`); in `ENDED`,
every end.
- **Never passed on:** `manage`; the Workspace transfers no end it was given.

## 7. Lifecycle and ending; timed behaviour; late answers

- **Lifecycle:** created in `SERVE`, stage `open`; `close` → `closing` → (`handing`) → `ENDED` → terminate (§5).
- **Timed behaviour (README §8b, Pattern B):** two duties, each kept by its own state. The sweep: while an upload may
  be staged in stage `open`, `SWEEP` keeps a Wait for `swept_at · 1000 + sweep_ms`; its `woke` wakes the Workspace,
  and `SWEEP` sweeps only if due by the Worker clock (a wake is never proof: an early or stale wake sweeps nothing). A
  sweep that leaves nothing staged has no due left, and `SWEEP` gives its Wait back. At `close` the sweep has no due;
  `ENDED` gives back every tracked Wait. Adoption (`adopt_ms`): `ADOPT`, as [`tool.md`](tool.md) §II.10.
- **Late answers (README §8c):** the Workspace sets no deadline on any call it serves: each runs to its storage
  answer. It makes no calls of its own; a `woke` that arrives after `close` is digested and sweeps nothing.

## 8. Replaceability

An independent Workspace must honour Part I only: scoped ends and fail-closed duplicates; the operations, answers
and refusals of §4–§5; the effect class and its repeat safety; conditional-change meaning and the absence of silent
overwrites except plain changes (§7); atomic whole-file replace and per-file visibility; parts staged in the storage
so another Worker continues them; the attachment contract as issuer; `close` with one answer and the hand-over.
It need not share SEL's state, states, staging layout, backend interface or way of waiting. The conformance suite (Part I alone, messages through the Engine) and an independent
in-memory Workspace swapped under `examples/compositions/analyst.py` show it (plan Phase 3).

## 9. Changes from `d0172a4`

1. **The sweep setting** (format 7). `WorkspaceState` (+`sweep_ms`), `Workspace.INIT`, `Workspace.check`,
   `Workspace.described_here` (`timed.sweep_ms`); `SWEEP_S` becomes the committed `sweep_ms`. Tests:
   `test_describe_repeats_the_sweep_setting`; `test_a_null_sweep_never_sweeps`; `state_versions.json` and
   `formats.md` entries.
2. **The sweep woken by a Wait `SWEEP` keeps, no tick (Pattern B).** `Workspace.dues` and the `RetryLater` rest
   (`ToolService.rest_timed`) removed; `Workspace.sweeping` sweeps when due and plans its `sweep` Wait
   (`timing.wait_plan`); `Workspace.select` selects `SWEEP` by its entry condition; H16 is the library's
   ([`tool.md`](tool.md) change 3); `Workspace.ended` gives back every tracked Wait. Tests: `test_a_pending_sweep_wakes_by_itself_and_new_input_waits_a_tick_at_most`
   replaced by `test_a_staged_upload_is_swept_on_a_waits_woke_with_no_other_traffic`;
   `test_an_early_or_stale_woke_sweeps_nothing`; `test_close_drops_the_sweep_and_gives_back_its_wait`;
   `SWEEP` killed before C5s sweeps again harmlessly.
3. **Multi-part uploads in their own state `UPLOAD`.** `Workspace.uploading` (new, `@state(UPLOAD)`), using the
   shared per-call path; `Workspace.next_call` (new override) gives `SERVE` only its own kinds; the staged mark moves
   from `Workspace.serve_call` to the part's commit in `UPLOAD`. Tests: `test_upload_calls_are_served_by_upload_alone`;
   `test_a_worker_lost_after_every_commit_of_uploading`; `test_file_parts.py` passes unchanged.
4. **Attachment issuing in its own state `ISSUE`.** `Workspace.issuing` (new, `@state(ISSUE)`); `attach` leaves
   `Workspace.local`. Tests: `test_attach_is_issued_by_issue_alone_and_is_local` (extends
   `test_attach_is_local_and_gives_exactly_the_asked_scope`); a Worker without the minting key commits nothing.
5. **`HANDING` rests with no hint.** `Workspace.handing` drops `rest_timed`; the orphan lookup is `ADOPT`'s duty,
   woken by the Wait `ADOPT` keeps. Test: `test_handing_rests_without_a_hint_and_adopts_on_a_waits_woke`.
6. **`move` never replaces silently [v0.1].** `requests.fault`, `requests.SCHEMAS` (`to_version` replaces
   `replace`), `operate`, `LocalStorage.move_if` (a version condition on `dst`). Tests:
   `test_move_onto_an_existing_target_without_to_version_is_exists`,
   `test_move_onto_a_changed_target_is_a_version_conflict_never_an_overwrite`.
7. **Parts refusals named with typed details [v0.1].** `parts.operate`, `parts.part`, `parts.end` return
   `refuse(name, **detail)`; `not_supported` becomes `unsupported`. Test:
   `test_parts_refusals_are_names_with_typed_details` in `tests/test_file_parts.py`.

8. **Its own states on the library** ([`tool.md`](tool.md) §II.12 items 1–3). New `Workspace.serving` (`SERVE`),
   `Workspace.recovering` (`RECOVER`), `Workspace.adopting` (`ADOPT`), `Workspace.select` (replaces `after_serving`),
   its own `step`. Tests: `test_workspace_states_are_its_own`; `test_a_worker_lost_after_every_commit_of_each_state`.

Kept as stated, not changed: plain `delete` on S3 is a `stat` then a `delete_object` (`S3Storage.delete`): a file
replaced between the two is deleted, which is last-writer-wins as §7 says.
9. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
   `Kept.target`, `Kept.req_digest` in `WorkspaceState`'s `record`. Its calls name them where the library does
   (`Kept.named`), so an operator's recovery of a lost ledger rebuilds an open call's row as the call its `call_id`
   names. Format 8 → 9 (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the
   conformance layout). Tests: tool.md change 7's.
10. **`describe.sizes`; the proof read only by `reconcile` [v0.1]** ([`tool.md`](tool.md) §II.12 changes 9, 10; owner's
   decisions C3, C8). `Workspace.described_here` gets `sizes` from the library; `check_effect` no longer reads the
   file's tag (the library's `check` calls no `reconcile` hook). No state changes, so no format bump. Tests: tool.md
   changes 9 and 10.
