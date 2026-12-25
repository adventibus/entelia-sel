# Open questions from the first design of the executor specifications

Collected from the thirteen specifications and their cross-review (25 December), merged and grouped. Each question names
the files that raise it and gives a recommendation. Nothing here is decided until the owner says so. Questions that need
Formal read before any design are marked **Formal**.

## A. Settling unknown effects

1. **How a repeat-safe `uncertain` is cleared** (tool, auth, workspace, sandbox). Recommendation: the caller retries under
   a new key, then records `not_happened` or `happened` for the first call with basis `repeatable` (README §5). No
   exemption from the bound, so nothing is forgotten.
2. **Read-only operations at a `nonrepeatable` Tool** (MCP `list`, Sandbox `poll`) answering `refused(unavailable)` after
   recovery, and intents per operation instead of per executor (tool, mcp, sandbox, workspace). **Formal** (T2/T3).
   Recommendation: read Formal first; until then they answer `uncertain` and are closed as in A1.
3. **Workspace effect class** (workspace, attachment). Recommendation: as the plan says: keep `idempotent`, write the
   conditional-change backend contract, measure the `nonrepeatable` form, then decide; conditional changes only where a
   system chooses them if the cost is high.
4. **`reconcile` records the resolution itself; `unsettled` listing in the shared contract** (tool). Recommendation: yes to
   both; `unsettled` lets a caller that lost a `call_id` reach its entries again.
5. **MCP JSON-RPC errors other than −32601/−32602** (mcp). Recommendation: `ok {error: true, rpc_error}` when the server
   answered; `uncertain` only when no usable answer came.
6. **The Configurator hands back a resolver for an `uncertain` step** (admin). Recommendation: yes, in its run answer
   (README §5 shape), so the operator can settle it.

7. **Name for a resolution the check does not allow** (tool). The aligned `tool.md` uses `disallowed: <why>` for
   `record_resolution`, because `not_allowed` is kept for policy refusals. Recommendation: keep `disallowed`.
8. **Auth's policy refusal `denied`** (auth). Recommendation: rename it `not_allowed`, which is the shared name for a policy refusal.

## B. Approvals

1. **Plan approvals and the input digest** (agent, interaction). Recommendation: a plan approval names operations with an
   explicit input pattern the person sees (no silent wildcard); a call outside the pattern asks again.
2. **Expiry by time; approving an input that was cut for display** (interaction). Recommendation: expiry by uses only
   until a committed time input exists; a cut input cannot be approved (the person must see all of it, or approve a
   pattern under B1).
3. **A tool changing between `list` and `invoke`** (mcp). Recommendation: `invoke` may carry `expect: <digest>`; a
   mismatch is refused `tool_changed` before sending.

## C. Narrowing and delegation

1. **MCP `narrow {tools}`; `delegation: same` that nobody checks** (mcp, agent). Recommendation: MCP `narrow` now, because
   subagent isolation depends on it; `same` is allowed only for services whose ends carry no authority of their own.
2. **How helpers ask the user** (agent). Recommendation: the parent relays: a helper's question goes to its parent, which
   asks through its own Interaction end.
3. **Sandbox execution ends vs today's one shared session Sandbox; who may `bind`** (sandbox). Recommendation: one Sandbox
   per Agent through a Provider (decided in the plan); the User Session hands out execution ends only.
4. **Scoped credentials in the attachment (S3 STS); a narrower `attach` prefix** (attachment). Recommendation: prefix now;
   scoped credentials where the backend offers them, stated in `describe`.
5. **A Workspace management end** (workspace). Recommendation: yes, for operations that affect every holder (none today).
6. **Auth `revoke`, admin hand-over; revoking a Session delegation** (auth, session). Recommendation: before production,
   not now.

## D. Discovery

1. **MCP listing form** (agent). Settled by the cross-review: MCP stays as it is; the Agent's `listing` binding carries a
   mapping rule.
2. **A target declaring its optional operations** (session). Recommendation: yes, in its package manifest
   (`session-target/v1` operations), so the Session refuses unknown ones before sending.
3. **Which right `refresh` needs** (agent). Recommendation: `converse`.

## E. Ending

1. **`Stop` sent to a target that does not end** (session). Recommendation: yes, after `close` was answered and the target
   still lives past a bound; the Agent gets a `Stop` handler.
2. **`stop` through an admin end only, or from any use end** (provider, registry). Recommendation: admin end only; a `stop`
   from a use end is a stray and is dropped (counted).
3. **Auth, Admin User and Configurator never end** (auth, admin). Recommendation: accept for the system's lifetime; state it.
4. **Giving back the end of an unregistered name** (registry). **Formal** (R-2).
5. **A lost standalone runtime; keeping the Sandbox on a Workspace switch** (sandbox, agent). Recommendation: refuse the
   command (`lost`), never invent files; dispose of the old Sandbox on a switch (plan: a new Workspace means a new Sandbox).
6. **The per-session Provider outside the withdrawal policy** (provider, admin, session). Recommendation: make it with
   `prov` from a managed Provider so it inherits the policy; until then the Configurator's `acknowledged` says so.

## F. Values read from Worker configuration

1. **`session_limits`, Model `describe`, Sandbox policy, runtimes per user** (session, model, sandbox, provider).
   Recommendation: committed in the executor's state at creation, so every Worker decides the same input the same way.
2. **Model retry default, where limits come from, fallback model, budgets per end** (model). Recommendation: a bounded
   retry (`model_retry_s`), limits from `describe`, the answer names the model that answered.

## G. Paging

1. **Cursor stability** (registry). Recommendation: a cursor is valid until the list changes; then `cursor_stale`.

## H. Auth

1. **Credential scope σ, `refreshCredential`, `resolveAuthorization`, telling the expiry** (auth). **Formal** (SEL9).
   Recommendation: compare with Formal SEL9 first.

## I. Other

- Interaction `notify` for one-way notices (interaction). Recommendation: yes, small.
- Agent: the default `apply` of `steer`; who changes system instructions at run time (agent). Recommendation: `next`;
  only the system's administrator.
- Session: a User Session without a Registry; `configure` per conversation or as a default; `createSession` as a channel
  request (session). Recommendation: Registry optional; per conversation; channel request later.
- Admin: later plans; trusting the supervisor's statements (admin). Recommendation: one plan per system; the supervisor
  is trusted as the operator's agent, stated.
- Workspace on S3: `search` and `move` (workspace). Recommendation: offered only where `describe` says so.
- Attachment: default exclusions; `direct` with conditional edits (attachment). Recommendation: `.entelia` always
  excluded; no conditional edits through `direct`.
- OpenSandbox: is lookup by our metadata enough instead of an idempotency key (sandbox). To find out in the trial.
- Images in MCP and Model content (mcp). Waits (decided earlier).
