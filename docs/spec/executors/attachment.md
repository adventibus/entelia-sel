# Attachment: how a direct-access executor uses a Workspace scope

**Status: first design, for approval before any code changes.** Builds on the shared contract
([`README.md`](README.md)), [`workspace.md`](workspace.md) and [`sandbox.md`](sandbox.md). **[now]** is `entelia-sel`
`2534320`, with a file and line; **[new]** is proposed. Formal: "Attachment and Sandbox" and `H_K` in
`entelia-formal/spec/sel.md`; nothing here changes Formal or the Engine.

This file is a contract between two roles, not an executor. It is written so that each side can be built, tested
and replaced from it alone:

- the **issuer**: an executor that answers `attach` (the standard Workspace, or any other implementation of
  [`workspace.md`](workspace.md) Part I);
- the **holder**: an executor whose own implementation touches the storage directly (the standard Sandbox, or any
  other).

The issuer never presumes a holder exists. The holder never depends on the issuer's state, backend, staging layout or
code; only on the answers below and on the published rules of an attachment **kind** (§4).

Paths in references: `ws/` is `packages/workspace/src/entelia_workspace/`, `sb/` is
`packages/sandbox/src/entelia_sandbox/`.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it is.** A holder that holds a scoped Workspace end asks for an **attachment**: a typed statement of which
  storage, which scope, which mode, and which rules the holder must follow when it reaches that storage itself.
  Formal `H_K`: every credential with which a holder configures its implementation was read in an `ok` answer to
  `attach` through an end it owned; for a scoped credential, what is read there is its opaque reference (§3), and the
  credential is obtained only through that reference.
- **What it is not.**
  - **Never a secret** (decided 27 December, C5; Formal `H_cred`): no real credential is in an attachment, a commit,
    the journal or a message, however short-lived; a scoped credential travels only as an opaque reference (§3).
    [now] the holder's own Worker configuration reaches the storage; the attachment names what part of it the holder
    may touch (`ws/__init__.py:93-94`, `sb/attachment.py:3-6`).
  - Not an endpoint. No end travels in an attachment.
  - Not a lock, a lease or a subscription. It promises nothing about later changes by others.
  - Not revocable. Formal has no revocation of credentials; a restore does not withdraw one already used.
- **Who uses it.** A Sandbox in `r` or `rw` mode. A standalone Sandbox never attaches. A Workspace with no holder
  works the same as one with many.
- **The trust boundary.** An attachment **without** a scoped credential is a promise kept by the holder's own Worker
  code: that Worker's storage configuration reaches the whole resource, and only its code keeps to the scope, the mode
  and the excluded paths (`H_K`). That is a **trusted-Worker limit**, **not** isolation enforced by the storage or by
  any physical boundary, and it is always named so (`enforced: holder`). It is allowed, on a filesystem in production
  too (decided 27 December, C4), as long as it is never presented as isolation. Two other limits are kept apart from
  it:
  - a runtime the holder's backend isolates (`H_S`) limits what the holder's **commands** reach (with `direct`, the
    mount; read-only for `r`); it does not limit the holder's Worker, which in `copy` still reaches the whole
    resource;
  - only a scoped credential (§3) makes the **storage** refuse the holder's Worker outside the scope, on every path
    (`enforced: storage`).
  Each attachment says which applies to the Worker's own access (`enforced`, §3).

## 2. Ends and authority

- **The holder asks through a scoped Workspace end it owns.** The attachment's scope is within that end's scope:
  never a wider prefix, never `rw` from an `r` end [now for the whole scope; new for a narrower one].
- **A holder gets its Workspace end only by transfer** (Formal: "receives scoped Workspace access only by transfer
  after its handover"): the Sandbox's creator puts it in the initial state, or the management end's holder transfers it
  with `bind` ([`sandbox.md`](sandbox.md) §3.2).
- **Modes, fixed for the holder's whole life:**

| Holder mode | Attaches | May write to the storage |
|---|---|---|
| `standalone` | never | no |
| `r` | yes, asks `mode: r` | no: never written back; `direct` mounts read-only |
| `rw` | yes, asks `mode: rw` | yes, by the kind's conditional rules (§4) |

- **The holder asks with its own mode,** so the attachment's mode is exactly the holder's. An `rw` holder whose end
  is `r` is refused `beyond_scope`, and the holder refuses its command: **a failed attachment is a refusal, never a
  standalone run** [now, `sb/__init__.py:156-157`].

## 3. Operation: `attach`

**Request [new]:** `attach {prefix?: Path, mode: "r" | "rw", connection: "copy" | "direct", kinds: [str]}`

- `prefix`: default the end's prefix; must be within it; a holder that needs less asks for less (Formal
  `attach(σ')`). The standard Sandbox asks for its whole bound scope once per command (one manifest for the runtime's
  life). `kinds`: what the holder can use, best first.

**Result [new]:** `ok {attachment: Attachment}`

| Field | Type | Meaning |
|---|---|---|
| `kind` | str | one of the asked `kinds`, chosen by the issuer (§4) |
| `connection` | `"copy" \| "direct"` | as asked |
| `resource` | str | the storage's identity; the holder reaches it by its own configuration under this name |
| `scope` | `{prefix: Path, mode: Mode}` | exactly what the holder may touch |
| `excluded` | [str] | patterns relative to the resource root that the holder must neither read, copy in, show, nor write: at least the issuer's own paths, and the issuer's `attach_excluded` (default `**/.entelia`) |
| `versions_return` | bool | whether a version can match again (an old one comes back, or the same version text is given to other content); true for both kinds of §4 |
| `conditional` | `{replace: bool, delete: bool}` | which conditional changes the storage supports for holders |
| `proof` | bool | whether a change can carry a request tag (§7) |
| `credential` | `{ref: str, expires} \| null` | [new, where the backend can] an **opaque reference** to a short-lived credential that the storage itself limits to `scope` (S3: STS session policy on the prefix, read-only for `r`). The reference is not the credential and alone grants nothing (below) |
| `enforced` | `"storage"` \| `"holder"` | `storage` only with `credential`; otherwise the holder's Worker keeps the scope (a trusted-Worker limit) |

**The credential reference [new] (decided 27 December, C5).** The holder's Worker redeems `credential.ref` out of
band, with its own Worker identity from its configuration, at the credential service the deployment names
(Part II §5), and receives the real short-lived credential there. That credential lives only in the redeeming
Worker's memory: never in a commit, the journal, a message, a request or the runtime's `env` by request. The
reference names its resource, scope, mode and expiry, which are also in this answer; it is redeemable only by a
Worker that hosts the holder, and only for that scope. A reference may be renewed by asking `attach` again; a
reference for another principal or scope is another attachment.

[now] `ok {driver, resource, prefix, mode}` for the end's whole scope (`ws/__init__.py:93-94`); the holder treats
`driver` as the kind (`sb/attachment.py:293-301`) and applies the exclusions and rules from its own code.

**Refusals:** `no_scope`; `beyond_scope` (prefix or mode wider than the end's); `no_common_kind {offered: [str]}`;
`connection_unsupported {offered: [str]}`; `bad_request {field}`.

- **Effect:** none outside; no storage call [new: today it passes through the issuer's invocation path, Part II §8
  row 8]. Never `uncertain`. Repeat: yes. Issuing a credential reference makes no outside change; redeeming it is the
  holder Worker's read at the credential service (a lost one is simply redeemed or asked again; the credential
  expires by itself).
- **When the holder asks:** before **each** command or start that touches the files [now, `sb/__init__.py:142-147`,
  `:176-179`], and once at `bind` to check it [new]. So an end whose channel was closed, or a Workspace that now
  refuses, stops new commands; nothing else revokes.

## 4. Capabilities: attachment kinds and connections

**A kind is a published set of rules** that an issuer offers and a holder implements. The holder depends on the kind's
rules, never on how the issuer's own backend is written. Two kinds are defined [new: their rules exist today, spread
over `ws/targets.py`, `ws/storage.py` and `sb/attachment.py`]:

**`filesystem/v1`:**

1. **Reaching it.** The holder's Worker binds `resource` to a directory by its own configuration (`storage: {resource:
   directory}`, the same form the issuer's Workers use [now, `ws/targets.py:9`]).
2. **Identity.** The directory's root holds `.entelia-resource`, JSON `{"resource": name}`. The holder checks
   `name == resource` before first use, and refuses otherwise [now, `sb/attachment.py:302-315`; issuer side
   `ws/targets.py:16-22`].
3. **Confinement.** `prefix` is resolved under the root; its real path must stay inside the root
   [now, `sb/attachment.py:281-290`]. Inside the scope, links are never followed: copied as links in `copy`
   [now, `:368-379`], and only regular files are synchronised [now, `:84-85`].
4. **Excluded paths** are never copied in, counted, listed, mounted visibly or written [now for `.entelia` and the
   identity entry, `:57-62`, `:81-88`].
5. **Conditional replace.** Take an exclusive `flock` on the file's directory, opened without following a link;
   compare the current content (or version) with the allowed ones; write to a temporary name in that directory;
   `fsync`; `rename`; `fsync` the directory; release [now, `sb/attachment.py:144-163`; issuer side
   `ws/storage.py:18-22`, `:183`]. Temporary names start with `.` and end with `.part`; the issuer hides them
   [now, `ws/storage.py:226`].
6. **Conditional delete:** the same lock, compare, `unlink`, `fsync` the directory [now, `sb/attachment.py:165-178`].
7. **Proof** [new]: the extended attribute `user.entelia.call` set on the temporary file before the rename.
8. **Versions can recur.** A version is made from inode, times and size; an inode is reused, times have a granularity
   and can be set, sizes repeat. So no version gives a permanent fence ([`workspace.md`](workspace.md) §3.4); the
   write-back's conflict check compares content digests (§6), not versions alone.

**`s3/v1`:**

1. **Reaching it.** The holder's Worker binds `resource` to `{endpoint, bucket, root?, region?, access_key_env,
   secret_key_env}` by its own configuration [now, `ws/targets.py:10`; `sb/attachment.py:184-205`].
2. **Identity:** the object `<root>/.entelia-resource`, as for `filesystem/v1`.
3. **Confinement.** Keys are `<root>/<prefix>/<rel>`; a listed key whose `rel` is empty, absolute or has `.` or `..`
   parts is refused [now, `sb/attachment.py:65-67`, `:207-214`].
4. **Excluded paths**, as for `filesystem/v1`.
5. **Conditional replace:** `PUT` with `If-Match: <etag>` of the compared object, or `If-None-Match: *` when it was
   absent; `412` is a conflict [now, `sb/attachment.py:245-260`].
6. **Conditional delete** only where the attachment says `conditional.delete` (the store honours `If-Match` on
   `DELETE`); otherwise the file is left and reported `not_deleted` [now, `:262-278`].
7. **Proof** [new]: object metadata `entelia-call`.
8. **Versions can return** (the same bytes can give the same ETag).

**Connections** (the issuer says which it allows; the holder's backend says which it can do):

| | `copy` [now, all three Sandbox backends] | `direct` [new] |
|---|---|---|
| how | the holder keeps its own copy and a manifest of what it last agreed with the storage; pull before each command, write back after it | the scope's directory or volume is mounted into the runtime |
| changes seen | by the holder at the next pull; by the storage after the write-back | at once, both ways |
| synchronised | yes, file by file, conditionally | nothing |
| conflict check | yes (§6) | none |
| `r` enforced by | never writing back (and by isolation, if any) | the mount itself; a holder that cannot mount read-only refuses `r` with `direct` |
| excluded paths | never copied | masked in the mount |
| conditional changes of the issuer | atomic against the write-back | **not** atomic against commands: they write without the lock; the attachment says `conditional: {replace: false, delete: false}` for `direct` |
| where it runs | anywhere the holder reaches the storage | only where that storage is mounted |
| limit | the scope's size (64 MiB by default [now, `sb/runtimes.py:64`]) | the storage's |

## 5. Guarantees and limits

**What the issuer may assume, and nothing more:**

- holders follow the kind's rules (`H_K` and the kind's items 2 to 7); that is all it knows of them;
- an attachment it issued may be in use at any later time, also after a restore (Formal).

**What the issuer guarantees:**

- the attachment's scope is within the asking end's scope (Formal "attachment within scope");
- its own writers follow the same conditional rules as the kind's, so a holder's conditional change and the issuer's
  are atomic against each other;
- its own guarantees to its callers ([`workspace.md`](workspace.md) §5) hold whether or not attachments exist, with
  one stated difference: a plain `write` by a caller is last-writer-wins also against holders;
- it never needs to know that a holder exists, who it is, or how many there are. Nothing in its state names one.

**What the holder may assume, and nothing more:**

- the fields of the attachment, and the rules of its kind;
- the issuer's public operations and answers ([`workspace.md`](workspace.md) Part I), if it chooses to call them.

**What the holder guarantees:**

- it touches only `scope.prefix`, never an excluded path, never more than `scope.mode` allows (`H_K`; physically,
  `H_S` of its runtime);
- every change it makes is conditional by the kind's rules: a file changed meanwhile is a conflict, never a lost
  update [now, `sb/attachment.py:13-22`];
- it asks again before each command, so it never acts on an attachment the issuer would now refuse to issue.

**Neither side covers outside programs.** On a filesystem, the lock is advisory: a program that writes into the
directory without it is outside this contract [now, `ws/storage.py:18-22`]. With `direct`, the commands inside the
runtime are such programs: an issuer's conditional change can race a command's plain write and lose it, and the
issuer never claims otherwise (its `describe` names who is covered, [`workspace.md`](workspace.md) §3.4). The issuer
does not learn of attachments to prevent this.

**Excluded by default.** Every attachment excludes the issuer's own paths and `**/.entelia` (each user's private
folder, so also Skill scripts there: a Skill's script is copied out before a command uses it). A creator may add
paths, never remove these.

**Lifetime and clean-up.** The issuer keeps nothing per attachment: the answer goes when its key is released. A
holder's copy and manifest live with its runtime and go when the runtime is disposed. A credential and its reference
end at `expires`; the holder asks again before each command, so none outlives the holder's use. Formal: an attachment
already used is not withdrawn by a restore.

## 6. Failure and recovery, as each side sees it

**Copy: before a command (pull)** [now, `sb/attachment.py:398-430`]:

- a file the storage changed since the manifest, where the holder's copy is unchanged, is pulled;
- a file changed on both sides is a **conflict**: the holder's copy is kept, the storage's not pulled, and the conflict
  reported;
- an attachment that cannot be used (identity, size, confinement, storage away) is a refusal of the command
  **before it runs** (`not_attachable`) [now, `sb/attachment.py:24-27`].

**Copy: after a command (write-back, `rw` only)** [now, `sb/attachment.py:443-474`]:

- each file the command changed is replaced conditionally: allowed if the storage still holds what the manifest says,
  or already holds exactly the command's content (convergent; see §7);
- a conflict: **the storage keeps its version**, the holder's stays in the runtime, and the conflict is reported;
- a store that cannot delete conditionally leaves the file and reports `not_deleted`;
- **a write-back that fails or cannot finish makes the command's answer `uncertain`** [now, `sb/__init__.py:278-279`];
  the changes stay in the holder's copy, and the next command's write-back finishes them, conditionally
  [now, `sb/runtimes.py:144-148`].

**Direct:** nothing is synchronised; there is no conflict and no `changes` list.

**What a caller of the holder does with files it had read (stale marking)** [new; for the Agent and any other caller]:

- after any `rw` command, files it read before are `stale`, unless the command's answer has `changes.complete: true`;
  then only the listed files are stale;
- a background command keeps every file it may touch `stale` until it has ended (its `poll` answered `exited` or
  `cancelled`);
- with `direct`, `changes.complete` is always false;
- before a conditional change of a stale file, the caller reads it again; or it sends the change with the version it
  has and handles `refused(version_conflict {version})`.

## 7. Endpoint rules and conditional changes from both sides

**Endpoints.** No end moves in an attachment. The holder holds its Workspace end for its whole life and gives it back
only at its end, or at once when its `bind` is refused [new]. It never passes the end on.

**One conditional method for both sides.** The Workspace's `edit` and conditional `write`/`delete`
([`workspace.md`](workspace.md) §3.4) and a holder's write-back use the same backend method of the kind (§4 item 5
and 6). That is what makes them atomic against each other.

**The Workspace's conditional changes** (`edit`, `write`/`delete`/`move` with `expected_version`): their requests,
answers, proof and effect class are defined once, in [`workspace.md`](workspace.md) §3.4; this file does not restate
them. What matters here: an `ok` from such a change claims that this request made it, and a `happened` needs proof tied
to the request.

**Why a write-back may accept equal content and an edit may not.** A write-back promises convergence: "the storage
ends with the command's content, or a conflict is reported". If the storage already holds exactly that content, the
promise is kept, whoever wrote it. An `edit` answer claims that this request made the change, and that needs proof.

**`uncertain` on the holder's side:** the write-back is part of the holder's command, so any failure there makes
the whole command `uncertain`, never `refused` ([`sandbox.md`](sandbox.md) §3.2). A holder that offers `proof` [new]
tags each write-back with its command's `call_id`, so that a later `check_effect` can tell which files that command
wrote.

**Effect class:** the Workspace's is its own ([`workspace.md`](workspace.md) §3.1). The holder's write-back does not
depend on it: it is conditional at the storage today, and it belongs to the holder's own `nonrepeatable` command or
first poll ([`sandbox.md`](sandbox.md) §3.2, `poll`).

## 8. Use with no Agent

A holder of its own, written from this file alone: an indexer that copies a scope into a search engine.

```python
# one commit: ask for an attachment through the scoped end it was given at creation
self.call(ctx, s.files, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["s3/v1", "filesystem/v1"]}, "attach")
# answered: ok {attachment: {kind: "s3/v1", resource: "r1", scope: {prefix: "/users/a/docs", mode: "r"},
#               excluded: ["/.entelia-resource", "/.entelia/**", "**/.entelia/**"], ...}}
# its Worker then lists and reads keys under the prefix by the s3/v1 rules, skipping excluded ones; it writes nothing.
```

The Workspace side needs nothing for this: `attach` is one of its operations for any holder.

---

# Part II: internal design

## 1. State

**Issuer** ([`workspace.md`](workspace.md) Part II §1): `scopes` (to check the asking end), `attach_excluded` [new],
`driver` (to choose kinds it can offer). **No field about attachments or holders.** An issued attachment is in the
record as the answer of its call, and goes when its key is released, like every answer.

**Holder** ([`sandbox.md`](sandbox.md) Part II §1):

| Field | Type | Invariant |
|---|---|---|
| `mode` | `standalone \| r \| rw` | fixed; `ws` is null iff standalone |
| `connection` | `copy \| direct \| null` | fixed |
| `ws` | Endpoint \| null | set once; never passed on |
| `attaching[]` | `{job, asked: key \| null, answer: Attachment \| null}` | a command waits here until its attachment is read [now, `sb/__init__.py:59-63`] |
| `Kept.given` | the attachment used by a command | committed with the command's intent, so a recovering Worker knows what it was run with [now, `sb/__init__.py:210-218`, `:252`] |

**Outside state** (in the holder's runtime, never in a commit): the copy and its manifest (each file's digest as last
agreed with the storage) [now, `sb/attachment.py:8-9`, `:358-365`].

## 2. Handlers

| Side | Message | Accept | Refuse | Defer |
|---|---|---|---|---|
| issuer | `call attach` | typed fields valid, end has a scope | `bad_request`, `no_scope` [new: in the handler] | shared rules |
| holder | `reply` to `attach` | `ok`: the attachment is checked (kind asked, mode equals the holder's, connection asked); then the command goes back to `work` | not `ok`, or the check fails: the command is answered `refused(attach_failed)` [now] or `refused(not_attachable {why})` [new for the check] | — |

## 3. Transitions

**Issuer, `attach` (local, one commit) [new]:**

| Guard | Postcondition |
|---|---|
| `scope(via)` defined; `prefix ⊑ scope.prefix`; `mode ≤ scope.mode`; a common kind; the connection allowed | `ok {attachment}` with exactly that scope and the excluded list; nothing else changes |
| otherwise | `refused(<reason>)` |

**Holder, per command [now, `sb/__init__.py:142-218`]:**

1. read the command (handler): into `attaching`;
2. send `attach {mode, connection, kinds}` (one commit with any other sends);
3. read the answer (handler): `answer` set, or the command refused;
4. serve the command: intent committed with the attachment in `given`; the invocation uses that attachment.

**Holder, `bind` [new]:** record `ws`; send `attach` (2–3 above); on `ok`, answer `bind` `ok`; otherwise transfer `ws`
back over the binder's end, clear `ws`, answer `refused(not_attachable {why})`.

## 4. Ends held, lent and given back

| Side | End | Held | Given back |
|---|---|---|---|
| issuer | its end of the holder's scoped channel | for the scope | when the holder gives its end back: closed, scope dropped |
| holder | `ws` | for its life | at its end [now, `sb/__init__.py:172-174`]; on a refused `bind` [new] |

## 5. Backend contract: what each kind requires of each side's storage access

**Issuer's backend** (in [`workspace.md`](workspace.md) Part II §5): its writes follow the kind's conditional method
(items 5–7 of §4) whenever it offers `conditional`; plain writes may be unconditional (last-writer-wins, stated).

**Holder's storage access** (one module per kind; [now] `FsScope` and `S3Scope`, `sb/attachment.py:70-278`):

| Operation | Must guarantee | Failure kind |
|---|---|---|
| `prove(resource)` | the identity entry names `resource` | `Rejected(not_attachable)` |
| `files()` | every regular file below the prefix, minus excluded, with size; refuses a name leaving the scope | `Rejected` or `Unknown` → before a command: refusal |
| `read(rel)` | bytes or absent | as above |
| `put_if(rel, allowed, data, tag?)` | `done` or `conflict`, by the kind's conditional method; durable on `done` | `Unknown` after sending → the command is `uncertain` |
| `delete_if(rel, allowed, tag?)` | `done`, `conflict` or `unsupported` | as above |

**Credential service [new]** (only where an attachment carries `credential`): `redeem(ref, worker_identity) →
credential | Rejected`. Must guarantee: it answers only a Worker that hosts the holder named by the reference; the
credential it returns is limited by the storage to the reference's resource, scope and mode and ends at `expires`;
the reference alone, without that Worker identity, gets nothing. How references are made and checked is the
deployment's; nothing of the credential reaches the Engine.

**Tests at three levels** (C.10): every holder module against every issuer backend of its kind; `proof` only where
declared; S3's `conditional_delete` false and true; the advisory lock not covering an outside writer; a filesystem
version given again to other content.

## 6. Worker realization

`attach` is local to the issuer: no outside call, so nothing to lose between effect and commit. On the holder's side
the outside calls are the pull and the write-back, inside the command's invocation:

| Holder's Worker lost | Storage | Holder's copy | Answer |
|---|---|---|---|
| after `attach` read, before the command's intent | untouched | untouched | the command is served later; it attaches again [now: a job whose attachment was read re-enters `work`, `sb/__init__.py:149-155`] |
| during the pull | untouched | partly refreshed; the manifest is saved at the end only | `uncertain` (intent committed); the next pull repeats safely |
| during the command | untouched | changed by the command | `uncertain`; the next command writes the changes back conditionally |
| during the write-back | some files written, conditionally | changed | `uncertain`; the next write-back finishes the rest; already written files compare equal and are skipped |
| after the result commit | written | in step | the recorded answer |

## 7. Traces

W is a commit of the Workspace (issuer), S of the Sandbox (holder), C of a caller.

1. **Copy, normal.** S: `call attach {rw, copy, [filesystem/v1]}`. W: `ok {kind filesystem/v1, scope {/u/a, rw}, …}`.
   S: intent; pull 0 files; run; write back `a.txt`; `ok {changes {written [a.txt], complete: true}}`. C reads
   `/u/a/a.txt` through its Workspace end and sees the new version.
2. **Two writers on one file.** C edits `/u/a/a.txt` (W: `replace_if v1 → v2`) while S's command also changed it.
   S's write-back: `put_if(allowed {v1-digest, mine})` finds v2: conflict; `ok {changes {conflicts [a.txt]}}`; the
   Workspace keeps C's edit.
3. **Write-back fails.** The storage goes away after the command. S: `uncertain {call_id}`. Next command: pull, run,
   write back the earlier changes and its own.
4. **Read-only.** S (mode `r`): `attach {r, copy}`; the command writes `b.txt`; nothing is written back;
   `changes: null`.
5. **Attachment refused.** The holder was given a duplicated Workspace end, which has no scope. W:
   `refused(no_scope)`. S: `refused(attach_failed)`; nothing ran.
6. **No common kind.** S asks `[s3/v1]`; the Workspace is on a filesystem. W: `refused(no_common_kind {offered:
   [filesystem/v1]})`. S: `refused(not_attachable {why: no_common_kind})`.
7. **Direct.** S: `attach {rw, direct, [filesystem/v1]}`; the runtime mounts `/u/a`; a command writes `c.txt`; C's
   next `read` sees it at once; `ok {changes: null}`. C marks every file it had read as stale.

## 8. [now] versus [new]

| # | Today | Proposed |
|---|---|---|
| 1 | `attach` has no arguments; it answers `{driver, resource, prefix, mode}` of the end's whole scope (`ws/__init__.py:93-94`) | `attach {prefix?, mode, connection, kinds}` → a typed `Attachment` |
| 2 | the holder treats the issuer's `driver` name as the kind (`sb/attachment.py:293-301`) | named, versioned kinds with published rules |
| 3 | the holder hard-codes the issuer's identity entry name (`sb/attachment.py:53`) | item 2 of each kind |
| 4 | the `.entelia` exclusion is the holder's own rule (`sb/attachment.py:57-62`, `:296-298`) | the issuer states `excluded` in each attachment |
| 5 | the writers' lock is described in the issuer's backend as covering "a Sandbox's write-back" (`ws/storage.py:18-22`), and in the holder's code (`sb/attachment.py:13-19`) | one rule, of the kind; the issuer names "attachment holders", never a Sandbox |
| 6 | S3 `conditional_delete` is a holder configuration flag (`sb/attachment.py:198-200`) | `conditional.delete` in the attachment |
| 7 | the holder's package declares `requires: [workspace/v1]` (`sb/entelia.yaml:37`) | needed only by an attached holder |
| 8 | `attach` goes through the issuer's invocation path and the ledger | local, one commit |
| 9 | no `direct` connection | `direct`, where both sides declare it |
| 10 | write-back accepts equal content as done, silently | the same, stated (§7), with a request tag where `proof` |
| 11 | no stale rule for callers | §6 |
| 12 | a refused `bind` is not possible to tell apart from a later `attach` refusal; `bind` does not check | `bind` checks with an `attach` and gives the end back on refusal |
| 13 | no credential: every holder Worker reaches the whole resource | `credential` (an opaque reference, redeemed out of band) and `enforced: storage` where the backend can (S3 STS); otherwise `enforced: holder`, stated as a trusted-Worker limit |
| 14 | `attach` has no `prefix` | `prefix` within the end's |

## 9. Tests that prove it

- **Each side from this file alone:** a second holder (the indexer of §8) written without reading Sandbox code; a
  second issuer (an in-memory Workspace offering a test kind `memory/v1`) written without reading Workspace code;
  each paired with the standard other side.
- **Internals changed with no change on the other side:** the issuer's `scopes` layout, its staging place, its
  backend class; the holder's manifest format and runtime layout.
- **Swapped:** the issuer's backend from `filesystem` to `s3` with an `s3/v1`-capable holder: no holder code change; a
  holder of only `filesystem/v1` gets `no_common_kind` and refuses its command.
- **Without Registry, Provider or Agent:** issuer and holder built directly with their ends
  (`tests/test_compositions.py:90-95` [now]).
- **Failures through published answers only:** the issuer refuses (`no_scope`, `beyond_scope`), the storage goes away
  during pull and write-back, the holder's Worker dies at each row of §6; the holder's caller sees `refused`,
  `uncertain` or `ok` with conflicts, as stated.
- **The plan's proof items here:** an edit seen by the Sandbox and a script's change seen by the Workspace, for `copy`
  and `direct`; two writers on one file; links leading outside the scope; writes through a read-only attachment.
- **A Workspace never presumes a holder:** the full Workspace suite passes with no Sandbox package installed.
- **Trust boundary:** with `enforced: storage`, a holder that tries a key outside the prefix, or a write through an
  `r` credential, is refused by the storage itself; with `enforced: holder`, the test states that only the holder's
  code stops it, also when the runtime is isolated.
- **No secret in a commit:** the journal of a run with `enforced: storage` contains the reference and never the
  credential; the reference redeemed without the holder's Worker identity is refused.

---

## Open questions

None left by the 27 December decisions (`enforced: holder` allowed and named as a trusted-Worker limit, §1;
credentials only as opaque references, §3).

## Gaps found in the code

- The holder duplicates the issuer's configuration format, identity entry, lock and private-folder rule
  (`sb/attachment.py:1-62`); a change in the Workspace package can silently break the Sandbox. No shared, versioned
  statement of these rules exists.
- `FsScope.write` and `FsScope.delete` (`sb/attachment.py:108-119`) are unconditional and take no lock; they are not
  used by the write-back today, but nothing stops a future caller.
- `materialize` for a one-shot run copies with `shutil.copytree`, which ignores `.entelia` only by directory name and
  the identity entry only at the root (`sb/attachment.py:376-378`); the manifest path filters by `private()` on every
  component. The two paths can disagree on a file named `.entelia`.
- The holder checks the storage's identity once per process and configuration (`sb/attachment.py:54`, `:305-315`);
  a storage swapped behind the same configuration while the Worker runs is not noticed.
