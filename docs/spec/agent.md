# The General Agent: construction (production.md B0)

Status: **approved 2026-12-12, implemented (B1–B5); written anew on the SDK's `StandardExecutor`
2026-12-18 (state format 4)** in `packages/agent`: `state.py` (what is committed), `agent.py` (the
conversation and its control states), and what outlasts a turn, each in a module of its own:
`discovery.py`, `context.py`, `tools.py`, `children.py`, `effects.py`; `harness.py` is pure. `U`'s
conversations are in `packages/session`. Where implementing changed the approved text, the change and
its reason are marked **(as built)**.

`std.agent` is a Standard Program `P = (S, D, Init, T, H)` (Core C9) meeting SEL13 (A1–A3) and SEL14
(purity). This document is its construction. The modules are one program: one state, one control
state, no executor kind, workflow engine or dispatcher of their own. Formal is unchanged: the Agent's
algorithm (its harness) is not Formal's (SEL13 "what it excludes"), so everything here is SEL's
implementation choice.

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
| `limits` | `turn_tool_calls` (32), `turn_inferences` (40), `parallel_calls` (4), `context_chars` (24 000: the window), `keep_chars` (8 000), `request_chars` (64 000: the complete request), `output_chars` (8 000: reserved for the answer), `result_chars` (4 000), `summary_chars` (4 000), `skills_chars` (4 000), `skills_indexed` (64), `message_chars` (16 000), `inbox` (8), `uncertain` (64), `subagents` (2), `depth` (1) — `entelia_agent.harness.LIMITS`. Each has a ceiling (`ceilings`), which neither a definition nor a user's settings pass: the Agent's commits must fit in the Engine's limit (programs.md §18) |
| `once` | `true` for a one-shot task: the Agent closes after its first answer |

**Internal data** (encoded only when not at their defaults, so no descriptor holds them, A4):
the service's own fields (`ctr`, `calls`, `answers`, `strays`, `links`), `phase` (§4), and:

| Part | Fields |
|---|---|
| Environment and discovery | `joined` (the member notice is written), `found` `{step → {st: due\|asked\|done\|failed, why}}` (`list`, `mcp:<svc>`, `skills`, `skill:<name>`), `services` `{name → description}`, `mcp` `{svc → listed tools}`, `skill_index`, `skills_more`, `missing` `{name → why}`, `failed`, `refresh` (the request being served), `allow` (a subagent's tools). The catalog is a pure function of these (`harness.catalog`), not a stored copy |
| Conversation | `inbox` (messages accepted and not begun), `turn` `{job, seq, calls, inferences, stopped, end}` or none, `answered` (a one-shot Agent's), `closer`, `askers`, `heir` (§5.6a) |
| Context | `events` `[{seq, kind, …, arch}]` (the recent window), `next_seq`, `summary`, `summary_through`, `archived_through`, `archive_head`, `compact_failed` |
| Invocation | `work` `{id → {cid, turn, tool, service, req, status, …}}` (only live ones: a result leaves it and enters `events`), `next_work`, `plan`, `started`, `creds` `{service → credential reference}`, `withdrawn` |
| Delegation | `children` `{id → {stage, task, prefix, write, allow, end, files, auth, registry, …}}` |
| Unknown effects | `uncertain` `[{service, req, digest, call_id, reported, end, given, asked, decision, unrecorded}]`, `settled` (the last 64) |

Every outstanding call is an entry of `calls`, with its purpose and what it is about: no part keeps a
second record of what it waits for. No field accumulates without bound: the transcript leaves the state
when archived and summarized (§5.4); `services`, `mcp` and `skill_index` are bounded by the session's
services and skills, `uncertain` by its limit.

## 4. The control state

`phase` is the conversation's, and the only control state:

```
STARTING → IDLE | CLOSING        IDLE → WORKING | STARTING (a refresh) | CLOSING
WORKING  → IDLE | CLOSING        CLOSING → ENDED → (terminate)
```

An activation runs the handlers of what it reads and the function of one phase, once or more: each
commit is complete, and any Worker continues from it. `ctx.enter` ends the activation, so the next
phase always begins with a fresh view.

**(as built)** "The Model is asked" and "Tools run" are not phases. Both are facts of `calls` and
`work`, and a turn is in both at once (a background run, a call answered late). As phases they would
only add commits.

`STARTING → IDLE` needs `InitReady = EnvReady ∧ WorkspaceReady ∧ ModelReady ∧ DiscoveryReady`: the
member notice written, `workspace` and `model` held, every step of `found` done or failed. **Every
Agent needs its Workspace, a subagent included** (corrected 2026-12-13): a subagent's arrives with its
task, which is accepted while `STARTING`. If everything else is ready and a message waits with no
workspace given, initialization has failed (`no workspace`), as for a missing Model: the Agent is then
`IDLE` with `failed` set, and refuses every message. A message may arrive in any phase; it is served
only from `IDLE`. `CLOSING` is never left but for `ENDED`.

What outlasts a turn is moved on in every phase (`tend`): discovery and compaction (not while closing),
archiving, questions to withdraw, runs to stop, subagents, effects being settled, answers owed.

## 5. Its parts

Each states its entry, admitted events (handlers), transitions, exit, rest and failure policy. Every call uses the one caller construction (SEL3, `Caller`): `calls[key] = {via, key, req,
purpose, …}`; the purpose names the part a reply is for, and replies are matched by end and
key, in any order (no FIFO assumption). Handlers consume observations; transitions perform channel
operations (C9).

### 5.1 Environment (B1)

- **Entry:** creation. `env` is `{endpoint}` (given by `U` or delivered by a parent, SEL6), or
  `{pending}` until delivered.
- **Handlers:** a delivered end (on the channel `env` names, and on no other); the answers of purpose
  `lookup` and `env.model`.
- **Transitions:** the member notice through `env`, in a commit after the one that has the end; then the
  lookup of the Model service, or `prov` from the Model provider (`model_source`); nothing before the notice.
- **Exit:** `owns(env) ∧ member = sent ∧ owns(workspace) ∧ owns(model)`, then Discovery.
- **Failure:** the Model refused (lookup `not_found`, `prov` refused) → `failed`; no
  workspace in `tools` → the same. Then every message is answered
  `refused(init_failed: <reason>)` and the Agent may only close. Arrival order of the ends is free.

### 5.2 Conversation (B5)

- **Admitted (handlers):** `message {text}`, `task {text}` (also sets `once`), `refresh`, `stop`,
  `close`, `resolve` and `unresolved` (§5.6a), through the end the requester calls on.
  - `message` / `task` / `refresh`: queued; while closing, answered `refused(closed)`.
  - `stop`: answered at once `ok {stopped: <whether something was running>}`; the turn, if any, is
    stopped; a refresh under way is answered `refused(stopped)`, and what it began is finished first.
  - `close`: answered last (§5.8); a second one is refused `closing`.
- **Transitions:** `IDLE` takes the oldest of the inbox: the user event is appended and the turn begins.
  `WORKING` answers it once it has its final text or its stop, limit or failure reason: the answer event
  is appended and the reply sent, in one commit.
- **Policy of a follow-up during work:** queued, served after the current turn, in arrival order.
  To change the current work the user sends `stop`, then the follow-up.
- **Answer:** `ok {text, uncertain?}`; `uncertain` names every effect of unknown outcome not told yet
  (decision 1). A one-shot Agent answers only when all it has sent is answered: its answer is its last
  (§5.6a).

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
- **Failure:** a refused `list` or `read` leaves that part out; Discovery still ends.
- **Rediscovery** (added 2026-12-13): a `refresh` request (relayed by `U` like `stop`) is queued in
  `inbox` and served between turns: `IDLE → STARTING` with `found`, `services`, `mcp` and
  `skill_index` cleared, so the registry's listing, every MCP server's tools and the skills are read
  again; ends already held stay. It is answered `{services, tools, skills}` when `InitReady` holds
  again. No inference runs during it.
- **Skills, never silently ignored:** front matter is read for `skills_indexed` of them; the
  system instructions list as many as fit in `skills_chars` and say how many more there are;
  `skill__search {query}` lists installed names containing the query (a Workspace `list`, filtered)
  and `skill__load {name}` loads any installed skill by name.

### 5.4 Context (B3)

- **Events:** every user message, assistant answer, tool call and tool result is an event `{seq,
  kind, …}` with a stable identity `seq` (never reused). An event enters `events` with `arch:
  new`.
- **Archive** (identities corrected 2026-12-13): `archive` sends `write {path, text}` (purpose
  `ctx.archive`, keyed by seq; `arch: new → sent`); the ok reply → `acked`, `archived_through`
  advances over the acknowledged prefix. The file is immutable by its name
  (`harness.archived`): `text = {event, prev}` (canonical JSON, `prev` the digest archived before
  it), `path = <home>/transcript/<seq:08d>-<digest(text)>.json`, and `archive_head` in the
  committed state is this execution's latest digest (a hash chain). A retry writes the same bytes
  to the same path. After an Engine restore (which does not restore the Workspace), a different
  event of a reused `seq` has another digest, so another name: **no earlier execution's transcript
  is overwritten**. The write is also `exclusive` (2026-12-14): the Workspace creates the file only
  where nothing is, so even a colliding name could not replace it. The same bytes again count as a
  retry; other bytes are refused `exists`. The current transcript is the chain back from the committed `archive_head`
  (`harness.transcript`); other chains are abandoned executions'.
- **Compaction:** when the recent window exceeds `context_chars` and no compaction is running,
  `compact` sends the Model a `summarize` inference (purpose `ctx.summarize`) of `summary` and the
  oldest events, whole rounds only (a tool call with all its results), down to `keep_chars`, all of
  them `acked`. The ok reply → `summary` replaced, those events removed, `summary_through` set.
  **Invariant:** an event leaves `events` only if acknowledged and summarized
  (`Discard(e) ⇒ ArchiveAcknowledged(e)`).
- **Structured, never summarized:** outstanding calls, invocations, `uncertain`, subagents,
  `creds`, the active turn: these stay in state; a summary's faithfulness is the Model's contract,
  not Formal's.
- **Archive failure and backpressure:** a refused write → `arch: failed`; such an event is never
  discarded. Each new message first sets failed events back to `new` (they are tried again); while
  the window exceeds twice `context_chars` a message waits for the archives and the summary under
  way; with none, it is refused `context_full`, so nothing more is held until archiving recovers and
  compaction frees the window. A summary that was refused or cut off (`stop` is not `end`)
  stands for nothing: the events stay, and compaction is retried in the next turn, or at the next message between turns. The Model is told
  to stay under three quarters of `summary_chars`, or each summary of a summary would grow.
- **Bounds:** the complete Model request (system instructions, skills index, tool schemas,
  summary, window) is measured before every inference (`harness.fits`): within `request_chars −
  output_chars`, each lowered by the Model's declared `context_tokens` / `output_tokens` (its
  description, `CHARS_PER_TOKEN = 3`). Over it the Agent compacts; if it cannot, the turn ends
  `the context is full` and nothing is sent. The summary is cut to `summary_chars`; a message over
  `message_chars` is refused `too_long`; more than `inbox` waiting messages are refused `busy`;
  `uncertain` keeps at most `uncertain` entries, each by its effect digest (a repeat is declined
  whatever the tool name or call key) with the request clipped for the report; at the limit no
  tool is invoked (`uncertainty_limit`). The effect digest is the same however the effect is written: a
  property at its schema's `default` counts as left out, at any depth, and equal numbers are equal
  (programs.md §19). It is of `(service, request)`, or, for an
  operation whose description declares an `effect_group`, of `(service, group, input)`: the
  operations of one group are one effect for the same input (the Sandbox's `run` and `start`, group
  `command`: one command, whether run or started). Found by the reference deployment: a model told
  a `run` was uncertain started the same command instead.
- **Rest:** while a write or summary is outstanding, waiting is rest (arrivals wake the Agent).

### 5.5 Reasoning (B1)

- **Transition `think`** (`WORKING`, not stopped, no work of the turn outstanding, no compaction
  outstanding, the complete request within budget, fewer than `turn_inferences` steps this turn):
  one inference request (the
  Model's neutral protocol, `entelia_model.protocol`): `system` (instructions, the skill index's
  names and descriptions), `messages` (the summary, then the window's events as user, assistant
  calls and tool results), `tools` (the catalog). Purpose `reasoning.infer`.
- **Handler `inferred`:** `ok` with calls → one entry of `work` per call, the
  assistant call event appended; `ok` without calls → the turn's final text; `refused`, invalid,
  `max_tokens`, `refusal` → the turn ends with that reason. The Model is a `read` Tool: an
  inference is never `uncertain`.

### 5.6 Invocation (B4)

- **`work[id].status`:** `UNAPPROVED → READY → (UNAUTHORIZED →) SENT`, or `DELEGATED`, each only where
  it applies. An entry exists until its result is in the transcript; there is no `done`.
- **Transitions:**
  - up to `parallel_calls` ready calls are sent, each whose service end is held (purpose
    `tool.invoke`); an end not held is looked up in `R` (purpose `lookup`); a call of an MCP service
    without a credential first asks Auth (`acquireCredential`, purpose `tool.credential`), which keeps ι
    in `creds` (never the secret, H_cred).
  - `decline`: a call of the same effect as one answered `uncertain` in this conversation is not
    made: its result is `refused(uncertain_not_repeated)` (decision 1); past `turn_tool_calls`, each
    call of that answer gets `refused(not_run)` and the turn ends. The `uncertain` result itself is given to the Model with a note (`UNCERTAIN_NOTE`):
    it may have run; it is not repeated automatically; ask the user before doing it again in any
    form. A reworded command (another input) is another effect and is not declined: the note and
    the user's answer are what stand between it and a second run.
  - `skill__load` and `agent__delegate` are the Agent's own: a Workspace `read` of
    `<skills>/<name>/SKILL.md` (purpose `skill.load`), or Delegation.
- **Handler `invoked`:** the entry leaves `work`, the tool-result event is appended,
  truncated to `result_chars` (the full result is in the archive); `uncertain` also appended to
  `uncertain`.
- **Exit:** no work of the turn left → Reasoning.
- **Late replies:** after Stop, replies are recorded (`late: true`) and nothing is invoked or inferred;
  an `uncertain` among them is reported in the stop's turn answer if still unanswered, else kept in
  `uncertain`.

**What calls started is stopped (gate item 11, C3).** An operation's description may declare
`on_stop: {op, field}` (the Sandbox's `start`: `{op: cancel, field: run}`). When such a call is
answered `ok` with `field`, the Agent keeps `{turn, service, req: {op, field: value}}` in `started`
until it is stopped: none is ever dropped. At most 32 such calls are unfinished at once (those in
`started` and not yet stopped, and those asked for and not yet answered, each of which may add one);
a new one is refused `too_many_started` before it is sent. An entry is also done when the Model makes
its stop call itself and it is answered `ok` (a cancel of a run already ended is a no-op): that is
how a long conversation whose background runs ended makes room again. A Stop makes that call for every entry
of its turn; a close makes it for every entry. The call has a purpose of its own (`tool.stop`) and is no entry of `work`. Its answer is never
given to the Model. A start answered after its turn was stopped is
stopped when the answer comes: a turn ends with calls outstanding only by a Stop. Runs of earlier
turns are left to run by a later Stop (they were the Model's deliberate background work), and are
stopped by the close. A cancel of a run already ended is a no-op.

**User approval (gate item 10, defined by the user 2026-12-14: both forms).**

- *Per-tool approval.* `approve` (an initialization parameter, set by the operator in the
  definition's target `init`, not by a user's settings) names tools, exactly or as
  `<service>__*`. A call of such a tool begins `UNAPPROVED` instead of `READY`. The Agent asks the user through Interaction (`ui`, purpose `tool.approve`): "Allow
  `<tool>` with `<input>`? Answer yes or no." On yes it is `READY`, and sent as any call; otherwise
  its result is `refused(not_approved)`. It belongs to its turn. A Stop or a close ends it with
  `refused(stopped)` and withdraws the question (`withdrawn`): a late answer changes nothing, and a
  question nobody answered is no effect of unknown outcome.
  Without `ui` (a subagent) it is refused `not_approved: no one to ask`. The question is of kind
  `approve` and carries the tool and its input as fields (user-api.md §3, "Prompts"); a plan is of
  kind `plan`, a consent URL `authorize`. The Agent's code sets the kind (`harness.asking`): the
  Model's own question (`ui__ask`) is built from its text alone and is always a `question`.
- *Approved multi-step plans.* When `approve` is set, the catalog has the Agent's own
  `plan__propose {steps: [{tool, why}]}` (at most 20 steps). It is asked as one question listing
  the steps. On yes, `plan = {turn, tools}`, and for the rest of that turn the tools it names
  need no approval; a tool outside the plan is still asked. The Model's result is
  `{approved: true}`, or `{approved: false, answer}` with the user's words. A plan holds for its
  turn only.
- *Subagents* inherit `approve`. Their `preapproved` is what the parent's approved plan of the
  current turn names. They cannot ask, so only that runs.
- The approval is the user's decision, recorded with the conversation (the question and the
  answer are Interaction's records). It is not an authentication of the user beyond the session's.

### 5.6a Effects of unknown outcome (external-effects.md X4, C-a, C-c)

**Settling one.** `resolve {call_id, disposition, evidence, note, by, under}`, for an effect in
`uncertain`:
1. `asked`: the Tool is asked (`check_effect`) whether the evidence allows it. If not, the request is
   refused and nothing changes.
2. `decision`: **the commit that answers is the decision**, with its `resolution_id` (from the `resolve`
   call's own identity, so the same on every retry) and a statement in the transcript.
3. The Tool's ledger is told (`record_resolution`), again by whoever comes next, until it answers.
4. Only then does the effect leave `uncertain`, and the same call may be made again, as a new one. A
   ledger that refuses the record leaves it there with the reason (`unrecorded`), and the call blocked.
   Its `evidence` and `note` then leave the state: the transcript has them.

A resolution the ledger has from a history that a restore removed is adopted, and the request refused
`already_resolved`. The Agent ends only once no resolution is under way. One effect is looked at for one
request at a time; another waits.

**Handing over what is left (2026-12-18).** An Agent that ends knows things nobody else does: which of
its effects are unknown. It may not end with one untold, and whoever is told must be able to settle it.
- Before its last answer it asks each Tool concerned for a **resolver**: a new channel through which its
  holder can only check and settle the calls named (programs.md §7). It is no right to call the Tool.
- The last answer (to `task` for a one-shot Agent, else to `close`) is `ok {…, uncertain?, resolvers?,
  more?}`: `uncertain` `[{tool, call_id, digest, req?}]`, `resolvers` `[{ep, calls}]`, the ends
  transferred in the same commit, and `more`, how many did not fit. An answer keeps room for them
  (a quarter of `bounds.answer()`); every effect is at least named, and its request left out first.
- **One executor gets them: whoever got that answer** (`heir`). It asks for the rest with `unresolved`,
  and gets it in the same form. Anyone else is refused `not_yours`. The Agent ends when `more` is gone.
- If the heir gives its end back first, or a Tool refuses to give a resolver, what is left stays
  unresolved in the Tool's ledger and is the operator's to settle (`entelia-effects`). Nothing is lost:
  the Agent's copy is not the record.
- A resolver that came from a subagent is passed on as it is. No channel is given to two executors.

### 5.7 Delegation (B5)

- **Tool `agent__delegate {task, tools, prefix}`** (`tools` a subset of the parent's workspace and
  MCP tools, `prefix` inside the parent's workspace scope). Naming any other tool of the parent's is
  refused `not_for_subagents: <names>`, before a child is made.
- **Steps** (purposes `dlg.*`): provision the subagent type (the `agents` description's `type`, which the
  operator writes, `std.agent` by default; the provider's policy still decides) from the provider whose description is
  `kind: agents` with `{model_source, limits: {…, depth: depth − 1}, once: true}`; `narrow` the
  parent's workspace to `prefix` (`r`, or `rw` with `write`) for the child; then one commit: `dup`
  across `env` an end to `R` delivered as the child's environment (C6.1, `env` through the handover
  end), the narrowed workspace end transferred, and `task {text, tools: {workspace}, descs, allow}`.
  The child's answer is the tool result; the unknown effects in it, and their resolvers, become the
  parent's own (§5.6a), and the Model is shown the names only. **(as built)** when the parent holds Auth, a step between
  narrowing and start asks it to `derive` (purpose `dlg.derive`) a new end bound to the same
  principal, transferred with the workspace as the child's `auth` (never the parent's own end): the
  child's MCP calls get credentials by reference as the parent's do. The child has no archive
  (`home` empty); `allow` limits its catalog to the tools the parent named.
- **(as built) The `agents` provider is the session's own** (service kind `session`, a
  `std.provider` made in the session's creation commit with the `std.agent` policy): the children
  it spawns are session members (SEL19: spawned within H), so the registry end the parent gives a
  child never leaves the session (SEL-21). A provider shared by every session would put the child
  outside H; the session checker (`session_flows`) refuses that transfer.
- **A custom subagent type** (`agents: {kind: agents, type: app.agent}`, with an `app.agent` policy on that provider)
  takes the same `def` fields (`model_source, limits, once, approve, preapproved`) and the same child protocol:
  `env` on the handover, `task {text, tools, descs, allow}`, the answer `ok {text, uncertain?, resolvers?, more?}`,
  `close` and `unresolved`, and every end given back at its end.
- **Authority:** the child holds only what was transferred to it and what its registry gives;
  never the parent's ends themselves. At most `limits.subagents` at once; `depth = 0` has no
  delegate tool. **What is narrowed, at which level (stated 2026-12-13):**

  | Level | What limits the child | Narrowed? |
  |---|---|---|
  | Model's catalog | `allow`: only the named tools are shown | yes (presentation only) |
  | Agent program (trusted) | it invokes only catalog tools | yes, as the program is trusted |
  | Capability: Workspace | the narrowed end; the Workspace refuses outside `prefix` (SEL11) | **yes, enforced by the service** |
  | Capability: Auth | a derived end bound to the same principal, with `resources` = the services of the tools `allow` names (2026-12-14); Auth refuses `denied` outside them, and a derivation never widens its deriving end's resources | **yes, enforced by the service** (when `allow` is given) |
  | Capability: Registry | the child's own registry `R_c` (2026-12-14; before: an end to the session's `R`) | **yes**: its table is only the model and the MCP services `allow` names |
  | Capability: every other service (Sandbox, Interaction, an operator's own) | no end to it is made for the child (2026-12-25) | **yes**: there is no end to use |

  **Why no other service (2026-12-25).** A new end to a service carries all that service may do. The
  session's Sandbox is bound to the principal's whole scope, `rw`, so a child with an end to it could
  read and change files outside its `prefix` and mode by running a command. The rule names what may
  pass, not what may not: a Sandbox registered under another name, or a service that holds one
  itself, is not passed either. What an MCP server can reach is the operator's grant and the
  credential's, for the child as for the parent; the child's `prefix` does not limit it.

  **Every way an end could reach a child:** the hand-over (`env`: `R_c` only); the task (`tools`: the
  narrowed Workspace end and the derived Auth end only); `lookup` in `R_c` (its table); `resolve`
  (`R_c` has no registry above it: `not_found`); an answer of a service it holds (none of the model,
  MCP, Workspace and Auth answers gives an end to another service; where the model is provisioned, its
  provider makes only what the operator's policies on that provider allow); a child of its own (made from
  `R_c`'s services by this same rule).

  The registry level is narrowed by the child's own registry (below): it lists and resolves only
  the model and the allowed MCP services. SEL8 D1 rules out a partial view of `R`, so the narrowing
  is a separate registry, not a filter on `R`.
- **The child's own registry (approved 2026-12-14; built and verified, program and deployment).**
  - **Made by the parent.** The parent spawns `R_c`, a `std.registry`, in the start commit, the
    same way U spawns `R` (session.py):
    - its table `D` holds, for each service the child may use, a new end the parent makes from its
      own end to that service (`dup`, then transferred to `R_c`): `model`, and each MCP service
      named by `allow` (every one held, when `allow` is absent);
    - its descriptions are the parent's for those names;
    - its admin end is the spawn end the parent keeps;
    - its environment is `Self`: it forwards nothing upstream.
    - `R_c` is spawned by a member of the session, so it is a member (SEL19), and so is every end
      it holds (SEL-21).
  - **The child's environment** is a new end to `R_c`, `dup` across the parent's spawn end
    (C6.1). The child's member notices go to `R_c`; SEL-12 holds with `parent(child) = R_c`. Its
    `list` is complete over `R_c`'s table (SEL8 D1), and that table is only what it may use, so
    `lookup` of any other name is `not_found`.
  - **Ending.** When the child's channel is reclaimed (or the start failed after the spawn), the
    parent writes `stop` through its admin end. `R_c` then:
    - waits until it has no member and no work;
    - returns every end it holds to the peer of that end (`xfer e e`, as an Agent's Ending does),
      so each service closes its returned channel;
    - returns its spawn end, and terminates.
    The parent closes the returned spawn channel.
  - **Acceptance:**
    - the child's listing names exactly the allowed services;
    - its lookup of `workspace` (it already holds the narrowed end), of `agents` or of any other
      name is `not_found`;
    - its Auth end is restricted as above;
    - after the child ends, `R_c` is gone and no channel is left with both ends at one executor;
    - the session checkers (SEL19, SEL-21, member records) pass in a deployment.
- **`children[id].stage`**, only forward: `PROVISION → NARROW → DERIVE → START → RUN → (REST →) RETURN`.
  It outlasts its turn. `REST`: it has more unknown effects to name than its answer held.
- **Failure:** a refused provisioning → that refusal is the tool result; a refused narrowing or
  derivation → the tool result, and the child (already made) is told to `close`. What was made for a
  child that gets no task (the narrowed workspace, the derived Auth end) goes back to the service that
  made it. Stop and Close: running subagents are told to
  `close` (after a `stop`, a task not begun yet would still be done). When the child has ended it returns its end: both ends of the channel are
  the parent's and the parent closes it (only when nothing is unread on either, so a call the child
  never read is read back and dropped first).

### 5.8 Ending (B5)

- **Entry:** `close` admitted, or a one-shot Agent's answer sent.
- **In `CLOSING`** (as built):
  - a `close` stops the turn (answered `closed`), stops everything still started, and tells subagents to
    close; queued messages are refused `closed`;
  - it waits until no call is outstanding, no answer owed, no work, subagent or resolution is left,
    every event is archived, and the resolvers for what is unknown are here;
  - then the `close` is answered (§5.6a), and once the heir has everything, in one commit: the `leave`
    notice through `env` (SEL5.4; R removes the member record when it reads it, (m2)), and **every end
    returned to the owner of its dual** (`xfer e e`, Core C6.5's leaf-child ending): the Agent owns
    nothing → `ENDED`.
- **In `ENDED`:** `term`, which needs an activation's first commit from a closed view (worker.md §7).
  **(as built)** the approved text returned every end to `U` and used an answered `leave` call. `term`
  cannot follow the returns in one activation, and an end can only be closed by the owner of both:
  returning each end to its own peer is the Formal ending, and leaves nothing for `U` to hold.

- **`U`'s side:** the close answer records the conversation `closed`; when the Agent's end of the
  spawn channel comes back, `U` owns both ends and closes the channel (`reclaim`).
- **The services' side** (`entelia_std.keyed.Service`): a registry, provider or Tool
  service that gets its peer end back owns both ends; it closes that channel once both
  queues are empty and nothing live names either end (no accepted request, outstanding call,
  queued answer or table entry, no `intent`). **It removes nothing** (corrected 2026-12-13): a
  Tool's record entries stay (SEL4 T0: no entry is removed), as do Workspace scopes and Auth
  bindings, naming a channel whose identity is never reused. Pruning records would need its own
  retention contract (not in Formal).

### 5.9 Recovery

| Observation | Policy |
|---|---|
| no reply yet | not a failure; no timeout from the Worker's clock |
| `refused` | per part above; a tool's refusal is a tool result the Model sees |
| `uncertain` (a nonrepeatable Tool) | reported, recorded in `uncertain`, never repeated automatically |
| invalid message | counted (`strays`), changes nothing else |
| a reply to no outstanding call | counted (`strays`) |
| Worker failure, revoke, restore | not an Agent transition; any Worker continues from committed state |

## 6. Invariants (`Agent.check(before, after)`, at every commit)

A commit that breaks one is not sent: the activation ends, and the committed state stays.

1. A turn exists exactly in `WORKING`.
2. `CLOSING` and `ENDED` are not left for another phase.
3. At most one inference and one summary are outstanding.
4. No inference begins before discovery is done.
5. Work is `SENT` exactly when a `tool.invoke` call for it is outstanding.
6. A stopped turn has only work that is sent or delegated: nothing new begins.
7. `summary_through ≤ archived_through`, and every event in the window is after `summary_through`:
   nothing is discarded that is not archived and summarized.
8. Every tool result in the window has its call in the window.
9. An effect of unknown outcome leaves `uncertain` only as settled.

The SDK checks the rest from the declared control field and the calls (P-2). By construction, since it
reads the `limits` parameter: the window is compacted past `context_chars`, no inference request exceeds
the request budget, and the bounds of §5.4 hold. `test_agent.py` measures the complete committed state
over 200 turns.

## 7. Purity, observation, authority

- The Agent declares no external input (Pu1); every external interaction is a call (Pu2).
- Transitions depend only on committed state and the Agent's LocalView (ends owned, messages
  read); a reply is matched by end and key.
- Ends: the Agent obtains ends only by its creation, delivery, lookup answers, provisioning
  answers, narrowing answers and resolvers; it gives ends only to its children (Delegation), resolvers to
  its heir, and every other end back to the owner of its dual at its end. It never forwards a tool end it did not obtain for that purpose.

## 8. `U` (the User executor) changes (B5)

`U`'s ingress gains `open`, `message {conversation, text}`, `stop {conversation}`,
`close {conversation}` and `end`, each a keyed request (I0–I4 unchanged; the delegable scope adds
`open`, `message`, `stop`, `close`). A conversation's id is its `open` request's key.
`conversations[cid].status`: `ABSENT → open → closing → closed`. `open` derives the scoped ends and
spawns the Agent with `home = <target home>/conversations/<session>/<cid>` (the target's `{principal}` filled
in by the Session Provider), `descs`, `once = false`, each because the target's definition names it in
`session_fields` (the standard definition names `home`, `descs`, `once` and `stream`; nothing is inferred from a
field's name); it is answered `ok {conversation}`.
`message`, `stop` and `close` are relayed to that Agent (`relay`) and answered with its answer.
`task` is a one-shot conversation (`once = true`). `end` closes every open conversation, then
refuses everything new (`ended`). The User API carries these as ordinary requests
(`POST /v1/sessions/{id}/requests {key, op, …}`); dedicated endpoints are D's.

## 9. Verification (what B's tests show)

| Test | Shows |
|---|---|
| `tests/test_agent.py` (program alone: real SDK commits, `check` on every one) | the member notice first; discovery from descriptions, MCP listing and skills' front matter; no inference before readiness; parallel calls answered in any order; MCP credentials by reference; follow-ups queued; Stop with a call outstanding (late reply recorded); uncertain effects declined and reported; the turn budget; compaction archive-before-discard, its own commits; a refused archive keeps events; Close draining, returning every end (`xfer e e`), `term` only at a fresh activation; one-shot tasks; a missing Model; a subagent's narrowed workspace and derived Auth end, and its channel closed; skills loaded on demand; one whole conversation identical when the Worker is replaced after every commit and when every commit is built twice |
| `tests/test_agent_effects.py` (program alone) | the last answer names every unknown effect and gives the right to settle it; what does not fit is asked for, by the heir only; a subagent's become the parent's and are settled through its channel; ends made for a child that never starts go back; the environment's handover; a stop during a refresh |
| `tests/test_conversations.py` (a deployment, the User API) | one Agent across turns with its context; Stop during a held inference; Close: the Agent ends, U closes the channel, every returned channel closed by its holder; the transcript archive; `end`; a subagent from the session's own provider with a narrowed workspace and a derived Auth end, its MCP call credentialed |
| `tests/test_e2e.py`, `test_agent_recovery.py`, `test_packages.py`, `test_third_party.py` | the earlier guarantees on the new Agent: every service, Worker loss at each boundary, nonrepeatable runs, restores, third-party tools discovered from their package's description |
| `tests/test_real_model.py` (opt-in) | `openai/gpt-oss-20b` through OpenRouter (`openai-compatible` driver): it uses `sandbox__run` and `workspace__read` from the discovered catalog and keeps the conversation; the Agent is unchanged from the scripted runs |

Every deployment history is checked by the oracle and by the SEL contract checkers, which now
include the conversation requests (`ingress`).

## 10. Out of scope here

Formal changes; a memory executor (Workspace files first);
streaming partial output (D: marked as not committed); model routing among several Models.
