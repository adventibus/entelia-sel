# Restoring a system that acts outside

A restore takes the system's states back. It takes back nothing the Tools did outside: files, commands,
calls to other services. This is the administered procedure for a system with Tools of any class but
`read` (Sandbox, MCP, Workspace, Auth). It keeps a restored history from repeating an effect, and it
says which effects no longer have a history. It undoes none. Design:
[`../spec/proposals/external-effects.md`](../spec/proposals/external-effects.md).

`entelia-effects` is installed with `entelia-std` (or `python -m entelia_std.effects_admin`). Run it as the user
the Workers run as, on their host. Below, `E` stands for:

```sh
entelia-effects <command> --ledger /srv/entelia/effects/tools.sqlite \
  --engine http://127.0.0.1:8700 --admin-token admin.token --worker-token worker.token
```

Every command prints JSON. It exits 0; 1 when `drain` is not done or a command was refused (the reason is on
stderr); 2 when the ledger cannot be used.

## 1. Setting up a system

1. Make a namespace: `python -c "from entelia_std.effects import new_namespace; print(new_namespace())"`.
   Keep it with the deployment's configuration.
2. Start the Engine, then `E init --namespace <ns>`, once, before any Worker runs. It refuses when a
   ledger is there, when a Tool is bound to one, and when a Tool has an intent made under one. An
   installer that makes the Engine's store itself can make the file before it, with no Engine running:
   `effects_admin.create(path, ns)`, **only when that store does not exist yet**.
3. Give every Worker that hosts a Tool `effect_ledger` (the same file) and `system_namespace`; the
   gateway too, if it is to show abandoned effects.
4. `bootstrap(plan, lock, namespace)`.

**A system built before there was a ledger** keeps its state. Until it is given one, its Tools answer
no call of a class other than `read`: conversations wait at their first use of the Workspace, the Sandbox, a tool server or
a credential, and the Workers report `ledger_unavailable`. To give it one:
1. Stop the Workers of the Tools. Leave those of the Configurator and the Engine running.
2. As the Admin User, send `{"op": "call", "key": "effects:namespace", "to": "bootstrap:lookup", "req": {"op": "namespace",
   "set": "<ns>"}}`. The answer, `{"ok": {"namespace": …}}`, is the namespace to use: it may have one already.
3. `E init` (it takes the committed namespace). What a stopped Worker left open is answered `uncertain` and never run again.
4. Put both settings in the configuration, and start the Workers.

Do this only for a system that never had a ledger, and not after restoring one to a point before it had: then use
`recover` from the last ledger.

The file and `<ledger>.head` belong on a local disk of the one host the pool runs on, never on a
network file system. **Never make a missing ledger again in a start script.** A Worker without it refuses to
invoke, and that is the protection.

**In containers** run the command inside the Tools' Worker container (it has the file, and sees that Worker's
processes). Give that container a fixed hostname. Whether a process of an earlier container has ended cannot be proven from a new
one: a call such a container was killed in stays in `drain`'s `running`, and its effect can be settled as `happened`
only, unless its service has a check. Stop the container gracefully, after `drain`, where you can.

## 2. A backup set

The store first, the ledger after it, effects fenced over both:

```sh
E fence --by alice --reason backup
E drain --wait 120                       # 1: something still runs; wait again
entelia-server backup state-2026-12-17.db
E backup --by alice --to ledger-2026-12-17.sqlite
E unfence --by alice
```

`backup` writes the copy and its recovery range, `<copy>.range.json` (the Engine's journal length
and horizon, the ledger's `seq` and head). Keep the three files together, with what `entelia-packages … references` prints. While a set is kept, no row that
a restore from it could need is pruned. Once it is deleted: `E drop-backup <range id> --by alice`.

## 3. Restoring the Engine to an earlier point

| Step | Command |
|---|---|
| 1. Fence: no new effect starts; open intents wait, unanswered | `E fence --by alice --reason "restore to 1200"` |
| 2. Drain. `without_an_end` lists the calls the ledger knows no end of: they are uncertain | `E drain` |
| 3. Check the ledger, and back it up | `E check`, then `E backup --by alice --to before-restore.sqlite` |
| 4. Restore, at the generation you read | `POST /v1/admin/restore {"prefix": 1200, "expected_generation": g}` |
| 5. Reconcile: each call's place in the history there is now | `E reconcile`, then `E effects` |
| 6. Packages and credentials: the Workers of the versions the restored state names | below |
| 7. Let effects start again | `E unfence --by alice` |

**With per-version Worker credentials** (`entelia-packages`,
[`../spec/proposals/package-switch.md`](../spec/proposals/package-switch.md) C5), steps 4 and 6 are one command, between steps 3
and 5: `entelia-packages … restore-reconcile --prefix 1200 --expected-generation g`. It disables every
Worker credential, restores, checks the artifacts and issues new credentials. The Workers it starts do
not invoke anything: effects are still fenced. Without them, check the restored lock with
`entelia-packages … check-lock <lock.json>` and start the Workers it names.

`effects` gives three things for each call, each on its own evidence:

| | |
|---|---|
| `intent` | `applied`; `rolled_back`: **abandoned**, the restore removed the commit that intended it; `unknown`: beyond retention |
| `effect` | `finished`, `failed` (it ended with an error: it may still have acted), `running`, `unknown`, `none` (never started) |
| `result` | the commit that recorded the answer: `applied`, `rolled_back`, `unknown`, `none` |

After step 5 the gateway shows the users their sessions' abandoned effects
(`GET /v1/sessions/{id}/effects`). A restored history that comes to the same call again does not make
it: the call is answered `uncertain`, and its user says what became of it.

A restore from a backup file is the same, with the store's file put in place at step 4 while the Engine
is stopped (and then `entelia-server credentials disable-all` and `entelia-packages … recover`, where
those credentials are used). **The ledger is not put back with it:** the present one, ahead of the store, is the safe one.

## 4. Settling an uncertain effect

The user does, through the gateway ([`../spec/user-api.md`](../spec/user-api.md), "Uncertain effects").
The operator helps with what is known: `E evidence <call_id>`, with `--bodies` for the result kept.
`not_happened` is accepted only when the call can no longer complete:
- the service's own check says so, where the Tool has one;
- the backend's declared deadline has passed since the Worker's call ended;
- or every process of it on this host is gone, the Sandbox's copy holds no change that the next command
  would write to the Workspace, and the user says what was looked at.

A dead Worker, a timeout or `failed` is not enough. An MCP server that states neither a deadline nor a
check can therefore be settled only as `happened`.

## 5. A ledger that is lost or cannot be used

The Workers say why in their health report and log (`health_dir`). Nothing is invoked meanwhile.

| | Meaning | What to do |
|---|---|---|
| `ledger_unavailable` | missing, another system's, damaged, or older than what a Tool has committed | put the right file back; else recover |
| `ledger_incomplete` | it does not end where its head file says: effects may be missing from it | recover |
| `fenced` | an operator fenced it | `E unfence`, when done |

Recovery is a decision, recorded with its author:

```sh
E recover --by alice --reason "disk lost" --from ledger-2026-12-17.sqlite   # a backup and its range
E recover --by alice --reason "…" --accept-gap                              # the file in place, as it is
E recover --by alice --reason "…" --accept-gap --empty                      # nothing is left
E reconcile; E effects; E unfence --by alice
```

- The file replaced is kept beside the new one.
- Every intent open now is blocked: it will be `uncertain`, and is never invoked.
- What was done after the backup is in no ledger. The gap is recorded, and `effects` shows it, with the
  calls the Tools' states still name (`unknown_in_gaps`). Every effect of that time is `unknown`.
- **If the Engine too goes back to before the end of the gap, a call made in the gap can come again and
  be made again, and nothing notices.** Nothing can: both records of it are lost. Keep the present
  ledger whenever it exists; and after losing both, check the outside services before `unfence`.
- Stop the Workers first. The ledger stays fenced until you unfence it.

## 6. Pruning

`E prune` removes the calls older than 90 days (`--audit-days`) that can never be made again: ended and
settled, every commit of theirs forgotten by the Engine (`/v1/admin/forget`) and by every backup kept,
and not executable from the state at the horizon nor from the present one. Unresolved calls stay, and so
do those whose end is not known. Age alone removes nothing.
