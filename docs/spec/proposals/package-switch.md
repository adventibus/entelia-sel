# Package version switch, withdrawal and uninstall (package lifecycle P0), revision 2

Status: **revision 2; C3 (Option A), C2, C4, C5 and C6 implemented on branch
`feature/package-lifecycle` (2026-12-16), against E-10 at Engine 557509b.** On 2026-12-16 the user
approved C1, C3 and C6 in principle, and E-10's development on a separate branch, then decided C3
(Option A, built first), C2, C4, C5 and C6 as binding (production.md §8.5, §8.6). What was built
and how each is tested: `package-lifecycle.md` §5. Revision 2 revised C2, C4 and C5 as the user
required:
- a recoverable switch lifecycle;
- no uninstall race through a direct or delayed spawn;
- no execution under the wrong version during restore reconciliation.

It also defines every E-10 operation. Production plan §8.3, P0 "Package lifecycle: safe version
switch, uninstall, restore", and the findings recorded in §8.2. It revises §1 of
`package-lifecycle.md` (approved 2026-12-14).

It needs one generic Engine change (§3, E-10): Worker credentials that can be disabled while the
server runs. The Engine still knows nothing of packages, versions or SEL. No Formal change.

## 1. Findings, from the code

| # | Today | Failure |
|---|---|---|
| P1 | An old-version Worker learns of an upgrade by polling a lock file every `package_lock_check_s` (2 s), then exits (`entelia_std/runtime.py` 307–340). | Between the upgrade's commit and the poll, the old code acquires and commits executors of the package. Nothing bounds this window. A Worker whose activation is in progress finishes it. |
| P2 | That file is an export of the Configurator's committed lock, one copy per machine. | A machine whose copy is stale runs the old code indefinitely. Machines switch at different times. |
| P3 | The Provider refuses provisioning of a withdrawn type by reading the Worker's local lock file inside an activation (`provider.py` 89, `runtime.withdrawn`). | The decision is not in committed state. A stale or missing file provisions a withdrawn type. An unreadable file refuses everything. A restore does not bring the decision back with the generation. |
| P4 | `uninstall` is committed when the caller says there are no executors (`scripts/packages.py` 109 counts; `configurator.py` 154–162 records the count "as given"). | An executor provisioned after the count (P3, a delayed provisioning request, a stale Provider) survives the uninstall of its code. |
| P5 | A restore brings back the lock of its generation. Nothing aligns the running Workers with it. | After a restore to before an upgrade, new-version Workers keep running until their poll, and old-version Workers may be gone. |

## 2. Construction

**C1. One Engine credential per package version.**
- Each `(package, version, digest)` that a lock names runs under its own scoped Worker credential.
  - Its name is `pkg-<name>@<version>@<digest8>@<epoch>` (the epoch random: a name is used once).
  - Its `classes` are the package's program types (api.md: scoped Worker credentials, the
    `typed-state` classifier).
- A Worker of that version holds only that credential, so it can acquire and commit only
  executors of its package's types.
- The deployment's supervisor (the platform tool, §2 C6) keeps the set of enabled credentials
  equal to the versions in the committed lock.

**C2. The version switch: a recoverable lifecycle (revision 2).**

Each switch is a record in the Configurator's committed lock entry: `switch: {from, to, phase}`.
The supervisor is idempotent per phase: after a crash it reads the committed phase and the
Engine's credential list (E-10), and continues from there. The phases:

| Phase | Entered when (committed by the Configurator, at the supervisor's call) | What the supervisor does in it |
|---|---|---|
| `prepared` | the new version's wheels are installed, its digest verified against the manifest, its catalog entry written; the upgrade passes `lock.incompatible` | issues nothing; starts no Worker (production.md §8.6: the new credential comes only after the fence) |
| `fencing` | the lock's hosted version becomes `to` | disables `from`'s credential (E-10): every right under it is revoked in the same transaction, and no later acquire or commit is accepted |
| `activating` | the Engine confirms the disable (its list shows `disabled`) | has issued `to`'s new credential (added once the list showed the disable) and handed it to `to`'s Workers; checks it, and issues another if its token was lost |
| `active` | the credential is enabled and handed over; no executor need exist (§8.6) | `switch` is cleared; the old version's artifacts are kept (C4) |

- A switch is complete only at `active`. Reading the lock alone never means "switched".
- Old code may commit between the upgrade's commit and `fencing`'s disable. The compatibility
  rule makes those states and pending operations readable by the new code. That window is
  bounded by the supervisor's next step, not by a poll.
- An old effect cut off by the disable is `uncertain`, never repeated (SEL-04).
- A switch is abandoned only before `fencing`: the new credential is disabled and the lock entry
  kept. (As built, no credential exists yet at `prepared`: there is nothing to disable.) From `fencing` on, it can only go forward, or be undone by another switch back to the
  old version, which is a new switch with a new credential (C5).

**C3. Withdrawal is committed state.**
- `withdraw` and `allow` stay Configurator operations.
- The Configurator also sends the change to every Provider it configured, as a call through its
  existing ends to them.
- Each Provider records the withdrawn types in its own state, and refuses `prov` for them at
  intake from its committed view, never from a file (P3).
- The Configurator records which Providers acknowledged. A restore brings the decision back with
  its generation.
- `runtime.withdrawn` and its file read are removed.

**C3, correction found while building it (2026-12-16).** Revision 1's C3 has the Configurator
send the withdrawal to every Provider through its ends. That cannot work, for three reasons:
- After a run, the Configurator holds no end: it returns all its authority (`configurator.py`,
  "Authority is returned").
- A Provider's spawn end belongs to its Registry (`create` records the parent's end as `D(name)`),
  and a Registry relays nothing to the services it lists.
- The Provider takes only `prov`, through any end. Its policies are fixed at creation.

So no one holds an authorized path to change a Provider's committed policy. The principle stays
the same: withdrawal is committed state, checked at intake, and comes back with a restore. Its
path needs one of:

| Option | How | Cost |
|---|---|---|
| **A** (recommended) | The plan gives each Provider an **admin end** at creation: `init: {admin: "$grant:<name>-admin"}`, from a registry entry the plan makes for it. The Admin User keeps the dual (through the run's `left` ends). The Provider takes `withdraw {types}` and `allow {types}` only through that end, records them in its state, and refuses `prov` of a withdrawn type at intake. The operator tool calls each Provider. | a new admin channel per Provider in the definitions; two Provider operations; no Core contract change beyond the Provider's own SEL6 operations |
| B | Each Provider holds an end to the Configurator (a grant at creation), and asks it, per `prov`, whether the type is withdrawn; the answer is read in a commit before the spawn. | a call per provisioning; the Configurator must stay reachable |

Under either option, a provisioning admitted just before the withdrawal can still spawn after
it. C4 revision 2 tolerates that: nothing is deleted at uninstall, and such an executor is
reported `unhostable`.

**C4. Uninstall (revision 2): hosting stops; removing artifacts is separate.**

Revision 1 counted executors and then uninstalled. That cannot exclude a direct spawn of the type
by another executor holding a legitimate capability, after the count. A Worker credential
controls who *runs* a type, not who *creates* one. The Engine is not given a type registry or a
package-aware scheduler. Instead:

1. **`uninstall {package}`** ends hosting. It is committed when:
   - the package is withdrawn;
   - every Provider acknowledged the withdrawal (C3);
   - the supervisor has disabled the package's credential.

   It removes the package from the lock, and **deletes no artifact**.
2. **An executor of an uninstalled type** may still exist, or be spawned later by a direct or
   delayed path. It waits, with its state committed, and nothing is lost. The supervisor's
   `unhostable` report lists it, from the Engine's executor view by type. To host it again, the
   operator re-installs the version, from the retained artifacts (step 3), as a new switch with
   a new credential.
3. **Artifacts are retained** while any of these names their `(package, version, digest)`:
   - the current lock;
   - a lock committed at or after the Engine's horizon, which a restore could bring back;
   - the lock of a retained backup;
   - an executor of their types in the current history.

   Retained artifacts are content-addressed and kept in the artifact store (`out/wheels`, the
   lifecycle tool's store).
4. **Purge** deletes artifacts no longer retained. It runs only **inside a quiesced boundary**:
   - every Worker credential of the system is disabled first (E-10), so no commit, and so no
     spawn, can happen;
   - the executor count by type is read;
   - the purge removes only what step 3 no longer retains;
   - new credentials are then added and the Workers restarted.

   The quiesced boundary uses only E-10, with no package semantics in the Engine. Outside it,
   nothing is ever deleted.

**C5. Restore (revision 2): no execution under the wrong version, no revived credential.**

1. **Quiesce** before the restore: disable every package credential of the system (E-10). Rights
   are revoked, so no Worker of any version can acquire or commit. The Engine restore also ends
   every right.
2. **Restore**, with `expected_generation`, inside the SEL-04 procedure when external effects are
   possible (its X5 steps 1–3 come first).
3. **Check:**
   - `restore_problems`: every locked wheel is available with its digest;
   - the withdrawn types come back with the Providers' restored states (C3).
4. **New credentials.** For each version the restored lock names, the supervisor adds a **new**
   credential (a new name with a new epoch suffix, and a new token) and starts its Workers. A
   disabled credential is never enabled again: E-10 has no enable operation. A Worker still
   holding an old token can never act again.
5. An unfinished switch in the restored lock (`switch.phase`) is continued from its phase (C2),
   with new credentials.

Between steps 1 and 4 nothing executes. Execution resumes only under the restored lock's
versions.

**C6. Where it runs.**
- The supervisor's lock reading and credential reconciliation belong to a platform tool:
  `entelia-packages`, replacing `scripts/packages.py` and the lifecycle parts of
  `scripts/artifacts.py` (PKG-05).
- SEL keeps its logical policy: the Configurator's lock, compatibility and withdrawal, and the
  Provider's refusal.

## 3. Engine change E-10 (generic; revision 2)

Worker credentials held in the store, as access control on the API. No package, version or SEL
notion.

| Operation | Meaning |
|---|---|
| `POST /v1/admin/worker-credentials` `{name, token_sha256, classes?}` | adds an **enabled** credential. A name is used once, ever: adding a name that exists, enabled or disabled, is `409 exists`. A repeated identical request answers the existing one |
| `POST /v1/admin/worker-credentials/disable-all` | the disaster-recovery bootstrap (E10-10): every credential disabled, every right under one revoked, in one transaction |
| `POST /v1/admin/worker-credentials/{name}/disable` | **permanent.** In one store transaction it marks the credential disabled and revokes every right acquired under it. Repeating it changes nothing |
| `GET /v1/admin/worker-credentials` | every credential: name, classes, `enabled` or `disabled` (with the time), and the rights it holds; `unrestricted_token` and `quiesced` (E10-08) |

- **No enable, no reissue.** Re-hosting uses a new credential (C2, C5).
- **A name or a token digest is used once, ever.** Adding a credential whose name or
  `token_sha256` equals that of any existing credential, enabled or disabled and whatever its
  name, is `409 exists`; the same request repeated answers the existing one. The digest of the
  unrestricted token cannot be added either.
- **Provenance.** Every right records the credential it was acquired under. Acquire, commit,
  release, renew and input reads check, in their own store transaction, that this credential is
  enabled; a disabled one gets `403 forbidden` (refused: nothing happened).
- **Every Engine** on the store reads the same table, in the same transactions. It is kept across
  restarts.
- **A restore never changes the table.** Credentials are access control, outside the logical
  model (architecture.md §3.11), so a restore revives nothing.
- `worker_credentials_file` stays as the initial set, loaded once into the table. The global
  `worker_token_file` token is unchanged.
- Updated with it: SDK (the Admin client), OpenAPI, the CLI, the Console's Admin view, and the
  conformance checker (no commit under a disabled credential's right).

**Acceptance criteria** (production.md §8.6; worded as in the Engine's `api.md` §2.1, built in
`feature/e10-credentials` at 557509b):
- **E10-01:** a disable marks the credential disabled and revokes every right acquired under it in
  one transaction.
- **E10-02:** a commit, acquire or renewal racing a disable lands before it (its right is then
  revoked by the disable) or is refused; never after it and applied.
- **E10-03:** every Engine on the store applies the same table.
- **E10-04:** a disabled credential stays disabled across restarts.
- **E10-05:** a restore never changes the table and never revives a credential or a right.
- **E10-06:** no credential, and not the unrestricted token, can use a right acquired under
  another (`403 forbidden {reason: "other_credential"}`).
- **E10-07:** adding a credential whose name or `token_sha256` equals that of any existing
  credential, enabled or disabled and whatever its name, is `409 exists`; the same request
  repeated answers the existing one.
- **E10-08:** the `worker_token_file` token is accepted for every Worker name and class, under no
  credential of the table, so no disable stops it. A deployment that must be able to stop every
  Worker sets `server.unrestricted_worker_token = false`; the server then neither reads nor
  creates the file. It cannot be added as a credential (`409 exists`), and the listing states
  whether this server accepts it (`unrestricted_token`) and is `quiesced` only when every
  credential is disabled and it does not.
- **E10-09:** a store from before E-10 is upgraded with no credential and every held right the
  unrestricted token's.
- **E10-10:** after the store is replaced by an older backup, the recovery step
  `POST /v1/admin/worker-credentials/disable-all` disables every credential (old tokens, including
  any disabled after the backup, are refused from then on); fresh credentials are then added under
  new names and tokens.

Branch `feature/e10-credentials` in the Engine repository. Engine `develop` stays frozen until the
user decides the tag question.

## 4. Tests

| Test | Passes when |
|---|---|
| switch under load | executors busy throughout; after `fencing`, no commit by the old credential (the Engine's refusals counted); every executor served by `to`; oracle conforming |
| supervisor crash at each phase | restarted, it continues from the committed phase; no state where neither version can run is left behind; no old commit after `fencing` |
| stale machine | an old Worker with a stale lock file is refused at `fencing`, whatever its file says |
| switch during an effect | the old Worker cut off inside a `nonrepeatable` call: `uncertain`, never repeated |
| switch racing a restore | a restore to before the upgrade during `activating`: after C5, only the restored versions run, under new credentials; the old tokens stay refused |
| withdrawal is committed | a Provider whose Worker has no lock file refuses a withdrawn type; restored to before the withdrawal, it provisions it again |
| delayed provisioning | a `prov` request sent before the withdrawal and delivered after it: refused |
| direct spawn after uninstall | another executor spawns the type after `uninstall`: it waits, is listed `unhostable`, and is hosted again from the retained artifacts; no state lost |
| purge | outside a quiesced boundary: refused; inside it: removes only unretained artifacts; a restore point above the horizon still restores |
| E-10 | disable atomic with revoke (a commit racing it either lands before or is refused); three Engines see one table; kept across restart; a restore changes nothing; a name never reused |

## 5. Decisions asked

- Choose C3's path: A (recommended) or B.

- Approve the revised C2, C4 and C5. C1, C3 and C6 were approved in principle on 2026-12-16.
- Approve E-10 as specified in §3. Its development on a separate branch is already approved.
