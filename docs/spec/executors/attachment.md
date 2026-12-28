# Attachment: the contract between a Workspace and a Sandbox

**Status: Phase 0 final design (base `d0172a4`), for the owner's review before any code changes.** Builds on
[`README.md`](README.md), [`workspace.md`](workspace.md) and [`sandbox.md`](sandbox.md). A change against `d0172a4`
is marked **[v0.1]**; the code changes are listed at the end as **[change n]**. Formal: "Attachment and Sandbox" and
`H_K` in `entelia-formal/spec/sel.md`; nothing here changes Formal or the Engine.

This is a contract between two roles, not an executor (README §8: Part I only, plus what each side must hold):

- the **issuer**: a Workspace (any implementation of [`workspace.md`](workspace.md) Part I) answering `attach`;
- the **holder**: a Sandbox (any implementation of [`sandbox.md`](sandbox.md) Part I) whose runtime touches the
  storage directly.

**Neither side depends on the other's internals.** The issuer never presumes a holder and keeps nothing about one.
The holder depends only on the `attach` answer and on the published rules of an attachment **kind** (§4.3), never on
the issuer's state, backend, staging layout, configuration or code.

Paths in references: `ws/` is `packages/workspace/src/entelia_workspace/`, `sb/` is
`packages/sandbox/src/entelia_sandbox/`.

---

# Part I: public contract

## 1. What is linked

- **An attachment** is a typed statement, given in an `ok` answer to `attach`, of which storage, which scope, which
  mode, and which rules the holder follows when its own code reaches that storage. Formal `H_K`: every credential with
  which a holder configures its implementation was read in such an answer through an end it owned; for a scoped
  credential, what is read is an opaque reference (§4.2).
- **What it is not:** never a secret (no real credential in an attachment, a commit, the journal or a message;
  Formal `H_cred`); not an endpoint; not a lock, a lease or a subscription; not revocable (a restore does not
  withdraw one already used).
- **Who uses it:** a Sandbox in `r` or `rw` mode. A standalone Sandbox never attaches. A Workspace with no holder works
  the same as one with many.

## 2. Ends

- **The holder asks through a scoped Workspace end it owns,** obtained only by transfer after its handover: in its
  initial state, or with `bind` through its management end ([`sandbox.md`](sandbox.md) §4.2).
- **No end moves in an attachment.** The holder keeps its Workspace end for its whole life, never passes it on, and
  gives it back only at its own end. The end of a refused `bind` goes back at once to the requester that sent it.

## 3. Scope and authority

- **The attachment's scope is within the asking end's scope:** never a wider prefix, never `rw` from an `r` end.
- **Holder modes, fixed for the holder's life:**

| Holder mode | Attaches | May write to the storage |
|---|---|---|
| `standalone` | never | no |
| `r` | asks `mode: r` | no: never written back; `direct` mounts read-only |
| `rw` | asks `mode: rw` | yes, only by the kind's conditional rules (§4.3) |

- **The holder asks with its own mode,** so the attachment's mode is exactly the holder's; an `rw` holder whose end is
  `r` is refused `beyond_scope`, and the holder refuses its command. **A failed attachment is a refusal, never a
  standalone run.**
- **The trust boundary.** Without a scoped credential, the attachment is kept by the holder Worker's own code: its
  storage configuration reaches the whole resource, and only its code keeps to the scope, mode and excluded paths
  (`enforced: holder`, a trusted-Worker limit, README §7, never isolation). Two other limits are kept apart:
  - a runtime the holder's backend isolates limits what the holder's **commands** reach (with `direct`, the mount),
    not the holder's Worker;
  - only a scoped credential (§4.2) makes the **storage** refuse whoever uses it outside its resource, scope and mode
    (`enforced: storage`). The reference names no holder, so any Worker of the deployment's trusted set holding its
    text can redeem it until it expires: never holder-only isolation. A holder Worker that can also reach the storage
    by its own configuration is `enforced: holder` whatever the attachment says, and says so in its `describe`.

## 4. Operations

### 4.1 `attach`

**Request:** `attach {prefix?: Path, mode: "r" | "rw", connection: "copy" | "direct", kinds: [str]}`. `prefix`
defaults to the end's and must be within it; a holder that needs less asks for less. `kinds`: what the holder can
use, best first.

**Answer:** `ok {attachment}`:

| Field | Type | Meaning |
|---|---|---|
| `kind` | str | one of the asked `kinds`, chosen by the issuer (§4.3) |
| `connection` | `"copy" \| "direct"` | as asked |
| `resource` | str | the storage's identity; the holder reaches it by its own configuration under this name |
| `scope` | `{prefix, mode}` | exactly what the holder may touch |
| `excluded` | [str] | patterns relative to the resource root the holder neither reads, copies in, shows, nor writes: at least the issuer's own paths and `**/.entelia` |
| `versions_return` | bool | whether a version can match again (true for both kinds of §4.3) |
| `conditional` | `{replace: bool, delete: bool}` | which conditional changes the storage supports for holders |
| `proof` | bool | whether a change can carry a request tag |
| `credential` | `{ref, expires} \| null` | an opaque reference to a short-lived credential the storage limits to `scope` (§4.2), where the issuer can mint one |
| `enforced` | `"storage" \| "holder"` | `storage` only with `credential` (§3) |

### 4.2 The credential reference

- **Minted by the issuer while it answers `attach`,** with no outside call: from what the answer states (`resource`,
  `scope`, mode, `expires`) and the issuer's identity, sealed with a minting key from the issuer Worker's own
  configuration (never in a request, a commit or an answer). It is part of the recorded answer, never made again for
  that call; the issuer keeps nothing else about it.
- **No holder id.** At every redemption the credential service checks the seal (a key the deployment accepts), the
  resource, the scope and mode, the expiry, and that the redeeming Worker is in the deployment's trusted Worker set.
  Within those checks it is a bearer reference. Each deployment that offers credentials states its **trust zone**:
  the issuers it accepts, the Worker identities admitted as holders' hosts, the reference lifetime.
- **Redeeming:** the holder's Worker redeems `credential.ref` out of band at the deployment's credential service
  (`redeem(ref, worker_identity) → credential | Rejected`) and keeps the real credential in its own memory only: never
  in a request, a commit, or a runtime's `env`. A reference is renewed by asking `attach` again.

### 4.3 Kinds and connections

**A kind is a published set of rules** an issuer offers and a holder implements; each side implements the rules, not
the other's code.

| Rule | `filesystem/v1` | `s3/v1` |
|---|---|---|
| 1. reaching it | the holder's Worker binds `resource` to a directory by its own configuration | to an endpoint, bucket, optional root and region, and its own keys, by its own configuration |
| 2. identity | the root holds `.entelia-resource`, JSON `{"resource": name}`; the holder checks `name == resource` on every use and refuses otherwise | the object `<root>/.entelia-resource`, the same |
| 3. confinement | `prefix` resolved under the root, its real path inside the root; links never followed (kept as links in a copy); only regular files synchronised | keys `<root>/<prefix>/<rel>`; a listed key whose `rel` is empty, absolute or has `.`/`..` parts is refused |
| 4. excluded paths | never copied in, counted, listed, mounted visibly or written | the same |
| 5. conditional replace | exclusive `flock` on the file's directory (opened without following a link); compare current content with the allowed; write a temporary `.…part` name; `fsync`; `rename`; `fsync` the directory | `PUT` with `If-Match` the compared ETag, or `If-None-Match: *` when absent; `412` is a conflict |
| 6. conditional delete | the same lock, compare, `unlink`, `fsync` the directory | only where `conditional.delete`; otherwise the file is left and reported `not_deleted` |
| 7. proof | extended attribute `user.entelia.call`, set before the rename | object metadata `entelia-call` |
| 8. versions | can recur (inode, times, size): a write-back compares content digests | can return (same bytes, same ETag) |

**Connections** (the issuer says which it allows; the holder's backend which it can do):

| | `copy` | `direct` |
|---|---|---|
| how | the holder keeps its own copy and a manifest of each file as last agreed with the storage | the scope's directory or volume is mounted into the runtime |
| changes seen | by the holder at its next pull; by the storage after the write-back | at once, both ways |
| synchronised | yes, file by file, conditionally (§5) | nothing; no conflict check; `changes` is null |
| `r` enforced by | never writing back (and by isolation, if any) | the mount itself; a holder that cannot mount read-only refuses `r` with `direct` |
| issuer's conditional changes | atomic against the write-back | not atomic against commands: the attachment says `conditional: {replace: false, delete: false}` |
| limit | the scope's size (the holder's `copy_bytes`) | the storage's |

No v0.1 Sandbox driver offers `direct`; the rules stand for any that will.

## 5. How changes sync back, and the conflict results

The holder syncs at three points, each its own step with its own recovery ([`sandbox.md`](sandbox.md) Part II §5):

1. **Pull, before a command** (`copy`): a file the storage changed since the manifest, where the copy is unchanged,
   is pulled in; changed on both sides is a **conflict**: the copy is kept, the storage's version not pulled. The
   manifest is saved only at the end of a pull.
2. **Write-back, after a command** (`rw`, `copy`), **a step of its own after the command finished [v0.1]**, taken
   when the holder itself has noticed the end, never because a caller asked (a `poll` only reads): each file
   the command changed is replaced **conditionally** by the kind's method (rules 5, 6), allowed only if the storage
   still holds what the manifest says, or already exactly the command's content (convergent). The manifest is saved
   only at the end. A file changed meanwhile by any writer is a conflict, never a lost update. Changes of an earlier
   command left in the copy (a lost or failed write-back) are taken along.
3. **Write-back before release** **[v0.1]**: an attached runtime's copy is written back before the runtime is
   released, and **the copy is deleted only after a write-back that left nothing unwritten and no conflict**, or by
   the holder's owner's explicit discard (`dispose {discard: true}`). Otherwise the copy is kept: the release is
   refused (`unsynced`) or its duty handed over ([`sandbox.md`](sandbox.md) §8). This write-back is its own phase,
   never in the same activation as waiting for commands or removing the runtime.

**Results, as the holder's caller sees them** ([`sandbox.md`](sandbox.md) §5):

| Situation | Storage | Holder's copy | Answer |
|---|---|---|---|
| `attach` refused | untouched | untouched | the command refused `attach_failed`; nothing ran |
| attachment unusable (kind not asked, mode not the holder's, identity, size, confinement, storage away) | untouched | untouched | `refused(not_attachable {cause})`, before the command runs |
| pull conflict | its version kept | the command's version kept | `ok`, the path in `changes.conflicts` |
| write-back conflict | the other writer's version kept | the command's version kept | `ok`, the path in `changes.conflicts` |
| conditional delete unsupported | the file stays | deleted | `ok`, the path in `changes.not_deleted` |
| write-back failed, **known that nothing was written back** **[v0.1]** (every write refused or never sent) | untouched | changed | `ok` with `changes.pending: true`, `complete: false`; the next write-back finishes |
| write-back cut short, outcome unknown **[v0.1]** (a write may have landed) | some files may be written, each conditionally | changed | `uncertain`; the write-back duty is kept, and the next write-back finishes (convergent) |
| copy written back, release asked, conflicts left | the other writer's version | the command's version kept | `dispose` refused `unsynced {paths}`; nothing released |
| `direct` | changed by the command at once | — | `ok`, `changes: null` |

## 6. Effects

- **`attach`:** no outside effect, no storage call; repeat-safe. Minting a reference changes nothing outside;
  redeeming is the holder Worker's read at the credential service.
- **One conditional method for both sides:** the issuer's conditional changes ([`workspace.md`](workspace.md) §6.3)
  and the holder's write-back use the same method of the kind, which makes them atomic against each other.
- **Why a write-back may accept equal content and an `edit` may not:** a write-back promises convergence ("the storage
  ends with the command's content, or a conflict is reported"); an `edit`'s `ok` claims that this request made the
  change, which needs proof.
- **Effect class:** the write-back is part of the holder's command, in the holder's own `nonrepeatable` class; it is
  conditional and convergent, so the holder may repeat it to finish an interrupted one. A holder that offers `proof`
  tags each write with the command's `call_id`.
- **Stale marking, for a caller of the holder:** after an `rw` command, files read before are stale, unless the answer
  has `changes.complete: true` (then only the listed ones); with `changes.pending`, every file the command may touch
  stays stale; a background command keeps them stale until its `poll` answered an end; with `direct`, always stale.
  Before a conditional change of a stale file, read it again, or send the version you have and handle
  `version_conflict`.

## 7. Concurrency

- **Neither side covers outside programs:** on a filesystem the lock is advisory. With `direct`, commands are such
  programs: an issuer's conditional change can race a command's plain write and lose it, and the issuer never claims
  otherwise.
- A caller's plain `write` through the issuer is last-writer-wins, also against holders; a holder's change is always
  conditional ([`workspace.md`](workspace.md) §7).
- An issued attachment may be in use at any later time, also after a restore.

## 8. Lifecycle

- **When the holder asks:** before each command or start that touches the files, before a release write-back, and
  once at `bind` to check it **[v0.1: no longer before a `poll`]**. A command's own write-back uses the attachment
  committed with that command. So an end whose channel closed, or an issuer that now
  refuses, stops new commands; nothing else revokes.
- **Clean-up:** the issuer keeps nothing per attachment (the answer goes when its key is released). The holder's copy
  and manifest live with its runtime and are deleted only as §5 item 3 says. A credential and its reference end at
  `expires`.

## 9. Limits

- **Excluded by default:** the issuer's own paths and `**/.entelia` (each user's private folder, Skill scripts
  included); a creator may add paths, never remove these.
- **Sizes:** `copy` by the holder's `copy_bytes`; `direct` by the storage.
- **Credential service** (only where a reference is issued): checks seal, resource, scope, mode, expiry and the
  trusted Worker set at every redemption; never a holder id; nothing of the credential reaches the Engine.

---

# What each side must hold

## Issuer

| Must hold | Why | Standard realization |
|---|---|---|
| the scope of every end it serves | to check the asking end | `scopes` ([`workspace.md`](workspace.md) II §4) |
| its excluded paths, and the kinds and connections its backend can offer | to build the answer | `attach_excluded`, `driver` (`attachment.offered`) |
| nothing about attachments or holders | §1 | an issued attachment is only the recorded answer of its call |
| where it offers credentials: its minting key and lifetime, outside any commit | §4.2 | the Worker's configuration (`attachment.minted`) |

`attach` is answered from that state alone (within scope, a common kind, an allowed connection → `ok` with exactly the
asked scope; else one refusal: `no_scope`, `beyond_scope`, `no_common_kind {offered}`, `connection_unsupported
{offered}`, `bad_request {field}`, or a common refusal of [`workspace.md`](workspace.md) §5; never `uncertain`), in
its own state `ISSUE` ([`workspace.md`](workspace.md) II §5). Its own writers use the kind's conditional method
whenever it offers conditional changes; plain writes are last-writer-wins, stated.

## Holder

| Must hold | Why | Standard realization |
|---|---|---|
| its mode and connection, fixed | §3 | `mode`, `connection` ([`sandbox.md`](sandbox.md) II §4) |
| its one Workspace end, set once, never passed on | §2 | `ws` |
| per call waiting for its attachment: the call and its `attach` key | to match the answer | `attaching` |
| the attachment a command runs with, committed with that command's intent; the release's, with the release | the command's own write-back, and a recovering Worker's, use what was attached | `Kept.given`, `release.attachment` |
| outside any commit: its copy and manifest | §4.3 `copy` | in the runtime's home |

- It checks each `ok` before use: the kind one it asked, the mode its own, the connection the one it asked; else
  `not_attachable {cause}` (`Sandbox.unusable`).
- It implements each kind it asks for from §4.3 alone, with its own storage modules (`sb/attachment.py`: `FsScope`,
  `S3Scope`, `scope`, `materialize`, `refresh`, `write_back`, `unwritten`).

**Recovery on the holder's side** (each sync point is its own step):

| Holder's Worker lost | Storage | Copy | Then |
|---|---|---|---|
| after `attach` was read, before the command's intent | untouched | untouched | the call attaches again |
| during the pull | untouched | partly refreshed; manifest saved only at the end | the command never started: `uncertain` only if it was marked started; the next pull repeats safely |
| during the command | untouched | changed by the command | `uncertain`; the next write-back takes the changes along |
| after the command finished, during the write-back | some files written, conditionally | changed | the write-back runs again (convergent); it finishes → `ok`; it fails with nothing more written → `ok` with `changes.pending`; its outcome unknown → `uncertain`, duty kept |
| during a release write-back | as above | changed | written back again; the copy is never deleted before §5 item 3 holds |
| after the answer is recorded | written | in step | the recorded answer |

## Changes from `d0172a4`

1. **The write-back is a step of its own; `ok` with `changes.pending` only when nothing was written back, an unknown
   outcome `uncertain` with the duty kept [v0.1].** Holder: the write-back
   leaves `LocalRuntime.exec` and `LocalRuntime.poll` for the Sandbox's `SYNC` state, entered after `OBSERVE` noticed
   the end, never from a `poll`, with the attachment committed with the command ([`sandbox.md`](sandbox.md) II §9
   items 4–6); `Sandbox.attaches` no longer attaches for `poll`; `sb/attachment.py` `write_back` itself is unchanged. Test:
   `test_a_write_back_refused_before_any_write_answers_ok_with_changes_pending_and_the_next_sync_finishes`;
   `test_a_write_back_cut_short_with_an_unknown_outcome_answers_uncertain_and_keeps_the_duty`;
   `test_a_background_end_is_noticed_and_synced_with_no_poll_at_its_own_wait`.
2. **Write-back before release; the copy deleted only after it [v0.1].** Holder: `Sandbox.releasing`, `Sandbox.syncing`
   ([`sandbox.md`](sandbox.md) II §9 item 9). Test:
   `test_an_attached_release_writes_back_first_and_conflicts_refuse_unsynced`.
3. **The holder's S3 client makes one attempt per request.** `S3Scope.__init__` (`retries={"max_attempts": 2}` →
   one attempt, as the issuer's `S3Storage` already does): a conditional `PUT` repeated by the client after the first
   landed answers `412` and reported the holder's own write as a conflict. Test:
   `test_a_put_that_timed_out_is_pending_never_a_conflict_with_itself`.
4. **The holder says `enforced: holder` in its `describe`** when its Worker reaches the storage by its own
   configuration (every v0.1 driver). `Sandbox.described` (`attachment: {kinds, enforced}`). Test:
   `test_the_sandbox_describes_its_attachment_as_holder_enforced`.

Kept as stated, not changed: `S3Scope._current` reads a whole object to compare digests (the manifest holds digests,
not ETags); a cost, not a correctness gap.
