# The general Agent as a SEL executor

**Status: v0.1 design (Phase 0).** It builds on the shared contract (`README.md`): the implementation standard (§8a),
timed settings (§8b), late answers (§8c) and §8d. Deadlines use two optional implementation utilities
(`timing.md`): the pure helpers of `entelia_std.timing` and the `std.wait` executor (`packages/core`), as Pattern B,
kept to one duty state (`ARM_WAIT`); nothing else in the Agent is built around them. In Part II, **[now]** is the code at `d0172a4` (`packages/agent/src/entelia_agent/`: `agent.py`
state functions, `handlers.py` handlers, `state.py` the committed state, `harness.py` pure functions, `flows.py` shared
state changes); **[change n]** refers to the numbered list of II.9. Part I changes of this revision are marked
**[v0.1]**. Formal, the Engine and the SDK are not changed.

---

# Part I: public contract

Part I is enough to use the Agent, or to write a compatible one. It names no internal state, commit or transition.

## I.1 Purpose

- **What it is.** `std.agent` holds one conversation. It asks a Model what to do, calls the tools it was given, and
  answers each request with a final text. It is an ordinary executor.
- **What it needs.** One Model end. Everything else is optional: files, tools, Skills, a Sandbox, helpers, user
  approval, credentials, discovery, an archive.
- **Minimal configuration [v0.1].** With only a `model` bound, the Agent serves `task` and `message` and asks nothing
  of a Registry, Provider, Workspace, Interaction or Auth. A feature that is off, or whose binding is absent, sends
  nothing and makes nothing. **No resource executor is created.** The only executors it makes on its own are its
  `std.wait` wake-ups (I.9, `timing.md`), and they exist only while a deadline is pending: at most `limits.waits`
  tracked (plus any given back within the last slice, which end at their next slice), each ended by its `woke` or
  given back once no deadline needs it.
- **What it does not do.**
  - It runs no command and touches no file itself. Every outside effect is a call to another executor's endpoint, under
    that executor's contract.
  - It grants nothing. An endpoint it holds lets it ask; the service decides.
  - It has no tool code of its own for any service. A new Tool executor, an MCP server included, is used at run time
    through `offer_tool` or a listing, with no change to the Agent. It knows no transport, no MCP session set-up, no
    consent screen and no backend [v0.1]: those are the services' business.
  - It does not settle an unknown outside effect by guessing, and never sends a call again by itself. It names the
    effect in its answer and hands over the right to settle it.
  - It is not a workflow runtime. A fixed sequence of steps is a plain executor, not an Agent; a complex tool is its own
    executor, offered like any other. A tool entry is data, never an execution language.

### I.1.1 Features

Each feature is a switch, separate from who supplies it. **A feature acts only while it is on and the binding it needs
is bound**; `inspect` shows both (`features: {name: {on, effective}}`).

| Feature | Needs binding | What it adds |
|---|---|---|
| `workspace` | `workspace` | Working directory; file tools from the Workspace's published offer (I.4.5) |
| `instructions` | `workspace` for project files | Project instructions (such as `AGENTS.md`) in the Model's input |
| `skills` | `workspace` | The Skill list; bodies loaded when the Model asks (I.1.2) |
| `tools` | offers, `registry` | Offered tools and Registry candidates |
| `listings` | `listing:<name>` | Tools read from listing sources through their listing rule (an MCP server is one) |
| `sandbox` | `sandbox`, or a `provider` that makes one | Commands, through the Sandbox's published offer (I.8.4) |
| `helpers` | a `provider` that makes Agents | Helper Agents the Model drives (I.1.4) |
| `relay` | `helpers` and `interaction` | Helpers may ask the user through the parent (I.3.3); off by default |
| `archive` | `archive` | The full transcript kept outside the Agent |
| `compaction` | `model` | Old conversation replaced by a summary |

**Registry candidates** (`tools`). A service the Registry lists whose description declares its operations
(`operations: {op: {description?, input_schema?}}`, non-empty) and that is none of the Agent's own roles, a provider, a
listing or an MCP server is a candidate: the Agent binds it under the role `service:<name>` (looked up like any other
binding), asks its `describe`, and offers each declared operation that `describe` lists with a `revision` (at most 32,
names of the tool-name form; the description cut to 1 024 characters; no schema → `{"type": "object"}`). An operation
`describe` does not list is not offered. This is how third-party tools reach the Model without a listing source.

Each feature may be turned on or off while the Agent runs (I.7). What may differ by binding (the Model's limits, the
tools a listing gives, whether the Workspace reports versions) is read, never assumed. The Registry's list is read
only while a feature that uses it is on (`tools`, `listings`, `helpers`, `sandbox`) [v0.1].

### I.1.2 Skills

- **A Skill is a folder with a `SKILL.md`** whose front matter gives `name` and `description`; the rest of the file is
  its body. Skills are found below the locations named by the creation parameter `skills` (paths in the working
  Workspace), through the Workspace's ordinary `list`, `glob`, `search` and `read`. The Workspace knows nothing of
  Skills.
- **The Skill list** (name, description) is part of the Model's input; a body enters it only when the Model loads it
  with the Agent's own tool `skill__load {name}`. A loaded body stays in the input for the rest of the conversation
  (never compacted) until it changes or is dropped.
- **A Skill that changed is read again** before it is used: after a call that may have changed files under its
  location, after `refresh`, or when a read shows another version. A Workspace switch drops every Skill and finds them
  again in the new Workspace. With the `skills` feature off, no Skill is listed or loaded.
- **Single Skills can be disabled.** `configure {disabled_skills: [name]}` sets the Agent's own per-Skill policy, kept
  in its committed state. A disabled Skill is not in the Skill list, cannot be loaded (`skill__load` answers the Model
  `skill_disabled`), and a body already loaded leaves the input, with a note to the Model. The policy is by name, so it
  also holds for a Skill found later under that name. It applies from the next inference: one already sent keeps what
  it showed.
- `inspect` lists every Skill with `{name, state: "listed" | "loaded" | "stale" | "disabled", version}`.

### I.1.3 What the Model sees

The Model's input is built from the Agent's state alone, in this order:

1. system instructions (the creation's, or `instruct`'s) and the Agent's fixed developer text;
2. user instructions (`configure`);
3. project instructions (files such as `AGENTS.md` in the working directory, when `instructions` is on);
4. the Skill list;
5. loaded Skill bodies;
6. the conversation: the summary of compacted history, then the recent events;
7. the current request and any `steer` guidance;
8. tool definitions, and the results of the current round.

Items 1, 2, 7 and 8 are never cut; if they do not fit the Model's limit, the turn ends `limit`. Items 3 to 5 are cut
whole, last first, and the cut is named in the input and in `inspect`. Item 6 is compacted (I.9). **`inspect {parts:
["input"]}` shows the input the Model really received** for the latest inference (I.4.1, `inspect`).

**Opaque parts** [v0.1]. A Model answer may carry opaque content parts (thinking or reasoning blocks, `model.md`).
The Agent keeps them with the answer's event, uninterpreted, and passes them back unchanged in later inferences to the
same Model binding that produced them; **[v0.1]** a final answer's too: they are kept in its answer event in the
conversation record, as an intermediate turn's are, while the caller gets its text; it never reads them, never shows them to the Model as text, and leaves them out
after the `model` role changes binding or once their round is compacted. They count toward the input budget. It
knows no provider format.

**Project files and Skills never widen authority.** Their text is shown to the Model and nothing else: they cannot add
or show a tool, change `approval`, a feature, a limit, a binding, a delegation or a right, and a Skill that names
commands or scripts gets them run only through tools the Agent already shows, under the same approvals.

### I.1.4 Helpers

A helper is another `std.agent` with this same contract, made through the `provider` binding for Agents. The Model
drives it with the Agent's own tools, each mapped to one operation of the helper's Part I:

| Model tool | Helper operation |
|---|---|
| `agent__task {text, input?, allow?, prefix?, write?}` | a new one-shot helper; its `task`; the result is its `TurnResult` |
| `agent__start {prefix?, write?, allow?}` | a new long-lived helper; result `{helper}` |
| `agent__message {helper, text, input?}` | `message`; the result is its `TurnResult` |
| `agent__steer {helper, text, apply?}`, `agent__inspect {helper}`, `agent__stop {helper}`, `agent__close {helper}` | `steer`, `inspect`, `stop`, `close` |

Several helpers may work in parallel (limit `helpers`), and a long-lived one stays across turns until closed. The
parent keeps, per helper, only its end, the request it waits on, its last progress and result, and the ends still to
give back. Unknown effects a helper reports become the parent's, with their resolvers (README §5). A helper that never
answers `close` is given up after a stated number of attempts (I.8.2).

**The `agent__` namespace** is this Agent's own tool namespace toward its Model: `agent__task`, `agent__start`,
`agent__message`, `agent__steer`, `agent__inspect`, `agent__stop`, `agent__close` and `agent__plan` (I.6.2). **These
tools, `agent__plan` and `skill__load` included, are tools the official General Agent offers its Model, not SEL
protocol**: no other executor sends or answers them, no SEL contract names them, and another Agent may name its own
tools otherwise or have none. Every name beginning `agent__`, and `skill__load`, is reserved: a registered tool that
would take one is refused explicitly (I.3.2), never shadowed and never shadowing.

## I.2 Endpoint

### I.2.1 Ends to the Agent

| End | How one gets it | What it carries |
|---|---|---|
| **Owner end** | Kept by whoever created the Agent (a User Session, a parent Agent, a Provider's requester) | Every use right (I.3) |
| **Narrowed end** | `narrow {rights}` through an end that holds those rights; the new end comes in the `ok` | Only the rights named |
| **Admin end** | With `admin: "separate"`, transferred to the creator in an `admin_end {end}` notice at creation | Only `admin` |
| **Relay end** | Made by a parent for its own helper, with `relay` on | Only `relay` |
| **Handover end** | With `handover: "separate"`, transferred to the creator in a `handover_end {end}` notice at creation | Only `handover` |
| **Heir end** | The end that received the Agent's last answer or `ended` notice | `unresolved`, in addition to its own rights |

- **A plain duplicate carries nothing.** A duplicate made outside the Agent is not one the Agent made: every request on
  it is `refused(unbound)`.
- An end is given back by its holder as README §6 says; the Agent closes the channel.

### I.2.2 Ends the Agent uses (bindings)

A binding is an end the Agent holds for one role. Only the Model is required.

| Binding | What it is for | Without it |
|---|---|---|
| `model` (**required**) | Inference, summaries, `describe` for limits (in the Model's own units, tokens) | Every `task` and `message` is `refused(init_failed: no model)` |
| `workspace` | File tools (the Workspace's published offer), project instructions, Skills, the working directory | No file tools; only offered tools |
| `archive` | The full transcript, written before compaction drops text | Compaction loses the original text (chosen knowingly; `inspect` says so) |
| `registry` | Looking up services and reading their descriptions as tool candidates | Only bindings and offers given directly |
| `interaction` | Asking the user: approvals, consent, the Model's questions | A call that needs approval is `refused(not_approved: no one to ask)` |
| `auth` | Credential references for tools whose contract asks one (and the user's consent where Auth answers `ok {authorize}`); a derived end for a helper | Such a tool is `refused(no_credential)` |
| `provider:<name>` | Making a Sandbox, a helper Agent or a Model | No Sandbox of its own, no helpers |
| `sandbox` | Commands, through the Sandbox's own contract and published offer | No commands |
| `listing:<name>` | A tool listing source (an MCP server is one), with the listing rule it publishes or one the binder gives (I.4.4) | Its tools are absent |
| `offer:<id>` | The end of one `offer_tool` | That offer's tools are absent |

- **Workspace and archive are separate bindings.** Switching the working Workspace never moves the archive.
- **Each binding is optional except `model`.** Deadlines need no binding (I.9).
- **`model` comes at creation, or by a named `lookup` through the `registry` binding** before the first turn (as a
  session target, I.4.7). Any other role the creation names in `lookups` is had the same way.
- **Every bound end is a new binding.** A role that gets another end has a new binding number; calls already sent stay
  with the end they went to (I.7).

### I.2.3 Ends received, given back and passed on

- **Received:** with `task`, `configure` or `offer_tool`, transferred with the request; or in `lookup`, `prov`,
  `narrow`, `derive` and `resolver` answers the Agent asked for.
- **Given back.** Each binding's end goes back to its service when the binding is released and no call uses it. A
  refused `task`, `configure` or `offer_tool` gives every end it carried back to the sender with the refusal. At its
  end the Agent owns nothing.
- **Passed on.** Only resolvers, with its answers; a given-up helper's or Sandbox's end, as a leftover (I.8.2); and to a
  helper, only what each binding's `delegation` allows (I.3.3).

## I.3 Authority

### I.3.1 Rights

Authority comes from the end a request arrived through, never from the request.

| Right | Operations |
|---|---|
| `converse` | `task`, `message`, `steer`, `stop`, `refresh` |
| `configure` | `configure` |
| `observe` | `inspect` |
| `offer` | `offer_tool`, `withdraw_tool` (own offers only) |
| `settle` | `resolve` |
| `manage` | `close`, `narrow`; the `Stop` notice |
| `admin` | `instruct` (system instructions) |
| `relay` | `ask` (a helper's question to its parent, I.3.3) |
| `handover` | none of its own: the end holding it is the designated party that receives the `handover` notice when the heir is gone (I.8.2), and then asks `unresolved` as the heir |

- The owner end holds the first six. `admin` comes from the creation parameter `admin`:
  - `false` (the default): no end holds it; the system instructions are those of creation.
  - `true`: the owner end also holds it, for a creator that is itself the administrator (a plain executor, I.10).
  - `"separate"`: the owner end does **not** hold it. At creation the Agent makes one end with only `admin` and
    transfers it to its creator in an `admin_end {end}` notice. The creator passes it on unused to whoever manages the
    system instructions. A User Session creates its Agents this way (`session.md` §4.4). User session rights and
    system administration are never held by one end.
- `handover` comes from the creation parameter `handover`, the Agent's own end policy for who takes its unsettled
  duties when the heir is gone (I.8.2). It names one end of this Agent, nothing more.
  - `"none"` (the default): no end holds it; with the heir gone, the entries stay with the Agent and it does not end.
  - `"creator"`: the creation end the creator kept also holds it.
  - `"separate"`: at creation the Agent makes one end with only `handover` and transfers it to its creator in a
    `handover_end {end}` notice; the creator passes it to whoever is to take such duties.
  At most one end holds `handover`; it is set at creation only (`configure` cannot change it), `narrow` never passes
  it on, and it leaves when that end's channel closes. **The `admin` end never holds it and is never chosen
  instead:** changing instructions is not taking duties.
- An end not made by the Agent gets `refused(unbound)`; an end lacking the operation's right gets
  `refused(not_permitted)` (README §6).
- **`narrow` never widens:** the rights asked must be a subset of the asking end's, and never include `handover`. The
  `admin` and handover ends cannot `narrow` (they lack `manage`). `relay` is held only by an end a parent makes for its
  own helper.

### I.3.2 Who may register tools

- An end with `offer` may offer, and may change or withdraw only offers with its own `source` made through that same
  end.
- The Agent itself registers entries from a listing source, a published offer or a Registry description that its owner
  bound.
- **The Model never can.** A tool name the Model writes grants nothing. A name already held by another source is
  `refused(name_taken)`; nothing is shadowed silently.
- **The Agent's own names are reserved.** An offered entry whose name begins `agent__` or is `skill__load` is
  `refused(reserved_name)`; a listed item whose Model-visible name would be one (a listing `prefix` of `"agent"`
  included) is not registered and is listed in `inspect` as `reserved_name`.
- Project files and Skills register nothing (I.1.3).

### I.3.3 Delegation to helpers

To a helper, the Agent passes only what each binding's `delegation` allows:

- `none` (default): no end to it is made for a helper;
- `{narrow: {op, fields}}`: the Agent asks the service for a narrower end (`narrow` on a Workspace, `derive` on Auth,
  `narrow {tools}` on MCP) and passes only that. Narrowing limits what the service's own contract limits: for MCP,
  which tools, not what those tools reach;
- `same`: the helper gets a duplicate, **only under strict conditions**, all checked when the binding or offer is
  accepted (`bad_contract: delegation` otherwise): (1) the service's published contract says a duplicate carries
  exactly the rights of the end duplicated, never more (a duplicate of a narrowed end keeps its narrowing); (2) the
  end carries no authority of the parent's own: no Workspace or Sandbox scope, no credential reference; (3) whoever
  binds it states it, and `inspect` shows it. The Model binding meets them; an MCP binding with a credential does not.
  **[v0.1] Checked twice** (owner's decision, 28 December). *At bind* (a creation's `delegation`, a `configure` or
  `task` binding, an offer), from what the binding says: only the `model`, a `listing:<name>` or an offer may be
  `same` (every other role carries a scope, a credential or the parent's own authority: Workspace, Sandbox, Auth,
  Interaction, the Registry, a Provider), and no tool entry it states (a listing's `rule`, an offer's `tools`) puts a
  credential on a call; otherwise `bad_contract: delegation` (a creation stating it is not a valid initial state). *At
  each delivery*, as the duplicate is made for a helper: the binding is still active and `same`, none of its tool
  entries as they stand carries a credential, and a listing's source publishes in its latest `describe` that every
  end carries the same rights (`ends: "open"`; a duplicate of a `bound` end carries nothing). If not, that helper gets
  nothing of the binding (as `none`) and nothing is derived for it; the next delivery checks again.

- **What a helper gets:** the Model, a narrowed Workspace end, a derived Auth end, and any binding whose `delegation`
  allows it, a listing source included [v0.1: a source's own description never decides it]. It never receives the
  parent's Sandbox or Interaction end. A helper that must run commands gets its own Sandbox, bound to its narrowed
  Workspace end (later). A helper keeps its own deadlines with its own wake-ups (I.9).
- **Helpers may ask through the parent** (optional, not the common path). A helper gets no `interaction` binding
  by default: its calls that need approval are `refused(not_approved: no one to ask)`, and work that needs the user's
  decisions stays with the parent. Only with `relay` on is the helper's `interaction` binding a relay end to the
  parent. The parent takes the helper's `ask` (Interaction's request, unchanged), sends it through its own
  `interaction` end with `tool` prefixed `"<helper>/"`, and answers the helper with Interaction's answer unchanged. The
  parent approves nothing itself; the helper checks its own approvals. A relayed `ask` is withdrawn when the helper
  withdraws it or ends; at most `parallel_calls` are open per helper. Without an `interaction` binding the parent
  answers `refused(unavailable)`, which the helper takes as no.

### I.3.4 Trust boundaries

- **Kept by the Agent's own code** (its Worker is trusted for them): approvals and their re-check, the `allow` list,
  which tools are shown, `delegation`, helper limits, the rule that the Model's input never overrides an entry, and
  that project files and Skills grant nothing.
- **Kept by the services:** a Workspace end's scope (by the Workspace), a narrowed MCP end's tool list (by MCP), a
  credential's scope (by Auth), a Sandbox's attachment (by the Sandbox).
- **Kept by nobody in the system:** what an MCP tool or other outside program reaches once called; the Agent claims no
  isolation for it.

## I.4 Operations

Requests, answers and repeats follow README §1 and §2. The Agent itself never answers `uncertain`: where an outside
effect is unknown, it answers `ok` and names it (README §2 rule 5, §5).

### I.4.1 Types and operations

```
EndRef      = the reference of an end transferred with the request
Unknown     = {call_id: str | null, what: {tool?: str, op?: str, request?: object}}    # README §5
Resolver    = {ep: EndRef, calls: [call_id]}            # transferred with the answer (README §5)
TurnResult  = {text: str,
               status: "completed" | "stopped" | "limit" | "failed",
               reason?: str,                              # why, when status is not completed
               truncated?: {chars: int, kept: int},
               unknown?: [Unknown], resolvers?: [Resolver],
               more?: bool}                               # the rest via `unresolved`
```

`unknown`, `resolvers` and `more` are exactly README §5's shape.

**`task {text?, input?, bindings?, allow?}`** (right `converse`)
- A one-shot conversation: the Agent serves this one request and then closes. A helper receives its work this way.
- `text?: str`, `input?: object`, at least one; together at most `message_chars` (`input` is shown to the Model as JSON
  after the text); `bindings?: {role: EndRef}` as in `configure`; `allow?: [str]` the only tool names it may show.
- **Result:** `ok TurnResult`, its last answer: it comes only once every effect of the task is settled or lawfully
  handed over, that is, once every call the Agent sent has been answered (or given up as I.8.2 says, for a helper or
  an owned Sandbox) and every unknown effect is either settled or named in `unknown` with its resolver transferred in
  this answer (the rest by `unresolved`, `more: true`). An entry for which the Agent holds no resolver is named and
  stays the Agent's own duty (I.8.2). No text is answered earlier with the resolvers following later.
- **Composite rule:** `refused` only before any call went out; after that `ok` with `status` saying how it ended.

**`message {text?, input?}`** (right `converse`)
- One more user message in a long conversation (`text` and `input` as in `task`). Served one at a time, in the order
  accepted.
- **Result:** `ok TurnResult` when the turn ends. Unknown effects are named; resolvers come only with the last answer.

**`steer {text?, input?, apply?}`** (right `converse`)
- Changes the current turn without stopping it. `apply: "now"` drops an inference in flight and asks again with the
  guidance; `"next"` (the default) adds it to the next inference.
- **Result:** `ok {applied: "now" | "next"}`. A `steer` answered `ok` is applied in that turn (I.7).

**`stop {}`** (right `converse`)
- Ends the current turn; the Agent stays. Nothing new starts. Calls already sent are waited for; commands they started
  are cancelled through their own contract; unknown effects are reported.
- **Result:** `ok {stopped: bool}` at once; the stopped turn's own request is answered with `status: "stopped"`.

**`configure {…}`** (right `configure`)

```
configure {
  user_instructions?: str | null,
  features?:  {feature: bool},                 # I.1.1; "model" cannot be turned off
  approval?:  [str],                           # tool names or "<prefix>*" whose calls need the user's yes
  limits?:    {limit: int},                    # each up to its ceiling
  working_dir?: str,                           # relative to the working Workspace's scope root
  disabled_skills?: [str] | null,              # Skill names not listed or loaded (≤ 64); null: none; replaces the list
  bindings?:  {role: EndRef | Listed | null},  # null: release that binding; Listed only for listing:<name> roles
  apply?:     "now" | "next"                   # for instruction changes during an inference; default "next"
}
```

- **Result:** `ok {revision: int, changed: [str], releasing: [role]}`. `releasing` lists bindings whose end goes back
  once their last call ends. A refused request changes nothing, and every end it carried comes back with the refusal.
- A Workspace switch is `bindings: {workspace: <new end>}` (I.7). A listing source is bound as
  `bindings: {"listing:<name>": {end: EndRef, rule?: ListingRule, delegation?}}`; without `rule` the source's published
  rule is used.
- Settings are part of the Agent's committed state from creation and `configure`; no Worker configuration changes what
  a request means. The timed settings are set at creation only (I.9).

**`instruct {system: str, apply?}`** (right `admin`)
- Replaces the system instructions, at the next inference or, with `apply: "now"`, at once. **Result:** `ok {revision}`.

**`inspect {parts?, limit?, cursor?}`** (right `observe`)
- **Result:** a committed summary, never a live stream: `ok {progress, phase, turn?: {seq, status, calls, inferences,
  waiting_for: [str]}, features, bindings: [{role, binding, open_calls, releasing}], tools: [{name, source,
  revision: str, hidden}], sources: [{name, status, version}], skills: [{name, state, version}], helpers: [{helper,
  status, progress}], work: [{cid, tool, status}], unknown: [Unknown], limits, timing, archive: bool, input?, next?: str}`.
- `timing` [v0.1] is `{<setting>: ms | null, waits: int, next_wake_ms: int | null}`: the timed settings in force
  (I.9), how many wake-ups are live and the earliest one.
- `progress` is `session-target/v1`'s shape (`session.md` §4.4): `{status: "idle" | "working" | "waiting" |
  "closing", summary: str (at most 2,048 characters, the last turn event), through: int (the transcript sequence)}`.
  It is answered at once, never queued behind a turn.
- `input` only with `parts: ["input"]`: `{inference: int, digest: str, sections: [{part, items, size, cut}],
  request?: object, archived?: str}` for the latest inference. `digest` is `sha256:` of the JCS form of the request
  sent; `sections` follow I.1.3's order with what each held and what was cut; `request` is the request exactly as sent
  while that inference is still waiting; afterwards `archived` names its archive file when `archive` is on, and only
  `digest` and `sections` remain otherwise. `request` is paged with `limit`, `cursor`, `next` (README §7).
- Lists are cut and paged as README §7 says.

**`offer_tool {offer}`** (right `offer`): the end named in `offer.endpoint` is transferred with the call (I.4.3).
- **Result:** `ok {offer: str, revision: int, tools: [str]}`. The names are shown from the next inference.
- **End ownership:** from the `ok`, the end is the Agent's. Tools of one offer share its end; separate offers keep
  separate ends. A new revision with a new endpoint replaces the old binding; the old end goes back once no call uses
  it. On every refusal the end comes back with the refusal.

**`withdraw_tool {source, names?}`** (right `offer`)
- The named tools (all of that source's, without `names`) are hidden from the `ok` on. A later call to one is refused
  `tool_withdrawn` as its result. Calls already sent finish and are settled as usual. When no tool and no open call
  uses the offer's end, it goes back to its service.
- **Result:** `ok {withdrawn: [str], open_calls: int}`.

**`refresh {}`** (right `converse`)
- Reads the listings, Registry descriptions and Skills again before the next turn.
- **Result:** `ok {tools: [str], skills: [str], services: [str], cut?: true}`: at most 256 names each; `cut` iff one was
  cut, and `inspect` pages the rest.

**`resolve {call_id, disposition, evidence?, note?, by, under?}`** (right `settle`)
- A person says what became of an unknown effect: `happened` or `not_happened`, with evidence about that call (README
  §5). It says nothing about whether sending again is safe. `by` is the person; `under` (`"principal"` or
  `"delegation"`, as a User Session sends it) is recorded and not otherwise interpreted.
- **Result:** `ok {resolved: call_id}`. The first decision recorded is final.

**`unresolved {}`** (heir end only)
- **Result:** `ok {unknown, resolvers, more?}`: the rest of what did not fit in the last answer.

**`narrow {rights}`** (right `manage`)
- **Result:** `ok {end: EndRef}`, a new end to the Agent with exactly `rights`, transferred with the answer.

**`close {}`** (right `manage`)
- Stops the turn, refuses what is queued, waits for every call sent (a helper's `close` and an owned Sandbox's
  `dispose` only as I.8.2 bounds them), gives every end back, and ends once it carries no unsettled duty of its own
  (I.8.2).
- **Result:** answered last: `ok {unknown?, resolvers?, more?, leftovers?}` (`leftovers` as in I.8.2). While a `task`
  runs, the resolvers go with the `task`'s answer instead (I.8.2).

**`ask {…}`** (right `relay`, a helper's relay end only): Interaction's `ask` request, answered with Interaction's
answer unchanged (I.3.3).

### I.4.2 Ending words (README §6)

The Agent accepts `stop`, `close` and the `Stop` notice (I.8.2). It has no `dispose`: it owns no resource for a caller.

### I.4.3 Offers and tool entries

```
Offer = {
  source:    str,                 # the offerer's name for this line of offers
  revision:  int >= 1,            # 1 first; each change is the next number
  endpoint:  EndRef,              # the target endpoint, shared by every entry of this offer
  delegation?: "none" | "same" | {narrow: {op: str, fields: object}},    # default "none"; I.3.3
  follows?:  Role,                # the offer depends on this binding (e.g. a tool that reaches the Workspace)
  tools: [ToolEntry]              # 1 to 32
}
ToolEntry = {
  # the tool itself
  name:          str,             # ^[A-Za-z0-9_-]{1,64}$, what the Model sees
  description:   str,             # at most 2 KiB
  operation:     str,             # the req.op sent to the offer's endpoint
  input_schema:  JSON Schema of type object,
  revision?:     str,             # the Tool's own revision of this operation: describe.ops[op].revision (README §6)
  # limited mapping: data only
  fixed?:        object,          # fields sent with every call
  input_field?:  str,             # the Model's input goes under this field; absent: merged into req
  paths?:        [str],           # input fields that are paths: resolved against the working directory
  credential?:   {resource: str, scope?: str, field: str},  # a credential reference for (resource, scope) goes in this field
  answer:        "result" | "content",
  # approval
  expect_field?: str,             # the request field that carries `revision` on an approved call (for MCP, "expect")
  any_fields?:   {field: reason}, # fields the operation's specification lets a plan range leave open (I.6.2)
  # effect hints
  effect_group?: str,             # operations that are one effect for the same input
  stop?:         {op: str, field: str},      # how something a call starts is stopped
  files?:        "none" | "changes"          # whether a call may change files of the working Workspace
}
```

- **An entry is the tool's contract and nothing more:** its endpoint (from the offer), operation, input schema and
  revision; a limited argument mapping (`fixed`, `input_field`, `paths`, `credential`, `answer`); its approval fields;
  and effect hints. There are no conditions, templates, loops or chained calls in an entry: a tool that needs more is
  its own executor.
- **The tool revision** the Agent shows and binds approvals to is a string `"<entry.revision or ->/<n>"`, where `n`
  changes whenever the Agent's copy of the entry or its binding changes. `Offer.revision` only orders an offerer's
  changes.
- **The Model's input never overrides the entry.** `op`, the `fixed` fields, the `credential` field, the
  `expect_field` and the `input_field` are set by the entry. An input that names any of them (when merged into `req`) is
  `refused(bad_request)` as the call's result, never silently replaced.
- **The request sent** is `{op: operation, **fixed, <input, or input_field: input>, <credential.field>: ref,
  <expect_field>: revision (approved calls only)}`, with `paths` resolved. Nothing else is added.
- **Answer representations:** `result`: the `ok` value is shown to the Model as JSON, cut to `result_chars`;
  `content`: the `ok` value is `{content: [part], error?: bool}`, parts shown in order, `error: true` shown as a failure
  the tool reported (README §2 rule 1), a part type the Model cannot take named, never dropped. `refused` is shown with
  its reason; `uncertain` with the fixed note that it may have happened and is not repeated.

### I.4.4 Listings

A `listing:<name>` binding is an end plus a **listing rule**: the one the source publishes (`describe.listing`), or one
the binder gives (the owner's `configure`, a creator's `bindings`, a Registry description's `listing` field), which
takes precedence. The rule says how the source's own list answer becomes `ToolEntry` items:

```
ListingRule = {
  list_op:     str,                        # the req.op that lists, e.g. "list"; paged by README §7 {limit?, cursor?} → next
  operation:   str,                        # the req.op of every call, e.g. "invoke"
  name_field:  str,                        # the listed tool's name goes into this request field, e.g. "operation"
  input_field?: str,                       # the Model's input goes under this field, e.g. "input"
  answer:      "result" | "content",
  credential?: {resource: str, scope?: str, field: str},  # put on list and on every call
  expect_field?: str,                      # where an approved call carries the listed item's revision, e.g. "expect"
  delegation?: "none" | "same" | {narrow: {op, fields}},   # as in Offer; default "none"
  prefix?:     str                         # Model-visible names are "<prefix>__<listed name>"; default "<name>"
}
```

- Each listed item `{name, description, input_schema, digest?}` becomes a `ToolEntry` with `operation`,
  `fixed: {<name_field>: <listed name>}`, `input_field`, `answer`, `credential`, `expect_field` from the rule, and
  `revision` from the item's own revision field (for MCP, its per-tool `digest`, `mcp.md` §4.1).
- An MCP server publishes its rule in `describe.listing` (`mcp.md` §4.3); MCP's `list` answer is used unchanged.
- **No rule, no tools** [v0.1]. A source that publishes no rule and was bound without one has no tools: the source is
  failed `no_rule` in `inspect`. The Agent has no built-in rule for any kind of source.
- **`expect` by default on approved calls.** When an entry has `expect_field` and a call to it needs approval, the
  Agent puts in that field the revision the approval was given for. The source then refuses the call if the tool
  changed (`tool_changed`, shown to the Model like the Agent's own); the approval is not used. The check has the
  source's stated limits: for MCP it is not atomic, one listing made just before the call (`mcp.md` §4.2, §5). For a
  server whose tools are guaranteed not to change (`tools_fixed`), MCP checks the field against its fixed digests at
  no extra cost. A call that needs no approval is sent without it.
- Entries are registered with the same checks as an offer; `name_taken` and `bad_contract` items are listed in
  `inspect`, never shown to the Model.

### I.4.5 Standard bindings: no hand-written mapping

A developer using the standard Agent writes no `ToolEntry` or `ListingRule` for a Workspace, a Sandbox or an MCP
server. **The service publishes its own default offer** as part of its contract: the Workspace and the Sandbox in
`describe.offer` (`{tools: [ToolEntry]}`, the same document a Registry description or a session's `descs` may carry),
any other service with operations of its own (a Tool) likewise in `describe.offer`, an MCP server in
`describe.listing`. When the `workspace`, `sandbox`, a `service:<name>` or a `listing:<name>` role is bound, the Agent
reads it and registers it against that binding's end (a `service:<name>` role's entries as `<name>__<entry>`, with the
same checks as an offer; without a published offer, the `offer` or the declared operations of its description); a new end for the role means reading it again (I.7). An explicit
`offer_tool` or rule replaces the published one. For a service that publishes none, an optional SEL helper
(`entelia_std`) builds the document as data; the Agent never has service-specific tool code. **An MCP server with
`ends: bound`** (`mcp.md` §3) is never bound from a Registry `lookup`, whose plain duplicate carries nothing: whoever
binds the Agent passes an end that server made by `derive` or `narrow {tools}` (a User Session through
`tools.<name>`, `session.md` §4.4).

### I.4.6 Notices the Agent sends

| Notice | To | When |
|---|---|---|
| `admin_end {end}` | the creator, on the creation channel | at creation, with `admin: "separate"` |
| `handover_end {end}` | the creator, on the creation channel | at creation, with `handover: "separate"` |
| `stale {source, role, binding}` | an offerer, on its offer channel | the binding its offer `follows` changed (I.7) |
| `ended {unknown?, resolvers?, more?, leftovers}` | the end a `Stop` came on | when the Agent ends after `Stop` (I.8.2) |
| `handover {unknown, resolvers, more?, leftovers?}` | the end holding `handover`, the designated party (I.8.2), only if there is one | in place of the last answer when the heir's channel is already closed, or after it when the heir's channel closed before it took every resolver; the designated party becomes the heir |

### I.4.7 As a session target (`session-target/v1`)

The Agent meets `session.md` §4.4 with no adapter:

| `U` sends | The Agent takes it as |
|---|---|
| `env` (an end to the session's Registry) | the `registry` binding; the `model` binding (and any other role the creation parameters name in `lookups`, such as `interaction`, `auth`, `provider:<name>`) is then obtained by a named `lookup` through it before the first turn, so `model` is not needed at creation in this case |
| `tools.<name>` (derived ends) | the binding of a role by `<name>` and `descs.<name>`: a basic role by its name (`workspace`, `sandbox`, `auth`, …; `interaction` also for `kind: interaction`); `provider:<name>` for `kind: agents \| provider`; `listing:<name>` for a listing source only (`kind: mcp`, or a description carrying a `listing` rule; its rule from `describe.listing`, I.4.4); `service:<name>` for any other service, its tool entries from its published `describe.offer`, else from `descs.<name>` (`offer {tools}` or declared `operations`), I.4.5 |
| `delegation.<name>` in the target's `init` **[v0.1]** | that binding's `delegation` (I.3.3; default `none`): whoever configures the target states how each of its ends may reach a helper, since the binding comes with no request that could say it [change 15] |
| `once: true` | task mode: the conversation is the one `task` and the Agent closes after answering it |
| `home`, `descs`, `stream` | the archive location, the services' descriptions, the stream reference for inference deltas |
| the target's `init` | creation parameters (system instructions, features, limits, `approval`, `skills`, `timing`, `lookups`); `admin: "separate"` when `U` has a managing party |
| (Agent → `U`) `admin_end {end}` | the separate `admin` end, which `U` passes unused to the managing party |
| `task`, `message`, `steer` with `{text?, input?}` | as I.4.1; `steer` without `apply` is `"next"` |
| `configure {settings}` | `configure` with the user-settable fields of `settings` (`user_instructions`, `features`, `approval`, `limits`, `working_dir`, `disabled_skills`, `apply`). `bindings` inside `settings` is `refused(bad_request)`. `U`'s owner end never holds `admin` |
| `inspect {}` | as I.4.1; the answer includes `progress` |
| `resolve {…, by, under}` | as I.4.1; `under` accepted |
| `stop`, `close`, `refresh`, `unresolved` | as I.4.1 |
| the `Stop` notice (on the spawn channel, which holds `manage`) | as I.8.2 |

- `handover` is not among what `U` sets: a session target runs with `handover: "none"` unless the target's `init`
  names a designated party. The managing party that receives the `admin` end is not thereby one.
- A missing `model` after the lookups makes every `task` and `message` `refused(init_failed: no model)`.
- Every `session-target/v1` operation the Agent does not have is `refused(unknown_op)`.

## I.5 Results

### I.5.1 Refusals

| Reason | Operations | Meaning |
|---|---|---|
| `bad_request` | all | malformed request; `inspect`: a bad cursor |
| `too_long` | `task`, `message`, `steer`, `instruct` | above `message_chars` (or the system limit) |
| `too_large` | all | the request is larger than any answer could carry |
| `unknown_op` | all | the Agent has no such operation |
| `unbound` | all | the end is a plain duplicate and carries nothing |
| `not_permitted` | all | the end lacks the operation's right |
| `conflict` | all | the key was used with another request |
| `busy` | `task`, `message` | the inbox or the state has no room; nothing was done |
| `closed` | all but `inspect`, `stop`, `unresolved`, and `resolve` of an entry still the Agent's own | the Agent is closing or closed |
| `closing` | `close` | a second `close` |
| `init_failed: <why>` | `task`, `message` | the Model binding cannot be had |
| `context_full` | `task`, `message` | the conversation cannot be made to fit before the turn starts |
| `bad_binding` | `task`, `configure` | an `EndRef` not transferred with the call, or a malformed `Listed` |
| `no_turn` | `steer` | nothing is running, or the turn was answered first |
| `unknown_feature`, `required`, `above_ceiling` | `configure` | no such feature; turning `model` off or releasing it with no new one; a limit above its ceiling |
| `bad_contract: <field>`, `not_transferred`, `name_taken`, `reserved_name`, `stale_revision`, `too_many_tools`, `feature_off` | `offer_tool` | the offer is invalid, its end was not transferred, a name is held, a name is the Agent's own (I.3.2), not the next revision, too many tools, `tools` is off |
| `unknown_offer` | `withdraw_tool` | no such source from this end |
| `stopped` | `refresh` | a `stop` arrived first |
| `unknown_effect`, `already_resolved` | `resolve` | no such unknown effect (or one already handed over); it was decided before; or the Tool's own refusal of the evidence |
| `not_yours` | `unresolved` | not the heir end |
| `wider` | `narrow` | a right the asking end lacks |
| `unavailable` | `ask` | no `interaction` binding to relay to |

**Results of the Model's calls** (shown to the Model and in `inspect`, never to the caller): `unknown_tool`,
`tool_withdrawn`, `tool_changed`, `bad_request`, `uncertain_not_repeated`, `unresolved_effects`, `not_approved[: why]`,
`not_authorized`, `no_credential[: why]`, `not_run`, `stopped`, `skill_disabled`, `unknown_skill`, `plan_pending`,
`bad_plan: <why>`, `unknown_helper`, `too_many_helpers`, `unavailable`, `given_up: no close answer`; `no_answer:
<what>` when a deadline passed (I.9); [v0.1] `expired`, a question to the user that nobody answered in time, never a
denial (I.6.2).

### I.5.2 What the caller does

| Answer | What to do |
|---|---|
| `ok` with `status: completed` | Done |
| `ok` with `status: stopped`, `limit` or `failed` | The turn ended early; `reason` says why. Effects listed in `unknown` may have happened |
| `ok` with `unknown` | Settle each with `resolve`, or pass the `resolvers` on. Do not repeat the work before it is settled |
| `refused(busy)` | Nothing was done. Send again later under a new key |
| `refused(init_failed: …)` | The Model binding failed. `configure` a new `model` binding, or `close` |
| `refused(not_permitted)` / `refused(unbound)` | Ask the owner for a narrowed end |
| `refused` on `offer_tool` or `configure` | Nothing was registered or changed; the ends came back |
| `stale` notice (offerer) | The binding your offer follows changed; send a new revision bound to the new end, or withdraw |
| `ended` notice (after `Stop`) | Settle or pass on `unknown`; report `leftovers` to whoever owns those resources |
| `handover` notice (the designated party) | You are now the heir: take the resolvers, ask `unresolved` for the rest while `more`, and settle or pass them on |
| a leftover with `ep` (a helper or Sandbox given up) | You now hold that end: a late answer to the Agent's repeated `close` or `dispose` comes to you; use it under that executor's Part I (`inspect`, `unresolved`, `close`; `dispose`) |
| no answer yet | Not a failure. The Agent holds no Worker while it waits |

A Worker lost at any point changes nothing a caller sees.

## I.6 Effects

### I.6.1 The Agent's own

The Agent has no outside effect of its own; every effect is a call through a binding, under that service's contract.
Its operations are effect-free except through the calls a turn makes. A turn's answer follows README §2 rule 5: `ok`
with `status`, naming every unknown effect. Its wake-ups (I.9) have no outside effect.

**The class of each call is its service's** [v0.1]. Whether a call may leave an outside effect (and so may answer
`uncertain` with one) is what that service's `describe` says of the operation (`tool.md` §4.3: `class`, `effect_free`);
the Agent assumes no class for any service. A credential request is a call like any other: its class is the one Auth's
`describe.effects` gives (`auth.md` Part I), and an `uncertain` answer to it is an unknown effect (I.6.3).

### I.6.2 Approvals

README §6's rule, with Interaction's fields (`interaction.md` §4.5). Which calls need approval is the owner's
`approval` list.

- **What an approval binds:** `binding` (`"<role>#<n>"`, the binding number of I.2.2), `operation`, `revision` (the tool
  revision string, so a changed offer or a changed Tool both ask again), `scope` (the binding's end's authority as its
  service states it, or `null`; for an entry with `credential`, also the credential's `{principal, resource, scope}`),
  and `input_digest` over every field of the request to be sent (`op`, the `fixed` fields, the input, the
  `expect_field`) after `paths` are mapped; the credential reference, obtained after the approval, is the one field left
  out.
- **How long:** `expires {uses, until?}`: a number of calls (default 1) and, optionally, `"turn:<seq>"`. An approval
  has no expiry by time.
- **Read from `choices`, never from text** [v0.1]. Every approval and plan question names its answers explicitly:
  `choices: ["approve", "deny"]` (and `["done", "deny"]` for consent). Only an `ok` answer whose `answer.choice` is
  `"approve"` (`"done"` for consent) is a yes; `deny`, any other choice, free text, `refused` and `uncertain` are no.
  Before a call is sent, every bound field is checked again against the request about to be sent; any difference
  means asking again.
- **Expiry is not denial** [v0.1]. A question unanswered within `question_wait_ms` (I.9) is withdrawn and its outcome
  is `expired`: the call's result is `expired`, a plan's `{approved: false, expired: true}`, a consent's `expired`.
  Interaction's own expiry answer (`refused(expired)`, `interaction.md`) is taken the same way: `expired`, never a
  denial. The Model
  may ask again; a denial is never asked again by the Agent.
- **A cut input is never approved.** Interaction always gets the whole request. A request too large for one question
  cannot be approved by digest: it is covered only by an approved plan step whose `range` contains it (below), or the
  call is `refused(not_approved: too_long)` as its result.
- **Plan approvals carry an explicit input range.** A plan step names `binding`, `operation`, `revision`, `scope` and
  `range` instead of `input_digest`. `range` names **every** field of the request (except `op`, the credential
  reference and the `expect_field`) with one of `{is: value}`, `{one_of: [value]}` (≤ 16) or `{under: path}` (a mapped
  path field). A request with a field the range does not name, or outside it, is asked again. A plan step lasts
  `expires {uses, until: "turn:<seq>"}`, both shown.
- **No open field by default.** `{any: <reason>}` only for a field the entry's `any_fields` names, with the reason its
  operation's specification gives. Repeat safety is never such a reason; an offer or published entry whose
  `any_fields` gives none is refused `bad_contract: any_fields`.
- **How a plan is asked.** A plan approval is optional, never a required step, and there is no shared Plan standard.
  Only the Model proposes one, through the Agent's own tool `agent__plan`, shown while `interaction` is bound and some
  shown tool needs approval:

  ```
  agent__plan {reason: str (≤ 1 KiB),
               steps: [{tool: str, reason: str (≤ 512 chars),
                        input: {field: {is: v} | {one_of: [v]} | {under: path} | {any: true}}}],   # 1 to 20 steps
               uses?: int}                    # calls each step allows, default 1, at most `turn_tool_calls`
  ```

  The Agent checks the proposal against its own state (every `tool` shown and needing approval; every field named is
  in the tool's input schema, and a field not named must be absent from a call the step covers; `under` only for a
  `paths` field; `{any: true}` only for a field the entry's `any_fields` names, whose reason is the entry's, never the
  Model's), turns each step into the step above for the request that would be sent (the entry's `fixed` fields as
  `{is}`, `paths` mapped, the step's `binding`, `operation`, `revision` and `scope` as of that moment) and records it
  as the one plan candidate; a proposal that fails a check is the tool's result `bad_plan: <why>`, and a second one
  while a candidate is out is `plan_pending`. Then it sends Interaction one `ask {kind: plan, choices: ["approve",
  "deny"], about: {plan: [step], expires: {uses, until: "turn:<seq>"}}}` with every step whole, each exactly `{tool,
  reason, binding, operation, revision, scope, range}` (`interaction.md` §4.2: at most 20 steps). Only `choice ==
  "approve"` on exactly those steps approves them, as plan steps with that `expires`; the tool's result is `{approved:
  bool, steps: int}` either way. Each later call is compared with the approved steps before it is sent (the re-check
  above); a call outside every step is asked on its own. **The Agent never asks a plan by itself**, and never because
  an input is large.

### I.6.3 Unknown effects and sending again (README §5)

- The Agent never sends a call again by itself. An `uncertain` answer is kept as an unsettled entry and shown to the
  Model as "may have happened; not repeated". This holds for every call that may have an effect by its service's class
  (I.6.1): a tool call, an inference by a Model not of class `read`, an archive write, a stop operation, and [v0.1] a
  credential request.
- The Agent adds no `origin` (or any other attribution field) to a tool call: a request carries only what the Model's
  call and the tool entry make of it. Which session an effect belongs to follows from the per-session end the call came
  through (each session derives its own end of a service, `session.md` §4.4), never from a field the Agent writes.
- A later call with the same effect (same binding role, operation, fixed fields and input, or the same `effect_group`;
  for a credential, the same Auth operation, resource and scope) is `refused(uncertain_not_repeated)` while the entry is
  unsettled, unless the service's `describe.effects.repeat_safe` names the operation **and** its `check_effect` has
  reported the first call fenced. Then it is sent under a new key; the first entry stays.
- An entry is closed only by evidence about that call (the service's `reconcile` or `check_effect`, or a person's
  `resolve`), or by `superseded`.
- **`inspected`**: the Agent never claims an inspection of its own. A person's `resolve {disposition: not_happened,
  evidence}` is passed to the service's `check_effect`, which allows it only while the call is fenced and only if the
  evidence decides the effect by the operation's own rule.
- **`superseded`**: asked only when **all** hold: the service reported the first call fenced; the later call went
  through the same binding (never a later binding of the role), with the same `scope` and the same `input_digest`; the
  operation is in `describe.effects.supersedable`; the later result is `ok` and not a reported failure. The service
  may still answer `not_superseding`; then the entry stays.
- At most 64 unsettled entries. Room is reserved before sending: a call that could answer with an unknown effect is
  sent only while unsettled entries plus such calls still open are fewer than 64, so every unknown effect is always
  recorded. Without room, new calls that may have an effect are refused `unresolved_effects`, archive writes wait,
  and a turn whose Model may have effects ends `limit`; nothing is forgotten.

## I.7 Concurrency

- **One turn at a time.** `message` and `task` are served in the order accepted. `stop`, `steer`, `inspect`,
  `configure`, `instruct`, `offer_tool`, `withdraw_tool`, `resolve` and `Stop` are served while a turn runs.
- **Repeats:** the same key and request gets the recorded answer until the caller releases the key (README §1).
- **`steer` is never lost to the final answer.** A `steer` answered `ok` is applied in that turn: a final text from an
  inference that did not show it is not the answer; one more inference is made. With no inference left, the turn ends
  `status: "limit"`, `reason: "steer_unapplied"`. A `steer` that arrives after the turn's answer is `refused(no_turn)`.
- **Changes take effect at defined points.**
  - A tool offered or withdrawn: from its `ok`. An inference already sent keeps what it showed; a call it returns to a
    changed tool is refused `tool_changed` and the Model is asked again with the new schema; a call to a withdrawn one
    is refused `tool_withdrawn`.
  - Instructions: at the next inference, or at once with `apply: "now"`.
  - A feature turned off: no new request for it; open calls finish and are settled; its tools and text leave the next
    input.
- **A binding changes at once, with everything that depends on it.** A `configure` never waits for calls in flight.
  From its `ok` on, when a role gets a new end (or is released):
  1. the role has a new binding number, so every tool revision of that role changes; calls already sent stay with the
     old end, are answered there, and their answers are reported as of the old binding (`late` if their turn is over);
     the old end goes back after its last call;
  2. the role's published tools are read again from the new end before the next inference;
  3. every offer with `follows: <role>` is stale: its tools are hidden and the offerer gets a `stale` notice; it comes
     back only with a new revision (or is withdrawn);
  4. every context source the role supplies (project instructions, Skills, files read) is read again before use;
  5. approvals naming the old binding never match again;
  6. work not yet sent on the old end is refused `tool_changed`.
- **A Workspace switch additionally** resets the working directory, closes helpers made with ends of the old
  Workspace, finds Skills again, and re-attaches the Sandbox explicitly: a Sandbox the Agent made is disposed of once
  its commands have ended and a new one is made for the new Workspace when next needed; a Sandbox that was bound to the
  Agent is hidden until the owner binds a Sandbox again (I.8.4).
- **Sources can change under the same end.** Files and Skills may change while the Workspace end stays the same: the
  Agent reads a context source again after anything that may have changed it (a call with `files: "changes"`,
  `refresh`, a differing version) and never uses an answer read for an older state of that source.

## I.8 Lifecycle

### I.8.1 Creation

Creation parameters: `bindings` (`{role: EndRef}`, ends transferred with the spawn; `model` unless a session target
looks it up), `lookups` (`{role: name}`, roles had by a named `lookup` through the `registry`), `system`, `features`,
`limits`, `approval`, `skills` (Skill locations), `once`, `home`, `stream`, `admin`, `handover`, [v0.1] `timing`
(I.9), and the session-target inputs of I.4.7. No Workspace is required. With `admin: "separate"` the `admin_end`
notice is the first thing the Agent sends.

### I.8.2 Stop, close and ending

- **`stop`** ends the current turn only (I.4.1).
- **`close`** stops the turn, refuses queued work `closed`, waits for every call sent, cancels started commands,
  closes helpers (bounded, below), gives every end back, then answers last and ends once it carries no unsettled duty
  of its own (below).
- **The `Stop` notice.** From an end with `manage`, `Stop` is taken as a `close` with no requester. It ends only when
  nothing it sent is open (README §6: read and ended are two facts). What `close` would have answered goes in an
  `ended {unknown?, resolvers?, more?, leftovers}` notice to the end `Stop` came on, transferring the resolvers (the
  rest by `unresolved` on that end). A `Stop` from an end without `manage` is dropped.
- **Who receives the resolvers.** They go with exactly one last answer: a running `task`'s answer if there is one (a
  `close` or `Stop` during a `task` included: the task's caller gets them), else the `close` answer, else the `ended`
  notice. The others name the same `unknown` without resolvers. The end that receives them is the **heir**; it may ask
  `unresolved` for what did not fit (`more: true`).
- **A helper that never answers `close`.** No such wait is endless while `close_waits_ms` is on (I.9). The parent
  sends its helper's `close` and, with no answer, sends the same `close` again (the same key and request, so README §1
  makes it a repeat that can do nothing twice): at most **3 sends**, each followed by a wait of **10 s, 30 s and 60 s**
  (`close_waits_ms`). With no answer after the last wait, the helper is **given up**: it is named in `leftovers` as
  `{what: "helper <n>", out: {no_close_answer: 3}, ep}`, and the parent's end to it (`ep`, which still carries its
  open `close` and the right to its `unresolved`) is transferred to the heir with the last answer, so the helper's own
  unsettled duties stay reachable by someone; ends the parent made for the helper and has not passed are given back to
  their services. A missing answer is never evidence about anything the helper did: its effects are neither settled
  nor inherited by the giving-up. A late `close` answer that arrives before the last answer is taken as usual (its
  resolvers inherited). The same policy holds for a helper `close` sent during a turn (`agent__close`, a Workspace
  switch); there the given-up helper's end is kept until the last answer hands it over. With no heir to take it
  (below), the given-up helper and its end stay with the Agent, which does not end.
- **An owned Sandbox's `dispose`** follows the same policy: repeated under the same key, then given up as `{what:
  "sandbox", out: {no_dispose_answer: 3}, ep}` with its management end handed over the same way. **Giving up is never
  success**: it hands the duty over. [v0.1] A `dispose` answered `uncertain` (the Sandbox could not confirm that the
  runtime is gone, `sandbox.md`) is handed over the same way, as `{what: "sandbox", out: <the answer>, ep}`; a
  `dispose` answered `refused` is a leftover and its end goes back.
- **Ending carries no duty of its own.** The Agent ends only when every unknown effect it holds is settled, or handed
  over with its resolver to an heir. **Giving a resolver end back to its service is not a hand-over** (the service's
  ledger keeping the entry is a record, not responsibility), and the Agent never does it to be able to end:
  - an entry whose `resolver` the service refused stays the Agent's own: the Agent keeps that binding's end, asks
    `resolver` again on a stated policy (`resolver_wait_ms` after the refusal, 60 s by default, then doubling up to
    `resolver_max_ms`, 1 h; with no count limit, since the duty cannot be dropped), keeps serving `resolve` for it, and
    lists it in `inspect`;
  - if the heir's channel closes before it took every resolver (or is closed when the last answer would be sent), the
    rest is handed in a `handover` notice (I.4.6) **only to a party designated for it**: the end that holds the right
    `handover` (I.3.1), while its channel is open and it is not the heir that went away. It becomes the heir. The duty
    never goes automatically to the holder of the `admin` end, nor to any other end;
  - with no designated party (`handover: "none"`, or its end gone), the entries stay unsettled, the Agent keeps their
    resolver ends and does not end; it holds no Worker between wake-ups, and `inspect` and `resolve` stay served
    through any end that still has those rights.
- **`leftovers: [{what, out, ep?}]`** names what was not cleaned up: an owned Sandbox whose `dispose` was not `ok`, or
  given up (with `ep`), a started command whose cancel was not `ok`, a helper whose `close` was refused, a helper given
  up (with `ep`).
- **A refused `task`.** A `task` refused (`bad_request`, `too_long`, `busy`, `bad_binding`, `init_failed`) by an Agent
  that has never had a turn and holds no unknown effect ends the Agent: it was made for that one task, nothing went
  out, and nothing is answered last. In any other case a refused `task` is only refused.
- **The Agent ends** after a `task`'s answer, after `close`, after `Stop`, or after a refused `task` as above, each only
  once nothing it sent is open (a given-up helper's `close` handed over counts as closed for it) and no unsettled duty
  is its own. Its live wake-ups are ended with it.

### I.8.3 Turn ended and effects settled are two facts

A turn's answer (`message`) means the turn ended; it does not mean every effect is settled. A call still open when a
turn is answered (after `stop`, or past its deadline) is answered later. **A deadline ends the wait, not the call**
(README §8c) [v0.1]: the late answer is digested (its result enters the transcript as `late`, an unknown effect it
produced becomes an unsettled entry named in the next answer, in `inspect` and with the last answer's resolvers; ends
it returns are taken back; a credential it brings is kept), but it is never used as the result of a turn that moved
on. **It is read against what was recorded when the call was sent** [v0.1]: the end and binding it went to, the tool
revision, the principal, the authority (scope, approval) and what the call could do (its effect class, the entry's
`stop`, `files` and `answer`), never against the binding, tool or Model active now. A credential is kept only for the
principal and binding it was asked under; an unknown effect is named on the binding the call went through. A `task`'s answer is the last one, so it comes only once every call is answered.

### I.8.4 Sandbox lifetimes

- **Logical:** one Sandbox per Agent and Workspace. The Agent makes and attaches it through its `provider` binding when
  the `sandbox` feature takes effect (attached to the working Workspace, or standalone with no Workspace), and holds
  its management end. A Sandbox bound by the owner is used as it is and never disposed of by the Agent.
- **Physical:** the runtime is the Sandbox's business: made at its first `run` or `start`, reused by later ones,
  suspended or disposed when idle by the Sandbox's policy (`sandbox.md`). The Agent never decides it.
- **Workspace switch:** the Agent never rebinds a Sandbox. It disposes of the one it made once its commands have ended
  and makes a new one for the new Workspace (I.7).
- **Ending:** the Agent disposes of the Sandbox it made before it ends; a `dispose` that is not `ok` is a leftover, and
  one never answered (or answered `uncertain`) is handed over as I.8.2 says.

### I.8.5 Lifetime and clean-up

What leaves the Agent, and when; nothing in flight, pending or owed leaves:
- answered requests: on the caller's `release` (README §1);
- transcript events: once archived (or, with `archive` off, knowingly) and summarized;
- unsettled entries: only once settled and told, or handed over with their resolvers;
- approvals: when their uses or their turn are used up, or their binding changes;
- withdrawn or replaced offers and released bindings: once their end has gone back;
- helpers: when they have ended and their resolvers have been taken, or when given up and their end handed over (I.8.2);
- the plan candidate: when Interaction answers it, its work is gone, or its turn ends; approved plan steps as approvals;
- Skills: when stale and not read again, on a Workspace switch, or with `skills` off;
- files read: when stale, or beyond the newest `files_kept` (default 256);
- [v0.1] a wake-up: when it has woken the Agent, or when no open deadline needs it (its end is given back), or at the
  end.

## I.9 Limits

- **Limits** (policy defaults, README §8a; each has a ceiling): tool calls per turn 32, inferences per turn 40, calls
  in parallel 4, inbox 8, unknown effects kept 64, helpers 2, helper depth 1, offers 16, tools 128, sources 64, Skills
  listed 64, Skills loaded 8, ends to the Agent 64, disabled Skill names 64, plan steps 20 (`interaction.md`'s limit)
  with one plan candidate at a time, `resolver_max_ms` 3 600 000, [v0.1] tracked wake-ups (`waits`) 2. At a limit, the
  new request is refused; nothing held is forgotten.
- **Timed settings** [v0.1] are the only waits the Agent measures. Each is a field of the creation parameter `timing`,
  a reference-implementation default (README §8a), on by default, `null` to turn it off (that wait then has no bound),
  set at creation and never changed by `configure`:

  | Setting | Default | What passes when it is due |
  |---|---|---|
  | `call_wait_ms` | 600 000 | a call a turn or a step waits on: a source read or listing counts as failed; an inference ends the turn `failed`, reason `no_answer`; a tool call's result is `no_answer: outcome unknown` and its answer, when it comes, is `late` |
  | `question_wait_ms` | 600 000 | a question to `interaction` (approval, plan, consent, a relayed `ask`): withdrawn, outcome `expired` (I.6.2) |
  | `helper_wait_ms` | 3 600 000 | a helper's `task` or `message`: a **waiting limit, not a forced end**: the work's result is `no_answer: still working`; the helper goes on, its answer later is `late` and its unknown effects are inherited |
  | `close_waits_ms` | [10 000, 30 000, 60 000] | a helper's `close` or an owned Sandbox's `dispose` sent again after each wait, then given up and handed over (I.8.2) |
  | `resolver_wait_ms` | 60 000 | a refused `resolver` asked again, the wait doubling up to `resolver_max_ms` (I.8.2) |

  - **How a deadline wakes the Agent.** The Agent keeps each deadline in its committed state and, for the earliest
    one, makes its own `std.wait` executor (`timing.md`) that ends the Agent's rest after that time (Part II). It
    needs no binding and no other service, so every configuration, the Model-only one included, acts on its deadlines
    with no other traffic. A deadline is never acted on before its time. **No latency bound is promised**: the Wait
    notifies once after the time when it is given a chance to run, and scheduler fairness is not a deadline; lateness
    is an operational metric. While a Wait is tracked the Agent makes at most one new Wait per slice (60 s,
    `timing.md`): a due that appears earlier than that Wait within the slice moves the newest tracked Wait to it
    (`earlier {until_ms}`), so it is acted on by its time + one slice, or at the next message of any kind before.
  - **Never evidence.** A call that may have an effect is never forgotten by a deadline: the Agent does not end while
    it is open. A wake-up is never proof that something did or did not happen.
- **Budgets are in the Model's units**: the input is filled up to the Model's `describe` `context_tokens` less
  `output_tokens` (`model.md` §4.2), estimated per text; `limits.request_chars` is used only when `describe` gives
  `null`. Character limits (`message_chars`, `result_chars`) bound only what one message or result may be.
- **The Agent manages only its own task budget**: the per-turn limits and the context fill. Spending across Agents is
  the Provider's and the Model backend's policy; the Agent keeps no per-end Model limit and no budget of another
  executor. A helper's budget is its own.
- **Nothing is dropped silently.** If the never-cut items of I.1.3 do not fit, the turn ends with that reason.
- **Never compacted:** instructions, bindings, approvals, open work, unknown effects, loaded Skill bodies.
- **State is bounded** (`bounds.state`). The transcript leaves state when archived and summarized. Lists are paged
  (README §7).

## I.10 Examples

A plain executor creates an Agent with a Model end only, offers it one tool, and gives it a task. No Session, Registry
or Provider is involved:

```python
class Asker(StandardExecutor[AskerState]):
    type = "example.asker"
    control_field = "phase"

    @handle(P.Reply)
    def answered(self, ctx, m):                     # handlers only record
        if m.key == 1:
            ctx.state.result = m.out                # ok TurnResult, or refused: nothing was done

    @state(Phase.START)
    def start(self, ctx):
        s = ctx.state
        model = ctx.duplicate(s.model)                      # a Model end duplicates with the same rights
        s.agent = ctx.spawn("std.agent", lambda me: {"bindings": {"model": P.ref(model)}})
        ctx.transfer(model, via=s.agent)
        counter = ctx.duplicate(s.counter)                  # our own word-count executor
        ctx.transfer(counter, via=s.agent)
        ctx.send(s.agent, P.Call(0, {"op": "offer_tool", "offer": {
            "source": "wc", "revision": 1, "endpoint": P.ref(counter),
            "tools": [{"name": "count_words", "description": "Count words in a text.",
                       "operation": "count", "input_schema": {"type": "object",
                       "properties": {"text": {"type": "string"}}, "required": ["text"]},
                       "answer": "result"}]}}))
        ctx.send(s.agent, P.Call(1, {"op": "task", "text": "How many words are in 'to be or not to be'?"}))
        ctx.enter(Phase.WAIT)                               # WAIT has no function: it rests until answers come
```

The caller handles three outcomes of `task`: `ok` with a `status`, `refused` (nothing was done), and names in `unknown`
(here none, since `count` only reads).

## I.11 One Agent, five configurations

The same `std.agent`, with no code of its own per case; only bindings, features and settings differ:

| Configuration | Bindings | Features on | What happens |
|---|---|---|---|
| **Chat** | `model` | `compaction` (optionally `archive` with an `archive` binding) | only `describe:model` is asked; every round is an inference and its answer |
| **Coding** | `model`, `workspace`, `provider:sandbox` (the Agent's own Sandbox; a bound `sandbox` only to share one knowingly), `interaction` | `workspace`, `instructions`, `skills`, `sandbox`, `compaction`, `archive`; `approval: ["sandbox__*", "workspace__write"]` | project instructions and Skills from the Workspace; the Agent's own Sandbox made and attached at first need; approvals through Interaction; a switch re-attaches |
| **MCP automation** | `model`, `listing:<server>` (a `bound` server's derived end), `auth` | `listings`; `once` | a plain executor sends one `task`; the server's published rule maps MCP's `list`; approved calls carry `expect`; unknown effects come back with resolvers |
| **Multi-subagent** | `model`, `workspace`, `provider:agents`, `interaction` | `helpers` (`relay` optional), `limits.helpers` > 1 | the Model starts parallel helpers with `agent__task`/`agent__start`, talks to long-lived ones with `agent__message`/`agent__steer`, and closes them; each helper is this same Agent |
| **Edge** | `model` (a local Model), optionally `workspace` (a local Workspace) | `workspace`, `compaction`; no `archive`, `registry`, `provider` or `interaction` | small limits; no approvals asked (calls needing one are refused `not_approved: no one to ask`); runs with no Session, Registry or Provider (I.10) |

---

# Part II: reference implementation

Binding on SEL's `std.agent` only, under README §8a. Handlers digest messages into state; state functions decide, send
and commit; one responsibility per state function and one logical step per activation; nothing in Worker memory.

## II.1 What it provides

A conversation as an executor: it takes requests (`task`, `message`), asks a Model, calls the tools it holds ends for,
and answers with a final text, keeping every unknown effect until it is settled or handed over. It is usable by any
executor with a Model end (I.10), by a User Session as a `session-target/v1` (I.4.7), and by another Agent as a helper.
It provides no resource of its own: every outside effect is a call to a bound service.

## II.2 Message inventory

**Received.** Calls carry a key; notices do not. "Defer" names its condition (II.3, H4).

| Message | From | Keyed | Answer forms | Handler |
|---|---|---|---|---|
| `task`, `message`, `steer`, `stop`, `configure`, `instruct`, `inspect`, `offer_tool`, `withdraw_tool`, `refresh`, `resolve`, `unresolved`, `narrow`, `close` | an end to the Agent holding the right (I.3.1); `unresolved` from the heir | yes | I.4.1 (`ok` or `refused`; never `uncertain`) | H5–H19 |
| `ask` | a relay end | yes | Interaction's answer, unchanged | H20 |
| any call: unknown op, too large, unbound, not permitted, a repeat, no room | any end to the Agent | yes | `refused(…)`, the recorded answer, or deferred | H1–H4 |
| `release {below}` | an end to the Agent | no | none | H21 |
| `Stop` | an end with `manage` (else dropped) | no | none (`ended` at the end) | H22, H23 |
| `withdraw {key}` | a relay end (a relayed `ask`); any other end: a stray | no | none | H24, H25 |
| `env {ep}` | the creation channel, first time | no | none | H26, H27 |
| `ended {…}` | a helper end | no | none | H47 |
| `woke {id}` [change 1] | a Wait's spawn channel | no | none | H50 |
| a Wait's end given back with no `woke` [change 1] | a Wait's spawn channel | – | none | H51 |
| a reply to a call the Agent sent | the end it was sent to | yes (our key) | as that service's Part I | H28–H49 by `PendingCall.purpose` |
| our own call returned unread | a returned channel | yes | taken as `refused(returned)` | `on_call` |
| any other standard message (`member`, `leave`, `offer`, `consent`, `moved`, `prompt`, `respond`, `resolved`, `not_admitted`, an unexpected `stale` or `admin_end`) | any | – | none | H25 |

**Sent.** Every call is keyed by the Agent's own counter (`next_key`), recorded in `calls` with its `PendingCall` in the
same commit, and released when answered (`release {below}`).

| Role (end) | Operation | Purpose | Answer forms it takes | Sent by |
|---|---|---|---|---|
| `registry` | `lookup {name}`; `list {cursor?}` | `LOOKUP`; `REG_LIST` | `ok {end}` / `refused`; `ok {entries, next?}` | `DISCOVER` |
| `registry` (session) | `member`, `leave` | – (notices) | none | `DISCOVER`; `HANDOVER` |
| `provider:<name>` | `prov {type, def}` (`std.sandbox`, `std.agent`, a role by name) | `PROV`; `HELPER` | `ok {end}` / `refused` | `DISCOVER`, `PREPARE_SANDBOX`; `RUN_HELPERS` |
| any binding with a `describe` | `describe` | `DESCRIBE` | `ok {…}` / `refused` | `LOAD_TOOLS` |
| `listing:<n>` | the rule's `list_op {cursor?}` | `LIST` | `ok {tools, next?}` | `LOAD_TOOLS` |
| `workspace` | `read` (project); `list`/`glob`/`search`, `read` (Skills); `read` (Skill body); `narrow` (archive, Sandbox, helper) | `PROJECT`; `SKILL_LOCATE`, `SKILL_INDEX`; `SKILL_BODY`; `WS_NARROW`, `HELPER` | `ok {text, version?}`, `ok {names}`, `ok {end}` / `refused` | `LOAD_INSTRUCTIONS`; `DISCOVER_SKILLS`; `LOAD_SKILL`; `DISCOVER`, `PREPARE_SANDBOX`, `RUN_HELPERS` |
| `model` | `infer` (turn); `infer` (summary) | `INFER`; `SUMMARY` | `ok`, `refused`, `uncertain` | `INFER`; `COMPACT` |
| `archive` | `write {path, text, exclusive: true}` | `ARCHIVE` | `ok`, `refused(exists)`, other `refused`, `uncertain` | `ARCHIVE` |
| `interaction` | `ask {kind: approve \| plan, choices}`; `ask {kind: authorize, choices}`; a relayed `ask` | `APPROVE`, `PLAN`; `AUTHORIZE`; `RELAY` | `ok {answer: {choice, note?}}`, `refused` (`withdrawn`, …), `uncertain`, `refused(expired)` | `APPROVE`; `AUTHORIZE`; `RELAY` |
| `interaction` | `withdraw {key}` | – (message) | none (the question's own answer follows) | `WITHDRAW_QUESTIONS` |
| `auth` | `acquireCredential {resource, scope?}`; `resolveAuthorization {pending}`; `derive` (helper) | `CREDENTIAL`; `HELPER` | `ok {cred}`, `ok {authorize, pending}`, `refused`, `uncertain {call_id}` | `AUTHORIZE`; `RUN_HELPERS` |
| a Tool binding (`offer:<id>`, `listing:<n>`, `service:<n>`, the published offers of `workspace` and `sandbox`, `interaction`'s `ask`) | the entry's operation (I.4.3) | `INVOKE` | `ok`, `refused`, `uncertain {call_id}` | `INVOKE_TOOLS` |
| the started call's binding | the entry's `stop.op` | `STOP_STARTED` | `ok`, `refused`, `uncertain` | `CANCEL_WORK` |
| a Tool binding (an `auth` binding included) | `reconcile`, `check_effect`, `record_resolution`, `resolver` | `RECONCILE`, `CHECK`, `RECORD`, `RESOLVER` | `tool.md` §4.2 | `SETTLE_EFFECTS` |
| `sandbox` (owned, management end) | `bind {ws}` (with the narrowed end transferred); `dispose` (repeated under the same key) | `BIND`; `DISPOSE` | `ok` / `refused` (returns the Workspace end); `ok`, `refused`, `uncertain` | `PREPARE_SANDBOX`; `DISPOSE_SANDBOX` |
| a helper end | `task`, `configure`, `message`, `steer`, `inspect`; `stop`; `close` (repeated under the same key), `unresolved` | `HELPER`; `HELPER_STOP`; `HELPER_CLOSE` | this Part I | `RUN_HELPERS`; `CANCEL_WORK`; `CLOSE_HELPERS` |
| a helper end | `Stop` | – (notice) | none | never sent by the Agent on its own (the helper's own `close` is) |
| (spawn) [change 1] | `std.wait {until_ms, id}`, the Agent holding the parent end; that end given back to cancel (`timing.md` Part I) | – (not a call; `waits`) | `woke {id}` | `ARM_WAIT` |

Replies to every taken call (U1, or `ANSWER`/`HANDOVER` for a turn's and the last answer); the notices of I.4.6
(`admin_end`, `handover_end`, `stale` by U3; `ended`, `handover` by `HANDOVER`); transfers: resolvers with the last
answer, an `unresolved` answer or a `handover`; narrowed ends (U2); the admin and handover ends; ends back to the sender
of a refused request; binding ends back to their service; ends passed to helpers; a narrowed Workspace end with
`bind`; a given-up helper's or Sandbox's end with the last answer (`leftovers[].ep`).

## II.3 Handlers

**Shared steps for every call** (`on_call`), in this order: not a call's shape → stray; our own call returned unread
→ its pending entry taken as answered `refused(returned)`; a record for the key → the recorded answer if the request is
equal, else `conflict`; the key being served → defer until it is answered; no room (the end's records, queued answers
and requests being served reach 32; an earlier unread key of the same caller counts first) → defer until room; too
large → `too_large`; op unknown → `unknown_op`; end not in `rights` → `unbound`; right missing → `not_permitted`; a
live-only op while closing → `closed`; then the operation's row. "Queue" means appending to `answers`; U1 sends it.
A refusal gives every end the request carried back to its sender (`refuse`).

**Every correlated reply** goes through `answered`: its `pending` entry is removed (and any withdrawal of it); an
answer to an abandoned call of a not-current purpose (`NOT_CURRENT`: `describe`, listing pages, Registry list, project
and Skill reads) is dropped with its ends returned (`unkept`); every other answer goes to `on_<purpose>`. **A reply is
read against its call's recorded meaning** (`PendingCall.sent`, `calls[key].to`, `binding`; README §8c) [change 13]:
no handler of a reply reads the active binding, the current tool table or a current `describe` to decide what the
reply means. No answer or notice is ever answered. Handlers never call `ctx.enter` and read no time.

| H | Message (from) | Checks | State change | Code function | |
|---|---|---|---|---|---|
| H1 | malformed call or bytes (any) | not a call's shape | `strays += 1` | `on_call` | [now] |
| H2 | call refused by the shared steps (an end to the Agent) | shared steps | refusal queued; carried ends to `returns` | `on_call`, `refuse` | [now] |
| H3 | call repeated after its answer | record for the key | recorded answer (or `conflict`) queued | `on_call` | [now] |
| H4 | call repeated while served; no room | being served; room | defer: until answered; until room | `on_call` | [now] |
| H5 | `task` | form, size, ends of `bindings` owned, live, no turn, empty inbox, no turn served | `once = true`, `allow`; bindings made (II.5.5); job to `inbox` | `op_task`, `take_bindings` | [now] |
| H6 | `task` refused | `bad_request`, `too_long`, `closed`, `busy`, `bad_binding` | refusal queued, ends to `returns`; live, `next_seq == 0`, no entry, empty inbox, no turn: `closer = Closer()` (I.8.2) | `op_task` | [now] |
| H7 | `message` | form, size, inbox room and state under half full (else `busy`) | job to `inbox` | `op_message` | [now] |
| H8 | `steer` | a turn not yet decided (else `no_turn`), size, `apply` | `turn.steer` += text; `now` with an inference out: `inference.obsolete`; `ok {applied}` queued | `op_steer` | [now] |
| H9 | `stop` | – | stop rules (II.5.5); `ok {stopped}` queued | `op_stop`, `flows.stop_rules` | [now] |
| H10 | `configure` (or session `configure {settings}`) | `configure_error`: fields known, features known, `model` kept, limits ≤ ceilings, ends owned, `disabled_skills` ≤ 64 | instructions, features, approval, limits, `working_dir`, `disabled_skills` applied (a newly disabled loaded body dropped, noted); binding changes; `ok {revision, changed, releasing}` queued | `op_configure`, `configure_error`, `take_bindings` | [now] |
| H11 | `instruct` | size | `system`, `instr_rev`; `now`: `inference.obsolete`; `ok {revision}` queued | `op_instruct` | [now] |
| H12 | `inspect` | cursor, parts | answer computed from state (pure) queued, with `timing` | `op_inspect`, `harness.inspect` | [change 5] |
| H13 | `offer_tool` | `feature_off`, `not_transferred`, `bad_contract`, `stale_revision`, `reserved_name`, `name_taken`, `too_many_tools`, in that order | offer, binding `offer:<id>`, tool records; `ok` queued | `op_offer_tool` | [now] |
| H14 | `withdraw_tool` | offer of this end and source | tools hidden `withdrawn`; none left: binding released | `op_withdraw_tool` | [now] |
| H15 | `refresh` | inbox room (else defer until `TAKE_JOB` takes a head) | job to `inbox` | `op_refresh` | [now] |
| H16 | `resolve` | form; entry exists, not decided, not given | `resolving = job`, `next = CHECK`; defer while a step of it is pending | `op_resolve` | [now] |
| H17 | `unresolved` | the heir (else `not_yours`) | job to `askers` (defer at 8); in `ENDED`: `ok {unknown: [], more: false}` queued | `op_unresolved` | [now] |
| H18 | `narrow` | subset of the asking end's rights, no `handover` (else `wider`) | `narrows` += `{job, rights}`; defer at 8, or at 64 ends | `op_narrow` | [now] |
| H19 | `close` | no `close` taken (else `closing`); after the last answer `closed` | `closer.job`; closing rules (running turn stopped, started due, helpers `close_due`, open questions to `withdrawals`, unpassed relayed asks refused `withdrawn`) | `op_close`, `closing_rules` | [now] |
| H20 | `ask` (relay end) | helper exists, `interaction` active (else `unavailable`) | `relayed` entry; defer at `parallel_calls` per helper | `op_ask` | [now] |
| H21 | `release {below}` | – | `records[end]` below dropped | `on_release` | [now] |
| H22, H23 | `Stop` | end holds `manage` (else stray); after the last answer nothing | `closer.stop`; closing rules | `on_stop`, `closing_rules` | [now] |
| H24, H25 | `withdraw {key}`; any other message | a `relayed` entry of that job (else stray) | its call to `withdrawals`, or the entry removed | `on_withdraw`, `on_other` | [now] |
| H26, H27 | `env {ep}` | the pending creation channel, end owned (else stray, end returned) | `registry` bound; `model` and `lookups` roles `WANTED` | `on_env` | [now] |
| H28 | reply, uncorrelated | key, end, request | stray; ends to `returns` | `on_reply` | [now] |
| H29 | `describe` | source gen current, binding active | kept parts in `describes`; published offer or listing rule registered; a listing with no rule: source failed `no_rule`; `model`: limits, `init_failed` on refusal | `on_describe` | [change 10] |
| H30 | `lookup`, `prov` (a role) | binding `ASKED` (or failed `no_answer`: a late end) | end → `ACTIVE`, sources made; late, closing or not current → `RELEASING` (`DISPOSE_DUE` if owned); refused → `FAILED` | `on_lookup` (= `on_prov`) | [now] |
| H31 | listing page | gen current | entries registered; `cursor`; last page: `held` | `on_list` | [now] |
| H32 | Registry `list` | gen current | `services`, candidates' operations; `cursor`; last page: `held` | `on_reg_list` | [now] |
| H33 | project `read` | gen current | `project`, version; `held` | `on_project` | [now] |
| H34 | Skill locate | gen current | `located`; all in: `held`, names gone dropped and noted, new names due | `on_skill_locate` | [now] |
| H35 | Skill front matter | gen current | `Skill` listed, or excluded; a changed version makes a loaded body `STALE` | `on_skill_index` | [now] |
| H36 | Skill body | Skill exists | body `LOADED` (oldest unloaded beyond the limit); the `skill__load` result | `on_skill_body` | [now] |
| H37 | turn `infer` | `inference.id == gen` | digested in this commit (`take_answer`: events, works, `turn.end`; opaque parts kept with the assistant event and its `binding`, `harness.answer`); obsolete dropped; not current: an `uncertain` with `sent.may_effect` (the Model's class recorded at the send) → unsettled entry on `p.binding` | `on_infer`, `take_answer`, `harness.answer` | [change 13, 14] |
| H38 | summary `infer` | `compaction.id == gen` | applied in this commit | `on_summary`, `apply_summary` | [now] |
| H39 | archive `write` | event exists | `ok`/`exists` → acked; `uncertain` → unsettled entry, event new again; other → failed | `on_archive` | [now] |
| H40 | approval `ask` | work `ASKING` | `answer.choice == "approve"` and the digest asked → `Approval`, `APPROVED`; `refused(expired)` → result `expired`; anything else → `not_approved` | `on_approve` | [change 6] |
| H40a | plan `ask` | `plan.work` is this work | `choice == "approve"` → one `Approval` per step; result `{approved, steps}` (`expired: true` on an expiry); `plan = None` | `on_plan` | [change 6] |
| H41 | consent `ask` | work `CONSENTING` | `choice == "done"` → `AUTHORIZED`; an expiry → `expired`; else `not_authorized` | `on_authorize` | [change 6] |
| H42 | `acquireCredential`, `resolveAuthorization` (also late) | – | `ok {cred}` → `credentials[key] = {ref, principal: sent.principal, binding: p.binding}` (the principal and binding recorded at the send, never the active `auth` binding's), kept even with the work gone or the call abandoned, and used by a work only while that binding is the active `auth` binding; a work `CREDENTIAL`: back to `APPROVED`/`CHECKED`, or `CONSENT` on `ok {authorize}`, else `no_credential`; `uncertain {call_id}` with `sent.may_effect` (Auth's `describe.effects` recorded at the send) → unsettled entry on `p.binding` (its resolver asked as for tools), the work `no_credential: uncertain` | `on_credential` | [change 7, 13] |
| H43 | a tool call (also late) | work exists | result event (`late` if its turn is over or the work `LATE`); `uncertain` → unsettled entry on `p.binding` with the work's digest and scope; the recorded `sent.entry` decides: its `stop` field → `Started` on `p.binding`; `files: "changes"` → sources invalidated; `answer: content` → error flag; `bad_credential` once → asked again (current turn only); a source's `tool_changed` → listing invalidated | `on_invoke` | [change 13] |
| H44 | stop operation | `Started` named | entry gone; refused → leftover; `uncertain` → unsettled and leftover | `on_stop_started` | [now] |
| H45 | Workspace `narrow`; Sandbox `bind`; `dispose` | binding exists | `narrow` → `ws_end`, `NARROWED` (archive: `ACTIVE`); `bind` → `BOUND` or `FAILED`, a returned Workspace end back over itself; `dispose`: `ok` → `RELEASING`, a given-up leftover removed; `refused` → `RELEASING` and leftover; `uncertain` → `GIVEN_UP` with a leftover naming it (end kept for the heir) | `on_ws_narrow`, `on_bind`, `on_dispose` | [change 9] |
| H46 | helper operations (also late) | helper exists | `prov` → end (no work: `close_due`); `narrow`/`derive` → `ends`; `task`/`message` → result, inherit; `configure` → `READY`; `close` → `ENDED`, inherit, given-up leftover removed; `unresolved` → inherit; `inspect` → progress; ended with nothing pending → `release_due` | `on_helper` (= `on_helper_stop`, `on_helper_close`), `inherit`, `maybe_release` | [now] |
| H47 | `ended` (helper end) | helper exists | `ENDED`; inherit; `release_due` when nothing is pending | `on_ended` | [now] |
| H48 | relayed `ask` | `relayed` entry | the answer queued to the helper unchanged | `on_relay` | [now] |
| H49 | `resolver`, `reconcile`, `check_effect`, `record_resolution` | entry exists | as `tool.md` §4.2: end kept, or `end_refused` with `end_wait` doubled (capped at `resolver_max_ms`); settled; `fenced`; decision, `RECORD`; `resolve` answered | `on_resolver`, `on_reconcile`, `on_check`, `on_record` | [now] |
| H50 | `woke {id}` (a Wait) | a `WaitRec` with that `id` and channel is tracked (else ignored: stale or late) | that `WaitRec` dropped; its channel to `returns` to close. Nothing else: the activation that follows reads the time and every owner re-checks its own deadline | `on_woke` | [change 1] |
| H51 | a Wait's end given back with no `woke` (not expected of `std.wait`; an independent Wait that ended early) | its `WaitRec` is tracked | dropped; `ARM_WAIT` plans again (slice rule included) | `on_wait_gone` | [change 1] |

**Creation** (not a handler): before the first message is taken, `started_up` gives the creation end its rights,
commits `timing` (the defaults, or the creator's values; `harness.timing`), binds the creation `bindings` and `tools`
(each with its `delegation.<role|name>`, default `none` [change 15]), and marks `lookups` roles `WANTED` (`wanted_at_start`) [now; `timing` shape change 5].

## II.4 Private state

`AgentState` (`state.py`) extends `ServiceState` (`next_key`, `calls`, `links`, `answers`, `strays`, shared meaning).
**Format 9** [change 17; format 8: change 15; format 7: change 1, 13, 14, was 6, one bump for all three]. Only the fields that are new or
changed are marked.

```
# creation parameters, committed (I.8.1); never read from a Worker's configuration
bindings, tools: {role|name: Endpoint}      descs: dict      env: dict | None      owner: Endpoint | None
delegation: {role|name: "none" | "same" | {narrow: {op, fields?}}}                 # [change 15]; I.3.3, I.4.7
lookups: {role: name}   system, user_instructions: str   features, limits: dict   approval: [str]   allow: [str] | None
once: bool   admin: false | true | "separate"   handover: "none" | "creator" | "separate"
timing: {call_wait_ms, question_wait_ms, helper_wait_ms, resolver_wait_ms: Ms | None,      # [change 5]; None: off
         close_waits_ms: [Ms] | None}                       # tick_ms removed [change 2]
stream, home, working_dir: str   skills, disabled_skills: [str]

# who may ask what (I.3)
started_up: bool   rights: {Endpoint: [Right]} (≤ 64)   admin_due, handover_due: bool   handover_ep: Endpoint | None
records: {Endpoint: {key: {req: digest, out}}} (≤ 32 per end)   revision: int   instr_rev: [system, user]

# bindings, sources, tools
held: {BindingId: Binding}                  # every end held for a role, current or releasing
active_bindings: {Role: BindingId}          next_binding: int
sources: {name: Source}  describes: {BindingId: dict}  services: {name: dict}  project: [{path, text, version}]
offers: {id: Offer}  next_offer  tool_table: {name: ToolRec}  excluded: {name: why}
skill_index: {name: Skill}  skill_notes: [str]  located: {name: location}  files_read: {path: dict}
approvals: [Approval] (≤ 64)   plan: Plan | None   credentials: {"<resource> <scope>": {ref, principal, binding}} (≤ 32)   # principal, binding: as recorded at the send [change 13]

# the conversation and the work
inbox: [Job]   refresh: Refresh | None   turn: Turn | None   inference: Inference | None   next_inference
compaction: Compaction | None   work: {cid: Work}   next_work   pending: {CallId: PendingCall}
started: [Started]  next_started   helpers: {name: Child}  next_helper   relayed: {key: Relay}  relay_ends: {Endpoint: name}
withdrawals, sent_withdrawals: [CallId]   notices: [Notice]   returns: [Return]   narrows: [Narrow]
events: [dict]  # an assistant event may hold opaque parts with the Model binding that made them [change 14]; an answer event too [change 17]
Turn.opaque, Closer.opaque: {parts, binding} | None   # the final answer's opaque parts until its answer event [change 17]
next_seq  summary  summary_through  archived_through  archive_head  last_input: dict | None
unsettled: [Unsettled]   settled: [call_id] (last 64)   heir: Endpoint | None   askers: [Job] (≤ 8)
last_sent: bool   closer: Closer | None   leftovers: [dict] (≤ 32)   joined: bool   init_failed: str | None
waits: [WaitRec] (≤ limits.waits, 2)   next_wait: int   last_spawn_ms: Ms | None          # [change 1]
turns: int   clock: Ms (never decreases)   phase: Phase

WaitRec    = entelia_std.timing.WaitRec {id, ep, until_ms}   # [change 1] a tracked std.wait; ep its spawn channel
Role       = "model" | "workspace" | "archive" | "registry" | "interaction" | "auth" | "sandbox"
             | "provider:<n>" | "listing:<n>" | "offer:<id>" | "service:<n>"
Binding    = {role, status: WANTED | ASKED | ACTIVE | RELEASING | DISPOSE_DUE | DISPOSING | GIVEN_UP | FAILED,
              end?, owned, delegation, rule?, offer?, name?, sandbox?: SandboxUse, why?,
              dispose?: {call, sent}}                                             # next moved to PendingCall.due [change 3]
SandboxUse = {ws: BindingId | None, attach: NONE | NARROWING | NARROWED | BINDING | BOUND | FAILED, ws_end?}
Source     = {gen, supplier?, asked?, held?, version?, failed?, required, cursor?}    # stale ⇔ held ≠ gen; due ⇔ stale ∧ asked ≠ gen
Offer      = {via, source, revision, binding, tools: [name], follows?, stale?}
ToolRec    = {entry, binding: BindingId | None, source, rev, hidden?}
Skill      = {location, description, binding, gen, state: LISTED | LOADING | LOADED | STALE, version?, body?, body_version?}
Turn       = {job, seq, calls, inferences, stopped, end?, status, reason?, steer: [str], compact_failed}
Inference  = {id, turn, shown: {tool: [binding, rev]}, instr, steer_shown, obsolete, answer?}
Compaction = {id, through, asked, answer?}
Work       = {cid, turn, tool, status: CHECKED | ASKING | APPROVED | CREDENTIAL | CONSENT | CONSENTING | AUTHORIZED
              | SENT | LATE | OWN, binding?, tool_rev, req, digest, input_digest, scope, approval?, consents,
              auth_pending?, helper?, cred?: [resource, scope], renewed, own?}
PendingCall = {purpose, binding?, gen, work?, helper?, effect?, source?, started?,
               due?: Ms,                    # its deadline (an entelia_std.timing Deadline), set at the send by its
                                            # wait class (II.5.2); None: no bound
               abandoned: bool,             # its deadline was acted on; kept so a late answer correlates (§8c)
               sent: Sent}                  # [change 13] what the call meant when sent; never changed after
Sent       = {rev?: str,                    # the tool revision shown (invoke), or the source's gen (reads)
              principal?: str,              # credential calls: the auth binding's principal at the send; invoke:
                                            #   the principal of the credential used
              scope?, approval?: int,       # the authority it was sent under (README §6 scope; the approval used)
              may_effect: bool,             # harness.may_effect at the send (a Model's class, Auth's effect_free)
              entry?: {stop?, files?, answer?}}   # invoke: the entry's fields a result is read with
                                            # (the end is calls[key].to, the binding is PendingCall.binding)
Unsettled  = {binding, what, digest, input_digest, call_id?, scope, end?, asked_end, told, given, fenced, resolving?,
              decision?, reconciled, next?: RECONCILE | CHECK | RECORD, candidate?, end_due, end_refused,
              end_wait, end_next?: Ms}
Child      = {status: MAKING | READY | WORKING | CLOSING | ENDED | GIVEN_UP, end?, once, task?, progress?, result?,
              close_due, stop_due, unresolved_due, close?: {call, sent}, release_due, spec?, wants, ends, ws?}
                                                                                   # close.next moved [change 3]
Started    = {id, binding, req, turn, due, sent}     Relay = {helper, job, call?}     Notice = {to, msg, end?}
Closer     = {job?, task?, result?, seq?, text?, stop?}     Plan = {work, turn, steps, uses, status: CANDIDATE | ASKED, call?}
Approval   = {binding, operation, revision, scope, expires, input_digest?, range?, used}
Purpose    = describe | lookup | prov | list | reg_list | project | skill_locate | skill_index | skill_body | infer
           | summary | archive | approve | plan | authorize | credential | invoke | stop_started | ws_narrow | bind
           | dispose | helper | helper_stop | helper_close | relay | resolver | check | record | reconcile
```

**Deadlines** are the pure helpers of `entelia_std.timing`: a due is a committed time; `expired(due, now)` and
`remaining(due, now)` read it against the state function's `now`. The **next due** (`next_due(s)`) is the earliest of
every pending call's `due` (not `abandoned`) and every unsettled entry's `end_next`.

**Sources** (`sources`): `describe:<b>` (supplier: that binding; required for `model`), `list:<b>` (a listing),
`instr.project`, `skills.index`, `skill:<name>` (the Workspace), `registry.list` (the Registry). Each is invalidated
(`gen + 1`) when its supplier binding is made or changes, on `refresh` (listings, Registry, Skills), after a call with
`files: "changes"` (project, Skills), or when a read shows another version; a new supplier makes its sources anew, so
no answer for the old binding can match.

**Invariants** (checked by `Agent.check` at every commit; the numbers are those the code names):

1. `turn` and `refresh` are never both set. With either set, `phase` is not `IDLE`, `MAKE_ENDS`, `CLOSING`,
   `HANDOVER` or `ENDED`. `inference` and `compaction` are never both set.
2. Closing is never left: from `CLOSING` only to `TAKE_JOB`, `RELAY`, a duty state or `HANDOVER`; from `TAKE_JOB`,
   `RELAY` or a duty state with `closer` set and no turn or refresh, only to `CLOSING`; from `HANDOVER` only to
   `CLOSING` or `ENDED`; `ENDED` is never left. `last_sent` ⇒ `phase` is `CLOSING`, `SETTLE_EFFECTS`, `ARCHIVE`,
   `ARM_WAIT` [change 1], `HANDOVER` or `ENDED`.
3. At most one `INFER` call of the current inference is pending.
4. Every `pending` key is a `calls` key. A work is `SENT` or `LATE` exactly when an `INVOKE` call names it.
5. Every `pending[k].binding` is in `held`; a binding is `RELEASING`, `DISPOSE_DUE` or `DISPOSING` only if not active.
6. A binding's end is given back only with no pending call on it, no visible tool of it, and every unsettled entry on it
   holding a resolver end (a refused `resolver` keeps the end; a resolver end is never given back to its service to
   make room).
7. Every tool name maps to one `ToolRec`; every visible `ToolRec.binding` is active.
8. A `SENT` work's `binding` and `tool_rev` equal those its inference showed.
9. `SENT` work has an `approval` matching it whenever its tool needs approval.
10. A stopped turn has only `SENT`, `LATE` or `OWN` work.
11. No tool of a stale offer is visible; no approval names a binding that is not active.
12. Every Model-input field of a `SENT` request is outside `op`, `fixed`, the credential field and `input_field`.
13. For every source, `held ≤ gen` and `asked ≤ gen`.
14. A `LOADED` Skill has `body` and was read for its current `gen`.
15. An unknown effect leaves `unsettled` only as settled or given.
16. `summary_through ≤ archived_through` when `archive` is on.
17. `records` holds only answers that were sent.
18. `last_sent` ⇒ `closer`'s answers are sent; every helper left is `GIVEN_UP` (only while there was no live heir);
    every binding left holds an entry that is still the Agent's or is a `GIVEN_UP` Sandbox kept for an heir; every
    pending call is an effect step on such a binding, or a call to a `GIVEN_UP` helper or Sandbox.
19. A helper with no `end` is `MAKING` with its `prov` pending, or `ENDED`.
20. A `GIVEN_UP` helper has `close.sent == len(close_waits_ms)`, no `*_due` flag, empty `ends`, and a `leftovers`
    entry naming it; a `GIVEN_UP` Sandbox binding has its `dispose` given up or answered `uncertain`, and a `leftovers`
    entry [change 9].
21. `plan` set ⇒ exactly one work of the current turn is its `agent__plan`, `OWN`; `plan.status == ASKED` ⇔ its `PLAN`
    call is pending.
22. An entry with `end_refused` has `end_due` and `asked_end` false; `end_next` is set only by `SETTLE_EFFECTS`.
23. An entry is `given` only in the commit that transfers its resolver end (by `HANDOVER`), and a `given` entry holds
    no resolver end.
24. **No duty is dropped at ending.** A helper leaves `helpers` only by `release_due`, or in a `HANDOVER` commit that
    transfers its end to a live heir; a `GIVEN_UP` Sandbox binding likewise; an entry leaves only settled or given.
    `ENDED` ⇒ no helper, no binding, no pending call, no live Wait, every entry settled or given.
25. **Ownership of requests.** A `pending` entry of a purpose is added only in a commit whose control state before it
    is that purpose's owner (`OWNER`; `prov` and `ws_narrow` by role); a `waits` entry (or a move of one's `until_ms`,
    only ever earlier) only by `ARM_WAIT`; selectors,
    U and the ending states add none.
26. **Every wait has a class** (II.5.2) [change 5]. A call of the progress, question, helper-work or repeat class has
    `due` set at its send when its setting is on, and `None` when it is off; `abandoned` only once its deadline was
    acted on; `end_next` is a committed deadline. No other wait exists.
27. **Wake-ups cover the next due** [change 1]. `len(waits) ≤ limits.waits`; while a Wait is tracked, a Wait is
    spawned or given back only when `last_spawn_ms` is a slice (60 s) old (within it the newest is moved earlier
    instead, `timing.md` rule B3); `last_spawn_ms` is set in the commit of a spawn, and with it `slice_ms`, the
    slice in force (`timing.md` §III.3), which is the gate until the next spawn and changes only with a spawn. Whenever a commit ends in a resting state with `next_due(s)` set, a Wait is tracked (covering it, or kept
    by the slice gate), or `ARM_WAIT`'s start condition holds (it runs before the rest).
28. **Recorded meaning** [change 13]. Every `PendingCall` has `sent`, set in the commit of its send and never changed;
    reply handlers read it, and `effect_free` reads `sent.may_effect`, never the binding active now.

## II.5 State functions

### II.5.1 Common rules

- **Kinds.** Four **selectors** (`IDLE`, `PREPARE`, `ACT`, `CLOSING`) read state and the committed time and enter
  the one state whose start condition holds, or rest; they send nothing and change only `phase` and `clock`. Each
  **specialised** state does one logical step of one responsibility and enters `home(s)`: it sends the requests it
  owns that are wanted (independent ones together, paced to the commit budget), or takes answers its handlers marked
  ready, or acts on a deadline it owns. It never rests: if its start condition no longer holds (a message read in this
  activation changed it) it commits only `enter(home(s))`. The **ending** states (`HANDOVER`, `ENDED`) answer last,
  transfer every duty and terminate.
- **Start conditions** are pure predicates `has_X(ctx, now)`; the selector's row for `X` and the first line of `X`
  call the same one.
- **Upkeep U** (`upkeep`, first in every state function, then its commit): U1 queued answers with their `records`
  entries and returned ends (`u1`); U2 accepted `narrow`s answered with their new ends (`u2`); U3 queued notices
  (`u3`); U4 ends of `RELEASING` bindings meeting invariant 6 given back (`u4`); U5 key releases (`release_keys`);
  returned channels closed (`close_returned`). U sends only owed replies and notices, gives back ends no longer needed
  and closes what came back; it never adds a `pending` entry or a Wait (invariant 25).
- **Time** [change 1, 2]. A state function reads `now = max(wall clock, clock)` once (`now`) and commits `clock = now`
  with its transition (`go`). A deadline has passed when `expired(due, now)` (`past`). **A selector with nothing to do
  rests with no hint** (`rest`): a Wait's `woke`, or any other message, wakes the Agent. No `RetryLater`, no tick.
- **Commits.** U's; then one commit holding the step's sends, every `PendingCall` they make (with `due` by its wait
  class, `wait_of`, and its recorded meaning `sent`, `harness.sent_of` [change 13]), the records they move, `clock`
  and the `enter`.
- **Recovery (common).** Lost before the step's commit: nothing was sent, the start condition holds again from the same
  committed state, and the same step is made once. Lost after it: the records say what was asked and the answers come
  to the handlers. A send is never repeated from a recovered state, because the record that it was sent is in the
  commit that sent it.
- `home(s)`: `CLOSING` if no turn or refresh and `closer` is set; `IDLE` if no turn or refresh; `ACT` if the turn has
  open work (a work of the turn not yet a result event, not `LATE`); else `PREPARE`.
- `duty(s, now)`: the first of `ARM_WAIT` [change 1], `CANCEL_WORK`, `WITHDRAW_QUESTIONS`, `RELAY`, `SETTLE_EFFECTS`,
  `CLOSE_HELPERS`, `DISPOSE_SANDBOX`, `ARCHIVE` whose predicate holds.

### II.5.2 States

Recovery is the common rule unless the row says otherwise. "Deadline" means `past()` of a call the state owns.

| # | State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery | Code function | |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `IDLE` | no turn: pick intake or a duty | – | none (U) | U; the enter | `MAKE_ENDS`, `CLOSING`, `DISCOVER` (member due), a duty, `TAKE_JOB`, or rest | common | `idle`, `take_now` | [change 2] |
| 2 | `PREPARE` | a turn or refresh with no open work: pick what the next inference needs | turn or refresh, no open work | none | U; the enter | `ANSWER`, a duty, `INFER`, `COMPACT`, `DISCOVER`, `PREPARE_SANDBOX`, `LOAD_TOOLS`, `LOAD_INSTRUCTIONS`, `DISCOVER_SKILLS`, `LOAD_SKILL`, or rest | common | `prepare`, `prepare_row`, `gather`, `missing` | [change 2] |
| 3 | `ACT` | a turn with open work: pick its next step | turn set | none | U; the enter | `ANSWER`, a duty, `LOAD_SKILL`, `APPROVE`, `AUTHORIZE`, `INVOKE_TOOLS`, `RUN_HELPERS`, `PREPARE`, or rest | common | `act` | [change 2] |
| 4 | `CLOSING` | `closer` set: pick the clean-up step, the last answer, then the hand-overs | `closer` set, no turn or refresh | none | U; the enter | rows below | common | `closing`, `holding`, `not_holding` | [change 1, 2] |
| 5 | `MAKE_ENDS` | make the admin and handover ends | `has_make_ends` | none (new ends; notices queued for U3) | the ends, `rights`, notices | home | common | `make_ends`, `creator` | [now] |
| 6 | `TAKE_JOB` | take the inbox head: a turn, a refresh or a refusal | `has_take_job` | none | the turn or refresh, its user event, or the refusal queued | home | common | `take_job` | [now] |
| 7 | `DISCOVER` | what the system offers this Agent: ends for wanted roles, the Registry's list, the session `member` | `has_discover` | Registry `lookup`, `list`; Provider `prov` (roles but `sandbox`); Workspace `narrow` (archive); `member` | bindings `ASKED`/`FAILED`, `registry.list` asked, `joined`; deadline: binding `FAILED(no_answer)` or source failed | home | common; `member` once (`joined` in its commit) | `discover`, `wanted_roles`, `askable`, `registry_due`, `member_due` | [change 11] |
| 8 | `LOAD_TOOLS` | what each binding offers: `describe` and listing pages | `has_load_tools` | `describe`; the rule's `list_op` | sources asked; deadline: source failed | home | common | `load_tools`, `load_sources`, `source_request` | [change 10] |
| 9 | `LOAD_INSTRUCTIONS` | project instructions | `has_load_instructions` | Workspace `read` | source asked; deadline: failed | home | common | `load_instructions`, `load_sources` | [now] |
| 10 | `DISCOVER_SKILLS` | the Skill index: locate, then front matter (a later activation) | `has_discover_skills` | Workspace `list`, `read` | sources asked; deadline: failed | home | common | `discover_skills`, `load_sources` | [now] |
| 11 | `LOAD_SKILL` | Skill bodies: selected by `skill__load`, or loaded and stale | `has_load_skill` | Workspace `read` | Skill `LOADING`; deadline: the work's result `no_answer`, a stale body dropped | home | common | `load_skill`, `loads`, `stale_bodies` | [now] |
| 12 | `PREPARE_SANDBOX` | the Agent's own logical Sandbox: make, narrow, bind (one step each) | `has_prepare_sandbox` | Provider `prov`; Workspace `narrow`; Sandbox `bind` (narrowed end transferred) | binding `ASKED`; `NARROWING`; `BINDING`; deadline: `FAILED(no_answer)` or attach `FAILED` | home | common; never a second `prov`, never `bind` without the end | `prepare_sandbox`, `sandbox_step` | [now] |
| 13 | `INFER` | the turn's inference: build and send it; or drop an obsolete one; or its deadline | `has_infer` | Model `infer` | `inference`, `last_input`; compaction wanted; `turn.end`; deadline: `failed`, `no_answer` | home | common; the build is pure, a lost start builds the same request | `infer`, `start_inference`, `take_answer`, `checked` | [now] |
| 14 | `COMPACT` | the summary of the oldest finished rounds | `has_compact` | Model `infer` (summary) | `asked`; applied or `compact_failed`; deadline: `compact_failed` | home | common | `compact`, `apply_summary` | [now] |
| 15 | `APPROVE` | approval and plan questions | `has_approve` | Interaction `ask {kind, choices}` | work `ASKING`, plan `ASKED`, plan steps used; deadline: withdrawn, result `expired` | home | common | `approve`, `ask_plan`, `approvals_wanted`, `plan_wanted` | [change 6] |
| 16 | `AUTHORIZE` | credentials and consent for works that need them | `has_authorize` | Auth `acquireCredential`, `resolveAuthorization`; Interaction `ask {kind: authorize, choices}` | work `CREDENTIAL`, `CONSENTING`; an open credential effect → `uncertain_not_repeated`; deadline: `no_credential: no_answer` or consent withdrawn, `expired` | home | common | `authorize`, `credentials_wanted`, `cred_key` | [change 6, 7] |
| 17 | `INVOKE_TOOLS` | send ready tool calls, every tool end alike | `has_invoke` | the entries' operations | work `SENT`, approval use; deadline: work `LATE`, result `no_answer: outcome unknown` | home | common | `invoke_tools`, `ready`, `in_flight` | [now] |
| 18 | `RUN_HELPERS` | make and drive helpers for the Model's `agent__*` calls | `has_run_helpers` | Provider `prov`; Workspace `narrow`; listing `narrow`/a duplicate as delegation allows; Auth `derive`; the helper's `task`, `configure`, `message`, `steer`, `inspect`, `stop` | helper records, ends passed; deadline: setup refused (`close_due`), `task`/`message` `no_answer: still working` | home | common | `run_helpers`, `helper_step`, `make_helper`, `helper_works` | [change 12] |
| 19 | `RELAY` | helpers' questions passed to `interaction` | `has_relay` | Interaction `ask` | `relayed.call`; deadline: withdrawn | home | common | `relay`, `relays_wanted` | [now] |
| 20 | `ANSWER` | answer the job served | `outcome(s)` | none: a `message` reply in this commit (Formal A2); a refresh answer queued; a `task`'s result to `closer.task` | turn or refresh removed, answer event, `told` marks | home | common | `answer_job`, `outcome` | [now] |
| 21 | `CANCEL_WORK` | stop what was started: commands, helpers of a stopped turn | `has_cancel_work` | the entries' `stop.op`; helper `stop` | `Started.sent`, `stop_due` cleared | home | common | `cancel_work` | [now] |
| 22 | `WITHDRAW_QUESTIONS` | send the recorded withdrawals | `has_withdraw` | `withdraw {key}` to `interaction` | `withdrawals` emptied | home | common; a withdrawal sent once (`sent_withdrawals`) | `withdraw_questions` | [now] |
| 23 | `SETTLE_EFFECTS` | unknown effects: evidence steps, resolver ends, the retry of a refused `resolver` | `has_settle_effects` | `reconcile`, `check_effect`, `record_resolution`, `resolver` | `next` cleared, `asked_end`, `end_next`; due retry → `end_due` | home | common | `settle_effects`, `steps_due`, `ends_due`, `closing_ends`, `retries_due` | [change 4] |
| 24 | `ARCHIVE` | archive writes | `has_archive` | archive `write` | events `sent` | home | common | `archive` | [now] |
| 25 | `CLOSE_HELPERS` | end helpers: `close` with its repeats and giving up; `unresolved`; release | `has_close_helpers` | helper `close` (the same key again), `unresolved` | `close`, the call's new `due`, `GIVEN_UP` and leftover, helper removed (`release_due`) | home | common; one repeat per deadline (the new `due` is in the repeat's commit) | `close_helpers`, `give_up` | [change 3] |
| 26 | `DISPOSE_SANDBOX` | release a Sandbox the Agent made: `dispose` with its repeats and giving up | `has_dispose_sandbox` | Sandbox `dispose` (the same key again) | `DISPOSE_DUE`, `DISPOSING`, the call's new `due`, `GIVEN_UP` and leftover | home | common; as `CLOSE_HELPERS` | `dispose_sandbox` | [change 3] |
| 27 | `ARM_WAIT` | keep a tracked wake-up for the next due, and none that is not needed | `has_arm_wait` | spawn `std.wait {until_ms, id}`; give back a Wait's end | `waits` (the new `WaitRec`, or one dropped), `last_spawn_ms` | home | common; a Wait is spawned once (its `WaitRec` is in the commit of the spawn) | `arm_wait`, `has_arm_wait`, `next_due`, `entelia_std.timing.wait_plan` | [change 1] |
| 28 | `HANDOVER` | the last answer, `unresolved` answers, the `handover` notice, the exit give-back | `has_handover` (or `CLOSING` row 5) | none but answers, `ended`, `handover`, `leave`, transfers | each step one commit (II.5.4) | `CLOSING`, or `ENDED` | II.5.4 | `handover`, `last_answer`, `hand_over`, `hand`, `given_up_ends`, `exit`, `exit_ready` | [change 1] |
| 29 | `ENDED` | terminate once no peer holds an end | – | replies (`closed`), closes | U1's | none | idempotent | `ended` | [now] |

(`ARM_WAIT` makes the count 29: the 28 states of `d0172a4` and one new duty state.)

**Selector rows.** `IDLE`: (1) `admin_due` or `handover_due` → `MAKE_ENDS`; (2) `closer` → `CLOSING`; (3) `member`
due → `DISCOVER`; (4) a duty; (5) an inbox head (unless a turn while the state is over half full and the archive can
still free it) → `TAKE_JOB`; (6) rest. `PREPARE`: (1) `outcome(s)` → `ANSWER`; (2) a duty; (3) `inference` and
`has_infer` → `INFER`; (4) `compaction` and `has_compact` → `COMPACT`; (5–10) `DISCOVER`, `PREPARE_SANDBOX`,
`LOAD_TOOLS`, `LOAD_INSTRUCTIONS`, `DISCOVER_SKILLS`, `LOAD_SKILL` by their predicates; (11) something needed is asked
and not ready, or an inference or compaction is out, or the archive must be acknowledged first → rest; (12) a refresh →
`ANSWER`; (13) a turn → `INFER`. `ACT`: (1) stopped or closing with no unsent work → `ANSWER`; (2) a duty; (3–7)
`LOAD_SKILL`, `APPROVE`, `AUTHORIZE`, `INVOKE_TOOLS`, `RUN_HELPERS`; (8) no open work → `PREPARE`; (9) rest.
`CLOSING`, before the last answer: (1) inbox → `TAKE_JOB` (refuses all `closed`); (2) `has_dispose_sandbox`; (3) a
duty; (4) `holding` (a pending call or record that holds the last answer; not holding: calls to a given-up helper or
Sandbox, `resolver` retries, effect-free calls past their deadline; a live Wait never holds) → rest; (5) `HANDOVER`.
After it: (6) `has_settle_effects`; (6a) `has_archive`; (6b) [change 1] `has_arm_wait`; (7) `has_handover`; (8) rest
(for good with no heir and a duty left, holding no Worker between wake-ups).

**Wait classes** (`wait_of`) [change 3, 5]. Progress: `describe`, `lookup`, Registry `list`, listing pages, Workspace
reads, `prov`, `narrow`, `bind`, Auth calls, a helper's setup, `infer`, the summary, `invoke`: `call_wait_ms`.
Question: `approve`, `plan`, `authorize`, a relayed `ask`: `question_wait_ms`. Helper work: a helper's `task`,
`message`: `helper_wait_ms`. Repeat: a helper's `close` and a `dispose`: `close_waits_ms[sent − 1]`. Retry: a refused
`resolver`: `end_next` from `resolver_wait_ms`. No bound: stop operations, archive writes, evidence steps, `resolver`,
a helper's `stop` and `unresolved`. A setting that is off gives `due = None`. At ending an **effect-free** call past
its deadline does not hold the last answer, and `HANDOVER` closes the end of a binding whose only pending calls are
such; effect-free means `describe`, `lookup`, Registry `list`, listing pages, Workspace reads, `narrow`, `derive`, a
withdrawn question, `inspect` to a helper, and [change 7, 13] an `infer` or Auth call whose `sent.may_effect` is false
(`harness.may_effect` at the send: a Model of class `read`; an operation in Auth's `describe.effects.effect_free`).

### II.5.3 `ARM_WAIT` [change 1]

One responsibility: **a tracked wake-up for the next due, and none that is not needed.** The Agent keeps each
deadline in its committed records (II.4); a Wait only ends its rest. It follows `timing.md` Pattern B (III.2) and adds nothing
to it but the slice gate's two points below (no give-back within the slice; a due with no tracked Wait always gets
one), without which a Wait given back at the end of one call could leave the next call's due with no wake-up.

- **Slice gate.** `timing.wait_plan(dues, waits, limits.waits, last_spawn_ms, now)` (`timing.md` III.1, rules B3,
  B5), with `dues` the `next_due(s)` set, says what to spawn, give back or move earlier. Within a slice (60 s) of
  `last_spawn_ms`, while a Wait is tracked, `ARM_WAIT` neither spawns nor gives back: the tracked Wait stays, and an
  earlier due moves the newest tracked Wait to it (`earlier {until_ms}` sent, its `WaitRec.until_ms` set, one commit;
  revision 5), so that Wait wakes the Agent by the due + one slice; any message before that acts on it too (I.9). With no Wait tracked (none yet, or the last one woke), a due always gets one, so no due is
  left without a wake-up. An unneeded Wait kept by the gate is given back at the first activation after the slice, or
  wakes and is dropped.
- Entry (`has_arm_wait`): the plan, after the gate, has something to do.
- One step, one commit: give back each end `wait_plan` names and drop its `WaitRec` (the cancel; the Wait notices at
  its next slice; a `woke` already on its way is ignored by H50); then, if a spawn is asked and allowed, spawn
  `std.wait {until_ms, id: next_wait}`, add its `WaitRec`, `next_wait += 1`, `last_spawn_ms = now`; or, if a move is
  asked, send `earlier {until_ms}` to that Wait and set its `WaitRec.until_ms` (`timing.retimed`); then `home(s)`.
- The Wait notifies `woke {id}` once after `until_ms` and ends (`timing.md` Part I). H50 drops the `WaitRec`; the
  activation that follows reads `now`, every owner whose deadline is `expired` acts on it (a `woke` is a wake, never
  proof), and `ARM_WAIT` plans again.
- Bound: at most `limits.waits` (2) tracked Waits; a second only a slice after the first; give-backs only a slice
  after a spawn, so live Waits ≤ 2 + those given back within the last slice (each ends at its next slice). A Wait that
  woke has ended and counts for nothing.

### II.5.4 `HANDOVER`

One step per activation, the first that holds:

- **The last answer** (not `last_sent`, nothing `holding`), one commit, sent here so that an entry is `given` only in
  the commit that transfers its resolver end: to `closer.task` its `TurnResult`, to `closer.job` `ok {unknown,
  resolvers?, more, leftovers}`, to `closer.stop` the `ended` notice, each whose channel is open, each reply with its
  `records` entry. The resolver ends go with exactly one: the `task` answer, else the `close` answer, else `ended`.
  `heir` is that answer's end; if its channel is closed, the designated party `handover_ep` (never the admin end) gets
  the same content in a `handover` notice. Transferred entries are marked `given`; `end_refused` entries are named
  without a resolver. Each `GIVEN_UP` helper's or Sandbox's end goes **to that live heir** as its leftover's `ep`, its
  pending entries and record removed. **With no live heir** nothing is transferred (invariant 24). Then `leave` to a
  session Registry if `member` was sent; every tool hidden; every binding end given back that holds no entry still the
  Agent's, carries no pending call that holds, and is not kept for `ep`; effect-free calls past their deadline closed
  with their binding; `last_sent = true`. If the exit already holds, it is taken in this commit.
- **A hand-over** (`last_sent`): `askers` answered from what is left; a released helper removed; with the heir gone
  and `handover_ep` there, a `handover` notice with as many resolver ends as fit and every kept `GIVEN_UP` end as `ep`,
  those entries `given`, `heir = handover_ep`.
- **The exit** (`last_sent`; no entry not settled or given, no helper, no `GIVEN_UP` binding, no pending call): every
  binding end given back, every live Wait's end given back and `waits` emptied [change 1], `enter(ENDED)`.

Recovery: lost before the last answer's commit, nothing was sent and nothing is `given`; the same commit is made again
(with the designated party if the heir's channel closed meanwhile). Lost after it, `last_sent` is committed with the
answers, so no second last answer is ever made.

### II.5.5 Flows across states (shared state changes, `flows.py`)

- **Binding change** (`bind`, `made`, `release`, `switched`; from H5, H10, H13, H26, H30; never waits for calls in
  flight): a new `BindingId` for the role, the old one `RELEASING` (`DISPOSE_DUE` if owned) with its tools hidden and
  its entries without a resolver `end_due`; pending calls keep their old binding; the role's sources made anew; offers
  that `follow` it stale with a `stale` notice; approvals naming the old binding removed; unsent work on it
  `tool_changed`; for `auth`, `credentials` emptied. A Workspace switch also resets `working_dir`, drops Skills (noted),
  closes helpers holding ends of the old Workspace, and releases an owned Sandbox (`DISPOSE_DUE`) with a new `sandbox`
  binding `WANTED`.
- **Stop rules** (`stop_rules`, `stop_work`; H9, H19, H22): idle → `stopped: false`; a refresh → `refresh.stopped`; a
  turn with no open work → `turn.stopped`, an inference obsolete; a turn with open work → unsent work `stopped`, its
  questions (a plan's included) to `withdrawals`, started commands of the turn due, helpers working for it
  `stop_due`; closing or ended → `stopped: false`. Which rule wins: `close` and `Stop` before `stop` before `steer now`
  before anything of the turn.
- **Results** (`result`, `tell`): a work's result becomes an event, `late` when its turn is over or the work is `LATE`;
  an `uncertain` is shown with the fixed note.
- **Unsettled entries** (`unsettle`, `settle`): made from an `uncertain {call_id}` with `RECONCILE` next where the
  binding's `describe` offers it, `end_due` when the binding is not active or the Agent is closing.

### II.5.6 Traces

Each arrow is one activation; "→ S" is its `enter`.

**T1, normal turn.** `message` (H7) → `IDLE` → `TAKE_JOB`: turn, user event → `PREPARE` → `LOAD_TOOLS`: `describe` to
model and `list` to `listing:files` together, each with `due = t + 600 s` → `PREPARE` → `ARM_WAIT`: one Wait until `t
+ 600 s` → `PREPARE` rests → answers (H29, H31) → `PREPARE`: no due left, but the Wait is kept (slice gate) →
`INFER`: inference sent, `due = t + 602 s`, covered by the kept Wait → … → answer (H37): one work → `ACT` →
`INVOKE_TOOLS`: sent → … → `INFER`: final text, `turn.end` → `PREPARE` → `ANSWER`: `ok {text, status: completed}`
sent → `IDLE` → `ARM_WAIT` (a slice after the spawn) gives the Wait back → `IDLE` rests. (A Wait that wakes before a
due is harmless: nothing is past, and `ARM_WAIT` plans again.)

**T2, a silent Model** [change 1]. `INFER` sends with `due = t + 600 s`; `ARM_WAIT` spawns a Wait until `t + 600 s`;
`PREPARE` rests holding no Worker. At `t + 600 s` the Wait sends `woke {id}` (H50) → `PREPARE` → `INFER` (deadline):
the call `abandoned`, `turn.end` `failed`, `no_answer` → `PREPARE` → `ANSWER`. No other message was needed. A later
`uncertain` from a non-`read` Model becomes an unsettled entry (H37); a later `ok` changes nothing.

**T3, partly failed.** Two calls: `ok` and `uncertain {call_id: c9}`. Turn answer: `ok {text, status: completed,
unknown: [{call_id: c9, …}]}`. The same digest is refused later; `resolve` (H16) → `IDLE` → `SETTLE_EFFECTS`:
`check_effect` → H49 → `SETTLE_EFFECTS`: `record_resolution` → H49: settled, the `resolve` answered.

**T4, stopped in `ACT`.** One `SENT` (a Sandbox `start`), one `ASKING`. `stop` (H9): unsent refused, the question to
`withdrawals`. `ACT` → `WITHDRAW_QUESTIONS` → `ACT` → `ANSWER`: `stopped` → `IDLE`. The `start` answers `run: r1`
(H43): `late`, `Started` due → `IDLE` → `CANCEL_WORK`: `cancel {run: r1}`.

**T5, recovered.** Worker lost after `INFER`'s send commit: the next Worker finds `inference` asked and rests after
`ARM_WAIT`. Lost before it: `INFER` builds the same request again (pure) and sends it once. Lost before `ARM_WAIT`'s
commit: no Wait was spawned and `has_arm_wait` holds again; lost after it: the `WaitRec` is recorded and the Wait's `woke`
comes to H50.

**T6, Workspace switch.** `configure {bindings: {workspace: E2}}` in `ACT` with one open `read` on E1: E2 active, E1
`RELEASING`, published tools hidden, a following offer stale with a notice, approvals removed, Skills dropped, the
owned Sandbox `DISPOSE_DUE`, a new one `WANTED`. The `read` answers on E1: `late`. `LOAD_TOOLS`, `DISCOVER_SKILLS`,
`PREPARE_SANDBOX` run one after another; `DISPOSE_SANDBOX` disposes of the old Sandbox once no command of it is open;
U4 gives E1 back after the `read`.

**T7, `Stop` with an open call.** `Stop` during `ACT` (H22) → `ANSWER`: `stopped` → `CLOSING` → `DISPOSE_SANDBOX`:
`DISPOSE_DUE` → `CLOSING` rests. The call answers `uncertain {call_id: c4}` → `SETTLE_EFFECTS`: `resolver` → ... →
`DISPOSE_SANDBOX`: `dispose` → `refused`: leftover → `HANDOVER`: `ended {unknown: [c4], resolvers, leftovers}`, ends
given back → `HANDOVER` (exit: Waits closed) → `ENDED`.

**T8, steer racing the final answer.** `steer` (H8) while an inference that did not show it is out; its final text is
kept as an assistant event, not final; the next `INFER` sends one more inference with the guidance.

**T9, Skill changed.** `skill__load {name: deploy}` → `LOAD_SKILL`: `LOADED v1`. A command with `files: changes` →
`skills.index` and `skill:deploy` stale → `LOAD_SKILL`: read again → `v2`, the Model told.

**T10, compaction failed.** Over budget → `compaction` → `COMPACT`: summary sent → `refused` → `compact_failed` →
`INFER`: still over budget → `limit`, `context_full` → `ANSWER`. Nothing removed.

**T11, parallel helpers.** `agent__task` twice → `RUN_HELPERS`: two `prov`s in one commit; each helper's set-up and
then its `task` by later activations as answers arrive; results shown in call order.

**T12, a helper never answers `close`** [change 3]. `close` with helper h1 `READY`: `close_due` → `CLOSING` →
`CLOSE_HELPERS`: `close` (key k), `close = {k, sent: 1}`, `pending[k].due = t + 10 s` → `ARM_WAIT`: a Wait until `t +
10 s` → `CLOSING` rests. `woke` (H50) → `CLOSE_HELPERS`: k again, `sent: 2`, `due` + 30 s → `ARM_WAIT` → … → after the
third wait: h1 `GIVEN_UP`, leftover, its narrowed Workspace end returned → `HANDOVER`: `ok {…, leftovers: [{…, ep}]}`
with h1's end transferred → exit → `ENDED`.

**T13, the heir goes away.** Last answer to the `close` requester with `more: true`; its channel closes before
`unresolved`. With `handover: "separate"`: `HANDOVER` sends `handover {unknown, resolvers, more: false}` to the
handover end, `heir` = it, those entries `given` in the same commit → exit. With `handover: "none"` and an open admin
end: nobody (the admin end is never chosen); the resolver ends stay, the Agent rests in `CLOSING` holding no Worker.

**T14, a refused `resolver`** [change 4]. `resolver` for c7 refused (H49): `end_refused`, `end_wait` 60 s. The last
answer names c7 without a resolver; the binding's end is kept. `SETTLE_EFFECTS`: `end_next = t + 60 s` → `ARM_WAIT`: a
Wait → `woke` (H50) → `SETTLE_EFFECTS`: `end_due` → `SETTLE_EFFECTS`: `resolver` → `ok` → `HANDOVER` hands it over →
exit → `ENDED`.

**T15, a plan.** `agent__plan {steps: [{tool: workspace__write, input: {path: {under: src}, text: {any: true}}}],
uses: 5}` with `text` in `any_fields`: candidate → `APPROVE`: `ask {kind: plan, choices}` → H40a approved → the next
five writes under `src` sent with no question.

**T16, a Skill disabled.** `configure {disabled_skills: [deploy]}` while an inference is out: body dropped, note
queued; that inference's `skill__load {name: deploy}` is answered `skill_disabled`.

**T17, an approval nobody answers** [change 6]. `APPROVE` asks with `due = t + 600 s`; `ARM_WAIT` covers it. `woke` →
`APPROVE`: the call to `withdrawals`, the work's result `expired` → `WITHDRAW_QUESTIONS` → `PREPARE` → `INFER` tells
the Model. Interaction's later `refused(withdrawn)` is dropped.

**T18, a tool call with no answer.** `INVOKE_TOOLS` sends with `due = t + 600 s`; `woke` → `INVOKE_TOOLS`: the work
`LATE`, result `no_answer: outcome unknown`; the turn goes on. The Tool later answers `uncertain {call_id: c8}`:
recorded `late`, an unsettled entry, named in the next answer; never sent again. At `close`, `CLOSING` waits for it.

**T19, a late credential** [change 7]. `acquireCredential` past `call_wait_ms`: the work `no_credential: no_answer`.
Auth later answers `uncertain {call_id: a3}` (an operation outside Auth's `describe.effects.effect_free`): an
unsettled entry on the `auth` binding, named in the next answer; a later work for the same resource and scope is
refused `uncertain_not_repeated`; at ending its `resolver` is asked and handed to the heir. Had it answered `ok
{cred}`, the reference would be kept with the principal and `auth` binding recorded at the send, for the next work
under that same principal and binding; if `auth` had been rebound meanwhile, the entry names the old binding and no
work under the new one uses it.

**T21, a late answer after a rebinding** [change 13]. An `infer` to Model binding M1 (a class other than `read`, so
`sent.may_effect` is true) is past its deadline; `configure` binds `model` to M2 (class `read`). M1 answers `uncertain
{call_id: m4}`: H37 reads `sent.may_effect` and makes an unsettled entry on M1, never judging it by M2's class. A
late tool result is read likewise with the `stop`, `files` and `answer` fields of the entry its inference showed,
even if the tool was offered again with another entry.

**T20, an earlier due while a Wait is tracked** [change 1]. A helper `task` is out with `due = t + 1 h` and a Wait
until then, spawned at `t`. The Model's inference is sent at `t + 5 min` with `due = t + 15 min`: a slice has passed,
so `ARM_WAIT` spawns a second Wait (room 2). When the inference answers, `next_due` is again `t + 1 h`, which the
first Wait covers: `ARM_WAIT` gives the second back once a slice has passed since its spawn. Had the inference been
sent at `t + 30 s`, no second Wait would be made in that slice: its deadline is acted on at the next message, at the
latest the first Wait's `woke`.

## II.6 Ends

- **Obtained:** at creation (`bindings`, a session's `tools` and `env`); with `task`, `configure`, `offer_tool`
  (H5, H10, H13; an end not transferred with the request is `bad_binding` or `not_transferred`); in answers the Agent
  asked for: `lookup` and `prov` (H30), Workspace `narrow` (H45: the archive's end, the Sandbox's Workspace end; H46:
  a helper's), Auth `derive` and listing `narrow` (H46), `resolver` (H49), a helper's resolvers (`inherit`). An end in
  an answer that is not kept goes to `returns` with the channel it came on (`unkept`), except a Workspace end returned
  by a refused `bind`, which goes back over itself.
- **Made:** the admin and handover ends (`MAKE_ENDS`), narrowed ends (U2), relay ends (`make_helper`), duplicates of
  the Model's end and of `same` bindings for a helper (`make_helper`), and [change 1] a spawn channel per Wait
  (`ARM_WAIT`).
- **Passed:** to a helper only by delegation (I.3.3) [change 12]; the narrowed Workspace end with `bind`; resolver ends
  with the last answer, an `unresolved` answer or a `handover`; a given-up helper's or Sandbox's end as `ep`. A Wait's
  channel is never passed.
- **Narrowed:** the Agent narrows nothing of its own but its own ends (`narrow`, U2, never wider, never `handover`); it
  asks services to narrow theirs (Workspace `narrow`, listing `narrow {tools}`, Auth `derive`).
- **Given back or closed:** a refused request's ends (U1); a released binding's end once invariant 6 holds (U4); a
  helper's unpassed ends at release or giving up; a Wait's channel when it woke (H50: the Wait gave its end back, upkeep closes it); a Wait's end when it is not
  needed (`ARM_WAIT`);
  every end at the exit (`HANDOVER`). A resolver end is never given back to its service to make room (invariant 6).

## II.7 Lifecycle, timed behaviour, late answers

- **Lifecycle.** Created (`started_up` at the first message) → `IDLE` ⇄ a turn (`PREPARE`, `ACT` and their states) →
  `closer` set by `close`, `Stop`, a `task`'s answer or a refused one-shot `task` → `CLOSING` and the duty states →
  `HANDOVER` (last answer, hand-overs) → `ENDED` (terminate when no peer holds an end). It ends only as I.8.2 says;
  with a duty left and no heir it rests in `CLOSING` for good, holding no Worker between wake-ups.
- **Timed behaviour** [change 1, 3, 4]. Every deadline is a committed due on its own record: a pending call's `due`
  (progress, question, helper work, and the repeated `close` and `dispose`, whose `due` moves with each send) and an
  `end_refused` entry's `end_next`. One Wait covers the earliest (`ARM_WAIT`, II.5.3), at most `limits.waits` live.
  A Wait is **cancelled** by giving its end back when no due needs it (every record answered, abandoned or settled) or
  when it is the latest and room is needed for an earlier due. A `woke` that does not match a tracked `WaitRec` (stale,
  late, from a cancelled Wait) is ignored. A wake is never proof: each owner compares its own due with `now`. `RetryLater`
  is never used [change 2].
- **Late answers** (README §8c) [change 6, 7, 9, 13]. A deadline ends the wait, never the call: the pending entry
  stays (`abandoned`) so the answer still correlates, and its row digests it against the call's recorded meaning
  (`sent`: end, binding, revision, principal, authority, effect class and entry fields), never against what is active
  now:

  | Late answer to | Digested as | Never |
  |---|---|---|
  | a source read or listing | dropped (no effect); ends returned | used for a newer generation |
  | `lookup`, `prov` of a role | the end released (`DISPOSE_DUE` if owned) | made active |
  | a Model `infer` | `uncertain` with `sent.may_effect` → unsettled entry on the binding it went to | used as the turn's answer; judged by the Model bound now |
  | a tool call (`LATE`) | result event `late`; `uncertain` → unsettled entry on the call's binding; by `sent.entry`: a started command stopped if its turn is over, files invalidated | the turn's result (which was `no_answer`); read with a newer tool entry |
  | a credential request | `ok {cred}` kept for `sent.principal` and the call's binding; `uncertain` with `sent.may_effect` → unsettled entry with its resolver duty | used by the work that timed out; given to another principal or `auth` binding |
  | a question | dropped; the outcome was `expired` and the question withdrawn | an approval |
  | a helper's `task`/`message` | the helper `READY`/`ENDED`, its unknown effects and resolvers inherited | the work's result |
  | a helper's `close`, a `dispose` after a repeat | taken as usual; a given-up leftover removed if before the last answer, else the answer reaches the heir that holds `ep` | evidence that nothing happened |
  | a relayed `ask` | passed to the helper unchanged | – |
  | a Wait's `woke` | ignored unless it matches a tracked `WaitRec` | evidence of anything |

## II.8 Replaceability

An independent implementation must honour Part I only: the ends and rights (I.2, I.3), every operation with its answers
and refusals (I.4, I.5), the composite rule and the one-shot `task` (its answer last), the unknown-effect shape and the
hand-over rules (I.6.3, I.8.2), the notices (I.4.6), the session-target mapping (I.4.7), the timed settings as `inspect`
shows them and that each deadline is acted on, never before its time, with no other traffic (I.9), the late-answer
rule with its recorded meaning (I.8.3), and opaque parts passed back unread (I.1.3). It may use
other states, commits, fields, policies and means of waking; a caller can tell it apart only by the numbers of I.9,
which are defaults. The services it calls are used through their own Part I only (`model.md`, `workspace.md`,
`registry.md`, `interaction.md`, `auth.md`, `provider.md`, `sandbox.md`, `mcp.md`, `tool.md`); none is assumed to be
SEL's, and an MCP server, a Workspace or a Model written from its Part I alone works unchanged.

**Conformance tests** (from Part I alone, outside the Agent): every operation's answers and refusals; rights and
`unbound`; repeats and `release`; `steer` never lost; `stop`, `close` and `Stop` with `ended` and `leftovers`; a silent
helper given up and its end received as `ep`; `handover_end` and `handover` to the designated party only, never to the
admin end; the session-target mapping; a Tool and an MCP server written from their Part I used with no Agent change;
I.10 with no Registry, Provider or Session; a Model-only Agent asks no other service; a silent Model's deadline acted
on with no other traffic (never before it; no latency bound); a late answer after a rebinding read as of the old
binding; a Model's opaque parts returned unchanged to that Model.

**No SDK change.** Handlers use only `ctx.state`, `ctx.via`, `ctx.owns`, `ctx.view` and `ctx.defer` (each with its
condition); state functions use `send`, `spawn`, `duplicate`, `transfer`, `close`, `commit`, `enter`, `terminate`;
resting is SDK §4.3's empty commit, with no hint. `std.wait` (`packages/core/src/entelia_core/wait.py`) and
`entelia_std.timing` are optional SEL implementation utilities (`timing.md`), nothing in the SDK.

## II.9 Changes from d0172a4

The tests of `tests/test_agent.py`, `test_agent_states.py`, `test_agent_effects.py` and `test_agent_recovery.py` (every
handler, the selectors row by row, recovery before and after every commit, invariant 24) stay; each change adds its
regression test, written first. New tests go to `tests/test_agent_wait.py` unless named otherwise.

1. **Deadlines wake the Agent (P0).** Today `PendingCall.due` wakes nothing: a silent peer stalls the Agent until some
   other message arrives. Add `Phase.ARM_WAIT` in `DUTIES`; `AgentState.waits` (`[timing.WaitRec]`), `next_wait`,
   `last_spawn_ms` and `limits.waits` (2); `Agent.has_arm_wait`, `Agent.arm_wait` (on `timing.wait_plan`, with the
   slice gate of II.5.3), `Agent.next_due` (new); `Agent.duty` (first); `Agent.past` on `entelia_std.timing.expired`;
   `Agent.not_holding` (a Wait never holds); `Agent.closing` (row 6b); `Agent.check` (invariants 2, 24, 25, 27);
   `Agent.exit` (Waits closed); `Handlers.on_woke`, `Handlers.on_wait_gone` (new); `harness.inspect` (`timing.waits`,
   `next_wake_ms`). `AgentState.format` 6 → 7, `tests/state_versions.json`, `docs/operations/formats.md` (format 6 is
   refused, not converted). Tests: `test_a_silent_model_fails_the_turn_on_its_wait_with_no_other_message` (T2);
   `test_an_answer_before_its_deadline_closes_the_unneeded_wait`; `test_an_earlier_due_gets_a_second_wait_and_never_more_than_two`
   (T20); `test_at_most_one_new_wait_per_slice_and_no_give_back_within_it` (T1, T20: a call sent just after another
   was answered is covered by the kept Wait); `test_a_due_with_no_tracked_wait_always_gets_one`;
   `test_a_stale_or_late_woke_is_ignored`; `test_recovery_before_and_after_the_arm_wait_commit`;
   `test_the_exit_closes_every_wait`.
2. **No `RetryLater` rests.** Remove `Agent.deadlines`, the hint in `Agent.rest`, `timed` from `agent.py`'s imports,
   and `tick_ms` from `state.TIMING` and `harness.timing`. Tests: `test_no_rest_of_the_agent_carries_a_hint` (every
   rest across a fuzzed run is an empty commit); `RetryLater` absent from `agent.py` (`tests/test_checks.py`).
3. **Repeats keep their deadline on the call.** `Child.close` and `Binding.dispose` become `{call, sent}`; the
   deadline is `pending[call].due`, set from `close_waits_ms[sent − 1]` at each send. `Agent.wait_of`,
   `Agent.close_helpers`, `Agent.give_up`, `Agent.dispose_sandbox`, `Agent.has_close_helpers`,
   `Agent.has_dispose_sandbox`, `harness.inspect`. Tests (T12):
   `test_a_silent_helper_is_closed_three_times_on_its_waits_then_given_up_with_its_end`; the same for `dispose`.
4. **The resolver retry wakes the Agent.** `Agent.next_due` includes `end_next`; `Agent.retries_due` uses `expired`;
   `Agent.settle_effects` sets `end_next` from `resolver_wait_ms`; `resolver_max_ms` moves to `limits`. Test (T14):
   `test_a_refused_resolver_is_asked_again_on_its_wait_after_the_last_answer`.
5. **Timed settings.** `state.TIMING` and `harness.timing`: each setting `Ms | None` (`None`: off), on by default
   (`resolver_first_ms` renamed `resolver_wait_ms`); `Agent.wait_of` gives `None` for an off setting;
   `harness.inspect` shows `timing` (H12). Tests: `test_an_off_setting_gives_no_due_and_no_wait`;
   `test_a_model_only_agent_asks_no_service_and_meets_its_deadlines` (Phase 3.3); the existing
   `test_the_wait_policies_are_committed_settings_with_the_ten_minute_and_one_hour_defaults` updated.
6. **Questions expire, distinct from denial; answers only from `choices`.** `Agent.approve`, `Agent.ask_plan`,
   `Agent.authorize` send `choices` explicitly (`["approve", "deny"]`, `["done", "deny"]`; today the code relies on the
   kind's default) and, past `question_wait_ms`, record `expired` (plan: `{approved: false, expired: true}`) instead of
   `not_approved: no answer`; `Handlers.on_approve`, `on_plan`, `on_authorize` take `refused(expired)` as
   `expired` and anything but the named choice as no. Tests: the existing
   `test_an_approval_question_past_its_deadline_is_withdrawn_and_taken_as_a_denial` becomes
   `test_an_approval_question_past_its_deadline_is_withdrawn_and_expired` (T17);
   `test_an_interaction_expiry_is_expired_not_denied`; `test_a_free_text_answer_never_approves`;
   `test_approval_and_consent_questions_name_their_choices`.
7. **The credential class from Auth's `describe`; an `uncertain` credential kept.** `agent.EFFECT_FREE` and
   `handlers.NOT_CURRENT` lose `P_.CREDENTIAL`; `Agent.effect_free` takes an Auth call as effect-free only when
   `harness.may_effect` says so; `harness.reserved_calls` reserves room for an Auth call that may have an effect;
   `Handlers.on_credential` keeps a late `ok {cred}` and turns an `uncertain {call_id}` into an unsettled entry on the
   `auth` binding (`flows.unsettle`, digest from `harness.effect_digest("auth", …)`), as `on_invoke` does;
   `Agent.authorize` refuses `uncertain_not_repeated` while such an entry is open and checks room. Tests (T19):
   `test_an_uncertain_credential_is_an_unsettled_entry_with_its_resolver`;
   `test_a_late_credential_reference_is_kept`; `test_an_open_credential_effect_is_not_repeated`;
   `test_worker_lost_between_the_credential_commits_changes_nothing` (`tests/test_agent_effects.py`).
8. **Late answers per README §8c.** The rows of II.7 not covered by changes 1, 6, 7 and 9 are [now]; one test pins
   them all: `test_every_late_answer_is_digested_and_never_used_as_the_turns_result` (one late answer per purpose, each
   after its deadline).
9. **A `dispose` answered `uncertain` is handed over.** `Handlers.on_dispose`: `ok` → `RELEASING`; `refused` →
   leftover, end given back; `uncertain` → `GIVEN_UP`, leftover `{what: "sandbox", out, sandbox: bid}`, the end kept
   for `HANDOVER`'s `ep`; `Agent.check` invariant 20. Test: `test_an_uncertain_dispose_hands_the_sandbox_end_to_the_heir`.
10. **No built-in listing rule.** `harness.MCP_RULE` is removed from `Handlers.on_describe` and `Agent.source_request`;
    a listing with no published and no given rule gets source `list:<b>` failed `no_rule`. Test:
    `test_a_listing_without_a_rule_offers_nothing_and_says_no_rule`; MCP with its published rule unchanged
    (`tests/test_agent.py`).
11. **The Registry list is read while any feature that uses it is on.** `Agent.discover` reads `registry.list` when
    `tools`, `listings`, `helpers` or `sandbox` is on (today only `tools` or `helpers`). Test:
    `test_with_only_listings_on_a_registry_listing_source_is_bound`.
12. **Helpers get listing ends only by delegation.** `Agent.make_helper` passes a listing end per its binding's
    `delegation` (`none`: nothing; `{narrow}`: `narrow {tools}`; `same`: a duplicate) and no longer reads the source's
    `describe.ends` to decide. Test: `test_a_helper_gets_a_listing_end_only_as_its_delegation_allows`.

13. **Late answers read against the recorded meaning (P0).** Today H42 takes the credential's principal from the
    `auth` binding active at the answer (`handlers.py` `on_credential`), H37 and `Agent.effect_free` judge a Model's
    class by the Model bound now (`harness.model_class`), and H43 reads `stop`, `files` and `answer` from the current
    `tool_table` entry. Add `PendingCall.sent` (`Sent`, II.4) set by `Agent.ask` from the new pure
    `harness.sent_of(s, purpose, binding, req, work)` in the commit of the send; `Handlers.on_credential` stores
    `sent.principal` and `p.binding`; `Handlers.on_infer` and `Agent.effect_free` read `sent.may_effect`;
    `Handlers.on_invoke` reads `sent.entry`; a kept credential serves a work only while its `binding` is the active
    `auth` binding (today `flows` clears `credentials` at an `auth` rebinding, but a late answer then adds one back
    under the old binding and the new works use it): `Agent.credentials_wanted`, `Agent.has_authorize` and
    `Agent.invoke_tools` look it up through `Agent.cred_key` with the binding; `Agent.check` invariant 28. Tests
    (`tests/test_agent_effects.py`): `test_a_late_credential_keeps_the_principal_and_binding_it_was_asked_under`;
    `test_a_late_uncertain_infer_is_judged_by_the_model_it_went_to` (T21);
    `test_a_late_tool_result_is_read_with_the_entry_its_inference_showed`.
14. **Opaque parts passed back.** `harness.answer` keeps the Model answer's opaque parts (`model.md`) in the assistant
    event with the `model` binding; `harness.messages` returns them unchanged in later inferences while that binding
    is active and their round is not compacted, and counts them in `harness.budget`; `harness.transcript_text` (the
    summary request) leaves them out. Tests: `test_opaque_parts_go_back_unchanged_to_the_same_model`;
    `test_opaque_parts_are_dropped_after_a_model_rebinding`; `test_the_agent_never_reads_opaque_parts`.
15. **A creation binding states its delegation (found after change 12).** Change 12 left a binding made at creation
    with `delegation: none` always: a session target's `tools.<name>` comes with no request that could say otherwise,
    so a helper could no longer be given a narrowed MCP end (a feature lost against `d0172a4`, which read the source's
    `describe.ends`). New creation parameter `delegation: {role|name: Delegation}` (I.4.7), committed;
    `Handlers.started_up` binds each `bindings` role and `tools` name with it; the descriptor checks its shape. The
    standard definition gives its target `delegation: {mcp: {narrow: {op: narrow}}}`. Format 8. Test:
    `tests/test_conversations.py::test_a_subagent_works_with_a_narrowed_workspace_and_its_own_auth_end` (unchanged),
    `tests/test_agent.py::test_a_creation_binding_passes_to_a_helper_as_its_creator_delegates_it`.

16. **`same` is checked at bind and again at each delivery** (owner's decision, 28 December; I.3.3). At `faebed9` no
    strict condition was checked: any binding stated `same` reached a helper as a duplicate, credentials included.
    New: `harness.same_refusal` (the conditions), `harness.delegation_ok` (the shape); `Handlers.bindings_error` and
    `op_offer_tool` refuse `bad_contract: delegation`; `Agent.check` refuses a creation whose `delegation` states
    `same` for a role that may not have it; `Agent.withheld` re-checks at `make_helper`'s setup and again where the
    duplicate is made. No state change. Tests (`tests/test_agent.py`):
    `test_same_is_refused_at_bind_unless_its_strict_conditions_hold`; `test_same_is_checked_again_at_each_delivery`.

17. **A final answer's opaque parts are kept in the conversation record** (owner's decision, 28 December; I.1.3). At
    `faebed9`, `take_answer` dropped the opaque parts of a final answer (only an intermediate turn's assistant event
    kept them), so the next turn sent the Model its own final answer without its thinking. New: `Turn.opaque` set by
    `take_answer` for a completed final answer, `Closer.opaque` for a `task`'s; the `ANSWER` state and the closer tell
    the answer event with `parts` and `binding`; `harness.messages` sends an answer event's parts back unchanged to the
    Model binding that made them, as for an assistant event (dropped after a rebinding or compaction as before). Format
    9. Test: `tests/test_agent_wait.py::test_a_final_answers_opaque_parts_are_kept_in_the_conversation_record`.

## Open questions

1. **Waits in the minimal configuration.** Settled by the lead: no resource executor is created; Waits exist only while
   a deadline is pending (I.1). The `std.wait` interface is `timing.md` Part I (spawn `{until_ms, id}`, `woke {id}`,
   cancel by giving the end back).
2. (Closed: see 1.)
3. **An `uncertain` `dispose`.** Handing the Sandbox's management end to the heir (change 9) keeps someone able to
   dispose again; the alternative is giving the end back and trusting the Sandbox's own clean-up duty. Confirm.
