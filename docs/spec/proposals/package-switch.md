# Package version switch, withdrawal and uninstall (package lifecycle P0), revision 1

Status: **proposal, for approval**. Production plan §8.3, P0 "Package lifecycle: safe version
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
  - Its name is `pkg-<name>-<version>-<digest8>`.
  - Its `classes` are the package's program types (api.md: scoped Worker credentials, the
    `typed-state` classifier).
- A Worker of that version holds only that credential, so it can acquire and commit only
  executors of its package's types.
- The deployment's supervisor (the platform tool, §2 C6) keeps the set of enabled credentials
  equal to the versions in the committed lock.

**C2. The version switch.**
1. **Upgrade.** The Configurator commits the new lock, refused unless compatible
   (`lock.incompatible`, unchanged). This is the decision.
2. **Cut-over.** The supervisor reads the committed lock and **disables the old version's
   credential** (E-10). In one Engine transaction:
   - the credential stops being accepted;
   - every right held by its Workers is revoked (the existing revoke).
3. **Start.** The supervisor starts Workers of the new version under the new credential. Their
   executors move over as after any Worker's loss (C2): the states are committed and nothing is
   lost.

**What this bounds:**
- After step 2, the Engine refuses every acquire and commit of the old code (`403`; the rights
  are revoked, so `stale_right`). This is enforced by access control, not by polling (P1, P2).
- Between steps 1 and 2, old code may still commit. The upgrade's compatibility rule makes those
  states and pending operations readable by the new code, which is the existing guarantee.
- An old-version effect cut off by step 2 is `uncertain`, reported, and never repeated
  automatically (H_NR; decision 1).
- The Worker's own lock poll stays, as a faster exit. It is no longer what makes the switch safe.

**C3. Withdrawal is committed state.**
- `withdraw` and `allow` stay Configurator operations.
- The Configurator also sends the change to every Provider it configured, as a call through its
  existing ends to them.
- Each Provider records the withdrawn types in its own state, and refuses `prov` for them at
  intake from its committed view, never from a file (P3).
- The Configurator records which Providers acknowledged. A restore brings the decision back with
  its generation.
- `runtime.withdrawn` and its file read are removed.

**C4. Uninstall.**
`uninstall {package}` is committed only when all of these hold:
- the package is withdrawn;
- every Provider acknowledged that withdrawal (C3);
- the supervisor has **disabled the package's credential** (E-10), so no Worker can run its
  types;
- the executor count is read **after** both, from the Engine's admin view, and is zero.

The count is still the caller's reading, but its premises close every creation path:
- no Provider provisions the types (C3, committed);
- an executor of the types spawned by some other program could only exist without a Worker able
  to run it, and is seen by the count, which then refuses the uninstall;
- a delayed provisioning request reaches a Provider that refuses it.

The Configurator records the journal length of the count, and refuses an uninstall whose count is
older than its last acknowledgement.

**C5. Restore.** Before Workers resume on a restored generation, the supervisor:
- runs `restore_problems` (every locked wheel available, with its digest; unchanged);
- **reconciles the credentials to the restored lock**: it enables the restored versions'
  credentials and disables every other one (E-10);
- starts Workers for the restored versions.

The withdrawn state comes back with the Providers' restored states (C3). Restoring to before an
uninstall needs the package's artifacts, which the retention rule keeps (PKG-12, PKG-13).

**C6. Where it runs.**
- The supervisor's lock reading and credential reconciliation belong to a platform tool:
  `entelia-packages`, replacing `scripts/packages.py` and the lifecycle parts of
  `scripts/artifacts.py` (PKG-05).
- SEL keeps its logical policy: the Configurator's lock, compatibility and withdrawal, and the
  Provider's refusal.

## 3. Engine change E-10 (generic)

- `POST /v1/admin/worker-credentials` `{name, token_sha256, classes?}`: add a scoped credential.
- `POST /v1/admin/worker-credentials/{name}/disable`: disable it. In one store transaction it
  revokes every right held by Workers acting under it, then refuses the credential. Repeating the
  call changes nothing.
- The credentials live in the store, so they are the same for every Engine on it, and are kept
  across restarts. `worker_credentials_file` stays as the initial set.
- A restore does not change credentials: they are access control, outside the logical model
  (architecture.md §3.11). C5 reconciles them explicitly.

This is access control on the API, with no package or SEL concept. Engine `develop` is frozen, so
E-10 waits for the tag decision, on a branch.

## 4. Tests

| Test | Passes when |
|---|---|
| switch under load | executors of the package busy throughout; after the cut-over, no commit by the old credential (Engine refusals counted); every executor served by the new version; oracle conforming |
| stale machine | one old Worker with a stale lock file: refused at the cut-over, whatever its file says |
| switch during an effect | the old Worker cut off inside a non-repeatable call: `uncertain`, reported, never repeated |
| switch racing a restore | a restore to before the upgrade during the cut-over: after C5, only the restored version's Workers run; nothing stale commits |
| withdrawal is committed | a Provider whose Worker has no lock file refuses a withdrawn type; restored to before the withdrawal, it provisions it again |
| delayed provisioning | a `prov` request sent before the withdrawal, delivered after it: refused |
| uninstall race | an executor provisioned between the count and the uninstall is impossible (C4 premises); a stale count is refused |
| restore after uninstall | restored to before it: the artifacts are present, the credential re-enabled, executors resume |

## 5. Decisions asked

- Approve C1–C6.
- Approve the Engine change E-10, to be made on a branch while Engine `develop` stays frozen.
