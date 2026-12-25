# Workspace (`std.workspace`)

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)). **[now]** is `entelia-sel` `2534320`, with a file and line; **[new]** is proposed. How a
Sandbox or any other direct-access executor uses a Workspace is in [`attachment.md`](attachment.md); nothing here
names a Sandbox.

Paths in references: `ws/` is `packages/workspace/src/entelia_workspace/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

## 1. Purpose and boundary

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
  - It does not delete files on its own, except the staged parts of abandoned uploads (§5).

## 2. Ends and authority

- **Scoped ends** `{prefix, mode}`, `mode` is `r` or `rw` [now, `ws/__init__.py:22-25`], for using the files.
- **One management end [new]** for what affects every holder (§3.2, *Management*); it reads and writes no file.
  It is the creator's, named in the initial state, bound to that one end; a duplicate or transfer of a scoped end
  never carries it, and `narrow`/`derive` never make it. [now: no management end.]
- **Authority is the end the call came through** [now, `ws/__init__.py:88-91`]. Nothing in the request grants anything.
  A path outside the end's `prefix` is refused `out_of_scope`; so is every path of the deployment's own (§5).
- **How a scoped end is obtained:**
  - from whoever created the Workspace: its initial scopes are set by the creator, never by a requester
    [now, `INIT`, `ws/__init__.py:45`]; with a provider, the requester's handover end is the first scoped end;
  - from a holder of a scoped end, by `narrow` or `derive` (§3), then transfer;
  - by transfer of a scoped end: the scope moves with the end [now: the scope belongs to the Workspace's own end].
- **What a duplicate carries: nothing.** A Registry `lookup` or a provider grant duplicates a channel; the Workspace
  did not make that end, so it has no scope, and every operation through it is `refused(no_scope)`
  [now, `ws/__init__.py:89-91`; Formal "fail-closed"].
- **Narrower ends are made only by the Workspace** [now, `ws/__init__.py:69-82`]:
  - `narrow {prefix, mode?}`: a new end with `prefix` within the caller's and `mode` no wider;
  - `derive {}`: a new end with exactly the caller's scope, to pass on while keeping one's own.
- **There is no revocation.** A scope ends only when its channel is closed (§7). Formal has no revocation of scopes.

## 3. Operations

### 3.1 Common types

| Type | Definition |
|---|---|
| `Path` | text, absolute, normalized (`/a/b`, no `..`, no NUL); `/` is the resource's root [now, `std/scope.py:11-15`] |
| `Version` | opaque text; a different one means the file may have changed; compared only for equality [now, `ws/backend.py:18-20`] |
| `Mode` | `"r"` or `"rw"` |
| `Cursor` | opaque text given as `next` by a cut list, passed back as `cursor`; valid only with the same request fields (README §7) [new] |
| `Edit` | `{old: str, new: str}` [new] |

**Common refusals** (any operation, decided before anything is done): `unknown_op`, `too_large` (request or its
answer has no room) [now, `std/keyed.py:157-160`], `released`, `conflict` (same key, other request)
[now, `std/record.py:102-108`], `no_scope`, `bad_request` [now]. `bad_request` names the field [new].

**Effect class (decided 27 December: by the backend's real guarantees).** One class for the whole executor (Formal
`Tool.effectClass`), committed at creation, named in `describe.effects` with the per-operation repeat safety of §3.3;
that list never changes the class. There is no fixed default: the creator commits the class that the backend's
**verified** statements (Part II §5) and the sharing of paths allow, and nothing weaker:

- `idempotent` [now, `ws/__init__.py:41`]: only for a Workspace whose creator states that no two writers share a path
  (one writer, or exclusive writes only), because a Worker's re-run of a plain write can overwrite another writer's
  later change. It offers no conditional change.
- `deduplicated`: only on a backend whose own tests show that it honours the call's `call_id` as a key for plain
  changes (a repeat with the same `call_id` does nothing more). Neither the `filesystem` nor the `s3` backend states
  this; neither may be committed `deduplicated`.
- `nonrepeatable` [new]: every other case, and required where paths are shared or conditional changes are offered:
  every operation, reads included, commits an intent first (Formal: the cost is commits, not a guarantee).

A creator may always choose a more demanding class than the backend needs.

### 3.2 Operations, one by one

"Repeat" is the operation's `repeat_safe` (README §5): whether sending the same request again under a **new** key
can do no harm even if the first call lands late. It never says whether the first call happened; that entry stays
until settled (§6). A repeat under the **same** key always gets the recorded answer.

**`describe {}` [new]** → `{scope: {prefix, mode}, effects, ops, abilities, limits, offer}`

- `effects`: as [`tool.md`](tool.md) §4: the class, the operations marked "Repeat: yes" below, reads as
  `effect_free`, the operations for which superseding is safe (§3.4), and `fences`: `version` only where the backend's
  versions never recur, `deadline` only where `effect_deadline_ms` is declared and tested. On the `filesystem` and
  `s3` backends the list is empty (§4).
- `ops`: `{<op>: {revision: str}}` for every operation offered (README §6).
- `offer`: `{tools: [ToolEntry]}` (`agent.md` I.3, "Standard bindings"), one entry per file operation this end may
  use (`read`, `list`, `glob`, `search`, `write`, `edit`, `delete`, as offered): its `operation`, `input_schema`,
  `answer: "result"`, `paths` (its path fields), `files: "changes"` for a change, and `revision` from `ops`. Data
  only.
- `abilities`: `versions: bool`, `versions_return: bool` (an old version can come back, or the same version text can
  be given to different content), `conditional: bool`
  (`expected_version`, `edit`), `proof: bool` (§3.4), `mkdir: bool`, `move: "atomic" | "none"`, `parts:
  {part_bytes, max_bytes} | null`, `search: bool`, `attachment: {kinds: [str], connections: ["copy" | "direct"]}`.
- `limits`: `read_bytes`, `list_page`, `glob_limit`, `search_limit`, `search_bytes`; committed at creation, so every
  Worker answers one request alike [new; F1].
- Refusals: common only. Changes nothing. Repeat: yes.

**`stat {path: Path}`** → `{kind: "file" | "dir", size?: int, version?: Version}` [now, `ws/__init__.py:119-121`]

- Refusals: `out_of_scope`, `not_found`, `unavailable`. Repeat: yes.

**`read {path, encoding?: "base64", offset?: int, length?: int}`** → `{text | data, version?, size?, next?}`
[now, `ws/__init__.py:137-179`]

- Whole file, or the byte range `offset`, `length`; `next` is where the next part starts. Text cut between
  characters starts the next part at that character [now, `:172-178`].
- **[new] by lines:** `{path, line: int ≥ 1, lines: int ≥ 1}` → `{text, version, next_line: int | null}`.
  `next_line` is null at the end of the file. Lines and bytes are not mixed in one request (`bad_request`).
- Refusals: `out_of_scope`, `not_found`, `too_large` (with the size: read in parts) [now], `unavailable`;
  [new] `not_text` where today a non-UTF-8 file answers `not_found` [now, `:175-176`].
- Bytes, size and version come from one open file or one storage answer [now, `:154-156`].

**`list {path, limit?: int, cursor?: Cursor}`** → `{names: [str], next?: Cursor}`

- [now] `{names}`, refused `too_large` when one directory has more names than one answer holds
  [now, `ws/__init__.py:113-118`]. [new] pages: at most `limit` (default and maximum `list_page`) names in name
  order, and `next` if and only if more follow (README §7). A page is not a snapshot: a name added or removed between
  pages may be missed or shown once more.
- Hidden paths are never named [now, `:115`]. Refusals: `out_of_scope`, `unavailable`.

**`glob {pattern: str, path?: Path, limit?: int, cursor?: Cursor}` [new]** → `{paths: [Path], next?: Cursor}`

- `pattern` is relative to `path` (default: the scope's prefix), with `*`, `**`, `?` and `[...]`; it never
  leaves the scope. Results in path order; `next` when the limit was reached. Not a snapshot.
- Refusals: `out_of_scope`, `bad_request` (pattern), `unavailable`.

**`search {query: str, path?: Path, glob?: str, regex?: bool, case?: bool, limit?: int, cursor?: Cursor}` [new]**
→ `{matches: [{path, line: int, text: str}], next?: Cursor, skipped: [{path, why}]}`

- Searches text files below `path`. `next` when `limit` matches or `search_bytes` were read; `skipped` names files
  not searched (`too_large`, `not_text`) in this page; the next page goes on after both. Not a snapshot.
- Only where `abilities.search`; otherwise `refused(unsupported)`. Refusals: `out_of_scope`, `bad_request`,
  `unavailable`.

**`write {path, text | (data, encoding: "base64"), exclusive?: bool, expected_version?: Version | null}`** →
`{version?: Version}`

- [now, `ws/__init__.py:128-134`] Replaces the whole file atomically; parent directories are made. With
  `exclusive: true` it creates only where nothing is; the same content again is `ok`, other content
  `refused(exists)` [now, `:131-132`].
- **[new] `expected_version`:** write only if the file's version is that one; `null` means "only if absent". A
  conditional change, §3.4. Only where `abilities.conditional`; otherwise `refused(unsupported)`.
- [new] the answer carries the new `version` where the backend gives it.
- Refusals: `read_only`, `out_of_scope`, `exists`, [new] `version_conflict {version}` (the current version, or null
  if absent), `unsupported`, `unavailable` (only when nothing was sent or the storage said it did nothing).
- `uncertain` [new]: the storage was asked and gave no usable answer. Repeat: a plain write, **only where no other
  writer may change the path meanwhile** (a late first write would overwrite that change); an exclusive write, yes
  (it never replaces a file); a conditional write, yes only where `versions_return` is false (a late first call fails
  its condition), so **not** on the `filesystem` or `s3` backend (§4), and a `version_conflict` on the repeat says
  nothing about the first call (§6).

**`delete {path, expected_version?: Version}`** → `{deleted: bool}` [now, `ws/__init__.py:126-127`]

- Deletes a file, never a directory. `deleted: false` when nothing was there.
- [new] `expected_version`, as for `write`. Refusals as for `write`. Repeat: plain, only with no other writer of the
  path (a late delete removes a file written since); conditional, as for `write`.

**`mkdir {path}` [new, optional]** → `{created: bool}`. Only where `abilities.mkdir` (not on S3, which has no
directories); otherwise `refused(unsupported)`. Refusals: `read_only`, `out_of_scope`, `not_a_directory` (a file is
in the way). Repeat: yes.

**`move {from: Path, to: Path, expected_version?: Version, replace?: bool}` [new, optional]** → `{version?}`

- Only where `abilities.move == "atomic"` (a rename on one filesystem). S3 has none: a copy and a delete are two
  changes, and a crash between them leaves both. **No non-atomic `move` is offered in the first version** (decided
  27 December), on S3 or anywhere; a caller that wants one writes the new file and deletes the old as two calls.
- Without `replace`, refused `exists` when `to` exists. A conditional change when `expected_version` is given.
- Refusals: `read_only`, `out_of_scope` (either path), `not_found`, `exists`, `version_conflict {version}`,
  `unsupported`.

**`edit {path, expected_version: Version, edits: [Edit]}` [new, optional]** → `{version: Version}`

- Every `old` must match the file **as it was at `expected_version`** exactly once; no two matches overlap. The
  replacements are applied together to that original. No fuzzy matching, no whitespace folding.
- A conditional change (§3.4); only where `abilities.conditional`.
- Refusals, decided before anything is changed: `no_match {index}`, `ambiguous {index, count}`, `overlap {a, b}`,
  `version_conflict {version}` (the file is not at `expected_version`), `not_found`, `not_text`, `too_large`,
  `read_only`, `out_of_scope`, `unsupported`.
- `uncertain`: the outcome is not known (§3.4). Repeat: as a conditional `write`; usually the caller re-reads
  instead (§6).

**`narrow {prefix: Path, mode?: Mode}`** → `{ep}`, a new end transferred in the same commit [now, `ws/__init__.py:69-82`]

- Refusals: `beyond_scope` (prefix outside the caller's, or `rw` from an `r` end), `no_scope`. Local: no storage call.

**`derive {}`** → `{ep}` with the caller's scope [now, same lines]. Refusals: `no_scope`.

**`attach {prefix?: Path, mode: Mode, connection: "copy" | "direct", kinds: [str]}`** → `{attachment}` [new]. Defined
in [`attachment.md`](attachment.md) §3; `prefix` defaults to the end's.
[now, `ws/__init__.py:93-94`: no arguments; answers `{driver, resource, prefix, mode}` of the end's whole scope.]

**Files in parts: `write_part`, `write_end`, `write_status`, `write_cancel`** [now, `ws/parts.py`;
`docs/spec/programs.md` §10.1]. Unchanged by this design but one name. Refusals: `wrong_order`, `missing_part`,
`beyond_size`, `conflict` (another part was sent for that offset [now, `ws/parts.py:185`]; [new] `part_conflict`,
since `conflict` is kept for a reused key, README §6), `wrong_sha256`, `exists`, `ended`, `too_large`, `too_many_uploads`, `quota`, `not_a_file`,
`not_supported` [now, `ws/parts.py:137-207`]. All idempotent.

**Settling an unknown effect: `check_effect`, `record_resolution`, `resolver`** [now, shared Tool code,
`std/tool.py:224-285`; README §5], `reconcile` and `unsettled` [new, [`tool.md`](tool.md)]. Reads are `effect_free` in `describe.effects`: a recovered
read is closed with basis `no_effect`. A conditional change is closed by its proof (§3.4).

**Management [new]** (management end only; elsewhere `not_permitted`): `holders {limit?, cursor?}` → `{scopes:
[{prefix, mode, count}], next?}` (no ends shown); `uploads {limit?, cursor?}` → staged uploads with size and age, and
`cancel_upload {id}`; `close {}`, the normal ending (§7). No operation drops another holder's scope: Formal has no
scope revocation; a scope ends when its holder gives the end back.

### 3.3 Summary

| Operation | Changes storage | `repeat_safe` | `uncertain` possible |
|---|---|---|---|
| `describe`, `stat`, `read`, `list`, `glob`, `search` | no | yes | only in a `nonrepeatable` Workspace, after a lost Worker |
| `write`, `delete` (plain) | yes | only with no other writer of the path | [new] yes |
| exclusive `write`, `mkdir`, parts | yes | yes | [new] yes |
| `write`/`delete`/`move` with `expected_version`, `edit` | yes | yes only where versions never recur (not `filesystem`, not `s3`) | yes |
| `narrow`, `derive`, `attach`, management | no (state only) | yes | no |

### 3.4 Conditional changes [new]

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

**The file's content cannot prove that our change landed.** Someone else may have written the same text, or replaced
ours since. So the Workspace answers `happened` for an unknown conditional change only with **proof tied to the
request**:

- where `abilities.proof`, the request's `call_id` is stored with the new file; `check_effect` answers `happened`
  (basis `reconciled`) when the current file carries it;
- it answers `not_happened` (basis `reconciled`) only when it knows the change was never sent;
- otherwise the outcome stays `uncertain` until a resolver holder decides (README §5).

**Exact meaning.** `ok` means: at one moment the file was at `expected_version` (absent, for `null`) and this
request replaced it, with nothing written in between by any **covered** writer. It promises nothing against an
uncovered one. Covered (in `describe` and §4): Workspace Workers and `copy` attachment holders that follow
[`attachment.md`](attachment.md); on S3 every writer that uses conditions. **Not covered:** outside programs on a
filesystem (the lock is advisory), an unconditional S3 PUT, and the commands of a `direct` attachment, which write
without the lock. Where `versions_return` (both standard backends, §4), an old version can match `expected_version`
again, so `ok` can follow a change by another writer that brought the version text back.

**Fences (README §5).** A lost change is fenced only by a guarantee the backend states and its tests show:

- `version`: the file is at another version **and** the backend's versions never recur. Then a late first call fails
  its condition for good. A backend whose versions can recur gives no permanent `version` fence.
- `deadline`: the backend declares `effect_deadline_ms` and refuses a change started earlier than that once it has
  passed.

**What the standard backends can and cannot fence:**

- `filesystem`: **no fence.** Its version is made from the inode, times and size (Part II §5): a freed inode is
  reused, a time has a granularity and can be set, and a size repeats, so a version seen once can be given again to
  other content. It enforces no deadline either (a Worker writing the local disk has no outside party that refuses a
  late write). So no lost change on it is ever `fenced`, `inspected` or `superseded`; such an entry closes only by the
  proof tag (`happened`), by the ledger (`not_happened`, never sent) or by a resolver holder's decision on that
  evidence (README §5), and until then it stays and counts against the bound.
- `s3`: **no fence.** An ETag can recur (the same bytes give the same ETag), and the store enforces no deadline for
  an in-flight PUT. Same consequence.
- a Worker's own driver: only the fences it declares and its tests show.

**Superseding (README §5, decided 27 December).** A later call closes a lost one as `superseded {by}` only when all
hold: the first call is fenced; the later call came through the **same end**, on the same path within the same
scope; its answer shows the requested effect achieved; and this specification says superseding is safe for the
operation. It says so only for: a plain or exclusive `write` whose later call is the same request answered `ok`
(the file then holds the requested content as written by that call); a `delete` whose later call is the same request
answered `ok`; and `mkdir`. **Never** for a conditional `write`/`delete`, `move` or `edit`: a re-sent conditional
change fails its condition and a rebuilt one is another change, so neither shows the first request's effect. On the
standard backends nothing is fenced, so nothing is superseded there.

**Inspection.** A caller's inspection of a file closes nothing on the standard backends (no fence), and elsewhere
closes a call only while it is fenced and only with evidence that decides the call's contractual effect (the proof
tag, for instance); a file that merely looks unchanged, or holds the requested text, is not such evidence: someone
else may have written it.

**Effect class.** A Workspace that offers conditional changes is `nonrepeatable` (§3.1); a read cut off by a lost
Worker is answered `uncertain`, read again under a new key, and closed with basis `no_effect`. An `idempotent` Workspace
refuses `expected_version`, `move` with it and `edit` with `unsupported`. **Before any is offered,** each backend's
statements (Part II §5) are verified by its own tests.

## 4. Capabilities

`describe` (§3.2) reports them. What differs by backend:

| | `filesystem` [now] | `s3` [now] | a Worker's own driver |
|---|---|---|---|
| `versions` | yes | yes (ETag) | as declared |
| `versions_return` | yes: inode, times and size can recur (§3.4) | yes | as declared |
| fences (`describe.effects.fences`) | none (§3.4) | none (§3.4) | only those declared and tested |
| ranged reads | yes | yes | optional [now, `ws/backend.py:49-52`] |
| `conditional`, `proof` | [new] yes; `proof` only where the filesystem has extended attributes | [new] yes | as declared |
| conditional delete | [new] yes | [new] only where the store honours `If-Match` on DELETE; else `unsupported` | as declared |
| conditional changes cover | [new] Workspace Workers and `copy` holders; not outside programs or `direct` commands | [new] every writer that uses conditions | as declared |
| `mkdir` | [new] yes | no | as declared |
| `move` | [new] `atomic` within one filesystem | `none`: not offered (a copy and a delete are two changes) | as declared |
| `parts` | yes | yes (one PUT, at most 5 GiB) [now, `ws/s3.py:205-222`] | only with `place` [now, `ws/parts.py:143-144`] |
| links | never followed; a link on the way is `out_of_scope` [now, `ws/storage.py:5-10`] | none | must refuse a physical target outside the scope [now, `ws/backend.py:1-6`] |
| `search` | [new] yes | [new] only where the deployment's store offers a search (declared); else `unsupported` | optional |

## 5. Guarantees and limits

- **Atomic whole-file replace:** a reader sees the old file or the new one, never a mix [now, `ws/backend.py:9-12`].
- **Durable on `ok`:** a change answered `ok` survives a crash of the Worker and its host [now, `ws/backend.py:15-17`].
- **Per file, not across files:** an acknowledged change is seen by every later operation on that file, through any
  end or attachment (Formal's minimum `H_W`). No order across files is promised.
- **Plain `write` is last-writer-wins** [now, `docs/spec/programs.md` §10.0]. A write repeated after a failed
  commit, or after a restore, can overwrite a later write by another holder. Files a program's state depends on are
  written once with `exclusive: true` under a name made from their content.
- **Every list says when it was cut** [new]: `list`, `glob` and `search` answer `next` if and only if they were cut
  (README §7). A cursor is stable only in that the next page starts after the last name shown; it is no snapshot.
- **Hidden paths:** the resource's identity entry `/.entelia-resource` and the staging place `/.entelia/uploads`
  are no caller's path, whatever the scope [now, `ws/targets.py:50-56`].
- **Bounds:** one answer holds at most the content bound (about 1 MB) [now, `ws/__init__.py:144`]; parts: 256 MiB per
  file, twice that staged per scope, 16 uploads under way, 32 answers kept, abandoned uploads removed after 24 h
  [now, `ws/parts.py:43-62`]. The state holds the scopes and the record; at the state bound a request is left unread
  (deferred), never lost [now, `std/keyed.py:161-163`].
- **A restore leaves the storage ahead:** restoring the Engine takes back commits, not files [now, programs.md §10.0].
- **Lifetime and clean-up:** files stay in the storage until someone deletes them; the Workspace deletes none.
  A scope goes when its channel is closed; a recorded answer when its key is released or its end given back; staged
  parts of an upload untouched for 24 h are removed [now, `ws/parts.py:43-62`]. An unsettled entry, an upload still
  being written and a call in flight are never dropped. The Workspace lives as long as the system may (it holds no
  Worker while idle); its normal ending is `close` through the management end (§7).
- **Trust boundary:** the scope check is the Workspace Worker's own code (Formal `H_scope`): its storage
  configuration reaches the whole resource. The limit between scopes is therefore a **trusted-Worker limit**, kept by
  trusted Workspace Workers, and is named as such, never as isolation: no storage or physical boundary enforces it;
  the backend only refuses a physical target outside the prefix it is given [now, `ws/backend.py:1-6`]. The
  filesystem writers' lock is advisory [now, `ws/storage.py:18-22`]. (Allowed by the owner's decision of 27 December,
  C4, as long as it is named apart from physical isolation.)

## 6. Failure and recovery, as the caller sees it

| Answer | Meaning | What to do |
|---|---|---|
| `ok` | done, this is the result | go on |
| `refused(no_scope)` | this end carries no scope | ask the holder of a scope for `narrow` or `derive` |
| `refused(out_of_scope …)` | the path is outside the end's prefix; the prefix is named | correct the path |
| `refused(read_only)` | an `r` end | ask for an `rw` end, or do not write |
| `refused(not_found)`, `exists`, `not_a_directory`, `not_text`, `too_large` | as named; nothing changed | correct the request; read in parts for `too_large` |
| `refused(version_conflict {version})` | a conditional change found another version; nothing changed | read again, rebuild the change, send it under a new key |
| `refused(no_match | ambiguous | overlap)` | an `edit` that cannot apply; nothing changed | read again, make each `old` unique |
| `refused(unavailable)` | nothing was sent, or the storage said it did nothing | send again later, a new key is fine |
| `refused(unsupported)` | this Workspace or backend does not offer it | see `describe` |
| `uncertain {call_id?}` | a change may or may not have landed | keep the `call_id`. Ask `check_effect`: a conditional change answers `happened` where the file carries the proof. Looking at the file decides nothing by itself (§3.4, *Inspection*). Send again under a new key only where the operation is repeat-safe for you (§3.3); a later `ok` does **not** settle the first call: its entry closes by evidence, or as `superseded {by}` under all the conditions of §3.4 (never on the standard backends, which give no fence), and otherwise stays and is listed by `unsettled` (README §5) |
| `uncertain` on a read (only in a `nonrepeatable` Workspace) | the read was cut off by a lost Worker | read again under a new key; the first entry closes with basis `no_effect` (a read changes nothing) |

## 7. Endpoint rules

- **Lending:** `narrow` and `derive` duplicate the caller's channel and transfer the new end in the commit of the
  `ok` [now, `ws/__init__.py:80-82`]. The answer's `ep` names it.
- **Giving back:** a holder gives an end back by transferring it over itself. The Workspace then holds both ends,
  closes the channel and drops its scope [now, `std/keyed.py:268-281`, `ws/__init__.py:84-86`]. Settled results of
  that end go with it; an unsettled one stays (README §5).
- **Passing on:** whoever holds a scoped end may transfer it; the receiver gets exactly that scope. To keep one's
  own access, `derive` first.
- **What answers carry:** only `narrow`, `derive` and `resolver` answers carry an end. `attach` carries none.
- **Ending** [now: never ends]. [new] `close {}` through the management end: new calls are refused `ending`; calls in
  flight are answered; resolvers of unsettled entries are transferred to the management end's holder in the answer
  (README §5, item 5); then every scoped channel is given back and the executor terminates. Files are untouched.
  Ending words (README §6): only `close`; no `stop`, `Stop` or `dispose`.

## 8. Use with no Agent

```python
class NotesState(ServiceState):
    files: Endpoint | None = None   # a scoped Workspace end, given at creation

# in a transition: read, then change one line only if nobody changed the file meanwhile
self.call(ctx, s.files, {"op": "read", "path": "/users/a/notes.md"}, "read")
# ... in `answered`, with out["ok"]["text"] and out["ok"]["version"]:
self.call(ctx, s.files, {"op": "edit", "path": "/users/a/notes.md", "expected_version": version,
                         "edits": [{"old": "status: draft", "new": "status: final"}]}, "edit")
# ok {version} -> done;  refused(version_conflict) -> read again;  uncertain -> check_effect, or settle
```

`examples/compositions/analyst.py` is a full executor that uses a Workspace end and nothing else of SEL.

---

# Part II: internal design

## 1. State

`WorkspaceState` extends the shared Tool state (`ToolState`, `std/tool.py:61-65`; `RecordState`,
`std/record.py:37-41`; `ServiceState`, `std/keyed.py:53-60`).

| Field | Type | Set by | Meaning, invariant |
|---|---|---|---|
| `format` | int | type | 4 [now]; 5 with the [new] fields |
| `resource` | str | creator | the storage's identity, the same on every Worker [now, `ws/__init__.py:30`] |
| `driver` | str | creator | `filesystem`, `s3` or a Worker's own [now, `:31`] |
| `scopes` | list[`Scope {end, prefix, mode}`] | creator, `narrow`, `derive` | [now, `:32`]. Invariants: each `end` appears at most once [new: stated]; `prefix` is a normalized `Path`; `mode ∈ {r, rw}`; an entry exists only while its channel is open; a narrowed entry's scope was within its parent's when made |
| `effect_class` [new] | `"idempotent" \| "nonrepeatable"` | creator | never changes; `idempotent` only with the creator's one-writer-per-path statement |
| `conditional` [new] | bool = false | creator | offers conditional changes; requires `nonrepeatable` |
| `manage` [new] | Endpoint \| null | creator | the management end; never in `scopes` |
| `limits` [new] | `Limits` (Part I §3.2) | creator | never changes (F1) |
| `attach_excluded` [new] | list[str] = `["**/.entelia"]` | creator | paths that no attachment gives ([`attachment.md`](attachment.md) §3) |
| `record`, `work`, `low` | shared | — | the Tool record [now] |
| `resolvers`, `ledger_id`, `ledger_seq` | shared | — | [now] |
| `calls`, `links`, `answers`, `strays`, `next_key` | shared | — | the Workspace makes no calls of its own |

- **Initial states:** any `resource`, `driver`, `scopes` (the creator's), every other field at its default
  [now, `std/keyed.py:111-115`].
- **Rest:** `work` empty, no answers owed, no intent open. Rest holds no Worker.
- **Termination:** [now] none. [new] after `close` (Part I §7). Entries go as channels close and keys are released.
- **Bound:** the state limit (`bounds.state`) [now, `std/record.py:50`]; scopes are about 100 bytes each.
- **Not in state:** file contents, parts, versions. File parts are staged in the storage [now, `ws/parts.py:13-16`].

## 2. Handlers

| Message | Accept | Refuse (answered in a later transition) | Defer |
|---|---|---|---|
| `call {key, req}` | `req.op ∈ OPS`, room, not out of turn → `work` [now, `std/keyed.py:146-165`, `std/record.py:65-68`] | too large: `too_large`; unknown op: `unknown_op`; key below `low`: `released`; through a resolver end, beyond its rights: `not_permitted`, `unknown_call` [now, `std/tool.py:149-153`]; [new] malformed typed fields: `bad_request {field}`; [new] the end has no scope: `no_scope` | state full, the same call already waiting, or an earlier key of the same caller unread [now] |
| `reply` | — (the Workspace calls nobody) | counted in `strays` | — |
| `release {below}` | raises `low` and drops released settled entries [now, `std/record.py:70-81`] | malformed: `strays` | a call below `below` still waits |
| anything else | — | — | known protocol messages are deferred; others counted [now, `std/keyed.py:187-191`] |

[new] Typed checks in the handler: every operation has a request schema (§3); the handler refuses a malformed
request with `bad_request {field}` and a request through an end without a scope with `no_scope`, so neither
costs a commit.

## 3. Transitions

**One control state, `serve`** [now, `std/tool.py:156-173`], run whenever there is work:

1. send owed answers; commit what was read if large;
2. **recover** every `St.INTENT` an earlier activation left (a `nonrepeatable` Workspace only): local ones are done
   now, invocations are answered `uncertain` [now, `std/tool.py:360-367`];
3. **serve each call** in `work`, oldest first (reads may pass while the ledger cannot be used) [now, `:175-183`],
   one commit each;
4. settle effects the operator decided; drop released entries; give back finished resolvers; send `release` keys;
   close returned channels [now, `:169-173`].

**Serving one call.** Guard: the call is in `work`. `repeated` first: a recorded key is answered from the record
[now, `std/record.py:102-108`].

| Class path | Commits | Postcondition |
|---|---|---|
| local (`narrow`, `derive`, [new] `attach`, management) | one: entry, duplicate + transfer, reply [now, `ws/__init__.py:69-82`] | `scopes` has the new entry exactly when the answer is `ok` |
| `idempotent` (reads, plain changes) | one: invoke during the transition, then entry, `done`, reply [now, `std/tool.py:191-197`] | the record holds the answer sent |
| `idempotent`, backend `Unknown` on a change [new] | two: entry (`intent`) committed, then `uncertain` reply [mechanism now, `std/tool.py:194-196`] | `uncertain` only of a committed intent |
| `nonrepeatable` (every operation, reads included) [new] | two: intent with ledger reservation; then invoke once, `done` or `uncertain`, reply [now, `std/tool.py:199-216`] | never invoked by another activation |

**Operation guards and postconditions** (in `invoke`, after the scope check [now, `ws/__init__.py:88-106`]):

| Operation | Guard (else refused) | Backend call | Postcondition |
|---|---|---|---|
| `stat`, `read`, `list` | path normalized, within prefix, not hidden | `stat`, `read_version`/`read_range`, `list` | answer from one storage observation |
| `glob`, `search` [new] | pattern valid, within prefix | `glob`/`search` of the backend, or a bounded walk | `next` set exactly when a limit stopped it |
| `write`, `delete`, `mkdir` | `mode == rw` | `write`/`create`/`delete`/`mkdir` | on `ok`, durable |
| conditional change [new] | `mode == rw`, `conditional`, backend `conditional` | `replace_if`/`delete_if`/`move_if` with `call_id` | `ok` ⇔ backend `Done`; `version_conflict` ⇔ backend `Conflict`; else `uncertain` |
| `edit` [new] | as above; plus all edits match once, no overlap, against the file read at `expected_version` | read at version, compute, `replace_if(expected_version, new, call_id)` | the new file is the original with exactly those replacements |
| `attach` | prefix and mode within the end's; a common kind | none | an attachment for exactly the asked scope |

**Conditional changes, in a `nonrepeatable` Workspace [new]** (moved here from Part I §3.4, which keeps only what
the answers mean):

```
REQUESTED --bad request, no match, ambiguous, overlap, wrong version (checked before)--> refused
REQUESTED --valid--> INTENT_COMMITTED --> APPLYING --> DONE | CONFLICT | UNCERTAIN
```

- `REQUESTED → refused`: checks that need no change are made before the intent. A version check made here is
  advisory: the storage checks again in `APPLYING`.
- `INTENT_COMMITTED`: the intent is committed and reserved in the effect ledger (README §4).
- `APPLYING`: one conditional replace at the backend (`replace_if`, `delete_if`, `move_if`) with the call's `call_id`
  as `tag`.
- `DONE`: `ok {version}`. `CONFLICT`: `refused(version_conflict {version})`, only on the backend's `Conflict`.
  `UNCERTAIN`: anything else after `INTENT_COMMITTED`: `uncertain {call_id}`.
- **A Worker that finds an open intent never applies the change again** (H_NR). It answers `uncertain`.
- `reconcile` [new, the shared hook `std/tool.py:87`]: `happened` if `tag_of` the current file is the call's
  `call_id`; `not_happened` only if the ledger shows that the call was never reserved; `fenced` only on a backend
  whose versions never recur, when the file is at another version, or whose tested `effect_deadline_ms` has passed
  (reported in `check_effect.fenced`; a later call may then close it as `superseded` under Part I §3.4); otherwise
  `unknown`. On the `filesystem` and `s3` backends `fenced` is never reported. A read: `no_effect`.

**Choosing the class** (Part I §3.1, decided 27 December). Formal gives each Tool one class, the most demanding it
needs, and states that a Workspace with non-repeatable writes records an intent before each read too
(`spec/sel.md`, Tool); no per-operation class is added. The cost of `nonrepeatable`: one more commit for every
`read`, `stat`, `list` and `search`. The class follows the backend's verified statements (§5), in this order:

1. verify each backend's statements with its own tests: conditional replace and delete, who is covered, whether
   versions recur, proof, `effect_deadline_ms`, deduplication by `call_id`;
2. the creator commits `idempotent` only with the one-writer statement, `deduplicated` only on a backend whose
   deduplication test passes (neither standard backend), otherwise `nonrepeatable`;
3. today's fixed `idempotent` [now] stays a gap wherever paths are shared.

No separate edit executor and no Formal change are needed.

**`edit` in detail [new].**

| Step | Where | Guard | Sends | Commit | Postcondition |
|---|---|---|---|---|---|
| check | handler | typed fields, `edits` non-empty, `rw`, `conditional` | — | — | else refused in the next transition |
| intent | transition 1 | not repeated; fewer than 64 unsettled effects of this end | — | intent + ledger reservation | from here it may have happened |
| apply | same activation | activation live; reservation won | — | — | backend read at `expected_version`; if the version differs: `Conflict`, nothing written; else the matches are computed against those bytes; `no_match`/`ambiguous`/`overlap` → `Rejected`, nothing written; else `replace_if` |
| settle | transition 2 | — | reply | `done` | `ok {version}`, `refused(version_conflict {version})` on `Conflict`, or another `refused(...)`; on any exception or unknown answer: `uncertain {call_id}` |

Which runs when several could: calls are served oldest first, one commit each; two edits of one file from two
callers are applied in that order, and the second sees the first's version and is refused `version_conflict` unless
it expected the new version.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `scopes[].end` | our end of each scoped channel | the other end, by the creator, `narrow` or `derive` | when the holder transfers its end back: the channel is closed, the entry dropped |
| `resolvers` keys | our end of each resolver channel | the other end, by `resolver` | to its holder once its calls are settled [now, `std/tool.py:287-293`] |
| `work[].via`, `record[].job.via` | the caller's channel | — | kept while an entry needs it (`needs`) [now, `std/record.py:61-63`] |

## 5. Backend contract

**[now] `StorageBackend`** (`ws/backend.py:44-76`): `read_bytes`, `read_range` (optional), `read`, `write`,
`create`, `list`, `stat`, `delete`; optional `read_version`, `place`, `tree`, `remove`. Every call carries the
scope prefix the program checked; the backend refuses a physical target outside it, without a separate check
before the use [now, `ws/backend.py:1-6`]. Failures: `OutOfScope`; `Unavailable` ("may or may not have happened")
[now, `ws/backend.py:34-41`].

**[new] Failure kinds** (README §3). `Unavailable` is split:

| Backend raises | Meaning | Read answers | Change answers |
|---|---|---|---|
| `NotSent` | nothing reached the storage (no connection, local refusal) | `refused(unavailable)` | `refused(unavailable)` |
| `Rejected(kind)` | the storage answered that it did nothing (4xx, `ENOSPC` before the rename, precondition failed) | `refused(kind)` | `refused(kind)`; `Conflict(version)` for a failed condition, answered `version_conflict {version}` |
| `Unknown` | sent, no usable answer (timeout, 5xx after the body, crash) | `refused(unavailable)` | `uncertain` |
| any other exception | counted as `Unknown` | | |

**[new] Optional operations, each declared in `abilities`:**

- `replace_if(resource, prefix, path, expected: Version | None, data, tag: str) → Done(version) | Conflict(current)`:
  writes only if the file is at `expected` (`None`: absent); stores `tag` as proof when `proof`.
- `delete_if(resource, prefix, path, expected, tag) → Done | Conflict(current)`.
- `move_if(resource, prefix, src, dst, expected, replace, tag) → Done(version) | Conflict | Exists`, only if atomic.
- `tag_of(resource, prefix, path) → str | None`: the proof stored with the current file.
- `mkdir`, `glob(pattern, limit, after)`, `search(query, …, limit, after, byte_budget)`.

**What each backend states for conditional changes** (moved from Part I §3.4; reported in `abilities`):

| Statement | Filesystem | S3 |
|---|---|---|
| conditional replace | the writers' lock: an exclusive `flock` on the file's directory, compare, replace [now for Sandbox write-back, `packages/sandbox/src/entelia_sandbox/attachment.py:144-163`] | `If-Match` on the ETag, `If-None-Match: *` for absent [now for Sandbox write-back, `attachment.py:245-260`] |
| conditional delete | under the same lock | only where the store honours `If-Match` on DELETE (`conditional_delete`); else `unsupported` [now, `attachment.py:262-278`] |
| who is covered | Workspace Workers and attachment holders that follow [`attachment.md`](attachment.md); **not** outside programs: the lock is advisory [now, `ws/storage.py:18-22`] | every writer that uses conditions; an unconditional PUT by anyone is not covered |
| proof per request | extended attribute `user.entelia.call` [new]; none where the filesystem has no xattrs (says so) | object metadata `entelia-call` [new] |
| can a version return | **yes**: the version is made from inode, times and size [now, `ws/storage.py:93-95`]; an inode is reused after a delete, times have a granularity and can be set, sizes repeat, so the same version can be given to other content. No permanent `version` fence | yes: the same bytes can give the same ETag, so an old version may match again. No permanent `version` fence |
| deadline | none: no outside party refuses a late local write; `effect_deadline_ms: None` | none for an in-flight PUT; `effect_deadline_ms: None` |
| deduplication by `call_id` | no | no |

**Declared facts** (a class attribute of the backend): `versions_return: bool` (true wherever a version text can
recur, for any reason), `proof: bool`, `covers: "workspace_and_attachments" | "conditional_writers"`,
`effect_deadline_ms: int | None` (after it a started change can no longer land; `None`: no such promise),
`deduplicates: bool` (a plain change repeated with the same `call_id` does nothing more).

**Tests at three levels** (C.10): the common contract for every backend [now, `tests/test_storage_contract.py`];
each optional ability only where declared; each backend's own statements (a version that returns on S3; the lock
not covering outside programs or `direct` commands; concurrent conditional writers on one file; a late write after
`effect_deadline_ms` refused). Each kills a Worker between the backend call and the commit. **No declared fact is
used by the Workspace until its test passes on that backend** (A3).

## 6. Worker realization

**`idempotent` Workspace** [now]: the backend is called during the transition that reads the call; result and reply
are one commit.

| Worker lost | Then |
|---|---|
| before the backend call | the call is still in the journal unread-by-commit; the next activation serves it |
| after the backend call, before the commit | the next activation calls again: harmless for reads; an exclusive write answers `ok` when the content is the same [now, `ws/storage.py:209-211`]; a plain write or delete is repeated, which **overwrites any change another writer made in between**: correct only under the one-writer statement of Part I §3.1 [gap today] |
| [new] backend `Unknown` on a change | intent committed, `uncertain` sent; the caller settles it (Part I §6) |

**`nonrepeatable` Workspace** [new]:

| Worker lost | Then |
|---|---|
| before the intent commit | nothing happened; the next activation serves the call from the start |
| after the intent commit, before the ledger reservation | the next activation closes the reservation and answers `uncertain`; `reconcile` can say `not_happened` (never reserved) |
| after the reservation, before or during `replace_if` | `uncertain`; `reconcile`: `happened` if the file carries the `call_id`; `fenced` only if it is at another version on a backend whose versions never recur (never on `filesystem` or `s3`); else `unknown` |
| after `replace_if` returned, before the result commit | `uncertain`; `reconcile`: `happened` by the tag; if the file was replaced since, `fenced` or `unknown` as above |
| a plain write, after its intent | `uncertain`; never repeated by the Workspace; closed by evidence, or `superseded` under Part I §3.4 once fenced (a tested `effect_deadline_ms` passed, where declared; never on `filesystem` or `s3`) |
| after the result commit | the recorded answer is sent again |
| a read, after its intent | `uncertain`; the caller reads again under a new key; the first entry closes with `no_effect` (Formal's stated cost) |

## 7. Traces

Each line is one commit of the Workspace (W) or of a caller (C).

1. **Normal read.** C: `call {1, read /u/a/x}`. W: invoke `read_version`; `done`; `reply ok {text, version}`.
2. **Narrow.** C: `call {2, narrow /u/a/sub r}`. W: duplicate the channel, record `Scope(new, /u/a/sub, r)`, transfer
   the new end, `reply ok {ep}`.
3. **Refused.** C: `call {3, write /u/b/y}` through an end scoped `/u/a`. W: `reply refused(out_of_scope: … within
   /u/a)`; the storage was not touched.
4. **No scope.** C looked the Workspace up in a Registry and calls `stat`. W: `refused(no_scope)`.
5. **Edit, normal** [new]. C: `call {4, edit /u/a/n.md v7 [...]}`. W1: intent, reserved. W1 (same activation):
   `replace_if(v7)` → `Done(v8)`; `done`; `reply ok {version: v8}`.
6. **Edit, conflict** [new]. As 5, but another writer made v8 first. W1: `replace_if(v7)` → `Conflict(v8)`; `reply
   refused(version_conflict {version: v8})`. C reads again and sends a new edit under key 5.
7. **Edit, Worker lost after the write** [new]. W1: intent; `replace_if` → `Done(v8)`; lost. W2: finds the intent;
   ledger `unsettled`; `reply uncertain {call_id}`. C: `check_effect` → `reconcile` finds `user.entelia.call =
   call_id` → `happened`; C records `happened`; the entry is `done`.
8. **Write, storage gave no answer** [new]. W: `write` raises `Unknown`; commit the entry; `reply uncertain`. C is
   the path's only writer, so it sends the same write again through the same end under a new key; `ok`. The first
   entry stays unsettled (listed by `unsettled`). On a backend with a tested `effect_deadline_ms`, once it has passed
   (fenced), C closes it as `superseded {by}` (Part I §3.4). On `filesystem` and `s3` (no fence) it stays until C
   decides it from evidence about that call (README §5).
9. **End given back.** C transfers its end over itself. W: holds both ends; `close`; drops the scope and its settled
   entries.

## 8. [now] versus [new]

| # | Today | Proposed |
|---|---|---|
| 1 | `refused(unavailable)` for a write or delete that may have landed (`ws/__init__.py:105-106`, `ws/backend.py:38-41`) | backend `NotSent`/`Rejected`/`Unknown`; `uncertain` for a change after `Unknown` |
| 2 | `list` refused `too_large` past one answer (`ws/__init__.py:116-117`) | paged: `{limit?, cursor?}` → `next` iff cut (README §7) |
| 3 | no `describe`, `glob`, `search`, line reads | added (§3.2); `describe` carries `effects` and `ops[op].revision` |
| 4 | `version` is only an observation; no compare-and-set (programs.md §10.0) | `expected_version`, `edit`, `move`, `mkdir`, where declared |
| 5 | one class, `idempotent`, fixed in the type (`ws/__init__.py:41`), though paths are shared | `class_of` from the committed `effect_class` [`std/tool.py:121-123` exists], chosen by the backend's verified statements; `idempotent` only with the one-writer statement |
| 6 | non-UTF-8 text answers `not_found` (`ws/__init__.py:175-176`) | `not_text` |
| 7 | `attach` takes no arguments and answers `{driver, resource, prefix, mode}` (`ws/__init__.py:93-94`); it goes through `invoke` and the ledger | `attach {prefix?, mode, connection, kinds}` answering a typed attachment; local ([`attachment.md`](attachment.md)) |
| 8 | the `.entelia` exclusion for direct access is in the Sandbox's code (`packages/sandbox/src/entelia_sandbox/attachment.py:57-62`) | the issuer states it: `attach_excluded`, carried in the attachment |
| 9 | refusals carry free text after the reason (`out_of_scope: path must be absolute, within …`) | reason name first, then a typed detail field |
| 10 | the package description lists only `read`, `list`, `stat`, `write`, `delete` (`ws/entelia.yaml:11-28`) | every operation, with its schema and class, as reference information; the runtime `describe` decides what is offered (decided 27 December, D) |
| 11 | no request proof stored with a file | `tag` with each conditional change, where `proof` |
| 12 | `bad_request` and `no_scope` decided in a transition, after a commit of the call | in the handler |
| 13 | a part sent twice for one offset is `refused(conflict: …)` (`ws/parts.py:185`) | `part_conflict`; `conflict` only for a reused key (README §6) |
| 14 | no management end; the Workspace never ends | `manage` end: `holders`, `uploads`, `cancel_upload`, `close` |
| 15 | limits are Worker configuration (`ws/__init__.py:144`) | committed `limits` (F1) |

## 9. Tests that prove it

- **Each handler:** every refusal reason; deferral when full; same call while waiting; released key.
- **Each transition:** guard and postcondition per operation; `narrow` refused beyond scope; scope dropped on close;
  answers in any order across several callers.
- **Backend levels:** the common contract; `conditional`, `proof`, `move`, `search` only where declared; S3's
  returning version; a filesystem version given again to other content (a file deleted and another written with the
  same size and time, reusing the inode), so the backend declares `versions_return`; no `fenced` and no `superseded`
  on either standard backend; the lock not covering an outside writer.
- **No `refused` hides an effect:** each backend is made to fail before, during and after a change; the answer is
  checked against the storage.
- **Edit:** `no_match`, `ambiguous`, `overlap`, `version_conflict`; two writers on one file; a Worker lost at each row of §6.
- **Concurrent writers:** a plain write lost and re-sent while another writer changes the path; the test shows the
  overwrite in an `idempotent` Workspace and no overwrite through conditional changes.
- **Lifetime:** many scopes made and given back, many keys released, abandoned uploads: the state returns to its
  size at rest; unsettled entries survive `close` only as transferred resolvers.
- **Isolation:**
  - an outside executor written from Part I alone reads, lists and edits with only a scoped end;
  - the Workspace's internal state is changed (for example `scopes` as a map, `conditional` added) with no change in
    any caller's code or tests;
  - an independently written implementation of this contract (an in-memory Workspace) is swapped in for the
    analyst composition with no caller change;
  - used with no Registry, Provider or Agent (`tests/test_compositions.py` builds it directly [now]);
  - the backend fails or the Worker restarts, and the caller handles it through the answers of §6 only.

---

## Open questions

None left by the 27 December decisions (the class follows the backend's verified guarantees, Part I §3.1; no
non-atomic `move` in the first version, Part I §3.2).

## Gaps found in the code

- `refused(unavailable)` after a write or delete that may have landed (`ws/__init__.py:105-106`): breaks README §2.
- `delete` on S3 is a `stat` then a `delete_object` (`ws/s3.py:193-201`): a file replaced in between is deleted.
- The S3 client retries up to 3 times inside one call (`ws/s3.py:82`): a timed-out PUT may land twice; harmless for a
  plain write, wrong for a future conditional one (the retry would see a failed condition).
- `list` and `stat` on S3 are separate requests from `read`; a `read` takes the size from a `stat` and the bytes
  from a later GET (`ws/s3.py:109-121`); the version comes from the GET, so it is consistent, but `size` may be stale.
- The package description (`ws/entelia.yaml`) omits `narrow`, `derive`, `attach` and the parts operations. A
  manifest's operations are reference information only (decided 27 December, D): a caller learns what is offered from
  the runtime `describe`, so the omission misleads readers but decides nothing.
- No invariant forbids two `scopes` entries for one end; `scope()` takes the first (`ws/__init__.py:65-67`).
- The class is `idempotent` (`ws/__init__.py:41`) though several holders may share a path: a Worker lost after a
  plain write repeats it and can overwrite another writer's later change.
- The filesystem version is made from inode, times and size (`ws/storage.py:93-95`), and these can recur; nothing in
  the code may treat a changed version as a permanent fence.
