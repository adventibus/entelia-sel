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
- **Mismatches to fix** (section numbers as of `ef52bac`)**:** agent.md II.3.5 Auth calls lack `scope`; agent.md/mcp.md ListingRule must pass `expect` to the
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

## Owner direction of 27 December (implementation standard, on `dc36963`)

- SEL standardizes interactions, not implementations; Part I is a protocol (OpenAPI-like), Part II is SEL's reference
  implementation; protocol conformance tests and implementation tests are separate (README §0).
- Every Part II is written in the order of README §8: contracts provided and required → message inventory → state
  schema (every field and record) → complete handler table → each state function's ten items → backend interface →
  lifetime → traces → gaps → tests. Execution rules in README §8a (handlers digest, state functions act; one state
  function per activation, several commits allowed; nothing in Worker memory; every message kind has a policy, every
  defer has a condition).
- Agent: keep the seven control states; simplify `tend()` (helpers for pure work, sends and decisions in state
  functions); bindings by id with `active_bindings` so old calls keep old bindings; source generations, not binding
  revision, decide staleness; CLOSING table separating "turn ended" from "effects settled"; Skills discovery, loading
  and invalidation as transitions over Workspace `list`/`search`/`read` (Workspace knows nothing of Skills); context
  building a pure function with stated composition order and inspection of the real Model input; project instructions
  never widen authority; Sandbox logical vs physical lifetime; subagents are Agents driven by `task`, `message`,
  `steer`, `inspect`, `stop`, `close`; features enabled by setting + endpoint + state condition, plain Python; ToolEntry
  stays name, description, endpoint, operation, input_schema, revision (+ approval and limited argument mapping); the
  same Agent expresses Chat, Coding, MCP automation, multi-subagent and Edge configurations.
- Model, MCP, Auth: reusing `ToolService` is allowed, but each spec states its own handlers and transitions.
- Session/Agent: received ends are recorded by handlers; transfer and notices are done by state functions.
- Code gap: `keyed.py`'s fallback defers known but unhandled messages with no condition; they can block closing.
- Order of implementation: guidelines → Tool/effects → Model, Workspace, Auth, Interaction → Sandbox, MCP → Registry,
  Provider, Session, Admin → Agent → outside-developer examples; each step done only when design, code and tests agree;
  Agent is the reference case for judging every service contract from the start. No SDK change found necessary.

## Owner decisions of 28 December (the 25 questions on `a9419e5`)

Accepting `Stop`, actually ending, and every outside resource being cleaned up are three different facts. A time limit
never shows that an effect did not happen; a limit that needs real time uses a stated time policy. No new shared
protocol or SDK feature. [v0.1: the time comes from a Wait or a waiting state (`timing.md`, README §8b), no longer from
`RetryLater` rests.]

- **A1** Model and MCP accept `Stop` only through the management end fixed at creation. **A2** Auth while stopping:
  `refused(ending)`; looking up recorded results and settling effects stay allowed. **A3** Interaction while stopping:
  a new `ask` is not shown; `refused(ending)`. **A4** no endless wait for a helper: a bounded number of `close` attempts
  (timed by a stated policy, README §8b), then the helper is reported in `leftovers`, its duties and ends are
  handed over or given back lawfully, and the Agent ends only if it carries no unsettled duty itself. **A5** a stopping
  Configurator only finishes changes already in progress, safely. **A6** a Configurator may be stopped before `run`
  through the management end fixed at creation. **A7** resources left by a failed session creation have their own
  explicit bound. **A8** a session's ending result goes in `cleanup_required` and in the conversation record that can be
  looked up.
- **B1** Auth ending: settle what the store's evidence can settle first; hand the rest to the operator. **B2** Workspace
  `close` with many entries: one final answer with `more`; the rest is taken by the existing listing (`unsettled`); the
  Workspace does not end until the rest is handed over. No multi-answer `close`. **B3** a one-shot task answers only
  after its effects are settled or lawfully handed over. **B4 (correction)** giving resolver ends back to a Tool is not
  a hand-over of the duty: if the heir is gone, hand over to the stated managing party; with no one to take it, the
  entries stay unsettled and the Agent does not end. A ledger record is not responsibility. **B5** `close` during a
  task: the resolvers go to the task's caller by default. **B6** a refused Sandbox `bind`: the Workspace end goes back
  to the requester that sent it.
- **C1** an explicit `no_room` answer for the Admin User. Rejections are not stored without bound: the outside input API
  or gateway limits admission; an accepted request has room for its result reserved. No SDK queue. **C2** Configurator
  `status` and `lock` have a maximum size and page large lists (README §7).
- **D1** a bound MCP's `describe` through an unbound end stays `unbound`; Registry metadata is not access. **D2** type
  information that affects meaning is judged from committed state: a defined type is served; a Worker without its code
  answers `NotHere`; a type outside the approved package set is refused by contract. **D3 (correction)** a child Provider
  refusing a policy change: record the refusing Provider and its applied version; apply what can be applied above; answer
  `ok` with the partial state and the Providers not applied (never `refused` once something applied); support an
  explicit retry or a managed detachment; a withdrawal is complete only when every child applied it or was lawfully cut
  off; ends already passed to a child are not claimed to lose authority at once. **D4** keep the credential reference
  without a holder id, provided scope, expiry, resource and the trusted Worker set are checked and the deployment's trust
  zone is stated; never described as holder-only isolation.
- **E1** single Skills can be disabled: a per-Skill policy in the Agent's committed state, changed by `configure`, the
  Agent's own context policy (not a Workspace or Skills-executor feature); it applies from the next inference. **E2** the
  logical Sandbox is connected when the feature takes effect; the physical runtime on the first `run`/`start`, reused,
  suspended or disposed by policy (approved). **E3** plan approval is optional, never a required step: the Model asks for
  a bounded plan through an Agent built-in tool; the Agent records the candidate; a state function sends `ask`; a handler
  records the answer; each later tool call is compared with the approved range. Never triggered just because an input is
  large; no shared Plan standard. **E4** names approved: `inspect` parts `input`, `skills`, `helpers`; `agent__task`,
  `agent__start`, `agent__message`, `agent__steer`, `agent__inspect`, `agent__stop`, `agent__close`; the explicit limits
  on Skills listed, loaded and ends held. `agent__` is the official General Agent's tool namespace toward its Model, not
  an SEL-wide standard; a registered tool clashing with it is handled explicitly.
- **F** `prefix: null` allowed for an upload whose scope no longer exists; an upload id is an identifier for management,
  never authority.
- **Final review** (next): only these points: Part I vs reference implementation kept apart; every handler states how it
  turns input into state; every state function keeps the SDK activation meaning; every defer has a real condition;
  ending and hand-over rules do not contradict; every state and resource has a valid lifetime and size bound; no needless
  intermediate executor or shared protocol; the Agent is built from independent service contracts. Focus: Provider
  partial application, the Agent's ending hand-over, Admin input admission.

- **Names and numbers introduced to carry out the 28 December decisions (owner to confirm):** agent.md `handover`
  notice, `agent__plan`, `skill__load`, `reserved_name`, `disabled_skills`; helper `close` waits 60/300/900 s; resolver
  retries from 60 s doubling to 1 h. model.md/mcp.md/admin.md `manage` end. auth.md `ending_check`, 5 store-lookup
  rounds 30–300 s. session.md `acknowledge` input, `keep_held` 16, `keep_created_total` 1,024. registry.md `approve`,
  `not_approved`. admin.md 64-entry `notes` ring. provider.md `ok {complete, not_applied}`, `lagging_below`, `retry`,
  `detach`. Outside this folder: `docs/spec/user-api.md` needs an `acknowledge` route; the supervisor relays `approve`
  to Root.
- **Final review (28 December):** eight points checked; four breaks found (Agent last-answer hand-over, Provider
  `changes` trim, Session total cap, Admin reserved room) and fixed; code references moved out of every Part I.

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

## Owner decisions of 26 December (final)

**The executor contracts in this folder are final for implementation.** The owner approved the names introduced to
carry out the 28 December decisions: `handover`, `agent__plan`, `skill__load`, `reserved_name`, `disabled_skills`,
the `manage` end, `ending_check`, `acknowledge`, `approve` / `not_approved`, the notes ring, and `complete`,
`not_applied`, `lagging_below`, `retry`, `detach`. Approved numbers: resolver retry 60 s doubling to at most 1 h;
Auth 5 store lookups; Session `keep_held` 16 and `keep_created_total` 1,024; Admin notes 64; helper `close` waits
10 s, 30 s, 60 s. Applied as follows:

0. **Policy numbers are defaults** (README §8a): every such number is a reference-implementation policy default, not
   a protocol constant; values that affect execution are committed state (agent.md `settings.timing`, auth.md
   `end_lookups` / `end_wait_s`, session.md and admin.md `limits`, mcp.md `timeout_s`). `agent__plan` and
   `skill__load` are tools the official General Agent offers its Model, not SEL protocol (agent.md I.1.4).
1. **provider.md `complete`** counts only Providers below that applied the change or were lawfully detached (cut off,
   the detach finished); a refused, silent or detaching one keeps it `false`. Accepting `detach` or sending `Stop` is
   not revocation (§4.3, §4.3b, `pass_on`).
2. **session.md `keep_held`:** the failure clean-up room is reserved when a creation is accepted
   (`held_count + held_reserved ≤ keep_held`), so held records never exceed 16 even if every creation in progress
   fails. `keep_created_total` (1,024) caps `created` records only, not all session records (§9).
3. **agent.md hand-over:** the duty goes only to a party designated at creation (the creation parameter `handover`:
   `"creator"`, or `"separate"` with a dedicated handover end), never automatically to the holder of the `admin` end.
   With none designated, the entries stay and the Agent does not end (I.3.1, I.8.2, C13).
4. **auth.md `ending_check`:** unsettled calls are never left only in a Worker log; they stay in committed state
   (`ending_check.operator`), Auth does not end while one is left, and its admin end lists them by `unsettled` and
   settles them by `record_resolution`. The lookup policy is exact: 5 attempts, 4 waits (30, 60, 120, 240 s).
5. **admin.md notes ring:** the 64 bound holds over all inputs to that Admin User from all clients; an unread note is
   never overwritten: with 64 unread notes, the input API refuses new inputs at admission (§4.1).

The "owner to confirm" list under the 28 December decisions above is settled by this section.

---

# Open questions still open

Collected from the "Open questions" and "Gaps found in the code" sections of all 13 specifications after the last fix
rounds, deduplicated and grouped by topic, plus two questions raised in review reports. Each names the files that
raise it and the interim design the specification states. Nothing here is decided until the owner says so. `tool.md`
has no open question left.

## A. Ending and stopping

1. **`Stop` to a Model or an MCP executor** (model, mcp). Part I: no ending word; README §6 makes `Stop` the generic
   request to end, and a session's `U` waits for each child it stopped. Interim: read and ignored (M8, X10), so it no
   longer blocks the channel but does not end the executor. Accept `Stop` from the creator?
2. **A call sent to Auth after `Stop`** (auth). Interim: read and answered `refused(ending)` ([new] in Auth's Part I,
   the name Workspace and the Configurator use); repeats and settlement still served until the give-back. Confirm the
   name `ending`, and that settlement stays served until the give-back.
3. **An `ask` read after `stop`** (interaction). Interim (Part I §8, §5.2 (d)): shown and withdrawn at once, asker gets
   `uncertain`. Keep, or refuse it unshown, which needs a new Part I refusal (`withdrawn` means the asker withdrew)?
4. **A helper that never answers `close`** (agent). Interim: the parent waits for ever (holding no Worker, shown in
   `inspect`). Or give the helper's end back and end, reporting it in `leftovers`?
5. **Changes while the Configurator ends** (admin). Interim (§8, B.4): after `Stop`, `advance` of a switch in
   `fencing` or `activating` and `acknowledged` are still taken; every other change is `ending`. The contract, or
   should `Stop` be refused until no switch is fenced?
6. **Stopping an idle Configurator** (admin). Before `run` there is no run end, so no `Stop` is accepted. No interim:
   stop through any end then, or never end before a run?
7. **A failed session creation's end calls** (session). Interim: an `end` call answered `uncertain` or never answered
   keeps the failed record (and the end) for ever, shown in the published record. Is that enough, or does such a
   record count against a bound that refuses new sessions?
8. **`ended` without a conversation** (session). `U` knows the conversation by the channel; `end` was already answered
   `stopping`. No interim: a stopped target's `leftovers` in a later `end`'s `cleanup_required`, or only in the
   published conversation record?

## B. Unsettled effects at the end of work

1. **Unsettled calls at Auth's `Stop`** (auth). Interim: `stopping` gives every end back; `UNCERTAIN` calls stay in
   the ledger for the operator and callers lose `reconcile` through Auth. Reconcile each by the store's `lookup` first
   and report those still `unknown` (README §6)?
2. **`close` with more unsettled entries than one answer holds** (workspace). README §5's `more: true` leaves the rest
   with the answerer, but the Workspace then ends. No interim: refuse `close` (`unresolved_effects`) until the rest
   fits, or several `close` answers before ending?
3. **The `once` task's answer** (agent). Interim: only when every effect is settled or handed over (as [now]). Or the
   text at the turn's end and the resolvers later by `unresolved`?
4. **The heir goes away before taking the rest** (agent). Interim: after `more: true` the Agent waits in `CLOSING`;
   if the heir's channel closes first, every resolver end still held goes back to its Tool (ledgers keep the entries)
   and the Agent ends. Or should the rest go elsewhere (the owner end, an `ended` notice)?
5. **`close` or `Stop` while a `task` runs** (agent). Interim: resolvers go with the `task`'s answer; the `close`
   answer and `ended` name the same `unknown` without resolvers, `heir` is the `task`'s end. Or should the `close`
   (the owner) get them?
6. **The Workspace end sent with a refused `bind`** (sandbox; refused before any `attach`: `not_bindable`,
   `not_permitted`, `standalone`, §4.2). Interim: given back over itself (the caller's end) at once, as for
   `not_attachable`, so no end is left in no field. Confirm, or choose another disposal.

## C. Bounds and sizes

1. **An Admin input with no room** (admin). Interim (A.3, A.4): at most 256 keys held; an order beyond is not taken,
   nothing recorded, counted in `refused`; `forget` and `end` always taken. Is the count enough, or record a refusal
   (a new name, `no_room`)?
2. **`status` and `lock` sizes** (admin). Neither is bounded or paged (README §7). No interim: page them, cut them with
   a stated mark, or state a maximum plan and lock size?

## D. Authority, discovery and committed state

1. **`describe` through a plain end of a `bound` MCP executor** (mcp). Interim: `unbound` (X1), following Part I.
   Should `describe` answer through it, so a holder from a Registry learns the executor is `bound`?
2. **A type judged by the Worker's package set** (registry II.7, provider II.6). Interim: the serving Worker's
   packages decide "type known here", so two Workers may judge differently. Take it from committed state (for example
   the Configurator's lock), or accept the package set as a trust boundary?
3. **A Provider below that refuses a change** (provider, P9). Interim: recorded in `refused_by`, not resent until the
   next applied change, the admin's answer waits (a lagging `subs` version in `policy`), `passing` bounded at 32; a
   `Stop` also waits. Or answer the admin naming the refusing Provider (a new refusal or field), and may `Stop` end a
   Provider whose changes are refused below?
4. **Whether a credential reference must name its holder** (attachment §4.2). Interim: the issuer mints it alone,
   sealed with its key; the credential service redeems it for any Worker identity the deployment admits as a holder's
   host, for exactly its scope and until `expires`.

## E. Agent configuration, behaviour and names

1. **Disabling one Skill** (agent). Interim: Skills excluded only by the `skills` feature. A per-Skill list in the
   settings (a new `configure` field)?
2. **When the logical Sandbox is made** (agent). Interim: when `sandbox` is first effective, so its tools can be
   shown; the runtime still starts at the first command. Or only at the Model's first command call?
3. **When a plan approval is asked** (agent). Interim: never; `ask {kind: plan}` is not sent, so a request too large
   for one question is `refused(not_approved: too_long)`. Which trigger (the Model through a tool, the owner, size)?
4. **Names to confirm** (agent): `inspect` part `input` and its fields, `skills` and `helpers` in `inspect`, the Model
   tools `agent__task`, `agent__start`, `agent__message`, `agent__steer`, `agent__inspect`, `agent__stop`,
   `agent__close`, and the limits `Skills listed`, `Skills loaded` and `ends to the Agent`.

## F. Part I field shapes

1. **`uploads` of a scope nobody holds any more** (workspace). Staging directories are named by a hash of the prefix
   (`ws/parts.py:68-69`). Interim: `prefix: null` for such an upload. Allow `null` in Part I, or stage under a
   readable name?

## Code gaps found by the rewrite

Shared:
- `std/keyed.py:187-191`: every well-formed message without a handler (`Stop`, `withdraw`, `env`, `member`, …) is deferred with no condition and blocks closing its channel (`:272-273`); raised in every spec on `Service` (admin, agent, auth, interaction, mcp, model, provider, registry, sandbox, session, tool, workspace); each adds a consuming row.

Admin and Configurator:
- `tools/packages/src/entelia_packages/engine.py:145-160`: Admin `results` and `ends` unbounded; every supervisor command adds a fresh key.
- `admin.py:59-62`: a malformed order with a valid key leaves no result; the tool waits until its timeout.
- `admin.py:73`: the Admin User has no control field, so no state in which it can end.
- `admin.py:49-62`: Admin inputs taken with no room check; a flood can push the state past `bounds.service`.
- `configurator.py:327-339`: every Configurator operation through any end; no end checked for changes.
- `configurator.py` (no keyed record): a repeated change is decided again (`stale_generation`, `not_locked`).
- `configurator.py:375`: an `uncertain` step is `failed`, like a refused one; it hands nothing back.
- `configurator.py:351`: changes before `run` are overwritten when `run` replaces the lock.
- `configurator.py:237`: `in_plan` is a substring test (`std.ui` matches `std.uix`).
- `configurator.py` (`changes`, `policy.log`): unbounded.
- `configurator.py:341-347`: a refused `run` keeps Root's admin end, named in no field.
- `configurator.py:453-456`: `answer_run` keeps `ends` for ever when the run's caller is gone.
- `configurator.py:331-339`: `status` and `lock` answers recorded unbounded.

Agent:
- `agent.py:98`: any end that can send may `message`, `stop` or `close` the Agent; no `Stop` handler (`:98-112`).
- `agent.py:214`: the tool table is rebuilt when the Model's answer is read; a schema changed during inference applies silently.
- `harness.py:63`: approval matched by tool name; the approved input not checked again. [Checked at `d0172a4`: decisions come from `choice`; `tools.py` no longer exists.]
- `tools.py:96`, `:98`, `harness.py:179`: MCP and Interaction have code paths of their own.
- `context.py:59`: archive and working files share one binding.
- `harness.py:199`: helpers receive every MCP service as a plain duplicate.
- `discovery.py:134`: discovery answers carry no generation; an older listing overwrites a newer one.
- `effects.py:133-137`: the unknown-effect field is `uncertain` with a count in `more`.
- `discovery.py:57-63`: an unexpected `env` is deferred with no condition.
- `std/keyed.py:161`: a repeat after its answer is served again; a repeated `task` runs twice.
- `context.py:70-75`: an archive write that landed but was answered `uncertain` is refused `exists` on resend; compaction stops for good.
- `tools.py:302-304`: a refused cancel of a started command is dropped with no leftover.
- `agent.py:346`, `children.py:38`: `CLOSING` waits for every child with nothing reported.
- `discovery.py:145-162`: a Skill's index entry is never invalidated; a loaded body has no version.
- `agent.py:220-232`: `tend` sends from helpers in every phase, outside the state functions.

Attachment:
- `sb/attachment.py:1-62`, `:184-205`, `:280-290`: the holder duplicates the issuer's configuration, identity entry, lock and private-folder rule.
- `sb/attachment.py:108-119`: `FsScope.write` and `FsScope.delete` are unconditional and take no lock.
- `sb/attachment.py:376-378`: one-shot `materialize` filters `.entelia` differently from the manifest path.
- `sb/attachment.py:54`, `:305-315`: storage identity checked once per process; a swapped storage is not noticed.

Auth:
- `auth/__init__.py:42`, `:78-80`: an admin end given back is never closed (`keyed.py:277-279`).
- `auth/__init__.py:72-73`, `:84-85`: misleading refusals for a bad `principal` or `resource`; an empty `principal` accepted.
- `auth/__init__.py` (bound ends): limited only by state bytes; a holder deriving in a loop makes every caller wait (`full`).
- `credentials.py:106-118`: `LocalVault` never deletes expired grants.
- `credentials.py` (grants): not written under a `call_id`; an `uncertain` call cannot be settled by evidence.
- `credentials.py:115-117`: an OAuth reference resolves to the principal's one token whatever scope was consented.
- `mcp-oauth.md` §2: disagrees with the code (pending authorizations, `authorization_required`).
- `credentials.py:103`: reference lifetime from the Worker's configuration; two Workers may differ.

Interaction:
- `std/record.py:106`, `ui/__init__.py:126`: a repeated pending `ask` is answered `uncertain`, then the real answer comes as a second reply.
- `ui/__init__.py:90`: a response's answer not size-checked and kept twice.
- `ui/__init__.py:112-113`: a `stop` from a non-parent end deferred for ever.
- ~~`harness.py:130`: decisions read from free text by the Agent.~~ Closed at `d0172a4`: `on_approve`, `on_plan`, `on_authorize` read `choice` only.
- `tools.py:160-165`, `:242-244`: approval not bound to endpoint, revision or scope; a plan approval holds by tool name for the turn.
- `ui/__init__.py:93`: `not_admitted {why: "withdrawn"}` cannot occur.
- `ui/__init__.py:136-141`, `:167-178`: an `ask` read while stopping is shown and withdrawn in the same activation (current design; A.3).
- `ui/__init__.py:73-94`: several `respond`s on one ι make one notice each, unbounded.

MCP:
- `mcp/__init__.py:131`: `tools/list` pagination ignored; tools after the first page missing.
- `mcp/__init__.py:153-155`: non-text parts become `null`; `structuredContent` hidden when text exists.
- `client.py:91-92`: a stdio command that cannot start answers `uncertain` or `program_error` though nothing was sent.
- `http.py:85-86`, `mcp/__init__.py:151-152`: a connect error before sending is `refused(tool_error)`, like a tool failure.
- `mcp/__init__.py:146-148`: `invoke` does not check `operation` and `input` types.
- `mcp/__init__.py:118-119`: a same-key call with another principal's reference taken as the same call.
- `backend.py:10-12`: the credentials comment does not match the code.

Model:
- `model.md` §II.3: the retry bound has no committed start time, so each Worker restarts it (fix: `Retry.since`).
- `protocol.py:30-39`: `request_error` ignores fields beyond `text`; a `tool` message's `content` unchecked.
- `model/__init__.py:110-112`: the request schema is checked after the intent; an invalid request is reserved in the ledger.
- `claude.py:80-87`, `chat_completions.py:169-170`: an unreadable answer after 200 is `refused` for every class.
- `targets.py:32-35`: 429 retried for ever.
- `claude.py:96-97`: the anthropic driver may be answered by a fallback model silently.
- `claude.py:70-71`: `temperature` on an anthropic target can never answer `ok`; not refused at creation.
- `chat_completions.py:141-142`: streamed `openai-compatible` inferences do not ask for usage.

Provider:
- `session/provider.py:228`: the session's own `agents` Provider is outside the withdrawal policy (P7).
- `provider.py:185-186`: a `Stop` from a non-parent end deferred with no condition.
- `provider.py:80`: `changes` grows for the Provider's life.
- `provider.py:171-175`, `:259-262`: a Provider below that refuses a change is asked again at once, for ever.
- `provider.py:241-250`: each child's spawn end held, named in no field, unbounded by any stated limit.
- `provider.py` (`made`): counts children; read only by tests.
- `provider.py` (II.6): `prov` judged by the Worker's package set (D.2).

Registry:
- `registry.py:302-307`: `programs.md` §2.3 says `register` takes `mode?`; the code does not.
- `registry.py:252`: `list` cuts a large listing into text that cannot be continued.
- `registry.py:175-176`: a `Stop` from a non-admin end deferred with no condition.
- `registry.py:192-193`: an `offer` from a non-migration end deferred with no condition.
- `registry.py:315`: `retired` ends never released while the Registry lives.
- `registry.py:179-186`: `member` taken from any end; `migrateOut` could transfer an entered end.
- `registry.py` (II.7): `create` judged by the Worker's package set (D.2).

Sandbox:
- `sb/__init__.py:261-267`, `:248-249`: `poll`, `cancel`, `dispose`, `status` check no caller.
- `sb/runtimes.py:414`, `sb/__init__.py:143-150`: a timed-out container CLI is `ok` exit -1, then write-back while the command may run.
- `sb/runtimes.py:85-86`: a command that could not start is `ok` exit -1.
- `sb/__init__.py:192`: `unreachable` needs the runtime disposed; an undisposed Sandbox never ends.
- `sb/__init__.py:227-228`: a refused `bind` keeps the transferred Workspace end; the Sandbox can never end (B.6).
- `sb/__init__.py:142-147`: `cancel` (and `poll` in `r`) asks for an attachment first; a silent Workspace blocks cancel.
- `sb/__init__.py` (`attaching`): a job whose `attach` is never answered (Workspace channel closed) waits for ever.
- `sandbox-runtime-lifecycle.md` §5.2: the runtime root is the Worker's local disk; another host cannot see started runs.
- `sb/attachment.py:234-240`: `write_back` on S3 reads each whole object though the ETag is known.
- `sb/runtimes.py` (`process` driver): runs as the Worker's user with the whole host filesystem; `r` not enforced.

Session:
- `session/provider.py:165-171`: a failed session's ends and a late answer's end stay owned and unnamed; a provisioned Sandbox never disposed.
- `session/provider.py:149-152`: `SP` keeps every session record.
- `user.py:819-823`: a running `task` cannot be stopped, steered or inspected.
- `user.py:496-497`, `:623`: `close` answered by anything marks `closed`; a target that stays blocks `end`; no `Stop` sent.
- `user.py:512-513`: `refused("result_too_large")` after a dispatch says nothing changed.
- `lanes.py:61`, `user.py:227`, `:419`, `:722`: handlers depend on the Worker's `session_limits` and policy.
- `user.py:497`, `:401`: `U` keeps every closed conversation; a delegation cannot be revoked.
- `lanes.py:29`, `client.py:22`: `CONTROL` defined twice.
- `user.py:463-468`: a returned `Respond` may stay unread while ι is given back; the prompt is never withdrawn (to verify).
- `user.py:612`: `end` calls the state function `serve` as a helper.

Tool:
- `effects.py:693-699`: `record_resolution` trusts the caller's `basis` and disposition.
- `effects.py:718-723`: `check` allows `not_happened` on a passed deadline or a gone process alone.
- `effects.py:691-692`, `:716-717`: `check_effect` does not validate `disposition`.
- `tool.py:202`: the 64 bound checked only in `serve_once`.
- `tool.py:358`: `idempotent` answers `refused(program_error)` after attempts that may have landed.
- `record.py:107`, `bounds.py:151-173`: a repeat on an `INTENT` entry and a cut `uncertain` answer lose the `call_id`.
- (no file): no standard executor implements `reconcile`.

Workspace:
- `ws/__init__.py:105-106`: `refused(unavailable)` after a write or delete that may have landed.
- `std/tool.py:337-358`: other change exceptions retried, then `refused(program_error)` though an attempt may have landed.
- `ws/s3.py:193-201`: S3 `delete` is `stat` then `delete_object`; a file replaced in between is deleted.
- `ws/s3.py:82`: the S3 client retries a timed-out PUT up to 3 times.
- `ws/s3.py:109-121`: S3 `read` size from a `stat`, bytes from a later GET.
- (package description, no line): omits `narrow`, `derive`, `attach` and the parts operations.
- `ws/__init__.py:65-67`: no invariant forbids two `scopes` entries for one end; the first wins.
- `ws/__init__.py:41`: class `idempotent` though paths are shared; a repeated plain write can overwrite a later one.
- `ws/storage.py:93-95`: the filesystem version can recur.
- `ws/parts.py:236-262`: abandoned uploads removed by a daemon thread outside any activation.

## Owner review of 26 December: one logical step per activation

Applied: README §8a "One responsibility per state function; no big transition"; every executor's Part II re-split into
specialised states (selectors start no request; shared bookkeeping runs in every state and starts no request; pending
records wanted → asked → ready | failed). Each Agent has its own Sandbox by default (programs.md §10).

New policy defaults to confirm (agent.md): a call unanswered after 10 min stops being waited for (a read fails, an
inference ends the turn `failed`, a tool call goes late with `no_answer` and its effect stays unsettled; a call that
may have an effect is never ended by time); a question unanswered after 10 min is withdrawn and taken as a denial; a
helper's task or message has 1 h; an unanswered Sandbox `dispose` follows the helper `close` give-up (3 sends, then
handed over).

## Phase 0 (v0.1 design, 28 December): questions for the owner

1. Auth gets a standing operator admin end (`bootstrap:run:admin:auth`), so the operator can settle Auth's
   uncertain calls at any time, not only while Auth ends (`admin.md`, `auth.md`).
2. Provider hands a `manage` child's management end to the caller (`ok {ep, manage}`): `complete`, `detach` and
   clean-up never read it. A Part I change (`provider.md`).
3. Local and bwrap `dispose` answer `ok {confirmed: false}`: these backends cannot prove that every process ended,
   and `describe` says so (`sandbox.md`).
4. Model thinking blocks with tools: carried as an opaque part, or thinking off when a request has tools. To be
   decided on the real-model run (`model.md`).
5. Where `std.wait` lives: `packages/core` (proposed) or `std` (`timing.md`).
6. The same key with another request is the shared `refused(conflict)` everywhere, not a new `key_conflict`.
