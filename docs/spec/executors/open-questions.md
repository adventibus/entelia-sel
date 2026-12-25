# Owner decisions of 26 December (applied to the specifications)

The owner reviewed `d7203c7` and the questions below (with Formal `Tool`, `Registry`, `Auth`). These decisions now
govern; the questions still open are listed further down. Contracts are still not final:
they become final after the owner reads the specifications with these applied. Formal, Engine and the SDK execution
model do not change.

- **A1 changed:** retry safety and whether the first effect happened are separate facts; a later `ok` never settles
  the first call; a deadline or a gone process alone is no evidence (README §5, three things kept apart).
- **A2:** no per-operation effect class; one class per Tool executor, the most demanding; per-operation repeat safety
  may be published but does not change the Formal class.
- **A3:** define the exact meaning of conditional changes and verify the backends' real guarantees first, then
  measure; a plain overwrite is not assumed repeat-safe under concurrent callers.
- **A4** `reconcile` and `unsettled`: yes. **A5:** keep a JSON-RPC error apart from whether an effect is settled.
  **A6** Configurator hands back resolvers: yes. **A7** `disallowed`. **A8** `not_allowed` (Auth's `denied` renamed).
- **B1:** plan approvals with an explicit input range. **B2:** expiry by uses and by turn; time expiry later.
  **B3:** `expect` on `invoke`, stating the real guarantee (no atomic revision check unless the backend has one).
  Approvals bind to the request actually sent, after path mapping and fixed fields.
- **C1:** MCP `narrow`; `delegation: same` only under strict conditions; narrowing limits which tools, not what they
  reach; a duplicate of a narrowed end must not regain the full set; no isolation claimed that the backend does not
  enforce. **C2:** helpers ask through the parent Agent. **C3:** a Sandbox per Agent by default. **C4:** attach
  prefix; scoped credentials where the backend can. **C5:** separate Workspace management end. **C6:** Auth revoke
  and Session delegation revoke before production.
- **D1:** approved with changes: `ListingRule`/`ToolEntry` stay small (no transformation language, no declarative
  workflow); executors publish their own contract; the Agent keeps registered call data in state; optional SEL helpers
  cut repeated mapping; complex tools are their own executors; `fixed`, `operation`, `credential`, `input_field` are
  never overridden by model input; a developer using the standard Agent does not hand-write mappings for Workspace,
  Sandbox or MCP. **D2:** the manifest is reference information only. **D3:** `refresh` under `converse`.
- **E1:** `Stop` supported, not a forced kill; answer and ending are separate; leftovers reported. **E2:** Registry and
  Provider `Stop` need the management right. **E3:** living for the system's lifetime is allowed; a normal ending is
  still defined. **E4:** an unregistered end may be given back when no other name, management function or work in
  progress depends on it; ends already passed on are unaffected; no keeping retired ends until system end.
  **E5:** dispose of the owned Sandbox on a Workspace change. **E6:** Session Providers are made under the managed
  Provider tree, and later policy changes are passed down and acknowledged; a withdrawal is not complete while any
  child Provider has not applied it.
- **F1:** settings that affect execution meaning are in committed state. **F2:** bounded retries; the answer names the
  model used and the usage. **G1:** `cursor_stale` when the list changed.
- **H1:** Auth is a resource-authority executor: requests `resource + scope`; references limited to principal,
  resource and scope; refresh never widens; external authorization completes for exactly the requested scope; expiry
  and revocation have public meaning; `refreshCredential` and `resolveAuthorization` (in Formal) are specified;
  ordinary service calls are never forced through Auth.
- **Model:** if a call that may bill twice is class `read`, state exactly which outside effects are covered or excluded.
- **MCP:** a refreshed credential reference may count as the same call; a different principal or scope may not.
- **Other:** Interaction `notify` yes; `steer` default `next`, never lost when racing the final answer; system
  instructions changed at run time under a separate administrator right; Session without a Registry yes; `configure`
  per conversation; channel `createSession` later; one Admin plan first; the supervisor as an explicit trust boundary;
  S3 `search`/`move` only where supported; `.entelia` excluded by default; `direct` mounts do not overstate conditional
  guarantees under concurrency; OpenSandbox trial checks duplicate creation and recovery; images wait.

## Owner decisions of 27 December (on `ef52bac`)

- **A1** `inspected` needs a fence and evidence that decides the call's contractual effect. **A2** `superseded` only
  through the same end, same resource and scope, with the result showing the requested effect achieved, and only where
  the operation's specification says superseding is safe (README §5). **A3** Workspace class by the backend's real
  guarantees; version fences are permanent only where versions never recur.
- **B1** plan range `"any"` forbidden by default; narrow named exceptions only, never justified by repeat safety.
  **B2** a cut input is approved only after the whole input was seen. **B3** MCP `expect` applied by default to approved
  dynamic tool calls; its non-atomic limit stays stated; no re-listing for tools guaranteed not to change.
- **C1** MCP `bound` by default, `open` an explicit choice. **C2** a User Session that makes an Agent passes a separate
  admin end to the managing party, who calls `instruct` through it; user session rights and system administration are
  never mixed. **C3** Sandbox `bind` only through the management end, once. **C4** trusted-Worker filesystem limits are
  allowed, named apart from physical isolation. **C5** no real secret in commits, journal or messages, however short-lived
  (Formal `H_cred`); opaque references only. **C6** Auth scope discovery by `describe`, within the end's authority.
  **C7** OAuth token revoke at the provider only when explicitly asked. **C8** Model budgets by Provider and backend
  policy; the Agent manages its own task budget; per-end Model limits only when a shared Model needs them; no SDK budget
  system.
- **D** a manifest's optional operations are reference information; the runtime public contract decides.
- **E1** Auth admin hand-over supported. **E2** a withdrawn Interaction question lives per conversation by default.
  **E3** SEL prevents session-id reuse and handles repeated creation requests (the Engine's alias `bind()` in
  `crates/entelia-engine/src/external/exposures.rs` can re-point an alias, so it gives no such guarantee), without
  keeping every past id forever. **E4** a lost standalone runtime answers `runtime_lost`; never re-created by itself.
- **F1** `NotHere` (this Worker unfit) kept apart from `unsupported_policy` (the guarantee is known impossible).
  **F2** runtimes per user limited by the backend. **F3** no non-atomic S3 `move` in the first version. **F4** a shorter
  per-request Model wait, optional.
- **Approved:** `superseded` and `inspected` under the conditions above; dropping an unauthorised `Stop`; passing a
  bound MCP end explicitly; the Agent's `relay` and `instruct` (relay through the parent must not become the required
  common path).
- **Mismatches to fix:** agent.md II.3.5 Auth calls lack `scope`; agent.md/mcp.md ListingRule must pass `expect` to the
  call; README/agent.md digest vs credential-reference exclusion (README now: only the reference is left out);
  workspace.md filesystem versions may recur; auth.md OAuth refresh and whole-principal revoke are not idempotent by
  assumption (a replayed revoke could kill a newer credential); agent.md II.3.9 waiting for no calls in flight before a
  configuration change conflicts with dynamic binding changes.
- **Outside this folder, to update with the implementation:** `docs/spec/user-api.md` (gateway) must read the session
  alias `session.<id>-<n>` from the Session Provider's record, and `verify_assertion` must return `exp` (session.md E3).
- **Names introduced to carry out these decisions (owner to confirm):** `supersedable`, `tools_fixed`, `expect_field`,
  `wait_s`, `grantAdmin` (max 8 admin ends), `revoke {outside}`, the credential generation cap, `versions_return`,
  `admin: "separate"` / `managed`, `{any: reason}` / `any_fields`, the `relay` feature (off by default), `retired_exp`.
- **Then tidy:** Part I a public contract usable alone; Part II state, handlers, transitions, invariants, recovery;
  shared rules once in README; remove repetition, never guarantees or failure conditions. Shortening is not the goal.
  After this, no further design expansion.

**Further corrections required before the contracts are final:**
1. Sandbox `poll` is not a plain read: the first poll of a finished background command writes back to the Workspace;
   its repeat safety needs the sync and recovery steps verified.
2. On a Workspace change, the Agent's existing offers that hold the old Workspace's end must change too; define how
   bindings, tool revisions, context sources and approvals are invalidated together.
3. Attachment shows the real trust boundary: a holder's Worker that can reach the whole storage and keeps to its
   promise by its own code is not storage-enforced isolation.
4. Lifetimes: e.g. the Session Provider keeping every session record forever; every executor needs a lifetime and
   clean-up policy for long normal use.

Priorities: (1) outside effects and recovery; (2) core executors' public contracts; (3) authority, delegation and
resource isolation; (4) the Agent's dynamic tools and context; (5) short, clear SDK examples for outside developers.
Internal design precise; outside interfaces small. Document length is not the standard.

---

# Open questions still open

Collected from the "Open questions" section of each specification after the 26 December decisions were applied,
deduplicated and grouped. Each names the files that raise it. Nothing here is decided until the owner says so.
`registry.md` and `admin.md` have none left.

## A. Unknown effects

1. **`inspected` only while fenced** (tool). Or also without a fence, for operations whose late landing is harmless?
2. **`superseded` across ends** (tool, agent). `by` must be a call of the same end, so a holder of only a resolver
   cannot supersede. Right, or may `by` name another end's call with the same request?
3. **Workspace default class** (workspace, attachment). Chosen after the backends are verified and `nonrepeatable`
   measured; should plain writes on a backend that accepts a key be `deduplicated`, with the `call_id` tag checked?

## B. Approvals

1. **`"any"` in a plan `range`** (agent, interaction). Allowed for every field (shown), or refused for an operation
   that is not `repeat_safe`?
2. **A cut input** (interaction; the Agent never sends one, `agent.md` II.3.5). May the presenter fetch the whole
   input, or is a cut input never approvable (approve a plan `range` instead)?
3. **`expect` cost** (mcp, agent). One more `tools/list` per call: on every approved call, or only where the server is
   known to change tools?

## C. Authority, delegation and isolation

1. **MCP `open` or `bound` by default** (mcp, agent, registry). A `bound` server is never found by name; is `open`
   (with `same` under its strict condition) acceptable for servers that reach nothing?
2. **How an `admin` end reaches a session's Agent** (agent, session). Handed to the Admin User at the session's
   creation, or system instructions of session Agents change only through the target's `init`?
3. **Who may `bind` a Sandbox** (sandbox). Only through the management end (this design), or only an already-bound
   creation (`ws` in the initial state), as Formal's transfer after handover suggests?
4. **Scoped credentials beyond S3** (attachment). Is `enforced: holder` acceptable on a filesystem in production, or
   must the holder's storage access run in an isolated helper that sees only the prefix?
5. **A credential in a commit** (attachment). A short-lived credential in the committed attachment answer, or fetched
   out of band by the holder's Worker with a committed reference?
6. **Auth scopes per store** (auth). Should `describe` list per resource which scopes the store can enforce?
7. **Revoking the outside grant** (auth). Should `revoke` by principal also revoke OAuth tokens at the authorization
   server where it can?
8. **Per-end Model budgets** (model). Bound to an end, like a Workspace scope, or a Provider policy only?

## D. Discovery

1. **A target's optional operations** (session). Declared in its package manifest (`session-target/v1` operations),
   so a client can hide what will be refused?

## E. Ending and lifetime

1. **Auth admin hand-over** (auth). When the Session Provider is replaced: a `grantAdmin`-like hand-over, or a new
   Auth?
2. **Withdrawn questions over a long life** (interaction). An Interaction per conversation, or a principal's
   "withdrawn" answer submitted for each?
3. **A retired session id** (session). Does the Engine refuse a second `session.<id>` alias, or does `SP` need another
   guard than keeping every id?
4. **A lost standalone runtime** (sandbox). Refuse the command (this design), or run it on a new empty runtime and
   report `found: recreated, files: lost`?

## F. Backends and limits

1. **Policy check at setup** (sandbox). A Worker that cannot enforce the committed policy answers nothing
   (`NotHere`); is that the intended "refused at setup"?
2. **Runtimes per user** (provider, sandbox). Counted by the backend (recommended) or by the Provider as an optional
   `limit` in a policy?
3. **`move` on S3** (workspace). Offer a non-atomic copy then delete with a stated partial result?
4. **A shorter wait per Model request** (model). May a caller ask for less than `retry_s`, putting the wait in the
   call's identity?
