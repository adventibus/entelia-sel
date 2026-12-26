# Registry (`std.registry`)

**Status: first design, for approval before any code changes.** It builds on the shared contract in
[`README.md`](README.md). **[now]** is the code at `entelia-sel` `2534320`; **[new]** is proposed. Code references (Part II
§II.9) are to `packages/core/src/entelia_core/registry.py` unless another file is named; `keyed.py` is
`std/src/entelia_std/keyed.py`. Formal names (SEL5, SEL8, C5, C6, C11.1, R-2, R-5) are those the code cites; nothing here
changes Formal or the Engine.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Registry keeps a table of names. Each name stands for an endpoint the Registry holds, with an
  optional description. It answers three questions: give me a new end to the service called `n` (`lookup`), find `n`
  here or in the registry above (`resolve`), and which names have this description (`list`).
- **Who changes the table.** Only the holder of an admin end: `register`, `unregister`, `create`, `grantAdmin`. It
  also keeps a record of its members and moves a member to another registry (`members`, `migrateOut`).
- **What it does not do.**
  - It knows nothing of the services it lists. It never checks, narrows or wraps them. A `lookup` gives exactly what a
    plain duplicate of the service's end gives; the service decides what that end may do.
  - It is not a way to get authority. A name grants nothing; a description grants nothing; an end from a `lookup` lets
    its holder ask, and the service may still refuse.
  - It never takes back an end it has handed out. `unregister` removes a name; ends already passed on keep working.
  - It runs no backend and makes no outside call.
- **It is never required.** Every other standard executor is used through an end its caller already holds. A caller
  that holds an end to a Workspace, Model, Sandbox, MCP, Auth or Interaction executor calls it directly and never
  touches a Registry. A Registry is there for discovery by name, when a caller has no end yet. This is proved by test.
- **Scoped services are not found here.** A Workspace or an Auth end carries authority in that service's state (a
  scope, a principal). A plain duplicate carries none, so a `lookup` of such a service gives an end that is answered
  `refused(no_scope)` by a Workspace [now] and
  `refused(unbound)` by Auth [now] and by an MCP executor with
  `ends: bound` [new, `mcp.md` §3]. Scoped ends are passed on by their holder, never through a lookup [now, the Session
  Provider keeps them out of `R`].
- **What may differ between Registries:** whether it has a registry above (without one, `resolve` is `lookup`), whether
  it has a migration end, the table it was created with, and [new] its approved types (§2). A Registry has no `describe` and no backend; every
  Registry behaves the same.

## 2. Endpoint

- **Creation fields** (the type's descriptor): `table` (name → `{end, desc?}`), `admins` (at most one end), `environment` (the registry above, optional), `migration` (at most one end); **[new, decision D2
  of 28 December]** `approved`: the types this Registry may `create`, a list of type names, with `approved_at` (an
  integer, the version of that list; 0 at creation). It is the part of the system's approved package set (the
  Configurator's lock, [`admin.md`](admin.md) §4.3) this Registry judges by. Root gets the lock's types at bootstrap; a
  Registry made by `create` gets the list its creator puts in `init` (a plan fills it from the lock, `admin.md` §4.6).
- **Obtaining an end:** from its creator (`env` of an Agent or a session target), from a `lookup` in another registry,
  as the `ep` of a `prov` / `create` answer, or as a new admin end from `grantAdmin`.
- **Duplicating:** any end may be duplicated by its holder; a duplicate is a **use end** (§3), whatever it was
  duplicated from.
- **Lending** (README §6): `lookup`, `resolve` and `grantAdmin` lend a new end, transferred with the `ok` [now]. A refused
  request transfers nothing.
- **Taking:** `register` takes the end transferred with the call; `create` keeps the child's end.
- **Giving back:** a looked-up end is a channel to the service, so the caller gives it back to the service, not to the
  Registry. A caller gives its own end to the Registry back (README §6) when done; the Registry then closes that
  channel and forgets everything recorded for it [now].
- **What the Registry never does** (R-2): give back, close or transfer an end that is registered under a name.
- **Giving back an unregistered end [new]:** once nothing depends on it (§4.5).

## 3. Authority

| End | What it carries | How it is obtained |
|---|---|---|
| **use end** | `lookup`, `resolve`, `list`; the `member`, `leave` and `release` notices | any end to the Registry, and every duplicate |
| **admin end** | everything a use end may, and `register`, `unregister`, `create`, `grantAdmin`, `members`, `migrateOut`, [new] `approve`; the `Stop` notice | the creation field `admins`, or the `ep` of `grantAdmin`. **A duplicate of it is a use end only:** admin rights belong to the one end, not to holding a channel |
| **migration end** | `offer`, `moved` from another registry, for member migration (SEL5.5) | the creation field `migration`, or `create {mig: true}` |

- **Authority comes from the end a request arrived through** [now]. The request's content (a name,
  an `ep` field) grants nothing.
- A change or record operation through a use end is `refused(not_permitted)` [new; now `not_admin`].
- A `Stop` through a use end means nothing [now: it stays unread; new, approved 27 December: dropped, so the channel can
  close].
- **A narrower Registry** is another Registry. There is no `narrow`: a parent that wants a child to see fewer names
  spawns a registry with only those entries [now, `docs/spec/agent.md` §5.7, "The child's own registry"].

## 4. Operations

Requests and answers are as README §1, with `req.op` as below. Every service refuses `unknown_op` and `too_large`
[now]. **[new]** each operation's request has a schema; a field missing, of the wrong
type, or unknown is `refused(bad_request)`.

### 4.1 `lookup` (any end)

- **Request:** `{op: "lookup", name: text}`.
- **Answer:** `ok {ep: EndRef}`: a new channel to the named service; `ep` is transferred to the caller with the answer
  [now].

### 4.2 `resolve` (any end)

- **Request:** `{op: "resolve", name: text, budget: int ≥ 0}`.
- **Answer:** as `lookup`. If the name is not in this table, `budget > 0` and this Registry has a registry above, it
  asks that one with `budget − 1` and passes its answer on, with the end transferred down [now].
  A name registered here while the question was out is answered from here [now].

### 4.3 `list` (any end)

- **Request [now]:** `{op: "list", filter?: {key: value}}`. **[new]:** also `limit?: int (1..256, default 256)`,
  `cursor?: text` (README §7).
- **Answer [now]:** `ok {entries: [[name, desc | null], ...]}`, sorted by name: every entry whose description has every
  key of `filter` with an equal value [now]. **[new]:** `ok {entries, next?: text}`; the next
  page starts after the last name shown.

### 4.4 `register` (admin end)

- **Request:** `{op: "register", name: text, ep: EndRef, desc?: map}`. The end `ep` must be transferred to the Registry
  together with the call (C3.3). **Answer:** `ok {}`; the Registry now holds `ep` under `name`.
- There is no replacement. To change an entry, `unregister` then `register`.

### 4.5 `unregister` (admin end)

- **Request:** `{op: "unregister", name: text}`. **Answer:** `ok {}`.
- [now] the end stays with the Registry for its whole life. **[new]** it is given back to the
  service (README §6) as soon as nothing depends on it: no other name holds that end, it is not an admin, migration or
  environment end, and no request in progress uses it. Formal allows it: contract R lets a registry return any endpoint
  that is not designated by an entry (`spec/core.md`, "Retention, derived"). Unregistering is neither `Stop` nor
  revocation: ends handed out earlier by `lookup` are other channels and keep working.

### 4.6 `create` (admin end)

- **Request:** `{op: "create", name: text, type: text, init: map, move?: [text], desc?: map, mig?: bool}`. In `init`,
  the text `"$self"` stands for the child's end of its channel to this Registry, `"$grant:<entry>"` for an end to that
  entry given to the child: a new duplicate, or, for entries in `move`, the entry's own end, which leaves the table.
- **Answer:** `ok {}`. The child is spawned, given its ends and entered under `name`, atomically with the answer
  [now].
- **Why `move`:** a scoped or admin end is moved, because a duplicate of it carries no scope (§1).
- **What `type` means is judged from committed state [new, decision D2 of 28 December].** A `type` not in `approved`
  is `refused(not_approved)`, whatever any Worker has installed: two Workers always judge it alike. A type in
  `approved` is served; a Worker that lacks its descriptor does not judge it (it answers nothing, and a Worker that has
  it serves the request). [now] "type unknown here" is judged by the serving Worker's installed packages,
  so two Workers may judge the same `create` differently.

### 4.6a `approve` (admin end) [new]

- **Request:** `{op: "approve", types: [text], at: int ≥ 1}`: the whole approved list, replacing the current one, as
  version `at`.
- **Answer:** `ok {at: int}`. A version `at` at or below the current `approved_at` changes nothing and is answered
  with the current version (a repeat or a late relay); a higher one replaces the list.
- **Who sends it:** whoever keeps the Registry's list in step with the system's lock. For Root, the operator's tool
  relays each lock change that adds or removes types, with the lock's `generation` as `at` (`admin.md` §1.2, §10).
  Nothing already made or entered changes; only later `create`s are judged by the new list.

### 4.7 `grantAdmin` (admin end)

- **Request:** `{op: "grantAdmin"}`. **Answer:** `ok {ep: EndRef}`: a new admin end, transferred [now].

### 4.8 `members`, `migrateOut` (admin end)

- **`members`** `{op: "members"}` → `ok {members: [EndRef]}`: references only, nothing transferred; the member record as
  it stood when the request was judged [now].
- **`migrateOut`** `{op: "migrateOut", ep: EndRef, to: text}` → `ok {}` once the member has moved to the registry entered
  as `to` [now].

### 4.9 Messages that are not calls

| Message | From | Meaning |
|---|---|---|
| `release {below}` | any caller | the caller will not use keys below `below`; recorded answers below it go [now] |
| `member`, `leave` | a member, through its environment end | join or leave the member record [now]. [new] `member` counts only through an end toward a caller (not one the Registry holds toward a registered service, its registry above or a migration peer); `leave` only from a member. Otherwise it is dropped |
| `Stop` (wire tag `stop`) | an admin end only | end this Registry once no member, forwarded question or migration is left [now] |
| `offer`, `consent`, `moved` | registries, through migration ends | member migration (SEL5.5) |

## 5. Results

A Registry **never answers `uncertain`** (§6), so every `refused` means that nothing changed.

| Operation | Refusals |
|---|---|
| `lookup` | `not_found` (no such name, or `name` not text); `unavailable` (the service has given its end back, or the caller's own end is gone) |
| `resolve` | `bad_request` (`budget` not a non-negative integer); `not_found`; `unavailable`; `migrated` (the caller moved to another registry while the question was out); any refusal of the registry above, passed on as it is |
| `list` | `bad_request` (`filter` not a map; **[new]** a bad `limit` or `cursor`); **[new]** `cursor_stale` |
| `register` | `not_permitted`; `bad_register` (`name` not text, already taken, or `ep` not received) [now]; `conflict` |
| `unregister` | `not_permitted`, `not_found`, `conflict` |
| `create` | `not_permitted`; `bad_create` (bad name, name taken, `init` or `move` malformed; [now] also type unknown here); **[new]** `not_approved` (`type` not in `approved`); `bad_grant` (`move` names an entry not granted, a granted entry is missing or not held, or `move` names a member's end); `bad_init` (the type's descriptor refuses the filled `init`); `conflict` |
| `approve` [new] | `not_permitted`; `bad_request` (`types` not a list of text, more than 1,024 types, a name longer than 128 characters, `at` not an integer ≥ 1); `conflict` |
| `grantAdmin` | `not_permitted`, `conflict` |
| `members` | `not_permitted` |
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
| `refused(not_approved)` [new] | the type is not in this Registry's approved list; nothing changed. Approve it first (`approve`, by whoever keeps the list), or use another type |
| any other refusal | nothing changed |

## 6. Effects

- **No outside effect.** The Registry makes no outside call and has no effect class. Every change takes effect
  atomically with its answer: there is no moment at which a child exists and its entry or answer is missing
  [now]. So no answer is `uncertain`, and a caller never settles anything with a Registry.
- **Repeat safety.** Changes (`register`, `unregister`, `create`, `grantAdmin`, [new] `approve`) are recorded by `(end, key)` until
  released: the same key and request gets the recorded answer, with no second effect; another request under the same
  key is `refused(conflict)` [now]. `lookup` and `resolve` are not recorded (the lending
  exception of README §1): a repeat makes another new end [now], harmless apart from the extra end, which the caller
  should give back. `list` and `members` are reads; a repeat is harmless and grants nothing.
- **A lost Registry Worker never loses an answer:** an unanswered request stays unread and is served by the next
  Worker. A caller simply waits.

## 7. Concurrency

- **Requests taken together** are served as if lookups and resolves came first (judged by the table as it was), then
  at most one change, then listings (which see the change) [now]. A second change
  waits for the next turn.
- **`members`** answers the member record as it stands after the other requests taken with it.
- **The same key and request while the first is still being served** waits [now]; answers to
  different keys come in any order.
- **A listing across pages [new]** is one table: a cursor carries the table's version, and a cursor from an older
  version is `refused(cursor_stale)`.

## 8. Lifecycle

- **Creation:** by its creator with the fields of §2; it may live as long as the system.
- **Ending words** (README §6): only the `Stop` notice, through an admin end. It takes no `stop` request, `close` or
  `dispose`; `unregister` removes a name and ends nothing.
- **On `Stop`:** requests still arriving are served; once no member, forwarded question or migration is left and nothing
  is owed, every end goes back to the owner of its other end [now] and the Registry terminates.
  Ends lent earlier are other channels and keep working. Nothing is reported: there are no outside resources.

## 9. Limits

- **Bounds.** The whole state stays within the service limit (`bounds.service`). [new] `approved`
  holds at most 1,024 type names of at most 128 characters each. A request whose answer
  has no room is left unread and the caller waits [now]; at most 32 requests
  are being served at once.
- **Listings:** [now] a listing larger than a result is cut into `ok {truncated: text, bytes: int}`, which a caller cannot continue. **[new]:** paged (§4.3), `next` if and only if cut.
- **Lifetime and clean-up.** Entries until `unregister`; an unregistered end until nothing depends on it [new; now for
  the Registry's life]; recorded answers until released or until the caller's end is given back [now]; a member until it leaves or its end is gone; a migration until it ends. Nothing in progress is
  dropped.

## 10. Examples

A program that was given a registry end `r` and wants the model:

```python
# transition, OPEN
key = self.call(ctx, s.r, {"op": "lookup", "name": "model"}, "lookup")
# answered(...): out == {"ok": {"ep": ref}}  -> s.model = P.ep(out["ok"]["ep"])
# later transition
self.call(ctx, s.model, {"op": "infer", "system": "...", "messages": [...], "tools": []}, "infer")
```

The same program, given the model's end directly at creation, skips the first step. Nothing else in it changes, and no
Registry is involved.

---

# Part II: reference implementation

SEL's Registry is `Registry` over the shared keyed bookkeeping (`keyed.py`: `ServiceState`, `on_call`, `on_reply`,
`call`, `reply`, `tend`, `close_returned`, `give_back`). Reusing it does not change the rows and steps below, which are
this executor's own.

## II.1 Contracts

- **Provided:** Part I §4 (operations and notices), §5 (results), §2–§3 (ends).
- **Required:**

| Other executor | Its contract | Used for |
|---|---|---|
| the registry above (`environment`) | this file, §4.2 `resolve`; §4.9 `release` | a forwarded `resolve` |
| a migration peer (another Registry) | this file, §4.9 `offer`, `consent`, `moved` | member migration |
| a child of `create` | its type's package descriptor (`packages.initial_payload`), read locally | `bad_init` before spawning |
| a registered service | nothing: its end is only duplicated or moved | — |

## II.2 Message inventory

**Received**

| Endpoint | Message | Kind |
|---|---|---|
| any end held toward a caller (use, admin, migration, member) | `call {key, req}` with `req.op` in §4 ([new] `approve` included) | request |
| same | `call` whose `op` is not one of §4 | unknown op |
| same | `call` not of the call shape (`P.is_call` false) | malformed |
| same | `call` larger than its room allows | too large |
| same | change or record `call` through a non-admin end | unauthorized |
| same | the same `(end, key)` again, while waiting or after its answer | repeat |
| same | `call` that cannot be taken now (no room, same key waiting, earlier key unread, a change already taken this turn) | temporarily untakable |
| same | `release {below}` | notice |
| member end | `member`, `leave` | notices |
| admin end / other end | `Stop` | notice (authorized / unauthorized) |
| migration end / other end | `offer {mu, ep}` | notice (authorized / unauthorized) |
| migration end | `consent {mu, ep}`, `moved {mu, ep}` | notices (matching / not matching) |
| `environment` | `reply {key, req, out}` to a forward | answer |
| any end | `reply` matching no call of ours | late or uncorrelated answer |
| a channel both of whose ends are ours | `call` we sent and nobody read | own call returned |
| any end | other well-formed standard messages (`env`, `prompt`, `respond`, `withdraw`, `resolved`, `not_admitted`) | not for this executor |
| any end | bytes that are no standard message | uninterpretable |

**Sent**

| Endpoint | Message |
|---|---|
| the caller's end | `reply {key, req, out}`; with `lookup`/`resolve`/`grantAdmin` a transferred end |
| `environment` | `call {op: resolve}`; `release {below}` |
| a migration end | `offer`, `consent`, `moved` (with the member's end transferred) |
| a child (by `create`) | its granted ends, transferred, at spawn |
| every end (at the end) | the end itself, given back over itself |

## II.3 State schema

`RegistryState` [now, `registry.py:110-126`] over `ServiceState` (`keyed.py:53-60`). The whole state is at most
`bounds.service()`; each list below is bounded by that and by the stated cap.

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|---|
| `format` | int | 3 ([new] 4) | state format | — | fixed | — | — |
| `phase` | [now] `OPEN \| ENDED`; [new] `SERVE \| OFFER \| CONSENT \| MOVE \| ENDING \| ENDED` | `OPEN` [now] / `SERVE` [new] | control state (II.5) | `ctx.enter` in state functions | — | `ENDING`, `ENDED` ⇒ `stopping` | — |
| `stopping` | bool | false | an admin asked to end | `on_stop` | set once | never back to false | — |
| `environment` | Endpoint \| None | creation | the registry above | `closed` (when it comes back) | creation | owned or None | 1 |
| `table` | map text → `Entry` | creation | the names and their ends | `do_register`, `do_unregister`, `do_create`, `MOVE` | entry: `register`/`create`; removed: `unregister`, `move`, migration | names unique; every `end` owned when entered; never transferred while entered (R-2) | state bound |
| `version` [new] | int | 0 | the table's version, in cursors | each change of `table` | — | rises with every change | — |
| `approved` [new] | sorted list text | creation | the types `create` may make (D2) | `do_approve` | creation; replaced whole | no duplicates | 1,024 names × 128 chars |
| `approved_at` [new] | int ≥ 0 | creation (0 if absent) | the version of `approved` | `do_approve` | — | only grows | — |
| `admins` | set Endpoint | creation (≤ 1) | ends changes are accepted from | `do_grantAdmin`; `MOVE`; `closed` | grant / end back | each owned | state bound |
| `members` | set Endpoint | ∅ | registered members | `on_member`, `on_leave`, `on_moved`, `MOVE`, K (drop unowned), `closed` | notice / leave, end gone | owned after each commit; [new] disjoint from `table` ends, `retired`, `migration` and `environment` | state bound |
| `retired` | set Endpoint | ∅ | ends of unregistered names still held | `do_unregister`; [new] K gives back; `closed` | unregister / [new] given back once unused | owned; not in `table` | state bound |
| `migration` | set Endpoint | creation (≤ 1) | ends `offer`/`moved` are accepted from | `do_create {mig}`, `closed` | — | owned | state bound |
| `now` | list `Job` | [] | requests to serve this turn | `asked`, only while the control state is `SERVE` | added in handlers of a `SERVE` activation, emptied by its C1 | **empty in every committed state** (Formal SEL5.2: what a commit reads it serves in that commit); outside `SERVE` a request is left unread (deferred, condition: `SERVE`), so no request is ever passed over by a change, a move or the ending; at most one change | < 32 |
| `upstream` | list `Answer` | [] | answers from above to pass on this turn | `answered`, only while the control state is `SERVE` | emptied by `SERVE`'s C1 | as `now`: outside `SERVE` a forwarded answer is left unread (deferred, condition: `SERVE`) | < 32 |
| `later` | list `Job` | [] | `members`, `migrateOut` to serve on the committed record | `asked` | `members` jobs emptied by `SERVE` after C1; `migrateOut` jobs by `OFFER` | — | < 32 |
| `forwards` | map int → `Job` | {} | our key upstream → the request it serves | `do_resolve`, `answered`, `MOVE` | forward / answer or migration | keys equal `calls` keys (`registry.py:145-146`) | < 32 |
| `offers` | list `Offer` | [] | members on their way out | `OFFER`, `on_consent`, `MOVE` | migrateOut / moved out | ≤ 1 per member | < 32 |
| `consents` | list `Consent` | [] | members on their way in | `on_offer`, `CONSENT`, `on_moved` | offer / moved | ≤ 1 per `mu` | state bound |
| `record` | list `Answer` | [] | answered changes by `(via, key)` | `perform`, `on_release`, `closed` | answer / release or end back | ≤ 1 per `(via, key)` | state bound |
| `next_key` | int | 0 | our next key upstream | `call` | — | grows | — |
| `calls` | map int → `Pending` | {} | our calls without an answer (forwards) | `call`, `settled`, `detach` | — | = `forwards` keys | < 32 |
| `links` | map Endpoint → `Link` | {} | what the registry above may forget | `call`, `settled`, `release_keys`, `closed` | — | `low ≤ next` | 1 per end called |
| `answers` | list `Answer` | [] | answers decided in handlers, not yet sent | `answer_later`, `send_answers` | handler / sent | sent in the same activation | < 32 |
| `strays` | int | 0 | messages consumed as invalid or uncorrelated | handlers | — | grows | — |

Records: `Entry{end, desc?}`; `Job{via, key, req}`; `Answer{job, out}`; `Pending{to, req, purpose, about}`;
`Link{low, next, owed}`; `Offer{mu, member, to, job, agreed}` (`agreed` set by a matching `consent`);
`Consent{mu, member, to, sent}` (`sent` set when our `consent` went out). "< 32" is the shared rule that at most 32
requests are waiting (`keyed.py:127`).

## II.4 Handlers

Shared rows come from `keyed.on_call`/`on_reply`/`on_other` (`keyed.py:146-191`); the Registry's own `asked` and
handlers follow. All handlers run in every control state (none checks `ctx.control`), except where stated.

| Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|
| README §1 | `call` not of call shape | any | — | any | `P.is_call` false | `strays += 1` | consume | — |
| README §1 | `call` on a channel both of whose ends are ours | ours | — | any | matches a call of ours | the forward settled as `refused(returned)` → `upstream` | consume | `SERVE` passes it on |
| README §1 | `call` too large | any | — | any | size + room > limit | `answers += too_large` | consume | K sends |
| README §1 | `call` unknown op | any | — | any | `op ∉ OPS` | `answers += unknown_op` | consume | K sends |
| README §1 | `call`, no room / same `(via, key)` waiting / earlier key unread | any | — | any | `full`, waiting, `out_of_turn` | none | **defer** until an answer is sent or a key released (room); until the first is answered; until the earlier key is read | — |
| §4.2 | `call resolve` with a bad `budget` | any | use | any | `budget` not int ≥ 0 | `answers += bad_request` | consume | K sends |
| §3 | `call` of a change or record op | non-admin | — | any | `via ∉ admins` | `answers += not_permitted` [now `not_admin`] | consume | K sends |
| §4.1–4.7, §4.6a | `call lookup / resolve / list` or a change | any / admin | as §3 | not `SERVE` | form, authority and schema as below | none | **defer** until the control state is `SERVE` (SEL5.2: served in the commit that reads it) | `SERVE` reads it |
| §4.4–4.7, §4.6a | `call` of a change | admin | admin | `SERVE` | another change already in `now` | none | **defer** until `now` holds no change (`SERVE`'s C1 empties it) | — |
| §4.1–4.7, §4.6a | `call lookup / resolve / list` or a change | any / admin | as §3 | `SERVE` | [new] request schema, else `answers += bad_request` | `now += job` | consume | `SERVE` performs (repeat checked there) |
| §4.8 | `call members / migrateOut` | admin | admin | any | as above | `later += job` | consume | `SERVE` (`members`) after C1; `OFFER` (`migrateOut`) |
| §4.2 | `reply` to a forward | `environment` | — | not `SERVE` | `calls[key]` with the same end and request | none | **defer** until the control state is `SERVE` | `SERVE` reads it |
| §4.2 | `reply` to a forward | `environment` | — | `SERVE` | `calls[key]` with the same end and request | `calls`, `forwards` popped; `upstream += Answer` | consume | `SERVE` passes it on in the commit that reads it |
| README §1 | `reply` matching nothing (late, after a migration, or never asked) | any | — | any | no matching call | `strays += 1` (not for our own channel) | consume | — |
| §4.9 | `release {below}` | any | any | any | — | `record` of that end below `below` removed | consume | — |
| §4.9 | `Stop` | admin | admin | any | `via ∈ admins` | `stopping = true` | consume | `ENDING` when nothing is left |
| §3 | `Stop` | non-admin | — | any | `via ∉ admins` | [new] `strays += 1` | [now] **defer for ever** (gap); [new] consume | — |
| §4.9 | `member` | an end toward a caller | use | any | [new] `via` is not an entry's end (`table`), a `retired`, `environment` or migration end; not already a member | `members += via` | consume | — |
| §4.9 | `leave` | a member's end | member | any | [new] `via ∈ members` | `members -= via` | consume | — |
| §4.9 | `member` / `leave` otherwise | any | — | any | [new] fails the above | [new] `strays += 1`; [now] taken from any end (`registry.py:179-186`), so a registered service could make its entry end a member, which `migrateOut` would then transfer (against R-2) | consume | — |
| §4.9 | `offer {mu, ep}` | migration | migration | any | `via ∈ migration`, `ep` an end | `consents += Consent` once per `mu` | consume | `CONSENT` sends `consent` |
| §4.9 | `offer` otherwise | any | — | any | not a migration end, or no end | [new] `strays += 1` | [now] **defer for ever** (`registry.py:192-193`, gap); [new] consume | — |
| §4.9 | `consent {mu, ep}` | migration | migration | any | matches an offer `(mu, member, to)` | that offer `agreed`; [new] otherwise `strays += 1` | consume | `MOVE` moves the member |
| §4.9 | `moved {mu, ep}` | migration | migration | any | matches a consent and the member end is owned | consent removed; `members += member`; [new] otherwise `strays += 1` | consume | — |
| — | other well-formed standard message | any | — | any | `well_formed` | [new] `strays += 1` | [now] **defer for ever** (`keyed.py:187-191`, gap); [new] consume | — |
| — | uninterpretable bytes | any | — | any | not well formed | `strays += 1` | consume | — |

No handler sends, transfers, closes or commits; what a message requires is in `now`, `later`, `upstream`, `answers`,
`consents` or `offers`, and done by the state function the row names. No answer or notice is ever answered with an error.

## II.5 State functions

[now] one state function `serve` (`registry.py:211-236`) answers requests and forwards, then sends offers and
consents, moves members, gives back retired ends and ends, in one activation. [new, README §8a] Control field `phase`,
one responsibility per state. Serving requests (and passing on the answers to the forwards they made) stays one
state: it is the Registry's service. Migration is three outside steps, each its own state.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SERVE` | serve `now`, `upstream`, then `members` reads | requests, forwarded answers | replies, ends, `resolve` upstream, spawns | `OFFER`, `CONSENT`, `MOVE`, `ENDING` by guard (d); else stays |
| `OFFER` | start a member's move out (`migrateOut`) | `migrateOut` in `later` | `offer {mu, ep}` with a new channel | `SERVE` |
| `CONSENT` | accept a member coming in | an unsent `Consent` | `consent {mu, ep}` | `SERVE` |
| `MOVE` | move a member out once the other Registry agreed | an `agreed` offer | `migrated` to its forwards, the member's end with `moved`, the `migrateOut` answer | `SERVE` |
| `ENDING` | give every end back | `stopping ∧ no members ∧ no forwards ∧ no offers ∧ quiet` | every end | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

**Bookkeeping K**, in every state function after the state's own first commit (in `SERVE`, after C1), starting no
request: `send_answers` (a commit between batches when large, `keyed.py:248-261`); [new] give back each retired end no
longer used (`transfer(e, e)`); drop members whose end is no longer owned; `release_keys`; `close_returned`.

### `SERVE` [now, `registry.py:211-236`]

1. **Meaning:** serve every request and forwarded answer taken, then what is judged on the committed record.
2. **Precondition:** `now` and `upstream` hold what handlers added since `SERVE` last ran ([new]: they may have waited
   in a committed state while another state ran).
3. **Guards, in order:** (a) every `upstream` answer; (b) `now` sorted: lookups and resolves (0), the one change (1),
   listings (2); (c) after C1, K, then each `members` job of `later`; (d) the first that holds: a `migrateOut` in
   `later` → `OFFER`; an unsent `Consent` → `CONSENT`; an `agreed` offer → `MOVE`; `stopping ∧ no members ∧ no
   forwards ∧ no offers ∧ quiet ∧ nothing unread in view` (the guard over deferred messages, `ENDING` (3)) → `ENDING`.
4. **State read / changed:** reads all; changes `table`, `version` [new], `admins`, `migration`, `retired`, `record`,
   `forwards`, `calls`, `links`, `answers`, `now`, `upstream`, `later` (`members` jobs).
5. **Channel operations, in order:**
   1. `pass_on`: transfer the end from above to the caller and reply, or re-look the name up here on `not_found`, or
      `unavailable` (`registry.py:276-285`).
   2. `perform` per job: a recorded change is answered from `record` (`conflict` if the request differs); otherwise
      `do_<op>`: `lookup` duplicates the entry and transfers the duplicate; `resolve` sends `call resolve` to
      `environment` and records the forward (no reply yet); `create` duplicates or moves grants, spawns, transfers;
      `grantAdmin` duplicates the caller's channel; `register`/`unregister` change `table` (and [new] `version`);
      [new] `approve` replaces `approved` and `approved_at` when `at > approved_at`, else answers the current `at`;
      `list` builds the answer ([new] one page). The answer is bounded, recorded if a change, and sent.
      **[new] `create`, in this order:** `type ∉ approved` → `refused(not_approved)`; otherwise the descriptor is read
      from the Worker's package set; if this Worker has none for an approved type, `SERVE` raises `NotHere` here,
      before C1: nothing of the activation is committed, every message is unread again, and a Worker that has the
      descriptor serves it. Then `bad_init`, grants, spawn, as [now].
   3. *(after C1)* K; each `members` job answered from the committed record.
6. **Backend operations:** none. `initial_payload` reads the local package set (II.6), only for an approved type.
7. **Commits:** **C1** after step 5.2, always: it holds every handler's read and every answer and change of steps
   5.1–5.2, so a change and its answer are one commit. **C2** at the end of the activation (implicit), holding step
   5.3 and the `ctx.enter` of (d).
8. **Next control state:** `OFFER`, `CONSENT`, `MOVE`, `ENDING`, or `SERVE`.
9. **Rest / release:** with nothing read and nothing to send, it changes nothing: Rest (sdk.md §4.3). The Registry
   takes no external input, so the empty commit is made.
10. **Recovery:** lost before C1 (or `NotHere` raised before it [new]): nothing of the activation is committed; the
    messages are unread again and served by the next Worker. Lost between C1 and C2: C1's answers, ends and forwards
    are delivered; `answers` and `later` are in C1's state and done by the next activation; no send of step 5.3
    happened, so none is repeated. Lost after C2: nothing to redo.

### `OFFER`, `CONSENT`, `MOVE` (migration, §4.8–§4.9)

None of the three reads a request or a forwarded answer: their handlers leave them unread outside `SERVE` (deferred,
condition: `SERVE`; II.4), and each of the three ends with `ctx.enter(SERVE)`, which reads them next. `now` and
`upstream` are empty in every committed state (Formal SEL5.2's in-commit checker), so no state other than `SERVE` has a
request to pass over. A forward of a member that `MOVE` moves out is answered `migrated` there; its upstream answer,
read later by `SERVE`, matches no call and is counted as a stray (II.4).

**`OFFER`.** (1) Start each requested move out. (2) A `migrateOut` job in `later`. (3) (0); K; then each such job.
(4) `offers` (`Offer{mu, member, to, job}` added), `later`. (5) Per job: a new channel `mu`, `offer {mu, ep}` sent on
the `to` migration end with the member's end named. (6) None. (7) One commit per job (the offer and its record
together); the last with `ctx.enter(SERVE)`. (8) `SERVE`. (9) Never rests. (10) Lost before a job's commit: the job is
still in `later`; offered again with a new `mu` (the earlier channel was never committed).

**`CONSENT`.** (1) Accept a member offered to this Registry. (2) A `Consent` with `sent` false. (3) (0); K; then each.
(4) `consents` (`sent = true`). (5) `consent {mu, ep}` per consent, sent together. (6) None. (7) One commit with
`ctx.enter(SERVE)`. (8) `SERVE`. (9) Never rests. (10) Lost before the commit: sent again, once.

**`MOVE`.** (1) Move each agreed member out. (2) An offer with `agreed`. (3) (0); K; then each. (4) `members`, `forwards`,
`offers`, `calls`, every trace of the member removed. (5) The member's forwards answered `migrated`; its end
transferred over `mu` with `moved`; the `migrateOut` answered. (6) None. (7) One commit per member (all of it
together), the last with `ctx.enter(SERVE)`. (8) `SERVE`. (9) Never rests. (10) Lost before a member's commit:
nothing sent; moved again.

### `ENDING`, `ENDED` [now, `registry.py:232-241`]

**`ENDING`.** (1) Give every end back. (2) `stopping ∧ no members ∧ no forwards ∧ no offers ∧ quiet`. (3) K; `later`
or an answer owed, or anything unread in view → `SERVE`; else act. The "nothing unread" guard is a guard over
deliberately deferred messages only: every message a handler takes is consumed, so what is unread in `ENDING` is a
request or forwarded answer its handler deferred until `SERVE`, or a call waiting for room or its turn; `ENDING` reads
none of them and gives no end back over one (an unread message blocks the give-back), it enters `SERVE`, which reads
them. (4) None. (5) `give_back` every end. (6) None. (7) One
commit with `ctx.enter(ENDED)`. (8) `ENDED`. (9) Never rests. (10) Lost before the commit: `ENDING` again.

**`ENDED`.**
1. **Meaning:** wait until no end is held, then terminate.
2. **Precondition:** `phase = ENDED`; `give_back` was done.
3. **Guards:** `ctx.view.endpoints` empty.
4. **State:** none changed.
5. **Channel operations:** none (`terminate`).
6. **Backend:** none.
7. **Commits:** the terminating commit, the first of its activation (sdk.md §4.1).
8. **Next:** none.
9. **Rest:** while an end is still in view (a channel whose both ends came back and has something unread): Rest.
10. **Recovery:** nothing to redo; the next activation checks again.

## II.6 Backend interface

None. The Registry is a logical executor. **[new, D2]** whether a type may be made is committed state (`approved`).
The one thing read outside committed state is the descriptor of an approved type, to fill and check `init`
(`packages.initial_payload`, `registry.py:330`). A Worker that has no descriptor for it raises `NotHere` (nothing
committed; another Worker serves); it never answers for the type. The Engine's per-version Worker credentials
(`package-switch.md`) make every Worker that serves the type hold its locked version; in a deployment without them
(`upgrade`), two Workers may hold different descriptor versions during an upgrade, a trust boundary stated in
`admin.md` §1.2. Nothing read there decides a control state, a message, or a widening of an end. [now] whether a type is
known at all is the Worker's package set (`known`, `registry.py:58-63`).

## II.7 Lifetime, clean-up and trust boundaries

| What | Leaves when |
|---|---|
| an entry | `unregister`, `move` in a `create`, or a member migration |
| a retired end | [new] the first commit in which no entry holds it, it is no admin, migration or environment end, and no `now`, `later`, `forwards` or `answers` job names it; [now] at the Registry's end |
| a recorded answer | `release` below its key, or the caller's end comes back |
| an admin end | its channel comes back |
| a member | `leave`, its end gone, or migration |
| an offer / consent | the move completes |
| `now`, `upstream` | `SERVE`'s C1: in the activation that filled them, or the next one when another state ran (it enters `SERVE` at once) |

Nothing in progress is dropped. **Trust boundary [new, D2]:** which types may be made is committed (`approved`); only
`bad_init` reads the descriptor, of the approved type, and a Worker without it does not answer (II.6). [now] "type
unknown here" is judged by the serving Worker's installed package set. An approved type that no Worker can serve leaves
the `create` unread (and the turn's change slot taken, §7) until a Worker has it: whoever keeps `approved` in step with
the lock removes uninstalled types (`approve`), and the request is then refused `not_approved`.

## II.8 Traces

```
lookup, normal
  1 Caller    asks lookup {name: model}
  2 Registry  handler: now += job.  SERVE: duplicates table[model].end; transfers; replies ok {ep}; C1

create with a grant
  1 Admin     asks create {name: s, type: std.sessions, init: {grants: {model: "$grant:model"}}}
  2 Registry  SERVE: checks type and init; duplicates model's end; spawns s; transfers; enters s; records; replies ok {}; C1

resolve forwarded, then the name registered here
  1 Caller    asks resolve {name: x, budget: 2}
  2 Registry  x absent; sends resolve {x, 1} upstream; forwards[k] = job; C1
  3 Admin     asks register {x, ep}           Registry enters x; replies ok {}; C1
  4 Above     replies refused(not_found)      handler: upstream += answer.  SERVE: looks x up here; replies ok {ep}; C1

create of a type outside the approved list [new]
  1 Admin     asks create {name: x, type: app.unknown, ...}
  2 Registry  SERVE: app.unknown not in approved -> refused(not_approved), recorded; C1 (on every Worker alike)

create on a Worker without the descriptor [new]
  1 Admin     asks create {name: s, type: std.sessions, ...}   (approved)
  2 Registry  Worker W1 has no std.sessions descriptor: SERVE raises NotHere before C1; nothing committed
  3 Registry  Worker W2 reads the same call; checks init; spawns; replies ok {}; C1

refused
  1 Caller    asks register through a use end
  2 Registry  handler: answers += not_permitted.  SERVE: sends it (C1 holds the read and the answer)

stopped with a member
  1 Admin     sends Stop          handler: stopping = true; a member remains: stays in SERVE
  2 Member    sends leave         SERVE -> ENDING: no member, no forward: give_back; ENDED terminates later

recovered
  1 Caller    asks lookup         Worker lost before C1: nothing committed
  2 Registry  (next Worker) reads the same call; replies ok {ep}
```

## II.9 [now] versus [new], and gaps found in the code

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §1: no scope through a lookup: Workspace `packages/workspace/src/entelia_workspace/__init__.py:73`, Auth
  `packages/auth/src/entelia_auth/__init__.py:85`; scoped ends kept out of `R`
  `packages/session/src/entelia_session/provider.py:220`; "never required" is proved by §II.10, I-4.
- §2: one admin end `registry.py:134`; giving back `keyed.py:268-285`.
- §3: `registry.py:156`, `not_admin` `registry.py:157`.
- §4: `unknown_op`, `too_large` `keyed.py:158`, `keyed.py:160`; `lookup` `registry.py:258-267`; `resolve`
  `registry.py:269-285`, `registry.py:281-282`; `list` `registry.py:292-297`; `unregister` `registry.py:309-316`;
  `create` `registry.py:318-341`, type judged by the Worker `registry.py:58-63` (the [new] Worker rule: §II.6);
  `grantAdmin` `registry.py:287-290`; `members` `registry.py:224-225`, `registry.py:299-300`; `migrateOut`
  `registry.py:344-369`; `release` `registry.py:167-171`; `member`, `leave` `registry.py:179-186`; `Stop`'s wire tag
  `std/src/entelia_std/protocol.py:64`, `registry.py:173-177`.
- §5: `migrated` `registry.py:363`; `bad_register` `registry.py:302-307`.
- §6: `registry.py:318-341`, `registry.py:243-255`.
- §7: `registry.py:52`, `registry.py:217`, `keyed.py:161-163`.
- §8: `keyed.py:296-299`.
- §9: `keyed.py:96`; `keyed.py:125-128`, `keyed.py:161-163`, `keyed.py:127`; the cut listing `keyed.py:242`
  (`bounds.fit`); recorded answers `registry.py:371-374`.
- §10: `examples/compositions/analyst.py` is given its model end directly.

| # | [now] | [new] |
|---|---|---|
| R1 | `list` answers every match; too large is cut into `{truncated, bytes}` (`registry.py:292-297`, `keyed.py:242`) | `limit`, `cursor`; `next` iff cut (§4.3, README §7) |
| R2 | refusal reasons are checked in code paths; requests are not typed | a schema per operation, checked in `asked`; unknown fields `bad_request` |
| R3 | `programs.md` §2.3 lists `register {mode?}`; the code ignores `mode` (`registry.py:302-307`) | drop `mode` from `programs.md`; this spec drops it |
| R4 | `Stop` from a non-admin end stays unread for ever (`registry.py:175-176`) | `strays += 1`, consumed (approved 27 December) |
| R5 | a repeat `lookup` makes another end | unchanged, documented (§6) as README §1 allows |
| R6 | a change through a use end is `refused(not_admin)` (`registry.py:157`) | `not_permitted` (README §6) |
| R7 | `retired` ends kept for the Registry's life (`registry.py:315`) | given back once nothing depends on them (§4.5) |
| R8 | no table version | `version`; `cursor_stale`; state format 4 |
| R9 | an `offer` not through a migration end, or without an end, is deferred with no condition (`registry.py:192-193`) | `strays += 1`, consumed |
| R10 | any well-formed message without a handler is deferred with no condition (`keyed.py:187-191`) | `strays += 1`, consumed (owner, 27 December) |
| R11 | non-matching `consent` and `moved` are consumed silently | counted in `strays` |
| R12 | `member` and `leave` are taken from any end (`registry.py:179-186`) | `member` only through an end toward a caller, `leave` only from a member; otherwise `strays += 1` |
| R13 | `create` judged by the Worker's package set (`known`, `registry.py:58-63`) | committed `approved`: outside it `not_approved`; inside it a Worker without the descriptor raises `NotHere` (decision D2, 28 December) |
| R14 | no way to change what a Registry may create | `approve {types, at}` through an admin end; `approved`, `approved_at` in the state (format 4) |
| R15 | one state function `serve` serves, offers, consents, moves members and ends (`registry.py:211-236`) | `SERVE`, `OFFER`, `CONSENT`, `MOVE`, `ENDING`, `ENDED`, one responsibility each; `now` may wait in a commit of another state, which then enters `SERVE` without acting (README §8a, 26 December) |

**Gaps found in the code:**

- `programs.md` §2.3 says `register` takes `mode?`; the code does not (`registry.py:302-307`).
- `list` cuts a large listing into text that cannot be continued (`registry.py:252`, `bounds.fit`).
- Three defers with no condition keep their channel from closing, since `close_returned` closes only channels with
  nothing unread (`keyed.py:268-285`): a `Stop` from a non-admin end (`registry.py:175-176`), an `offer` from a
  non-migration end (`registry.py:192-193`), and every well-formed message without a handler (`keyed.py:187-191`).
- `retired` ends are never released while the Registry lives (`registry.py:315`).
- `member` is taken from any end (`registry.py:179-186`): a registered service sending `member` on its entry's channel
  becomes a member, and `migrateOut` could then transfer an entered end (R12).
- `create` is judged against the Worker's package set, not committed state (`registry.py:58-63`); [new] R13.

## II.10 Tests

**Implementation tests (against Part II).** Existing (`tests/test_core_construction.py`, `tests/test_registry_contract.py`,
`tests/test_registry.py`, `tests/test_provisioning.py`): answers with a crash after every commit; everything read
together served in its commit; the same call waits while the first is asked upstream; a change repeated has no second
effect; a name registered while asked upstream; a request beside `Stop` in every order; `Stop` waits for members and
forwards; member migration; `create` moves no member; only an admin stops; `members` answers its view; a request
without room waits unread. New:
- one test per row of II.4, checking the state mutation and the disposition (consumed or deferred, and the defer's
  condition becoming true takes it);
- `SERVE` with the Worker lost before C1, between C1 and C2, and after C2, for a lookup, a change and a forward;
  `OFFER`, `CONSENT`, `MOVE` with the Worker lost before and after each commit, for a `migrateOut` and a move: no send
  twice, no answer lost; `now` and `upstream` empty in every commit of `SERVE` from C1 on; a request read while the
  Registry is in `MOVE` is served by the next `SERVE`, and a forwarded answer read then for a member about to move is
  passed on to it before the move; `SERVE` sends no `offer`, `consent` or `moved`;
- R4, R9, R10: a `Stop` through a use end, a stray `offer` and an `env` are consumed and the channel can then close;
- R7: an unregistered end goes back to the service at once; a looked-up end keeps working;
- R12: `member` from an entry's end, the registry above or a migration end, and `leave` from a non-member, are
  counted strays and change no record;
- R8: a register between two pages makes the second `cursor_stale`; R1: 1 000 entries complete across pages, never
  `truncated`; R2: each malformed request gets `bad_request` with nothing changed;
- R13: a `create` of a type outside `approved` is `not_approved` on two Workers with different package sets; an approved
  type on a Worker without its descriptor commits nothing (`NotHere`) and is served by a Worker with it, with no second
  child; R14: `approve` at a lower or equal `at` changes nothing, a higher one replaces the list, a repeat under its key
  gets the recorded answer.

**Protocol conformance (against Part I only).**
- I-1 a test executor written only from Part I registers, looks up, lists with paging, approves types, creates (and is
  refused `not_approved`) and stops a Registry, and checks every refusal name in §5.
- I-3 an independently written registry (a dict and the same messages) passes I-1.
- I-5 a caller whose looked-up service gave its end back gets `refused(unavailable)` and goes on; a caller whose Registry
  Worker is lost at each commit gets the same answers.

**Isolation.**
- I-2 the same I-1 test passes against a Registry whose `now`/`later` split is replaced by one list served after the
  commit; no caller change.
- I-4 every executor's Part I §10 example and `examples/compositions/*` run with no Registry in the system; the test
  asserts that no `std.registry` executor exists.

---

## Open questions

None. `create` judged from committed state was settled by decision D2 of 28 December (§2, §4.6, §4.6a, II.6).
