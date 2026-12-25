# Auth (`std.auth`): credentials by reference

**Status: first design, for review.** Builds on the shared contract in [`README.md`](README.md). **[now]** is the
code at `entelia-sel` `2534320` (file:line); **[new]** is proposed. Formal: SEL9 (`lean/Entelia/SEL/Auth.lean`),
read-only. Nothing here changes Formal or the Engine.

---

# Part I: public contract

Part I is all a caller needs. Nothing in Part II is needed to use Auth.

## 1. Purpose and boundary

Auth gives a caller a **credential reference** for an outside resource, as a principal, under the deployment's
policy. It never gives the secret.

**It does:**
- make ends bound to a principal: `session` through an admin end, `derive` through a bound end;
- answer `acquireCredential(resource)` with a reference `cred-…`, or with the URL where the principal must first
  consent (OAuth);
- check `Allow(principal, "credential:<resource>")` under its trust domain's policy before each reference.

**It does not:**
- authenticate users. Who the principal is was decided by whoever holds the admin end (today the Session Provider,
  after it verified the user's assertion);
- make the outside call. The service that uses the resource (MCP, a Model driver, a custom Tool) resolves the
  reference to the secret **inside its own Worker**, at the moment of the call;
- show a consent URL to anyone. That is the caller's work, for example through Interaction (`kind: authorize`);
- keep or pass secrets. No secret is ever in Auth's state, in a message, in the effect ledger or in a log.

**Secrets live only in the Worker that makes the outside call** [now: `std/src/entelia_std/credentials.py:1-11`,
`packages/mcp/src/entelia_mcp/__init__.py:139`]. A reference is a bearer name: whoever holds it can have the using
service use the secret, never learn it.

## 2. Ends and authority

Authority comes from the end a request arrives through, never from the request.

| End | What it carries | How it is obtained | A duplicate made by its holder carries |
|---|---|---|---|
| **admin end** | `session(principal)`: make a bound end for any principal | given at creation (`admins`) | **nothing**: Auth knows its admin ends by identity, so a new end is not one |
| **bound end** | one principal and, optionally, a set of resources: `acquireCredential`, `derive`, `describe` [new] | the `ok` of `session` or `derive` | **nothing**: the binding is to the end in Auth's state, so a plain duplicate is unbound |
| any other end | `describe` [new] only; every other operation is refused | a plain duplicate, or an end given at creation that is not an admin end | nothing |

- **Narrower ends are made only by Auth:** `derive {resources}` gives a new end of the same principal, with
  resources the intersection of the asked list and the caller's own. Never wider. An end bound to "all resources"
  (`resources: null`) may derive any list; an end bound to a list can only shrink it.
- **No end can change its principal.** No operation widens an end, moves it to another principal, or makes an
  admin end.
- **The trust domain is fixed at creation** (`domain`). A reference issued in one domain resolves in no other,
  whether or not they share a store [now: `credentials.py:110-112`].

## 3. Operations

The request is `call {key, req}` with `req.op`. Answers are `ok`, `refused` or `uncertain`, as in README §2.
Refusals every operation can get from the shared request path: `unknown_op`, `too_large`, `conflict` (same key,
other request), `released` (a key below the caller's `release`).

### 3.1 `session` (admin end)

| | |
|---|---|
| Request | `{op: "session", principal: str}`; `principal` non-empty [new: today any `str`, including `""`] |
| Result | `ok {ep: <end ref>}`: a new end bound to `principal`, with `resources: null` (whatever policy allows) |
| Refusals | `not_permitted` [new name; today `not_allowed`]: not an admin end, or the caller cannot read the answer. `bad_request` [new]: `principal` missing, not a string, or empty (today `not_allowed`, `packages/auth/src/entelia_auth/__init__.py:72-73`) |
| `uncertain` | never: nothing outside is touched |
| Repeat | the same key and request gets the same answer, naming the same end |
| Class | local: Auth's own state only |

### 3.2 `derive` (bound end)

| | |
|---|---|
| Request | `{op: "derive", resources?: [str]}`; absent: the same resources as the caller's end |
| Result | `ok {ep: <end ref>}`: a new end of the caller's principal, resources = asked ∩ caller's (sorted, unique) |
| Refusals | `bad_request`: `resources` not a list of strings. `unbound` [new name; today `not_allowed`]: the end is not bound. `not_permitted` [new name; today `not_allowed`]: the caller cannot read the answer |
| `uncertain` | never |
| Repeat | same answer, same end |
| Class | local |

An asked resource the caller does not have is silently left out; an empty result list is allowed, and every
`acquireCredential` through that end is then `denied`.

### 3.3 `acquireCredential` (bound end)

| | |
|---|---|
| Request | `{op: "acquireCredential", resource: str}` |
| Result | `ok {cred: "cred-<24 hex>"}`: a reference for `resource`, as the end's principal. **Or** `ok {authorize: <url>}`: the principal must consent at `url` first (an OAuth resource with no token yet). Nothing is held for the caller in that case: it asks again after the consent |
| Refusals | `unbound`: the end has no binding. `bad_request` [new]: `resource` missing or not a string (today `unbound`, `__init__.py:84-85`). `denied`: outside the end's resources, or the policy does not allow it. `unknown_resource`: the domain has no secret or OAuth configuration for it. `authorization_unavailable`: the OAuth authorization server could not be reached to start a consent. `store_unavailable`: the credential store did not answer. `program_error`: an unexpected failure, three times in a row |
| `uncertain` | rare: only after a lost Worker, when the service may not repeat the attempt itself [now: `std/src/entelia_std/tool.py:194-196`, `343-344`; Part II §6]. It means "a reference may have been made that nobody holds". See §6 |
| Repeat | the same key and request gets the same reference while the record keeps it |
| Class | `idempotent`: a reference that was made and never handed out is unguessable and expires, so making another is harmless |

**Why `refused` keeps its promise here.** Every refusal above is given either before anything was written, or after a
grant was written that nobody will ever hold. Such a grant cannot be used by anyone, and expires. This is the one
way Auth meets README §2 rule 3: an unheld reference is no outside effect anybody can observe.

**What a reference is** [now: `credentials.py:90-104`]: valid for one resource, one principal and one issuer; it
expires `credential_ttl_s` after it was issued (3600 s by default); a resolution after that finds nothing. For an
OAuth resource it resolves to that principal's own token, never another's, refreshed by the store when needed
[now: `credentials.py:115-117`].

### 3.4 `describe` [new] (any end)

| | |
|---|---|
| Request | `{op: "describe"}` |
| Result | `ok {bound: bool, principal: str \| null, resources: [str] \| null, admin: bool, effects: Effects, ops: {<op>: {revision: str}}}`. `effects` as [`tool.md`](tool.md) §4: class `idempotent`, `repeat_safe: ["acquireCredential", "describe"]`. `ops` names the operations this end may call, each with its revision (README §6) |
| Refusals | none beyond the shared ones |
| Class | local, reads only |

It lets an executor that received an end without a Registry learn what it can ask. It reveals only what the end
itself carries.

### 3.5 Effect operations

Because Auth's class is not `read`, it also answers `check_effect`, `record_resolution`, `resolver` and [new]
`unsettled` for its own calls ([`tool.md`](tool.md) §3.2) [now: `tool.py:96-97`]. A caller needs them only after an `uncertain`, which §6 tells it how to
avoid needing.

## 4. Capabilities

- `describe` [new] reports the end's binding, `effects` and per-operation revisions. Nothing else differs between ends.
- **What may differ by store:** files (`LocalVault`, the default) or OpenBao (`BaoVault`)
  [now: `credentials.py:135-245`]; which resources have secrets or OAuth clients; the reference lifetime
  (`credential_ttl_s`). None of this changes the operations or their answers.
- Not offered: `refreshCredential`, `revoke`, `resolveAuthorization` and credential scopes (Formal's `σ`). A caller
  renews by acquiring again. See "Open questions".

## 5. Guarantees and limits

- **No secret leaves the store** except into the using service's Worker, at the call.
- **One principal's reference never yields another principal's token.**
- **An end's rights only shrink** through `derive`, and only Auth makes ends.
- **A binding lasts as long as its channel.** When the channel of a bound end is closed, the binding goes.
- **Answers in any order**, matched by end, key and request; there is no ordering between calls.
- **Bounds:** Auth's state stays within `bounds.state()`; a request is left unread while its answer has no room. At
  most 32 calls wait at once. The number of bound ends is limited only by state bytes [now]; see "Gaps".
- **What is kept:** a call's answer until its key is released; a reference in the store until it expires (and,
  today, longer: see "Gaps").
- **No lists,** so nothing is cut.
- **Idle:** Auth holds no Worker. It never ends by itself [now]: it serves as long as anyone holds an end.

## 6. Failure and recovery, as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok {cred}` | keep the reference in state; pass it with each call to the using service (`cred` field) |
| `ok {authorize: url}` | show `url` to the principal (for example an Interaction `ask` of kind `authorize`), wait for the answer, then call `acquireCredential` again **under a new key**. Give up after a bound of your own (the Agent: 2 rounds) |
| `refused(denied \| unknown_resource \| unbound \| bad_request \| not_permitted)` | final for this end: do not retry the same request |
| `refused(store_unavailable \| authorization_unavailable \| program_error)` | nothing was handed out. Retry later under a new key, or report |
| `uncertain {call_id}` | ask again under a new key; after its answer, close the first call with `record_resolution` `not_happened` (basis `repeatable`), so it does not count against the bound ([`tool.md`](tool.md) §3.2). This is safe for `acquireCredential` only: a reference that may exist is held by nobody. It is not "turning `uncertain` into `refused`": the call is idempotent by contract, and the old reference is left to expire |

### 6.1 When a reference has expired or been revoked [new: exact steps]

The using service, not Auth, finds out. Its contract must say which refusal means "the reference did not resolve,
and nothing was sent"; for MCP that is `refused(bad_credential)` [now:
`packages/mcp/src/entelia_mcp/__init__.py:139-145`]. The caller then:

1. **Drops** the reference from its state.
2. **Acquires again:** `acquireCredential {resource}` under a **new** key (the old key would answer the old
   reference from the record).
3. On `ok {cred}`: **sends the call again under a new key**, with the new reference. A new key is required: the
   same key with another `cred` is `refused(conflict)`.
4. **Only if the using service answered `refused`.** On `uncertain` the call may have run: it is never sent again.
   The caller settles it first (README §5), or reports it.
5. **At most once per call.** A second `bad_credential` for the same call is passed up as a refusal, so an expiry
   loop cannot run forever. The Agent does exactly this [now: `packages/agent/src/entelia_agent/tools.py:278-283`].

A using service's `refused(unauthorized)` (the outside server rejected a valid reference's token) means the same for
the call, and the caller drops the reference, but does not retry this call: the next call acquires a new one [now:
`tools.py:284-285`].

## 7. Endpoint rules

- **Lending:** `session` and `derive` duplicate the caller's channel and the caller receives the new end in the
  commit of the `ok`. The answer names it under `ep`.
- **Giving back:** the holder transfers the end over itself. Auth then holds both ends and closes the channel, and
  the binding goes with it. Give an end back only when no call through it is open.
- **Passing on:** a bound end may be passed to another executor; it carries the same principal and resources. To give
  someone less, `derive` first and pass the narrower end.
- **No end in any other answer.** `acquireCredential` passes only a reference string.
- **Ending words (README §6):** none accepted [now]. Auth never ends by itself; see Open question 4.

## 8. Use with no Agent

An executor that holds a bound Auth end and an MCP end (from `examples/compositions/word_count.py`, in today's dict
form):

```python
# one credential for all requests; asked once, renewed on bad_credential
if s.due and s.access is Access.NONE:
    self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp"}, "credential")
    s.access = Access.ASKED
...
def answered(self, ctx, key, call, out):
    if call.purpose == "credential":
        s.cred = out["ok"].get("cred") if "ok" in out else None   # {authorize: url} -> no cred: report it
    elif out == {"refused": "bad_credential"}:
        s.cred, s.access = None, Access.NONE                       # steps 1-2 of §6.1; resend the job once
```

No Registry, Provider or Agent is involved: an end and Auth's contract are enough.

---

# Part II: internal design

For whoever builds or replaces Auth. A caller never needs it.

## 1. State

`AuthState` [now: `__init__.py:17-29`] extends the Tool state (`std/src/entelia_std/tool.py:61-65`), the record
(`std/src/entelia_std/record.py:37-41`) and the keyed service state (`std/src/entelia_std/keyed.py:53-60`).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `format` | `int` = 4 | state format | constant |
| `domain` | `str` | trust domain; `""` is the Worker's own configuration | set at creation, never changed |
| `admins` | `list[Endpoint]` | Auth's ends whose peers may `session` | set at creation, never changed [now] |
| `bound` | `list[Bound]` | `Bound {end: Endpoint, principal: str, resources: list[str] \| None}` | each `end` is Auth's and its channel open; at most one entry per `end`; `resources` sorted and unique or `None`; a derived entry's resources ⊆ its parent's when the parent's are not `None` |
| `record` | `list[Kept]` | each call with `st ∈ {INTENT, UNCERTAIN, DONE}`, its answer, `call_id` | `DONE` has `out`; an `INTENT` exists only between its commit and its settlement in the same activation, or after a lost Worker |
| `work` | `list[Job]` | calls read, not yet served | ≤ 32 with `answers` |
| `low` | `dict[Endpoint, int]` | per caller: keys below it released | only grows |
| `resolvers` | `dict[Endpoint, Resolver]` | resolver ends Auth made | ≤ 256 |
| `ledger_id`, `ledger_seq` | `str`, `int` | effect ledger binding | `ledger_seq` only grows |
| `next_key`, `calls`, `links` | | Auth makes no calls: `calls` is always empty | |
| `answers` | `list[Answer]` | answers decided in a handler | sent by the next transition |
| `strays` | `int` | malformed messages | only grows |

- **No secret in any field.** `record` keeps `{cred: ι}` answers until released: a reference, which H_cred allows
  in committed data. The ledger keeps only digests of results (`retain_results = False`, `__init__.py:46`).
- **Initial states** [now: `init/std.auth.json`]: `domain`, `admins` and `bound` may be set by the creator; every
  other field has its default (`keyed.py:111-115`).
- **Rest:** `work` and `answers` empty, no `INTENT`. **Termination:** none [now]; see "Open questions".

## 2. Handlers

All shared; Auth adds none.

| Message | Accept | Refuse | Defer |
|---|---|---|---|
| `call` (`keyed.py:146-165`) | to `work`, through `ToolService.asked` (`tool.py:149-153`) and `Recorded.asked` (`record.py:65-68`) | stray if malformed; `too_large`; `unknown_op`; `released` for a key below `low`; a resolver end asking beyond its rights: `not_permitted` / `unknown_call` | no room (`full`), the same call still waiting, or an earlier call of the same caller unread (`out_of_turn`) |
| `release` (`record.py:70-81`) | raises `low`, drops told `DONE` entries below it | stray if malformed | while a call below it still waits |
| `reply` | never expected | stray | — |
| other well-formed | — | — | kept unread |

## 3. Transitions and control states

One control state, `serve` [now: `tool.py:156-173`]. Each activation, in order:

1. **send answers** decided by handlers (`keyed.py:248-261`);
2. **keep what came:** a commit of its own if the read calls are large (`record.py:83-88`);
3. **recover** any `INTENT` left by a lost Worker: `uncertain` for `acquireCredential`, done again for a local
   operation (`tool.py:360-367`); commit each;
4. **serve each call in `work`**, oldest first, **one commit per call** (`tool.py:164-168`):
   - `repeated`: the recorded answer, or `refused(conflict)` (`record.py:102-108`);
   - local (`session`, `derive`, `describe` [new], effect operations): `local()` (`__init__.py:59-76`) in the
     same commit;
   - `acquireCredential` (`tool.py:191-197`, `330-358`): guard `reachable` (the domain exists here, else the call
     waits for another Worker, `__init__.py:52-53`); reserve in the ledger; `invoke` (`__init__.py:82-102`);
     record and reply in the same commit;
5. **settle resolutions** told by the operator for gone callers (`tool.py:246-255`);
6. drop released results, end finished resolvers, send `release` (none: Auth calls nobody), close returned channels
   and drop their bindings (`__init__.py:78-80`).

**`local` for `session`:** guard: the end is in `admins`, `principal` is a string [new: non-empty, else
`bad_request`], the caller is there. Sends: nothing. Channel: `duplicate(via)`. State: append `Bound(mine,
principal, None)`. Postcondition: answer `ok {ep}` recorded and replied in this commit.

**`local` for `derive`:** guard: the end is bound; `resources` absent or a list of strings. State: append
`Bound(mine, principal, asked ∩ own)`. Same postcondition.

**`invoke` for `acquireCredential`:** binding present → resource in its list (if any) → `Allow` → `issue`. Each
failure maps to one refusal (§3.3). `oauth.AuthorizationRequired` maps to `ok {authorize: url}`.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `admins` | Auth's ends of the creators' channels | never | never [now] |
| `bound[].end` | Auth's end of each bound channel | the peer end, in the `ok` of `session`/`derive` | the holder transfers its end back; Auth closes the channel and drops the entry |
| `resolvers` | resolver ends | the peer, in the `ok` of `resolver` | returned to the holder once all its calls are settled (`tool.py:287-293`) |

## 5. Backend contract

Auth's backends are the **credential store**, the **policy** and, for OAuth resources, the **authorization
server**. They are bound by the Worker's configuration per trust domain (`credentials.py:34-44`).

**Credential store** (`CredentialBackend`, `credentials.py:51-67`):
- `issue(resource, principal) → ι`: `KeyError` if unknown; `oauth.AuthorizationRequired(url)` if consent is
  needed; `StoreUnavailable` if it could not answer. A grant written and not returned must be harmless: unguessable
  (≥ 96 random bits), bound to one resource, principal and issuer, and expiring;
- `resolve(ι, resource) → secret | None`: `None` for an unknown, foreign, expired or other-resource reference;
  called **only by the using service's Worker**;
- `revoke(ι)`: after it, `resolve` gives `None`;
- `secret(name)`: a Worker's own secret by name.

In README §3 terms: `KeyError` is `Rejected(unknown_resource)`; `StoreUnavailable` is `NotSent` or an inert write,
mapped to `refused(store_unavailable)`; there is no `Unknown` that matters, because an unheld grant is inert.

**Policy** (`authz.PolicyBackend.allow`, `std/src/entelia_std/authz.py:31-32`): denies by default.

**OAuth** (`std/src/entelia_std/oauth.py`): discovery, PKCE, token refresh. The code exchange happens at the
gateway's callback and in the store, outside committed state (`docs/spec/proposals/mcp-oauth.md` §3).

**A new store is tested** by failing it before, during and after `issue`, and checking that no answer hands out a
reference that resolves to a wrong principal or resource.

## 6. Worker realization

`acquireCredential`, idempotent: everything is one commit.

```
read call ─▶ [commit: work, if large] ─▶ reserve in ledger ─▶ store.issue ─▶ commit: record DONE {cred}, reply
```

| Worker lost | Effect outside | What happens next |
|---|---|---|
| before the reservation | none | the call is served again by the next activation |
| after the reservation, before `issue` | a ledger row | served again; the ledger decides whether this attempt may run again [to check with `tool.md`]; if it says never, the answer is `uncertain` (§6 of Part I) |
| after `issue`, before the commit | a grant nobody holds | served again: a second reference is issued and answered. The first expires |
| after `issue` of `{authorize}`, before the commit | a pending OAuth authorization in the store | served again: a new consent URL. The old pending entry is one-use and stale |
| after the commit | — | the answer is in the record and was sent |

`session` and `derive` touch nothing outside: lost before the commit, they are done again; the new end and the
binding are made in the same commit as the answer.

## 7. Traces

**Normal.** Session Provider → `session {principal: "alice"}` through its admin end: `ok {ep: e1}`; `bound =
[(e1, alice, null)]`. U → `derive {}` through `e1`: `ok {ep: e2}`. Agent → `acquireCredential {resource: "github"}`
through `e2`: one commit, `ok {cred: "cred-3f…"}`. MCP resolves it in its own Worker at `invoke`.

**Refused.** A plain duplicate `e3` of `e2` → `acquireCredential`: `refused(unbound)`. `e2` derived to
`["drive"]` → `acquireCredential {resource: "github"}`: `refused(denied)`. Nothing outside changed.

**Partly failed: consent.** `acquireCredential {resource: "notion"}`: `ok {authorize: "https://…"}`. The caller
asks the user (Interaction, `kind: authorize`); the user consents in a browser; the gateway's callback stores the
token. The caller asks again under a new key: `ok {cred}`.

**Expired.** Two hours later MCP answers `refused(bad_credential)`. The caller drops the reference, acquires a new
one under a new key, and sends the MCP call once more under a new key (§6.1).

**Stopped.** A caller gives its bound end back while `acquireCredential` is in `work`: the answer cannot be read
(`there` is false), so none is sent; the channel is closed and the binding and record entries go with it.

**Recovered.** Worker lost after `issue`, before the commit: the next activation issues `cred-9a…` and answers it.
The first grant is never used and expires.

## 8. [now] versus [new]

| Item | [now] | [new] |
|---|---|---|
| malformed `principal` | `refused(not_allowed)` (`__init__.py:64,72-73`) | `refused(bad_request)` |
| empty `principal` | accepted (`__init__.py:72`) | `refused(bad_request)` |
| malformed `resource` | `refused(unbound)` (`__init__.py:84-85`) | `refused(bad_request)` |
| `describe` | none | a local read of the end's binding (§3.4) |
| expired reference | the Agent renews once (`tools.py:280-283`); nothing written for other callers | the exact caller steps of §6.1, part of the contract |
| `uncertain` from `acquireCredential` | possible via the ledger (`tool.py:194-196`), undocumented | documented; the caller acquires again under a new key and closes the first call (basis `repeatable`) |
| an end lacking the right | `refused(not_allowed)` for a non-admin `session` and an unbound `derive` (`__init__.py:64-73`) | `not_permitted` and `unbound` (README §6); `not_allowed` stays only for policy refusals |
| refusal promise for an inert grant | implicit (`credentials.py:7-11`) | stated (§3.3) |
| OAuth pending authorizations | not in Auth's state; the store keeps them; `ok {authorize}` | unchanged; `mcp-oauth.md` §2 says Auth state records them, and that the Agent sees `refused(authorization_required)`: that text is out of date and is corrected to the code |

## 9. Tests that prove it

**Contract:**
- each refusal of §3, through the right and the wrong end kind, by name;
- a plain duplicate of an admin end and of a bound end carries nothing (exists in part:
  `tests/test_service_construction.py:252`);
- `derive` never widens (exists: `test_service_construction.py:266`); `derive` of `derive` stays within both;
- two trust domains never share a reference (exists: `test_service_construction.py:281`);
- one principal's OAuth reference never yields another's token (exists: `tests/test_oauth.py`);
- the secret scan of states, payloads, ledger and logs finds no secret (exists: `test_oauth.py`, `test_e2e.py`);
- the Worker lost at each point of §6 gives the answers of §6;
- the store failing before, during and after `issue` gives only refusals that hand out nothing.

**Isolation:**
- *From Part I alone:* a new executor written only from Part I acquires, renews on expiry by §6.1, and handles
  `authorize`.
- *Internals changed, no caller change:* replace `bound: list[Bound]` with a map, or keep bindings in a different
  layout; the caller's tests pass unchanged.
- *Independent implementation:* a second Auth written from Part I (for example one that issues references from an
  external broker) passes the same caller tests.
- *No Registry, Provider or Agent:* `word_count.py` with an Auth end given at creation
  (`tests/test_compositions.py`).
- *Failure through published answers only:* the caller handles `store_unavailable`, an Auth Worker restart mid-call,
  and `uncertain`, using only §6.

---

## Open questions

1. **Credential scope.** Formal's `acquireCredential(k, r, σ)` has a scope `σ`; SEL has the resource only and every
   reference has scope `use` (`credentials.py:102`). Add `scope?: str` to the request and the reference, or record
   that SEL fixes `σ = use`?
2. **`refreshCredential` and `resolveAuthorization`.** Formal offers both. SEL renews by acquiring again, and
   completes a consent by acquiring again after the callback. Keep that (fewer operations), or add them?
3. **`revoke`.** The store can revoke (`credentials.py:120-122`) and `mcp-oauth.md` lists `revoke(resource)`; no
   operation offers it. Who may revoke: the bound end for its own references, the admin end for a principal?
4. **Auth's own end.** Auth has no `stop` and never terminates. Should a session's Auth (if one is ever made per
   session) take `stop` from its parent, as Interaction does?
5. **`uncertain` at all.** Since an unheld reference is inert, Auth could answer a closed ledger attempt by issuing
   again instead of `uncertain`. That needs a change in the shared Tool code (`tool.py:194-196`); it is one of the
   alternatives of [`tool.md`](tool.md) open question 1 (A1).
6. **Admin ends.** `admins` is fixed at creation. Is a `grantAdmin` / end hand-over needed (for example when the
   Session Provider is replaced)?
7. **Should a reference's expiry be told** in `ok {cred, expires_in_s}`? A caller cannot read a clock in a
   transition, so today it would only be shown to people.

## Gaps found in the code

1. Malformed requests get misleading refusals: `not_allowed` for a bad `principal` (`__init__.py:72-73`), `unbound`
   for a bad `resource` (`__init__.py:84-85`).
2. An empty `principal` is accepted by `session` (`__init__.py:72`).
3. The number of bound ends is limited only by state bytes. A holder that derives in a loop without giving ends back
   fills Auth's state, and then every caller's requests wait (`full`). A per-end cap, refused `too_many_ends`, would
   keep one caller from blocking others.
4. `LocalVault` never deletes expired grants (`credentials.py:106-118`): the vault directory only grows. Nothing
   sweeps it.
5. Grants issued and never handed out (Worker lost after `issue`) are not revoked; they wait for expiry. Harmless,
   but they count toward gap 4.
6. `mcp-oauth.md` §2 disagrees with the code: it says Auth state records pending authorizations and that the Agent
   sees `refused(authorization_required)`. The code keeps them in the store and answers `ok {authorize}`.
7. The ledger keeps an `acquireCredential` request's identity with no scope (gap of Open question 1).
