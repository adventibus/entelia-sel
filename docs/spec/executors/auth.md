# Auth (`std.auth`): resource authority by reference

**Status: v0.1 design, 28 December (Phase 0).** Builds on [`README.md`](README.md) (§8a the standard, §8b timed
duties, §8c late answers), [`tool.md`](tool.md) and [`timing.md`](timing.md) (`std.wait`).
Part I unmarked text is what the code at `d0172a4` does; **[v0.1]** marks a contract change of this round. Part II
rows are marked **[now]** (the named code function does it at `d0172a4`) or **[change n]** (Part II §9). Formal:
`spec/sel.md` "Auth Service and credential mediation" (`b43a0f2`; SEL9, `lean/Entelia/SEL/Auth.lean`), read-only.
Nothing here changes Formal, the Engine or the SDK.

---

# Part I: public contract

## 1. Purpose

Auth gives a caller a **credential reference** for one outside resource and one scope, as one principal, under the
deployment's policy. It never gives the secret. Any executor that must use an outside resource on someone's behalf (MCP,
a Model driver, a custom Tool) can use it; no Agent is needed.

**Auth is not a credential lookup.** It has six responsibilities, each its own operation here and its own place in
Part II:

| Responsibility | Operation | Part II |
|---|---|---|
| issue a reference for a granted `(principal, resource, scope)` | `acquireCredential` | `ISSUE` |
| run the authorization flow: start it when consent is needed, complete it for exactly the asked scope | `{authorize, pending}` answer; `resolveAuthorization` | a `pending` record; `ISSUE` |
| keep scope limits real | checked on every issue and refresh (§6) | `ISSUE`, `REFRESH`, the store |
| renew | `refreshCredential` | `REFRESH` |
| revoke | `revoke` | `REVOKE` |
| settle unsettled outside effects | `reconcile` (`check_effect` only observes, in `SERVE`); at the end, the store lookups; at any time, the operator's decisions through its settlement-only end | `SETTLE`, `END_OPERATOR`, `SERVE` |

Making ends (`session`, `derive`, `grantAdmin`) and `describe` are local.

**It does not:**
- authenticate users. Who the principal is was decided by whoever holds the admin end (today the Session Provider,
  after it verified the user's assertion). A bound end stands for Formal's "the requester was authenticated as `u`";
- make the outside call. The using service resolves the reference to the secret **inside its own Worker**, at the call;
- stand in front of ordinary calls. A service that needs no outside credential is called directly;
- **know how consent reaches a person.** It answers a URL; the caller shows it (for example through Interaction,
  `kind: authorize`), by any means it likes;
- keep or pass secrets. No real secret is ever in Auth's state, a commit, the journal, a message, the effect ledger or a
  log, however short-lived (a one-minute token, a refresh token, a code): only opaque references (Formal H_cred).

**A reference** stands for exactly `(principal, resource, scope)` (Formal `CredentialFor(ι, u, r, σ)`) and one trust
domain. It is a bearer name: whoever holds it can have the using service use the secret, never learn it.

## 2. Endpoint

| End | How it is obtained | Passed on | Given back |
|---|---|---|---|
| **admin end** | given at creation (`admins`), or the `ok` of `grantAdmin` | to a successor, after `grantAdmin` (§8) | by its holder; Auth then closes the channel and the end is no longer an admin end |
| **bound end** | the `ok` of `session` or `derive`, lent with the answer | carries the same principal and grants to whoever receives it; to give less, `derive` first | by its holder; the binding and its pending authorizations go with the channel |
| **plain end** | a duplicate made by a holder (a Registry `lookup` included) | — | — |
| **resolver end** | the `ok` of `resolver` ([`tool.md`](tool.md) §2) | as there | by itself once its calls are settled |
| **operator end** [v0.1] | given at creation as `init.operator`, or none (`admin.md` gives it to the operator as `bootstrap:run:settle:<name>`) | as a resolver end: the right moves with it | by its holder only; never by itself |

**The operator end [v0.1]** (owner decision of 28 December) is a **settlement-only** end: the resolver contract of
[`tool.md`](tool.md) §3 over **every** call of this Auth, of any end, now and later (a resolver over every call,
`tool.md` §3), with both rights `check` and `settle`, plus `resolve {call_id}` and `describe`. It is served at any
time, before and after `Stop`. It never makes a session, issues, refreshes, revokes, grants an admin end or stops Auth:
those are `refused(not_permitted)`. Only Auth's creator gives it. No end is passed in any other answer. [v0.1] After `Stop`, Auth may hold the parent end of a `std.wait` it spawned
([`timing.md`](timing.md)); it is never passed and carries nothing for others.

## 3. Authority

Authority comes from the end (README §1):

| End | What it may do | A duplicate made by its holder carries |
|---|---|---|
| **admin end** | `session(principal)`; `revoke` of any principal's references; `grantAdmin`; `describe`; the settlement operations for its own calls; the `Stop` notice | **nothing**: admin ends are known by identity |
| **operator end** [v0.1] | `check_effect`, `record_resolution`, `reconcile`, `unsettled` for every call of Auth; `resolver` (a resolver end for some of them, rights within its own); `resolve`; `describe` | **nothing**: known by identity; to delegate, ask `resolver` |
| **bound end** | one principal and its `grants`: `acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke` of its principal's references, `derive`, `describe` | **nothing**: the binding is to the end |
| **plain end** | `describe` only; every other operation is `refused(unbound)` | nothing |

- **`grants`**: `null` (whatever policy allows), or a list of `{resource: str, scopes: [str] | null}`; `scopes: null`
  is any scope the policy allows for that resource.
- **Narrower ends are made only by Auth:** `derive {grants?}` gives a new end of the same principal with the
  intersection of the asked grants and the caller's. Never wider, never another principal, never an admin end.
- **The trust domain is fixed at creation** (`domain`). A reference issued in one domain resolves in no other.
- **Guarantees.** No secret leaves the store except into the using service's Worker, at the call. One principal's
  reference never yields another principal's token; a reference never yields more than its scope. An end's grants only
  shrink; a refresh never widens.

## 4. Operations

Request and answers as README §1–2. Every operation that hands out a reference answers
`Credential = {cred: "cred-<24 hex>", resource: str, scope: str, expires_at: int}`. `expires_at` is milliseconds since
the epoch: from then on the reference resolves to nothing. It is information, not something a transition decides on.

| Operation | End | Request | `ok` result |
|---|---|---|---|
| `session` | admin | `{op: "session", principal: str}`, non-empty | `{ep}`: a new end bound to `principal`, `grants: null` |
| `derive` | bound | `{op: "derive", grants?: [Grant]}`; absent: the caller's | `{ep}`: a new end of the caller's principal, grants = asked ∩ caller's |
| `acquireCredential` | bound | `{op: "acquireCredential", resource: str, scope?: str}`; `scope` absent: the resource's default scope in this domain | `Credential` for exactly `(principal, resource, scope)`, **or** `{authorize: <url>, pending: str}`: the principal must consent at `url` first |
| `resolveAuthorization` | bound | `{op: "resolveAuthorization", pending: str}` | `Credential` for exactly the recorded `(principal, resource, scope)`, once the outside flow (consent and code exchange, at the gateway's callback, outside committed state) has completed for exactly that scope |
| `refreshCredential` | bound | `{op: "refreshCredential", cred: str}` | `Credential`: a new reference for **the same** `(principal, resource, scope)`, with a new `expires_at`; **or** `{authorize, pending}` when the outside grant needs consent again |
| `revoke` | bound | `{op: "revoke", cred: str, outside?: bool}`: one reference of its own principal | `{revoked: int, outside: int}` |
| `revoke` | admin | `{op: "revoke", principal: str, resource?: str, outside?: bool}`: every reference of that principal (for that resource) issued up to the call's generation (§6) | `{revoked: int, outside: int}` |
| `grantAdmin` | admin | `{op: "grantAdmin"}` | `{ep}`: a new admin end, transferred with the answer |
| `resolve` [v0.1] | operator | `{op: "resolve", call_id: str}`: any unsettled call of this Auth | `{call_id, disposition}`: the operator's decision, written in the effect ledger outside Auth, found there and now adopted |
| `describe` | any | `{op: "describe"}` | below |

`outside` defaults to `false`. `revoked` counts the references that now resolve to nothing, `outside` the outside
tokens revoked at the authorization server (`0` unless `outside: true`).

**`describe`** → `ok {bound: bool, principal: str | null, grants: [Grant] | null, admin: bool, operator: bool, credential_ttl_s: int,
scopes: [{resource: str, scopes: [str], default: str}], revokes_outside: bool, effects: Effects, timed: {end_retry_ms:
int | null, operator_recheck_ms: int | null, adopt_ms: int | null}, ops: {<op>: {revision: str}}, sizes: {request_bytes:
int, result_bytes: int}}` (`sizes`: [`tool.md`](tool.md) §4.3).
- `scopes`: **scope discovery, within the end's authority.** For a bound end, the resources its grants cover and, for
  each, the scopes the store can enforce (§6) within those grants, and the default scope. An admin or plain end gets
  `[]`. It is what the store is configured with, not a promise: `acquireCredential` decides.
- `revokes_outside`: whether `revoke {outside: true}` can be served by this store.
- `effects` as [`tool.md`](tool.md) §4.3: `class` (§6); `repeat_safe` as §4.1; [v0.1] `effect_free`: `session`,
  `derive`, `grantAdmin`, `resolve` (the operations that are never `uncertain`, besides `describe` and the settlement
  operations); `supersedable: []`; `reconcile: true`; `fences: []`.
- `timed` [v0.1]: each timed setting it commits, as fixed at creation, in milliseconds or `null` (off) (README §8b):
  the two of §8 and the shared adoption setting `adopt_ms` ([`tool.md`](tool.md) §4.3), exactly these three.
- `ops` names what this end may call. It reveals only what the end itself carries.

**Settlement operations.** Auth answers `check_effect`, `record_resolution`, `resolver`, `reconcile` and `unsettled` for
its own calls ([`tool.md`](tool.md) §4.2): through the end that made a call, a resolver of it, or [v0.1] the operator
end, which reaches every call.

**Formal's request kinds:** `acquireCredential`, `resolveAuthorization` and `refreshCredential` are offered with Formal's
result relations (an `ok` holds only for the same `(u, r, σ)`). `authenticate`, `authorize` and `validateDelegation` are
not offered. `revoke` is operational: Formal claims no revocation, and none is claimed here beyond §6.

### 4.1 Which operations may answer `uncertain` [v0.1]

| Operation | May be `uncertain` | Outside effect | Repeat under a new key after `uncertain` (`repeat_safe`) |
|---|---|---|---|
| `acquireCredential` | yes | a grant in the store, held by nobody if the answer was lost; it expires | yes |
| `resolveAuthorization` | yes | the same | yes |
| `refreshCredential` | yes | a new grant; for OAuth, perhaps a rotated refresh token at the authorization server | only where the store states that its authorization server tolerates a reused refresh token |
| `revoke` (bound end, one reference) | yes | that reference ended | yes |
| `revoke` (admin end, by principal) | yes | references up to the recorded generation ended | **no**: a new call is a new decision |
| `session`, `derive`, `grantAdmin`, `resolve`, `describe`, settlement | never | none (local) | — |

The class of the executor (one class, README §4) is in `describe.effects.class` (§6). A caller decides from
`describe.effects` alone how to treat an Auth call: an operation outside `effect_free` carries an outside effect, and its
`uncertain` is settled as README §5 says, never dropped or read as a refusal.

## 5. Results

**Refusals any operation can get:** `unknown_op`, `too_large`, `conflict`, `released`, `bad_request`; `ending`: Auth
accepted `Stop` (§8) and takes no new call; nothing was done. Repeats and settlement are never answered `ending`
before the give-back. Through an end that lacks the operation: `not_permitted` (an end of the wrong kind) or `unbound`
(a plain duplicate).

| Operation | Refusals |
|---|---|
| `session` | `not_permitted` |
| `derive` | `unbound`; `too_many_ends`. An asked grant the caller does not have is left out; an empty result is allowed, and every `acquireCredential` through that end is then `not_allowed` |
| `acquireCredential` | `not_allowed`: outside the end's grants, or the policy does not allow it. `unknown_resource`: no secret or OAuth configuration for it. `scope_unsupported`: the resource cannot be given a secret limited to this scope. `authorization_unavailable`, `store_unavailable`: nothing handed out |
| `resolveAuthorization` | `authorization_pending`: not completed yet, nothing changed; ask again later under a new key. `authorization_denied`. `authorization_expired`: the pending authorization is gone at the store. `scope_mismatch`: the grant obtained is not exactly the requested scope; no reference is made. `unknown_pending`: not a pending authorization of this end. `not_allowed`. `store_unavailable` |
| `refreshCredential` | `unknown_credential`: not issued in this domain to this end's principal, or no longer known. `revoked`. `not_allowed` (re-checked now). `authorization_unavailable`, `store_unavailable` |
| `revoke` | `unknown_credential` (bound end); `outside_unsupported`: `outside: true` and the store cannot revoke a named token; nothing revoked; `store_unavailable` |
| `grantAdmin` | `not_permitted`; `too_many_ends`: 8 admin ends live |
| `resolve` [v0.1] | `not_permitted`: not through the operator end; `unknown_call`: not an unsettled call of this Auth; `unresolved`: the ledger holds no decision for it yet, nothing changed; ask again under a new key once one is written |
| any operation but settlement, `resolve` and `describe`, through the operator end [v0.1] | `not_permitted` |
| `describe` | the envelope refusals only |

**Why `refused` keeps its promise.** Every refusal is given before anything was written, or after a grant was written
that nobody will ever hold. Such a grant cannot be used by anyone, and expires.

**What the caller does:**

| Answer | What the caller does |
|---|---|
| `ok Credential` | keep `cred`; pass it with each call to the using service |
| `ok {authorize, pending}` | show `url` to the principal by its own means (for example Interaction `ask {kind: authorize}`), then `resolveAuthorization {pending}` under a new key; on `authorization_pending` ask again later. Give up after a bound of its own |
| `refused(not_allowed \| unknown_resource \| scope_unsupported \| scope_mismatch \| unbound \| not_permitted \| bad_request)` | final for this end and request |
| `refused(store_unavailable \| authorization_unavailable)` | nothing was handed out. Retry later under a new key |
| `refused(ending)` | nothing was done; use another Auth end, if any. An `uncertain` call of its own can still be settled here until Auth gives its end back (§8) |
| `uncertain {call_id}` | keep it unsettled and ask `reconcile {call_id}`: the store keeps every outside operation under the `call_id` that made it, so it answers `happened` (for an issue or refresh: a grant exists, and Auth ends it, since nobody holds it; for a revoke: done, up to its recorded generation or token ids), `not_happened` (nothing, and the store now refuses that `call_id`, so nothing can appear later), or `unknown` (a refresh whose outside step started and whose result was not written). Meanwhile ask again under a new key only for a `repeat_safe` operation (§4.1) |
| an answer after the caller stopped waiting | still a real outcome (README §8c; §8.1 below) |

A later success never closes an earlier Auth call (README §5).

### 5.1 When a reference has expired or been revoked

The using service, not Auth, finds out. Its contract says which refusal means "the reference did not resolve, and
nothing was sent"; for MCP that is `refused(bad_credential)`. The caller then:

1. **Drops** the reference.
2. **Renews:** `refreshCredential {cred}`, or `acquireCredential` with the same resource and scope, under a **new** key.
3. On `ok Credential`: **sends the call again under a new key**, with the new reference. The same key with another
   `cred` of the same principal and scope is the same call (`mcp.md` §7) and gets the recorded answer.
4. **Only if the using service answered `refused`.** On `uncertain` the call may have run: it is settled first.
5. **At most once per call.** A second `bad_credential` for the same call is passed up as a refusal.

A using service's `refused(unauthorized)` (the outside server rejected a valid reference's token) means the call was
not done; the caller drops the reference but does not retry this call.

## 6. Effects

**Scope is real or refused.** A reference for scope `σ` resolves only to a secret that carries no more than `σ` at the
resource: a token granted for exactly `σ`, or a scoped key. Where the resource has one secret for every scope, Auth
issues only the domain's declared scope for it and refuses any other `scope_unsupported`; it never claims a limit the
resource does not enforce (README §7).

**`acquireCredential`, `resolveAuthorization`:** late-harmless: a reference made and never handed out is held by nobody
and expires.

**`refreshCredential` is not idempotent by assumption.** Each refresh makes a new reference, and an OAuth refresh may
rotate the refresh token at the authorization server: sending the old one again can be refused, or, where the server
detects reuse, revoke the whole token family. So:
- **Fence:** the store keeps each refresh under its `call_id`. A repeat of a `call_id` whose result was written returns
  that same reference; a repeat of one whose outside refresh was started and whose result was not written is never sent
  again: Auth answers `uncertain`.
- A new refresh under a new key after an unknown one only where reuse is tolerated (§4.1); otherwise the caller settles
  the first call first, and on `unknown` closes it `happened` and acquires again (which may need consent).
- The old reference stays valid until its own `expires_at`; a caller that wants it gone sends `revoke`. A refresh never
  asks the principal unless the authorization server demands it.

**A whole-principal revoke is not idempotent by assumption.** Replayed later, "revoke every reference of `u`" would also
kill a reference issued after the first call. So the store gives every grant a **generation** that only grows; the first
execution records under its `call_id` the highest generation then issued (`upto`), and every repeat of that `call_id`
revokes only grants up to `upto`. A bound end's revoke names one exact reference and is late-harmless.

**Revoking at the authorization server only when asked.** Without `outside: true`, revoke ends references only; the
OAuth tokens stay, so a new reference for the same principal, resource and scope can still use them. With `outside:
true`, the store also revokes the exact tokens behind the revoked references, recorded under the `call_id` at the first
execution; a repeat revokes those token ids only. `outside` is never implied by another field, an admin end, or `Stop`.

**What revocation means.** After `ok`, the reference resolves to nothing in every using service's Worker, so each new
call with it is refused before sending. It does **not** recall a call that resolved the secret before.

**Class.** Auth has one class, fixed at creation from what its store states. It is `idempotent` only where the store
keeps **every** outside operation under its `call_id` (issue, refresh, a named revoke, the `upto` of a whole-principal
revoke, the token ids of an outside revoke). Otherwise the creator fixes `nonrepeatable`: every outside call is sent at
most once, and an unknown one is settled by `reconcile` or by `happened`.

## 7. Concurrency

- **Answers in any order** (README §1). Auth promises no order between two calls, even on one end.
- **Repeat:** the recorded answer, for every operation. `session`, `derive`, `grantAdmin`: the same end.
- **Pending authorizations:** at most one per end, resource and scope; asking `acquireCredential` again returns the same
  `pending` while the store keeps it.

## 8. Lifecycle

- **Creation:** with `domain`, `admins`, optional initial `bound` ends, [v0.1] `operator` (the settlement-only end, or
  none), `credential_ttl_s`, the class, `end_lookups`, and [v0.1] the two timed settings, all fixed then. **Timed settings** [v0.1], in milliseconds or `null` (README §8b):

  | Setting | Default | Meaning | `null` (off) |
  |---|---|---|---|
  | `end_retry_ms` | `30000`, with `end_lookups` 5 | after a lookup round at the end that found the store unavailable, the wait before the next, doubling each round | one round; what the store cannot answer goes to the operator at once |
  | `operator_recheck_ms` | `60000` | while calls wait for the operator at the end, when the ledger is read again with no message: doubling, at most 1 h | the ledger is read only when Auth runs for a message |

  A due is never acted on before its time; no latency is promised (`timing.md` Part I). `describe.timed` repeats the
  settings, with the shared `adopt_ms` (§4).
- **Hand-over.** When the party that manages Auth is replaced, the old admin asks `grantAdmin`, passes the new end to
  its successor, then gives its own end back; it stops being an admin end when its channel closes. Bound ends and
  pending authorizations are unaffected. A holder never gives back the last admin end before handing over: an Auth with
  no admin end serves its bound ends but can make no session, revoke by principal or be stopped.
- **Ending.** Auth may live for the system's lifetime. It ends by the `Stop` notice through an admin end. It then takes
  no new call: each is answered `refused(ending)`, except a repeat (its recorded answer) and the settlement operations
  and `resolve` (served, so callers and the operator can still settle). It answers what it already read.
- **Unsettled calls at the end.** Before giving its ends back, Auth settles what the store's evidence can settle: each
  unsettled call is looked up by its `call_id`, as `reconcile` does (§5), and the store's answer is recorded as its
  resolution (basis `reconciled`). A call the store answers `unknown`, or that it cannot be asked about within the
  `end_retry_ms` rounds, is **handed to the operator**; nothing closes it by guess. Such a call stays unsettled in Auth's
  committed state and in the effect ledger, never only in a log, and Auth does not end while one is left. [v0.1]
  Through the operator end (at any time, not only at the end) the operator lists them (`unsettled`) and takes a
  decision for each: `record_resolution` (the decision written through Auth), or `resolve {call_id}` after it wrote the
  decision in the ledger directly (Auth reads it and adopts it at once). [v0.1] A decision written in the ledger with
  no message is adopted at the next re-check (`operator_recheck_ms`). An Auth with no operator end is settled at the
  end only by those re-checks; with `operator_recheck_ms: null` as well, a handed call waits for Auth to run for
  another message. Callers' and resolvers' settlement calls stay served. Once none is left, Auth gives every end back
  and ends; a call reaching an end after that comes back to its sender unread (`returned`). Accepting `Stop`, ending and
  the outside clean-up are separate facts: references it issued stay valid until they expire; a creator that wants them
  gone revokes by principal first. `Stop` revokes nothing at the authorization server. No `stop`, `close` or `dispose`.
- **Lifetime and clean-up:** a binding, admin end or pending authorization leaves when its channel closes; a call's
  answer when its key is released; a pending authorization also when resolved, `authorization_denied` or
  `authorization_expired`; a grant in the store at expiry (the store's sweep) and at once when revoked; the record that
  lets `reconcile` answer for a `call_id` stays until its ledger row is pruned ([`tool.md`](tool.md) §8). Nothing in
  flight, pending or unsettled leaves by clean-up.

### 8.1 Late answers [v0.1]

As README §8c: a deadline ends a wait, not the call.
- **A caller's deadline.** An Auth answer that reaches a caller after it stopped waiting is a real outcome. A late
  `ok Credential` names a live reference: the caller keeps it for a later call or `revoke`s it; it is never silently
  dropped while live. A late `{authorize, pending}` names a pending consent, which leaves with the caller's end. A late
  `uncertain {call_id}` is kept and settled (§5).
- **The store's answers.** Store and authorization-server calls are synchronous inside one state of Part II. An answer
  the store gives after Auth answered (a grant written after a lost connection) is found by `reconcile` under its
  `call_id` and ended, since nobody holds it; a refresh whose outcome stays unknown goes to the operator.
- **A Wait's `woke`** is a wake, never a decision: a late one, for a wait no longer needed, changes nothing.
- **Against what was recorded.** Each call is decided, and each store result interpreted, against what was recorded
  when the call was read and reserved: the binding of the end it came through (principal, grants), and the ledger
  identity (principal, resource, scope; for a whole-principal revoke, `upto`). Never against a binding or a policy
  active later, and never as another end's (README §8c). The end's binding stays while the call waits, since the end
  cannot be closed before (`needs`).

## 9. Limits

- **Bounds:** at most 32 calls wait; at most 64 bound ends made through one end, 8 admin ends, one pending authorization
  per end, resource and scope.
- **No lists,** so nothing is cut (`unsettled` is paged, README §7).
- **What may differ by store:** files or OpenBao; which resources have secrets or OAuth clients and which scopes each
  can enforce; whether revocation reaches the outside grant.
- **Trust boundaries.** Bindings, grants and the policy check are Auth's own state and code. Whether a reference is
  resolved only for its resource and domain is kept by the **using service's** Worker code, which reads the store
  directly; every Worker configured with a domain's store is trusted with every secret in it. A scope limit is enforced
  by the outside resource only where the secret itself is scoped.

## 10. Example

An executor that holds a bound Auth end and an MCP end:

```python
if s.due and s.access is Access.NONE:                             # in a state function
    self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp", "scope": "use"}, "credential")
    s.access = Access.ASKED
...
def answered(self, ctx, key, call, out):                          # handler: state only
    if call.purpose == "credential":
        s.cred = out["ok"].get("cred") if "ok" in out else None   # {authorize, pending}: no cred; report it
    elif out == {"refused": "bad_credential"}:
        s.cred, s.access = None, Access.NONE                       # §5.1 steps 1-2; the job is resent once
```

No Registry, Provider or Agent is involved: an end and Auth's contract are enough (`examples/compositions/word_count.py`).

---

# Part II: reference implementation (`packages/auth/src/entelia_auth/`)

`Auth` (`__init__.py`) is built from the [`tool.md`](tool.md) library (Part II §II.2); `AuthStore` (`store.py`) stands
over the credential store the Worker binds for the trust domain (`std/src/entelia_std/credentials.py`). Every state
below is Auth's own **[change 7]**.

**Library functions it uses** (`tool.md` §II.2): the envelope handlers H1–H11, H14–H16 (Auth's checks in `asked`,
`refusal`); `keep_what_came`, `repeated`, `settle`, `upkeep` (K), `next_call` (narrowed by `Auth.next_call`),
`serve_call`, `lost_intents`, `recover`; the ledger path; `orphans`, `adopt_due`, `adopt_found`, `adopt`; `act_local`
with `effects.serve`, `make_resolver`, `list_unsettled`, `beyond` (a resolver over every call for the operator end,
`tool.md` change 6); `described`, `revision`, `bounds.fit`; `timing.wait_plan`.

## 1. What it provides

Part I. **Required outside Entelia:** per trust domain, as the Worker's configuration binds them: the credential store,
the policy (`std/src/entelia_std/authz.py`), for OAuth resources the authorization server (through the store and
`std/src/entelia_std/oauth.py`), and the effect ledger. **Required executors**: none. After `Stop` it spawns `std.wait` ([`timing.md`](timing.md)) for its
two timed duties [change 3].

## 2. Message inventory

| # | Message | Through | Keyed | Answer forms |
|---|---|---|---|---|
| M1 | `call session`, `grantAdmin`, `revoke {principal}` | admin end | yes | `ok`, `refused`; `revoke` also `uncertain {call_id}` |
| M1b | [change 4, 8] `call resolve`, settlement, `describe` | operator end | yes | `ok`, `refused`; never `uncertain` |
| M2 | `call derive`, `acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke {cred}` | bound end | yes | `ok`, `refused`; the outside ones also `uncertain {call_id}` (§4.1) |
| M3 | `call describe` | any end | yes | `ok` |
| M4 | `call` settlement (`check_effect`, `record_resolution`, `reconcile`, `unsettled`, `resolver`) | bound, admin, resolver, operator end | yes | as [`tool.md`](tool.md) §4.2 |
| M5 | `call` of an operation the end does not carry, malformed, after `Stop` (new), too large, unknown op, released key, repeat | any | yes | `refused(not_permitted \| unbound \| bad_request \| ending \| …)`, or the recorded answer |
| M6 | `Stop` | admin end; any other end | no | none |
| M7 | `release {below}` | calling end | no | none |
| M8 | `woke {id}` [change 3] | the parent end of a Wait Auth spawned | no (notice) | none |
| M9 | `reply` not to one of Auth's calls; `withdraw` and other notices; bytes | any | — | none (counted) |
| S1 | `reply {key, req, out}` | the calling end | — | — |
| S2 | a new end lent with the `ok` of `session`, `derive`, `grantAdmin`; a resolver end | the calling end | — | — |
| S3 | [change 3] spawn of a `std.wait {until_ms, id}`; its end given back to cancel it (by `ADOPT`, `SETTLE`, `END_OPERATOR`; all by `ENDING`) | — | — | M8 |
| S4 | `close` of a given-back channel; in `ENDING`, every end given back over itself | — | — | — |

## 3. Handlers

The library's handlers come first (`tool.md` §II.2.1: envelope, repeat, release, deferral when full). Each row only changes state;
replies are queued in `answers` or come with the state function's commit.

| # | Message | Checks | State change | Code function | Mark |
|---|---|---|---|---|---|
| A1 | M1 `session` | admin end; not `stopping`; `principal` text | `work += job` | `asked` → `refusal`, `well_formed` | [now] |
| A2 | M2 `derive` | bound end; not `stopping`; `grants` form | `work += job` | `asked` → `refusal`, `well_formed`, `grants_form` | [now] |
| A3 | M1 `grantAdmin` | admin end; not `stopping` | `work += job` | `asked` → `refusal` | [now] |
| A4 | M2 outside operations | bound end; not `stopping`; field types | `work += job` | `asked` → `refusal`, `well_formed` | [now] |
| A5 | M1 `revoke {principal}` | admin end; not `stopping`; field types | `work += job` | `asked` → `refusal`, `well_formed` | [now] |
| A6 | M3 `describe` | not `stopping` | `work += job` | `asked` | [now] |
| A7 | M4 settlement | the library's resolver check (`beyond`); through the operator end, any unsettled call of Auth | `work += job` | `asked` → `ToolService.asked` | [now]; operator end [change 8] |
| A8 | M5 an operation the end does not carry, or malformed fields | end kind, then fields | `answers += refused(not_permitted \| unbound \| bad_request)`; nothing in `work` | `asked` → `refusal` | [now] |
| A9 | M5 after `Stop`: a repeat of a kept call, a settlement call, or `resolve` | as A7 / A16 | `work += job` (a repeat answered from `record`) | `asked` | [now]; `resolve` [change 4] |
| A9b | M5 any other call after `Stop` | well-formed | `answers += refused(ending)`; consumed, never left unread | `asked` | [now] |
| A10 | M6 `Stop` through an admin end, not `stopping` | — | `stopping = true` | `on_stop` | [now] |
| A11 | M6 `Stop` otherwise | — | `strays += 1` | `on_stop` | [now] |
| A12 | M7 `release` | shared | as tool.md | `Recorded.on_release` | [now] |
| A13 | M8 `woke {id}` | the library's H16 | the matching `WaitRec` dropped; nothing marked done (`ADOPT`, `SETTLE`, `END_OPERATOR` compare their due times with the clock); no match: `strays += 1` | `ToolService.woke` | [change 3] |
| A14 | M9 | — | `strays += 1` | `Service.on_reply`, `Service.on_other` | [now] |
| A16 | M1b `resolve {call_id}` | the operator end, else `refused(not_permitted)`; `call_id` text; at any time, before or after `Stop` | `work += job` (`unknown_call` and `unresolved` are decided when served) | `asked` → `refusal` | [change 4, 8] |
| A17 | M1b any operation but settlement, `resolve` and `describe`, through the operator end | — | `answers += refused(not_permitted)` | `asked` → `refusal` | [change 8] |

## 4. Private state

`AuthState` (`__init__.py`) is the library's `ToolState` (`tool.md` §II.2.7, with its `waits`) plus the fields below.
**Format 6 → 7** [change 6]: `end_retry_ms` (for `end_wait_s`), `operator_recheck_ms`, its own `step`; `EndCheck` loses
`next` and gains `wait_ms`, `recheck_ms`, `rechecks`; with the library's own change to `ToolState`. **The operator end**
[change 8] is held in the library's `resolvers` as `Resolver {of: null, by: null, calls: null, rights: [check,
settle]}`, made from `init.operator` at creation; it is never given back by upkeep.

| Field | Type, initial | Fact | Changed by | Invariant | Mark |
|---|---|---|---|---|---|
| `domain` | `str`, `""` | trust domain; `""` is the Worker's own | creator | constant | [now] |
| `credential_ttl_s` | `int`, 3600 | reference lifetime | creator | constant, ≥ 1 | [now] |
| `effect` | `idempotent \| nonrepeatable` | the class, from the store's stated behaviour (Part I §6) | creator | constant; `idempotent` only with `capabilities().dedup_all` (else `reachable` refuses) | [now] |
| `admins` | `[Endpoint]` | admin ends | creator; `SERVE` adds at `grantAdmin`; `closed` removes | ≤ 8; each live | [now] |
| `bound` | `[Bound {end, principal, grants, made}]` | bound ends | `SERVE` adds at `session`/`derive`; `closed` removes | one per end; a derived entry's grants ⊆ its parent's; `made ≤ 64` | [now] |
| `pending` | `[PendingAuth {id, end, principal, resource, scope, url}]` | a consent asked and not resolved: the authorization flow's record | `ISSUE` and `REFRESH` add with an `ok {authorize, pending}`; `ISSUE` removes at `resolveAuthorization` (`ok`, `authorization_denied`, `authorization_expired`, `scope_mismatch`) and when an acquire succeeds; `closed` removes | `end` in `bound`; one per `(end, resource, scope)` | [now] |
| `step` | `SERVE \| RECOVER \| ADOPT \| ISSUE \| REFRESH \| REVOKE \| SETTLE \| END_CHECK \| END_OPERATOR \| ENDING \| ENDED` | the control state, Auth's own | `ctx.enter` | `END_*`, `ENDING`, `ENDED` only with `stopping` | [change 1, 2, 7]: was the library's field, `…, END_CHECK, END_LOOKUP, END_OPERATOR, …` |
| `stopping` | `bool`, false | `Stop` came through an admin end | A10 | false → true only | [now] |
| `end_retry_ms` | `int \| null`, 30000 | the wait after an unavailable round at the end (doubling) | creator | constant; > 0 when set | [change 3]: was `end_wait_s` |
| `end_lookups` | `int`, 5 | the most rounds at the end | creator | constant, ≥ 1 | [now] |
| `operator_recheck_ms` | `int \| null`, 60000 | the first recheck wait (doubling, at most 1 h) | creator | constant; > 0 when set | [change 4] |
| `ending_check` | `EndCheck \| null` | the unsettled calls at the end | `END_CHECK` sets; `SETTLE`, `END_OPERATOR` change | below | [now]; fields [change 3, 4] |

`EndCheck {todo: [call_id], tries: int, operator: [call_id], wait_ms: int | null, recheck_ms: int | null, rechecks:
int}`: `wait_ms` is the due time of the next round, `recheck_ms` of the next ledger re-check (Worker clock, ms since
the epoch). `SETTLE` keeps the Wait for `wait_ms` (named `round`) and `END_OPERATOR` the one for `recheck_ms` (named
`recheck`), each with `timing.wait_plan` (`tool.md` §II.2.7, "Waits of several duties").
Invariants: `todo`, `operator` ⊆ the `call_id`s of `UNCERTAIN` entries of `record` when `END_CHECK` ran, disjoint;
`tries ≤ end_lookups`; `wait_ms` only with `todo` non-empty; `recheck_ms` only with `operator` non-empty; `operator`
leaves only entry by entry, as each is settled; ≤ 64 per end, so within the state bound.

**No secret in any field.** `record` keeps `Credential` answers until released: references, which H_cred allows. The
ledger keeps only digests of results (`retain_results = False`).

## 5. State functions

| State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery (Worker lost) | Code function | Mark |
|---|---|---|---|---|---|---|---|---|
| `SERVE` | serve the local calls (`session`, `derive`, `grantAdmin`, `describe`), repeats, and the ledger-only settlement calls (`record_resolution`, `unsettled`, `resolver`, and `resolve` through the operator end); route every other call to its state | default | none but the ledger (settlement, `resolve`: `row`, no write) and the store's configuration (`describe`: `capabilities`, `resources`, `scopes`, no write) | `keep_what_came`; one per call: the new end, its record and the `ok` together; a `resolve`: the adopted record (and its leaving `ending_check.operator`) with the answer | `RECOVER` (guard a); what `Auth.select` names (`ISSUE`, `REFRESH`, `REVOKE`, `SETTLE` by the oldest call it does not serve; `ADOPT`; with `stopping` and nothing left, the first ending state); else rest, no hint | before a call's commit: done again (a new end is made only in the commit that records it); after: answered | `Auth.serving` → `upkeep`, `keep_what_came`, `Auth.next_call`, `serve_call`, `act_local`, `local`, `describe`, `Auth.resolve` | [now]; routing [change 1]; own state [change 7]; `resolve` [change 4] |
| `RECOVER` | answer `uncertain` once for each intent a lost activation left | an `INTENT` at `SERVE`'s start | the ledger | one per intent, with its reply; the last holds `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Auth.recovering` → `lost_intents`, `recover` | [change 7] |
| `ADOPT` | adopt the operator's ledger resolutions for orphans; keep the adoption Wait | `Auth.select`: `adopt_due`, or `wait_plan` for the adoption due asks for a change | the ledger (read); a Wait spawned or given back | one, with `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Auth.adopting` → `orphans`, `adopt_due`, `adopt_found`, `timing.wait_plan` | [change 7] |
| `ISSUE` | make references: `acquireCredential` (policy and grant check; reuse a still-waiting `pending`; else `store.issue`, or start the flow) and `resolveAuthorization` (read the flow; on completion `store.issue` without consent) | an `acquireCredential` or `resolveAuthorization` is the oldest call `SERVE` routes | store `flow`, `issue`; policy `allow`; the ledger | per call, by class (tool.md): `idempotent`: the reservation, the store write under `call_id`, then one commit with the result, the `pending` change and the reply; `nonrepeatable`: the intent committed first | `SERVE` | before the reservation: served again; after it, by the ledger: served again (the store returns the same grant for the `call_id`) or `uncertain {call_id}`; after `issue` answered `{authorize}`: served again, the same `pending` while the store keeps it | `issuing` → `serve_call` → `invoke` → `acquire`, `consent`, `resolve_authorization` | [change 1]; steps [now] |
| `REFRESH` | renew a reference for the same `(u, r, σ)`, re-checked now | a `refreshCredential` is the oldest routed call | store `held`, `refresh` (for OAuth, the token refresh at the authorization server, kept `started` before it); policy; the ledger | as `ISSUE` | `SERVE` | as `ISSUE`; lost after the outside request was sent: the store raises `Unknown`, nothing is sent again: `uncertain {call_id}`, `reconcile` answers `unknown` | `refreshing` → `serve_call` → `invoke` → `refresh`, `consent` | [change 1]; steps [now] |
| `REVOKE` | end references: one of the end's principal, or every one of a principal up to `upto` | a `revoke` is the oldest routed call | store `revoke` or `revoke_principal`; the ledger | as `ISSUE` | `SERVE` | after the reservation: served again, acting only on what the first execution recorded under `call_id` (`upto`, token ids); a store failure part way: `uncertain`, finished by `lookup` | `revoking` → `serve_call` → `invoke` → `revoke` (new method, from `invoke`'s branches) | [change 1] |
| `SETTLE` | settle unsettled calls by the store's evidence: callers' `reconcile`; after `Stop`, the calls of `ending_check.todo` | a `reconcile` is the oldest routed call; or `stopping`, `todo` non-empty and `wait_ms` null or past (see below) | store `lookup` (which fences a `none` and ends the grant of a `done` issue or refresh); the ledger `row`, `resolve` | per caller call: the ledger write before one commit with the state change and the reply (tool.md); per ending round: one commit with the settled entries, `todo`, `operator`, `tries`, the next `wait_ms` and its `round` Wait (spawned, or given back once `todo` is empty) | `SERVE` | after `lookup`, before the ledger write: `lookup` answers the same and changes nothing more; after the ledger write, before the commit: settled from the ledger, `lookup` not called; after the commit: the round is done, `wait_ms` set | `settling` (replaces `end_lookup`), `timing.wait_plan`; caller calls via `serve_call` → `act_local` → the library's settlement with Auth's `reconcile` hook | [change 2, 3] |
| `END_CHECK` | list the unsettled calls the end must settle | `stopping`; `ending_check` null; nothing `SERVE` serves | the ledger (read) | one: `ending_check = {todo: every UNCERTAIN call_id not resolved in the ledger}` with `ctx.enter(SERVE)` | `SERVE` | before the commit: the same `todo` from the same `record` | `end_check` | [now] |
| `END_OPERATOR` | re-check the ledger for the operator's decisions on the calls handed over; keep the re-check Wait | `stopping`; `todo` empty; `operator` non-empty and (`recheck_ms` null or past), or `wait_plan` for `recheck_ms` asks for a change | the ledger `row`; a Wait spawned or given back | one: adopted entries leave `operator` (their `record` entry settled), the next `recheck_ms` (null once `operator` is empty), the `recheck` Wait | `SERVE` | before the commit: the ledger is read again at the next activation; after: as committed | `end_operator`, `timing.wait_plan` | [now]; recheck [change 4] |
| `ENDING` | give every end back | `stopping`; `todo`, `operator` empty; nothing to serve | none | one: every tracked Wait given back (`timing.md` rule B7), every end given back (the operator end included), `ctx.enter(ENDED)` | `ENDED` | before the commit: `ENDING` again, or `SERVE` if something was read | `ending` | [now]; Waits [change 3] |
| `ENDED` | terminate | every end given back | none | `ctx.terminate()` in the first commit of an activation with no end in view | — | repeated | `ended` | [now] |

**Routing (`SERVE`).** Auth's `next_call` returns the oldest call `SERVE` serves itself; `Auth.select` (a pure lookup,
replacing `after_serving`) returns the state of the oldest call it leaves (`acquireCredential`, `resolveAuthorization`
→ `ISSUE`; `refreshCredential` → `REFRESH`; `revoke` → `REVOKE`; `reconcile` → `SETTLE`), so no kind
waits behind another for ever; then `ADOPT` under its entry condition. Each routed state serves every waiting call of its kind, oldest first, one commit per call,
then enters `SERVE`. A call that reaches no store or ledger is never routed. `reconcile` goes to
`SETTLE` because Auth's `reconcile` hook writes its store; `check_effect` asks no hook ([`tool.md`](tool.md) §5) and is
served in `SERVE`. With `stopping` and nothing left, `Auth.select` chooses: `ending_check` null → `END_CHECK`; `todo` non-empty and `wait_ms` null or past → `SETTLE`; `operator` non-empty and `recheck_ms` null
or past, or its Wait to plan → `END_OPERATOR`; `todo` or `operator` non-empty otherwise → `None` (rest with no hint);
else `ENDING`. Every ending state first checks guard (0): a call `SERVE` serves, or an owed answer →
enter `SERVE`.

**Proposed states not kept.** `SELECT` is `SERVE`'s routing guard: `SERVE` has its own work (local calls), and a
selector-only state would cost an activation per call. `RESOLVE` (`resolveAuthorization`) is served in `ISSUE`: it ends
in the same store write (`issue` under `call_id`) with the same recovery, so a state of its own would repeat `ISSUE`.
`AUTHORIZATION_REQUIRED` is a stage of a `pending` record, not a control state: many consents wait at once, Auth serves
other calls meanwhile, and the wait ends with the caller's next call, not with a message to Auth. `ANSWER` is not
needed: every reply is in its call's commit, and replies decided by handlers are sent by K.

**`SETTLE`, the end's rounds.** At most 16 `call_id`s of `todo` per round, in order. Per `call_id`: the ledger already
resolved (a caller or the operator decided) → adopt it, drop it from `todo`; else `lookup` → `done`/`none`: the ledger's
resolution (`happened`/`not_happened`, basis `reconciled`), the entry settled, dropped from `todo`; `unknown` → moved to
`operator`; `StoreUnavailable` → kept in `todo`, never read as `none`. If every lookup of the round found the store
unavailable, `tries += 1`; at `tries = end_lookups` every `call_id` left moves to `operator`; else the next round is due at
`wait_ms = now + end_retry_ms · 2^(tries−1)` (defaults: 5 rounds, waits 30, 60, 120, 240 s), committed with the round,
and the same commit spawns the `round` Wait for it; Auth rests with no hint, and the `woke` (or any other message) runs
`SETTLE` again once `now ≥ wait_ms`. `end_retry_ms: null`: one round only. A round that reached the store runs the next
at once. Callers' calls are served meanwhile. `wait_ms` is never cleared early: the next round needs it.

**`resolve` (in `SERVE`, at any time)** [change 4, 8] (`Auth.resolve`): through the operator end only. A `call_id`
that is not an unsettled call of Auth → `refused(unknown_call)`. Its ledger row resolved → `adopt` (the `record` entry
settled, the `call_id` out of every resolver and of `ending_check.operator`), `ok {call_id, disposition}`; a call
already adopted answers the same. No resolution yet → `refused(unresolved)`, nothing changed. One commit per call, as
every `SERVE` call.

**`END_OPERATOR`.** Each activation reads the ledger row of every `call_id` in `operator`; a resolved one is adopted
(the `record` entry settled) and leaves `operator`. While `operator` is not empty and `operator_recheck_ms` is set, it
sets the next re-check, `recheck_ms = now + min(operator_recheck_ms · 2^rechecks, 3600 s)`, when none is set or the
set one is past, and `rechecks += 1`, and keeps the `recheck` Wait for it in the same commit. Once `operator` is empty,
`recheck_ms` is cleared and the Wait given back in its last commit. A Worker log line may name the waiting calls, never
in place of the committed list.

### 5.1 Store and policy operations the states call

**Credential store** (`AuthStore`, `store.py`) [now]:
- `issue(call_id, resource, principal, scope, ttl_s, consent=True) → Credential`: `KeyError` (unknown resource),
  `ScopeUnsupported`, `ScopeMismatch`, `oauth.AuthorizationRequired(url)`, `StoreUnavailable`. Kept under `call_id`
  (`issuing` → `done`) with a new generation; a repeat returns the same; a fenced `call_id` raises `Fenced`. A grant
  written and not returned is unguessable (96 random bits), bound to one resource, principal, scope and issuer, and
  expiring.
- `refresh(call_id, ι, principal, ttl_s) → Credential`: the same `(u, r, σ)`; an OAuth token refresh is kept `started`
  before it; a repeat after it with no written result raises `Unknown` and sends nothing.
- `revoke(call_id, ι, principal, outside)`, `revoke_principal(call_id, principal, resource?, outside) → {revoked,
  outside}`: the first execution records the references (and `upto`) under `call_id`; a repeat acts only on those;
  `OutsideUnsupported`; a failure part way raises `Unknown`.
- `lookup(call_id) → done | none | unknown`: `none` fences `call_id` in the same write; `done` of an issue or refresh ends
  the grant written under it; a revoke begun is finished (only what it recorded). Repeated: the same, nothing more.
  This is `reconcile`'s evidence (`Auth.reconcile`), with `StoreUnavailable` answered `unknown` to a caller.
- `flow(id) → waiting | expired | gone`, `flow_of(url)`; `held(ι, principal)`; `scopes(resource)`, `resources()`;
  `capabilities() → {dedup_all, revokes_outside, refresh_reuse_tolerated}`; `sweep(principal)` (run after each issue).

README §3 terms: `KeyError`, `ScopeUnsupported`, `ScopeMismatch`, `OutsideUnsupported` are `Rejected`;
`StoreUnavailable` before a write and `OAuthError` are `NotSent`; `Unknown` and `Fenced` are `Unknown`, answered
`uncertain`. **Policy:** `authz.allow`, denies by default; `credential:<resource>` grants every scope of it (`allowed`).
**OAuth:** discovery, PKCE, token refresh; the code exchange at the gateway's callback, outside committed state
(`docs/spec/proposals/mcp-oauth.md` §3). No backend decides a binding, a widening, the control state, or when Entelia
commits.

## 6. Ends

- **Obtained:** admin ends and the operator end at creation [change 8]; the parent end of each Wait `ADOPT`, `SETTLE` or
  `END_OPERATOR` spawns [change 3]; ends of Auth's own channels to callers
  through `session`, `derive`, `grantAdmin` (`ctx.duplicate` of the asking end, in `local`).
- **Passed:** the far end of each new end, lent with its `ok` in the same commit as its record (`local`); resolver ends
  (tool.md). Nothing else, and never a Wait's end.
- **Given back:** by holders (their channels closed by K, `closed` drops `bound`, `pending`, `admins`, the operator
  end's `Resolver`); a Wait no due needs, by the state that owns its duty; in `ENDING` every end Auth holds, tracked
  Waits' ends included (a cancel).
- **Narrowed:** only by `derive` (`narrowed`): asked ∩ own, never wider.

## 7. Lifecycle, timed behaviour, late answers

- **Lifecycle:** Part I §8. Control states after `Stop`: `SERVE` (what was read) → `END_CHECK` → `SETTLE` (rounds) →
  `END_OPERATOR` (if any call was handed over) → `ENDING` → `ENDED`.
- **Timed behaviour** [change 3, 4] (Pattern B, `timing.md` §III.2). B, not A, because Auth must still read the
  operator's `resolve` and settlement calls while it waits. Three duties, each kept by its own state: adoption
  (`ADOPT`, `adopt_ms`, as `tool.md` §II.10), and after `Stop` `wait_ms` (`SETTLE`, after an unavailable round) and
  `recheck_ms` (`END_OPERATOR`, cleared once `operator` is empty). All count against `max_waits`; `ENDING` gives back
  any left. No state rests with a retry hint.
- **Late answers:** Part I §8.1. In the code: a stale `woke` is consumed by the library's `woke` with no effect; a
  store's late write is found by `lookup`; a call is decided against the binding of its end, which stays while the call
  is in `work` or unsettled (`Recorded.needs`, `ToolService.needs`), and its ledger identity (`effects.identity`) [now].
- **Traces.** *Normal:* Session Provider → `session {principal: "alice"}`: `ok {ep: e1}`; U → `derive {}` through `e1`:
  `ok {ep: e2}`; Agent → `acquireCredential {resource: "github", scope: "repo:read"}` through `e2`: `SERVE` routes it,
  `ISSUE` answers `ok {cred, resource, scope, expires_at}`. *Consent:* `acquireCredential {resource: "notion", scope:
  "read"}`: `ISSUE` adds `pending p1`, `ok {authorize, pending: "p1"}`; the user consents; `resolveAuthorization {pending:
  "p1"}`: `ISSUE` reads the flow `gone`, issues, drops `p1`. *Stopped, store down:* `END_CHECK` commits `todo = [c1,
  c2]`; `SETTLE` round 1 finds the store unavailable: `tries = 1`, `wait_ms = now + 30 s`, and spawns its `round` Wait; `woke`;
  rounds 2–4 likewise (60, 120, 240 s); round 5: both to `operator`; `END_OPERATOR` sets `recheck_ms = now + 60 s` and
  spawns the `recheck` Wait; the operator writes `c1`'s decision in the ledger and sends `resolve {call_id: c1}` through
  its operator end: `SERVE` answers `ok {call_id: c1, disposition: happened}`; nobody tells about `c2`; its decision
  written directly is adopted at the re-check after it; `recheck_ms` cleared, the Wait given back by `END_OPERATOR`;
  `ENDING`; `ENDED`. *Operator before `Stop`:* a caller's `revoke` is `uncertain {c3}` and the caller gives its end
  back; the operator sends `unsettled` through its operator end, finds `c3`, `reconcile {call_id: c3}` → `SETTLE`
  answers from the store.

## 8. Replaceability

An independent Auth must honour Part I only: the operations and refusals of §4–5, the `uncertain` list of §4.1 and
`describe.effects` matching it, the reference meaning of §1 (exactly `(u, r, σ)`, one domain, no secret anywhere), scope
real or refused (§6), the refresh and whole-principal revoke fences, at most one pending authorization per end,
resource and scope, `Stop` with `refused(ending)` and settlement served until the give-back, no unsettled call closed by
guess, and late answers as §8.1. It may keep its bindings in another layout, issue from an external broker, use another
store, choose other policy defaults (README §8a) and be built with other states.

**Conformance tests (from Part I alone):** each refusal by name; a plain duplicate carries nothing; two domains never
share a reference; a reference never yields another principal's or another scope's token; refresh returns the same
`(u, r, σ)` and, replayed after an outside refresh with no written result, is `uncertain` with nothing sent again;
`resolveAuthorization` with a wider or narrower grant is `scope_mismatch`; a replayed whole-principal revoke never ends a
later reference; `describe.scopes` lists nothing outside the end's grants; every operation outside
`describe.effects.effect_free` is answered `uncertain` when the store's outcome is unknown, and none inside it ever is;
`Stop` ends Auth with every end given back; a new caller written from Part I acquires, consents, refreshes on expiry and
handles `uncertain`; a second Auth passes the same caller tests (`tests/test_compositions.py`, `word_count.py`).

**Implementation tests** are in `tests/test_auth.py`, one or more per row of §3 and §5 (`test_a1_to_a8_…`,
`test_a10_a9_a9b_…`, `test_the_end_check_…`, `test_an_acquire_after_a_worker_lost_at_each_commit_…`, …) and the
regression tests of §9.

## 9. Changes from d0172a4

1. **Outside operations each in their own state.** `SERVE` keeps local calls, repeats and ledger-only settlement;
   `ISSUE` (`acquireCredential`, `resolveAuthorization`), `REFRESH`, `REVOKE` serve theirs. Code: `Auth.next_call`
   (new override: leaves routed calls), `Auth.select` (replaces `after_serving`; routes by the oldest routed call), new `@state` functions
   `issuing`, `refreshing`, `revoking` (each `serve_call` per call of its kind, then `ctx.enter(SERVE)`), `invoke`'s
   revoke branches moved to a new `revoke` method; `left_to_serve` uses `next_call`. Regression test: a `revoke`, an
   `acquireCredential` and a `refreshCredential` read in one activation are served in `REVOKE`, `ISSUE`, `REFRESH`, each
   with one commit per call; the Worker lost before and after each commit gives one answer each
   (`test_each_outside_operation_is_served_in_its_own_state`).
2. **`SETTLE` replaces `END_LOOKUP` and takes callers' `reconcile` and `check_effect` out of `SERVE`.** Code: `end_lookup`
   becomes `settling`; `next_call`, `Auth.select` route `reconcile`, `check_effect` to it; `END_LOOKUP` leaves
   `ENDING_STATES`. Regression tests: `test_reconcile_is_served_in_settle_and_fences_by_the_store` (from
   `test_reconcile_of_a_call_that_wrote_nothing_fences_it`, asserting the state); the end-check tests renamed to
   `SETTLE`.
3. **The end's back-off through a Wait (Pattern B).** Fields `end_retry_ms` (for `end_wait_s`), `EndCheck.wait_ms`
   (for `next`); `settling` sets `wait_ms` and plans its `round` Wait (`timing.wait_plan`) in its round's commit; the
   `dues` override and the `rest_timed` calls removed; `ending` gives back every tracked Wait; `describe` adds `timed`. Regression tests:
   `test_an_unavailable_store_is_tried_five_rounds_woken_by_waits_and_never_read_as_none` (Waits spawned for now + 30,
   60, 120, 240 s, no retry hint, the fifth round hands both calls over), the same with `end_retry_ms: null` (one
   round), and a stale `woke` after the round ran changes nothing.
4. **`resolve` at any time; `END_OPERATOR` woken by a re-check Wait.** Handler A16 (`OPERATOR_OPS` = the settlement
   operations, `resolve`, `describe`; `SERVED_ENDING` gains `resolve`); new `Auth.resolve`, served in `SERVE`;
   `end_operator` sets and clears the re-check and plans its `recheck` Wait (`EndCheck.recheck_ms`, `rechecks`, field
   `operator_recheck_ms`). Regression tests: `test_resolve_adopts_a_decision_written_in_the_ledger` (`ok
   {disposition}`; `refused(unresolved)` before the decision; `refused(unknown_call)` for a call that is not
   unsettled; served before and after `Stop`),
   `test_a_decision_written_in_the_ledger_with_no_message_is_adopted_at_the_recheck` (today never adopted with no
   message), `test_ending_gives_back_the_recheck_wait`.
5. **`describe.effects.effect_free` lists the operations that are never `uncertain`.** Code: `Auth.EFFECT_FREE =
   {"session", "derive", "grantAdmin", "resolve"}`. Regression test: `test_a6_describe_reveals_only_what_the_end_carries`
   extended: `effect_free` and `repeat_safe` match §4.1 for a bound and an admin end.
6. **Format 7.** `AuthState.format = 7`; `check` keeps `end_retry_ms`, `operator_recheck_ms` constant;
   `tests/state_versions.json` and the conformance layout updated (`test_state_formats.py`). No reader of format 6 is
   kept (unreleased).
7. **Its own states on the library** ([`tool.md`](tool.md) §II.12 items 1–3). New `Auth.serving` (`SERVE`),
   `Auth.recovering` (`RECOVER`), `Auth.adopting` (`ADOPT`), its own `step`. Regression: `test_auth_states_are_its_own`;
   the Worker lost before and after each commit of each state gives one answer per call.
8. **The operator end [v0.1].** Creation field `operator` (from `init.operator`, `admin.md`), held as a resolver over
   every call (`tool.md` change 6); `Auth.refusal` refuses through it everything but settlement, `resolve` and
   `describe` (A17); `Auth.for_the_operator` removed (the admin end no longer lists or settles other ends' calls after
   `Stop`; the operator end does, at any time); `Auth.describe` adds `operator`; `Auth.check` refuses a second
   operator end. Regression: `test_the_operator_end_settles_any_call_at_any_time_and_can_do_nothing_else` (before and
   after `Stop`; `session`, `revoke`, `grantAdmin`, `Stop` through it → `not_permitted` or no effect);
   `test_an_admin_end_cannot_resolve`.
9. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
   `Kept.target`, `Kept.req_digest` in `AuthState`'s `record`. Its calls name them where the library does
   (`Kept.named`), so an operator's recovery of a lost ledger rebuilds an open call's row as the call its `call_id`
   names. Format 8 → 9 (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the
   conformance layout). Tests: tool.md change 7's.
10. **`check_effect` observes only; `describe.sizes` [v0.1]** ([`tool.md`](tool.md) §II.12 changes 9, 10; owner's
   decisions C3, C8 of 28 December). `ROUTED` loses `check_effect`: `SERVE` serves it, and the library's `check` no
   longer calls Auth's `reconcile` hook (the store is looked up only by `reconcile` and the end's rounds). `describe`
   adds `sizes`. No state changes, so no format bump. Tests: tool.md changes 9 and 10.
