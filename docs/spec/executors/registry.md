# Registry (`std.registry`)

It builds on the shared contract in [`README.md`](README.md): requests and answers (§1, §2), ends (§6), limits (§7),
the implementation standard (§8a), timed duties (§8b), late answers (§8c). Code references
are to `packages/core/src/entelia_core/registry.py` at `d0172a4` unless another file is named; `keyed.py` is
`std/src/entelia_std/keyed.py`. Formal names (SEL5, SEL8, C5, C6, C11.1, R-2, R-5) are those the code cites; nothing
here changes Formal or the Engine. A change from `d0172a4` is marked **[v0.1]** in Part I and **[change n]** in Part
II (the list is II.9); everything else is what the code does.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Registry keeps a table of names. Each name stands for an endpoint the Registry holds, with an
  optional description. It answers three questions: give me a new end to the service called `n` (`lookup`), find `n`
  here or in the registry above (`resolve`), and which names have this description (`list`).
- **Who changes the table.** Only the holder of an admin end: `register`, `unregister`, `create`, `approve`,
  `grantAdmin`. It also keeps a record of its members and moves a member to another registry (`members`,
  `migrateOut`).
- **It never relays a call to a service.** Once a caller holds an end to a service, it talks to that service
  directly; the Registry is not on that path and never sees those calls. The only message it sends upward is its own
  `resolve` question to the registry above (a forward), whose answer, an end, it passes down. It sends nothing on an
  end it holds for a name.
- **What it does not do.**
  - It knows nothing of the services it lists. It never checks, narrows or wraps them. A `lookup` gives exactly what a
    plain duplicate of the service's end gives; the service decides what that end may do.
  - It is not a way to get authority. A name grants nothing; a description grants nothing; an end from a `lookup` lets
    its holder ask, and the service may still refuse.
  - It never takes back an end it has handed out. `unregister` removes a name; ends already passed on keep working.
  - It runs no backend, makes no outside call and has no timed duty.
- **It is never required.** A caller that holds an end to a Workspace, Model, Sandbox, MCP, Auth or Interaction
  executor calls it directly and never touches a Registry. A Registry is there for discovery by name, when a caller
  has no end yet.
- **Scoped services are not found here.** A Workspace or an Auth end carries authority in that service's state (a
  scope, a principal). A plain duplicate carries none, so a `lookup` of such a service gives an end that is answered
  `refused(no_scope)` by a Workspace, `refused(unbound)` by Auth and by an MCP executor with `ends: bound`. Scoped ends
  are passed on by their holder, never through a lookup (the Session Provider keeps them out of a session's registry,
  [`session.md`](session.md) §2).
- **What may differ between Registries:** whether it has a registry above (without one, `resolve` is `lookup`),
  whether it has a migration end, the table it was created with, and its approved types (§2). A Registry has no
  `describe` and no backend; every Registry behaves the same.

## 2. Endpoint

- **Creation fields** (the type's descriptor): `table` (name → `{end, desc?}`), `admins` (at most one end),
  `environment` (the registry above, optional), `migration` (at most one end), `approved` (the types this Registry may
  `create`, at most 1,024 names of at most 128 characters) and `approved_at` (the version of that list, 0 by default).
  `approved` is the part of the system's approved package set (the Configurator's lock, [`admin.md`](admin.md) §4.3)
  this Registry judges by. Root gets the lock's types at bootstrap; a Registry made by `create` gets the list its
  creator puts in `init`.
- **Obtaining an end:** from its creator (`env` of an Agent or a session target), from a `lookup` in another registry,
  as the entry of a `create`, or as a new admin end from `grantAdmin`.
- **Duplicating:** any end may be duplicated by its holder; a duplicate is a **use end** (§3), whatever it was
  duplicated from.
- **Lending** (README §6): `lookup`, `resolve` and `grantAdmin` lend a new end, transferred with the `ok`. A refused
  request transfers nothing.
- **Taking:** `register` takes the end transferred with the call; `create` keeps the child's end.
- **Giving back:** a looked-up end is a channel to the service, so the caller gives it back to the service, not to the
  Registry. A caller gives its own end to the Registry back (README §6) when done; the Registry then closes that
  channel and forgets everything recorded for it.
- **What the Registry never does** (R-2): give back, close or transfer an end that is registered under a name.
- **An unregistered end** is given back to its service once nothing depends on it (§4.5).

## 3. Authority

| End | What it carries | How it is obtained |
|---|---|---|
| **use end** | `lookup`, `resolve`, `list`; the `member`, `leave` and `release` notices | any end to the Registry, and every duplicate |
| **admin end** | everything a use end may, and `register`, `unregister`, `create`, `approve`, `grantAdmin`, `members`, `migrateOut`; the `Stop` notice | the creation field `admins`, or the `ep` of `grantAdmin`. **A duplicate of it is a use end only:** admin rights belong to the one end, not to holding a channel |
| **migration end** | `offer`, `consent`, `moved` from another registry, for member migration (SEL5.5) | the creation field `migration`, or `create {mig: true}` |

- **Authority comes from the end a request arrived through.** The request's content (a name, an `ep` field) grants
  nothing.
- A change or record operation through a use end is `refused(not_permitted)`.
- A `Stop` through a use end is read and means nothing.
- **A narrower Registry** is another Registry. There is no `narrow`: a parent that wants a child to see fewer names
  spawns a registry with only those entries (`docs/spec/agent.md` §5.7, "The child's own registry").

## 4. Operations

Requests and answers are as README §1, with `req.op` as below. Every operation's request has a schema: a field
missing, of the wrong type, or unknown is `refused(bad_request)`; an unknown `op` is `unknown_op`, a request too large
for its answer's room `too_large`.

### 4.1 `lookup` (any end)

- **Request:** `{op: "lookup", name: text}`.
- **Answer:** `ok {ep: EndRef}`: a new channel to the named service; `ep` is transferred to the caller with the answer.

### 4.2 `resolve` (any end)

- **Request:** `{op: "resolve", name: text, budget: int ≥ 0}`.
- **Answer:** as `lookup`. If the name is not in this table, `budget > 0` and this Registry has a registry above, it
  asks that one with `budget − 1` and passes its answer on, with the end transferred down. A name registered here while
  the question was out is answered from here.

### 4.3 `list` (any end)

- **Request:** `{op: "list", filter?: {key: value}, limit?: int (1..256, default 256), cursor?: text}` (README §7).
- **Answer:** `ok {entries: [[name, desc | null], ...], next?: text}`, sorted by name: every entry whose description
  has every key of `filter` with an equal value. `next` is present if and only if the page was cut; the next page
  starts after the last name shown.

### 4.4 `register` (admin end)

- **Request:** `{op: "register", name: text, ep: EndRef, desc?: map}`. The end `ep` must be transferred to the Registry
  together with the call (C3.3). **Answer:** `ok {}`; the Registry now holds `ep` under `name`.
- There is no replacement. To change an entry, `unregister` then `register`.

### 4.5 `unregister` (admin end)

- **Request:** `{op: "unregister", name: text}`. **Answer:** `ok {}`.
- The end is given back to the service (README §6) as soon as nothing depends on it: no other name holds that end, it
  is not an admin, migration or environment end, and no request in progress uses it. Formal allows it: contract R lets a
  registry return any endpoint that is not designated by an entry (`spec/core.md`, "Retention, derived").
  Unregistering is neither `Stop` nor revocation: ends handed out earlier by `lookup` are other channels and keep
  working.

### 4.6 `create` (admin end)

- **Request:** `{op: "create", name: text, type: text, init: map, move?: [text], desc?: map, mig?: bool}`. In `init`,
  the text `"$self"` stands for the child's end of its channel to this Registry, `"$grant:<entry>"` for an end to that
  entry given to the child: a new duplicate, or, for entries in `move`, the entry's own end, which leaves the table.
- **Answer:** `ok {}`. The child is spawned, given its ends and entered under `name`, atomically with the answer.
- **Why `move`:** a scoped or admin end is moved, because a duplicate of it carries no scope (§1).
- **What `type` means is judged from committed state.** A `type` not in `approved` is `refused(not_approved)`, on
  every Worker alike. A type in `approved` is served; a Worker that lacks its descriptor does not judge it (it answers
  nothing, and a Worker that has it serves the request).

### 4.7 `approve` (admin end)

- **Request:** `{op: "approve", types: [text], at: int ≥ 1}`: the whole approved list, replacing the current one, as
  version `at`.
- **Answer:** `ok {at: int}`. A version `at` at or below the current one changes nothing and is answered with the
  current version (a repeat or a late relay); a higher one replaces the list.
- **Who sends it:** whoever keeps the Registry's list in step with the system's lock. For Root, the operator's tool
  relays each lock change that adds or removes types, with the lock's `generation` as `at` (`admin.md` §1.2, §10).
  Nothing already made or entered changes; only later `create`s are judged by the new list.

### 4.8 `grantAdmin` (admin end)

- **Request:** `{op: "grantAdmin"}`. **Answer:** `ok {ep: EndRef}`: a new admin end, transferred.

### 4.9 `members`, `migrateOut` (admin end)

- **`members`** `{op: "members"}` → `ok {members: [EndRef]}`: references only, nothing transferred; the member record
  as it was committed when the request is answered.
- **`migrateOut`** `{op: "migrateOut", ep: EndRef, to: text}` → `ok {}` once the member has moved to the registry
  entered as `to`.

### 4.10 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | the caller will not use keys below `below`; recorded answers below it go |
| `member`, `leave` | a member, through its environment end | join or leave the member record. `member` counts only through an end toward a caller (not one the Registry holds toward a registered service, its registry above or a migration peer); `leave` only from a member. Otherwise it is read and dropped |
| `Stop` (wire tag `stop`) | an admin end only | end this Registry once no member, forwarded question or migration is left |
| `offer`, `consent`, `moved` | registries, through migration ends | member migration (SEL5.5) |

## 5. Results

A Registry **never answers `uncertain`** (§6), so every `refused` means that nothing changed.

| Operation | Refusals |
|---|---|
| every operation | `bad_request`, `unknown_op`, `too_large`; `conflict` (a change's key reused with another request) |
| `lookup` | `not_found` (no such name); `unavailable` (the service has given its end back, or the caller's own end is gone) |
| `resolve` | `not_found`; `unavailable`; `migrated` (the caller moved to another registry while the question was out); any refusal of the registry above, passed on as it is |
| `list` | `cursor_stale` (the table changed since the cursor's page) |
| `register` | `not_permitted`; `bad_register` (name taken, or `ep` not received) |
| `unregister` | `not_permitted`, `not_found` |
| `create` | `not_permitted`; `bad_create` (name taken); `not_approved` (`type` not in `approved`); `bad_grant` (`move` names an entry not granted, a granted entry is missing or not held, or `move` names a member's end); `bad_init` (the type's descriptor refuses the filled `init`) |
| `approve`, `grantAdmin`, `members` | `not_permitted` |
| `migrateOut` | `not_permitted`; `bad_migration` (not a member, `to` not a migration entry, or a move of it already under way); `unavailable` (either end gone before the move) |

**What the caller does:**

| Answer | What to do |
|---|---|
| `ok {ep}` | use the end; give it back (`transfer(e, e)`) when done |
| `refused(not_found)` | the name is not here (or above, for `resolve`). Nothing changed |
| `refused(unavailable)` | the service is gone, or you are. Nothing changed. Do not retry the same lookup in a loop |
| `refused(not_permitted)` | you sent a change through a use end. Nothing changed |
| `refused(conflict)` | you reused a key with another request. Nothing changed by this call |
| `refused(cursor_stale)` | the table changed since your first page; list again from the start |
| `refused(not_approved)` | the type is not in this Registry's approved list; nothing changed. Approve it first, or use another type |
| any other refusal | nothing changed |

## 6. Effects

- **No outside effect.** The Registry makes no outside call and has no effect class. Every change takes effect
  atomically with its answer: there is no moment at which a child exists and its entry or answer is missing. So no
  answer is `uncertain`, and a caller never settles anything with a Registry.
- **Repeat safety.** Changes (`register`, `unregister`, `create`, `approve`, `grantAdmin`) are recorded by
  `(end, key)` until released: the same key and request gets the recorded answer, with no second effect; another
  request under the same key is `refused(conflict)`. `lookup` and `resolve` are not recorded (the lending exception of
  README §1): a repeat makes another new end, harmless apart from the extra end, which the caller should give back.
  `list` and `members` are reads.
- **A lost Registry Worker never loses an answer:** an unanswered request stays unread and is served by the next
  Worker. A caller simply waits.

## 7. Concurrency

- **Requests taken together** are served as if lookups and resolves came first (judged by the table as it was), then
  at most one change, then listings (which see the change). A second change waits for the next turn.
- **`members`** answers the member record as committed when it is answered.
- **The same key and request while the first is still being served** waits; answers to different keys come in any
  order.
- **A listing across pages** is one table: a cursor carries the table's version, and a cursor from an older version is
  `refused(cursor_stale)`.

## 8. Lifecycle

- **Creation:** by its creator with the fields of §2; it may live as long as the system.
- **Ending words** (README §6): only the `Stop` notice, through an admin end. It takes no `stop` request, `close` or
  `dispose`; `unregister` removes a name and ends nothing.
- **On `Stop`:** requests still arriving are served; once no member, forwarded question or migration is left and nothing
  is owed, every end goes back to the owner of its other end and the Registry terminates. Ends lent earlier are other
  channels and keep working. Nothing is reported: there are no outside resources.
- **No timed behaviour.** Nothing a Registry does depends on time, so a Registry spawns no Wait and holds no Worker
  while idle.

## 9. Limits

- **Bounds.** The whole state stays within the service limit (`bounds.service`). A request whose answer has no room is
  left unread and the caller waits; at most 32 requests are being served at once.
- **Listings** are paged (§4.3).
- **Lifetime and clean-up.** Entries until `unregister`; an unregistered end until nothing depends on it (then given
  back at once, in the Registry's next activation); recorded
  answers until released or until the caller's end is given back; a member until it leaves or its end is gone; a
  migration until it ends. Nothing in progress is dropped.

## 10. Examples

A program that was given a registry end `r` and wants the model:

```python
# transition, OPEN
key = self.call(ctx, s.r, {"op": "lookup", "name": "model"}, "lookup")
# answered(...): out == {"ok": {"ep": ref}}  -> s.model = P.ep(out["ok"]["ep"])
# later transition: the program talks to the model directly; the Registry is not involved
self.call(ctx, s.model, {"op": "infer", "system": "...", "messages": [...], "tools": []}, "infer")
```

The same program, given the model's end directly at creation, skips the first step. Nothing else in it changes, and no
Registry is involved (`examples/compositions/analyst.py`).

---

# Part II: reference implementation

`Registry` over the shared keyed bookkeeping (`keyed.py`: `ServiceState`, `on_call`, `on_reply`, `call`, `reply`,
`send_answers`, `release_keys`, `close_returned`, `give_back`). Reusing it does not change the rows below, which are
this executor's own.

## II.1 What it provides

A name table and its discovery questions, usable by any executor with no Agent: `lookup` and `resolve` lend an end,
`list` reads descriptions; an admin end changes the table and creates approved children. Its users are session
targets and Agents (`env`), the Session Provider (spawns one per session), the Configurator and the Admin User (Root).
Required of others: the registry above answers §4.2 `resolve` and takes `release`; a migration peer speaks §4.10
`offer`, `consent`, `moved`; a child's descriptor is read locally (`packages.initial_payload`) for `bad_init`. A
registered service is required to do nothing: its end is only duplicated or moved.

## II.2 Message inventory

| In / out | Message | End | Keyed | Answer forms |
|---|---|---|---|---|
| in | `call {key, req}`, `op` of §4 | any end toward a caller | yes | `ok`, `refused` (§5) |
| in | `call` of the wrong shape, unknown `op`, too large | any | — | `unknown_op`, `too_large`; wrong shape counted |
| in | `reply {key, req, out}` to a forward | `environment` | yes (ours) | `ok {ep}` with an end transferred, or a refusal |
| in | `reply` matching no call of ours (late, after a migration, never asked) | any | — | none; counted (its end given back, [change 3]) |
| in | our own `call` returned unread on a channel whose two ends are ours | `environment`'s dual | — | none; the forward settled `refused(returned)` |
| in | `release {below}` | any | no | none |
| in | `member`, `leave` | an end toward a caller / a member's end | no | none |
| in | `Stop` | admin end (others: counted) | no | none |
| in | `offer {mu, ep}`, `consent {mu, ep}`, `moved {mu, ep}` | migration end (others: counted) | no | none |
| in | any other well-formed message, or bytes that are no message | any | — | none; counted (`keyed.on_other`) |
| out | `reply {key, req, out}`; with `lookup`, `resolve`, `grantAdmin` an end transferred | the caller's end | yes | — |
| out | `call {op: resolve, name, budget − 1}` | `environment` | yes | `reply` above |
| out | `release {below}` | `environment` | no | — |
| out | `offer`, `consent`; `moved` with the member's end transferred | a migration end | no | — |
| out | a child's spawn with its granted ends transferred | new channel | — | — |
| out | an end given back over itself (a retired end; an end that came with a stray or undeliverable answer [change 3]; every end at the end) | that end | — | — |

## II.3 Handlers

Shared rows come from `keyed.py` (`on_call`, `on_reply`, `settled`, `on_other`); `asked` and `answered` are the
Registry's hooks. No handler sends, spawns, transfers, closes or commits.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| H1 [now] | `call`, wrong shape | `P.is_call` false | `strays += 1` | `keyed.on_call` |
| H2 [now] | `call` too large, unknown `op` | size + room; `op ∉ OPS` | `answers += too_large / unknown_op` | `keyed.on_call` |
| H3 [now] | `call` with no room, the same `(end, key)` waiting, or an earlier key unread | `full`, `waiting`, `out_of_turn` | none; **defer** until an answer is sent or a key released / the first is answered / the earlier key is read | `keyed.on_call` |
| H4 [now] | `call` of a change or record op through a non-admin end | `via ∉ admins` | `answers += not_permitted` | `asked` |
| H5 [now] | `call` failing its schema | `Q.well_formed(req, SCHEMAS[op])` | `answers += bad_request` | `asked` |
| H6 [now] | `call members` / `migrateOut` (admin) | as H4, H5 | `later += job` (any control state) | `asked` |
| H7 [now] | `call lookup / resolve / list` or a change, control state not `SERVE` | — | none; **defer** until the control state is `SERVE` (Formal SEL5.2: what a commit reads it serves in that commit) | `asked` |
| H8 [now] | a second change in the same `SERVE` activation | a change already in `now` | none; **defer** until `now` holds no change | `asked` |
| H9 [now] | `call lookup / resolve / list` or a change in `SERVE` | — | `now += job` | `asked` |
| H10 [change 1] | `reply` to a forward, control state not `PASS_ON` | keyed match: key, end and request | none; **defer** until the control state is `PASS_ON` | `answered` |
| H11 [change 1] | `reply` to a forward in `PASS_ON` | as H10 | `calls`, `forwards` popped; `upstream += Answer(job, out)` | `keyed.on_reply`, `settled`, `answered` |
| H12 [now] | our own forward returned unread | both ends ours; matches `calls[key]` | settled `refused(returned)`; then as H10 / H11 | `keyed.on_call`, `settled`, `answered` |
| H13 [change 3] | `reply` matching no call | no `calls[key]` with that end and request | `strays += 1` (not on a channel both of whose ends are ours); an owned end named by its `ok.ep` → `returning += end` | `on_reply` (new override of `keyed.on_reply`) |
| H14 [now] | `release {below}` | — | `record` of that end below `below` removed | `on_release` |
| H15 [now] | `Stop` through an admin end / another end | `via ∈ admins` | `stopping = true` / `strays += 1` | `on_stop` |
| H16 [now] | `member` | `via` not held toward a service, the registry above or a peer (`held`), not already a member | `members += via`; otherwise `strays += 1` | `on_member` |
| H17 [now] | `leave` | `via ∈ members` | `members -= via`; otherwise `strays += 1` | `on_leave` |
| H18 [now] | `offer {mu, ep}` | `via ∈ migration`, `ep` an end, `mu` new | `consents += Consent(mu, member, via)`; otherwise `strays += 1` | `on_offer` |
| H19 [now] | `consent {mu, ep}` | matches an offer `(mu, member, to)` | that offer `agreed`; otherwise `strays += 1` | `on_consent` |
| H20 [now] | `moved {mu, ep}` | matches a consent and the member end is owned | consent removed; `members += member`; otherwise `strays += 1` | `on_moved` |
| H21 [now] | any other well-formed message; bytes that are no message | — | `strays += 1` | `keyed.on_other` |

## II.4 Private state

`RegistryState` over `ServiceState`; the whole state is at most `bounds.service()`. **Format 6** [change 1] (5 at
`d0172a4`: the control field gains `PASS_ON`, `MEMBERS` and `RETURN`, and `returning` is new; a format-5 state is refused, not
converted).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `phase` | `SERVE \| PASS_ON \| MEMBERS \| RETURN \| OFFER \| CONSENT \| MOVE \| ENDING \| ENDED` | the control state (II.5) | `ENDING`, `ENDED` ⇒ `stopping` |
| `stopping` | bool | an admin sent `Stop` | never back to false |
| `environment` | Endpoint \| None | the registry above | owned or None |
| `table` | name → `Entry{end, desc?}` | the names and their ends | names unique; every `end` owned when entered; never transferred while entered (R-2) |
| `version` | int | the table's version, carried by cursors | rises with every change of `table` |
| `approved`, `approved_at` | sorted list of text; int | the types `create` may make, and its version | no duplicates; `approved_at` only grows |
| `admins`, `migration` | set Endpoint | ends changes / migration notices are accepted from | each owned |
| `members` | set Endpoint | registered members | owned after each commit; disjoint from `table` ends, `retired`, `migration`, `environment` |
| `retired` | set Endpoint | ends of unregistered names still held | owned; not in `table` |
| `returning` [change 3] | list Endpoint | ends that came with an answer nobody can take, to give back | owned; given back by `RETURN` |
| `now` | list `Job` | requests read in this `SERVE` activation | **empty in every committed state**; at most one change |
| `upstream` | list `Answer` | forwarded answers read in this `PASS_ON` activation [change 1] | **empty in every committed state** |
| `later` | list `Job` | `members` and `migrateOut` jobs, answered on the committed record | < 32 with the rest |
| `forwards` | our key → `Job` | the request each forward serves | keys equal `calls` keys |
| `offers` | list `Offer{mu, member, to, job, agreed}` | members on their way out | ≤ 1 per member |
| `consents` | list `Consent{mu, member, to, sent}` | members on their way in | ≤ 1 per `mu` |
| `record` | list `Answer` | answered changes by `(via, key)` | ≤ 1 per `(via, key)` |
| `next_key`, `calls`, `links`, `answers`, `strays` | as `keyed.py` | our forwards, release marks, answers decided in handlers, counted strays | `calls` = forwards |

"< 32" is the shared rule that at most 32 requests wait (`keyed.Service.full`).

## II.5 State functions

Every state function shows at its top what it waits for, what it sends and where it goes. **K** is `upkeep`, doing
only README §8a's five things: send owed answers (`send_answers`), send `release` (`release_keys`), close returned
channels with their records (`close_returned`, `closed`; members whose end is no longer owned are such records), and
count strays (in the handlers). K starts no request and gives back no end [change 4]. The choice of the next state is
a pure lookup, `next_phase` [change 2], in this order: `PASS_ON` (a forwarded answer waits unread: `answer_waiting`),
`MEMBERS` (a `members` job), `RETURN` (an end to give back: `returns_due`), `OFFER` (a `migrateOut` job), `CONSENT` (an
unsent consent), `MOVE` (an agreed offer), `ENDING` (`stopping`, no member, forward, offer or `later` job, `quiet`,
nothing unread), else `SERVE`. Every state other than `SERVE` ends in `SERVE`,
so requests (deferred outside `SERVE`, H7) are never held behind a run of other states.

| State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery (Worker lost) | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 1] | serve the requests read: lookups and resolves, then the one change, then listings | requests in `now` (H9), or a change of view | `reply` (with a lent end); `resolve` to `environment`; a child's spawn and transfers (`create`) | C1 after every job: the reads, changes, answers and forwards together; C2 (implicit) holds K and the `enter` | `next_phase`; stays (rests) when it is `SERVE` | before C1: nothing committed, the requests unread again; after C1: answers, ends and forwards delivered once; K is redone | `serve`, `perform`, `do_lookup`, `do_resolve`, `do_list`, `do_register`, `do_unregister`, `do_create`, `do_approve`, `do_grantAdmin` |
| `PASS_ON` [change 1] | pass each forwarded answer on to its requester | `answer_waiting` | `reply` with the end from above transferred down; or the name looked up here on `not_found`; an end with no requester given back [change 3] | C1 after every answer: the reads and their replies together; then K | `SERVE` | before C1: the answers unread again, passed on by the next activation; after C1: each reply once | `pass_answers` (new), `pass_on` |
| `MEMBERS` [change 1] | answer `members` reads from the committed record | a `members` job in `later` | `reply` | C0 first (what handlers read, so the answer sees a committed record); C1 the answers; then K | `SERVE` | before C1: the jobs are in committed `later`, answered again; after: answered once | `answer_members` (new), `do_members` |
| `RETURN` [change 4] | give back ends nothing needs: retired ends no name, admin, migration, environment or request depends on (`depended`), and `returning` | `returns_due` | each such end over itself | K; one commit | `SERVE` | before the commit: still owned and recorded; given back once (removed from `retired` / `returning` in the commit that transfers) | `give_back_unused` (new), `depended` |
| `OFFER` [now] | start each requested move out | a `migrateOut` job in `later` | `offer {mu, ep}` on the `to` migration end, with a new channel `mu` | K; one commit per job (the offer and its record) | `SERVE` | before a job's commit: the job is still in `later`; offered again with a new `mu` (the earlier channel was never committed) | `offer`, `do_migrateOut` |
| `CONSENT` [now] | accept each member offered here | a `Consent` not `sent` | `consent {mu, ep}` per consent, together | K; one commit | `SERVE` | before the commit: sent again, once | `consent`, `consent_due` |
| `MOVE` [now] | move each agreed member out | an `agreed` offer | the member's forwards answered `migrated`; its end transferred with `moved`; the `migrateOut` answered | K; one commit per member (all of it together) | `SERVE` | before a member's commit: nothing sent; moved again | `move`, `detach` |
| `ENDING` [now] | give every end back | as `next_phase` names it | every end over itself | K; one commit | `ENDED`; `SERVE` if work or an unread message appeared | before the commit: `ENDING` again | `ending`, `give_back` |
| `ENDED` [now] | terminate | no end in view | none | the terminating commit | — | the next activation checks again | `ended` |

**`SERVE`.** Jobs are served in the order of §7: lookups and resolves (judged by the table as observed), the one
change, listings (which see it). A recorded change is answered from `record` (`conflict` if the request differs);
otherwise `do_<op>`. `create` checks, in order: name free (`bad_create`); `type ∈ approved` (`not_approved`); the
descriptor present on this Worker, else `NotHere` is raised before C1, nothing of the activation is committed, and a
Worker with the descriptor serves it; grants (`bad_grant`); the filled `init` (`bad_init`); then duplicates or moves the
grants, spawns, transfers and enters the child. `resolve` of a name not here, with budget and an owned `environment`,
sends the forward and records it in `forwards`; its answer comes in `PASS_ON`. C1 holds every read with its answer,
so `now` is empty in every committed state; this is what Formal SEL5.2's in-commit checker reads
(`conformance/src/entelia_conformance/registry.py`, `in-commit`).

**`PASS_ON`.** Entered only when `answer_waiting` holds: an unread `reply` on `environment` whose key is in
`forwards`, or our own forward returned unread on `environment`'s dual. Its handlers (H11, H12) take every such answer
in this activation; requests read meanwhile are deferred (H7). Per answer: the end from above, owned, and the requester
there → transferred down with `ok {ep}`; `not_found` → looked up here again (a name registered while the question was
out); an `ok` that cannot be passed on → `unavailable` to the requester, and the end from above given back [change 3];
any other answer passed on as it is. C1 holds the reads and the replies, so `upstream` is empty in every committed
state. The guard reads the view only to see messages this executor deferred, as `ENDING` does.

**`MEMBERS`.** The answer lists the member record of the commit's view. C0 (`ctx.commit()`, which commits nothing when
no handler ran) makes sure the notices read in this activation are committed before the answer, as SEL5.2's members
rule requires (`registry/members`).

## II.6 Ends

- **Obtained:** creation fields; an end transferred with `register`; an end from above with a forward's answer; a
  member's end with `moved`; a child's spawn end with `create`; an admin end duplicated by `grantAdmin`.
- **Passed:** a duplicate of an entry's end with `lookup` (`do_lookup`); the end from above with a passed-on answer
  (`pass_on`); a new admin end (`do_grantAdmin`); granted or moved ends to a child (`do_create`); a member's end with
  `moved` (`detach`).
- **Given back:** a retired end once nothing depends on it, and an end in `returning` (`RETURN`); an end from above
  with no requester (`PASS_ON`) [change 3]; every end at `ENDING`. A registered end never (R-2).
- **Narrowed:** never; a narrower Registry is another Registry (§3).

## II.7 Lifecycle, timed behaviour, late answers

- **Lifecycle:** Part I §8. `Stop` sets `stopping`; `next_phase` enters `ENDING` only when nothing is left, nothing is
  owed and nothing deferred is unread; `ENDING` enters `SERVE` instead when something appeared.
- **Timed behaviour:** none; no timed setting, no Wait, no rest hint.
- **Late answers** (README §8c): a forward's answer that comes after its requester migrated (the forward was answered
  `migrated` by `MOVE`) or after its requester's end went matches no call or no requester. It is still digested: the
  call record is already ended, and an end it carries is given back to the service it came from [change 3]. It is
  never used as an answer to anything else.

## II.8 Replaceability

An independent Registry needs only Part I: the operations, refusals and repeat rules of §4–§6, the order of §7, the
`Stop` rule of §8. Formal additionally binds every Registry that claims SEL5: a grant, a forward and a passed-on
answer in the commit that reads their request, `members` answering the view's record. How it splits its work into
states, and whether it serves forwarded answers with requests, is its own.

## II.9 Changes from `d0172a4`

1. **`SERVE` serves requests only; `PASS_ON` and `MEMBERS` are their own states.** At `d0172a4`, `serve` passes on
   upstream answers, serves requests, commits, runs upkeep, answers `members` reads and chooses among four next states.
   New: `answered` defers unless the control state is `PASS_ON` (was `SERVE`); new state functions `pass_answers`
   (`Phase.PASS_ON`) and `answer_members` (`Phase.MEMBERS`); `serve` loses its upstream and `members` loops; `check`
   adds `upstream == []` and `now == []` after every commit and "a forward's reply is sent only by `PASS_ON` or `MOVE`".
   Format 5 → 6. Tests (`tests/test_registry_reference.py`): `test_a_forwarded_answer_is_passed_on_by_pass_on_in_its_commit`
   (with a crash before and after C1, and a request read in the same activation deferred to `SERVE`);
   `test_members_is_answered_from_the_committed_record_by_its_own_state`; the conformance run of
   `tests/test_registry_contract.py` (`in-commit`, `resolve`, `forward-record`, `members`) passes unchanged.
2. **The next state is one pure lookup.** New `next_phase(ctx)` and `answer_waiting(ctx)`; `serve` ends with
   `ctx.enter(self.next_phase(ctx))` unless it is `SERVE`. Test: `test_serve_starts_no_offer_consent_move_or_members_answer`
   (`tests/test_core_states.py`).
3. **An end that came with an answer nobody can take is given back.** At `d0172a4`, `pass_on` replies `unavailable`
   to a gone requester and keeps the end from above, and a stray `reply` (late after a migration) leaves its
   transferred end owned and named nowhere. New: `pass_on` gives such an end back over itself; a new `on_reply`
   override records the end of a stray `ok {ep}` in `returning`; `RETURN` gives it back (change 4). Tests:
   `test_a_forward_answered_after_its_requester_moved_gives_the_end_back`,
   `test_a_forward_answered_after_its_requester_left_gives_the_end_back`.

4. **`upkeep` does only README §8a's five things; giving back unused ends is a state.** At `d0172a4`, `upkeep`
   also gives back retired ends in every state. New: `Phase.RETURN`, state function `give_back_unused`, `returns_due`;
   `upkeep` loses that loop. Tests: `test_an_unregistered_end_goes_back_to_its_service_and_lent_ends_keep_working`
   (existing, unchanged result); `test_upkeep_gives_back_no_end` (`tests/test_core_states.py`).

The rest of the design at `d0172a4` (paging, schemas, `approve`, `not_permitted`, retired ends given back, member
notices only from callers, strays consumed) stays as it is.

## II.10 Tests

- **Implementation (Part II):** one test per row of II.3 (state change and disposition; each defer taken once its
  condition holds); every state of II.5 with the Worker lost before and after each commit, for a lookup, a change, a
  forward and its answer, a `members` read, a `migrateOut` and a move: no send twice, no answer lost, `now` and
  `upstream` empty in every commit; changes 1–4 as listed. Existing: `tests/test_registry_reference.py`,
  `tests/test_registry.py`, `tests/test_core_construction.py`, `tests/test_core_states.py`, `tests/test_provisioning.py`.
- **Protocol (Part I only):** I-1 a test executor written from Part I registers, looks up, lists across pages,
  approves, creates (and is refused `not_approved`) and stops a Registry, and checks every refusal of §5; I-3 an
  independently written registry (a dict and the same messages) passes I-1; I-5 a caller whose looked-up service gave
  its end back gets `unavailable`.
- **Isolation:** every executor's Part I §10 example and `examples/compositions/*` run with no `std.registry` in the
  system.
