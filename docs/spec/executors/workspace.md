# Workspace (`std.workspace`)

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)). **[now]** is `entelia-sel` `2534320` (its file and line references are in Part II §9); **[new]** is proposed. How a
Sandbox or any other direct-access executor uses a Workspace is in [`attachment.md`](attachment.md); nothing here
names a Sandbox.

Paths in references (Part II): `ws/` is `packages/workspace/src/entelia_workspace/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose

- **What it does.** It gives scoped access to the files of one storage resource: read, list, stat, find, write,
  delete, and (where the backend can) conditional changes. It makes narrower ends of a scope. It issues
  attachments, so that an executor that must touch the storage directly stays within a scope
  ([`attachment.md`](attachment.md)).
- **What it does not do.**
  - It knows nothing of prompts, Skills, conversations or working directories. A working directory is the caller's
    own state and grants nothing; every path is absolute and checked against the end's scope.
  - It does no bulk edits, data processing, refactoring, Git or formatting. Those run in a Sandbox.
  - It does not know who holds an attachment, and it never presumes that a Sandbox exists.
  - It takes no snapshot of a tree. Lists, globs and searches are each a view at the moment they ran.
  - It offers no lock to callers and no undo. A plain `write` is last-writer-wins.
  - It does not delete files on its own, except the staged parts of abandoned uploads (§9).

## 2. Endpoint

- **A scoped end is obtained** from whoever created the Workspace (its initial scopes are set by the creator, never by
  a requester [now]; with a provider, the requester's handover end is the first scoped
  end); from a holder of a scoped end, by `narrow` or `derive` (§4) and then transfer; or by transfer of a scoped end,
  whose scope moves with it.
- **Lending** (README §6): `narrow` and `derive` lend the new end together with their `ok` [now]; the answer's `ep` names it. Only `narrow`, `derive` and `resolver` answers carry an end;
  `attach` carries none.
- **Passing on:** whoever holds a scoped end may transfer it; the receiver gets exactly that scope. To keep one's
  own access, `derive` first.
- **Duplicating:** a duplicate made by anyone but the Workspace (a Registry `lookup`, a provider grant) carries no
  scope (§3).
- **Giving back** (README §6): the holder transfers the end back over itself; the Workspace closes the channel and
  the scope ends [now]. Settled results of that end go with it; an
  unsettled one stays (README §5).
- **The management end [new]** is the creator's, named at creation; it is never lent, and `narrow`/`derive` never
  make it. [now: no management end.]

## 3. Authority

- **Scoped ends** `{prefix, mode}`, `mode` is `r` or `rw` [now], for using the files.
- **The management end [new]** for what affects every holder (§4, *Management*); it reads and writes no file. A
  duplicate or transfer of a scoped end never carries it.
- **Authority is the end the call came through** [now]. Nothing in the request grants anything.
  A path outside the end's `prefix` is refused `out_of_scope`; so is every hidden path (§9).
- **What a duplicate carries: nothing.** The Workspace did not make that end, so it has no scope, and every operation
  through it is `refused(no_scope)` [now; Formal "fail-closed"].
- **Narrower ends are made only by the Workspace** [now]: `narrow {prefix, mode?}` gives a new
  end with `prefix` within the caller's and `mode` no wider; `derive {}` gives a new end with exactly the caller's
  scope.
- **A resolver end** (README §5) may only `check_effect` and `record_resolution` for the calls it names.
- **There is no revocation.** A scope ends only when its channel is closed. Formal has no revocation of scopes.

## 4. Operations

### 4.1 Common types

| Type | Definition |
|---|---|
| `Path` | text, absolute, normalized (`/a/b`, no `..`, no NUL); `/` is the resource's root [now] |
| `Version` | opaque text; a different one means the file may have changed; compared only for equality [now] |
| `Mode` | `"r"` or `"rw"` |
| `Cursor` | opaque text given as `next` by a cut list, passed back as `cursor`; valid only with the same request fields (README §7) [new] |
| `Edit` | `{old: str, new: str}` [new] |

### 4.2 Requests and answers

| Operation | Request | `ok` answer |
|---|---|---|
| `describe` [new] | `{}` | `{scope: {prefix, mode}, effects, ops, abilities, limits, offer}` |
| `stat` | `{path}` | `{kind: "file" \| "dir", size?: int, version?}` [now] |
| `read` | `{path, encoding?: "base64", offset?: int, length?: int}`; [new] or `{path, line: int ≥ 1, lines: int ≥ 1}` | `{text \| data, version?, size?, next?}` [now]; by lines `{text, version, next_line: int \| null}` |
| `list` | `{path, limit?, cursor?}` | `{names: [str], next?}` |
| `glob` [new] | `{pattern: str, path?, limit?, cursor?}` | `{paths: [Path], next?}` |
| `search` [new] | `{query: str, path?, glob?: str, regex?: bool, case?: bool, limit?, cursor?}` | `{matches: [{path, line: int, text: str}], next?, skipped: [{path, why}]}` |
| `write` | `{path, text \| (data, encoding: "base64"), exclusive?: bool, expected_version?: Version \| null}` | `{version?}` |
| `delete` | `{path, expected_version?}` | `{deleted: bool}` [now] |
| `mkdir` [new, optional] | `{path}` | `{created: bool}` |
| `move` [new, optional] | `{from, to, expected_version?, replace?: bool}` | `{version?}` |
| `edit` [new, optional] | `{path, expected_version: Version, edits: [Edit]}` | `{version: Version}` |
| `narrow` | `{prefix, mode?}` | `{ep}` [now] |
| `derive` | `{}` | `{ep}` |
| `attach` | `{prefix?, mode, connection: "copy" \| "direct", kinds: [str]}` [new] | `{attachment}`, defined in [`attachment.md`](attachment.md) §4.1 [now: no arguments; `{driver, resource, prefix, mode}`] |
| `write_part`, `write_end`, `write_status`, `write_cancel` | [now, `docs/spec/programs.md` §10.1], unchanged | as there |
| `check_effect`, `record_resolution`, `resolver` | [now, [`tool.md`](tool.md) §4.2] | as there |
| `reconcile`, `unsettled` [new] | [`tool.md`](tool.md) §4.2 | as there |
| `holders` [new, management] | `{limit?, cursor?}` | `{scopes: [{prefix, mode, count}], next?}` (no ends shown) |
| `uploads` [new, management] | `{limit?, cursor?}` | `{uploads: [{id, prefix: Path \| null, bytes, age_s}], next?}` |
| `cancel_upload` [new, management] | `{id}` | `{cancelled: bool}` |
| `close` [new, management] | `{}` | `{unknown, resolvers, more?}` (README §5 shape) |
| `unsettled`, `resolver` [new, management, only after a `close` answered with `more`] | as [`tool.md`](tool.md) §4.2 | as there, over the rest of every end's unsettled calls (§8) |

**Notes per operation:**

- `describe`: `effects` as [`tool.md`](tool.md) §4.3: the class, the repeat-safe operations (§6.2), reads as
  `effect_free`, the operations for which superseding is safe (§6.4), and `fences` (§6.3). `ops`: `{<op>: {revision:
  str}}` for every operation offered (README §6). `offer`: `{tools: [ToolEntry]}` (`agent.md` I.4.5, "Standard
  bindings"), one entry per file operation this end may use (`read`, `list`, `glob`, `search`, `write`, `edit`,
  `delete`, as offered): its `operation`, `input_schema`, `answer: "result"`, `paths` (its path fields), `files:
  "changes"` for a change, and `revision`. Data only. `abilities`: `versions`, `versions_return` (an old version can
  come back, or the same version text can be given to other content), `conditional` (`expected_version`, `edit`),
  `proof` (§6.3), `mkdir`, `move: "atomic" | "none"`, `parts: {part_bytes, max_bytes} | null`, `search`,
  `attachment: {kinds: [str], connections: ["copy" | "direct"]}`. `limits`: `read_bytes`, `list_page`, `glob_limit`,
  `search_limit`, `search_bytes`, fixed at creation, so every Worker answers one request alike [new; F1].
- `read`: the whole file, or the byte range `offset`, `length`; `next` is where the next part starts. Text cut between
  characters starts the next part at that character [now]. By lines, `next_line` is null at the end of
  the file. Lines and bytes are not mixed in one request. Bytes, size and version come from one open file or one
  storage answer [now].
- `list`: at most `limit` (default and maximum `list_page`) names in name order, `next` iff more follow [new; now
  `{names}` or `too_large`]. Hidden paths are never named [now].
- `glob`: `pattern` is relative to `path` (default: the scope's prefix), with `*`, `**`, `?` and `[...]`; it never
  leaves the scope; results in path order.
- `search`: text files below `path`; `next` when `limit` matches or `search_bytes` were read; `skipped` names files not
  searched (`too_large`, `not_text`) in this page; the next page goes on after both. Only where `abilities.search`.
- `write`: replaces the whole file atomically; parent directories are made [now]. `exclusive: true`
  creates only where nothing is; the same content again is `ok` [now]. `expected_version` [new]: write
  only if the file is at that version; `null` means "only if absent" (a conditional change, §6.3). The answer carries
  the new `version` where the backend gives it [new].
- `delete`: a file, never a directory; `deleted: false` when nothing was there. `expected_version` as for `write`.
- `mkdir`: only where `abilities.mkdir` (not on S3).
- `move`: only where `abilities.move == "atomic"` (a rename on one filesystem). **No non-atomic `move` in the first
  version** (decided 27 December); a caller writes the new file and deletes the old as two calls.
- `edit`: every `old` must match the file **as it was at `expected_version`** exactly once, with no two matches
  overlapping; the replacements are applied together to that original. No fuzzy matching, no whitespace folding.
- `narrow`, `derive`: no storage call. `attach`: no storage call; `prefix` defaults to the end's.
- `close`: the normal ending (§8). One answer only; with `more: true` the rest is taken through the management end's
  `unsettled` and `resolver` before the Workspace ends.
- `uploads` [new] (decision F of 28 December): `prefix` is the scope the upload was staged under, or `null` when no
  scope the Workspace still holds stages there (its holders gave their ends back; staging directories are named by a
  digest of the prefix, which cannot be turned back into it). `id` is an **identifier for management, never
  authority**: it names a staged upload to `cancel_upload` through the management end and grants nothing anywhere
  else; no operation of a scoped end takes an `id`, and knowing one reaches no file.

### 4.3 Abilities by backend

| | `filesystem` [now] | `s3` [now] | a Worker's own driver |
|---|---|---|---|
| `versions` | yes | yes (ETag) | as declared |
| `versions_return` | yes: inode, times and size can recur | yes: the same bytes give the same ETag | as declared |
| fences | none (§6.3) | none (§6.3) | only those declared and tested |
| ranged reads | yes | yes | optional [now] |
| `conditional`, `proof` | [new] yes; `proof` only where the filesystem has extended attributes | [new] yes | as declared |
| conditional delete | [new] yes | [new] only where the store honours `If-Match` on DELETE; else `unsupported` | as declared |
| conditional changes cover | [new] Workspace Workers and `copy` attachment holders; not outside programs or `direct` commands | [new] every writer that uses conditions | as declared |
| `mkdir` | [new] yes | no | as declared |
| `move` | [new] `atomic` within one filesystem | `none` | as declared |
| `parts` | yes | yes (one PUT, at most 5 GiB) [now] | only with `place` [now] |
| links | never followed; a link on the way is `out_of_scope` [now] | none | must refuse a physical target outside the scope [now] |
| `search` | [new] yes | [new] only where the deployment's store offers one (declared) | optional |

## 5. Results

`ok` is the operation's answer of §4.2. **Common refusals** (any operation, nothing done): `unknown_op`, `too_large`
(request or its answer has no room) [now], `released`, `conflict` (same key, other request)
[now], `no_scope`, `not_permitted` (the end's role lacks the operation) [new],
`bad_request {field}` [now without the field], `ending` (after `close`) [new]. `unsettled` and `resolver` through the
management end before a `close` answer with `more`: `not_permitted` [new].

| Operation | Its own refusals (nothing changed) |
|---|---|
| `stat` | `out_of_scope`, `not_found`, `unavailable` |
| `read` | `out_of_scope`, `not_found`, `too_large` (with the size: read in parts) [now], `unavailable`; [new] `not_text` where today a non-UTF-8 file answers `not_found` [now] |
| `list`, `glob`, `search` | `out_of_scope`, `unavailable`; `glob`, `search`: `bad_request` (pattern); `search`: `unsupported` |
| `write`, `delete` | `read_only`, `out_of_scope`, `exists` (exclusive write, other content), [new] `version_conflict {version}` (the current version, or null if absent), `unsupported`, `unavailable` (only when nothing was sent or the storage said it did nothing) |
| `mkdir` | `read_only`, `out_of_scope`, `not_a_directory` (a file is in the way), `unsupported` |
| `move` | `read_only`, `out_of_scope` (either path), `not_found`, `exists` (without `replace`), `version_conflict {version}`, `unsupported` |
| `edit` | `no_match {index}`, `ambiguous {index, count}`, `overlap {a, b}`, `version_conflict {version}`, `not_found`, `not_text`, `too_large`, `read_only`, `out_of_scope`, `unsupported` |
| `narrow` | `beyond_scope` (prefix outside the caller's, or `rw` from an `r` end) |
| `attach` | [`attachment.md`](attachment.md) §5 |
| parts | `wrong_order`, `missing_part`, `beyond_size`, `part_conflict` [new; now `conflict`], `wrong_sha256`, `exists`, `ended`, `too_large`, `too_many_uploads`, `quota`, `not_a_file`, `not_supported` [now] |

**`uncertain {call_id}`** [new]: a change was sent and the storage gave no usable answer; or, only in a
`nonrepeatable` Workspace, any operation, reads included, was cut off by a lost Worker. Never for `narrow`, `derive`,
`attach`, `holders`, `close` or the settlement operations. The management operations that touch the storage,
`uploads` (a read) and `cancel_upload` (a change of staged parts only), follow the executor's class like every other
storage operation (README §4).

| Answer | Meaning | What to do |
|---|---|---|
| `ok` | done, this is the result | go on |
| `refused(no_scope)` | this end carries no scope | ask the holder of a scope for `narrow` or `derive` |
| `refused(out_of_scope …)` | the path is outside the end's prefix; the prefix is named | correct the path |
| `refused(read_only)` | an `r` end | ask for an `rw` end, or do not write |
| `refused(not_found \| exists \| not_a_directory \| not_text \| too_large)` | as named | correct the request; read in parts for `too_large` |
| `refused(version_conflict {version})` | a conditional change found another version | read again, rebuild the change, send it under a new key |
| `refused(no_match \| ambiguous \| overlap)` | an `edit` that cannot apply | read again, make each `old` unique |
| `refused(unavailable)` | nothing was sent, or the storage said it did nothing | send again later; a new key is fine |
| `refused(unsupported)` | this Workspace or backend does not offer it | see `describe` |
| `uncertain {call_id}` on a change | it may or may not have landed | keep the `call_id`; ask `check_effect` (a conditional change answers `happened` where the file carries the proof; looking at the file decides nothing by itself, §6.3); send again under a new key only where the operation is repeat-safe for you (§6.2). A later `ok` does **not** settle the first call (README §5); it stays, listed by `unsettled`, until closed as §6.3–6.4 say |
| `uncertain` on a read | cut off by a lost Worker (`nonrepeatable` only) | read again under a new key; the first entry closes with basis `no_effect` |

## 6. Effects

### 6.1 Effect class

**Decided 27 December: by the backend's real guarantees.** One class for the whole executor (Formal
`Tool.effectClass`), fixed at creation, named in `describe.effects` with the per-operation repeat safety of §6.2; that
list never changes the class. The creator chooses the class that the backend's **verified** statements
and the sharing of paths allow, and nothing weaker:

- `idempotent` [now]: only for a Workspace whose creator states that no two writers share a path
  (one writer, or exclusive writes only), because a Worker's re-run of a plain write can overwrite another writer's
  later change. It offers no conditional change (`unsupported`).
- `deduplicated`: only on a backend whose own tests show that it honours the call's `call_id` as a key for plain
  changes. Neither the `filesystem` nor the `s3` backend states this; neither may be `deduplicated`.
- `nonrepeatable` [new]: every other case, and required where paths are shared or conditional changes are offered.
  Every operation, reads included, runs at most once; a read cut off by a lost Worker is `uncertain` (Formal: the
  cost is commits, not a guarantee).

A creator may always choose a more demanding class than the backend needs.

### 6.2 Outside effects and repeat safety

"Repeat" is the operation's `repeat_safe` (README §5): whether the same request sent again under a **new** key can do
no harm even if the first call lands late. The first call's entry stays until settled.

| Operation | Changes storage | `repeat_safe` | `uncertain` possible |
|---|---|---|---|
| `describe`, `stat`, `read`, `list`, `glob`, `search`, `write_status`, `uploads` | no | yes | only in a `nonrepeatable` Workspace, after a lost Worker |
| `write`, `delete` (plain) | yes | only with no other writer of the path (a late first write or delete would undo that writer's change) | [new] yes |
| exclusive `write`, `mkdir`, `write_part`, `write_end`, `write_cancel` | yes | yes (an exclusive write never replaces a file; a part or an upload's end answers from what is staged) | [new] yes |
| `cancel_upload` | staged parts only, never a caller's file | yes (removing again finds nothing) | [new] yes |
| `write`/`delete`/`move` with `expected_version`, `edit` | yes | yes only where versions never recur (not `filesystem`, not `s3`); a `version_conflict` on the repeat says nothing about the first call | yes |
| `narrow`, `derive`, `attach`, `holders`, `close`, settlement | no (the Workspace's own state and the effect ledger) | yes | no |

### 6.3 Conditional changes [new]

**What they are.** `write` or `delete` with `expected_version`, `move` with it, and `edit`. They are conditional,
**not idempotent**: sent again after the first one landed, the version no longer matches and the answer would be
`version_conflict`, although the change happened.

**What their answers mean:**

- `ok {version}`: this request made the change; `version` is the file's new version.
- `refused(...)`: nothing was written. Checks that need no change (bad request, `no_match`, `ambiguous`, `overlap`, a
  version already seen to differ) are made before anything is sent. `refused(version_conflict {version})` after the
  change was sent comes **only when the storage itself said that it did not write**.
- `uncertain {call_id}`: anything else once the change may have been sent. **The Workspace never applies the change
  again by itself**, also not after a Worker is lost.

**Exact meaning of `ok`.** At one moment the file was at `expected_version` (absent, for `null`) and this request
replaced it, with nothing written in between by any **covered** writer (§4.3). It promises nothing against an
uncovered one: outside programs on a filesystem (the lock is advisory), an unconditional S3 PUT, the commands of a
`direct` attachment. Where `versions_return`, an old version can match `expected_version` again, so `ok` can follow a
change by another writer that brought the version text back.

**Proof.** The file's content cannot prove that our change landed: someone else may have written the same text, or
replaced ours since. So `check_effect` answers `happened` (basis `reconciled`) only where `abilities.proof` and the
current file carries the request's `call_id`; `not_happened` (basis `reconciled`) only when the change was never
sent; otherwise the outcome stays `uncertain` until a resolver holder decides (README §5).

**Fences (README §5)**, only by a guarantee the backend states and its tests show:

- `version`: the file is at another version **and** the backend's versions never recur.
- `deadline`: the backend declares `effect_deadline_ms` and refuses a change started earlier than that once passed.

On `filesystem` (version from inode, times and size, each of which can recur; no outside party refuses a late local
write) and on `s3` (an ETag can recur; no deadline for an in-flight PUT) **nothing is fenced**: no lost change there is
`fenced`, `inspected` or `superseded`; it closes only by the proof (`happened`), by the ledger (`not_happened`, never
sent) or by a resolver holder's decision on evidence about that call, and until then stays and counts against the
bound.

### 6.4 Superseding and inspection (decided 27 December)

A later call closes a lost one as `superseded {by}` only under all the conditions of README §5, where "the same
resource and scope" means the same path within the same scope. Superseding is safe only for: a plain or exclusive
`write` whose later call is the same request answered `ok`; a `delete` whose later call is the same request answered
`ok`; and `mkdir`. **Never** for a conditional `write`/`delete`, `move` or `edit`. On the standard backends nothing is
fenced, so nothing is superseded there. Inspection closes nothing on the standard backends (no fence); elsewhere the
proof tag is the only such evidence.

### 6.5 Settling

`check_effect`, `record_resolution`, `resolver` [now], `reconcile`, `unsettled` [new] as [`tool.md`](tool.md) §4.2.
Reads are `effect_free`: a recovered read is closed with basis `no_effect`. **Before any conditional change is
offered,** each backend's statements are verified by its own tests.

## 7. Concurrency

- **Parallel requests** from any number of ends are accepted; each is answered once, matched by end and key, in any
  order.
- **Repeat:** the same key and request gets the recorded answer; the same key with another request is
  `refused(conflict)`.
- **Atomic whole-file replace:** a reader sees the old file or the new one, never a mix [now].
- **Per file, not across files:** an acknowledged change is seen by every later operation on that file, through any
  end or attachment (Formal's minimum `H_W`). No order across files or across callers is promised.
- **Plain `write` is last-writer-wins** [now, `docs/spec/programs.md` §10.0], also against attachment holders. A
  write repeated after a failed commit, or after a restore, can overwrite a later write by another holder. Files a
  program's state depends on are written once with `exclusive: true` under a name made from their content.
- **Conditional changes** are atomic against every covered writer (§6.3); two conditional changes of one file both
  expecting the same version: at most one is `ok`, the other `version_conflict`.
- **Pages are not snapshots:** a name added or removed between pages may be missed or shown once more.

## 8. Lifecycle

- **Creation:** the creator gives `resource`, `driver`, the initial scopes, the effect class, `conditional`, the
  management end and `limits`; none changes afterwards.
- **Use:** the Workspace holds no Worker while idle and may live as long as the system.
- **Ending** [now: never ends]. [new] `close {}` through the management end: new calls are refused `ending`, except
  that until the hand-over is complete (below) a repeat of a recorded key still gets its recorded answer and the
  settlement operations (`check_effect`, `record_resolution`, `resolver`, `reconcile`, `unsettled`) through scoped
  and resolver ends are still served; calls already accepted are answered. The resolvers of unsettled entries are transferred to the management end's holder
  in the `close` answer (README §5, item 5). Files are untouched.
- **Many unsettled entries** [new] (decision B2 of 28 December). `close` has **one** answer. If the unsettled entries
  do not all fit in it (at most 64 `unknown` entries and the answer's room), the answer carries the oldest that fit,
  with their resolvers, and `more: true`; the rest stays with the Workspace, which **does not end until the rest is
  handed over**. The management end's holder takes it with the existing operations: `unsettled {limit?, cursor?}`
  lists the remaining calls of every end not yet handed over, oldest first, and `resolver {calls, rights}` (at most
  64 `calls` from that listing, of any ends) transfers one resolver for them to the holder. Meanwhile the original
  callers may still settle their own entries through their scoped and resolver ends; a call settled either way leaves
  the rest. When every unsettled entry has been settled or handed over to the management end's holder, the Workspace
  ends as below. If the management end's channel closes before that, the rest can no longer be handed over: the
  Workspace stays, holding no Worker, the entries still listed and settleable by their callers or the operator
  (`tool.md` §3), and ends only when none is left unhanded. No multi-answer `close`.
- **After the hand-over:** every call is refused `ending`, a repeat still gets its recorded answer; every end is given
  back and the executor terminates.
- **Ending words** (README §6): only `close`; no `stop`, `Stop` or `dispose`. A `Stop` or other notice sent to a
  Workspace is ignored.
- **A restore leaves the storage ahead:** restoring the Engine takes back commits, not files [now, programs.md §10.0].

## 9. Limits

- **Answer size:** one answer holds at most the content bound (about 1 MB) [now].
- **Cut lists** [new]: `list`, `glob` and `search` page as README §7; a cursor is stable only in that the next page
  starts after the last name shown.
- **Parts:** 256 MiB per file, twice that staged per scope, 16 uploads under way, 32 answers kept [now]; an upload with no new part for 24 h is abandoned and removed at the Workspace's next
  activation after that [new; now by a background thread].
- **Waiting calls:** at most 32 accepted and unanswered at once; past that, or past the state bound, a request is left
  unread until there is room, never lost [now]. At 64 unsettled effects of one end, new
  effects through that end are refused `unresolved_effects` [now].
- **Hidden paths:** the resource's identity entry `/.entelia-resource` and the staging place `/.entelia/uploads`
  are no caller's path, whatever the scope [now].
- **Lifetime and clean-up:** files stay until someone deletes them; a scope goes when its channel is closed; a
  recorded answer when its key is released or its end given back; staged parts untouched for 24 h are removed (as
  above). An
  unsettled entry, an upload being written and a call in flight are never dropped.
- **Trust boundary (README §7):** the scope check is the Workspace Worker's own code (Formal `H_scope`): its storage
  configuration reaches the whole resource. The limit between scopes is a **trusted-Worker limit**, not isolation;
  the backend only refuses a physical target outside the prefix it is given [now], and the
  filesystem writers' lock is advisory [now] (allowed, C4 of 27 December, named apart from
  physical isolation). An attachment's credential reference [new] (decision D4 of 28 December) names no holder: the
  credential service checks its seal, resource, scope, expiry and that the redeeming Worker is in the deployment's
  trusted Worker set, within a trust zone the deployment states ([`attachment.md`](attachment.md) §4.2); it is never
  described as holder-only isolation.

## 10. Examples (no Agent)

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

---

# Part II: reference implementation

SEL's Workspace is a `ToolService` (`std/tool.py`) with its own state, operations and backend. The shared code gives
the keyed bookkeeping (`std/keyed.py`, `std/record.py`) and the settlement operations; the rows and steps below are
nonetheless this executor's own, including those the shared code carries out.

## 1. Contracts

**Provided:** Part I above; [`tool.md`](tool.md) §4.1 (call contract) and §4.2 (settlement); the issuer side of
[`attachment.md`](attachment.md).

**Required:** no other executor's operation: the Workspace calls nobody. Outside: its storage backend (§6) and
SEL's effect ledger (README §4) for every operation that is not local.

## 2. Message inventory

**Received**, by end (a *scoped* end is in `scopes`; *manage* is `manage`; a *resolver* end is in `resolvers`;
*other* is any other end, such as a duplicate):

| # | Message | Ends |
|---|---|---|
| R1 | `call {key, req}`, well formed, `req.op` a file, scope or settlement operation | any |
| R2 | `call` with `req.op` a management operation | any |
| R3 | `call` not of the call shape (no key, no `req.op`) | any |
| R4 | `call` with an unknown `op` | any |
| R5 | `call` whose request or answer has no room | any |
| R6 | `call` with a key below the end's released mark | any |
| R7 | `call` repeating a recorded key (same or other request) | any |
| R8 | `call` that cannot be taken now: state full, the same `(end, key)` already waiting, or an earlier key of the same end still unread | any |
| R9 | `call` after `close` was accepted | any |
| R9a | `call unsettled \| resolver` after a `close` answered with `more` [new, B2] | manage |
| R10 | `release {below}` | any |
| R11 | `release` malformed | any |
| R12 | `reply` (the Workspace asks nothing, so every reply is uncorrelated) | any |
| R13 | another protocol message: `withdraw`, `stop`, `env`, `member`, `leave`, `prompt`, `respond`, `resolved`, `not_admitted`, `offer`, `consent`, `moved` | any |
| R14 | bytes that are no protocol message | any |
| R15 | a returned end: the holder transferred its end back, so the Workspace holds both ends (a view change, not a message) | scoped, resolver |

**Sent:**

| # | Message | Through |
|---|---|---|
| S1 | `reply {key, req, out}` | the caller's end |
| S2 | a new scoped end (other side of a duplicate), with the `narrow`/`derive` reply | the caller's end |
| S3 | a new resolver end, with the `resolver` reply; at `close`, resolver ends with the `close` reply; [new] in stage `handing`, a hand-over resolver with the reply to `resolver` through manage | the caller's end; manage |
| S4 | a settled resolver end given back (transfer over itself) | that resolver end |
| S5 | close of a returned channel | — |
| S6 | at the end, every remaining end given back | itself |

The Workspace sends no call, no `release` and no notice.

## 3. State schema

`WorkspaceState` (format 5 [new]; 4 [now], `ws/__init__.py:28-32`) extends `ToolState`. "SF" is a state function, "H"
a handler (§4).

| Field | Type, initial | Fact it represents | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|
| `format` | int, 5 | the encoding | — | creation | constant | — |
| `resource` | str, creator's | the storage's identity, the same on every Worker | — | creation | non-empty | 256 B |
| `driver` | str, creator's | the backend: `filesystem`, `s3` or a Worker's own | — | creation | — | 64 B |
| `effect_class` [new] | `"idempotent" \| "nonrepeatable"`, creator's | the executor's Formal class | — | creation | `idempotent` only with the creator's one-writer statement | — |
| `conditional` [new] | bool, false | conditional changes are offered | — | creation | true ⇒ `nonrepeatable` | — |
| `limits` [new] | `Limits`, creator's | Part I §4.2 `describe.limits` | — | creation | never changes (F1) | — |
| `attach_excluded` [new] | list[str], `["**/.entelia"]` | paths no attachment gives | — | creation | contains the default; never shrinks | 16 × 256 B |
| `manage` [new] | Endpoint \| null, creator's | the management end | K6 (cleared when its channel closes) | creation / when closed | never in `scopes` | — |
| `step` [new] | `SERVE \| RECOVER \| ADOPT \| SWEEP \| CLOSING \| HANDING \| ENDED`, `SERVE` | the control state (§5) | `ctx.enter` in SF | — | `CLOSING` only with `stage = closing`, `HANDING` only with `stage = handing`; `ENDED` never left | — |
| `stage` [new] | `open \| closing \| handing`, `open` | how far ending has gone (`handing`: the `close` was answered with `more`, the rest not yet handed over; B2 of 28 December) | SF `SERVE` (`closing`, with the `close` call's C2), SF `CLOSING` (`handing`, at C6) | — | only advances | — |
| `closer` [new] | `Job \| null`, null | the accepted `close` call, answered at the end | SF `SERVE` (set), SF `CLOSING` (answered) | at `close` | set iff `stage ≠ open` | one job |
| `scopes` | list[`Scope {end, prefix, mode}`], creator's | who may use which files | SF `SERVE` (`narrow`, `derive` add); K6 (a closed channel removes) | creation, `narrow`/`derive` / channel closed | each `end` at most once [new: stated]; `prefix` a normalized `Path`; `mode ∈ {r, rw}`; an entry only while its channel is open; a narrowed entry within its parent's when made | state bound; ~100 B each |
| `work` | list[`Job {via, key, req}`], [] | calls accepted, not yet served | H R1 (append), SF (remove when served) | read / served | each `(via, key)` once; with `answers` ≤ 32 | 32 |
| `answers` | list[`Answer {job, out}`], [] | replies decided by handlers, owed | H R2–R6, R9 (append), SF (sent) | refusal / sent | every entry's `via` is kept (`needs`) | 32 |
| `record` | list[`Kept {job, st, out, call_id, made, given}`], [] | each served call: `INTENT` (begun, outcome open), `UNCERTAIN` (caller told `uncertain`), `DONE` (answer recorded) | SF (append; settle), H R10 (drop released `DONE`), SF (drop on channel close, on resolution) | served / `DONE` and released, or its channel closed | the answer sent is the answer recorded; `INTENT`/`UNCERTAIN` never dropped by a release or a close; ≤ 64 unsettled per end | state bound |
| `low` | dict[Endpoint, int], {} | keys the caller will not send again | H R10 | first release / channel closed | only grows per end | one int per end |
| `resolvers` | dict[Endpoint, `Resolver {of, by, calls, rights}`], {} | live resolver channels; `by = manage` marks one handed over to the management end's holder (at `close` or in `HANDING`) | SF (`resolver` adds; settled ones go back; `record_resolution` shrinks `calls`) | `resolver` / all calls settled, or channel closed | `calls` ⊆ unsettled `call_id`s of `of`; [new] a hand-over resolver made in `HANDING` has `of = manage` and `calls` ⊆ unsettled `call_id`s of any end, ≤ 64; an unsettled `call_id` is in at most one resolver with `by = manage` | 256 |
| `ledger_id`, `ledger_seq` | str "", int 0 | the effect ledger bound and its highest reservation | SF (first effect; each reservation) | first effect | `ledger_seq` only grows | — |
| `calls`, `links`, `next_key` | {}, {}, 0 | the Workspace's own calls | never | — | always empty / 0 | — |
| `swept_at` [new] | int, 0 | the Worker clock (s) when abandoned uploads were last swept | SF `SWEEP` | first sweep | only grows | — |
| `staged` [new] | bool, false | an upload may be staged: the sweep is a pending timed duty | SF `SERVE` (a `write_part`'s commit), SF `SWEEP` (C5s: whether any is left) | first `write_part` | — | — |
| `strays` | int, 0 | messages that name nothing it holds | H R3, R11–R14 | — | only grows | — |

**Not in state:** file contents, parts, versions (parts are staged in the storage [now, `ws/parts.py:13-16`]).
**Rest:** `work`, `answers` empty, no `INTENT`, nothing to close or give back. **Initial states:** the creator's fields;
every other field at its default [now, `std/keyed.py:111-115`].

## 4. Handlers

Every handler changes state only; replies, transfers and closes are done by a state function. The "Control state"
column names the `stage` (`open`, `closing`, `handing`) or `ENDED`; rows are taken in every `step`. "Role" is [new]: today
`no_scope`, `read_only`, `out_of_scope` and `bad_request` are decided in `invoke`, after a commit (§9, row 12).

| # | Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|---|
| H1 | Part I §4 | `call {key, req}` (R1) | scoped | the end's scope: `prefix`, `mode` | `open`; in `closing` and `handing` only the settlement operations | call shape; `op` in OPS; size; key ≥ `low`; typed request schema of the op [new]; path normalized, within `prefix`, not hidden [new]; `mode == rw` for a change (`write_status` is a read) [new]; for `move` both paths | `work += job`; or `answers += refused(bad_request {field} \| out_of_scope \| read_only)` | consume | `SERVE` |
| H2 | Part I §4, management | `call` (R2) | manage | the management role | `open` (not `unsettled`, `resolver`: H3 `not_permitted`) | as H1 | `work += job` | consume | `SERVE` |
| H2a | Part I §8 (B2 of 28 December) | `call unsettled \| resolver` (R9a) [new] | manage | the management role, over the rest | `handing` | as H1; `resolver`: 1..64 distinct `calls`, each an unsettled `call_id` of some end not already in a resolver with `by = manage`, else `answers += refused(unknown_call)` | `work += job` | consume (or defer by H10 while `resolvers` holds 256, until one is given back) | `SERVE` |
| H3 | Part I §3 | `call` (R1, R2) with no role for it | other, or a role lacking the op | none | `open` | — | `answers += refused(no_scope)` (other end) or `refused(not_permitted)` | consume | `SERVE` |
| H4 | [`tool.md`](tool.md) §4.2 | `call check_effect \| record_resolution \| resolver \| reconcile \| unsettled` | resolver | its `rights` and `calls` [now, `std/tool.py:149-153`] | `open`, `closing`, `handing` | `beyond(r, req)` | `work += job`; or `answers += refused(not_permitted \| unknown_call)` | consume | `SERVE` |
| H5 | README §1 | malformed `call` (R3) | any | — | any | — | `strays += 1` | consume | none |
| H6 | README §1 | `call`, unknown op (R4) | any | — | any | — | `answers += refused(unknown_op)` | consume | the current state's function |
| H7 | README §7 | `call`, no room for request or answer (R5) | any | — | any | — | `answers += refused(too_large)` | consume | the current state's function |
| H8 | README §1 | `call`, released key (R6) | any | — | any | — | `answers += refused(released)` | consume | the current state's function |
| H9 | README §1 | repeated key (R7) | any | as H1 | `open`, `closing`, `handing` | — | `work += job` (the state function answers from the record or `conflict`) | consume | `SERVE` |
| H10 | README §7 | `call` that cannot be taken now (R8) | any | — | any | — | none | **defer**, until: an answer is sent or a call served (room); the waiting copy is served; the earlier key is read | the current state's function |
| H11 | Part I §8 | a well-formed `call` after `close` accepted (R9) that is neither a repeat (H9) nor a settlement operation through a scoped end (H1) or a resolver end (H4), nor (in `handing`) H2a | any | — | `closing`, `handing` | call shape | `answers += refused(ending)` [new] | consume | K1 sends |
| H11a | Part I §8 | any well-formed `call` after the `close` answer (R9) | any | — | `ENDED` | call shape | a repeat of a recorded key: `answers +=` the recorded answer, or `refused(conflict)` for another request; every other call, settlement included: `answers += refused(ending)` [new] | consume | `ENDED` sends |
| H12 | README §1 | `release {below}` (R10) | any | the end's own keys | any | — | `low[via] = max(below, low)`; drop told `DONE` entries below it | consume; **defer** while a call of that end below `below` is in `work` or `answers`, until it is answered | `SERVE` |
| H13 | README §1 | malformed `release` (R11) | any | — | any | — | `strays += 1` | consume | none |
| H14 | README §8a | `reply` (R12) | any | — | any | none correlates | `strays += 1` (not when both ends are ours) | consume; never answered | none |
| H15 | README §8a | another protocol message (R13) | any | — | any | — | `strays += 1` [new; now deferred for ever, `std/keyed.py:187-191`] | consume; never answered | none |
| H16 | README §8a | bytes (R14) | any | — | any | — | `strays += 1` | consume | none |

R15 (a returned end) is no message: K6 finds it in the view (S5).

## 5. State functions

[now] one state function `serve` that recovers, serves, adopts, tidies and sweeps. [new, README §8a] The control field
is `step` (the shared Tool field, `tool.md` §II.5); a separate committed `stage` (`open → closing → handing`) says how
far ending has gone, so that serving, which stays one state, can run in every stage. Each function is one
activation's work; `ctx.enter` takes effect after its commit.

| State | Responsibility | Waits for | Sends / outside | Next |
|---|---|---|---|---|
| `SERVE` | serve each accepted call once (§5.1) | calls | replies, new ends | `RECOVER`, `ADOPT` (shared); `SWEEP` when due (`stage = open`); `CLOSING` (`stage = closing`) or `HANDING` (`stage = handing`) when nothing is left to serve |
| `RECOVER`, `ADOPT` | as `tool.md` §II.5.2, §II.5.3 | | | `SERVE` |
| `SWEEP` | remove abandoned uploads (a sweep) | `swept_at + 3600` | storage `tree`, `remove`; no call, no reply | `SERVE` |
| `CLOSING` | answer `close`, handing unsettled entries over as resolvers | nothing owed | resolvers, the `close` reply | `SERVE`, `HANDING`, `ENDED` |
| `HANDING` | keep the rest until handed over or settled | settlement calls, H2a, the operator | nothing of its own | `SERVE`, `ADOPT`, `ENDED` |
| `ENDED` | answer what is owed, give every end back, terminate | no end in view | replies (H11a), give-backs | — |

### 5.1 `SERVE` [now, `std/tool.py:156-173`]

1. **Meaning.** Answer every accepted call once (the shared `SERVE` of `tool.md` §II.5.1, with the Workspace's steps).
2. **Precondition.** `step == SERVE`; the committed state meets §3's invariants.
3. **Guards, in priority order.** (a) an `INTENT` entry at activation start → enter `RECOVER`; (b) K (`tool.md`
   §II.5: owed answers, released entries, settled resolvers, returned channels); (c) `work` not empty → serve the
   oldest call (in an `idempotent` Workspace a read may pass a change while the ledger cannot be used [now,
   `std/tool.py:175-183`]); (d) the Workspace's own, with nothing left in `work`: `stage = closing` → enter `CLOSING`;
   `stage = handing` → enter `HANDING`; `stage = open`, the backend stages parts (`place`), an upload may be staged
   (`staged`) and the Worker clock is at least `swept_at + 3600` → enter `SWEEP`; (e) an orphan due for adoption → enter `ADOPT` (`tool.md`). None holds →
   return unchanged (Rest).
4. **Private state.** Reads all of §3. Changes `answers`, `work`, `record`, `scopes`, `resolvers`, `ledger_*`,
   `closer`, `stage`.
5. **Channel operations, in order.** K's sends (owed replies, S1; settled resolvers given back, S4; each returned
   channel not in `needs` closed, S5, removing its scope, its released records and its `low`); per call: the reply
   (S1); for `narrow`/`derive` first `duplicate(via)`, then the reply carrying the new end (S2); for `resolver`,
   `duplicate(via)` and the reply (S3).
6. **Backend operations.** In (c), only for a non-local operation, once per call, after the scope check, by the
   table below. Local operations (`narrow`, `derive`, `attach`, `describe`, `holders`, `close`, settlement) call no
   storage backend; settlement uses the effect ledger (§5.4). `attach` builds the attachment from `scopes`, `driver`,
   `resource` and `attach_excluded`, and a credential reference where the backend can, minted as
   [`attachment.md`](attachment.md) §4.2 says. The sweep's storage operations are `SWEEP`'s (§5.1a).
7. **Commit positions.**
   - **C0**: after (a), a commit of its own only if the answers are large (`send_answers`); then a commit of what was
     read, if large (`keep_what_came`).
   - **C1**, per recovered intent (`RECOVER`, `tool.md` §II.5.2): the entry `UNCERTAIN` and its `uncertain` reply.
   - Per call, by class:
     - local operation: **C2** the entry `DONE`, any new end and the reply, one commit;
     - `idempotent`: invoke, then **C2** the entry `DONE` and the reply; [new] if the backend raised `Unknown` on a
       change: **C2a** the entry alone, then **C2b** `UNCERTAIN` and the reply;
     - `nonrepeatable` [new]: **C3** the entry `INTENT` with its `call_id` (ledger row made, `unfenced`); then the
       ledger reservation; then invoke once; then **C4** `DONE` or `UNCERTAIN` and the reply;
     - a repeat: **C2** the recorded answer (or `conflict`), nothing recorded.
   - **C5**, by the SDK at return: K's tidying, and the `ctx.enter` of (d) or (e).
8. **Next control state.** `RECOVER`, `ADOPT`, `SWEEP`, `CLOSING`, `HANDING`, or `SERVE`. Serving an accepted
   `close` sets `closer` and `stage = closing` in its commit (C2); `SERVE` goes on serving what is left, then (d)
   enters `CLOSING`.
9. **Rest or release.** Rest when no guard holds. With a timed duty pending (an orphan's lookup at `adopt_next`; the
   sweep at `swept_at + 3600` while `staged`), what is done is committed and the activation ends with
   `RetryLater(min(earliest due − now, tick_ms))` (README §8a), so a call arriving meanwhile waits at most a tick and
   the duty is done with no other traffic; with none pending (nothing staged, no orphan), a plain rest: no Workspace
   wakes every tick for a sweep with nothing to sweep. `NotHere` (this Worker cannot reach the backend:
   `targets.resolve` fails) before an intent: nothing committed for that call, another Worker serves it. A ledger
   that cannot be used: no intent, the call stays in `work`, `RetryLater`.
10. **Recovery if the Worker is lost.** Before C0/C2: the messages are unread again and handled anew. `idempotent`,
    between the backend call and C2: the next activation calls again (harmless for reads; an exclusive write answers
    `ok` for the same content [now, `ws/storage.py:209-211`]; a plain write or delete is repeated and **overwrites a
    change another writer made in between**, correct only under the one-writer statement). After C2a: recovered as
    (b). `nonrepeatable`: after C3 and before the reservation: the next activation closes the reservation (`unsettled`)
    and answers `uncertain`; `reconcile` can then say `not_happened`; after the reservation, before or during the
    backend call, or after it and before C4: `uncertain`, never invoked again (H_NR); `reconcile` as §5.4. After C4
    or C1: the recorded answer is sent again on a repeat.

### 5.1a `SWEEP` [new as a state; now a background thread, §9 row 16]

1. **Meaning.** Remove uploads abandoned for 24 h. 2. **Precondition.** `stage = open`; the backend has `place`;
`staged` (set in the commit of a `write_part`); `swept_at + 3600 ≤ now`. 3. **Guards.** K; then act. 4. **State.** `swept_at`. 5. **Channels.** K's; no call, no reply.
6. **Backend.** `tree` of the staging place, then `remove` of each upload with no part newer than 24 h
(`parts.sweep`). 7. **Commits.** **C5s**: `swept_at = now`, `staged` = whether any upload is left staged, with `ctx.enter(SERVE)`; a
`tree` or `remove` that fails (`NotSent`, `Unknown`) stops the sweep there and `swept_at` is committed all the same
(`staged` unchanged); the next sweep is due an hour
later. 8. **Next.** `SERVE`. 9. **Rest.** Never. 10. **Recovery.** Lost before C5s: `SERVE` enters `SWEEP` again and it
sweeps again; removing an upload already removed finds nothing. A part written by another Worker into an upload the
sweep is removing (possible only after 24 h without a part) leaves a gap: `write_end` is refused `missing_part`, and
`write_status` tells the client where to go on.

**Per operation, inside (c):**

| Operation | Guard (else the refusal) | Backend call | Postcondition |
|---|---|---|---|
| `stat`, `read`, `list` | in scope (H1) | `stat`, `read_version`/`read_range`, `list` | the answer from one storage observation |
| `glob`, `search` [new] | pattern valid | `glob`/`search`, or a bounded walk | `next` exactly when a limit stopped it |
| `write`, `delete`, `mkdir` | `rw` (H1) | `write`/`create`/`delete`/`mkdir` | on `ok`, durable |
| conditional change [new] | `conditional`, backend `conditional` | `replace_if`/`delete_if`/`move_if` with `call_id` as `tag` | `ok` ⇔ `Done`; `version_conflict` ⇔ `Conflict`; else `uncertain` |
| `edit` [new] | as above | read at `expected_version`; compute; `replace_if(expected_version, new, call_id)` | the new file is the original with exactly those replacements |
| `move` [new] | `abilities.move == "atomic"`, else `unsupported`; `rw`; both paths in scope (H1) | `move_if(src, dst, expected_version \| None, replace, call_id)`; `None` sets no version condition | `ok` ⇔ `Done`: `dst` holds what `src` held and `src` is absent; `Exists` → `exists`; `Conflict` → `version_conflict`; `Rejected(not_found)` → `not_found`; else `uncertain` |
| `write_part`, `write_end`, `write_cancel` | backend has `place`, else `not_supported`; `rw`; fields as `ws/parts.py:139-142` | `parts.operate`: `tree` of the upload's staging place; a part: `create` of one immutable part file; the end: read the parts, `place`, write the `ended` answer, delete the parts, drop answers past 32; cancel: `remove` | a part is durable on `ok`; the end publishes the whole file or nothing, and a repeat finds the `ended` answer |
| `write_status` | as above, `r` allowed | `tree` (and the `ended` answer) | `next` is where the next part starts |
| `holders` [new] | management | none: from `scopes`, grouped by `(prefix, mode)` in that order, paged after the last pair shown | no end is named |
| `uploads` [new] | management | `tree` of the staging place | one entry per staged upload: `id` = `<scope dir>/<upload name>`, `bytes` summed, `age_s` of its newest part; `prefix` from the entry of `scopes` whose staging directory it is, or `null` when no entry of `scopes` stages there (F of 28 December); paged by `id` |
| `cancel_upload` [new] | management only (an `id` is an identifier, never authority: through any other end H3 `not_permitted`/`no_scope`); `id` of the form above, else `bad_request` | `remove` of that upload's staging place | `cancelled` true iff something was staged; no caller's file is touched |
| check, record, resolver, reconcile, unsettled | §5.4 | the effect ledger; `reconcile` also `tag_of` | §5.4 |
| `narrow`, `derive` | the caller's end still open; `narrow` within scope, else `beyond_scope` | none | `scopes` has the new entry iff the answer is `ok` |
| `attach` | [`attachment.md`](attachment.md) §5 | none | an attachment for exactly the asked scope; nothing else changes |
| `close` | management | none | `closer` set, `stage = closing` (C2) |

Every storage operation above, `uploads` and `cancel_upload` included, takes the per-class path of item 7 (C2 or
C3–C4); only the rows marked "none" are local.

### 5.2 `CLOSING` [new]

1. **Meaning.** Answer `close`: hand the unsettled entries over as resolvers, then end or keep the rest.
2. **Precondition.** `stage = closing`; `closer` set and unanswered; entered by `SERVE` (d).
3. **Guards.** (0) `work` not empty (calls accepted before `close`, repeats, settlement calls, H1, H4, H9), an answer
   owed or an `INTENT` entry → enter `SERVE`, nothing else; (a) otherwise → answer `closer`.
4. **Private state.** `resolvers`, `closer`, `stage`.
5. **Channel operations.** K's; for each end with `UNCERTAIN` entries among the oldest that fit (at most 64
   `call_id`s and the reply's room; B2 of 28 December), `duplicate(end)` as a resolver for those `call_id`s
   (`by = manage`), carried in the `close` reply (S3), with `more: true` iff any `UNCERTAIN` entry was left out.
6. **Backend operations.** The effect ledger: `unsettled`, read only.
7. **Commit positions.** **C6**: the resolvers, the `close` reply and `ctx.enter(ENDED)`, or [new] `stage = handing`
   and `ctx.enter(HANDING)` when the reply says `more: true`. The activation ends with C6 (README §8a); `ENDED` gives
   the ends back.
8. **Next control state.** `SERVE` (0); `ENDED` or `HANDING` at C6.
9. **Rest or release.** Never rests with `closer` unanswered: it acts or enters `SERVE`.
10. **Recovery.** Before C6: `CLOSING` runs again from committed state (the resolvers are made again; the earlier
    duplicates were never committed). After C6: `ENDED` or `HANDING`.

### 5.2a `HANDING` [new] (decision B2 of 28 December)

1. **Meaning.** Keep the rest of the unsettled entries until each is settled or handed over to the management end's
   holder; then end.
2. **Precondition.** `stage = handing`: `closer` answered at C6 with `more: true`.
3. **Guards, in priority order.** (0) `work` not empty (H1, H4 settlement calls, H9 repeats, H2a), an answer owed or an
   `INTENT` entry → enter `SERVE`; (a) **no `UNCERTAIN` entry whose `call_id` is in no resolver with `by = manage`** →
   enter `ENDED`; (b) an orphan due for adoption (`tool.md` §II.5.3) → enter `ADOPT`. None holds → Rest.
4. **Private state.** `step` only; the entries change in `SERVE` (settlement, H2a's hand-over resolvers) and `ADOPT`.
5. **Channel operations.** K's only.
6. **Backend operations.** None. (`unsettled` through manage, served by `SERVE` as §5.4: the ledger's `unsettled`
   filtered to `call_id`s in no `by = manage` resolver, oldest first, ≤ 64 per page, `next` as README §7; a hand-over
   `resolver` (H2a): `duplicate(manage)` with `of = manage`, `by = manage` and the asked `calls`, carried in its reply,
   S3, the new `resolvers` entry, its end and the reply in one commit C2.)
7. **Commit positions.** **C9**: `ctx.enter(ENDED)` alone, at (a); or the `ctx.enter` of (0) or (b).
8. **Next control state.** `SERVE`, `ADOPT`, `ENDED`, or `HANDING`.
9. **Rest or release.** Rest while entries remain unhanded and nothing is owed: it holds no Worker and waits for the
   management holder, a caller's settlement or the operator's decision (adopted by `ADOPT`; with an orphan it rests with
   `RetryLater(min(adopt_next − now, tick_ms))`, README §8a, whose wake only looks at the ledger again and is never a
   time limit: a wait proves nothing about an effect). If `manage`'s
   channel has closed, H2a can no longer arrive; the Workspace still waits, as Part I §8 says.
10. **Recovery.** Before a C2 (in `SERVE`): the call is read again and served (a resolver duplicated again; the earlier
    duplicate was never committed). Before C9: (a) is checked again. After C9: `ENDED`.

### 5.3 `ENDED` [new]

1. **Meaning.** Answer what is owed, give every end back, terminate.
2. **Precondition.** `closer` answered (C6) and, if it said `more: true`, every entry settled or handed over (C9).
3. **Guards, in order.** (a) `answers` not empty (H11a) → send; (b) an end still held with no call deferred on it
   (H10) → give it back; (c) no end left → terminate.
4. **Private state.** `answers` (emptied).
5. **Channels.** (a) each reply (S1); (b) transfer each such end over itself (S6).
6. **Backend.** None.
7. **Commits.** **C8**: the replies and the give-backs, one commit; `terminate` in the first commit of a later
   activation with no end left.
8. **Next.** None.
9. **Rest.** Never with `answers` or an end left; an end with a deferred call is given back once that call is read
   and answered.
10. **Recovery.** Before C8: repeated from committed state; the calls are unread again and H11a takes them anew.

### 5.4 Settlement operations

Served in `SERVE` (c), in every stage, as local operations, whatever the class: no intent, one commit **C2** that
holds the call's `DONE` entry, its reply and every state change below. The effect ledger is used before C2; if it
cannot be used, nothing is committed for the call, it stays in `work`, and the activation ends `RetryLater`.

| Operation | Ledger and backend, before C2 | C2 also holds | Lost before C2 |
|---|---|---|---|
| `check_effect` | ledger `row`; `tag_of` through `reconcile` (below); reads only | — | served again; reads only |
| `record_resolution` | `Ledger.resolve(call_id, resolution)` (`effects.py:481-494`): keeps the first `resolution_id` | the settled entry: `DONE`, its `out` the resolved answer ([`tool.md`](tool.md) §4.2); the `call_id` removed from every `resolvers` entry; reply `ok {recorded}` or `refused(already_resolved)` by what the ledger kept | served again: the ledger holds the same `resolution_id` → `ok {recorded}`, and C2 is made then |
| `reconcile` | ledger `row`; `tag_of(path)`; on a definite answer `Ledger.resolve` with `resolution_id = "reconcile:" + call_id`, basis `reconciled`, `by` the Workspace | on a definite answer, as `record_resolution`; reply the disposition the ledger kept (not the new read); else `{disposition: unknown}` | served again; the ledger write is idempotent by that id, and the reply comes from what the ledger kept |
| `resolver` | none | the new `resolvers` entry and its duplicate end (S3) | nothing outside; duplicated again |
| `unsettled` | ledger `unsettled` | — | read again |

**`reconcile`** [new, the shared hook `std/tool.py:87`]: `happened` if `tag_of` the current file is the call's
`call_id`; `not_happened` only if the ledger shows the call was never reserved; `fenced` exactly as Part I §6.3
allows (never on `filesystem` or `s3`); otherwise `unknown`. A read: `no_effect`.

**Choosing the class** (Part I §6.1). The cost of `nonrepeatable` is one more commit for every read. Order of work:
verify each backend's statements with its own tests (§6); the creator then chooses the class Part I §6.1 allows;
today's fixed `idempotent` stays a gap wherever paths are shared.

## 6. Backend interface

**[now] `StorageBackend`** (`ws/backend.py:44-76`): `read_bytes`, `read_range` (optional), `read`, `write`, `create`,
`list`, `stat`, `delete`; optional `read_version`, `place`, `tree`, `remove`. Every call carries the scope prefix the
program checked; the backend refuses a physical target outside it [now, `ws/backend.py:1-6`]. Failures: `OutOfScope`;
`Unavailable` ("may or may not have happened") [now, `:34-41`].

**[new] Failure kinds** (README §3):

| Backend raises | Meaning | Read answers | Change answers |
|---|---|---|---|
| `NotSent` | nothing reached the storage | `refused(unavailable)` | `refused(unavailable)` |
| `Rejected(kind)` | the storage answered that it did nothing | `refused(kind)` | `refused(kind)`; `Conflict(version)` → `version_conflict {version}` |
| `Unknown` | sent, no usable answer | `refused(unavailable)` | `uncertain` |
| any other exception | counted as `Unknown` | | |

**[new] Optional operations**, each declared in `abilities`: `replace_if(resource, prefix, path, expected, data, tag) →
Done(version) | Conflict(current)`; `delete_if(…, expected, tag) → Done | Conflict(current)`; `move_if(…, src, dst,
expected, replace, tag) → Done(version) | Conflict | Exists`, only if atomic; `tag_of(resource, prefix, path) → str |
None`; `mkdir`; `glob(pattern, limit, after)`; `search(query, …, limit, after, byte_budget)`.

**Declared facts** (a class attribute of the backend): `versions_return`, `proof`, `covers:
"workspace_and_attachments" | "conditional_writers"`, `effect_deadline_ms: int | None`, `deduplicates`.

**What each standard backend states:**

| Statement | Filesystem | S3 |
|---|---|---|
| conditional replace | exclusive `flock` on the file's directory, compare, replace (the `filesystem/v1` method, [`attachment.md`](attachment.md) §4.3) | `If-Match` on the ETag, `If-None-Match: *` for absent (the `s3/v1` method) |
| conditional delete | under the same lock | only where the store honours `If-Match` on DELETE; else `unsupported` |
| covered writers | Workspace Workers and attachment holders following the kind; **not** outside programs (advisory lock) [now, `ws/storage.py:18-22`] | every writer that uses conditions |
| proof per request | xattr `user.entelia.call` [new]; none without xattrs (says so) | object metadata `entelia-call` [new] |
| versions return | **yes** (inode, times, size [now, `ws/storage.py:93-95`]) | yes |
| deadline | none | none |
| deduplication by `call_id` | no | no |

**A backend never decides** the control state, the answer kind beyond its failure kind, any reply or end, a scope's
widening, or when Entelia commits. **No declared fact is used until its test passes on that backend** (A3). Tests at
three levels (C.10): the common contract [now, `tests/test_storage_contract.py`]; each optional ability where
declared; each backend's own statements (a returning version on S3 and on the filesystem, the lock not covering an
outside writer, concurrent conditional writers, a late write after `effect_deadline_ms` refused), each killing a
Worker between the backend call and the commit.

## 7. Lifetime, clean-up, trust boundaries

| Record | Leaves when | Never dropped while |
|---|---|---|
| `scopes` entry | its channel is closed (S5) | — |
| `record` entry `DONE` | its key is released and it was told, or its channel is closed | its reply is owed |
| `record` entry `INTENT`/`UNCERTAIN` | resolved (`record_resolution`, operator), then as `DONE` | unsettled: also not at `close`; handed over as a resolver in the `close` answer or, past its room, in `HANDING` (B2); the Workspace does not end before |
| `resolvers` entry | all its calls settled: given back | — |
| `low` | its channel is closed | — |
| staged upload parts (storage) | untouched for 24 h, at the next sweep (§5.1 (f)); `write_cancel`, `cancel_upload`; after `write_end` | being written |

Trust boundary: Part I §9. The Worker's storage configuration reaches the whole resource; scopes are kept by trusted
Workspace Workers' code.

## 8. Traces

W is a commit of the Workspace, C of a caller.

1. **Normal read** (`idempotent`). C: `call {1, read /u/a/x}`. W: H1 → `work`; `SERVE`: `read_version`; C2 `DONE`,
   `reply ok {text, version}`.
2. **Narrow.** C: `call {2, narrow /u/a/sub r}`. W: `duplicate`; C2 `Scope(new, /u/a/sub, r)`, reply `ok {ep}` with
   the new end.
3. **Refused.** C: `call {3, write /u/b/y}` through `/u/a`. W: H1 `answers += out_of_scope`; K1 sends it; storage
   untouched. Through a looked-up duplicate: H3 `no_scope`.
4. **Edit, normal** (`nonrepeatable`) [new]. W: C3 intent; reservation; `replace_if(v7)` → `Done(v8)`; C4 `ok
   {version: v8}`.
5. **Edit, conflict** [new]. As 4; `replace_if(v7)` → `Conflict(v8)`; C4 `refused(version_conflict {version: v8})`.
6. **Partly failed: write, no answer from the storage** [new]. `write` raises `Unknown`; C2a entry; C2b `uncertain`.
   C, the path's only writer, sends the same write under a new key: `ok`. The first entry stays, listed by
   `unsettled`; on `filesystem` and `s3` it is not superseded (nothing fenced).
7. **Recovered.** W1: C3 intent; `replace_if` → `Done(v8)`; lost. W2: `SERVE` (a) → `RECOVER`: ledger `unsettled`; C1 `uncertain
   {call_id}`. C: `check_effect` → `reconcile` finds the tag → `happened`.
8. **Stopped** [new]. Manage: `call {9, close}`. W: C2 `closer`, `stage = closing`; `SERVE`: one accepted read answered; then `CLOSING`,
   C6: two unsettled entries of end E become a resolver, reply `ok {unknown: [...], resolvers: [{ep, calls}]}`,
   `ENDED`. A late `write` through E: H11a `refused(ending)`; `ENDED`: C8 that reply and every end given back; then
   terminate.
8a. **Closed with many unsettled entries** [new, B2]. 100 `UNCERTAIN` entries over three ends. C6: the oldest 64,
   resolvers for their ends, `ok {unknown: [64], resolvers, more: true}`, `stage = handing`, `HANDING`. Manage: `unsettled {}` → 36
   calls; `resolver {calls: [36 ids], rights: [check, settle]}` → `SERVE`: C2 a hand-over resolver, reply `ok {ep}`. Meanwhile
   a caller settles one of its own entries through its scoped end (C2). `HANDING` (a) holds: C9 `ENDED`; `ENDED` gives every
   end back and terminates. Had manage's channel closed first, the Workspace would rest in `HANDING` until the
   callers or the operator settled the 36.
9. **End given back.** C transfers its end over itself. W: K6: close, drop the scope and its settled entries.

## 9. [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §2: initial scopes `INIT`, `ws/__init__.py:45`; lending `ws/__init__.py:80-82`; giving back `std/keyed.py:268-281`,
  `ws/__init__.py:84-86`.
- §3: `ws/__init__.py:22-25`, `ws/__init__.py:88-91`, `ws/__init__.py:89-91`, `ws/__init__.py:69-82`.
- §4.1: `Path` `std/scope.py:11-15`; `Version` `ws/backend.py:18-20`.
- §4.2: `stat` `ws/__init__.py:119-121`; `read` `ws/__init__.py:137-179` (parts `:172-178`, one open file `:154-156`);
  `list` `:113-118`, hidden paths `:115`; `write` `:128-134`, exclusive `:131-132`; `delete` `:126-127`; `narrow`
  `:69-82`; `attach` today `:93-94`; parts `ws/parts.py`; settlement `std/tool.py:224-285`.
- §4.3: ranged reads `ws/backend.py:49-52`; parts `ws/s3.py:205-222`, `ws/parts.py:143-144`; links
  `ws/storage.py:5-10`, `ws/backend.py:1-6`.
- §5: `too_large` `std/keyed.py:157-160`; `conflict` `std/record.py:102-108`; non-UTF-8 read `ws/__init__.py:175-176`;
  parts `ws/parts.py:185`, `ws/parts.py:137-207`.
- §6.1: `idempotent` `ws/__init__.py:41`; the verified backend statements: §6 below.
- §7: atomic replace `ws/backend.py:9-12`.
- §9: answer size `ws/__init__.py:144`; parts `ws/parts.py:43-62`, abandoned uploads removed by a background thread
  today (see the table below); waiting calls `std/keyed.py:161-163`; unsettled bound `std/tool.py:202`; hidden paths
  `ws/targets.py:50-56`; trust boundary `ws/backend.py:1-6`, `ws/storage.py:18-22`.
- §10: `examples/compositions/analyst.py` is a full executor that uses a Workspace end and nothing else of SEL.

| # | Today | Proposed |
|---|---|---|
| 1 | `refused(unavailable)` for a write or delete that may have landed (`ws/__init__.py:105-106`, `ws/backend.py:38-41`) | `NotSent`/`Rejected`/`Unknown`; `uncertain` for a change after `Unknown` |
| 2 | `list` refused `too_large` past one answer (`:116-117`) | pages (README §7) |
| 3 | no `describe`, `glob`, `search`, line reads | added |
| 4 | no compare-and-set (programs.md §10.0) | `expected_version`, `edit`, `move`, `mkdir`, where declared |
| 5 | one class, `idempotent`, fixed (`:41`), though paths are shared | the committed `effect_class` (`class_of`, `std/tool.py:121-123`) |
| 6 | non-UTF-8 text answers `not_found` (`:175-176`) | `not_text` |
| 7 | `attach` with no arguments, through `invoke` and the ledger (`:93-94`) | typed, local, one commit |
| 8 | the `.entelia` exclusion in the Sandbox's code (`packages/sandbox/src/entelia_sandbox/attachment.py:57-62`) | `attach_excluded`, carried in the attachment |
| 9 | refusals carry free text after the reason | reason name, then a typed detail |
| 10 | the package lists only five operations (`ws/entelia.yaml:11-28`) | every operation, as reference information; `describe` decides (D) |
| 11 | no request proof stored with a file | `tag` where `proof` |
| 12 | `bad_request`, `no_scope`, `read_only`, `out_of_scope` decided in `invoke`, after a commit | in the handler (H1, H3) |
| 13 | `conflict` for a part sent twice (`ws/parts.py:185`) | `part_conflict` |
| 14 | no management end; never ends | `manage`; `stage`; states `CLOSING`, `HANDING` (B2), `ENDED` |
| 15 | limits are Worker configuration (`:144`) | committed `limits` (F1) |
| 16 | abandoned uploads swept by a background thread of every Worker (`ws/parts.py:236-262`) | its own state `SWEEP` (§5.1a), entered by `SERVE` when due, `swept_at` committed |
| 17 | staging directories named by a digest of the prefix (`ws/parts.py:68-69`); no listing | `uploads` with `prefix: null` for a scope no longer held; `id` a management identifier, no authority (F) |
| 18 | one state function `serve` recovers, serves, adopts, tidies and sweeps; `closing` and `handing` serve calls themselves | `SERVE`, `RECOVER`, `ADOPT`, `SWEEP`, `CLOSING`, `HANDING`, `ENDED`, one responsibility each; serving in every stage stays `SERVE`'s (`stage`) (README §8a, 26 December) |

**Gaps found in the code:**

- `refused(unavailable)` after a write or delete that may have landed (`ws/__init__.py:105-106`): breaks README §2.
- Any other exception from a change is retried inside one activation up to `FAILURES` times, then answered
  `refused(program_error)` (`std/tool.py:337-358`), though an attempt may have landed. Fix: count it as `Unknown`
  (row 1).
- [new] A `stop`, `withdraw` or any other well-formed protocol message sent to a Workspace is deferred for ever
  (`std/keyed.py:187-191`), with no condition under which it is taken; that channel then can never be closed. Fix:
  H15 consumes and counts it.
- `delete` on S3 is a `stat` then a `delete_object` (`ws/s3.py:193-201`): a file replaced in between is deleted.
- The S3 client retries up to 3 times inside one call (`ws/s3.py:82`): a timed-out PUT may land twice; wrong for a
  future conditional one.
- A `read` on S3 takes the size from a `stat` and the bytes from a later GET (`ws/s3.py:109-121`): `size` may be stale.
- The package description omits `narrow`, `derive`, `attach` and the parts operations; reference information only.
- No invariant forbids two `scopes` entries for one end; `scope()` takes the first (`ws/__init__.py:65-67`).
- The class is `idempotent` (`:41`) though several holders may share a path: a Worker lost after a plain write
  repeats it and can overwrite another writer's later change.
- The filesystem version (`ws/storage.py:93-95`) can recur; nothing may treat a changed version as a permanent fence.
- Abandoned uploads are removed by a daemon thread of every Worker (`ws/parts.py:236-262`), outside any activation
  and outside README §8a: storage is changed with no state function deciding it. Fix: row 16.

## 10. Tests

**Implementation tests** (against this Part II):

- every handler row H1–H16: each refusal, deferral with its condition (full, same call waiting, out of turn, release
  below a waiting call), strays for replies and notices, nothing left unread for ever;
- `SERVE` per guard and per class, with the Worker killed after each commit position C0–C4 and between the backend
  call and the commit; `CLOSING` killed before C6 and `ENDED` before C8; in stage `closing` a repeat answered from
  the record and settlement through scoped and resolver ends served (by `SERVE`; a call read in `CLOSING`'s
  activation sends it back to `SERVE` first), in `ENDED` both refused `ending` except a repeat; [new] each state's
  guard, and `SERVE` enters `SWEEP`, `CLOSING`, `HANDING` only with nothing left in `work`;
  [new, B2] `close` with more than 64 unsettled entries: one answer with `more: true`, `HANDING`; manage `unsettled`
  lists only what is not handed over, pages with `next`; a hand-over `resolver` naming a call already handed over or
  settled is `unknown_call`; `unsettled`/`resolver` through manage before stage `handing` is `not_permitted`; the Workspace
  never reaches `ENDED` while one entry is unhanded, also after manage's channel closed; `HANDING` killed before C9 and
  `SERVE` before each hand-over C2;
- [new, F] `uploads` after the staging scope's end was given back shows `prefix: null`; `cancel_upload` through a
  scoped end is `not_permitted` and through a duplicate `no_scope`, whatever `id`;
  every row of §5.4 killed before its C2; `SWEEP` killed before C5s and raced with a late part;
- per operation guard and postcondition; `narrow` beyond scope; scope dropped on close; answers in any order;
- backend levels (§6): the common contract, each declared ability, each backend's own statements; no `refused` hides
  an effect (each backend made to fail before, during and after a change, the answer checked against the storage);
- edit: `no_match`, `ambiguous`, `overlap`, `version_conflict`, two writers on one file;
- concurrent writers: a plain write lost and re-sent while another writer changes the path, showing the overwrite
  when `idempotent` and none through conditional changes;
- lifetime: many scopes made and given back, many keys released, abandoned uploads: the state returns to its rest
  size; unsettled entries survive `close` only as transferred resolvers, in the answer or in `HANDING`.

**Protocol conformance** (from Part I alone, from outside): an executor reads, lists, pages and edits with a scoped
end; `no_scope` through a duplicate; `beyond_scope`; every answer of §5 provoked; an in-memory Workspace written from
Part I alone passes the same suite and replaces this one under `examples/compositions/analyst.py` with no caller
change; internal state reshaped (`scopes` as a map) with no caller change; used without Registry, Provider or Agent
(`tests/test_compositions.py`).

---

## Open questions

Settled 28 December and written in above: B2 (`close` has one answer with `more`; the rest is taken through the
management end's `unsettled` and `resolver` in `HANDING`; no end before the hand-over), D4 (the attachment's credential
reference names no holder; checked by scope, expiry, resource and the trusted Worker set; trust zone stated; §9), F
(`uploads.prefix: null` for a scope no longer held; an upload id is no authority).

No open question is left in this file.
