# Auth (`std.auth`): resource authority by reference

**Status: first design, revised 26 December after the owner's decisions (H1, A1, A8, C6, E3, F1), and 27 December
(C5, C6, C7, E1, and the classification of refresh and revoke).** Builds on the shared contract in
[`README.md`](README.md) and [`tool.md`](tool.md), and follows README §8 and §8a. **[now]** is the code at
`entelia-sel` `2534320` (its file:line references are in Part II §II.9); **[new]** is proposed. Formal: `spec/sel.md` "Auth Service and credential
mediation" (`b43a0f2`; SEL9, `lean/Entelia/SEL/Auth.lean`), read-only. Nothing here changes Formal or the Engine.

---

# Part I: public contract

## 1. Purpose

Auth is a **resource-authority executor.** It gives a caller a **credential reference** for one outside resource and
one scope, as one principal, under the deployment's policy. It never gives the secret.

**It does:**
- make ends bound to a principal: `session` through an admin end, `derive` through a bound end;
- answer `acquireCredential {resource, scope}` with a reference, or with the URL where the principal must first consent
  (OAuth); complete that consent with `resolveAuthorization`; renew with `refreshCredential`; end a reference with
  `revoke`; hand an admin end over with `grantAdmin`;
- check `Allow(principal, access(resource, scope))` under its trust domain's policy before each reference.

**It does not:**
- authenticate users. Who the principal is was decided by whoever holds the admin end (today the Session Provider,
  after it verified the user's assertion). A bound end stands for Formal's "the requester was authenticated as `u`";
- make the outside call. The service that uses the resource (MCP, a Model driver, a custom Tool) resolves the
  reference to the secret **inside its own Worker**, at the moment of the call;
- stand in front of ordinary calls. A service that needs no outside credential is called directly; nothing is forced
  through Auth;
- show a consent URL to anyone. That is the caller's work, for example through Interaction (`kind: authorize`);
- keep or pass secrets. No real secret is ever in Auth's state, a commit, the journal, a message, the effect ledger
  or a log, **however short-lived** (a one-minute token, a refresh token, a code are secrets too): only opaque
  references (Formal H_cred, decision C5 of 27 December) [now].

**A reference** stands for exactly `(principal, resource, scope)` (Formal `CredentialFor(ι, u, r, σ)`) and one trust
domain. It is a bearer name: whoever holds it can have the using service use the secret, never learn it.

## 2. Endpoint

| End | How it is obtained | Passed on | Given back |
|---|---|---|---|
| **admin end** | given at creation (`admins`), or [new] the `ok` of `grantAdmin` | to a successor, after `grantAdmin` (§8) | by its holder; Auth then closes the channel and the end is no longer an admin end |
| **bound end** | the `ok` of `session` or `derive`, lent with the answer | carries the same principal and grants to whoever receives it; to give less, `derive` first and pass the narrower end | by its holder; the binding and the end's pending authorizations go with the channel |
| **plain end** | a duplicate made by a holder (a Registry `lookup` included) | — | — |
| **resolver end** | the `ok` of `resolver` ([`tool.md`](tool.md) §2) | as there | goes back by itself once its calls are settled |

No end is passed in any other answer.

## 3. Authority

Authority comes from the end (README §1):

| End | What it may do | A duplicate made by its holder carries |
|---|---|---|
| **admin end** | `session(principal)`; `revoke` of any principal's references; `grantAdmin` [new]; `describe` [new]; the `Stop` notice [new] | **nothing**: admin ends are known by identity |
| **bound end** | one principal and its `grants`: `acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke` of its principal's references [new], `derive`, `describe` [new] | **nothing**: the binding is to the end |
| **plain end** | `describe` [new] only; every other operation is `refused(unbound)` | nothing |

- **`grants`** [new; today `resources: [str] | null`]: `null` (whatever policy allows), or a list of
  `{resource: str, scopes: [str] | null}`; `scopes: null` is any scope the policy allows for that resource.
- **Narrower ends are made only by Auth:** `derive {grants?}` gives a new end of the same principal with the
  intersection of the asked grants and the caller's. Never wider, never another principal, never an admin end.
- **The trust domain is fixed at creation** (`domain`). A reference issued in one domain resolves in no other,
  whether or not they share a store [now].
- **Guarantees.** No secret leaves the store except into the using service's Worker, at the call. One principal's
  reference never yields another principal's token; a reference never yields more than its scope. An end's grants
  only shrink, and only Auth makes ends; a refresh never widens.

## 4. Operations

Request and answers as README §1–2. Every operation that hands out a reference answers
`Credential = {cred: "cred-<24 hex>", resource: str, scope: str, expires_at: int}` [new: today `{cred}` only].
`expires_at` is milliseconds since the epoch: from then on the reference resolves to nothing. It is information (for
people, and for a caller that schedules a refresh through an input of its own), not something a transition decides on.

| Operation | End | Request | `ok` result |
|---|---|---|---|
| `session` | admin | `{op: "session", principal: str}`, non-empty [new: today any `str`] | `{ep}`: a new end bound to `principal`, `grants: null` |
| `derive` | bound | `{op: "derive", grants?: [Grant]}`; absent: the caller's | `{ep}`: a new end of the caller's principal, grants = asked ∩ caller's |
| `acquireCredential` | bound | `{op: "acquireCredential", resource: str, scope?: str}`; `scope` absent: the resource's default scope in this domain (today the only one, `use`) | `Credential` for exactly `(principal, resource, scope)`, **or** `{authorize: <url>, pending: str}` [new: `pending`]: the principal must consent at `url` first |
| `resolveAuthorization` [new] | bound | `{op: "resolveAuthorization", pending: str}` | `Credential` for exactly the recorded `(principal, resource, scope)`, once the outside flow (consent and code exchange, at the gateway's callback, outside committed state) has completed for exactly that scope |
| `refreshCredential` [new] | bound | `{op: "refreshCredential", cred: str}` | `Credential`: a new reference for **the same** `(principal, resource, scope)` as `cred`, with a new `expires_at`; **or** `{authorize, pending}` when the outside grant needs consent again, for exactly that scope |
| `revoke` [new, decision C6] | bound | `{op: "revoke", cred: str, outside?: bool}`: one reference of its own principal | `{revoked: int, outside: int}` |
| `revoke` | admin | `{op: "revoke", principal: str, resource?: str, outside?: bool}`: every reference of that principal (for that resource) issued up to the call's generation (§6) | `{revoked: int, outside: int}` |
| `grantAdmin` [new, decision E1] | admin | `{op: "grantAdmin"}` | `{ep}`: a new admin end, transferred with the answer |
| `describe` [new] | any | `{op: "describe"}` | below |

`outside` defaults to `false`. `revoked` counts the references that now resolve to nothing, `outside` the outside
tokens revoked at the authorization server (`0` unless `outside: true`).

**`describe`** → `ok {bound: bool, principal: str | null, grants: [Grant] | null, admin: bool, credential_ttl_s: int,
scopes: [{resource: str, scopes: [str], default: str}], revokes_outside: bool, effects: Effects, ops: {<op>: {revision:
str}}}`.
- `scopes` [new] (decision C6 of 27 December): **scope discovery, within the end's authority.** For a bound end, the
  resources its grants cover and, for each, the scopes the store can enforce (§6) within those grants, and the default
  scope. An admin end or a plain end gets `[]`. It is what the store is configured with when asked, not a promise: the
  policy may still answer `not_allowed`, and `acquireCredential` decides.
- `revokes_outside`: whether `revoke {outside: true}` can be served by this store.
- `effects` as [`tool.md`](tool.md) §4.3: `class` (§6); `repeat_safe`: `acquireCredential`, `resolveAuthorization`,
  `revoke` through a bound end, and `refreshCredential` only where the store states its authorization server tolerates
  a reused refresh token; `supersedable: []` (every Auth call is settled by `reconcile`); `reconcile: true`;
  `fences: []` (the store's fence of a `call_id` is `reconcile`'s evidence).
- `ops` names what this end may call. It reveals only what the end itself carries.

**Settlement operations.** Because Auth's class is not `read`, it answers `check_effect`, `record_resolution`,
`resolver`, `reconcile` and `unsettled` for its own calls ([`tool.md`](tool.md) §4.2) [now;
`reconcile`, `unsettled` new].

**Formal's request kinds:** `acquireCredential`, `resolveAuthorization` and `refreshCredential` are offered with
Formal's result relations (an `ok` holds only for the same `(u, r, σ)`). `authenticate`, `authorize` and
`validateDelegation` are not offered: authentication is the Session Provider's and the User executor's. `revoke` is
operational: Formal claims no revocation, and none is claimed here beyond §6.

## 5. Results

**Refusals any operation can get:** `unknown_op`, `too_large`, `conflict`, `released`, `bad_request` [new, as a rule];
[new] `ending` (decision A2 of 28 December): Auth accepted `Stop` (§8) and takes no new call; nothing was done.
Repeats and settlement are never answered `ending` before the give-back.
Through an end that lacks the operation: `not_permitted` (an end of the wrong kind) or `unbound` (a plain duplicate),
as README §6 names them.

| Operation | Refusals |
|---|---|
| `session` | `not_permitted` [today `not_allowed`] |
| `derive` | `unbound` [today `not_allowed`]; `too_many_ends` [new]. An asked grant the caller does not have is left out; an empty result is allowed, and every `acquireCredential` through that end is then `not_allowed` |
| `acquireCredential` | `not_allowed` [new name, decision A8; today `denied`]: outside the end's grants, or the policy does not allow it. `unknown_resource`: no secret or OAuth configuration for it. `scope_unsupported` [new]: the resource cannot be given a secret limited to this scope. `authorization_unavailable`, `store_unavailable`: the authorization server or the store did not answer; nothing handed out |
| `resolveAuthorization` | `authorization_pending`: not completed yet, nothing changed; ask again later under a new key. `authorization_denied`: the principal or the authorization server refused. `authorization_expired`: the pending authorization is gone at the store. `scope_mismatch`: the grant obtained is not exactly the requested scope (narrower or wider); no reference is made. `unknown_pending`: not a pending authorization of this end. `not_allowed`: the policy no longer allows it. `store_unavailable` |
| `refreshCredential` | `unknown_credential`: `cred` was not issued in this domain to this end's principal, or the store no longer knows it. `revoked`. `not_allowed`: the end no longer carries the resource and scope, or the policy no longer allows it (re-checked now). `authorization_unavailable`, `store_unavailable` |
| `revoke` | `unknown_credential` (bound end: not its principal's, or unknown); `outside_unsupported` [new]: `outside: true` and the store or its authorization server cannot revoke a named token; nothing revoked; `store_unavailable` |
| `grantAdmin` | `not_permitted` (not an admin end); `too_many_ends`: 8 admin ends live |
| `describe` | the envelope refusals only |

**`uncertain {call_id}`:** only for the outside operations (`acquireCredential`, `resolveAuthorization`,
`refreshCredential`, `revoke`), after attempts whose outcome is unknown: a reference may have been made that nobody
holds, a refresh token may have rotated, or a revoke may have run. `session`, `derive`, `grantAdmin` and `describe` are
local and never `uncertain`.

**Why `refused` keeps its promise.** Every refusal is given before anything was written, or after a grant was written
that nobody will ever hold. Such a grant cannot be used by anyone, and expires.

**What the caller does:**

| Answer | What the caller does |
|---|---|
| `ok Credential` | keep `cred` in state; pass it with each call to the using service |
| `ok {authorize, pending}` | show `url` to the principal (Interaction `ask` of kind `authorize`), then `resolveAuthorization {pending}` under a new key; on `authorization_pending` ask again later. Give up after a bound of your own (the Agent: 2 rounds) |
| `refused(not_allowed \| unknown_resource \| scope_unsupported \| scope_mismatch \| unbound \| not_permitted \| bad_request)` | final for this end and request |
| `refused(store_unavailable \| authorization_unavailable)` | nothing was handed out. Retry later under a new key |
| `refused(ending)` | nothing was done; this Auth will take no new call. Use another Auth end, if any. An `uncertain` call of yours can still be settled through this Auth until it gives your end back (§8) |
| `uncertain {call_id}` | ask `reconcile {call_id}`: the store keeps every outside operation under the `call_id` that made it [new], so it answers `happened` (for an `acquireCredential` or `refreshCredential`: a grant exists; Auth revokes it, since nobody holds it; for a `revoke`: done, up to its recorded generation or token ids) or `not_happened` (nothing, and the store now refuses that `call_id`, so nothing can appear later); for a refresh whose outside step started and whose result was not written, `unknown`. A definite answer is recorded by Auth. Meanwhile the caller may ask again under a new key only for an operation in `describe.effects.repeat_safe`; never a whole-principal revoke, nor a refresh where reuse is not tolerated |

A later success never closes an earlier Auth call (README §5).

### 5.1 When a reference has expired or been revoked

The using service, not Auth, finds out. Its contract says which refusal means "the reference did not resolve, and
nothing was sent"; for MCP that is `refused(bad_credential)` [now].
The caller then:

1. **Drops** the reference from its state.
2. **Renews:** `refreshCredential {cred}` [new], or `acquireCredential` with the same resource and scope, under a
   **new** key (the old key answers the old reference from the record).
3. On `ok Credential`: **sends the call again under a new key**, with the new reference. The same key with another
   `cred` of the same principal and scope is the same call (MCP, `mcp.md` §7) and gets the recorded answer.
4. **Only if the using service answered `refused`.** On `uncertain` the call may have run: it is settled first
   (README §5), never simply sent again.
5. **At most once per call.** A second `bad_credential` for the same call is passed up as a refusal [now, in the Agent].

A using service's `refused(unauthorized)` (the outside server rejected a valid reference's token) means the call was
not done; the caller drops the reference but does not retry this call [now].

## 6. Effects

**Scope is real or refused.** A reference for scope `σ` resolves only to a secret that carries no more than `σ` at the
resource: a token granted for exactly `σ`, or a scoped key. Where the resource has one secret for every scope, Auth
issues only the domain's declared scope for it and refuses any other `scope_unsupported`; it never claims a limit the
resource does not enforce (README §7, trust boundaries).

**`acquireCredential`, `resolveAuthorization`:** `repeat_safe` and late-harmless: a reference made and never handed out
is held by nobody and expires.

**`refreshCredential` is not idempotent by assumption** (decision of 27 December). Each refresh makes a new reference,
and an OAuth refresh may rotate the refresh token at the authorization server: sending the old refresh token again can
be refused, or, where the server detects reuse, revoke the whole token family. So a replay is safe only by the store's
real behaviour:
- **Fence:** the store keeps each refresh under its `call_id`. A repeat of a `call_id` whose result was written returns
  that same reference; a repeat of a `call_id` whose outside refresh was started and whose result was not written is
  never sent again: Auth answers `uncertain`.
- **`repeat_safe`** (a new refresh under a new key after an unknown one) only where the store states that its
  authorization server tolerates a reused refresh token; otherwise the caller settles the first call before refreshing
  again (§5), and on `unknown` closes it `happened` and acquires again (which may need consent).
- The old reference stays valid until its own `expires_at`, because a call already holding it may be under way. A
  caller that wants it gone sends `revoke`. A refresh of an OAuth reference uses the store's refresh token; it never
  asks the principal unless the authorization server demands it.

**A whole-principal revoke is not idempotent by assumption** (decision of 27 December). Replayed later, "revoke every
reference of `u`" would also kill a reference issued to `u` after the first call. So it is fenced by what the backend
really does: the store gives every grant a **generation** that only grows and never recurs; the first execution of a
revoke records under its `call_id` the highest generation then issued (`upto`), and every repeat of that `call_id`
revokes only grants with a generation up to `upto`. A store that cannot record this does not make Auth `idempotent`
(below). It is **not `repeat_safe`**: a new revoke under a new key is a new decision covering references issued since.
A bound end's revoke names one exact reference and is `repeat_safe` and late-harmless.

**Revoking at the authorization server only when asked** (decision C7 of 27 December). Without `outside: true`, revoke
ends references only; the OAuth tokens at the authorization server stay, so a new reference for the same principal,
resource and scope can still use them. With `outside: true`, the store also revokes, at the authorization server, the
exact tokens (by the store's token id) behind the revoked references, recorded under the `call_id` at the first
execution; a repeat revokes those same token ids only, never a token obtained later. Every reference resolving to a
revoked token is ended with it and counted in `revoked`. `outside` is never implied by any other field, by an admin end,
or by `Stop`.

**What revocation means.** After `ok`, the reference resolves to nothing in every using service's Worker, so each new
call with it is refused before sending (MCP `bad_credential`). It does **not** recall a call that resolved the secret
before; the outside grant goes only with `outside: true`.

**Class** (decision of 27 December: from the backend's real behaviour). Auth has one class, fixed at creation from
what its store states. It is `idempotent` only where the store keeps **every** outside operation under its `call_id`:
`issue`, `refresh` (the fence above), `revoke` of a named reference, the generation `upto` of a whole-principal revoke,
and the token ids of an outside revoke. A store that cannot keep one of these makes the creator fix `nonrepeatable`:
then every outside call is sent at most once, and an unknown one is settled by `reconcile` or by `happened`.

## 7. Concurrency

- **Answers in any order** (README §1).
- **Repeat:** the recorded answer, for every operation. `session`, `derive`, `grantAdmin`: the same end.
- **Pending authorizations:** at most one per end, resource and scope; asking `acquireCredential` again returns the same
  `pending` while the store keeps it. A caller may still complete a consent by asking `acquireCredential` again after
  the callback, as today.

## 8. Lifecycle

- **Creation:** with `domain`, `admins`, optional initial `bound` ends, and [new] `credential_ttl_s` and the class, all
  fixed then.
- **Hand-over** [new] (decision E1). When the party that manages Auth is replaced (for example a new Session Provider),
  the old admin asks `grantAdmin`, passes the new end to its successor, then gives its own end back; the given-back end
  stops being an admin end when its channel closes. Bound ends and pending authorizations made through the old admin
  are unaffected. A holder never gives back the last admin end before handing over: an Auth with no admin end left
  serves its bound ends but can make no session, revoke by principal or be stopped, until its creator's lifecycle ends
  it.
- **Ending** (decision E3): Auth may live for the system's lifetime. Its normal ending [new]: the `Stop` notice through
  an admin end. Auth then takes no new call (decision A2 of 28 December): [new] each new call is answered
  `refused(ending)`, except a repeat (its recorded answer, so a caller can still look up a recorded result) and the
  settlement operations `check_effect`, `record_resolution`, `reconcile`, `unsettled` (served, so callers can still
  settle `uncertain` calls); it answers those already read.
- **Unsettled calls at the end** [new] (decision B1 of 28 December). Before giving its ends back, Auth settles what
  the store's evidence can settle: each unsettled call is looked up by its `call_id` in the store, exactly as
  `reconcile` does (§5; for an `issue` or `refresh` found `done`, the grant written under it is ended, nobody holding
  it; one found `none` is fenced so it can never land). The store's answer is recorded as the call's resolution
  (`happened` or `not_happened`, basis `reconciled`). A call the store answers `unknown` (an OAuth refresh whose
  outside step started with no written result), or that the store cannot be asked about within `end_lookups`
  attempts (default 5, with 4 waits between them, §II.5 `END_LOOKUP`), is handed to the operator; nothing closes it by
  guess. **Such a call is never left only in a Worker log** [owner decision of 26 December]: it stays unsettled in
  Auth's committed state (`ending_check.operator`) and in the effect ledger, and Auth does not end while one is left.
  It keeps its admin ends (the management end) and, holding no Worker, serves through them `unsettled`, which lists
  these calls, and `record_resolution`, which settles any of them with the authority of that end; callers' and
  resolvers' settlement calls stay served, and a decision the operator writes in the ledger (`tool.md` §3) is adopted
  at the next activation. Once none is left, Auth gives every end back and ends. A call that reaches an end
  after Auth gave it back comes back to its sender unread (`returned`). Accepting `Stop`, ending, and the outside
  clean-up are three facts: references it issued stay valid until they expire; a creator that wants them gone revokes
  by principal first. `Stop` revokes nothing at the authorization server. `Stop` through any other end has no effect.
  No `stop`, `close` or `dispose`.
- **Lifetime and clean-up** [new]:
  - a binding leaves when its channel is closed (its holder gave the end back) [now]; an admin end the same way [new];
  - a call's answer leaves when its key is released [now];
  - a pending authorization leaves when resolved, refused `authorization_denied`/`authorization_expired`, or when its
    end's channel closes;
  - a grant in the store leaves at expiry, removed by the store's sweep, and at once when revoked [new; today never
    removed]; the record that lets `reconcile` answer for a `call_id` stays until its ledger row is pruned
    ([`tool.md`](tool.md) §8);
  - nothing in flight, pending or unsettled leaves by clean-up (README §7).

## 9. Limits

- **Bounds:** at most 32 calls wait; [new] at most 64 bound ends made through one end (`too_many_ends`), at most 8 admin
  ends, and one pending authorization per end, resource and scope.
- **No lists,** so nothing is cut.
- **What may differ by store:** files (the default) or OpenBao [now]; which resources have secrets or OAuth clients and which scopes each can enforce; whether
  revocation reaches the outside grant.
- **Trust boundaries.**
  - Bindings, grants and the policy check are Auth's own state and code.
  - Whether a reference is resolved only for its resource and domain is kept by the **using service's** Worker code;
    that Worker reads the store directly. Every Worker configured with a domain's store is
    trusted with every secret in it.
  - A scope limit is enforced by the outside resource only where the secret itself is scoped (§6).

## 10. Examples

An executor that holds a bound Auth end and an MCP end (in today's dict form, with the [new]
fields):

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

No Registry, Provider or Agent is involved: an end and Auth's contract are enough.

---

# Part II: reference implementation (`entelia/auth`)

`Auth` is a [`tool.md`](tool.md) Part II `ToolService` (`packages/auth/src/entelia_auth/__init__.py`). It reuses the
shared bookkeeping and rows H1–H15; what follows are its own rows, its steps of the shared `SERVE` (`tool.md`
§II.5, with `RECOVER` and `ADOPT`), and [new] its own ending states. Paths below are under `packages/auth/src/entelia_auth/` unless written in full.

## II.1 Contracts

- **Provided:** Part I.
- **Required (other executors):** none. Auth makes no calls; `calls` and `links` stay empty.
- **Required outside Entelia:** per trust domain, as the Worker's configuration binds them (`credentials.py:34-44`): the
  credential store, the policy, and for OAuth resources the authorization server (through the store and
  `std/src/entelia_std/oauth.py`); the effect ledger.

## II.2 Message inventory

| Endpoint | Received |
|---|---|
| admin end | `call session`, `revoke {principal}`, `grantAdmin`, `describe`; any other op (`not_permitted`); the `Stop` notice |
| bound end | `call acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke {cred}`, `derive`, `describe`, settlement; admin ops (`not_permitted`) |
| plain end | `call describe`; any other op (`unbound`) |
| resolver end | settlement calls (`tool.md` §II.2) |
| any | malformed or too large calls; unknown op; repeats; `release`; `reply` (always uncorrelated); `withdraw` and other notices; `Stop` through a non-admin end; uninterpretable bytes; any new call after `Stop` (`stopping`) |

**Sent:** `reply`; a bound end with the `ok` of `session`/`derive`; an admin end with the `ok` of `grantAdmin`; resolver
ends; `close` of given-back channels; in `ENDING`, every end given back over itself.

## II.3 State schema

`AuthState` [now: `__init__.py:17-29`] is `ToolState` (`tool.md` §II.3) plus:

| Field | Type, initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|
| `format` | `int`, 5 [new; now 4] | layout | never | creation | constant |
| `domain` | `str`, `""` | trust domain; `""` is the Worker's own configuration | creator only | creation | constant |
| `credential_ttl_s` | `int`, 3600 | [new] reference lifetime (F1); [now] read from the domain's Worker configuration (`credentials.py:103`) | creator only | creation | constant |
| `effect` | `"idempotent" \| "nonrepeatable"` | [new] the class, from the store's stated behaviour (§6); [now] `idempotent` always (`__init__.py:38`) | creator only | creation | constant |
| `admins` | `list[Endpoint]` | Auth's ends whose peers may `session`, `revoke` any principal, `grantAdmin`, `Stop` | creator; [new] `SERVE` adds in the commit of a `grantAdmin` `ok`; [new] `closed` removes | creation or `grantAdmin` / channel closed | ≤ 8; each end live |
| `bound` | `list[Bound]` | `Bound {end, principal, grants: [Grant] \| None, made: int}` [new: `grants` for `resources`; `made`, ends derived through it] | `SERVE` adds in the commit of a `session`/`derive` `ok`; `closed` removes | `ok` / channel closed (`__init__.py:78-80`) | one per `end`, each Auth's own and open; a derived entry's grants ⊆ its parent's; `made ≤ 64` |
| `pending` | `list[PendingAuth]` | [new] `PendingAuth {id, end, principal, resource, scope}`: a consent asked and not resolved | `SERVE` adds with an `ok {authorize, pending}`; removes on `resolveAuthorization` `ok`, `authorization_denied`, `authorization_expired`; `closed` removes | as said | `end` in `bound`; one per `(end, resource, scope)` |
| `step` | `SERVE \| RECOVER \| ADOPT \| END_CHECK \| END_LOOKUP \| END_OPERATOR \| ENDING \| ENDED`, `SERVE` | [new] the control field (`tool.md` §II.5; §II.5 here) | `ctx.enter` in state functions | — | the `END_*`, `ENDING`, `ENDED` states only with `stopping` |
| `stopping` | `bool`, `false` | [new] `Stop` came through an admin end | handler A10 only | — | only false → true |
| `end_lookups`, `end_wait_s` | `int`, 5; `int`, 30 | [new, 26 December] the end-check policy: at most `end_lookups` lookup rounds that find the store unavailable, with `end_lookups − 1` waits between them of `end_wait_s · 2^(k−1)` after round `k` (defaults: 5 rounds, waits 30, 60, 120, 240 s); a reference-implementation default (README §8a), committed here | creator only | creation | constant; `end_lookups ≥ 1` |
| `ending_check` | `EndCheck \| null`, `null` | [new] (B1 of 28 December) `EndCheck {todo: [call_id], tries: int, operator: [call_id]}`: the unsettled calls ending still has to look up in the store, how many rounds found the store unavailable, and those handed to the operator | `END_CHECK` (set), `END_LOOKUP`, `END_OPERATOR` (shrunk); it leaves with the state at termination | `END_CHECK` / termination | `todo`, `operator` ⊆ the `call_id`s of `UNCERTAIN` entries of `record` at `END_CHECK`; `tries ≤ end_lookups`; ≤ 64 per end, so within the state bound; `operator` leaves only entry by entry, as each is settled (a caller, a resolver, the admin's `record_resolution`, or the ledger's operator decision), never with the state while one is left |

- **No secret in any field.** `record` keeps `Credential` answers until released: references, which H_cred allows. The
  ledger keeps only digests of results (`retain_results = False`, `__init__.py:46`).
- **Initial states** [now: `init/std.auth.json`]: `domain`, `admins`, `bound` and [new] `credential_ttl_s`, `effect`
  may be set by the creator (`INIT`, `__init__.py:41`).

## II.4 Handlers

The envelope rows H1–H7 of `tool.md` §II.4 come first. "Answer later" is recorded in `answers` and sent by the state
function. Authority checks read `admins`, `bound` and `resolvers`.

| # | Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Then |
|---|---|---|---|---|---|---|---|---|---|
| A1 | §4 | `call session` | admin | admin | not `stopping` | `principal` non-empty text [new] | `work += Job` | consume | `SERVE`, local |
| A2 | §4 | `call derive` | bound | bound | not `stopping` | `grants` a list of `Grant` [new] | `work += Job` | consume | `SERVE`, local |
| A3 | §4 | `call grantAdmin` [new] | admin | admin | not `stopping` | — | `work += Job` | consume | `SERVE`, local |
| A4 | §4 | `call acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke {cred}` | bound | bound | not `stopping` | field types [new] | `work += Job` | consume (or defer by H5) | `SERVE`, outside |
| A5 | §4 | `call revoke {principal}` [new] | admin | admin | not `stopping` | field types | `work += Job` | consume | `SERVE`, outside |
| A6 | §4 | `call describe` [new] | any | any | not `stopping` | — | `work += Job` | consume | `SERVE`, local |
| A7 | §4 | `call` settlement | bound, admin, resolver | H6 for resolvers | not `stopping` | — | `work += Job` | consume | `SERVE` |
| A8 | §5 | `call` of an operation the end does not carry, or malformed fields | any | fails | not `stopping` | end kind; fields | answer later `refused(not_permitted \| unbound \| bad_request)` [new: today decided in `local`/`invoke`, after the call was read into `work`] | consume | K1 sends |
| A9 | §8 | `call`, after H1–H7: a repeat of a kept call (same end, key, request), or a settlement call (`check_effect`, `record_resolution`, `reconcile`, `unsettled`) (A2 of 28 December); [new, 26 December] through an admin end, `unsettled` lists the calls in `ending_check.operator` (paged, README §7) and `record_resolution` may name any of them | calling, resolver (H6 for resolvers) or admin | as before `Stop` | `stopping` | as A7 | `work += Job` (a repeat is answered from `record` by `repeated`) | consume (or defer by H5, taken when `SERVE` has served `work`) | `SERVE`, then the ending state |
| A9b | §8 | any other `call` (a new operation, `resolver` included) | any | — | `stopping` | well-formed (else H1–H4) | answer later `refused(ending)` [new] | consume: never left unread, since an unread call would block giving its end back (README §8a) | K1 sends |
| A10 | §8 | `Stop` [new] | admin | admin | not `stopping` | well-formed | `stopping = true` | consume | `SERVE` (d) |
| A11 | §8 | `Stop` | admin once `stopping`, or any other end | — | any | well-formed | `strays += 1` | consume, no effect | — |
| A12 | `tool.md` §4.1 | `release` | calling | — | any | H9–H11 | as H11 | consume / defer by H10 | — |
| A13 | README §8a | `reply` | any | — | any | never correlated | `strays += 1` | consume | — |
| A14 | README §8a | `withdraw`, other notices; uninterpretable | any | — | any | — | [new] `strays += 1` | [now] notices deferred with no condition (H14); [new] consume | — |

## II.5 State functions

### `SERVE` (Auth's steps)

1. **Meaning.** Serve every call read, as the shared `SERVE` (`tool.md` §II.5.1), with Auth's local and outside steps.
2. **Precondition.** As `tool.md` §II.5.1. (d), Auth's own: with `stopping` and nothing to serve, the ending states below.
3. **Guards in priority order.** As `tool.md` §II.5. Per local call: the end still there (`self.there`), then the
   operation's own guard (below). Per outside call: binding present → grant covers `(resource, scope)` → `Allow`.
4. **State read and changed.** As `tool.md`, plus `admins`, `bound`, `pending`.
5. **Channel operations.** `reply`; `ctx.duplicate` of the asking end for `session`, `derive`, `grantAdmin`, the new end
   lent with the `ok`; resolver ends; `close` of given-back channels, with `closed` dropping their `bound`, `pending`
   and [new] `admins` entries.
6. **Backend operations.** The store (`issue`, `refresh`, `revoke`, `revoke_principal`, `lookup` for `reconcile`,
   `scopes` for `describe`); the policy (`authz.allow`); OAuth through the store; the ledger.
7. **Execution order and commits.** Steps 1–3 and 5–6 of `tool.md` §II.5. Step 4, per call, one **commit** each:
   - **Local** (`local()`, `__init__.py:59-76`):
     - `session`: guard the caller there; duplicate; append `Bound(mine, principal, None)`; `ok {ep}`.
     - `derive`: guard `made < 64` [new]; duplicate; append `Bound(mine, principal, asked ∩ own)`; parent `made += 1`.
     - `grantAdmin` [new]: guard fewer than 8 admins; duplicate; append the new end to `admins`; `ok {ep}`.
     - `describe` [new]: reads the state and the store's `scopes`, filtered by the end's grants.
     The new end, its record and the `ok` are one commit, so the end is known before any message can arrive on it.
   - **Outside** (`invoke`, `__init__.py:82-102`, extended), class `idempotent`: `Allow(principal,
     "credential:<resource>:<scope>")` [now `"credential:<resource>"`]; reserve the call in the ledger; the store, with
     the call's `call_id`; each failure maps to one refusal (§5); `oauth.AuthorizationRequired` → append `PendingAuth`
     and answer `ok {authorize, pending}`; the result and the reply in the call's commit. With class `nonrepeatable`:
     the intent first, committed, then the store once (`tool.md` §II.5).
   - **`reconcile`** [new]: as `tool.md` §II.5 step 4 (settlement operations), with the `reconcile` hook being the
     store's `lookup(call_id)`: `done` → `happened`, `none` → `not_happened`, `unknown` → `unknown`. On `done` for an
     issue or refresh, `lookup` itself ends the grant written under `call_id`, in the same store write (§II.6); Auth
     calls no other store operation. Order: the ledger already resolved → answer from it; else `lookup` (store write:
     fence or end the grant); then the ledger write of the resolution; then the per-call **commit** with the state
     change and the reply.
8. **Next control state.** As `tool.md` §II.5.1; with `stopping` and nothing to serve, `END_CHECK`, `END_LOOKUP`, `END_OPERATOR` or `ENDING` (below).
9. **Rest or release.** As `tool.md`. `UnknownDomain` (`reachable`, `__init__.py:52-53`): nothing committed; another
   Worker serves, never another domain.
10. **Recovery, Worker lost** (the realization of §6):

| Lost | Outside | Next activation |
|---|---|---|
| before the reservation | none | served again |
| after the reservation, before or after the store write | perhaps a grant under `call_id` that nobody holds, or a revoke done up to its recorded `upto` | served again while the ledger allows (a revoke acts again only up to `upto`, an outside revoke only on its recorded token ids); when it says never, `uncertain {call_id}`, settled by `reconcile` (`lookup`) |
| during an OAuth refresh, after the outside request was sent | perhaps a rotated refresh token | the store raises `Unknown`, nothing is sent again: `uncertain {call_id}`; `reconcile` answers `unknown` |
| after `issue` answered `{authorize}` | a pending OAuth authorization at the store | served again: the same `pending` if the store still keeps it |
| before a local call's commit | none | done again (a new end is made only in the commit that records it) |
| `reconcile`: after `lookup`, before the ledger write | the `call_id` fenced, or its grant ended | served again: `lookup` again answers the same (`none` stays fenced; `done` stays `done`, the grant already ended) |
| `reconcile`: after the ledger write, before the commit | as above | served again: answered from the ledger's resolution, `lookup` not called |
| after a commit | — | the answer is in the record and was sent |

### Ending: `END_CHECK`, `END_LOOKUP`, `END_OPERATOR`, `ENDING`, `ENDED` [new]

[now] one state function. [new, README §8a] After `Stop` (A10 sets `stopping`), ending is four responsibilities, each
its own state; serving what is still read stays `SERVE`'s (A2 of 28 December). `SERVE`'s own guard (d), taken only when
it has nothing to serve and `stopping` holds, chooses the first that applies: `ending_check` null → `END_CHECK`;
`todo` not empty → `END_LOOKUP`; `operator` not empty → `END_OPERATOR`; else → `ENDING`. Each of the four first checks
guard (0): a job in `work`, an answer owed or an `INTENT` entry (A9's repeats and settlement calls, A9b's refusals,
read in this or an earlier activation) → enter `SERVE`, nothing else (K aside).

| State | Responsibility | Waits for | Sends / outside | Next |
|---|---|---|---|---|
| `END_CHECK` | list the unsettled calls to look up | — | nothing | `SERVE` |
| `END_LOOKUP` | settle each listed call by the store's evidence, with bounded retries | the store; `RetryLater` | store `lookup`, ledger resolution | `SERVE`, or stays (wake) |
| `END_OPERATOR` | adopt decisions for the calls handed to the operator | a settlement call, the admin's `record_resolution`, the ledger | ledger read | `SERVE`, or rests |
| `ENDING` | give every end back | nothing owed, `todo` and `operator` empty | every end given back | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

**`END_CHECK`.** (1) Make the list of what `stopping` must settle (B1 of 28 December). (2) `stopping`, `ending_check`
null. (3) Guard (0); else act. (4) `ending_check = {todo: the call_id of every UNCERTAIN entry in record not resolved in
the ledger, tries: 0, operator: []}`. (5) K's. (6) The ledger: read only. (7) One commit with `ctx.enter(SERVE)`. No
`UNCERTAIN` entry can arise after it: `SERVE` served every call read before `Stop` before entering here, and after it
only repeats and settlement calls are served. (8) `SERVE`. (9) Never rests. (10) Lost before the commit: the same
`todo` from the same committed `record`.

**`END_LOOKUP`.**
1. **Meaning.** Settle the listed calls by the store's evidence, exactly as `SERVE`'s `reconcile`; hand to the operator
   what the store cannot tell.
2. **Precondition.** `stopping`; `todo` not empty.
3. **Guards.** Guard (0); else at most 16 `call_id`s of `todo`, in order.
4. **State.** `ending_check`, `record` (entries settled).
5. **Channels.** K's.
6. **Backend.** Per `call_id`: the ledger already resolved (a caller or the operator decided meanwhile) → drop it from
   `todo`; else the store's `lookup` (store write: fence, or end the grant), then the ledger's resolution write
   (`happened` / `not_happened`, basis `reconciled`) and the entry settled in `record` → drop from `todo`; `unknown` →
   move to `operator`; `StoreUnavailable` → keep in `todo`. An unavailable store is never read as `none`.
7. **Commits.** One per round: the changed entries and `ending_check`; if every lookup of the round found the store
   unavailable, `tries += 1` in it; at `tries = end_lookups` (5) every `call_id` left in `todo` moves to `operator` in
   the same commit, else `next = now + end_wait_s · 2^(tries−1)`. The commit holds `ctx.enter(SERVE)` unless a lookup
   is still due.
8. **Next.** `SERVE`; or, with lookups still due, `END_LOOKUP` again: at once after a round that reached the store, or
   at `next` after a round that found it unavailable (with the defaults exactly 5 attempts and 4 waits of 30, 60, 120
   and 240 s, 7.5 minutes in all). Until `next` it rests with `RetryLater(min(next − now, tick_ms))` (README §8a), so a
   message arriving sooner runs `END_LOOKUP` within a tick, whose guard (0) serves it first.
9. **Rest.** Only with that wake.
10. **Recovery.** After a `lookup`, before the ledger write: `lookup` again answers the same (`none` stays fenced,
    `done` stays `done`, the grant already ended). After the ledger write, before the commit: the ledger already
    resolved; the entry is settled from it, `lookup` not called.

**`END_OPERATOR`** [26 December]. (1) Keep the calls the store could not settle until each is settled through the
protocol or by the operator's ledger decision. (2) `stopping`; `todo` empty; `operator` not empty. (3) Guard (0); else
read the ledger for each `call_id` of `operator`. (4) Each one the ledger shows resolved (by a caller, a resolver, the
admin's `record_resolution` or the operator) leaves `operator`, its `record` entry settled. (5) K's. (6) The ledger,
read only. (7) One commit if anything changed, with `ctx.enter(SERVE)` once `operator` is empty. (8) `SERVE` or stays.
(9) Rests while `operator` is not empty: the rest stay `UNCERTAIN` in `record`, in `ending_check` and in the ledger,
listed by `unsettled` through an admin end; Auth keeps every end and holds no Worker until a settlement call, an
admin's `unsettled` or `record_resolution`, or another message arrives. A Worker log line may name them too, but never
in place of the committed list. (10) Nothing is lost: `operator` is committed; the next activation reads the ledger
again.

**`ENDING`.** (1) Give every end back. (2) `stopping`; `ending_check` set; `todo` and `operator` empty. (3) Guard (0);
else act. (4)–(5) `transfer(e, via=e)` of every end it holds (admin, bound, plain, resolver ends; `give_back`,
`keyed.py:296-299`). (6) None. (7) One commit with `ctx.enter(ENDED)`. (8) `ENDED`. (9) Never rests. (10) Lost before
the commit: the messages are read again and guard (0) or the give-back holds again.

**`ENDED`.** Terminate in the first commit of an activation with no end in view (`ctx.terminate()`); else Rest.

| Lost | Next activation |
|---|---|
| in `SERVE` after `Stop` | repeats it from what was committed (`SERVE`'s item 10) |
| before `END_CHECK`'s commit | `END_CHECK` again: the same `todo` |
| in `END_LOOKUP`, after a `lookup`, before the ledger write | `lookup` again answers the same |
| in `END_LOOKUP`, after the ledger write, before the commit | settled from the ledger, `lookup` not called |
| before the give-back commit | `ENDING` again, or `SERVE` if something was read |
| resting in `END_OPERATOR` | nothing is lost; the ledger is read again |
| after the give-back commit | no end: `ENDED` terminates |

## II.6 Backend interface

**Credential store** (`CredentialBackend`, `credentials.py:51-67`), [new] signatures:
- `issue(call_id, resource, principal, scope, ttl_s) → ι`: `KeyError` if unknown; `ScopeUnsupported` if no secret is
  limited to `scope`; `oauth.AuthorizationRequired(url)`; `StoreUnavailable`. The grant is written under `call_id`, with
  a new **generation** (only grows, never recurs); a `call_id` the store has fenced is refused. A grant written and not
  returned must be harmless: unguessable (≥ 96 random bits), bound to one resource, principal, scope and issuer, and
  expiring;
- `lookup(call_id) → "done" | "none" | "unknown"`: for any outside operation. On `none` it also fences `call_id` in the
  same store write, so no later operation with it succeeds. [new] On `done` for an `issue` or `refresh`, it also ends
  the grant written under `call_id` in the same store write (nobody holds it: the call's answer never reached its
  caller); for a `revoke` it changes nothing. Repeated, it answers the same and changes nothing more. It is also the
  `reconcile` hook that `check_effect` consults (`tool.md` §II.6), with the same writes. `unknown` only for a refresh whose outside step started
  without a written result. This is `reconcile`'s evidence;
- `scopes(resource) → [str], default`: the scopes the store can enforce for a resource, for `describe`;
- `resolve(ι, resource) → secret | None`: `None` for an unknown, foreign, expired, revoked or other-resource
  reference; called **only by the using service's Worker**;
- `refresh(call_id, ι, ttl_s) → ι'`: the same `(u, r, σ)`, or `AuthorizationRequired`. Kept under `call_id`: a repeat
  returns the written `ι'`; a repeat after an outside refresh started without a written result raises `Unknown` and
  sends nothing;
- `revoke(call_id, ι, outside) → (int, int)`, `revoke_principal(call_id, principal, resource?, outside) → (int, int)`:
  the first execution records under `call_id` the generation `upto` (and, with `outside`, the token ids it revokes at the
  authorization server); a repeat acts only on those. `OutsideUnsupported` if `outside` cannot be served;
- `sweep()`: removes expired grants;
- `capabilities() → {dedup_all: bool, revokes_outside: bool, refresh_reuse_tolerated: bool}`: what the store states
  about itself; the creator fixes the class and `describe` reports from it at creation;
- `secret(name)`: a Worker's own secret by name.

In README §3 terms: `KeyError`, `ScopeUnsupported` are `Rejected`; `StoreUnavailable` before a write is `NotSent`;
an unknown outcome after a write is `Unknown`, answered `uncertain` and settled by `lookup`.

**Policy** (`authz.PolicyBackend.allow`, `std/src/entelia_std/authz.py:31-32`): denies by default.

**OAuth** (`std/src/entelia_std/oauth.py`): discovery, PKCE, token refresh. The code exchange happens at the gateway's
callback and in the store, outside committed state (`docs/spec/proposals/mcp-oauth.md` §3). [new] Tokens are kept per
`(principal, resource, scope)`, and a token whose granted scope differs from the one asked is not used for that scope
(`scope_mismatch`).

**No backend decides** which end is bound to which principal, any widening of grants, the control state, or when
Entelia commits; the store and the policy only answer the questions `SERVE` and `END_LOOKUP` ask.

## II.7 Lifetime, clean-up, trust boundaries

- `bound`, `pending`, `admins` entries leave with their channels (§8); `Kept` entries and ledger rows as `tool.md`
  §II.7; store grants by the store's `sweep` and on revoke.
- Trust boundaries as Part I §9: bindings and grants by Auth's code; resolution by the using service's code; scope at
  the resource only where the secret is scoped.

## II.8 Traces

**Normal.** Session Provider → `session {principal: "alice"}` through its admin end: `ok {ep: e1}`. U → `derive {}`
through `e1`: `ok {ep: e2}`. Agent → `acquireCredential {resource: "github", scope: "repo:read"}` through `e2`:
`ok {cred: "cred-3f…", resource: "github", scope: "repo:read", expires_at: …}`. MCP resolves it in its own Worker.

**Refused.** A plain duplicate `e3` of `e2` → `acquireCredential`: A8 records `refused(unbound)`; K1 sends it. `e2`
derived to `[{resource: "drive"}]` → `acquireCredential {resource: "github"}`: `refused(not_allowed)`.

**Consent.** `acquireCredential {resource: "notion", scope: "read"}`: `ok {authorize: "https://…", pending: "p1"}`. The
user consents; the callback stores a token for `read`. `resolveAuthorization {pending: "p1"}`: `ok Credential`. Had the
user granted `read write`: `refused(scope_mismatch)`.

**Expired.** MCP answers `refused(bad_credential)`. The caller sends `refreshCredential {cred}` under a new key, gets
a new reference, and sends the MCP call once more under a new key (§5.1).

**Recovered.** The ledger says an `acquireCredential` may not run again: `uncertain {call_id: c}`. The caller asks
`reconcile {call_id: c}`: the store has a grant under `c`; Auth revokes it, records `happened`, answers
`ok {disposition: "happened"}`. The caller acquires again under a new key.

**Revoke replayed.** Admin `revoke {principal: "alice"}` runs with `upto = 41`; the Worker is lost before the commit.
Meanwhile Alice is issued generation 42. The replay of the same `call_id` revokes up to 41 only; generation 42 stays.

**Hand-over.** The old Session Provider asks `grantAdmin`: `ok {ep: a2}`; passes `a2` to the new one, then gives its
own admin end back; K6 closes that channel and drops it from `admins`. The new one makes sessions through `a2`;
Alice's bound end is unaffected.

**Stopped.** The creator sends `Stop` through its admin end: A10 sets `stopping`. `SERVE` answers the calls already
read, K1 a new `acquireCredential` `refused(ending)` (A9b), `SERVE` a `reconcile` normally (A9). Two calls are still
`UNCERTAIN`: an `issue` `c1` and an OAuth `refresh` `c2`. `END_CHECK` commits `todo = [c1, c2]`. `END_LOOKUP`:
`lookup(c1)` is `done` (the grant under `c1` ended), resolved `happened`; `lookup(c2)` is `unknown`, moved to
`operator`; commit. Auth rests in `END_OPERATOR` with its ends: the admin's `unsettled` through its admin end lists `c2`; the operator checks the
authorization server and sends `record_resolution {call_id: c2, resolution: happened}` through that end; `c2` leaves
`operator`. `ENDING` gives every end back. A call sent after that comes back
to its sender unread (`returned`). The next activation terminates.
References issued stay valid until they expire.

**Stopped, store down.** As above, but every `lookup` raises `StoreUnavailable`: 5 rounds with 4 `RetryLater` waits
(30, 60, 120, 240 s), then `c1` and `c2` go to `operator` in the fifth round's commit; Auth keeps its ends and rests,
listing both by `unsettled` through its admin end, and ends only once both are settled. Neither call is closed by
guess.

## II.9 [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I; `credentials.py` is
`std/src/entelia_std/credentials.py`):
- §1: `credentials.py:1-11`, `packages/mcp/src/entelia_mcp/__init__.py:139`.
- §3: `credentials.py:110-112`.
- §4: the one default scope `use`, `credentials.py:102`; settlement operations `std/src/entelia_std/tool.py:96-97`.
- §5: `session`'s `not_allowed` `packages/auth/src/entelia_auth/__init__.py:64-73`; `acquireCredential`'s `denied`
  `__init__.py:87,90`.
- §5.1: `packages/mcp/src/entelia_mcp/__init__.py:139-145`; the Agent's one retry
  `packages/agent/src/entelia_agent/tools.py:278-283`, and no retry on `unauthorized` `tools.py:284-285`.
- §8: grants never removed today: see "Gaps"; the bounded attempts at the end are §II.5 (`END_LOOKUP`).
- §9: the stores `LocalVault` and `BaoVault`, `credentials.py:135-245`; reference resolution in the using service is
  `credentials.resolve`.
- §10: the example is `examples/compositions/word_count.py`.

| Item | [now] | [new] |
|---|---|---|
| request | `{resource}`; every reference has scope `use` (`credentials.py:102`) | `{resource, scope?}`; references for exactly `(u, r, σ)`; `scope_unsupported` |
| result | `{cred}` | `Credential {cred, resource, scope, expires_at}` |
| policy refusal | `denied` (`__init__.py:87,90`) | `not_allowed` (A8) |
| end refusals, malformed requests | decided after the call is in `work`: `not_allowed` for a non-admin `session`, an unbound `derive` and a bad `principal`; `unbound` for a bad `resource`; empty `principal` accepted (`__init__.py:64-73`, `84-85`) | handler A8: `not_permitted`, `unbound`, `bad_request` |
| consent | `ok {authorize}`; acquire again after the callback; pending kept only in the store | `pending` in state and `resolveAuthorization`, for exactly the asked scope |
| renewal | acquire again | `refreshCredential`, never wider |
| revocation | the store can (`credentials.py:120-122`); no operation | `revoke`, stated meaning; outside only with `outside: true` |
| refresh and revoke classes | — | not idempotent by assumption; fenced by the store under `call_id`; class from the store |
| admins | fixed at creation; an admin end given back is never closed (below) | `grantAdmin` hand-over; dropped when its channel closes |
| scope discovery | none | `describe.scopes`, within the end's grants |
| `uncertain` | closed by nobody: no evidence about the call | grants under `call_id`; `reconcile` by `lookup` with a fence |
| reference lifetime | the Worker's domain configuration | `credential_ttl_s` in state (F1), `expires_at` in the answer |
| ending | never; a `Stop` is deferred for ever (`keyed.py:187-191`) | A10 and the ending states; `refused(ending)` for new calls (A2); unsettled calls looked up in the store, the rest handed to the operator (B1) |
| control states | one, `serve` | `SERVE`, `RECOVER`, `ADOPT` (shared), `END_CHECK`, `END_LOOKUP`, `END_OPERATOR`, `ENDING`, `ENDED`, one responsibility each (README §8a, 26 December) |
| grants | `resources: [str] \| null` | `grants: [{resource, scopes}] \| null` |
| `describe` | none | §4 |
| `mcp-oauth.md` §2 | says Auth state records pending authorizations and the Agent sees `refused(authorization_required)` | corrected to this file |

**Gaps found in the code.**
1. **A `Stop` sent to Auth is never read** (`keyed.py:187-191`, no handler in `__init__.py`): Auth cannot be stopped, and
   the admin channel it came on can never be closed. The same holds for any other notice ([`tool.md`](tool.md) §II.9).
2. **An admin end given back is never closed** (new): `admins` is neither in `HISTORY` (`__init__.py:42`) nor cleared by
   `closed` (`__init__.py:78-80`), so `close_returned` finds the end named in state, logs a warning and keeps the
   channel open for ever (`std/src/entelia_std/keyed.py:277-279`).
3. Malformed requests get misleading refusals: `not_allowed` for a bad `principal` (`__init__.py:72-73`), `unbound`
   for a bad `resource` (`__init__.py:84-85`); an empty `principal` is accepted (`__init__.py:72`).
4. The number of bound ends is limited only by state bytes: a holder that derives in a loop fills Auth's state and
   every caller's requests wait (`full`).
5. `LocalVault` never deletes expired grants (`credentials.py:106-118`); grants issued and never handed out wait for
   expiry and are never removed.
6. Grants are not written under a `call_id`, so an `uncertain` call cannot be settled by evidence today.
7. An OAuth reference resolves to the principal's one token for the resource, whatever scope was consented
   (`credentials.py:115-117`): no scope limit is enforced.
8. `mcp-oauth.md` §2 disagrees with the code (pending authorizations, `authorization_required`).
9. The reference lifetime comes from the Worker's domain configuration (`credentials.py:103`), so two Workers may
   issue references of different lifetimes for one Auth.

## II.10 Tests

**Implementation tests:**
- one per row A1–A14: each operation through the right and each wrong end kind, refused by the handler with nothing in
  `work` (A8); after `Stop`, a repeat answered from the record and a settlement call served (A9), a new call answered
  `refused(ending)` and nothing left unread at the give-back (A9b); a call sent after the give-back read back by its
  sender as `returned`; `Stop` through an admin
  end sets `stopping` (A10), through another end has no effect (A11); a `withdraw` read (A14);
- `SERVE`: a new end recorded in the commit of its `ok`; `derive` never widens (`tests/test_service_construction.py:266`);
  `grantAdmin` gives an end that can `session`, and the old admin end given back is closed and dropped; a ninth is
  `too_many_ends`; the Worker lost at each point of item 10;
- the ending states: `SERVE` answers what was read first, and a call read in any ending state sends it back to `SERVE`;
  `ENDING` gives every end back, `ENDED` terminates in a later activation's first commit; with unsettled calls: `todo`
  committed by `END_CHECK` before any lookup; `done` and `none` resolved with basis `reconciled` (the grant
  ended, the `call_id` fenced); `unknown` handed to the operator: Auth does not end, lists it by `unsettled` through an
  admin end, ends once the admin's `record_resolution` (or the ledger's operator decision) settles it, and never
  gives back its ends with an `operator` entry left; a caller's `record_resolution` during `END_LOOKUP` wins and the lookup is
  skipped; an unavailable store tried exactly 5 rounds with 4 `RetryLater` waits (30, 60, 120, 240 s on a fake
  clock), never read as `none`; the Worker lost at each row of item 10;
- a store without `dedup_all` cannot make an `idempotent` Auth; `reconcile` after `lookup` fences a `call_id`, and a late
  `issue` with it fails; the sweep removes expired and revoked grants, never a live one;
- the secret scan of states, payloads, ledger and logs finds no secret (`tests/test_oauth.py`, `tests/test_e2e.py`).

**Protocol conformance (from Part I alone):**
- each refusal of §5 by name; a plain duplicate of an admin end and of a bound end carries nothing (in part:
  `test_service_construction.py:252`); two trust domains never share a reference (`test_service_construction.py:281`);
  one principal's reference never yields another's token; a reference never yields a token of another scope;
- `refreshCredential` returns the same `(u, r, σ)`; replayed after a lost Worker it returns the same reference, and
  after an outside refresh with no written result it is `uncertain` with nothing sent again; `resolveAuthorization` with a
  wider or narrower grant is `scope_mismatch`;
- `revoke`: the using service refuses the next call before sending; a call under way is not recalled; a replayed
  whole-principal revoke never ends a reference issued after its first execution; `outside` absent revokes no outside
  token, `outside: true` only the recorded ones, and on a store without it is `outside_unsupported`;
- `describe.scopes` lists nothing outside the end's grants, and nothing for a plain or admin end; `Stop` ends Auth with
  every end given back;
- isolation: a new executor written from Part I acquires, consents, refreshes on expiry and handles `uncertain`;
  bindings in another layout and a second Auth (for example one issuing from an external broker) pass the same caller
  tests; `word_count.py` with an Auth end given at creation (`tests/test_compositions.py`).

---

## Open questions

Settled 26 December and written in above: H1, A1, A8, C6 (`revoke` before production), E3, F1. Settled 27 December and
written in above: C5, C6 (`describe.scopes`), C7 (`outside: true` only when asked), E1 (`grantAdmin`), and the mismatch
on refresh and whole-principal revoke.
Settled 28 December and written in above: A2 (`refused(ending)` after `Stop`; repeats and settlement served until the
give-back), B1 (at the end, unsettled calls looked up in the store first; the rest handed to the operator).

No open question is left in this file.
