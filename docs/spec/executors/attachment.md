# Attachment: how a direct-access executor uses a Workspace scope

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)), [`workspace.md`](workspace.md) and [`sandbox.md`](sandbox.md). **[now]** is `entelia-sel`
`2534320` (its file and line references are under "[now] versus [new]"); **[new]** is proposed. Formal: "Attachment and Sandbox" and `H_K` in
`entelia-formal/spec/sel.md`; nothing here changes Formal or the Engine.

This file is a contract between two roles, not an executor (README §8: Part I only, plus what each side must hold). It
is written so that each side can be built, tested and replaced from it alone:

- the **issuer**: an executor that answers `attach` (the standard Workspace, or any other implementation of
  [`workspace.md`](workspace.md) Part I);
- the **holder**: an executor whose own implementation touches the storage directly (the standard Sandbox, or any
  other).

**Neither side depends on the other's storage internals.** The issuer never presumes a holder exists and keeps
nothing about one. The holder depends only on the `attach` answer and on the published rules of an attachment
**kind** (§4.3), never on the issuer's state, backend class, staging layout, configuration format or code. How each
side realizes its part is in its own Part II: [`workspace.md`](workspace.md) II (issuer), [`sandbox.md`](sandbox.md)
II (holder).

Paths in references (after Part I): `ws/` is `packages/workspace/src/entelia_workspace/`, `sb/` is
`packages/sandbox/src/entelia_sandbox/`.

---

# Part I: public contract

## 1. Purpose

- **What it is.** A holder that holds a scoped Workspace end asks for an **attachment**: a typed statement of which
  storage, which scope, which mode, and which rules the holder must follow when it reaches that storage itself.
  Formal `H_K`: every credential with which a holder configures its implementation was read in an `ok` answer to
  `attach` through an end it owned; for a scoped credential, what is read there is its opaque reference (§4.2), and
  the credential is obtained only through that reference.
- **What it is not.**
  - **Never a secret** (decided 27 December, C5; Formal `H_cred`): no real credential is in an attachment, a commit,
    the journal or a message, however short-lived. [now] the holder's own Worker configuration reaches the storage;
    the attachment names what part of it the holder may touch.
  - Not an endpoint: no end travels in an attachment.
  - Not a lock, a lease or a subscription: it promises nothing about later changes by others.
  - Not revocable: Formal has no revocation of credentials; a restore does not withdraw one already used.
- **Who uses it.** A Sandbox in `r` or `rw` mode. A standalone Sandbox never attaches. A Workspace with no holder
  works the same as one with many.

## 2. Endpoint

- **The holder asks through a scoped Workspace end it owns,** obtained only by transfer (Formal: "receives scoped
  Workspace access only by transfer after its handover"): the holder's creator puts it in the initial state, or the
  holder's management end transfers it with `bind` ([`sandbox.md`](sandbox.md) §4.2).
- **No end moves in an attachment.** The holder keeps its Workspace end for its whole life, never passes it on, and
  gives it back only at its own end. [new] When its `bind` is refused, it sends the end at once back to the requester
  that transferred it, over the end the `bind` came through (decision B6 of 28 December, [`sandbox.md`](sandbox.md)
  §4.2).

## 3. Authority

- **The attachment's scope is within the asking end's scope:** never a wider prefix, never `rw` from an `r` end [now
  for the whole scope; new for a narrower one].
- **Holder modes, fixed for the holder's whole life:**

| Holder mode | Attaches | May write to the storage |
|---|---|---|
| `standalone` | never | no |
| `r` | yes, asks `mode: r` | no: never written back; `direct` mounts read-only |
| `rw` | yes, asks `mode: rw` | yes, by the kind's conditional rules (§4.3) |

- **The holder asks with its own mode,** so the attachment's mode is exactly the holder's. An `rw` holder whose end
  is `r` is refused `beyond_scope`, and the holder refuses its command: **a failed attachment is a refusal, never a
  standalone run** [now].
- **The trust boundary.** An attachment **without** a scoped credential is a promise kept by the holder's own Worker
  code: that Worker's storage configuration reaches the whole resource, and only its code keeps to the scope, the
  mode and the excluded paths (`H_K`). That is a **trusted-Worker limit** (README §7), named `enforced: holder`,
  never isolation; allowed, on a filesystem in production too (decided 27 December, C4). Two other limits are kept
  apart from it:
  - a runtime the holder's backend isolates (`H_S`) limits what the holder's **commands** reach (with `direct`, the
    mount; read-only for `r`); it does not limit the holder's Worker, which in `copy` still reaches the whole
    resource;
  - only a scoped credential (§4.2) makes the **storage** refuse the holder's Worker outside the scope, on every path
    (`enforced: storage`). That limit is the credential's, not the holder's [new] (decision D4 of 28 December): the
    storage refuses whoever uses the credential outside its resource, scope and mode, but the reference names no
    holder, so any Worker of the deployment's trusted Worker set that has the reference text can redeem it until
    `expires` (§4.2). `enforced: storage` is therefore **never holder-only isolation**: it does not keep one holder's
    files from another trusted Worker that obtains the reference.
  - **A holder Worker that can reach the whole storage by its own configuration** and keeps to the scope by its own
    code is a trusted-Worker limit even when the attachment carries a credential [new]: the storage enforces nothing
    against that Worker's other configuration. Such a holder treats the attachment as `enforced: holder` and states so
    in its own description; `enforced: storage` holds for a holder only when its Worker reaches the resource through the
    redeemed credential alone.

## 4. Operations

### 4.1 `attach`

**Request [new]:** `attach {prefix?: Path, mode: "r" | "rw", connection: "copy" | "direct", kinds: [str]}`

- `prefix`: default the end's prefix; must be within it; a holder that needs less asks for less (Formal
  `attach(σ')`). `kinds`: what the holder can use, best first.

**Answer [new]:** `ok {attachment: Attachment}`

| Field | Type | Meaning |
|---|---|---|
| `kind` | str | one of the asked `kinds`, chosen by the issuer (§4.3) |
| `connection` | `"copy" \| "direct"` | as asked |
| `resource` | str | the storage's identity; the holder reaches it by its own configuration under this name |
| `scope` | `{prefix: Path, mode: Mode}` | exactly what the holder may touch |
| `excluded` | [str] | patterns relative to the resource root that the holder must neither read, copy in, show, nor write: at least the issuer's own paths, and `**/.entelia` |
| `versions_return` | bool | whether a version can match again; true for both kinds of §4.3 |
| `conditional` | `{replace: bool, delete: bool}` | which conditional changes the storage supports for holders |
| `proof` | bool | whether a change can carry a request tag (§6) |
| `credential` | `{ref: str, expires} \| null` | [new, where the backend can] an **opaque reference** to a short-lived credential that the storage itself limits to `scope` (S3: STS session policy on the prefix, read-only for `r`) |
| `enforced` | `"storage" \| "holder"` | `storage` only with `credential`; otherwise a trusted-Worker limit (§3) |

[now] `ok {driver, resource, prefix, mode}` for the end's whole scope; the holder treats
`driver` as the kind and applies the exclusions and rules from its own code.

### 4.2 The credential reference [new] (decided 27 December, C5)

**Who mints it: the issuer, while it answers `attach`, with no outside call.** Where its backend offers scoped
credentials, the issuer's Worker makes the reference from what the answer states (`resource`, `scope`, mode,
`expires`) and the issuer's own identity, sealed with a minting key from that Worker's own configuration (never in a
request, a commit or an answer), so that the credential service can tell a reference this issuer made from any
other text. `expires` is fixed by the issuer's stated credential lifetime when the answer is made; the reference is
part of the recorded answer and is never made again for that call. The issuer keeps nothing else about it (§1).

**No holder id** [new] (decision D4 of 28 December). The reference does not name the holder: the issuer does not know
who holds the asking end, a name the holder gave in `attach` would be unverifiable, and an outside registration at
minting would make `attach` non-local. What is checked instead, at every redemption, by the credential service (§9):
the seal (a reference this issuer made, with a key the deployment accepts), the **resource**, the **scope** (prefix and
mode), the **expiry** (`expires` not passed), and that the redeeming Worker identity is in the deployment's **trusted
Worker set** for holders. A reference failing any check gets nothing. Within those checks the reference is a bearer
reference: it binds what may be reached and until when, not who reaches it.

**The trust zone is stated** [new]. Each deployment that offers credentials names its trust zone: the issuers whose
minting keys its credential service accepts, the Worker identities admitted as holders' hosts, and the reference
lifetime. Every Worker in that set is trusted to redeem only references it was given and to keep the credential in its
own memory; a reference copied to another Worker of the set is redeemed there. This is stated as a trusted-Worker
limit (README §7) and never described as holder-only isolation.

The holder's Worker redeems `credential.ref` out of band, with its own Worker identity from its configuration, at the
credential service the deployment names (§9), and receives the real short-lived credential there. That credential
lives only in the redeeming Worker's memory: never in a request, a commit, or a runtime's `env` by request. The
reference names its resource, scope, mode and expiry (also in the answer); it is redeemable only by a Worker that
the deployment admits as a holder's host, and only for that scope. A reference is renewed by asking `attach` again; a reference for another
principal or scope is another attachment.

### 4.3 Attachment kinds and connections

**A kind is a published set of rules** that an issuer offers and a holder implements. Each side implements the rules,
not the other's code. Two kinds are defined [new: their rules exist today, spread over the issuer's
and the holder's code].

**`filesystem/v1`:**

1. **Reaching it.** The holder's Worker binds `resource` to a directory by its own configuration, in a form the holder
   defines (the issuer's configuration format is not part of the kind) [now: the holder reads the issuer's
   `storage` key].
2. **Identity.** The directory's root holds `.entelia-resource`, JSON `{"resource": name}`. The holder checks
   `name == resource` before first use, and refuses otherwise [now].
3. **Confinement.** `prefix` is resolved under the root; its real path must stay inside the root
   [now]. Inside the scope, links are never followed: copied as links in `copy`
   [now], and only regular files are synchronised [now].
4. **Excluded paths** are never copied in, counted, listed, mounted visibly or written [now for `.entelia` and the
   identity entry].
5. **Conditional replace.** Take an exclusive `flock` on the file's directory, opened without following a link;
   compare the current content (or version) with the allowed ones; write to a temporary name in that directory;
   `fsync`; `rename`; `fsync` the directory; release [now]. Temporary names start with `.` and end with `.part`; an issuer hides them from its
   callers [now].
6. **Conditional delete:** the same lock, compare, `unlink`, `fsync` the directory [now].
7. **Proof** [new]: the extended attribute `user.entelia.call` set on the temporary file before the rename.
8. **Versions can recur** (inode, times and size can all repeat): no version gives a permanent fence; a write-back's
   conflict check compares content digests, not versions alone.

**`s3/v1`:**

1. **Reaching it.** The holder's Worker binds `resource` to an endpoint, bucket, optional root and region, and to its
   own access keys, by its own configuration [now: the issuer's `s3` key].
2. **Identity:** the object `<root>/.entelia-resource`, as for `filesystem/v1`.
3. **Confinement.** Keys are `<root>/<prefix>/<rel>`; a listed key whose `rel` is empty, absolute or has `.` or `..`
   parts is refused [now].
4. **Excluded paths**, as for `filesystem/v1`.
5. **Conditional replace:** `PUT` with `If-Match: <etag>` of the compared object, or `If-None-Match: *` when it was
   absent; `412` is a conflict [now].
6. **Conditional delete** only where the attachment says `conditional.delete`; otherwise the file is left and reported
   `not_deleted` [now].
7. **Proof** [new]: object metadata `entelia-call`.
8. **Versions can return** (the same bytes give the same ETag).

**Connections** (the issuer says which it allows; the holder's backend says which it can do):

| | `copy` [now, all three Sandbox backends] | `direct` [new] |
|---|---|---|
| how | the holder keeps its own copy and a manifest of what it last agreed with the storage; pull before each command, write back after it | the scope's directory or volume is mounted into the runtime |
| changes seen | by the holder at the next pull; by the storage after the write-back | at once, both ways |
| synchronised | yes, file by file, conditionally | nothing |
| conflict check | yes (§5) | none |
| `r` enforced by | never writing back (and by isolation, if any) | the mount itself; a holder that cannot mount read-only refuses `r` with `direct` |
| excluded paths | never copied | masked in the mount |
| issuer's conditional changes | atomic against the write-back | **not** atomic against commands; the attachment says `conditional: {replace: false, delete: false}` |
| where it runs | anywhere the holder reaches the storage | only where that storage is mounted |
| limit | the scope's size (the holder's `copy_bytes`) | the storage's |

## 5. Results

**Refusals** (nothing issued): `no_scope`; `beyond_scope` (prefix or mode wider than the end's);
`no_common_kind {offered: [str]}`; `connection_unsupported {offered: [str]}`; `bad_request {field}`; and the
issuer's common refusals ([`workspace.md`](workspace.md) §5). Never `uncertain`.

**What the holder's own caller sees** (the holder maps the issuer's answer; [`sandbox.md`](sandbox.md) §5):

- `attach` refused → the command is refused (`attach_failed`) [now]; an attachment the holder cannot use (kind not
  asked, mode not its own, identity, size, confinement, storage away) → refused `not_attachable {why}` **before the
  command runs** [now].
- **Copy, before a command (pull)** [now]: a file the storage changed since the manifest,
  where the holder's copy is unchanged, is pulled; a file changed on both sides is a **conflict**: the holder's copy is
  kept, the storage's not pulled, the conflict reported.
- **Copy, after a command (write-back, `rw` only)** [now]: each file the command changed
  is replaced conditionally, allowed if the storage still holds what the manifest says or already holds exactly the
  command's content (convergent; §6); a conflict keeps the storage's version and the holder's in its copy, reported; a
  store that cannot delete conditionally leaves the file and reports `not_deleted`; **a write-back that fails or
  cannot finish makes the command's answer `uncertain`** [now], the changes stay in the
  holder's copy, and the next write-back finishes them, conditionally [now].
- **Direct:** nothing is synchronised; no conflict and no change list.

## 6. Effects

- **`attach` itself:** no outside effect, no storage call [new: today it passes through the issuer's invocation path
  and ledger]. Repeat: yes. Issuing a credential reference changes nothing outside; redeeming it is the holder
  Worker's read at the credential service (a lost one is redeemed or asked again; the credential expires by itself).
- **One conditional method for both sides.** The issuer's conditional changes ([`workspace.md`](workspace.md) §6.3)
  and a holder's write-back use the same method of the kind (§4.3 items 5 and 6); that is what makes them atomic
  against each other.
- **Why a write-back may accept equal content and an `edit` may not.** A write-back promises convergence: "the
  storage ends with the command's content, or a conflict is reported"; if it already holds exactly that content, the
  promise is kept, whoever wrote it. An `edit` answer claims that this request made the change, and that needs proof.
- **`uncertain` on the holder's side:** the write-back is part of the holder's command or first `poll`, so any failure
  there makes that answer `uncertain`, never `refused`. A holder that offers `proof` [new] tags each write-back with
  its command's `call_id`.
- **Effect class:** the issuer's is its own; the holder's write-back does not depend on it (it is conditional at the
  storage) and belongs to the holder's own `nonrepeatable` class.
- **Stale marking, for a caller of the holder** [new; the Agent and any other caller]: after any `rw` command, files it
  read before are `stale`, unless the command's answer has `changes.complete: true`, when only the listed files are; a
  background command keeps every file it may touch `stale` until its `poll` answered `exited` or `cancelled`; with
  `direct`, `changes.complete` is always false; before a conditional change of a stale file, the caller reads it again,
  or sends the change with the version it has and handles `version_conflict`.

## 7. Concurrency

- **Neither side covers outside programs.** On a filesystem the lock is advisory: a program that writes into the
  directory without it is outside this contract [now]. With `direct`, the commands inside the
  runtime are such programs: an issuer's conditional change can race a command's plain write and lose it, and the
  issuer never claims otherwise (its `describe` names who is covered).
- A caller's plain `write` through the issuer is last-writer-wins also against holders; a holder's change is always
  conditional, so a file changed meanwhile is a conflict, never a lost update [now].
- An attachment the issuer issued may be in use at any later time, also after a restore (Formal).

## 8. Lifecycle

- **When the holder asks:** before **each** command or start that touches the files [now], and once at `bind` to check it [new]. So an end whose channel was closed, or an issuer that now
  refuses, stops new commands; nothing else revokes.
- **Lifetime and clean-up.** The issuer keeps nothing per attachment: the answer goes when its key is released. A
  holder's copy and manifest live with its runtime and go when the runtime is disposed. A credential and its
  reference end at `expires`; the holder asks again before each command, so none outlives the holder's use.

## 9. Limits

- **Excluded by default:** every attachment excludes the issuer's own paths and `**/.entelia` (each user's private
  folder, so also Skill scripts there). A creator may add paths, never remove these.
- **Sizes:** `copy` is limited by the holder's policy (`copy_bytes`); `direct` by the storage.
- **Credential service [new]** (only where an attachment carries `credential`): `redeem(ref, worker_identity) →
  credential | Rejected`. It checks, every time (decision D4 of 28 December): the reference's seal against the minting
  issuer's key (§4.2); the resource, the scope and mode, and `expires`, all as sealed; and that `worker_identity` is
  in the trusted Worker set of the deployment's stated trust zone. It never checks a holder id (none exists). The
  credential is limited by the storage to the reference's resource, scope and mode and ends at `expires`; the
  reference alone, from outside the trusted Worker set, gets nothing. Which keys and which Worker identities it accepts
  is the deployment's, stated as its trust zone (§4.2); nothing of the credential reaches the Engine.

## 10. Examples (no Agent)

A holder of its own, written from this file alone: an indexer that copies a scope into a search engine.

```python
# a state function: ask for an attachment through the scoped end it was given at creation
self.call(ctx, s.files, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["s3/v1", "filesystem/v1"]}, "attach")
# answered: ok {attachment: {kind: "s3/v1", resource: "r1", scope: {prefix: "/users/a/docs", mode: "r"},
#               excluded: ["/.entelia-resource", "/.entelia/**", "**/.entelia/**"], ...}}
# its Worker then lists and reads keys under the prefix by the s3/v1 rules, skipping excluded ones; it writes nothing.
```

The issuer needs nothing for this: `attach` is one of its operations for any holder.

---

# What each side must hold

## Issuer

| Must hold | Why | Standard realization |
|---|---|---|
| the scope of every end it serves | to check the asking end (§3) | `scopes` ([`workspace.md`](workspace.md) II §3) |
| its excluded paths and the kinds and connections its backend can offer | to build the answer (§4.1) | `attach_excluded`, `driver` |
| **nothing about attachments or holders** | §1: it never presumes a holder; no revocation | an issued attachment is only the recorded answer of its call, gone when its key is released |
| where it offers `credential`: its minting key and credential lifetime, outside any commit | to mint a reference (§4.2) | the Worker's own configuration |

- `attach` is answered from that state alone: within scope, a common kind, an allowed connection → `ok` with exactly
  the asked scope and the excluded list, and, where it offers `credential`, a reference minted as §4.2 says;
  otherwise one refusal of §5. No storage call and no other outside call; nothing else changes.
- **Its own writers** follow the kind's conditional method whenever it offers conditional changes; plain writes may
  be unconditional (last-writer-wins, stated).
- **Its guarantees to its own callers** ([`workspace.md`](workspace.md) §7) hold whether or not attachments exist.

## Holder

| Must hold | Why | Standard realization |
|---|---|---|
| its mode and connection, fixed | §3 | `mode`, `connection` ([`sandbox.md`](sandbox.md) II §3) |
| its one Workspace end, set once, never passed on | §2 | `ws` |
| per command waiting for its attachment: the command and the key of its `attach` call | to match the answer to the command | `attaching` |
| the attachment a command was run with, **committed together with that command's intent** | a recovering Worker knows what the command ran with | `Kept.given` |
| outside any commit: its copy and manifest (each file's digest as last agreed with the storage) | §4.3 `copy` | in the runtime |

- It checks each `ok` answer before use: the kind is one it asked, the mode is its own, the connection is the one it
  asked; otherwise `not_attachable {why}`.
- It implements each kind it asks for from §4.3 alone, with its own storage modules ([now] `FsScope`, `S3Scope`,
  `sb/attachment.py:70-278`): `prove(resource)` (identity), `files()` (regular files below the prefix, minus excluded,
  refusing names that leave the scope), `read(rel)`, `put_if(rel, allowed, data, tag?)` (`done` or `conflict`, durable
  on `done`), `delete_if(rel, allowed, tag?)` (`done`, `conflict` or `unsupported`). Failures: `Rejected` or
  `Unknown` before a command → refusal; `Unknown` after sending in a write-back → the command is `uncertain`.
- On a refused `bind` it gives the Workspace end back at once over the binder's end [new].

**Recovery on the holder's side** (the outside calls are the pull and the write-back, inside the command):

| Holder's Worker lost | Storage | Holder's copy | Answer |
|---|---|---|---|
| after `attach` was read, before the command's intent | untouched | untouched | the command is served later and attaches again [now, `sb/__init__.py:149-155`] |
| during the pull | untouched | partly refreshed; the manifest is saved at the end only | `uncertain`; the next pull repeats safely |
| during the command | untouched | changed by the command | `uncertain`; the next command writes the changes back conditionally |
| during the write-back | some files written, conditionally | changed | `uncertain`; the next write-back finishes; files already equal are skipped |
| after the result is recorded | written | in step | the recorded answer |

## Traces

W is a step of the issuer, S of the holder, C of a caller.

1. **Copy, normal.** S: `attach {rw, copy, [filesystem/v1]}`. W: `ok {kind filesystem/v1, scope {/u/a, rw}, …}`. S:
   intent; pull; run; write back `a.txt`; `ok {changes {written [a.txt], complete: true}}`. C reads `/u/a/a.txt`
   through its Workspace end and sees the new version.
2. **Two writers on one file.** C edits `/u/a/a.txt` (W: `replace_if v1 → v2`) while S's command also changed it.
   S's write-back finds v2: conflict; `ok {changes {conflicts [a.txt]}}`; the issuer keeps C's edit.
3. **Write-back fails.** The storage goes away after the command. S: `uncertain {call_id}`. Next command: pull, run,
   write back the earlier changes and its own.
4. **Read-only.** S (`r`): `attach {r, copy}`; the command writes `b.txt`; nothing is written back; `changes: null`.
5. **Attachment refused.** S holds a duplicated end, which has no scope. W: `refused(no_scope)`. S:
   `refused(attach_failed)`; nothing ran.
6. **No common kind.** S asks `[s3/v1]`; the issuer is on a filesystem. W: `refused(no_common_kind {offered:
   [filesystem/v1]})`. S: `refused(not_attachable {why: no_common_kind})`.
7. **Direct.** S: `attach {rw, direct, [filesystem/v1]}`; the runtime mounts `/u/a`; a command writes `c.txt`; C's
   next `read` sees it at once; `ok {changes: null}`; C marks every file it had read as stale.

## [now] versus [new]

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §1: `ws/__init__.py:93-94`, `sb/attachment.py:3-6`.
- §3: a failed attachment refuses the command: `sb/__init__.py:156-157`.
- §4.1: today's answer `ws/__init__.py:93-94`; `driver` as the kind `sb/attachment.py:293-301`.
- §4.3: the kinds' rules today: `ws/targets.py`, `ws/storage.py`, `sb/attachment.py`. `filesystem/v1`: 1.
  `sb/attachment.py:280-290` (see "Gaps"); 2. `sb/attachment.py:302-315`, issuer `ws/targets.py:16-22`; 3.
  `sb/attachment.py:281-290`, links `:368-379`, regular files `:84-85`; 4. `:57-62`, `:81-88`; 5.
  `sb/attachment.py:144-163`, issuer `ws/storage.py:18-22`, `:183`, hidden temporary names `ws/storage.py:226`; 6.
  `sb/attachment.py:165-178`. `s3/v1`: 1. `ws/targets.py:10`, `sb/attachment.py:184-205` (see "Gaps"); 3.
  `sb/attachment.py:65-67`, `:207-214`; 5. `sb/attachment.py:245-260`; 6. `:262-278`.
- §5: `sb/attachment.py:24-27`; pull `sb/attachment.py:398-430`; write-back `sb/attachment.py:443-474`, `uncertain`
  `sb/__init__.py:278-279`, finished later `sb/runtimes.py:144-148`.
- §7: `ws/storage.py:18-22`, `sb/attachment.py:13-22`.
- §8: `sb/__init__.py:142-147`, `:176-179`.

| # | Today | Proposed |
|---|---|---|
| 1 | `attach` has no arguments; answers `{driver, resource, prefix, mode}` of the whole scope (`ws/__init__.py:93-94`) | `attach {prefix?, mode, connection, kinds}` → a typed `Attachment` |
| 2 | the holder treats the issuer's `driver` name as the kind (`sb/attachment.py:293-301`) | named, versioned kinds with published rules |
| 3 | the holder hard-codes the identity entry name (`sb/attachment.py:53`) | item 2 of each kind |
| 4 | the `.entelia` exclusion is the holder's own rule (`sb/attachment.py:57-62`, `:296-298`) | the issuer states `excluded` |
| 5 | the writers' lock is described in the issuer's backend as covering "a Sandbox's write-back" (`ws/storage.py:18-22`) and in the holder's code (`sb/attachment.py:13-19`) | one rule, of the kind; the issuer names "attachment holders" |
| 6 | S3 `conditional_delete` is a holder configuration flag (`sb/attachment.py:198-200`) | `conditional.delete` in the attachment |
| 7 | the holder's package declares `requires: [workspace/v1]` (`sb/entelia.yaml:37`) | needed only by an attached holder |
| 8 | `attach` goes through the issuer's invocation path and the ledger | local, no storage call |
| 9 | no `direct` connection | `direct`, where both sides declare it |
| 10 | write-back accepts equal content as done, silently | the same, stated (§6), with a request tag where `proof` |
| 11 | no stale rule for callers | §6 |
| 12 | `bind` does not check | `bind` checks with an `attach`; on refusal the end goes back to the requester that sent it (B6) |
| 13 | no credential: every holder Worker reaches the whole resource | `credential` (opaque reference) and `enforced: storage` where the backend can; otherwise `enforced: holder` |
| 14 | `attach` has no `prefix` | `prefix` within the end's |

## Gaps found in the code

- The holder duplicates the issuer's configuration format (`storage`, `s3` keys), identity entry, lock and
  private-folder rule (`sb/attachment.py:1-62`, `:184-205`, `:280-290`); a change in the Workspace package can
  silently break the Sandbox. No shared, versioned statement of these rules exists; §4.3 is that statement, and the
  holder's configuration becomes its own.
- `FsScope.write` and `FsScope.delete` (`sb/attachment.py:108-119`) are unconditional and take no lock; unused by the
  write-back today, but nothing stops a future caller.
- `materialize` for a one-shot run copies with `shutil.copytree`, ignoring `.entelia` only by directory name and the
  identity entry only at the root (`sb/attachment.py:376-378`), while the manifest path filters by `private()` on
  every component: the two can disagree on a file named `.entelia`.
- The holder checks the storage's identity once per process and configuration (`sb/attachment.py:54`, `:305-315`);
  a storage swapped behind the same configuration while the Worker runs is not noticed.

## Tests

**Conformance of each side from this file alone:** a second holder (the indexer of §10) written without reading
Sandbox code, and a second issuer (an in-memory Workspace offering a test kind `memory/v1`) written without reading
Workspace code, each paired with the standard other side; the issuer's `scopes` layout, staging place and backend
class changed, and the holder's manifest format and runtime layout changed, with no change on the other side; the
issuer's backend swapped from `filesystem` to `s3` with an `s3/v1` holder (no holder change), and a `filesystem/v1`-only
holder getting `no_common_kind`; issuer and holder built directly, without Registry, Provider or Agent
(`tests/test_compositions.py:90-95` [now]); a full Workspace suite with no Sandbox package installed.

**Kind and side tests:** every holder module against every issuer backend of its kind; `proof` only where declared;
S3's `conditional_delete` false and true; the advisory lock not covering an outside writer; a filesystem version
given again to other content; an edit seen by the holder and a command's change seen by the issuer, for `copy` and
`direct`; two writers on one file; links leading outside the scope; writes through a read-only attachment; the
holder's Worker killed at each row of the recovery table, its caller seeing only `refused`, `uncertain` or `ok` with
conflicts.

**Trust boundary and secrets:** with `enforced: storage`, a key outside the prefix or a write through an `r`
credential is refused by the storage itself; with `enforced: holder`, the test states that only the holder's code
stops it, also when the runtime is isolated; the journal of a run with `enforced: storage` holds the reference and
never the credential; the reference redeemed by a Worker identity the deployment does not admit, or carrying a seal of a key other than
the issuer's, is refused; a reference past `expires` gets nothing. [new] (D4 of 28 December) A reference with its
resource, prefix or mode altered fails the seal; a reference copied to a second Worker of the trusted set is redeemed
there for exactly the same scope and expiry (the test states it: no holder-only isolation); a holder Worker that also
has a whole-resource configuration reports `enforced: holder`.

## Open questions

Settled by the 27 December decisions: `enforced: holder` allowed and named as a trusted-Worker limit, §3;
credentials only as opaque references, §4.2.
Settled 28 December and written in above: B6 (a refused `bind`'s end goes back to the requester), §2; D4 (the credential reference names no holder; seal, resource, scope, expiry
and the trusted Worker set are checked at every redemption; the deployment states its trust zone; never described as
holder-only isolation), and the further correction on the real trust boundary (a holder Worker that reaches the whole
storage by its own configuration is a trusted-Worker limit, not storage-enforced isolation), §3.

No open question is left in this file.
