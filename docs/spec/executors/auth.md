# Auth (`std.auth`): resource authority by reference

**Status: first design, revised 26 December after the owner's decisions (H1, A1, A8, C6, E3, F1), and 27 December
(C5, C6, C7, E1, and the classification of refresh and revoke).** Builds on the
shared contract in [`README.md`](README.md). **[now]** is the code at `entelia-sel` `2534320` (file:line); **[new]**
is proposed. Formal: `spec/sel.md` "Auth Service and credential mediation" (`b43a0f2`; SEL9,
`lean/Entelia/SEL/Auth.lean`), read-only. Nothing here changes Formal or the Engine.

---

# Part I: public contract

Part I is all a caller needs. Nothing in Part II is needed to use Auth.

## 1. Purpose and boundary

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
  references (Formal H_cred, decision C5 of 27 December) [now: `std/src/entelia_std/credentials.py:1-11`,
  `packages/mcp/src/entelia_mcp/__init__.py:139`].

**A reference** stands for exactly `(principal, resource, scope)` (Formal `CredentialFor(ι, u, r, σ)`) and one trust
domain. It is a bearer name: whoever holds it can have the using service use the secret, never learn it.

## 2. Ends and authority

Authority comes from the end a request arrives through, never from the request.

| End | What it carries | How it is obtained | A duplicate made by its holder carries |
|---|---|---|---|
| **admin end** | `session(principal)`; `revoke` of any principal's references; `grantAdmin` [new]; the `Stop` notice [new] | given at creation (`admins`), or [new] the `ok` of `grantAdmin` | **nothing**: admin ends are known by identity |
| **bound end** | one principal and its `grants`: `acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke` of its principal's references [new], `derive`, `describe` [new] | the `ok` of `session` or `derive` | **nothing**: the binding is to the end in Auth's state |
| any other end | `describe` [new] only; every other operation is `refused(unbound)` | a plain duplicate (a Registry `lookup` included) | nothing |

- **`grants`** [new; today `resources: [str] | null`]: `null` (whatever policy allows), or a list of
  `{resource: str, scopes: [str] | null}`; `scopes: null` is any scope the policy allows for that resource.
- **Narrower ends are made only by Auth:** `derive {grants?}` gives a new end of the same principal with the
  intersection of the asked grants and the caller's. Never wider, never another principal, never an admin end.
- **The trust domain is fixed at creation** (`domain`). A reference issued in one domain resolves in no other,
  whether or not they share a store [now: `credentials.py:110-112`].

## 3. Operations

The request is `call {key, req}` with `req.op`. Answers are `ok`, `refused` or `uncertain` (README §2). Refusals any
operation can get: `unknown_op`, `too_large`, `conflict`, `released`, `bad_request` [new, as a rule]. Through an end
that lacks the operation: `not_permitted` (an end of the wrong kind) or `unbound` (a plain duplicate).

The result of every operation that hands out a reference is
`Credential = {cred: "cred-<24 hex>", resource: str, scope: str, expires_at: int}` [new: today `{cred}` only].
`expires_at` is milliseconds since the epoch: from then on the reference resolves to nothing. A program cannot read a
clock in a transition, so `expires_at` is information (for people, and for a caller that schedules a refresh through
an input of its own), not something a transition decides on.

### 3.1 `session` (admin end), `derive` (bound end)

| | `session` | `derive` |
|---|---|---|
| Request | `{op: "session", principal: str}`, non-empty [new: today any `str`] | `{op: "derive", grants?: [Grant]}`; absent: the caller's |
| Result | `ok {ep}`: a new end bound to `principal`, `grants: null` | `ok {ep}`: a new end of the caller's principal, grants = asked ∩ caller's |
| Refusals | `not_permitted` [today `not_allowed`, `packages/auth/src/entelia_auth/__init__.py:64-73`] | `unbound` [today `not_allowed`]; `too_many_ends` [new] |
| Class | local; never `uncertain`; repeat: the same end | the same |

An asked grant the caller does not have is left out; an empty result is allowed, and every `acquireCredential`
through that end is then `not_allowed`.

### 3.2 `acquireCredential` (bound end)

| | |
|---|---|
| Request | `{op: "acquireCredential", resource: str, scope?: str}`; `scope` absent: the resource's default scope in this domain (today the only one, `use`, `credentials.py:102`) |
| Result | `ok Credential` for exactly `(principal, resource, scope)`. **Or** `ok {authorize: <url>, pending: str}` [new: `pending`]: the principal must consent at `url` first; complete with `resolveAuthorization {pending}` (§3.3) |
| Refusals | `not_allowed` [new name, decision A8; today `denied`, `__init__.py:87,90`]: outside the end's grants, or the policy does not allow it. `unknown_resource`: no secret or OAuth configuration for it. `scope_unsupported` [new]: the resource cannot be given a secret limited to this scope (below). `authorization_unavailable`, `store_unavailable`: the authorization server or the store did not answer; nothing handed out |
| `uncertain {call_id}` | only after attempts whose outcome is unknown: a reference may have been made that nobody holds. See §6 |
| Repeat | the recorded answer. `repeat_safe` and late-harmless: a reference made and never handed out is held by nobody and expires |
| Class | the executor's one class (§3.6, "Class") |

**Scope is real or refused.** A reference for scope `σ` resolves only to a secret that carries no more than `σ` at the
resource: a token granted for exactly `σ`, or a scoped key. Where the resource has one secret for every scope, Auth
issues only the domain's declared scope for it and refuses any other `scope_unsupported`; it never claims a limit the
resource does not enforce (README §7, trust boundaries).

**Why `refused` keeps its promise.** Every refusal is given before anything was written, or after a grant was written
that nobody will ever hold. Such a grant cannot be used by anyone, and expires.

### 3.3 `resolveAuthorization` [new] (bound end)

| | |
|---|---|
| Request | `{op: "resolveAuthorization", pending: str}` |
| Result | `ok Credential` for exactly the recorded `(principal, resource, scope)`, once the outside flow (the consent and the code exchange, at the gateway's callback, outside committed state) has completed for exactly that scope |
| Refusals | `authorization_pending`: not completed yet, nothing changed; ask again later under a new key. `authorization_denied`: the principal or the authorization server refused. `authorization_expired`: the pending authorization is gone at the store. `scope_mismatch`: the grant obtained is not exactly the requested scope (narrower or wider); no reference is made. `unknown_pending`: not a pending authorization of this end. `not_allowed`: the policy no longer allows it. `store_unavailable` |
| Repeat | as `acquireCredential`; `repeat_safe` |
| Class | the executor's |

Each pending authorization is recorded in Auth's state with its `(principal, resource, scope)` and the end that asked
[new; today the store keeps it and Auth knows nothing, `credentials.py:124-133`]. At most one is pending per end,
resource and scope: asking `acquireCredential` again returns the same `pending` while the store keeps it. Today a
caller completes a consent by asking `acquireCredential` again after the callback; that stays valid.

### 3.4 `refreshCredential` [new] (bound end)

| | |
|---|---|
| Request | `{op: "refreshCredential", cred: str}` |
| Result | `ok Credential`: a new reference for **the same** `(principal, resource, scope)` as `cred`, with a new `expires_at`. Never wider: no field of the request can change the resource or the scope. **Or** `ok {authorize, pending}` when the outside grant needs consent again, for exactly that scope |
| Refusals | `unknown_credential`: `cred` was not issued in this domain to this end's principal, or the store no longer knows it. `revoked`. `not_allowed`: the end no longer carries the resource and scope, or the policy no longer allows it (re-checked now). `authorization_unavailable`, `store_unavailable` |
| Repeat | the recorded answer. **Not idempotent by assumption** (below) |
| Class | the executor's |

The old reference stays valid until its own `expires_at`, because a call already holding it may be under way. A caller
that wants it gone sends `revoke`. A refresh of an OAuth reference uses the store's refresh token; it never asks the
principal unless the authorization server demands it.

**Why a refresh is not idempotent by assumption** (decision of 27 December). Each refresh makes a new reference, and an
OAuth refresh may rotate the refresh token at the authorization server: sending the old refresh token again can be
refused, or, where the server detects reuse, revoke the whole token family. So a replay is safe only by the store's
real behaviour:
- **Fence:** the store keeps each refresh under its `call_id`. A repeat of a `call_id` whose result was written returns
  that same reference; a repeat of a `call_id` whose outside refresh was started and whose result was not written is
  never sent again: the store raises `Unknown`, and Auth answers `uncertain`.
- **`repeat_safe`** (a new refresh under a new key after an unknown one) only where the store states that its
  authorization server tolerates a reused refresh token; otherwise the caller settles the first call before refreshing
  again (§6), and on `unknown` closes it `happened` and acquires again (which may need consent).

### 3.5 `revoke` [new, before production, decision C6]

| | |
|---|---|
| Request | bound end: `{op: "revoke", cred: str, outside?: bool}`, one reference of its own principal. Admin end: `{op: "revoke", principal: str, resource?: str, outside?: bool}`, every reference of that principal (for that resource) **issued up to the call's generation** (below). `outside` defaults to `false` |
| Result | `ok {revoked: int, outside: int}`: how many references now resolve to nothing, and how many outside tokens were revoked at the authorization server (`0` unless `outside: true`) |
| Refusals | `unknown_credential` (bound end: not its principal's, or unknown); `outside_unsupported` [new]: `outside: true` and the store or its authorization server cannot revoke a named token; nothing revoked; `store_unavailable` |
| Repeat | the recorded answer. Bound end, one named reference: `repeat_safe` and late-harmless. Admin end: **not `repeat_safe`**: a new revoke under a new key is a new decision covering references issued since |
| Class | the executor's |

**A whole-principal revoke is not idempotent by assumption** (decision of 27 December). Replayed later, "revoke every
reference of `u`" would also kill a reference issued to `u` after the first call: a newer, valid credential. So it is
fenced by what the backend really does: the store gives every grant a **generation** that only grows and never recurs;
the first execution of a revoke records under its `call_id` the highest generation then issued (`upto`), and every
repeat of that `call_id` revokes only grants with a generation up to `upto`. A store that cannot record this does not
make Auth `idempotent` (§3.6, "Class"). A bound end's revoke names one exact reference and is safe to repeat as it is.

**Revoking at the authorization server only when asked** (decision C7 of 27 December). Without `outside: true`, revoke
ends references only; the OAuth tokens at the authorization server stay, so a new reference for the same principal,
resource and scope can still use them. With `outside: true`, the store also revokes, at the authorization server, the
exact tokens (by the store's token id) behind the revoked references, recorded under the `call_id` at the first
execution; a repeat revokes those same token ids only, never a token obtained later. Every reference resolving to a
revoked token is ended with it and counted in `revoked`. `outside` is never implied by any other field, by an admin end,
or by `Stop`.

**What revocation means.** After `ok`, the reference resolves to nothing in every using service's Worker, so each new
call with it is refused before sending (MCP `bad_credential`). It does **not** recall a call that resolved the secret
before, and it does not revoke the outside grant (an OAuth token at the authorization server) unless the request
says `outside: true` (above).

### 3.5a `grantAdmin` [new] (admin end, decision E1 of 27 December)

| | |
|---|---|
| Request | `{op: "grantAdmin"}` |
| Result | `ok {ep}`: a new admin end, transferred to the caller in the commit of the answer, added to `admins` |
| Refusals | `not_permitted` (not an admin end); `too_many_ends`: 8 admin ends live |
| Class | local; never `uncertain`; repeat: the same end |

**Hand-over.** When the party that manages Auth is replaced (for example a new Session Provider), the old admin asks
`grantAdmin`, passes the new end to its successor, then gives its own end back; Auth drops an admin end from `admins`
when its channel closes. Bound ends and pending authorizations made through the old admin are unaffected: they belong
to their holders. A holder never gives back the last admin end before handing over: an Auth with no admin end left
serves its bound ends but can make no session, revoke by principal or be stopped, until its creator's lifecycle ends
it.

### 3.6 `describe` [new] (any end)

`{op: "describe"}` → `ok {bound: bool, principal: str | null, grants: [Grant] | null, admin: bool,
credential_ttl_s: int, scopes: [{resource: str, scopes: [str], default: str}], revokes_outside: bool,
effects: Effects, ops: {<op>: {revision: str}}}`.
- `scopes` [new] (decision C6 of 27 December): **scope discovery, within the end's authority.** For a bound end, the
  resources its grants cover and, for each, the scopes the store can enforce (§3.2) within those grants, and the
  default scope. An admin end or a plain end gets `[]`. It is what the store is configured with when asked, not a
  promise: the policy may still answer `not_allowed`, and `acquireCredential` decides.
- `revokes_outside`: whether `revoke {outside: true}` can be served by this store.
- `effects` as [`tool.md`](tool.md) §4: `class` (below); `repeat_safe`: `acquireCredential`, `resolveAuthorization`,
  `revoke` through a bound end, and `refreshCredential` only where the store states its authorization server tolerates
  a reused refresh token; `supersedable: []` (every Auth call is settled by `reconcile`, so none is superseded);
  `reconcile: true` (§6); `fences: []` (the store's fence of a `call_id` is `reconcile`'s evidence, §5).
- `ops` names what this end may call. It reveals only what the end itself carries. Local, reads only.

**Class** (decision of 27 December: from the backend's real behaviour). Auth has one class, fixed at creation from
what its store states. It is `idempotent` only where the store keeps **every** outside operation under its `call_id`:
`issue`, `refresh` (the fence above), `revoke` of a named reference, the generation `upto` of a whole-principal revoke,
and the token ids of an outside revoke. A store that cannot keep one of these makes the creator fix `nonrepeatable`:
then every outside call is sent at most once, and an unknown one is settled by `reconcile` or by `happened`.

### 3.7 Settlement operations

Because Auth's class is not `read`, it answers `check_effect`, `record_resolution`, `resolver`, `reconcile` and
`unsettled` for its own calls ([`tool.md`](tool.md) §3.2) [now: `tool.py:96-97`; `reconcile`, `unsettled` new].

## 4. Capabilities

- `describe` reports the end's binding, the reference lifetime, `effects` and per-operation revisions.
- **What may differ by store:** files (`LocalVault`, the default) or OpenBao (`BaoVault`)
  [now: `credentials.py:135-245`]; which resources have secrets or OAuth clients and which scopes each can enforce;
  whether revocation reaches the outside grant.
- **Formal's request kinds:** `acquireCredential`, `resolveAuthorization` and `refreshCredential` are offered with
  Formal's result relations (an `ok` holds only for the same `(u, r, σ)`). `authenticate`, `authorize` and
  `validateDelegation` are not offered: authentication is the Session Provider's and the User executor's. `revoke` is
  operational: Formal claims no revocation, and none is claimed here beyond §3.5.

## 5. Guarantees and limits

- **No secret leaves the store** except into the using service's Worker, at the call.
- **One principal's reference never yields another principal's token; a reference never yields more than its scope.**
- **An end's grants only shrink,** and only Auth makes ends; a refresh never widens.
- **Answers in any order**, matched by end, key and request.
- **Bounds:** state within `bounds.state()`; at most 32 calls wait; [new] at most 64 bound ends made through one end
  (`too_many_ends`), at most 8 admin ends, and one pending authorization per end, resource and scope.
- **No lists,** so nothing is cut.
- **Lifetime and clean-up** [new]:
  - a binding leaves when its channel is closed (its holder gave the end back) [now]; an admin end leaves `admins`
    the same way [new];
  - a call's answer leaves when its key is released [now];
  - a pending authorization leaves when resolved, refused `authorization_denied`/`authorization_expired`, or when
    its end's channel closes;
  - a grant in the store leaves at expiry, removed by the store's sweep, and at once when revoked [new; today never
    removed, see "Gaps"]; the record that lets `reconcile` answer for a `call_id` stays until its ledger row is
    pruned ([`tool.md`](tool.md) §5);
  - nothing in flight, pending or unsettled leaves by clean-up.
- **Lifetime of Auth itself** (decision E3): it may live for the system's lifetime. Its normal ending [new]: the
  `Stop` notice through an admin end. Auth then reads no new call, answers those already read, gives every end back
  and ends. References it issued stay valid until they expire; a creator that wants them gone revokes by principal
  first. `Stop` revokes nothing at the authorization server. When the managing party changes, the admin end is handed
  over (`grantAdmin`, §3.5a) instead of replacing Auth.
- **Trust boundaries.**
  - Bindings, grants and the policy check are Auth's own state and code.
  - Whether a reference is resolved only for its resource and domain is kept by the **using service's** Worker code
    (`credentials.resolve`); that Worker reads the store directly. Every Worker configured with a domain's store is
    trusted with every secret in it.
  - A scope limit is enforced by the outside resource only where the secret itself is scoped (§3.2).

## 6. Failure and recovery, as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok Credential` | keep `cred` in state; pass it with each call to the using service |
| `ok {authorize, pending}` | show `url` to the principal (Interaction `ask` of kind `authorize`), then `resolveAuthorization {pending}` under a new key; on `authorization_pending` ask again later. Give up after a bound of your own (the Agent: 2 rounds) |
| `refused(not_allowed \| unknown_resource \| scope_unsupported \| scope_mismatch \| unbound \| not_permitted \| bad_request)` | final for this end and request |
| `refused(store_unavailable \| authorization_unavailable)` | nothing was handed out. Retry later under a new key |
| `uncertain {call_id}` | ask `reconcile {call_id}`: the store keeps every outside operation under the `call_id` that made it [new], so it answers `happened` (for an `acquireCredential` or `refreshCredential`: a grant exists; Auth revokes it, since nobody holds it; for a `revoke`: done, up to its recorded generation or token ids) or `not_happened` (nothing, and the store now refuses that `call_id`, so nothing can appear later); for a refresh whose outside step started and whose result was not written, `unknown`. A definite answer is recorded by Auth. Meanwhile the caller may ask again under a new key only for a `repeat_safe` operation (§3.6): `acquireCredential` and `resolveAuthorization` (a late first grant is harmless), a bound end's `revoke`; never a whole-principal revoke, nor a refresh where reuse is not tolerated |

The caller never closes an Auth call by "I asked again and got one": that says nothing about the first (README §5).

### 6.1 When a reference has expired or been revoked

The using service, not Auth, finds out. Its contract says which refusal means "the reference did not resolve, and
nothing was sent"; for MCP that is `refused(bad_credential)` [now: `packages/mcp/src/entelia_mcp/__init__.py:139-145`].
The caller then:

1. **Drops** the reference from its state.
2. **Renews:** `refreshCredential {cred}` [new], or `acquireCredential` with the same resource and scope, under a
   **new** key (the old key answers the old reference from the record).
3. On `ok Credential`: **sends the call again under a new key**, with the new reference. The same key with another
   `cred` of the same principal and scope is the same call (MCP, `mcp.md` §3.2) and gets the recorded answer.
4. **Only if the using service answered `refused`.** On `uncertain` the call may have run: it is settled first
   (README §5), never simply sent again.
5. **At most once per call.** A second `bad_credential` for the same call is passed up as a refusal [now, the Agent:
   `packages/agent/src/entelia_agent/tools.py:278-283`].

A using service's `refused(unauthorized)` (the outside server rejected a valid reference's token) means the call was
not done; the caller drops the reference but does not retry this call [now: `tools.py:284-285`].

## 7. Endpoint rules

- **Lending:** `session` and `derive` duplicate the caller's channel; the caller receives the new end in the commit of
  the `ok`, named under `ep`.
- **Giving back:** the holder transfers the end over itself; Auth closes the channel, and the binding and the end's
  pending authorizations go with it. Give an end back only when no call through it is open.
- **Passing on:** a bound end carries the same principal and grants to whoever receives it. To give less, `derive`
  first and pass the narrower end.
- **No end in any other answer,** except resolver ends ([`tool.md`](tool.md) §7).
- **Ending words (README §6):** `Stop` through an admin end [new] (§5). No `stop`, `close` or `dispose`.

## 8. Use with no Agent

An executor that holds a bound Auth end and an MCP end (`examples/compositions/word_count.py`, in today's dict form,
with the [new] fields):

```python
if s.due and s.access is Access.NONE:
    self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp", "scope": "use"}, "credential")
    s.access = Access.ASKED
...
def answered(self, ctx, key, call, out):
    if call.purpose == "credential":
        s.cred = out["ok"].get("cred") if "ok" in out else None   # {authorize, pending}: no cred; report it
    elif out == {"refused": "bad_credential"}:
        s.cred, s.access = None, Access.NONE                       # §6.1 steps 1-2; resend the job once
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
| `format` | `int` = 5 [new; now 4] | state format | constant |
| `domain` | `str` | trust domain; `""` is the Worker's own configuration | set at creation, never changed |
| `credential_ttl_s` | `int` | [new] reference lifetime, default 3600; [now] read from the domain's Worker configuration (`credentials.py:103`) | set at creation (decision F1) |
| `effect` | `"idempotent" \| "nonrepeatable"` | [new] the class, from the store's stated behaviour (§3.6); [now] `idempotent` always | set at creation, never changed |
| `admins` | `list[Endpoint]` | Auth's ends whose peers may `session`, `revoke` any principal, `grantAdmin`, `Stop` | set at creation [now]; [new] grown by `grantAdmin`, an entry dropped when its channel closes; at most 8 |
| `bound` | `list[Bound]` | `Bound {end, principal, grants: [Grant] \| None, made: int}` [new: `grants` for `resources`; `made`, ends derived through it] | each `end` is Auth's, its channel open; one entry per `end`; a derived entry's grants ⊆ its parent's; `made ≤ 64` |
| `pending` | `list[Pending]` | [new] `Pending {id, end, principal, resource, scope}` | `end` is in `bound`; one per `(end, resource, scope)` |
| `phase` | `OPEN \| STOPPING` | [new] | only advances |
| `record`, `work`, `low`, `resolvers`, `ledger_id`, `ledger_seq`, `answers`, `strays` | | as [`tool.md`](tool.md) Part II §1 | |
| `next_key`, `calls`, `links` | | Auth makes no calls: `calls` is always empty | |

- **No secret in any field.** `record` keeps `Credential` answers until released: references, which H_cred allows.
  The ledger keeps only digests of results (`retain_results = False`, `__init__.py:46`).
- **Initial states** [now: `init/std.auth.json`]: `domain`, `admins`, `bound` and [new] `credential_ttl_s` and the
  class (`effect`, §3.6, from the store's stated behaviour) may be set by the creator.
- **Rest:** `work` and `answers` empty, no `INTENT`. **Termination:** [new] `STOPPING`, nothing in `work` or `answers`,
  every end given back.

## 2. Handlers

The shared ones ([`tool.md`](tool.md) Part II §2). [new] `Stop` read through an admin end: enter `STOPPING`; through any
other end: stray.

## 3. Transitions and control states

`serve` [now: `tool.py:156-173`], and [new] `stopping`: `serve` without reading new calls, then give every end back and
terminate when quiet. Each activation, in order: send answers; keep what came; recover any `INTENT` (`uncertain` for
an outside operation, done again for a local one, `tool.py:360-367`); serve `work` oldest first, one commit per call;
settle the operator's resolutions; drop released results; close returned channels and drop their bindings and pending
entries (`__init__.py:78-80`).

**Local** (`session`, `derive`, `describe`, `grantAdmin`, settlement): `local()` (`__init__.py:59-76`). `session`:
guard: an admin end, `principal` a non-empty string, the caller there; duplicate; append `Bound(mine, principal,
None)`. `derive`: guard: bound, `made < 64`; append `Bound(mine, principal, asked ∩ own)`. [new] `grantAdmin`: guard:
an admin end, fewer than 8; duplicate; append the new end to `admins` in the commit of the `ok`. `describe`'s `scopes`
reads the domain's store configuration, filtered by the end's grants.

**Outside** (`acquireCredential`, `resolveAuthorization`, `refreshCredential`, `revoke`), `invoke`
(`__init__.py:82-102`, extended): binding present → grant covers `(resource, scope)` → `Allow(principal,
"credential:<resource>:<scope>")` [now `"credential:<resource>"`] → the store, with the call's `call_id`. Each failure
maps to one refusal (§3). `oauth.AuthorizationRequired` → a `Pending` appended in the same commit, `ok {authorize,
pending}`.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `admins` | Auth's ends of the creators' channels, and [new] of each `grantAdmin` | the peer, in the `ok` of `grantAdmin` [new] | the holder transfers it back (hand-over), Auth closes the channel and drops the entry; the rest at the end of `STOPPING` [new] |
| `bound[].end` | Auth's end of each bound channel | the peer, in the `ok` of `session`/`derive` | the holder transfers it back; Auth closes the channel and drops the entry and its `pending` |
| `resolvers` | resolver ends | the peer, in the `ok` of `resolver` | once all its calls are settled (`tool.py:287-293`) |

## 5. Backend contract

Auth's backends are the **credential store**, the **policy** and, for OAuth resources, the **authorization server**,
bound by the Worker's configuration per trust domain (`credentials.py:34-44`).

**Credential store** (`CredentialBackend`, `credentials.py:51-67`), [new] signatures:
- `issue(call_id, resource, principal, scope, ttl_s) → ι`: `KeyError` if unknown; `ScopeUnsupported` if no secret is
  limited to `scope`; `oauth.AuthorizationRequired(url)`; `StoreUnavailable`. The grant is written under `call_id`, with
  a new **generation** (only grows, never recurs) [new]; a `call_id` the store has fenced is refused. A grant written
  and not returned must be harmless: unguessable (≥ 96 random bits), bound to one resource, principal, scope and
  issuer, and expiring;
- `lookup(call_id) → "done" | "none" | "unknown"` [new]: for any outside operation (issue, refresh, revoke). On `none`
  it also fences `call_id` in the same store write, so no later operation with it succeeds. `unknown` only for a
  refresh whose outside step started without a written result. This is `reconcile`'s evidence;
- `scopes(resource) → [str], default` [new]: the scopes the store can enforce for a resource, for `describe`;
- `resolve(ι, resource) → secret | None`: `None` for an unknown, foreign, expired, revoked or other-resource
  reference; called **only by the using service's Worker**;
- `refresh(call_id, ι, ttl_s) → ι'` [new]: the same `(u, r, σ)`, or `AuthorizationRequired`. Kept under `call_id`:
  a repeat returns the written `ι'`; a repeat after an outside refresh started without a written result raises
  `Unknown` and sends nothing;
- `revoke(call_id, ι, outside) → (int, int)`, [new] `revoke_principal(call_id, principal, resource?, outside) → (int,
  int)`: the first execution records under `call_id` the generation `upto` (and, with `outside`, the token ids it
  revokes at the authorization server); a repeat acts only on those. `OutsideUnsupported` if `outside` cannot be
  served; `sweep()` [new] removes expired grants;
- `capabilities() → {dedup_all: bool, revokes_outside: bool, refresh_reuse_tolerated: bool}` [new]: what the store
  states about itself; the creator fixes the class and `describe` reports from it at creation;
- `secret(name)`: a Worker's own secret by name.

In README §3 terms: `KeyError`, `ScopeUnsupported` are `Rejected`; `StoreUnavailable` before a write is `NotSent`;
an unknown outcome after a write is `Unknown`, answered `uncertain` and settled by `lookup`.

**Policy** (`authz.PolicyBackend.allow`, `std/src/entelia_std/authz.py:31-32`): denies by default.

**OAuth** (`std/src/entelia_std/oauth.py`): discovery, PKCE, token refresh. The code exchange happens at the
gateway's callback and in the store, outside committed state (`docs/spec/proposals/mcp-oauth.md` §3). [new] Tokens
are kept per `(principal, resource, scope)`, and a token whose granted scope differs from the one asked is not used
for that scope (`scope_mismatch`).

**A new store is tested** by failing it before, during and after `issue`, and checking that no answer hands out a
reference that resolves to a wrong principal, resource or scope.

## 6. Worker realization

With class `idempotent` (a store that keeps every outside operation under its `call_id`, §3.6), every outside
operation is one commit, and a replay after a lost Worker repeats only what the store recorded for the `call_id`. With
`nonrepeatable`, the flow of [`tool.md`](tool.md) Part II §6 applies: intent first, sent at most once.

```
read call ─▶ [commit: work, if large] ─▶ reserve in ledger ─▶ store, with call_id ─▶ commit: record DONE, reply
```

| Worker lost | Outside | Next |
|---|---|---|
| before the reservation | none | served again |
| after the reservation, before or after the store write | perhaps a grant under `call_id` that nobody holds, or a revoke done up to its recorded `upto` | served again while the ledger allows (a revoke acts again only up to `upto`, an outside revoke only on its recorded token ids); when it says never, `uncertain {call_id}`, settled by `reconcile` (`lookup`) |
| during an OAuth refresh, after the outside request was sent | perhaps a rotated refresh token at the authorization server | the store raises `Unknown`, nothing is sent again: `uncertain {call_id}`; `reconcile` answers `unknown` |
| after `issue` of `{authorize}` | a pending OAuth authorization at the store | served again: the same `pending` if the store still keeps it |
| after the commit | — | the answer is in the record and was sent |

`session` and `derive` touch nothing outside: lost before the commit, they are done again.

## 7. Traces

**Normal.** Session Provider → `session {principal: "alice"}` through its admin end: `ok {ep: e1}`. U → `derive {}`
through `e1`: `ok {ep: e2}`. Agent → `acquireCredential {resource: "github", scope: "repo:read"}` through `e2`:
`ok {cred: "cred-3f…", resource: "github", scope: "repo:read", expires_at: …}`. MCP resolves it in its own Worker.

**Refused.** A plain duplicate `e3` of `e2` → `acquireCredential`: `refused(unbound)`. `e2` derived to
`[{resource: "drive"}]` → `acquireCredential {resource: "github"}`: `refused(not_allowed)`.

**Consent.** `acquireCredential {resource: "notion", scope: "read"}`: `ok {authorize: "https://…", pending: "p1"}`. The
user consents; the callback stores a token for `read`. `resolveAuthorization {pending: "p1"}`: `ok Credential`. Had the
user granted `read write`: `refused(scope_mismatch)`.

**Expired.** MCP answers `refused(bad_credential)`. The caller sends `refreshCredential {cred}` under a new key, gets
a new reference, and sends the MCP call once more under a new key (§6.1).

**Recovered.** The ledger says an `acquireCredential` may not run again: `uncertain {call_id: c}`. The caller asks
`reconcile {call_id: c}`: the store has a grant under `c`; Auth revokes it, records `happened`, answers
`ok {disposition: "happened"}`. The caller acquires again under a new key.

**Revoke replayed.** Admin `revoke {principal: "alice"}` runs with `upto = 41`; the Worker is lost before the commit.
Meanwhile Alice is issued generation 42. The replay of the same `call_id` revokes up to 41 only; generation 42 stays.

**Hand-over.** The old Session Provider asks `grantAdmin`: `ok {ep: a2}`; passes `a2` to the new one, then gives its
own admin end back. The new one makes sessions through `a2`; Alice's bound end is unaffected.

**Stopped.** The creator sends `Stop` through its admin end. Auth answers the calls it read, gives every end back,
ends. References issued stay valid until they expire.

## 8. [now] versus [new]

| Item | [now] | [new] |
|---|---|---|
| request | `{resource}`; every reference has scope `use` (`credentials.py:102`) | `{resource, scope?}`; references for exactly `(u, r, σ)`; `scope_unsupported` |
| result | `{cred}` | `Credential {cred, resource, scope, expires_at}` |
| policy refusal | `denied` (`__init__.py:87,90`) | `not_allowed` (A8) |
| end refusals, malformed requests | `not_allowed` for a non-admin `session`, an unbound `derive` and a bad `principal`; `unbound` for a bad `resource`; empty `principal` accepted (`__init__.py:64-73`, `84-85`) | `not_permitted`, `unbound`, `bad_request` |
| consent | `ok {authorize}`; acquire again after the callback; pending kept only in the store | `pending` in state and `resolveAuthorization`, for exactly the asked scope |
| renewal | acquire again | `refreshCredential`, never wider |
| revocation | the store can (`credentials.py:120-122`); no operation | `revoke` (bound: one own reference; admin: by principal up to a recorded generation), stated meaning; at the authorization server only with `outside: true` |
| refresh and revoke classes | — | not idempotent by assumption; fenced by the store under `call_id`; Auth's class fixed from the store's stated behaviour |
| admins | fixed at creation | `grantAdmin` hand-over |
| scope discovery | none | `describe.scopes`, within the end's grants |
| `uncertain` | closed by nobody: no evidence about the call | grants under `call_id`; `reconcile` by `lookup` with a fence |
| reference lifetime | the Worker's domain configuration | `credential_ttl_s` in state (F1), `expires_at` in the answer |
| ending | never | `Stop` through an admin end |
| grants | `resources: [str] \| null` | `grants: [{resource, scopes}] \| null` |
| `describe` | none | §3.6 |
| `mcp-oauth.md` §2 | says Auth state records pending authorizations and the Agent sees `refused(authorization_required)` | corrected to this file |

## 9. Tests that prove it

**Contract:**
- each refusal of §3, through the right and the wrong end kind, by name;
- a plain duplicate of an admin end and of a bound end carries nothing (in part: `tests/test_service_construction.py:252`);
- `derive` never widens (`test_service_construction.py:266`); `refreshCredential` returns the same
  `(u, r, σ)` and cannot change them; `resolveAuthorization` with a wider or narrower grant is `scope_mismatch`;
- two trust domains never share a reference (`test_service_construction.py:281`); one principal's reference never
  yields another's token (`tests/test_oauth.py`); a reference never yields a token of another scope;
- `revoke`: the using service refuses the next call before sending; a call already under way is not recalled; a
  replayed whole-principal revoke never ends a reference issued after its first execution; `outside` absent revokes no
  outside token, `outside: true` revokes only the recorded token ids, and on a store without it is
  `outside_unsupported`;
- `refreshCredential` replayed after a lost Worker returns the same reference, and after an outside refresh with no
  written result is `uncertain` with nothing sent again;
- `grantAdmin` gives an end that can `session`; the old admin end given back is dropped; a ninth is `too_many_ends`;
  `describe.scopes` lists nothing outside the end's grants, and nothing for a plain or admin end;
- a store without `dedup_all` cannot make an `idempotent` Auth;
- the Worker lost at each point of §6; `reconcile` after `lookup` fences a `call_id`, a late `issue` with it fails;
- the secret scan of states, payloads, ledger and logs finds no secret (`test_oauth.py`, `test_e2e.py`);
- the sweep removes expired and revoked grants, never a live one; `Stop` ends with every end given back.

**Isolation:** from Part I alone, a new executor acquires, consents, refreshes on expiry and handles `uncertain`;
bindings in another layout pass the same caller tests; a second Auth (for example one issuing from an external broker)
passes them; `word_count.py` with an Auth end given at creation (`tests/test_compositions.py`); failures handled
through §6 only.

---

## Open questions

Settled 26 December and written in above: H1 (resource and scope; references limited to `(u, r, σ)`;
`refreshCredential`, `resolveAuthorization`; expiry and revocation meaning), A1 (`reconcile` by `call_id`, never a later
success), A8 (`not_allowed`), C6 (`revoke` before production), E3 (system lifetime allowed; `Stop` defined), F1
(`credential_ttl_s` in state).

Settled 27 December and written in above: C5 (no real secret anywhere, however short-lived), C6 (`describe.scopes`
within the end's authority), C7 (`outside: true` only when asked), E1 (`grantAdmin` hand-over), and the mismatch on
refresh and whole-principal revoke (not idempotent by assumption; fenced by `call_id`, generation and token ids; class
from the store).

None open.

## Gaps found in the code

1. Malformed requests get misleading refusals: `not_allowed` for a bad `principal` (`__init__.py:72-73`), `unbound`
   for a bad `resource` (`__init__.py:84-85`); an empty `principal` is accepted (`__init__.py:72`).
2. The number of bound ends is limited only by state bytes: a holder that derives in a loop fills Auth's state and
   every caller's requests wait (`full`).
3. `LocalVault` never deletes expired grants (`credentials.py:106-118`); grants issued and never handed out wait for
   expiry and are never removed.
4. Grants are not written under a `call_id`, so an `uncertain` call cannot be settled by evidence today.
5. An OAuth reference resolves to the principal's one token for the resource, whatever scope was consented
   (`credentials.py:115-117`): no scope limit is enforced.
6. `mcp-oauth.md` §2 disagrees with the code (pending authorizations, `authorization_required`).
7. The reference lifetime comes from the Worker's domain configuration (`credentials.py:103`), so two Workers may
   issue references of different lifetimes for one Auth.
