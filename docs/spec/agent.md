# The General Agent: construction (production.md B0)

Status: **approved 2026-12-12, implemented (B1–B5)** in `packages/agent` (`__init__.py`: state,
base graph, invariants; `subgraphs.py`: the fragments; `harness.py`: the pure harness) and
`packages/session` (U's conversations). Where implementing changed the approved text, the change
and its reason are marked **(as built)**.

`std.agent` is a Standard Program `P = (S, D, Init, T, H)` (Core C9) meeting SEL13 (A1–A3) and
SEL14 (purity). This document is its construction: control, durable data, initial states,
admission, handlers, transitions, rest, invariants and a refinement projection onto a base graph,
composed of subgraphs. A subgraph is a construction unit of the one program, an SDK `Fragment`
with its own write scope, never an executor kind, a workflow engine or a dispatcher. Formal is
unchanged: the Agent's algorithm (its harness) is not Formal's (SEL13 "what it excludes"), so
everything here is SEL's implementation choice.

## 1. Requirements this construction answers

| Source | Requirement |
|---|---|
| production.md B, decision 2 | one long-lived Agent per conversation; the six lifecycles below, each distinct |
| production.md B | follow-ups admitted during work; Skills with progressive disclosure; context bounded, the transcript append-only in the Workspace, never accumulated in state, compaction as its own commits; tool discovery (native, package, MCP), several calls outstanding; subagents with narrowed authority; Stop; limits |
| production.md B | replacing reference backends by real ones (C) changes no handler, transition or request protocol |
| production.md decision 1 | an `uncertain` effect is reported and never repeated automatically |
| SEL13 A1–A3, SEL14 Pu1–Pu2 | the work state advances by harness steps; task replies grounded; calls by the caller discipline; no external input; every external interaction a call to a service |
| SEL16 | ending only by `terminate`, owning nothing |
| sel-target.md §6.3 | the rules kept below (distributed observation, one caller construction, failures as edges, initialization as a graph, Stop as a request) |

## 2. Lifecycles

| Operation | Who | Meaning in the construction |
|---|---|---|
| Follow-up | user → `U` → Agent `message` | queued in the Agent's inbox; served in arrival order, one turn at a time (§5.2) |
| Stop task | user → `U` → Agent `stop` | the current turn ends: no new tool call, no new inference; outstanding calls are still observed (late replies recorded, not acted on); queued follow-ups stay; the Agent stays |
| Close conversation | user → `U` → Agent `close` | the current turn is stopped, queued follow-ups refused `closed`, outstanding calls drained, the Agent writes its leave notice, returns every end to the owner of its dual and terminates (§5.8) |
| End session | user → `U` `end` | `U` refuses new requests, closes every conversation, and records the session ended when every Agent has terminated |
| Worker restart | the Engine (a new right) | nothing: every fact is committed; any Worker continues from committed state (A1, P-7) |
| App shutdown | the deployment | nothing logical: Workers stop, rights end by lease; the conversation is the committed Agent and its archive |

A one-shot `task` (today's request) is a conversation opened, given one message and closed after
the answer. Subagents use it.

## 3. Durable data

**Initialization parameters** (the descriptor; settable by `U` or a provider's policy):

| Field | Meaning |
|---|---|
| `env` | RegistryRef: an end to the session's registry `R` (membership, lookup, listing) |
| `tools` | ends given at creation, by service name (the scoped `workspace`, `auth`) |
| `model_source` | `{mode: service, name}` or `{mode: provision, provider, def}` (SEL16) |
| `home` | the Workspace directory of this conversation (transcript archive), inside the workspace scope |
| `skills` | the Workspace directory of the principal's skills (`<skill>/SKILL.md`) |
| `descs` | the descriptions of the ends in `tools` (the session's scoped services, from the Session Provider through `U`) |
| `limits` | `turn_tool_calls` (32), `parallel_calls` (4), `context_chars` (24 000), `keep_chars` (8 000), `result_chars` (4 000), `subagents` (2), `depth` (1) |
| `once` | `true` for a one-shot task: the Agent closes after its first answer |

**Internal data** (encoded only when not at their defaults, so no descriptor holds them, A4):
the SEL fields (`ctr`, `calls`, `work`, `member`, `answers`, `strays`), and per subgraph:

| Subgraph | Fields |
|---|---|
| Environment | `member` (SEL5.4), `ready` steps: which required ends are held |
| Discovery | `boot` `{step → {st}}` (keyed: `list`, `mcp:<svc>`, `skills`, `skill:<name>`), `services` `{name → description}`, `mcp` `{svc → listed tools}`, `skill_index` `[{name, description, path}]`, `missing` (ends that could not be had), `failed`, `allow` (a subagent's tools). **(as built)** the catalog is a pure function of these (`harness.catalog`), not a stored copy |
| Conversation | `inbox` `[{id, via, key, req, st}]` (keyed), `turn` `{msg, seq, calls, stopped, end}` or none, `closing`, `closer` |
| Context | `events` `[{seq, kind, …, arch}]` (keyed by `seq`, the recent window), `next_seq`, `summary`, `summary_through`, `archived_through`, `compact_failed` |
| Reasoning | the outstanding inference is a `calls` entry of purpose `reasoning.infer` |
| Invocation | `invocations` `{id → {st, cid, turn, service, req, mcp}}` (keyed; only live ones: a result leaves the record and enters `events`), `next_inv`, `creds` `{service → credential reference}` |
| Delegation | `subagents` `{id → {status, task, end?, out?}}` |
| Recovery | `uncertain` `[{service, op, input}]` of the current conversation |

No field accumulates without bound: the transcript leaves state when archived and summarized
(§5.4); `uncertain`, `catalog` and `skill_index` are bounded by the services and skills of the
session; `inbox` holds unanswered messages only.

## 4. Base graph and refinement

The control is derived (`control = derived(phase)`), a projection, never an enumerated product of
the subgraphs' components:

```
phase(x) = Initializing  if not InitReady(x)
           Closing       if x.closing is set
           Working       if x.turn is set
           Idle          otherwise
```

Base graph `R_base` (the SDK checks every commit's π-image against it, P-2):

```
Initializing → Idle | Closing        Idle → Working | Closing
Working → Idle | Closing             Closing → (terminate)
```

`InitReady = member = sent ∧ model ∈ tools ∧ fin(list) ∧ ∀ MCP service: fin(mcp:svc) ∧ (skills = "" ∨
fin(skills) ∧ ∀ skill: fin(skill:k))`, from state alone (so the projection is a function of the
state). **(as built)** the workspace is not required: without it the Agent has no archive and no
skills (a subagent receives its workspace with its task, after initialization). A message may arrive in
`Initializing`; it is queued and served after. A turn starts only in `Idle` (so never before
`InitReady`), ends in `Idle`, and `Closing` is entered from any phase and never left.

## 5. Subgraphs

Each states its entry, control, admitted events (handlers), transitions, exit, rest and failure
policy. Every call uses the one caller construction (SEL3, `Caller`): `calls[key] = {via, key, req,
purpose, …}`; the purpose names the subgraph a reply is for, and replies are matched by end and
key, in any order (no FIFO assumption). Handlers consume observations; transitions perform channel
operations (C9).

### 5.1 Environment (B1)

- **Entry:** creation. `env` is `{endpoint}` (given by `U` or delivered by a parent, SEL6), or
  `{pending}` until delivered.
- **Handlers:** `Environment.take_env` (a delivered end); `model_found` / `provisioned` (purpose
  `env.model`).
- **Transitions:** `notify_member` (the member notice through `env`); `find_model`: lookup of the
  Model service, or `prov` from the Model provider (`model_source`); nothing before the notice.
- **Exit:** `owns(env) ∧ member = sent ∧ owns(workspace) ∧ owns(model)`, then Discovery.
- **Failure:** the Model refused (lookup `not_found`, `prov` refused) → `init_failed`; no
  workspace in `tools` → `init_failed`. In `init_failed` every message is answered
  `refused(init_failed: <reason>)` and the Agent may only close. Arrival order of the ends is free.

### 5.2 Conversation (B5)

- **Admitted (handlers):** `message {text}`, `task {text}` (also sets `once`), `stop`, `close`,
  through the end the requester calls on (`Server` intake, keyed by end and key).
  - `message` / `task`: `inbox` entry `ABSENT → queued`; while `closing`, answered
    `refused(closed)`.
  - `stop`: answered at once `ok {stopped: <whether a turn was running>}`; the turn, if any,
    becomes `stopped`.
  - `close`: answered when the Agent terminates (§5.8).
- **Transitions:** `start_turn` (`Idle`, the oldest `queued` → `active`; the user event appended);
  `answer_turn` (the turn's final text or its stop/limit/failure reason → reply, `active → ABSENT`,
  the assistant event appended).
- **Policy of a follow-up during work:** queued, served after the current turn, in arrival order.
  To change the current work the user sends `stop`, then the follow-up.
- **Answer:** `ok {text, uncertain?}`; `uncertain` lists every call answered `uncertain` in the
  turn (decision 1).

### 5.3 Discovery (B2, B4)

- **Entry:** Environment done.
- **Transitions / handlers** (each call its own commit; purpose `disc.*`):
  1. `list` on `env` → `services` (names and descriptions of `R`, SEL8);
  2. for each service whose description has `interface: mcp`, its `list` operation → MCP tools;
  3. `list` of `skills` on the workspace, then `read` of each `<skill>/SKILL.md` → its front matter
     `name`, `description` into `skill_index` (the body is not read: progressive disclosure).
- **Catalog:** the Model's tool definitions are built from it alone: one tool per
  `(service, operation)` of a description's `operations` (name `<service>__<op>`, its
  `description`, `input_schema`), one per MCP tool (`<service>__<tool>` **(as built)**: two MCP
  services may list the same tool name; invoked as `invoke {operation, input, cred}`), plus the Agent's own `skill__load {name}` and, with `depth > 0` and an `agents`
  provider, `agent__delegate {task, tools, prefix}`. No tool name is in the Agent's code except its
  own.
- **Descriptions come from packages:** a package declares its types' `description` (with
  `operations` and their `input_schema`, or `interface: mcp`) in its manifest; the definition
  loader (`entelia_core.definitions.described`) puts it under the definition's own description,
  for Root's entries and for a Session Provider's `descriptions` (each name resolved to its
  service's type). The scoped services' descriptions go from the Session Provider to `U` and with
  each Agent's initialization (`descs`): scoped ends are not in `R`. A description grants nothing (SEL8): the service checks scope and input on every call.
- **Failure:** a refused `list` or `read` leaves that part out (recorded in `disc_errors`); Discovery
  still ends. Rediscovery: `refresh` at the start of a turn when the turn's message asks for it is
  not provided (out of scope; a new conversation sees new services).

### 5.4 Context (B3)

- **Events:** every user message, assistant answer, tool call and tool result is an event `{seq,
  kind, …}` with a stable identity `seq` (never reused). An event enters `events` with `arch:
  new`.
- **Archive:** `archive` sends `write {path: <home>/transcript/<seq>.json, text}` (purpose
  `ctx.archive`, keyed by seq; `arch: new → sent`); the ok reply → `acked`, `archived_through`
  advances over the acknowledged prefix. The write is idempotent per path, so a repeat (after a
  refusal of the service's Worker, or a restore) is safe (`H_F_T` of the Workspace).
- **Compaction:** when the recent window exceeds `context_chars` and no compaction is running,
  `compact` sends the Model a `summarize` inference (purpose `ctx.summarize`) of `summary` and the
  oldest events, whole rounds only (a tool call with all its results), down to `keep_chars`, all of
  them `acked`. The ok reply → `summary` replaced, those events removed, `summary_through` set.
  **Invariant:** an event leaves `events` only if acknowledged and summarized
  (`Discard(e) ⇒ ArchiveAcknowledged(e)`).
- **Structured, never summarized:** outstanding calls, invocations, `uncertain`, subagents,
  `creds`, the active turn: these stay in state; a summary's faithfulness is the Model's contract,
  not Formal's.
- **Failure:** a refused archive write → `arch: failed`; such an event is never discarded; if the
  window exceeds twice `context_chars`, the turn ends `refused(context_full)`. A refused summary →
  compaction is retried at the next turn, the current inference goes ahead with the full window.
- **Rest:** while a write or summary is outstanding, waiting is rest (arrivals wake the Agent).

### 5.5 Reasoning (B1)

- **Transition `infer`** (`Working`, not stopped, no invocation outstanding, no compaction
  outstanding, window within `context_chars` or compaction impossible): one inference request (the
  Model's neutral protocol, `entelia_model.protocol`): `system` (instructions, the skill index's
  names and descriptions), `messages` (the summary, then the window's events as user, assistant
  calls and tool results), `tools` (the catalog). Purpose `reasoning.infer`.
- **Handler `inferred`:** `ok` with calls → one invocation per call (`ABSENT → pending`), the
  assistant call event appended; `ok` without calls → the turn's final text; `refused`, invalid,
  `max_tokens`, `refusal` → the turn ends with that reason. The Model is a `read` Tool: an
  inference is never `uncertain`.

### 5.6 Invocation (B4)

- **Keyed machine** `invocations[id].status`: `ABSENT → pending → (lookup →) sent → done`;
  `pending → declined | refused`.
- **Transitions:**
  - `send_calls`: up to `parallel_calls` pending invocations whose service end is held are sent at
    once (purpose `tool.invoke`); one whose service is not held is looked up in `R` (purpose
    `tool.lookup`); an MCP invocation without a credential for its resource first asks Auth
    (`acquireCredential`, purpose `tool.credential`), keeps ι in `creds` (never the secret, H_cred).
  - `decline`: a call identical to one answered `uncertain` in this conversation is not made: its
    result is `refused(uncertain_not_repeated)` (decision 1); past `turn_tool_calls`, the turn ends.
  - `skill__load` and `agent__delegate` are the Agent's own: a Workspace `read` of
    `<skills>/<name>/SKILL.md` (purpose `skill.load`), or Delegation.
- **Handler `tool_answered`:** the result recorded (`sent → done`), the tool-result event appended,
  truncated to `result_chars` (the full result is in the archive); `uncertain` also appended to
  `uncertain`.
- **Exit:** every invocation of the round `done | declined | refused` → Reasoning.
- **Late replies:** after Stop, replies are recorded (`done`) and nothing is invoked or inferred;
  an `uncertain` among them is reported in the stop's turn answer if still unanswered, else kept in
  `uncertain`.

### 5.7 Delegation (B5)

- **Tool `agent__delegate {task, tools, prefix}`** (`tools` a subset of the parent's tool names,
  `prefix` inside the parent's workspace scope).
- **Steps** (purposes `dlg.*`): provision `std.agent` from the provider whose description is
  `kind: agents` with `{model_source, limits: {…, depth: depth − 1}, once: true}`; `narrow` the
  parent's workspace to `prefix` (`r`, or `rw` with `write`) for the child; then one commit: `dup`
  across `env` an end to `R` delivered as the child's environment (C6.1, `env` through the handover
  end), the narrowed workspace end transferred, and `task {text, tools: {workspace}, descs, allow}`.
  The child's answer is the tool result. **(as built)** when the parent holds Auth, a step between
  narrowing and start asks it to `derive` (purpose `dlg.derive`) a new end bound to the same
  principal, transferred with the workspace as the child's `auth` (never the parent's own end): the
  child's MCP calls get credentials by reference as the parent's do. The child has no archive
  (`home` empty); `allow` limits its catalog to the tools the parent named.
- **(as built) The `agents` provider is the session's own** (service kind `session`, a
  `std.provider` made in the session's creation commit with the `std.agent` policy): the children
  it spawns are session members (SEL19: spawned within H), so the registry end the parent gives a
  child never leaves the session (SEL-21). A provider shared by every session would put the child
  outside H; the session checker (`session_flows`) refuses that transfer.
- **Authority:** the child holds only what was transferred to it and what its registry gives;
  never the parent's ends themselves. At most `limits.subagents` at once; `depth = 0` has no
  delegate tool.
- **Failure:** a refused provisioning → that refusal is the tool result; a refused narrowing →
  the tool result, and the child (already made) is told to `close`. Stop: running subagents get
  `stop`; Close: `close`. When the child has ended it returns its end: both ends of the channel are
  the parent's and the parent closes it (only when nothing is unread on either, so a call the child
  never read is read back and dropped first).

### 5.8 Ending (B5)

- **Entry:** `close` admitted, or `once` and the first turn answered.
- **Control (as built):** `closing: stopping → draining → ended`.
  - `stopping`: the turn stopped (answered `closed`); queued messages answered `refused(closed)`;
    running subagents told to close.
  - `draining`: waits until no call is outstanding, no answer queued, no invocation or subagent
    left and every event archived; archive writes still go.
  - one commit: the `close` answered, the `leave` notice written through `env` (SEL5.4; R removes
    the member record when it reads it, (m2)), and **every end returned to the owner of its dual**
    (`xfer e e`, Core C6.5's leaf-child ending): the Agent owns nothing → `ended`.
  - `term`, which needs an activation's first commit from a closed view (worker.md §7): the SDK
    drops it from the returning activation, and the next activation commits it.
  **(as built)** the approved text returned every end to `U` and used an answered `leave` call. `term`
  cannot follow the returns in one activation, and an end can only be closed by the owner of both:
  returning each end to its own peer is the Formal ending, and leaves nothing for `U` to hold.
- **`U`'s side:** the close answer records the conversation `closed`; when the Agent's end of the
  spawn channel comes back, `U` owns both ends and closes the channel (`reclaim`).
- **The services' side** (`Returned`, `entelia_std.fragments`): a registry, provider or Tool
  service that gets its peer end back owns both ends; its own rule closes that channel once both
  queues are empty and no part of its state names either end except entries it may forget with
  it: a Tool's *settled* record entries (`done`/`uncertain`, never an `intent`), a Workspace scope,
  an Auth binding, a registry's member entry or recorded request. No repeat can come through a
  closed channel, so its settled entries are no longer needed (SEL4's "never removed" holds for
  every entry whose channel is open; `tool_records` checks exactly that).

### 5.9 Recovery

| Observation | Policy |
|---|---|
| no reply yet | not a failure; no timeout from the Worker's clock |
| `refused` | per subgraph above; a tool's refusal is a tool result the Model sees |
| `uncertain` (a nonrepeatable Tool) | reported, recorded in `uncertain`, never repeated automatically |
| invalid message | counted (`strays`), changes nothing else |
| a reply to no outstanding call | counted (`strays`) |
| Worker failure, revoke, restore | not an Agent transition; any Worker continues from committed state |

## 6. Invariants (declared, `@invariant(reads=…)`, checked at every commit)

Each reads internal fields only, so the type still ships an initialization descriptor.

1. `one_turn`: `turn` set ⇔ exactly one `inbox` entry `active`, and it is the turn's message.
2. `calls_by_purpose`: every outstanding call has a purpose of this document; at most one
   `reasoning.infer` and one `ctx.summarize`; an invocation is `sent` ⇔ a `tool.invoke` call for it
   is outstanding.
3. `no_inference_before_discovery`: a `reasoning.infer` call ⇒ the registry's listing is done.
4. `nothing_new_after_stop`: a stopped turn has no `pending` or `cred` invocation.
5. `archived_before_discarded`: `summary_through ≤ archived_through`, and every event in the
   window is after `summary_through`.
6. `rounds_whole`: every tool result in the window has its call in the window.
7. `closing_is_final`: past `stopping`, no message is queued.

By construction (not a declared invariant, since it reads the `limits` parameter): the window is
compacted past `context_chars`, and a turn ends `the context is full` past twice that.
Keyed machines (`inbox`, `invocations`, `subagents`, `boot`, `events`) have every rule's edges
declared and checked; the base graph is checked as a projection at every rule (P-2).

## 7. Purity, observation, authority

- The Agent declares no input rule (Pu1); every external interaction is a call (Pu2).
- Transitions depend only on committed state and the Agent's LocalView (ends owned, messages
  read); a reply is matched by end and key.
- Ends: the Agent obtains ends only by its creation, delivery, lookup answers, provisioning
  answers and narrowing answers; it gives ends only to its children (Delegation) and to `U` at
  its end. It never forwards a tool end it did not obtain for that purpose.

## 8. `U` (the User executor) changes (B5)

`U`'s ingress gains `open`, `message {conversation, text}`, `stop {conversation}`,
`close {conversation}` and `end`, each a keyed request (I0–I4 unchanged; the delegable scope adds
`open`, `message`, `stop`, `close`). A conversation's id is its `open` request's key.
`conversations[cid].status`: `ABSENT → open → closing → closed`. `open` derives the scoped ends and
spawns the Agent with `home = <target home>/conversations/<cid>` (the target's `{principal}` filled
in by the Session Provider), `descs`, `once = false`; it is answered `ok {conversation}`.
`message`, `stop` and `close` are relayed to that Agent (`relay`) and answered with its answer.
`task` is a one-shot conversation (`once = true`). `end` closes every open conversation, then
refuses everything new (`ended`). The User API carries these as ordinary requests
(`POST /v1/sessions/{id}/requests {key, op, …}`); dedicated endpoints are D's.

## 9. Verification (what B's tests show)

| Test | Shows |
|---|---|
| `tests/test_agent.py` (program alone: real SDK commits, `check` on every one) | the member notice first; discovery from descriptions, MCP listing and skills' front matter; no inference before readiness; parallel calls answered in any order; MCP credentials by reference; follow-ups queued; Stop with a call outstanding (late reply recorded); uncertain effects declined and reported; the turn budget; compaction archive-before-discard, its own commits; a refused archive keeps events; Close draining, returning every end (`xfer e e`), `term` only at a fresh activation; one-shot tasks; a missing Model; a subagent's narrowed workspace and derived Auth end, and its channel closed; skills loaded on demand; one whole conversation identical when the Worker is replaced after every commit and when every commit is built twice |
| `tests/test_conversations.py` (a deployment, the User API) | one Agent across turns with its context; Stop during a held inference; Close: the Agent ends, U closes the channel, every returned channel closed by its holder; the transcript archive; `end`; a subagent from the session's own provider with a narrowed workspace and a derived Auth end, its MCP call credentialed |
| `tests/test_e2e.py`, `test_agent_recovery.py`, `test_packages.py`, `test_third_party.py` | the earlier guarantees on the new Agent: every service, Worker loss at each boundary, nonrepeatable runs, restores, third-party tools discovered from their package's description |
| `tests/test_real_model.py` (opt-in) | `openai/gpt-oss-20b` through OpenRouter (`openai-compatible` driver): it uses `sandbox__run` and `workspace__read` from the discovered catalog and keeps the conversation; the Agent is unchanged from the scripted runs |

Every deployment history is checked by the oracle and by the SEL contract checkers, which now
include the conversation requests (`ingress`).

## 10. Out of scope here

Formal changes; a memory executor (Workspace files first); rediscovery inside a conversation;
streaming partial output (D: marked as not committed); model routing among several Models.
