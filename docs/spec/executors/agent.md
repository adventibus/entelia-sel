# The general Agent as a SEL executor

**Status: first design, before implementation.** It builds on the shared contract (`README.md`) and on the master plan
(Part C, sections 5.5, 6, 7, 10, 12). **[now]** is the code at `entelia-sel` `2534320` (`packages/agent/src/entelia_agent`,
cited as `agent.py:N`, `tools.py:N` and so on). **[new]** is proposed. `docs/spec/agent.md` describes today's Agent and
stays as the record of what was built. This file says what the Agent becomes and how a caller uses it. Formal and the
Engine are not changed. Revised 26 and 27 December with the owner's decisions, rewritten to the implementation
standard of README §8 and §8a (`open-questions.md`, "Owner direction of 27 December"), and revised with the owner's
decisions of 28 December (A4, B3, B4, B5, E1–E4; `open-questions.md`, "Owner decisions of 28 December").

---

# Part I: public contract

Part I is enough to use the Agent, or to write a compatible one. It names no internal state, commit or transition.

## I.1 Purpose

- **What it is.** `std.agent` holds one conversation. It asks a Model what to do, calls the tools it was given, and
  answers each request with a final text. It is an ordinary executor.
- **What it needs.** One Model end. Everything else is optional: files, tools, Skills, a Sandbox, helpers, user
  approval, credentials, discovery, an archive.
- **What it does not do.**
  - It runs no command and touches no file itself. Every outside effect is a call to another executor's endpoint, under
    that executor's contract.
  - It grants nothing. An endpoint it holds lets it ask; the service decides.
  - It has no tool code of its own for any service. A new Tool executor, an MCP server included, is used at run time
    through `offer_tool` or a listing, with no change to the Agent.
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
| `listings` | `listing:<name>` | Tools read from listing sources through their listing rule (C.7 calls this "MCP") |
| `sandbox` | `sandbox`, or a `provider` that makes one | Commands, through the Sandbox's published offer (I.8.4) |
| `helpers` | a `provider` that makes Agents | Helper Agents the Model drives (I.1.4) |
| `relay` | `helpers` and `interaction` | Helpers may ask the user through the parent (I.3.3); off by default |
| `archive` | `archive` | The full transcript kept outside the Agent |
| `compaction` | `model` | Old conversation replaced by a summary |

Only the Model is required. Each feature may be turned on or off while the Agent runs (I.7). What may differ by binding
(the Model's limits, the tools a listing gives, whether the Workspace reports versions) is read, never assumed.

### I.1.2 Skills [new]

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
- **Single Skills can be disabled** [new, decision E1 of 28 December]. `configure {disabled_skills: [name]}` sets the
  Agent's own per-Skill policy, kept in its committed state; it is the Agent's context policy, not a Workspace or
  Skills-executor feature. A disabled Skill is not in the Skill list, cannot be loaded (`skill__load` answers the Model
  `skill_disabled`), and a body already loaded leaves the input, with a note to the Model. The policy is by name, so it
  also holds for a Skill found later under that name. It applies from the next inference: one already sent keeps what
  it showed.
- `inspect` lists every Skill with `{name, state: "listed" | "loaded" | "stale" | "disabled", version}`.

### I.1.3 What the Model sees [new]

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

**Project files and Skills never widen authority.** Their text is shown to the Model and nothing else: they cannot add
or show a tool, change `approval`, a feature, a limit, a binding, a delegation or a right, and a Skill that names
commands or scripts gets them run only through tools the Agent already shows, under the same approvals.

### I.1.4 Helpers [new as a contract]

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

**The `agent__` namespace** [names approved, decision E4 of 28 December] is this Agent's own tool namespace toward its
Model: `agent__task`, `agent__start`, `agent__message`, `agent__steer`, `agent__inspect`, `agent__stop`, `agent__close`
and `agent__plan` (I.6.2). **These tools, `agent__plan` and `skill__load` included, are tools the official General
Agent offers its Model, not SEL protocol** [owner decision of 26 December]: no other executor sends or answers them,
no SEL contract names them, and another Agent may name its own tools otherwise or have none. Every name
beginning `agent__`, and `skill__load`, is reserved: a registered tool that would take one is refused explicitly
(I.3.2), never shadowed and never shadowing.

## I.2 Endpoint

### I.2.1 Ends to the Agent

| End | How one gets it | What it carries |
|---|---|---|
| **Owner end** | Kept by whoever created the Agent (a User Session, a parent Agent, a Provider's requester) | Every use right (I.3) |
| **Narrowed end** [new] | `narrow {rights}` through an end that holds those rights; the new end comes in the `ok` | Only the rights named |
| **Admin end** [new] | With `admin: "separate"`, transferred to the creator in an `admin_end {end}` notice at creation | Only `admin` |
| **Relay end** [new] | Made by a parent for its own helper, with `relay` on | Only `relay` |
| **Handover end** [new, 26 December] | With `handover: "separate"`, transferred to the creator in a `handover_end {end}` notice at creation | Only `handover` |
| **Heir end** | The end that received the Agent's last answer or `ended` notice | `unresolved`, in addition to its own rights |

- **A plain duplicate carries nothing** [new]. A duplicate made outside the Agent is not one the Agent made: every
  request on it is `refused(unbound)`. [now] every end that can send is served.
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

- **Workspace and archive are separate bindings** [new]. Switching the working Workspace never moves the archive. [now]
  both use `tools["workspace"]`.
- **Each binding is optional except `model`.** [now] a Workspace is required ( `docs/spec/agent.md` §4).
- **`model` comes at creation, or by a named `lookup` through the `registry` binding** before the first turn (as a
  session target, I.4.7) [now: `model_source`].
- **Every bound end is a new binding.** A role that gets another end has a new binding number; calls already sent stay
  with the end they went to (I.7).

### I.2.3 Ends received, given back and passed on

- **Received:** with `task`, `configure` or `offer_tool`, transferred with the request; or in `lookup`, `prov`,
  `narrow`, `derive` and `resolver` answers the Agent asked for.
- **Given back.** Each binding's end goes back to its service when the binding is released and no call uses it. A
  refused `task`, `configure` or `offer_tool` gives every end it carried back to the sender with the refusal. At its
  end the Agent owns nothing.
- **Passed on.** Only resolvers, with its answers; and to a helper, only what each binding's `delegation` allows
  (I.3.3).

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
| `handover` [new, 26 December] | none of its own: the end holding it is the designated party that receives the `handover` notice when the heir is gone (I.8.2), and then asks `unresolved` as the heir |

- The owner end holds the first six. `admin` comes from the creation parameter `admin` [new]:
  - `false` (the default): no end holds it; the system instructions are those of creation.
  - `true`: the owner end also holds it, for a creator that is itself the administrator (a plain executor, I.10).
  - `"separate"`: the owner end does **not** hold it. At creation the Agent makes one end with only `admin` and
    transfers it to its creator in an `admin_end {end}` notice. The creator passes it on unused to whoever manages the
    system instructions. A User Session creates its Agents this way (`session.md` §4.4, "Administration"). User session
    rights and system administration are never held by one end.
- `handover` comes from the creation parameter `handover` [new, owner decision of 26 December], the Agent's own end policy for who takes
  its unsettled duties when the heir is gone (I.8.2). It is not a shared permission system: it names one end of this
  Agent, nothing more.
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
  `admin` and handover ends cannot `narrow` (they lack `manage`). `relay` is held only by an end a parent makes for its own helper.

### I.3.2 Who may register tools

- An end with `offer` may offer, and may change or withdraw only offers with its own `source` made through that same
  end.
- The Agent itself registers entries from a listing source, a published offer or a Registry description that its owner
  bound.
- **The Model never can.** A tool name the Model writes grants nothing. A name already held by another source is
  `refused(name_taken)`; nothing is shadowed silently.
- **The Agent's own names are reserved** [new, E4]. An offered entry whose name begins `agent__` or is `skill__load` is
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

- **What a helper gets:** the Model, a narrowed Workspace end, a derived Auth end, and any binding whose `delegation`
  allows it. It never receives the parent's Sandbox or Interaction end. A helper that must run commands gets its own
  Sandbox, bound to its narrowed Workspace end [new, later].
- **Helpers may ask through the parent** [new; optional, not the common path]. A helper gets no `interaction` binding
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

Requests, answers and repeats follow README §1 and §2. The Agent itself never answers `uncertain` [new]: where an
outside effect is unknown, it answers `ok` and names it (README §2 rule 5, §5).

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

`unknown`, `resolvers` and `more` are exactly README §5's shape. [now] the field is named `uncertain` and `more` is a
count.

**`task {text?, input?, bindings?, allow?}`** (right `converse`)
- A one-shot conversation: the Agent serves this one request and then closes. A helper receives its work this way.
- `text?: str`, `input?: object`, at least one; together at most `message_chars` (`input` is shown to the Model as JSON
  after the text) [new: `input`; now `text` is required]; `bindings?: {role: EndRef}` as in `configure`;
  `allow?: [str]` the only tool names it may show.
- **Result:** `ok TurnResult`, its last answer [decision B3 of 28 December]: it comes only once every effect of the
  task is settled or lawfully handed over, that is, once every call the Agent sent has been answered (or given up as
  I.8.2 says, for a helper) and every unknown effect is either settled or named in `unknown` with its resolver
  transferred in this answer (the rest by `unresolved`, `more: true`). An entry for which the Agent holds no resolver
  is named and stays the Agent's own duty (I.8.2). No text is answered earlier with the resolvers following later.
- **Composite rule:** `refused` only before any call went out; after that `ok` with `status` saying how it ended.

**`message {text?, input?}`** (right `converse`)
- One more user message in a long conversation (`text` and `input` as in `task`). Served one at a time, in the order
  accepted.
- **Result:** `ok TurnResult` when the turn ends. Unknown effects are named; resolvers come only with the last answer.

**`steer {text?, input?, apply?}`** (right `converse`) [new]
- Changes the current turn without stopping it. `apply: "now"` drops an inference in flight and asks again with the
  guidance; `"next"` (the default) adds it to the next inference.
- **Result:** `ok {applied: "now" | "next"}`. A `steer` answered `ok` is applied in that turn (I.7).

**`stop {}`** (right `converse`)
- Ends the current turn; the Agent stays. Nothing new starts. Calls already sent are waited for; commands they started
  are cancelled through their own contract; unknown effects are reported.
- **Result:** `ok {stopped: bool}` at once; the stopped turn's own request is answered with `status: "stopped"`.

**`configure {…}`** (right `configure`) [new]

```
configure {
  user_instructions?: str | null,
  features?:  {feature: bool},                 # I.1.1; "model" cannot be turned off
  approval?:  [str],                           # tool names or "<prefix>*" whose calls need the user's yes
  limits?:    {limit: int},                    # each up to its ceiling
  working_dir?: str,                           # relative to the working Workspace's scope root
  disabled_skills?: [str] | null,              # E1: Skill names not listed or loaded (≤ 64); null: none; replaces the list
  bindings?:  {role: EndRef | Listed | null},  # null: release that binding; Listed only for listing:<name> roles
  apply?:     "now" | "next"                   # for instruction changes during an inference; default "next"
}
```

- **Result:** `ok {revision: int, changed: [str], releasing: [role]}`. `releasing` lists bindings whose end goes back
  once their last call ends. A refused request changes nothing, and every end it carried comes back with the refusal.
- A Workspace switch is `bindings: {workspace: <new end>}` (I.7). A listing source is bound as
  `bindings: {"listing:<name>": {end: EndRef, rule?: ListingRule}}`; without `rule` the source's published rule is used.
- Settings are part of the Agent's committed state from creation and `configure`; no Worker configuration changes what
  a request means.

**`instruct {system: str, apply?}`** (right `admin`) [new]
- Replaces the system instructions, at the next inference or, with `apply: "now"`, at once. **Result:** `ok {revision}`.

**`inspect {parts?, limit?, cursor?}`** (right `observe`) [new]
- **Result:** a committed summary, never a live stream: `ok {progress, phase, turn?: {seq, status, calls, inferences,
  waiting_for: [str]}, features, bindings: [{role, binding, open_calls, releasing}], tools: [{name, source,
  revision: str, hidden}], sources: [{name, status, version}], skills: [{name, state, version}], helpers: [{helper,
  status, progress}], work: [{cid, tool, status}], unknown: [Unknown], limits, archive: bool, input?, next?: str}`.
- `progress` is `session-target/v1`'s shape (`session.md` §4.4): `{status: "idle" | "working" | "waiting" |
  "closing", summary: str (at most 2,048 characters, the last turn event), through: int (the transcript sequence)}`.
  It is answered at once, never queued behind a turn.
- `input` only with `parts: ["input"]`: `{inference: int, digest: str, sections: [{part, items, size, cut}],
  request?: object, archived?: str}` for the latest inference. `digest` is `sha256:` of the JCS form of the request
  sent; `sections` follow I.1.3's order with what each held and what was cut; `request` is the request exactly as sent
  while that inference is still waiting; afterwards `archived` names its archive file when `archive` is on, and only
  `digest` and `sections` remain otherwise. `request` is paged with `limit`, `cursor`, `next` (README §7).
- Lists are cut and paged as README §7 says.

**`offer_tool {offer}`** (right `offer`) [new]: the end named in `offer.endpoint` is transferred with the call (I.4.3).
- **Result:** `ok {offer: str, revision: int, tools: [str]}`. The names are shown from the next inference.
- **End ownership:** from the `ok`, the end is the Agent's. Tools of one offer share its end; separate offers keep
  separate ends. A new revision with a new endpoint replaces the old binding; the old end goes back once no call uses
  it. On every refusal the end comes back with the refusal.

**`withdraw_tool {source, names?}`** (right `offer`) [new]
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

**`narrow {rights}`** (right `manage`) [new]
- **Result:** `ok {end: EndRef}`, a new end to the Agent with exactly `rights`, transferred with the answer.

**`close {}`** (right `manage`)
- Stops the turn, refuses what is queued, waits for every call sent (a helper's `close` only as I.8.2 bounds it),
  gives every end back, and ends once it carries no unsettled duty of its own (I.8.2).
- **Result:** answered last: `ok {unknown?, resolvers?, more?, leftovers?}` (`leftovers` as in I.8.2). While a `task`
  runs, the resolvers go with the `task`'s answer instead (I.8.2, B5).

**`ask {…}`** (right `relay`, a helper's relay end only): Interaction's `ask` request, answered with Interaction's
answer unchanged (I.3.3).

### I.4.2 Ending words (README §6)

The Agent accepts `stop`, `close` and the `Stop` notice (I.8.2). It has no `dispose`: it owns no resource for a caller.

### I.4.3 Offers and tool entries [new]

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

### I.4.4 Listings [new]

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
- For an MCP server the published rule is `{list_op: "list", operation: "invoke", name_field: "operation",
  input_field: "input", expect_field: "expect", answer: "content", credential: {resource: <describe.resource, default
  "mcp">, field: "cred"}}` (`mcp.md` §4.3). MCP's `list` answer is used unchanged.
- **`expect` by default on approved calls** [decision B3 of 27 December]. When an entry has `expect_field` and a call to
  it needs approval, the Agent puts in that field the revision the approval was given for. The source then refuses the
  call if the tool changed (`tool_changed`, shown to the Model like the Agent's own); the approval is not used. The
  check has the source's stated limits: for MCP it is not atomic, one listing made just before the call (`mcp.md`
  §4.2, §5). For a server whose tools are guaranteed not to change (`tools_fixed`), MCP checks the field against its fixed
  digests at no extra cost. A call that needs no approval is sent without it.
- Entries are registered with the same checks as an offer; `name_taken` and `bad_contract` items are listed in
  `inspect`, never shown to the Model.

### I.4.5 Standard bindings: no hand-written mapping [new]

A developer using the standard Agent writes no `ToolEntry` or `ListingRule` for a Workspace, a Sandbox or an MCP
server. **The service publishes its own default offer** as part of its contract: the Workspace and the Sandbox in
`describe.offer` (`{tools: [ToolEntry]}`, the same document a Registry description or a session's `descs` may carry),
an MCP server in `describe.listing`. When the `workspace`, `sandbox` or a `listing:<name>` role is bound, the Agent
reads it and registers it against that binding's end; a new end for the role means reading it again (I.7). An explicit
`offer_tool` or rule replaces the published one. For a service that publishes none, an optional SEL helper
(`entelia_std`) builds the document as data; the Agent never has service-specific tool code. **An MCP server with
`ends: bound`** (`mcp.md` §3) is never bound from a Registry `lookup`, whose plain duplicate carries nothing: whoever
binds the Agent passes an end that server made by `derive` or `narrow {tools}` (a User Session through
`tools.<name>`, `session.md` §4.4).

### I.4.6 Notices the Agent sends [new]

| Notice | To | When |
|---|---|---|
| `admin_end {end}` | the creator, on the creation channel | at creation, with `admin: "separate"` |
| `stale {source, role, binding}` | an offerer, on its offer channel | the binding its offer `follows` changed (I.7) |
| `handover_end {end}` [new, 26 December] | the creator, on the creation channel | at creation, with `handover: "separate"` |
| `ended {unknown?, resolvers?, more?, leftovers}` | the end a `Stop` came on | when the Agent ends after `Stop` (I.8.2) |
| `handover {unknown, resolvers, more?, leftovers?}` [new, B4] | the end holding `handover`, the designated party (I.8.2), only if there is one | in place of the last answer when the heir's channel is already closed, or after it when the heir's channel closed before it took every resolver; the designated party becomes the heir |

### I.4.7 As a session target (`session-target/v1`) [new]

The Agent meets `session.md` §4.4 with no adapter:

| `U` sends | The Agent takes it as |
|---|---|
| `env` (an end to the session's Registry) | the `registry` binding; the `model` binding (and any other role the creation parameters name, such as `interaction`, `auth`, `provider:<name>`) is then obtained by a named `lookup` through it before the first turn, so `model` is not needed at creation in this case |
| `tools.<name>` (derived ends) | the binding of the role `<name>` (`workspace`, `auth`, …); its tool entries, if any, from `descs.<name>` |
| `once: true` | task mode: the conversation is the one `task` and the Agent closes after answering it |
| `home`, `descs`, `stream` | the archive location, the services' descriptions, the stream reference for inference deltas |
| the target's `init` | creation parameters (system instructions, features, limits, `approval`, `skills`); `admin: "separate"` when `U` has a managing party |
| (Agent → `U`) `admin_end {end}` | the separate `admin` end, which `U` passes unused to the managing party |
| `task`, `message`, `steer` with `{text?, input?}` | as I.4.1; `steer` without `apply` is `"next"` |
| `configure {settings}` | `configure` with the user-settable fields of `settings` (`user_instructions`, `features`, `approval`, `limits`, `working_dir`, `disabled_skills`, `apply`). `bindings` inside `settings` is `refused(bad_request)`. `U`'s owner end never holds `admin` |
| `inspect {}` | as I.4.1; the answer includes `progress` |
| `resolve {…, by, under}` | as I.4.1; `under` accepted |
| `stop`, `close`, `refresh`, `unresolved` | as I.4.1 |
| the `Stop` notice (on the spawn channel, which holds `manage`) | as I.8.2 |

- `handover` is not among what `U` sets: a session target runs with `handover: "none"` unless the target's `init`
  names a designated party (26 December). The managing party that receives the `admin` end is not thereby one.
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
`not_authorized`, `no_credential`, `not_run`, `stopped`; [new, 28 December] `skill_disabled` (E1), `plan_pending` and
`bad_plan: <why>` (`agent__plan`, I.6.2).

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
| a leftover with `ep` (a helper given up) | You now hold that helper's end: its late `close` answer comes to you; `inspect`, `unresolved` (once it answered last) or `close` it under its own Part I |
| no answer yet | Not a failure. The Agent holds no Worker while it waits |

A Worker lost at any point changes nothing a caller sees.

## I.6 Effects

### I.6.1 The Agent's own

The Agent has no outside effect of its own; every effect is a call through a binding, under that service's contract.
Its operations are effect-free except through the calls a turn makes. A turn's answer follows README §2 rule 5: `ok`
with `status`, naming every unknown effect.

### I.6.2 Approvals [new]

README §6's rule, with Interaction's fields (`interaction.md` §4.5). Which calls need approval is the owner's
`approval` list.

- **What an approval binds:** `binding` (`"<role>#<n>"`, the binding number of I.2.2), `operation`, `revision` (the tool
  revision string, so a changed offer or a changed Tool both ask again), `scope` (the binding's end's authority as its
  service states it, or `null`; for an entry with `credential`, also the credential's `{principal, resource, scope}`),
  and `input_digest` over every field of the request to be sent (`op`, the `fixed` fields, the input, the
  `expect_field`) after `paths` are mapped; the credential reference, obtained after the approval, is the one field left
  out.
- **How long:** `expires {uses, until?}`: a number of calls (default 1) and, optionally, `"turn:<seq>"`. No expiry by time
  until a committed time input exists.
- **Only `choice == "approve"` is a yes;** `deny`, any other choice, `refused` and `uncertain` are no. Before a call is
  sent, every bound field is checked again against the request about to be sent; any difference means asking again.
- **A cut input is never approved** [decision B2 of 27 December]. Interaction always gets the whole request. A request
  too large for one question cannot be approved by digest: it is covered only by an approved plan step whose `range`
  contains it (below), or the call is `refused(not_approved: too_long)` as its result.
- **Plan approvals carry an explicit input range.** A plan step names `binding`, `operation`, `revision`, `scope` and
  `range` instead of `input_digest`. `range` names **every** field of the request (except `op`, the credential
  reference and the `expect_field`) with one of `{is: value}`, `{one_of: [value]}` (≤ 16) or `{under: path}` (a mapped
  path field). A request with a field the range does not name, or outside it, is asked again. A plan step lasts
  `expires {uses, until: "turn:<seq>"}`, both shown.
- **No open field by default** [decision B1 of 27 December]. `{any: <reason>}` only for a field the entry's
  `any_fields` names, with the reason its operation's specification gives. Repeat safety is never such a reason; an
  offer or published entry whose `any_fields` gives none is refused `bad_contract: any_fields`.
- **How a plan is asked** [new, decision E3 of 28 December]. A plan approval is optional, never a required step, and
  there is no shared Plan standard. Only the Model proposes one, through the Agent's own tool `agent__plan`, shown while
  `interaction` is bound and some shown tool needs approval:

  ```
  agent__plan {reason: str (≤ 1 KiB),
               steps: [{tool: str, reason: str (≤ 512 chars),
                        input: {field: {is: v} | {one_of: [v]} | {under: path} | {any: true}}}],   # 1 to 20 steps
               uses?: int}                    # calls each step allows, default 1, at most `turn_tool_calls`
  ```

  The Agent checks the proposal against its own state (every `tool` shown and needing approval; every field named is
  in the tool's input schema, and a field not named must be absent from a call the step covers; `under` only for a `paths` field; `{any: true}` only for a field the entry's
  `any_fields` names, whose reason is the entry's, never the Model's), turns each step into I.6.2's step for the request
  that would be sent (the entry's `fixed` fields as `{is}`, `paths` mapped, the step's `binding`, `operation`,
  `revision` and `scope` as of that moment) and records it as the one plan candidate; a proposal that fails a check
  is the tool's result `bad_plan: <why>`, and a second one while a candidate is out is `plan_pending`. Then it sends
  Interaction one `ask {kind: plan, about: {plan: [step], expires: {uses, until: "turn:<seq>"}}}` with every step
  whole, each exactly `{tool, reason, binding, operation, revision, scope, range}` (`interaction.md` §4.2: at most 20
  steps). Only `choice == "approve"` on exactly those steps approves them, as plan steps with that `expires`; the tool's result is `{approved: bool, steps: int}`
  either way. Each later call is compared with the approved steps before it is sent (the re-check above); a call
  outside every step is asked on its own. **The Agent never asks a plan by itself**, and never because an input is
  large: a request too large for one question that no approved step covers is `refused(not_approved: too_long)` as its
  result, and the Model may then propose a plan.

### I.6.3 Unknown effects and sending again (README §5)

- The Agent never sends a call again by itself. An `uncertain` answer is kept as an unsettled entry and shown to the
  Model as "may have happened; not repeated".
- A later call with the same effect (same binding role, operation, fixed fields and input, or the same `effect_group`)
  is `refused(uncertain_not_repeated)` while the entry is unsettled, unless the Tool's `describe.effects.repeat_safe`
  names the operation **and** the Tool's `check_effect` has reported the first call fenced. Then it is sent under a new
  key; the first entry stays.
- An entry is closed only by evidence about that call (the Tool's `reconcile` or `check_effect`, or a person's
  `resolve`), or by `superseded`.
- **`inspected`** [decision A1 of 27 December]: the Agent never claims an inspection of its own. A person's `resolve
  {disposition: not_happened, evidence}` is passed to the Tool's `check_effect`, which allows it only while the call is
  fenced and only if the evidence decides the effect by the operation's own rule.
- **`superseded`** [decision A2 of 27 December]: asked only when **all** hold: the Tool reported the first call fenced;
  the later call went through the same binding (never a later binding of the role), with the same `scope` and the same
  `input_digest`; the operation is in `describe.effects.supersedable`; the later result is `ok` and not a reported
  failure. The Tool may still answer `not_superseding`; then the entry stays.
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
- **A binding changes at once, with everything that depends on it** [new]. A `configure` never waits for calls in
  flight. From its `ok` on, when a role gets a new end (or is released):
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
looks it up), `system`, `features`, `limits`, `approval`, `skills` (Skill locations), `once`, `home`, `stream`,
`admin`, and the session-target inputs of I.4.7. No Workspace is required. With `admin: "separate"` the `admin_end`
notice is the first thing the Agent sends.

### I.8.2 Stop, close and ending

- **`stop`** ends the current turn only (I.4.1).
- **`close`** stops the turn, refuses queued work `closed`, waits for every call sent, cancels started commands,
  closes helpers (bounded, below), gives every end back, then answers last and ends once it carries no unsettled duty
  of its own (below).
- **The `Stop` notice [new; now no handler].** From an end with `manage`, `Stop` is taken as a `close`
  with no requester. It ends only when nothing it sent is open (README §6: read and ended are two facts). What `close`
  would have answered goes in an `ended {unknown?, resolvers?, more?, leftovers}` notice to the end `Stop` came on,
  transferring the resolvers (the rest by `unresolved` on that end). A `Stop` from an end without `manage` is dropped.
- **Who receives the resolvers** [decisions B3 and B5 of 28 December]. They go with exactly one last answer: a running
  `task`'s answer if there is one (a `close` or `Stop` during a `task` included: the task's caller gets them by
  default), else the `close` answer, else the `ended` notice. The others name the same `unknown` without resolvers.
  The end that receives them is the **heir**; it may ask `unresolved` for what did not fit (`more: true`).
- **A helper that never answers `close`** [new, decision A4 of 28 December]. No wait is endless. The parent sends its
  helper's `close` and, with no answer, sends the same `close` again (the same key and request, so README §1 makes it
  a repeat that can do nothing twice): at most **3 sends**, each followed by a wait of **10 s, 30 s and 60 s** (the
  defaults of `settings.timing.close_waits_ms`, a reference-implementation policy committed in the Agent's state, not a
  protocol constant, README §8a; measured by the Agent's committed time, woken by the SDK's `RetryLater`). With no answer after the
  last wait, the helper is **given up**: it is named in `leftovers` as `{what: "helper <n>", out: {no_close_answer: 3},
  ep}`, and the parent's end to it (`ep`, which still carries its open `close` and the right to its `unresolved`) is
  transferred to the heir with the last answer, so the helper's own unsettled duties stay reachable by someone;
  ends the parent made for the helper and has not passed are given back to their services. A missing answer is never
  evidence about anything the helper did: its effects are neither settled nor inherited by the giving-up. A late
  `close` answer that arrives before the last answer is taken as usual (its resolvers inherited). The same policy
  holds for a helper `close` sent during a turn (`agent__close`, a Workspace switch); there the given-up helper's end is
  kept until the last answer hands it over.
- **Ending carries no duty of its own** [decision B4 of 28 December]. The Agent ends only when every
  unknown effect it holds is settled, or handed over with its resolver to an heir. **Giving a resolver end back to its
  Tool is not a hand-over** (the Tool's ledger keeping the entry is a record, not responsibility), and the Agent never
  does it to be able to end:
  - an entry whose `resolver` the Tool refused stays the Agent's own: the Agent keeps that binding's end, asks
    `resolver` again on a stated policy (by default 60 s after the refusal, then doubling, at most 1 h apart:
    `settings.timing.resolver_first_ms` and `resolver_max_ms`; with no count limit, since the duty cannot be dropped), keeps serving `resolve` for it, and lists it in `inspect`;
  - if the heir's channel closes before it took every resolver (or is closed when the last answer would be sent), the
    rest is handed in a `handover` notice (I.4.6) **only to a party designated for it** [owner decision of 26 December]: the end that
    holds the right `handover` (I.3.1: the creation end with `handover: "creator"`, or the dedicated handover end with
    `"separate"`), while its channel is open and it is not the heir that went away. It becomes the heir. The duty
    never goes automatically to the holder of the `admin` end, which changes instructions, nor to any other end;
  - with no designated party (`handover: "none"`, or its end gone), the entries stay unsettled, the Agent keeps their
    resolver ends and does not end; it holds no Worker meanwhile, and `inspect` and `resolve` stay served through any
    end that still has those rights.
- **`leftovers: [{what, out, ep?}]`** names what was not cleaned up: an owned Sandbox whose `dispose` was not `ok`, a
  started command whose cancel was not `ok`, a helper whose `close` was refused, a helper given up (with `ep`).
- **A refused `task` [new].** A `task` refused (`bad_request`, `too_long`, `busy`, `bad_binding`, `init_failed`) by an
  Agent that has never had a turn and holds no unknown effect ends the Agent: it was made for that one task, nothing
  went out, and nothing is answered last. In any other case a refused `task` is only refused.
- **The Agent ends** after a `task`'s answer, after `close`, after `Stop`, or after a refused `task` as above, each only
  once nothing it sent is open (a given-up helper's `close` handed over counts as closed for it) and no unsettled duty
  is its own.

### I.8.3 Turn ended and effects settled are two facts

A turn's answer (`message`) means the turn ended; it does not mean every effect is settled. A call still open when a
turn is answered (after `stop`) is answered later: its result enters the transcript as `late`, and an unknown effect it
produced is named in the next answer, in `inspect`, and with the last answer's resolvers. A `task`'s answer is the
last one, so it comes only once every call is answered.

### I.8.4 Sandbox lifetimes [new]

- **Logical:** one Sandbox per Agent and Workspace. The Agent makes and attaches it through its `provider` binding when
  the `sandbox` feature takes effect (attached to the working Workspace, or standalone with no Workspace), and holds
  its management end. A Sandbox bound by the owner is used as it is and never disposed of by the Agent.
- **Physical:** the runtime is the Sandbox's business: made at its first `run` or `start`, reused by later ones,
  suspended or disposed when idle by the Sandbox's policy (`sandbox.md` §7, §8). The Agent never decides it. Both
  lifetimes are as approved (decision E2 of 28 December).
- **Workspace switch:** the Agent never rebinds a Sandbox. It disposes of the one it made once its commands have ended
  and makes a new one for the new Workspace (I.7).
- **Ending:** the Agent disposes of the Sandbox it made before it ends; a `dispose` that is not `ok` is a leftover.

### I.8.5 Lifetime and clean-up [new]

What leaves the Agent, and when; nothing in flight, pending or owed leaves:
- answered requests: on the caller's `release` (README §1);
- transcript events: once archived (or, with `archive` off, knowingly) and summarized;
- unsettled entries: only once settled and told, or handed over with their resolvers;
- approvals: when their uses or their turn are used up, or their binding changes;
- withdrawn or replaced offers and released bindings: once their end has gone back;
- helpers: when they have ended and their resolvers have been taken, or when given up and their end handed over (I.8.2);
- the plan candidate: when Interaction answers it, its work is gone, or its turn ends; approved plan steps as approvals;
- Skills: when stale and not read again, on a Workspace switch, or with `skills` off;
- files read: when stale, or beyond the newest `files_kept` (default 256).

## I.9 Limits

- **Limits** ([now] defaults; each has a ceiling): tool calls per
  turn 32, inferences per turn 40, calls in parallel 4, inbox 8, unknown effects kept 64, helpers 2, helper depth 1;
  [new] offers 16, tools 128, sources 64, Skills listed 64, Skills loaded 8, ends to the Agent 64 (these three names
  approved, E4), disabled Skill names 64, plan steps 20 (`interaction.md`'s limit) with one plan candidate at a time. At a limit, the new request is
  refused; nothing held is forgotten.
- **Time policies** [new, 28 December; numbers approved 26 December], the only waits the Agent measures: a helper's
  `close` (3 sends; waits 10 s, 30 s, 60 s) and a refused `resolver` (60 s, doubling, at most 1 h). These numbers, like
  every limit above, are reference-implementation policy defaults, not protocol constants (README §8a): they are the
  creation parameter `timing` (`{close_waits_ms: [10 000, 30 000, 60 000], resolver_first_ms: 60 000,
  resolver_max_ms: 3 600 000}`), kept in `settings` and never changed by `configure`. Both use committed time and
  `RetryLater`; neither is ever taken as evidence that an effect did or did not happen.
- **Budgets are in the Model's units** [new]: the input is filled up to the Model's `describe` `context_tokens` less
  `output_tokens` (`model.md` §4.2), estimated per text; `limits.request_chars` is used only when `describe` gives
  `null`. Character limits (`message_chars`, `result_chars`) bound only what one message or result may be.
- **The Agent manages only its own task budget** [decision C8 of 27 December]: the per-turn limits and the context
  fill. Spending across Agents is the Provider's and the Model backend's policy; the Agent keeps no per-end Model limit
  and no budget of another executor. A helper's budget is its own.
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

---

# Part II: reference implementation

Binding on SEL's `std.agent` only. Written in README §8's order, under README §8a's rules: handlers digest messages
into state; state functions decide, send and commit; one state function per activation; nothing in Worker memory.

## II.1 Contracts

**Provided:** Part I; `session-target/v1` (`session.md` §4.4); the notices of I.4.6.

**Required**, by role and operation (each from that executor's Part I only):

| Role | Executor | Operations the Agent sends |
|---|---|---|
| `model` | Model (`model.md`) | `describe`; `infer` (turns and summaries) |
| `workspace` | Workspace (`workspace.md`) | `describe`; `list`, `glob`, `search`, `read`, `stat` (project instructions, Skills); `narrow` (helpers, the Sandbox); the published offer's operations for the Model |
| `archive` | Workspace | `write {exclusive: true}` |
| `registry` | Registry (`registry.md`) | `lookup`, `list` |
| `interaction` | Interaction (`interaction.md`) | `ask` (`approve`; `plan` only for a Model's `agent__plan`, E3; `authorize`; relayed asks); the `withdraw` message |
| `auth` | Auth (`auth.md`) | `acquireCredential {resource, scope}`, `resolveAuthorization`, `derive` |
| `provider:<name>` | Provider (`provider.md`) | `prov` (`std.sandbox`, `std.agent`, `std.model`) |
| `sandbox` | Sandbox (`sandbox.md`) | `describe`; `bind` (management end, once); the published offer's operations; stop operations; `dispose` |
| `listing:<name>` | MCP (`mcp.md`) or any listing source | `describe`; the rule's `list_op` and `operation`; `narrow {tools}` |
| `offer:<id>` | any Tool (`tool.md`) | the entries' operations and `stop` operations |
| any Tool binding | `tool.md` §4.2 | `resolver`, `check_effect`, `record_resolution`, `reconcile` |
| a helper | `std.agent` (this Part I) | `configure`, `task`, `message`, `steer`, `inspect`, `stop`, `close` (repeated as I.8.2's policy), `unresolved` |

## II.2 Message inventory

**Received.**

| # | Message | Endpoint |
|---|---|---|
| R1 | `call` with each operation of I.4.1 | ends to the Agent (`rights`) |
| R2 | `call` with an unknown op, too large, from an end not in `rights`, lacking the right | ends to the Agent |
| R3 | `call` repeated: same key and request (recorded or being served), same key with another request | ends to the Agent |
| R4 | `call` that cannot be taken yet: no room in the inbox, the waiting list, the records of its end, or the state | ends to the Agent |
| R5 | malformed `call` (not a call's shape), uninterpretable bytes | any |
| R6 | `release {below}` | ends to the Agent |
| R7 | `Stop` notice, from an end with or without `manage` | ends to the Agent |
| R8 | `withdraw {key}` | a relay end (a helper withdrawing a relayed `ask`); any other end |
| R9 | `env {ep}` | the creation channel (session target), first time; any other time |
| R10 | `reply` to a call the Agent sent, by purpose (II.3, `Purpose`) | the binding end or helper end it was sent to |
| R11 | `reply` that matches no pending call (key unknown, another end, another request) | any |
| R12 | our own `call` returned unread (both ends of its channel are ours) | a returned channel |
| R13 | `ended` notice | a helper end (after the parent's `Stop`) |
| R14 | any other well-formed standard message (`member`, `leave`, `offer`, `consent`, `moved`, `prompt`, `respond`, `resolved`, `not_admitted`, a `stale` or `admin_end` not expected) | any |
| R15 | an end transferred with a request (`task`, `configure`, `offer_tool`) or in an answer | the request's or answer's channel |
| R16 | no message: an activation woken by the Agent's own `RetryLater` (a helper `close` wait or a `resolver` wait due) | – |

**Sent.** Replies to every taken call; `release` to every service (shared bookkeeping); `call`s of II.1; the
`withdraw` message (to `interaction`, for a question nobody waits for; for a relayed ask the helper withdrew); `Stop`
(to a helper's end, only as the parent's own `Stop` passes down); a helper's `close` repeated under the same key (I.8.2);
the notices of I.4.6 (`handover` included); `member` and `leave` to a
session's Registry (SEL5.4); transfers: resolvers with the last answer, narrowed ends, the admin end, ends back to the
sender of a refused request, binding ends back to their service, ends passed to helpers, a narrowed Workspace end to
the Sandbox's `bind`, a given-up helper's end with the last answer (`leftovers[].ep`), resolvers in a `handover`.

## II.3 State schema

`AgentState` extends `ServiceState` (`keyed.py:53`): `next_key`, `calls: dict[CallId, Pending]` (end, request; used for
correlation and `release`), `links`, `answers` (queued replies: every reply, the turn's `TurnResult` included, goes through `answers` so that U1 writes
its `records` entry with it; the one exception is CLOSING's last answer and `handover` notice, sent by CLOSING itself
with their `records` entries and transfers in the commit that marks the entries they carry `given`, B4; ≤ 32 per
end, as `records`),
`strays`. These keep their shared meaning.

### II.3.1 Types

```
Phase     = IDLE | PREPARE | INFER | ACT | COMPACT | CLOSING | ENDED
Role      = "model" | "workspace" | "archive" | "registry" | "interaction" | "auth" | "sandbox"
            | "provider:<name>" | "listing:<name>" | "offer:<id>"
BindingId = int                # from next_binding; never reused; shown as "<role>#<id>"
CallId    = int                # the key of a call the Agent sent (ServiceState.next_key); never reused
Right     = "converse" | "configure" | "observe" | "offer" | "settle" | "manage" | "admin" | "relay" | "handover"
Text      = {text: str, rev: int}
Ms        = int                # milliseconds of the Agent's committed time: `now` as read by a state function
                               # and committed; never read by a handler
Purpose   = DESCRIBE | LOOKUP | PROV | LIST | REG_LIST | PROJECT | SKILL_LOCATE | SKILL_INDEX | SKILL_BODY
          | INFER | SUMMARY | ARCHIVE | APPROVE | PLAN | AUTHORIZE | CREDENTIAL | INVOKE | STOP_STARTED
          | WS_NARROW | BIND | DISPOSE | HELPER | RELAY | RESOLVER | CHECK | RECORD | RECONCILE
```

### II.3.2 Fields

| Field | Type | Initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|---|
| `phase` | `Phase` | `IDLE` | the control state | `ctx.enter` in state functions only | – | `CLOSING` leads only to `ENDED` |
| `rights` | `dict[Endpoint, set[Right]]` | `{creation end: use rights, + admin if admin is true, + handover if handover is "creator"}` | ends to the Agent and their rights | IDLE (admin end, handover end), U3 (`narrow`), ACT (relay end) | removed when its channel closes | no end holds `admin` and a use right unless `admin` is true; at most one end holds `handover`, and never with `admin`; ≤ 64 |
| `admin_due` | `bool` | `admin == "separate"` | the admin end is still to be made | IDLE step 2 | – | true only before the first answer |
| `handover_due` | `bool` | `handover == "separate"` | the handover end is still to be made | IDLE step 1 | – | true only before the first answer |
| `handover_ep` | `Endpoint \| None` | the creation end if `handover == "creator"`, else `None` | the designated party (I.8.2, 26 December): the one end holding `handover` | IDLE guard 1 (the separate end once made); set `None` when its channel closes (as `rights`) | never re-set | while set, a key of `rights` holding `handover`; never an end holding `admin` |
| `records` | `dict[Endpoint, dict[str, Rec]]` | `{}` | answers sent, kept for repeats | U1 (written with the reply); `release` handler | removed below `below`, or with the channel | ≤ 32 per end |
| `settings` | `Settings` | creation parameters | features, limits, `approval`, `allow`, `once`, `admin`, `handover` (26 December), `timing` (the policy defaults of I.9), `stream`, `home`, `skills`, `working_dir`, `disabled_skills` (E1) | `configure` handler; `task` handler (H5: `once = true` and `allow`, once, before any turn) | – | each limit ≤ its ceiling; `features.model` true |
| `revision` | `int` | 0 | configuration revision | `configure` handler | – | +1 per changing `configure` |
| `instructions` | `{system: Text, user: Text}` | creation | the instruction texts | `instruct`, `configure` handlers | – | `system` only from creation and `instruct`; `system` ≤ the system limit, `user` ≤ `message_chars` |
| `bindings` | `dict[BindingId, Binding]` | from creation `bindings` | every end held for a role, current or releasing | handlers (`configure`, `task`, `offer_tool`, answers of `lookup`/`prov`, `dispose`); CLOSING C11; U8 (removal) | a binding leaves when U8 has given its end back | ≤ 64 + releasing ones |
| `active_bindings` | `dict[Role, BindingId]` | one per creation role | the current binding of each role | the same handlers | – | each value is in `bindings`, with that role, not `RELEASING`/`DISPOSE_DUE`/`DISPOSING` |
| `next_binding` | `int` | count of creation roles | – | wherever a binding is made | – | greater than every `BindingId` |
| `sources` | `dict[str, Source]` | all `DUE` (II.3.4) | what context is built from | handlers (invalidate, answers); PREPARE (asked) | a source leaves with its supplier binding | ≤ 64 |
| `offers`, `next_offer` | `dict[str, Offer]`, `int` | `{}`, 0 | accepted offers by id `o<n>` | `offer_tool`, `withdraw_tool`, `configure` handlers | leaves when its end has gone back | ≤ 16 |
| `tools` | `dict[str, ToolRec]` | `{}` | the tool table by Model-visible name | handlers (offers, listings, published offers, features) | leaves with its offer or binding | names unique; ≤ 128 |
| `skills` | `dict[str, Skill]` | `{}` | the Skill index and loaded bodies | `SKILL_*` answer handlers; invalidation | II.5.10 | ≤ 64 listed, ≤ 8 loaded |
| `skill_notes` | `list[str]` | `[]` | Skills dropped, unloaded or disabled since the last inference, to be told to the Model | Skill handlers, binding change (drop, unload), H10 (`disabled_skills`); PREPARE row 14 (cleared in the `infer` commit) | cleared when shown | ≤ 64 (beyond: one note "and others") |
| `approvals` | `list[Approval]` | `[]` | granted approvals with uses left; plan steps are approvals with `range` | approval and plan answer handler H40; ACT (use); invalidation | removed when used up, its turn ends or its binding is not active | ≤ 64 |
| `plan` | `Plan \| None` | `None` | the one plan candidate the Model proposed (E3) | INFER guard 8 (made, `CANDIDATE`); ACT guard 5 (`ASKED`, with the `ask`); H40 (answered: steps to `approvals`, removed); stop and turn end (removed, its question to `withdrawals`) | removed when answered, its work gone or its turn over | ≤ 20 steps; set ⇒ one `agent__plan` work names it |
| `credentials` | `dict[(str, str), CredRef]` | `{}` | credential references obtained, by `(resource, scope)` | H42 (kept); binding change of `auth` (all removed) | removed with the `auth` binding; beyond the max the oldest not named by unsent work | ≤ 32 |
| `inbox` | `list[Job]` | `[]` | `task`, `message`, `refresh` accepted, in order | handlers; IDLE (head taken); CLOSING (refused) | – | ≤ `limits.inbox` |
| `refresh` | `{job: Job, stopped: bool} \| None` | `None` | the `refresh` being served; `stopped`: a `stop` arrived while it is served | IDLE (made); stop handler (`stopped`); PREPARE rows 1, 9 (removed) | – | set only in `PREPARE` without `turn` |
| `turn` | `Turn \| None` | `None` | the turn being served | IDLE (made); turn answer (removed) | – | set exactly in `PREPARE INFER ACT COMPACT` |
| `inference` | `Inference \| None` | `None` | the one inference in flight | PREPARE (made); handlers (`answer`, `obsolete`); INFER (removed) | – | set exactly in `INFER` |
| `compaction` | `Compaction \| None` | `None` | the summary being made | PREPARE (made); handlers; COMPACT (removed) | – | set exactly in `COMPACT` |
| `work`, `next_work` | `dict[str, Work]`, `int` | `{}`, 0 | the Model's calls not yet in the transcript | INFER (made); ACT; result handlers (removed) | removed when its result is an event | ≤ 2 × `turn_tool_calls` |
| `pending` | `dict[CallId, PendingCall]` | `{}` | what each call sent is for, and for which binding and generation | the state function that sends (same commit); the answer's handler (removed) | – | keys equal `calls` keys |
| `started`, `next_started` | `list[Started]`, `int` | `[]`, 0 | things calls started that may need stopping, by `id` | invoke handler; stop and close handlers (`due`); U6 (`sent`); stop answer handler H44 (removed, matched by `PendingCall.started`) | removed when its stop answer is in | ≤ 32 |
| `helpers`, `next_helper` | `dict[str, Child]`, `int` | `{}`, 0 | helper Agents | ACT; helper answer handlers (set the `*_due` flags); U9 (clears them; removes a `release_due` helper); W1 (`close`, `GIVEN_UP`); CLOSING | removed by U9 when `release_due`; a `GIVEN_UP` one by the last answer (its end handed over) | ≤ `limits.helpers` live, `GIVEN_UP` ones counted |
| `relayed` | `dict[str, Relay]` | `{}` | helpers' asks passed to `interaction` | `ask` handler; U4; answers; `withdraw` handler (H24) | removed when answered to the helper, or withdrawn by it | ≤ `parallel_calls` per helper |
| `withdrawals` | `list[CallId]` | `[]` | questions to withdraw | handlers (stop, work gone, relay withdrawn); U4 | removed when sent | each names a pending `APPROVE`/`PLAN`/`AUTHORIZE`/`RELAY` call, or (CLOSING C6) a Model's own `ask` through `interaction` |
| `notices` | `list[Notice]` | `[]` | notices to send (`stale`, `admin_end`, `handover_end`; `handover` and `ended` are sent by CLOSING itself, II.5.7, never queued here) | handlers; IDLE; U2 | removed when sent | ≤ 16 |
| `returns` | `list[{end, via}]` | `[]` | ends to give back: to the sender of a refused request, or over the channel an end came on in an answer not kept (II.4, rule for ends) | handlers | removed by U1 (in the commit of the refusal, if any) | each `end` owned; ≤ 64 |
| `narrows` | `list[{job, rights}]` | `[]` | accepted `narrow` requests; `rights` decided by H18 (a subset of the asking end's) | `narrow` handler; U3 | removed when answered, or when the asking end's channel closes | ≤ 8 |
| `working_dir` | `str` | `settings.working_dir` | the working directory in the current Workspace | `configure`; Workspace switch (reset) | – | grants nothing |
| `files_read` | `dict[str, FileSeen]` | `{}` | files the Model read, by path | invoke handler; invalidation | stale ones, or beyond `files_kept` | ≤ `files_kept` |
| `events`, `next_seq`, `summary`, `summary_through`, `archived_through`, `archive_head` | as [now] `state.py:202–207`, each event with `archive: Archive` | empty | the transcript window | turn steps, handlers, COMPACT; U7 (`SENT`); H39 (`ACKED`, `FAILED`, `NEW` again) | events leave when summarized | `summary_through ≤ archived_through` with `archive` on; events within half of `bounds.state` (II.7) |
| `last_input` | `InputReport \| None` | `None` | what the latest inference received | PREPARE (with the `infer` send) | replaced by the next | one section per part of I.1.3 |
| `unsettled`, `settled` | `list[Unsettled]`, `list[str]` | `[]` | unknown effects; the last 64 settled ids | invoke, helper, Model and archive handlers; `resolve` handler; effect answers (all set `next`, `end_due`); binding change and CLOSING C8 (`end_due`); H49 (`end_refused`); W2 (`end_next`, then `end_due`); U5 (clears what it sent) | II.5.10 | `len(unsettled) + reserved ≤ 64`: `reserved` (pure) counts pending calls that may answer `uncertain` with an effect (an `invoke` whose operation may have an effect or start something, a turn `infer` to a Model not of class `read`, an archive `write`) plus `started` entries (their stop may answer `uncertain`; an `invoke` answer that starts something moves its reservation to the `Started`, and an `uncertain` one starts nothing). `room = 64 − len(unsettled) − reserved`; such a call is sent only with `room > 0`, so H37, H39, H43 and H44 always have a place for an `uncertain`. **Inheriting from a helper** (H46, H47, C5) takes at most `room` entries with their resolvers; the rest stays with the helper, as README §5's `more` allows: `unresolved_due` is set and the helper is not released until all are taken, so the bound holds without dropping any entry |
| `heir`, `askers` | `Endpoint \| None`, `list[Job]` | `None`, `[]` | who holds the right to the rest; `unresolved` waiting | the last answer's commit; C13's commit (the designated party `handover_ep`, with the `handover` notice sent in it); `unresolved` handler; U1 (answered); `heir` cleared when its channel closes | – | ≤ 8 askers |
| `last_sent` | `bool` | `False` | the last answer was sent (CLOSING sends it in the commit that sets this) | the last answer's commit (CLOSING) | – | true only in `CLOSING` (C13, C14) and `ENDED` |
| `closer` | `Closer \| None` | `None` | what ends the Agent, answered last | `close` (`job`), `Stop` (`stop`) and refused-`task` (H6) handlers; turn answer (`task`, II.5.8) | – | set ⇒ phase `CLOSING` or about to enter it; each field set at most once |
| `leftovers` | `list[{what, out, helper?}]` | `[]` | what could not be cleaned up; `helper` names a given-up helper whose end goes as `ep` | stop, dispose, helper `close` answers; W1 (given up); H46 (a late `close` answer removes the given-up entry) | sent with the last answer | ≤ 32 (beyond: counted in one entry; a given-up helper is never counted, since its end must go) |
| `joined`, `init_failed` | `bool`, `str \| None` | `False`, `None` | `member` sent; the Model cannot be had | U2; `lookup`/`prov` handler for `model` | – | – |

### II.3.3 Records

```
Rec        = {req: dict, out: dict}
Settings   = {features: dict[str, bool], limits: dict[str, int], approval: [str], allow: [str] | None,
              once: bool, admin: "none" | "owner" | "separate",
              handover: "none" | "creator" | "separate",          # who takes the duty when the heir is gone (I.8.2)
              timing: {close_waits_ms: [Ms], resolver_first_ms: Ms, resolver_max_ms: Ms},
                                                   # I.9 defaults [10 000, 30 000, 60 000], 60 000, 3 600 000;
                                                   # creation only, never changed by configure
              stream: str, home: str, skills: [str],
              working_dir: str, disabled_skills: [str]}     # ≤ 64 names; [] initially (E1)
Binding    = {role: Role, end: Endpoint | None, status: WANTED | ASKED | ACTIVE | RELEASING | DISPOSE_DUE | DISPOSING | FAILED,
             # RELEASING: give the end back once invariant 6 holds; DISPOSE_DUE: dispose first (owned, not yet
             # disposed); both set by whoever releases the binding, never chosen by U8, and in the same mutation
             # the binding leaves `active_bindings` (if it is there) and every tool of it is hidden
              owned: bool,                         # the Agent made the resource (a Sandbox): disposed of before giving back
              delegation: "none" | "same" | {narrow: {op, fields}},
              rule: ListingRule | None, offer: str | None,
              name: str | None,                    # looked up by this name (session target), or made by `prov`
              sandbox: SandboxUse | None, why: str | None}
SandboxUse = {ws: BindingId | None,                # the Workspace binding it is attached to; None: standalone.
                                                   # Set by H30 when the `sandbox` binding is made
                                                   # (`active_bindings.get("workspace")`), never changed: a Workspace
                                                   # switch disposes this Sandbox and its successor's H30 sets its own
              attach: NONE | NARROWING | NARROWED | BINDING | BOUND | FAILED,
              ws_end: Endpoint | None}             # the narrowed Workspace end: set by H45 (NARROWED), cleared by
                                                   # the `bind` send that transfers it (BINDING)
Source     = {supplier: BindingId | None, gen: int, asked: int | None, held: int | None,
              version: str | None, failed: str | None, required: bool, cursor: str | None}
             # gen: raised by every invalidation. asked/held: the gen a request was sent for / an answer was kept for.
             # stale ⇔ held != gen; due ⇔ stale and asked != gen
Offer      = {via: Endpoint, source: str, revision: int, binding: BindingId, tools: [str],
              follows: Role | None, stale: BindingId | None}
ToolRec    = {entry: ToolEntry, binding: BindingId | None,        # None: the Agent's own tool
              source: str, rev: int, hidden: str | None}          # rev: +1 on every change of entry or binding
Skill      = {location: str, description: str, version: str | None, binding: BindingId, gen: int,
              state: LISTED | LOADING | LOADED | STALE, body: str | None, body_version: str | None}
Turn       = {job: Job, seq: int, calls: int, inferences: int, stopped: bool, end: str | None,
              status: completed | stopped | limit | failed, steer: [str], compact_failed: bool}
Inference  = {id: int, turn: int, shown: dict[str, (BindingId | None, int)],   # tool -> (binding, ToolRec.rev)
              instr: (int, int), steer_shown: int, obsolete: bool, answer: dict | None}
Compaction = {id: int, through: int, asked: bool, answer: dict | None}
Work       = {cid: str, turn: int, tool: str, binding: BindingId | None, tool_rev: int, req: dict,
              digest: str, input_digest: str, scope: object | None,
              status: CHECKED | ASKING | APPROVED | CREDENTIAL | CONSENT | CONSENTING | AUTHORIZED | SENT | OWN,
              approval: Approval | None, consents: int, auth_pending: object | None, helper: str | None}
             # CHECKED: checks passed; APPROVED: its approval held; CREDENTIAL: acquireCredential or
             # resolveAuthorization out; CONSENT: an authorize ask due; CONSENTING: it is out; AUTHORIZED:
             # resolveAuthorization {auth_pending} due. A credential reference returns it to CHECKED/APPROVED.
             # OWN: an Agent's own tool (skill__load, agent__*), moved on by its own calls
PendingCall = {purpose: Purpose, binding: BindingId | None, gen: int,
               work: str | None, helper: str | None, effect: str | None, source: str | None,
               started: int | None}                # STOP_STARTED: the `Started.id`
             # gen: the generation it is for: the source's gen, the inference id, the compaction id; 0 otherwise
Approval   = {binding: str, operation: str, revision: str, input_digest: str | None, range: Range | None,
              scope: object | None, expires: {uses: int, until?: str}, used: int}
Range      = {field: {is: v} | {one_of: [v]} | {under: path} | {any: reason}}
Unsettled  = {call_id: str | None, binding: BindingId, what: {tool, op, request (cut)}, digest: str,
              input_digest: str, scope: object | None, end: Endpoint | None,   # end: a resolver
              asked_end: bool, told: bool, given: bool, fenced: bool,
              resolving: Job | None, decision: dict | None, reconciled: bool,
              next: RECONCILE | CHECK | RECORD | None,   # the evidence step due and not yet sent (U5 sends, clears)
              candidate: str | None,                     # a later call's call_id to check as superseding
              end_due: bool,                             # a resolver end is due (U5 asks once per binding)
              end_refused: bool,                         # the Tool refused `resolver`: still the Agent's own (B4)
              end_wait: Ms, end_next: Ms | None}         # W2's policy: timing.resolver_first_ms first (default 60 000),
                                                         # doubled per refusal, ≤ timing.resolver_max_ms (3 600 000);
                                                         # end_next set by W2 (the handler reads no time)
             # next is set by the handler of the step before: H43/H37/H39 (RECONCILE where offered), H16
             # (CHECK for resolving), H43 (CHECK with candidate, if next is None; else kept for later), H49
             # (RECORD after allowed; CHECK for a waiting candidate; None otherwise)
Child      = {end: Endpoint | None, status: MAKING | READY | WORKING | CLOSING | ENDED | GIVEN_UP, once: bool,
              task: str | None,                    # the work cid waiting on it
              progress: dict | None, result: dict | None,
              give_back: [Endpoint],               # ends made for it, not yet passed or returned
              close_due: bool, stop_due: bool, unresolved_due: bool,
              close: {call: CallId, sent: int, next: Ms} | None,   # A4: the `close` sent (1 to len(close_waits_ms)) and when
                                                   # W1 looks again; set by U9 with the first send, cleared by H46
              release_due: bool}                   # ENDED, nothing pending to it, resolvers taken: U9 returns
                                                   # give_back, closes its end, removes the entry.
                                                   # GIVEN_UP (W1): its end and its pending entries are kept until the
                                                   # last answer transfers the end as `leftovers[].ep`
Started    = {id: int, binding: BindingId, req: dict, turn: int, due: bool, sent: bool}
Relay      = {helper: str, job: Job, call: CallId | None}
Closer     = {job: Job | None, task: {job: Job, result: TurnResult} | None, stop: Endpoint | None}
             # job: the `close`; task: the `task` whose turn ended, with its result; stop: a Stop's end. All None: a refused
             # one-shot `task` (H6), nothing to answer last
Notice     = {to: Endpoint, msg: dict}
Plan       = {work: str, turn: int, status: CANDIDATE | ASKED, call: CallId | None,
              steps: [{tool: str, reason: str, binding: str, operation: str, revision: str, scope: object | None,
                       range: Range, tool_rev: int}],   # 1 to 16; range over the request to be sent (I.6.2)
              uses: int}
FileSeen   = {binding: BindingId, version: str | None, stale: bool}
CredRef    = {ref: str, principal: str, binding: BindingId}   # binding: the `auth` binding it came from
Archive    = NEW | SENT | ACKED | FAILED | None                # None with `archive` off
InputReport = {inference: int, digest: str, sections: [{part, items, size, cut}], archived: str | None}
```

### II.3.4 Sources

| Source | Supplier | Invalidated (`gen + 1`) when | Required |
|---|---|---|---|
| `describe:<binding>` | that binding (`describe`) | the binding is made; `refresh` | yes for `model` |
| `instr.project` | `workspace` | working dir or Workspace changes; a Model call with `files: "changes"` ran; a read shows another version | no |
| `skills.index` | `workspace` | `refresh`; a Workspace switch; a call with `files: "changes"` touching a Skill location (or naming no path) | no |
| `skill:<name>` | `workspace` | the index entry changed; the conditions of `skills.index`; a read shows another version | no |
| `listing:<name>` | that binding | `refresh`; a `tool_changed` or `unknown_tool` answer from the source; the binding changes | no |
| `registry.list` | `registry` | `refresh`; the binding changes | no |

A new supplier binding makes its sources anew with `gen` one higher than before, so no answer for the old binding can
match. PREPARE asks only for sources that are due and needed by this turn.

### II.3.5 Invariants (checked by `check` at every commit, as now `agent.py:57`)

1. `turn` is set exactly in `PREPARE INFER ACT COMPACT`; `inference` exactly in `INFER`; `compaction` exactly in `COMPACT`.
2. `CLOSING` and `ENDED` are never left except `CLOSING → ENDED`.
3. At most one `INFER` and one `SUMMARY` call are pending.
4. `pending` and `calls` have the same keys. A work is `SENT` exactly when an `INVOKE` call names it.
5. Every `pending[k].binding` is in `bindings`; a binding is `RELEASING`, `DISPOSE_DUE` or `DISPOSING` only if it is
   not active.
6. A binding's end is given back only with no pending call on it, no visible tool of it, and every unsettled entry on it
   holding a resolver end (B4: a refused `resolver` keeps the end; a resolver end is never given back to its Tool to
   make room).
7. Every tool name maps to one `ToolRec`; every visible `ToolRec.binding` is active.
8. A `SENT` work's `binding` and `tool_rev` equal those its inference showed.
9. `SENT` work has an `approval` matching it whenever its tool needs approval.
10. A stopped turn has only `SENT` or `OWN` work.
11. No tool of a stale offer is visible; no approval names a binding that is not active.
12. Every Model-input field of a `SENT` request is outside `op`, `fixed`, the credential field and `input_field`.
13. For every source, `held ≤ gen` and `asked ≤ gen`.
14. A `LOADED` Skill has `body` and was read for its current `gen`.
15. An unknown effect leaves `unsettled` only as settled or given (now `agent.py:71`).
16. `summary_through ≤ archived_through` when `archive` is on (now `agent.py:69`).
17. `records` holds only answers that were sent.
18. `last_sent` ⇒ `closer`'s answers are sent (none left in `answers`); `helpers` is empty; every binding left holds an unsettled
    entry that is the Agent's own (not `given`, no resolver end held); every pending call is an effect step
    (`RESOLVER`, `CHECK`, `RECORD`, `RECONCILE`) on such a binding.
19. A helper with `end` None is `MAKING` with its `prov` pending, or `ENDED`.
20. A `GIVEN_UP` helper has `close.sent == len(settings.timing.close_waits_ms)`, no `*_due` flag, an empty `give_back`, and a `leftovers` entry naming it.
21. `plan` set ⇒ exactly one work of the current turn is its `agent__plan`, `OWN`; `plan.status == ASKED` ⇔ its `PLAN`
    call is pending.
22. An entry with `end_refused` has `end_due` and `asked_end` false; `end_next` is set only by W2.
23. An entry is `given` only in the commit that transfers its resolver end (the last answer, a `handover`, or U1's
    `unresolved` answer), and a `given` entry holds no resolver end (B4).

### II.3.6 Feature conditions (plain Python)

A feature is enabled by a setting, an endpoint and a state condition, written as plain pure functions; every guard that
needs a feature calls one. No registry of features:

```python
def active(s, role):                 # the role's current binding, if its end is held
    b = s.bindings.get(s.active_bindings.get(role))
    return b if b is not None and b.status is ACTIVE else None

def skills_on(s):    return s.settings.features["skills"] and active(s, "workspace") and bool(s.settings.skills)
def project_on(s):   return s.settings.features["instructions"] and active(s, "workspace")
def sandbox_on(s):   return s.settings.features["sandbox"] and (active(s, "sandbox") or sandbox_provider(s))
def helpers_on(s):   return s.settings.features["helpers"] and agent_provider(s) and s.settings.limits["depth"] > 0
def relay_on(s):     return helpers_on(s) and s.settings.features["relay"] and active(s, "interaction")
def archive_on(s):   return s.settings.features["archive"] and active(s, "archive")
def compact_on(s):   return s.settings.features["compaction"] and not s.turn.compact_failed
```

## II.4 Handlers

**Shared steps for every `call`** (`keyed.py:146`, extended), in this order: not a call's shape → stray; our own call
returned unread (R12) → its pending entry is taken as answered `refused(returned)`; too large → `too_large`; op not in
`OPS` → `unknown_op`; end not in `rights` → `unbound`; right missing → `not_permitted`; same key with a record → the
recorded answer if the request is equal, else `conflict`; same key being served → defer until it is answered; no room
in `answers` or `records` of the end → defer until an answer is sent or a `release` arrives; then the operation's row.
"Queue" means appending to `answers`; U1 sends it.

Abbreviations: *any* = every control state; *live* = not `CLOSING`/`ENDED`; refusals in a live-only row are `closed`
in `CLOSING` and `ENDED`.

**Handlers never call `ctx.enter`.** The last column names what acts on the record: a U step, or a guard of the
current control state's function (which moves on by its own guards, so no precondition is broken).

**Ends in answers.** An end carried by an answer is kept only as its row says. An end in an answer that is consumed
without being kept (uncorrelated, not current, its work, entry or binding gone: H28, H29, H30, H37, H40, H46, H48, H49)
goes to `returns` with `via` the channel it came on, except a Workspace end returned by a refused Sandbox `bind`, which
goes back over itself (H45); U1 gives it back. An end in a relayed answer goes on to the helper
with it (H48).

| # | Contract | Message | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Acted on by |
|---|---|---|---|---|---|---|---|---|---|
| H1 | README §1 | malformed call, bytes | any | – | any | shape | `strays += 1` | consume | – |
| H2 | README §1 | call: unknown op, too large, unbound, not permitted, conflict | rights end | – | any | shared steps | refusal queued | consume | U1 |
| H3 | README §1 | call repeated, recorded | rights end | as first | any | same request | recorded answer queued | consume | U1 |
| H4 | README §1 | call repeated, being served; no room (the end's records, queued answers and requests being served reach 32; an earlier unread key of the same caller counts first: a caller releases none while one below it is open) | rights end | as first | any | – | none | defer: until answered; until room | – |
| H5 | I.4.1 `task` | `{text?, input?, bindings?, allow?}` | rights end | `converse` | live | form; size; ends of `bindings` owned; no turn and empty inbox | `settings.once = true`, `settings.allow`; bindings made (II.5.10); job to `inbox` | consume | IDLE guard 6 |
| H6 | I.4.1 `task` refused | as H5 | rights end | `converse` | any | `bad_request`, `too_long`, `closed`, `busy`, `bad_binding` | refusal queued; carried ends to `returns`; in a live state, when the Agent has never had a turn (`next_seq == 0`), has no unsettled entry, an empty inbox and no `closer`: `closer = {}` (the refused one-shot `task` ends the Agent, I.8.2; nothing went out, nothing to answer last, no resolver needs an heir); otherwise only the refusal | consume | U1; IDLE guard 2 |
| H7 | I.4.1 `message` | `{text?, input?}` | rights end | `converse` | live | form; size; inbox room and state under half full, else `busy` | job to `inbox` | consume | IDLE guard 6 |
| H8 | I.4.1 `steer` | `{text?, input?, apply?}` | rights end | `converse` | live | a turn not yet answered, else `no_turn`; size | `turn.steer` += text; with `now` in `INFER`: `inference.obsolete`; `ok {applied}` queued | consume | U1; INFER guards 2, 6 |
| H9 | I.4.1 `stop` | `{}` | rights end | `converse` | any | – | II.5.12 stop rules; `ok {stopped}` queued | consume | U1; the current state's stop guard |
| H10 | I.4.1 `configure` | `configure {…}` | rights end | `configure` | live | form; features known; limits ≤ ceilings; ends owned; `model` kept; `disabled_skills` ≤ 64 names | settings, instructions, features applied; `disabled_skills` replaced: each newly disabled `LOADED` Skill's body dropped (`LISTED`), its name to `skill_notes` (shown from the next inference, II.5.13); bindings changed (II.5.10); `ok {revision, changed, releasing}` queued; on refusal carried ends to `returns` | consume | U1; the current state's guards |
| H11 | I.4.1 `instruct` | `{system, apply?}` | rights end | `admin` | live | size | `instructions.system` new `rev`; with `now` in `INFER`: `inference.obsolete`; `ok` queued | consume | U1; INFER guard 2 |
| H12 | I.4.1 `inspect` | `{parts?, limit?, cursor?}` | rights end | `observe` | any | cursor | answer computed from state (pure) queued; `input` from `last_input` and, while pending, the `INFER` call's request | consume | U1 |
| H13 | I.4.3 `offer_tool` | `{offer}` | rights end | `offer` | live | in order: `feature_off`, `not_transferred`, `bad_contract`, `stale_revision`, `reserved_name` (a name `agent__*` or `skill__load`, E4), `name_taken`, `too_many_tools` | offer, binding `offer:<id>` and `ToolRec`s made; `ok` queued; on refusal the end to `returns` | consume | U1 |
| H14 | I.4.1 `withdraw_tool` | `{source, names?}` | rights end | `offer` | live | offer of this end and source | tools `hidden = "withdrawn"`; with no tool left, the binding removed from `active_bindings` and `RELEASING` (same mutation); `ok` queued | consume | U1; U8 |
| H15 | I.4.1 `refresh` | `{}` | rights end | `converse` | live | inbox room | job to `inbox` | consume; no room: defer until IDLE takes an inbox head | IDLE guard 3 |
| H16 | I.4.1 `resolve` | `{call_id, disposition, …}` | rights end | `settle` | live; `CLOSING` for an entry still the Agent's own (B4) | form; entry exists, not decided, not `given` (else `unknown_effect`) | `resolving = job`; `next = CHECK` | consume; defer while the entry has `resolving` set or a step of it pending, until that answer is in | U5 |
| H17 | I.4.1 `unresolved` | `{}` | heir end | – | any | end is `heir`, else `not_yours` | job to `askers` | consume; at 8 askers defer until one is answered | U1 (answered from what is left), CLOSING C13 |
| H18 | I.4.1 `narrow` | `{rights}` | rights end | `manage` | live | subset of the asking end's rights and without `handover`, else `wider` | `{job, rights}` to `narrows` (the rights are decided here) | consume; at 8 `narrows` defer until one is answered; at 64 `rights` defer until an end to the Agent leaves | U3 |
| H19 | I.4.1 `close` | `{}` | rights end | `manage` | any | `closer.job` unset, else `closing` | with `last_sent`: `refused(closed)` queued, `closer` unchanged (a repeat of the answered `close` gets its record, H3); otherwise `closer.job = job` (a `closer` made if none); stop rules; every `started` due; every helper `close_due` | consume | the current state's `closer` guard |
| H20 | I.3.3 `ask` | Interaction's `ask` | relay end | `relay` | live | helper exists | `relayed` entry; with no `interaction`: `refused(unavailable)` queued | consume; at `parallel_calls` entries for that helper defer until one of them is answered or withdrawn | U4 |
| H21 | README §1 | `release {below}` | rights end | – | any | – | `records[end]` below dropped | consume | – |
| H22 | I.8.2 | `Stop` | rights end with `manage` | `manage` | any | – | with `last_sent`: nothing (a notice is never answered), `closer` unchanged; otherwise `closer.stop = end` if unset (a `closer` made if none); as H19 | consume | the current state's `closer` guard |
| H23 | I.8.2 | `Stop` | other end | – | any | – | `strays += 1` | consume | – |
| H24 | I.3.3 | `withdraw {key}` | relay end | `relay` | any | a `relayed` entry with that job, else `strays += 1` | its call sent: the call to `withdrawals`; not yet sent: the entry removed. No reply to a withdrawal | consume | U4 |
| H25 | README §1 | `withdraw`, R14 messages | other ends | – | any | – | `strays += 1` | consume | – |
| H26 | I.4.7 | `env {ep}` | creation channel, first | – | any | end owned | `registry` binding made; named roles `WANTED` | consume | PREPARE row 3 (at the next turn) |
| H27 | I.4.7 | `env` | otherwise | – | any | – | `strays += 1` | consume | – |
| H28 | README §1 | reply, uncorrelated (R11) | any | – | any | key, end, request | `strays += 1`; ends to `returns` | consume | U1 |
| H29 | model/ws/… `describe` | reply | binding end | – | any | `pending.gen == source.gen`, binding active | `model` limits; the published offer or listing rule registered as source `binding:<role>`; source `held`; refused: `failed` | consume; not current: drop | PREPARE |
| H30 | registry `lookup`, provider `prov` | reply | registry, provider | – | any | binding still `ASKED` | end owned → binding `ACTIVE`, sources made (for `sandbox`: `sandbox = {ws: active_bindings.get("workspace"), attach: NONE, ws_end: None}`); in `CLOSING`: instead, in one mutation, removed from `active_bindings`, no tool registered, `RELEASING` (`DISPOSE_DUE` if `owned`); refused → `FAILED` (`model`: `init_failed`); binding gone → end to `returns` | consume | PREPARE; in `CLOSING` U8 |
| H31 | listing `list_op` | reply | listing end | – | any | gen current | items validated as entries (pure; an item whose visible name is reserved, E4, excluded as `reserved_name`); `cursor = next`; when the last page is in: `held = gen` | consume; stale: drop (an older listing never overwrites a newer) | PREPARE |
| H32 | registry `list` | reply | registry | – | any | gen current | services and candidate entries; `cursor = next`; when the last page is in: `held` | as H31 | PREPARE |
| H33 | Workspace `read` (project) | reply | workspace | – | any | gen current | project text and version kept; `held` | as H31 | PREPARE |
| H34 | Workspace `list`/`glob`/`search` (Skill locate) | reply | workspace | – | any | gen current | names found; each new or changed name `skill:<n>` due; names gone removed and added to `skill_notes`; `held` | as H31 | PREPARE |
| H35 | Workspace `read` (Skill front matter) | reply | workspace | – | any | gen current | `Skill{LISTED, description, version}` or excluded (invalid front matter, in `inspect`) | as H31 | PREPARE |
| H36 | Workspace `read` (Skill body) | reply | workspace | – | any | gen current, work exists | `body`, `body_version`, `LOADED` (the oldest loaded one unloaded beyond 8, added to `skill_notes`); the `skill__load` result recorded; a different version also refreshes `description` | consume; stale: drop, work stays `OWN` (read again) | ACT |
| H37 | Model `infer` (turn) | reply | model | – | any | `pending.gen == inference.id` | `inference.answer = out` | consume; else drop (an `uncertain` from a Model not of class `read` becomes an unsettled entry, `next = RECONCILE` where offered) | INFER |
| H38 | Model `infer` (summary) | reply | model | – | any | `pending.gen == compaction.id` | `compaction.answer = out` | consume; else drop | COMPACT |
| H39 | archive `write` | reply | archive | – | any | event exists | `ok` or `refused(exists)` → `ACKED`; other `refused` → `FAILED`; `uncertain` → unsettled entry, event `NEW` again (an exclusive write of the same bytes to the same digest-named path: a late first landing is harmless, II.5.10) | consume | U7; COMPACT |
| H40 | Interaction `ask` (approve) | reply | interaction | – | any | work exists, `ASKING`, same call | `choice == "approve"` and fields equal to those asked → `Approval`, `APPROVED`; otherwise `refused(not_approved)` as the call's result | consume; work gone: drop | ACT |
| H40a | Interaction `ask` (plan, E3) | reply | interaction | – | any | `plan.call` is this call, its work exists | `ok` with `choice == "approve"` → one `Approval {binding, operation, revision, scope, range, input_digest: None, expires: {uses: plan.uses, until: "turn:<seq>"}, used: 0}` per step, exactly as asked; the work's result `{approved: true, steps: n}`; otherwise (`deny`, another choice, `refused`, `uncertain`) result `{approved: false, steps: n}`; `plan = None` | consume; plan or work gone: drop | ACT |
| H41 | Interaction `ask` (authorize) | reply | interaction | – | any | work `CONSENTING`, same call | `done` → `AUTHORIZED`; otherwise `not_authorized` result | consume; else drop | ACT guard 3 |
| H42 | Auth `acquireCredential`, `resolveAuthorization` | reply | auth | – | any | a work `CREDENTIAL` for `(resource, scope)`, same call | `ok {ref}` → `credentials[(resource, scope)] = {ref, principal, binding}` (exactly the asked pair), work back to `APPROVED` if it has an approval, else `CHECKED`; `ok {authorize, pending}` → `auth_pending`, `CONSENT`; refused → `no_credential` result | consume; work gone: a reference is still kept | ACT |
| H43 | any Tool operation (`invoke`) | reply | the work's binding (any status) | – | any | work exists | result event (`late` if its turn is over or its binding is not active); `uncertain` → `Unsettled` on the work's binding (`next = RECONCILE` where the binding's `describe` offers it; `end_due` if the binding is not active); a `stop` field → `Started {id: next_started}`; `files: "changes"` → files read stale, project and Skill sources invalidated; a source `tool_changed` → listing invalidated; an `ok` meeting every condition of I.6.3's `superseded` for a fenced entry → that entry's `candidate = call_id`, and `next = CHECK` if `next` is None and no step of it is pending | consume | ACT; U5; U6 |
| H44 | stop operation | reply | the started binding | – | any | `PendingCall.started` names an entry | `ok` → entry gone; `refused` → leftover, entry gone; `uncertain` → unsettled and leftover, entry gone | consume | – |
| H45 | Workspace `narrow`, Sandbox `bind`, `dispose` | reply | workspace, sandbox | – | any | binding exists | `narrow` `ok` → `ws_end`, `NARROWED`; `bind` `ok` → `BOUND`; refused (either) → `attach FAILED`; the Workspace end a refused `bind` returns (`sandbox.md` Part I §4.2, B6, over the Agent's management end) goes to `returns` with `via` = that end itself (`transfer(end, via=end)`: back to the Workspace, never to the Sandbox); `dispose` answered → `RELEASING` (U8 gives it back), not `ok` → also leftover | consume; binding gone: ends to `returns` (a returned Workspace end with `via` = itself) | PREPARE row 7; U8 |
| H46 | helper operations | reply | provider, workspace, auth, helper end | – | any | helper exists | `prov` → `end` (in `CLOSING`, or with `close_due` set: `close_due` stays, U9 closes it); refused `prov` → `ENDED`; `narrow`/`derive` → `give_back`; `task`/`message` → `result`, work result, inherit unknown and resolvers; `inspect` → `progress`; `close` (also for a `GIVEN_UP` helper, before the last answer) → `close = None`, `ENDED`, inherit, its given-up leftover removed; refused `close` → `close = None`, leftover, `ENDED`; a second reply to a repeated `close` → uncorrelated (H28); `more` → `unresolved_due`; `unresolved` answer → inherit, `unresolved_due` again if `more`. A helper `ENDED` with nothing pending to it and `unresolved_due` false → `release_due` | consume | ACT; U9 |
| H47 | I.4.1 `ended` from a helper | notice | helper end | – | any | helper exists | `ENDED`; inherit; `more` → `unresolved_due`; else, with nothing pending to it, `release_due` | consume | U9 |
| H48 | relayed `ask` | reply | interaction | – | any | `relayed` entry | the answer queued to the helper unchanged, with its ends | consume; entry gone: drop | U1 |
| H49 | `resolver`, `check_effect`, `record_resolution`, `reconcile` | reply | Tool binding | – | any | entry exists | `resolver` → `end` kept for each entry it covers, `end_refused = false`; refused → for those entries `end_refused = true`, `asked_end = false`, `end_wait` doubled (`timing.resolver_first_ms` first, ≤ `timing.resolver_max_ms`), `end_next = None`: they stay the Agent's own and W2 asks again (B4); `reconcile` definite → settled, else `reconciled`; `check_effect` → `fenced`; `allowed` → decision kept, `next = RECORD`; not allowed → the `resolve` answered with the refusal, or a checked `candidate` cleared; `record_resolution` `ok` → settled, `resolve` answered. With no step left: `next = CHECK` if `candidate` is set, else None | consume | U5; U1 |

Every answer, current or not, removes its `pending` entry. No answer or notice is ever answered with an error.

## II.5 State functions

Every state function starts with the same upkeep block U, written out in it (not hidden in a helper that sends): each
step selects, with a pure function, what the state already records as due, sends it, and changes only the records of
that sending. Then W (II.5.1a) applies the two time policies, and the function's own guards decide. "Rest" below
always means: rest, with W's `RetryLater` when a deadline is set.

### II.5.1 Upkeep U

| Step | Selects (pure) | Sends | Commit |
|---|---|---|---|
| U1 | queued `answers`; `returns`; `askers` | each reply, and its `records` entry; each returned end `transfer(end, via)` in the same commit as its refusal; each asker's `ok {unknown, resolvers, more}` from what is left, its resolver ends transferred, those entries `given` | paced (`keyed.py:203`) |
| U2 | `notices`; `member` not yet sent to a session Registry | each notice (transferring an `admin_end` end) | with U1 |
| U3 | `narrows` | per entry: a new end to the Agent, its `rights` entry with exactly the recorded rights, `ok {end}` with the end transferred | one per entry |
| U4 | `withdrawals`; `relayed` without a call | `withdraw {key}` to `interaction`; relayed `ask` calls with their `pending` | with U1 |
| U5 | unsettled entries with `next` set and no step of theirs pending; entries with `end_due` and not `asked_end` | `reconcile`, `check_effect` (for `resolving`, or with `candidate`) or `record_resolution` as `next` names, then `next = None`; one `resolver` per binding for its `end_due` entries, `asked_end = true` | with U1 |
| U6 | `started` with `due` and not `sent` | the stop operation with `PendingCall.started = id`, `sent = true` | with U1 |
| U7 | events `NEW`, with `archive` on, while `room > 0` (II.3.2; each write takes one) | `write {path, text, exclusive: true}` per event (path from the event's sequence and digest), event `SENT` | paced |
| U8 | bindings `RELEASING` or `DISPOSE_DUE` meeting invariant 6 (and, for `DISPOSE_DUE`, no `started` on it) | `DISPOSE_DUE`: `dispose`, `DISPOSING`; `RELEASING`: `transfer(end, via=end)` and the binding removed; returned channels closed (`keyed.py:268`) | with U1 |
| U9 | helpers with `close_due`, `stop_due` or `unresolved_due` and an `end`; helpers `release_due` | `close`, `stop`, `unresolved` to the helper, each flag cleared as sent; with the `close`, `close = {call, sent: 1, next: now + timing.close_waits_ms[0]}` (the policy's first wait, default 10 000); `release_due`: ends in `give_back` returned, the helper's end closed, entry removed | with U1 |
| U10 | keys to release | `release {below}` (`keyed.py:218`) | with U1 |

U never decides anything new: each send, its kind and its target were decided by a handler or an earlier state
function and recorded in a field named above (`next`, `end_due`, `RELEASING`/`DISPOSE_DUE`, the helper flags, the
rights in `narrows`). U only groups what is recorded (one `resolver` per binding) and checks invariant 6 before giving
an end back. **U's commits are each recoverable**: a commit holds the sends with the records that say they were sent.

### II.5.1a Time policies W [new, 28 December]

Right after U, every state function (the live ones and `CLOSING`) runs W, written out in it. W is the only place that
reads time: `now` is read once per activation by the state function and every deadline it sets is committed (`Ms`).
Handlers read no time. A deadline passed decides only that the Agent tries again or gives up waiting; it is never
evidence about an effect.

| Step | Selects (pure, with `now`) | Action | Commit |
|---|---|---|---|
| W1 | helpers with `close` set, `close.next ≤ now`, not `GIVEN_UP` (a work waiting on it, `task`, gets the result `{closed: false, given_up: true}` when it is given up) | `close.sent < len(timing.close_waits_ms)` (3): send the helper the same `close` again (the recorded request under `close.call`; README §1 makes it a repeat), `close.sent += 1`, `close.next = now + timing.close_waits_ms[close.sent − 1]` (defaults 30 000, then 60 000). `close.sent == len(timing.close_waits_ms)`: status `GIVEN_UP`; leftover `{what: "helper <n>", out: {no_close_answer: 3}, helper: n}`; ends in `give_back` returned to their services (`transfer(end, via=end)`; none carries an open call); `stop_due`, `unresolved_due`, `close_due` cleared; the helper's end and pending entries kept for the last answer | one, with the sends and give-backs |
| W2 | entries with `end_refused`: `end_next` None → set `now + end_wait`; `end_next ≤ now` → `end_due = true`, `end_refused = false`, `end_next = None` (U5 of the next activation asks) | none | one |

**Rest with a wake.** When the state function would rest and some `close.next` or `end_next` is set, the activation
ends after its last commit with `RetryLater(min(next) − now)` (SDK `docs/spec/sdk.md` §4.3); the wake (R16) runs the
same state function, whose W then acts. A Worker lost before W's commit: nothing was sent or given; the next activation
reads the same deadlines and acts once. Lost after it: the repeat is out (a second repeat is harmless) or the helper is
`GIVEN_UP`; neither is done twice, since the commit records it.

### II.5.2 `IDLE`

1. **Meaning:** no turn; the Agent waits for work and keeps up what is due.
2. **Precondition:** `turn`, `inference`, `compaction` are `None`.
3. **Guards, in order:**
   1. `admin_due` → make the admin end, enter it in `rights` with `{admin}`, notice `admin_end` to `notices`; `admin_due = False`. `handover_due` → make the handover end, enter it in `rights` with `{handover}`, `handover_ep` = it, notice `handover_end` to `notices`; `handover_due = False`. Both in one commit.
   2. `closer` set (by `close`, `Stop`, a refused one-shot `task`, or a `task`'s turn answer) → enter `CLOSING`.
   3. inbox head is `refresh` → `refresh = {job: head, stopped: false}`; invalidate `listing:*`, `registry.list`, `skills.index`; enter `PREPARE`.
   4. inbox head is `task`/`message` and `init_failed` → refuse it `init_failed: <why>` (queued); a `task`: `closer = {}`
      under the same limit as H6 (never had a turn, no unsettled entry).
   5. inbox head is `task`/`message` and the state is more than half full while archiving or a summary can still free
      it → rest.
   6. inbox head is `task`/`message` → `turn` made (`seq = next_seq`), user event appended; enter `PREPARE`.
   7. otherwise → rest.
4. **State:** reads `inbox`, `closer`, `init_failed`, `admin_due`; changes `turn`, `events`, `inbox`, `refresh`,
   `rights`, `admin_due`, `notices`, `closer`.
5. **Channels:** U; the `admin_end` notice (through U2 in the same activation).
6. **Backend:** none.
7. **Commits:** U's; then one commit for the chosen guard (with `enter`).
8. **Next:** `PREPARE`, `CLOSING`, or `IDLE`.
9. **Rest:** U sent nothing and guard 7 (or 5) holds.
10. **Recovery:** lost before the guard's commit: the messages are unread again or the inbox unchanged; the same guard
    holds again. After it: `PREPARE` runs.

### II.5.3 `PREPARE`

1. **Meaning:** make every context source this turn needs current, then build the Model's input and send it.
2. **Precondition:** `turn` set (or `refresh` set, no `turn`); no `INFER` call pending.
3. **Guards: the activation table.** After U, the first rows that hold stop the activation; rows 3 to 7 all send in one
   commit when several hold. Rows 1, 2 and 9 cover a `refresh` (no `turn`); rows 10 to 14 need a `turn`. The
   inference limit (row 10) is checked before anything is built, so a turn about to end at its limit is never
   compacted.

| # | Guard | Action | Commit | Next |
|---|---|---|---|---|
| 1 | with `turn`: `closer` set or `turn.stopped`. With `refresh`: `closer` set or `refresh.stopped` | `turn`: `turn.end`, status `stopped`. `refresh`: `refused(closed)` (with `closer`) or `refused(stopped)` queued; `refresh = None` | `turn`: answer the turn (II.5.8). `refresh`: one | `IDLE` / `CLOSING` |
| 2 | with `turn`: a required source failed (`model` cannot be had, its `describe` refused) | status `failed` | answer the turn | `IDLE` / `CLOSING` |
| 3 | a needed role is `WANTED` (a session target's `model` by name; a Sandbox to make, II.5.11) | `lookup {name}` to `registry`, or `prov` to the provider; binding `ASKED` | same commit as the send, with its `PendingCall` | rest |
| 4 | stale Workspace source needed (`instr.project`, a loaded Skill's body, a binding's `describe`) | read request (`read`, `stat`, `describe`); `source.asked = gen` | same | rest |
| 5 | Skill index needed (`skills_on`, `skills.index` due) | locate: `list {path}` per Skill location (or `glob "*/SKILL.md"`, or `search` where offered); for each due `skill:<n>`: `read {path, length: 4096}` | same | rest |
| 6 | listing changed (`listing:*` due, or a page with `cursor`); `registry.list` due (or a page with `cursor`) with `registry` active and the `tools` feature on | the rule's `list_op {cursor?}`; Registry `list {cursor?}` | same | rest |
| 7 | Sandbox to attach (II.5.11): only the step due for the current `attach` | `attach NONE` (owned, `ACTIVE`, `ws` set): Workspace `narrow`, `NARROWING`. `attach NARROWED`: Sandbox `bind {ws: ws_end}` with `ws_end` transferred, `ws_end = None`, `BINDING` | same | rest |
| 8 | answers missing (a needed source `asked == gen` and not `held`) | none | none | rest |
| 9 | sources ready, no turn (`refresh`) | `ok {tools, skills, services, cut?}` queued from what is held (a failed source contributes nothing; `inspect` names it); `refresh = None` | one | `IDLE` |
| 10 | `turn.inferences` at its limit | status `limit` | answer the turn | `IDLE` / `CLOSING` |
| 11 | sources ready | `build_input(s)` (pure, II.5.13) → request and report | – | – |
| 12 | over budget and `compact_on` and something to cut | `compaction = {id, through: cut(s)}` | one | `COMPACT` |
| 13 | over budget otherwise; or the Model is not of class `read` and `room` is 0 (II.3.2) | status `limit`, reason `context_full` (or `unresolved_effects`) | answer the turn | `IDLE` / `CLOSING` |
| 14 | built | `infer` to `model` with its `PendingCall {INFER, gen: inference.id}`; `inference` with `shown`, `instr`, `steer_shown`; `last_input`; `turn.inferences += 1`; `skill_notes` cleared (they are in this input) | one, with the send | `INFER` |

4. **State:** reads sources, bindings, tools, skills, transcript, instructions; changes `sources.asked`, bindings
   (`ASKED`, `attach`, `ws_end`), `inference`, `last_input`, `compaction`, `turn`, `refresh`, `skill_notes`.
5. **Channels:** U; the requests of rows 3–7; `infer`.
6. **Backend:** none.
7. **Commits:** U's; one commit for rows 3–7 together; one for the row that ends the activation.
8. **Next:** `INFER`, `COMPACT`, `IDLE`, `CLOSING`, or stays.
9. **Rest:** row 8, with U and rows 3–7 sending nothing.
10. **Recovery:** lost before the asks' commit: nothing sent, the same rows hold. After it: answers come, matched by
    `gen`; row 7's `bind` is sent only after the `narrow` answer is committed (`NARROWED`), so a lost Worker never
    sends `bind` without the end. Lost before row 1's, 9's or 12's commit: nothing sent; the same row holds again.
    Lost before row 14's commit: nothing sent; built again from the same state (the build is pure).

### II.5.4 `INFER`

1. **Meaning:** one inference is in flight; act on its answer.
2. **Precondition:** `inference` set; its `INFER` call pending or its answer recorded.
3. **Guards, in order:**
   1. `closer` set or `turn.stopped` → `inference = None` (its answer, if it comes, is dropped by H37); status `stopped`; answer the turn.
   2. `inference.obsolete` (`steer now`, `instruct`/`configure` with `apply: now`) → `inference = None`; enter `PREPARE`.
   3. no answer yet → rest.
   4. answer `refused`, `uncertain` or unusable → status `failed`; answer the turn.
   5. final text and `steer_shown == len(turn.steer)` → answer event; status `completed`; answer the turn.
   6. final text and a `steer` not shown → assistant event kept; if inferences are left, enter `PREPARE`; else status
      `limit`, reason `steer_unapplied`; answer the turn.
   7. calls and `turn.calls + n > limit` → each call's result `refused(not_run)`; status `limit`; answer the turn.
   8. calls → assistant event; one `Work` per call, checked (II.5.5 checks 1–6, pure) at this commit; enter `ACT`.
      The Agent's own tools are checked here too: `skill__load` of a name in `settings.disabled_skills` → result
      `skill_disabled` (E1); `agent__plan` → `plan_check(s, input)` (pure, I.6.2's checks against the tools as this
      inference showed them) → with `plan` set already, result `plan_pending`; failing, result `bad_plan: <why>`;
      passing, `plan = {work, turn, status: CANDIDATE, steps, uses}` and the work `OWN` (E3).
4. **State:** reads `inference`, `turn`, `tools`, `approvals`, `unsettled`; changes `events`, `work`, `turn`.
5. **Channels:** U; the turn's answer (II.5.8).
6. **Backend:** none.
7. **Commits:** U's; one commit for the guard taken.
8. **Next:** `ACT`, `PREPARE`, `IDLE`, `CLOSING`, or stays.
9. **Rest:** guard 3 with U sending nothing. No Worker is held while the Model works.
10. **Recovery:** lost after the `infer` commit: `INFER` with `inference` set waits; nothing is sent twice. Lost after
    the answer was read but before the guard's commit: the answer is unread again.

### II.5.5 `ACT`

1. **Meaning:** carry the Model's calls of this round to their results.
2. **Precondition:** `turn` set; work of this turn exists or has just been answered.
3. **Checks at the commit that creates a work** (pure, in order):
   1. the name is in `tools` and visible, else `refused(unknown_tool)` or `refused(tool_withdrawn)`;
   2. `ToolRec.rev` and the binding equal what `inference.shown` recorded, else `refused(tool_changed)`;
   3. the input matches the schema and names none of `op`, the `fixed` fields, the credential field and
      `input_field`, else `refused(bad_request)`;
   4. `paths` resolved against `working_dir`; the Workspace still checks scope;
   5. `digest` of `(role, operation, fixed, canonical input)` or of the `effect_group`; equal to an unsettled entry's →
      `refused(uncertain_not_repeated)` unless `repeat_safe` and `fenced` (I.6.3); `input_digest` of the request to be
      sent (with the `expect_field` if it needs approval); an operation that may have an effect or start something
      with no `room` (II.3.2) → `refused(unresolved_effects)`;
   6. approval needed and no `Approval` matching `binding`, `operation`, `revision`, `scope`, and `input_digest` (or
      the request within `range`) with a use left and `until` current → it will be asked.
4. **Guards, in order, then per work in call order:**
   1. `closer` set or `turn.stopped` → unsent work `refused(stopped)`; its questions (a plan's included, `plan = None`) to `withdrawals`; `started` of the
      turn `due`; helpers with work of the turn `stop_due`. When no work of the turn is unsent: answer the turn
      `stopped` (`SENT` work stays and is answered later, I.8.3).
   2. per `CHECKED` work needing approval: `interaction` active and the request fits one question → `ask {kind:
      approve, tool, binding, operation, revision, input, input_digest, scope, expires}` (the whole request), `ASKING`;
      an `approvals` entry with `range` (a plan step) covers it → it uses that step, `APPROVED`; too large →
      `refused(not_approved: too_long)`; no `interaction` → `refused(not_approved: no one to ask)`. No `kind: plan` is
      asked here: a plan is asked only for a Model's `agent__plan` (guard 5), never because of size (E3).
   3. credentials, per work with `credential`: `CHECKED` (no approval needed) or `APPROVED`, and no `credentials` entry
      for its `(resource, scope)` → `acquireCredential {resource, scope}`, `CREDENTIAL`. `CONSENT` with `consents < 2`
      and `interaction` → `ask {kind: authorize}`, `consents += 1`, `CONSENTING`; `CONSENT` otherwise →
      `refused(not_authorized)`. `AUTHORIZED` → `resolveAuthorization {pending: auth_pending}`, `CREDENTIAL`.
   4. per work ready (`CHECKED` needing no approval, or `APPROVED`; and no credential needed or a `credentials` entry
      held for it), with fewer than `parallel_calls` sent: every bound field of the approval
      re-checked against the request now (credential principal, resource, scope among `scope`) and a use left
      (`used += 1`); binding active → send the request (I.4.3), `SENT`.
   5. per `OWN` work: `skill__load` → `read` the body (II.5.10); `agent__plan` with `plan.status == CANDIDATE`:
      every step re-checked against the current `tools` (binding and `tool_rev` unchanged, else the result
      `bad_plan: tool_changed` and `plan = None`); `interaction` active → `ask {kind: plan, about: {steps: [{tool,
      reason, binding, operation, revision, scope, range}], expires: {uses, until: "turn:<seq>"}}}` with its
      `PendingCall {PLAN, work}`, `plan.call`, `ASKED` (II.5.15); no `interaction` → result `{approved: false}`,
      `plan = None`; other `agent__*` → the helper step (II.5.12).
   6. no work of the turn left → enter `PREPARE`.
   7. otherwise → rest.
5. **State:** reads `work`, `tools`, `bindings`, `approvals`, `credentials`, `helpers`; changes `work`, `approvals`,
   `helpers`, `withdrawals`, `started`.
6. **Channels:** U; `ask`, `acquireCredential`, `resolveAuthorization`, the Tool calls, helper calls, Skill reads,
   each with its `PendingCall` in the same commit.
7. **Backend:** none.
8. **Commits:** U's; one commit holding every send of guards 2–5 (paced if large); one for guard 6 or the turn answer.
   Results are recorded in the order they arrive and shown to the Model in call order.
9. **Next:** `PREPARE`, `IDLE`, `CLOSING`, or stays.
10. **Rest / recovery:** rest when nothing is ready and U sent nothing. Lost before a send's commit: the work is still
    `CHECKED`/`APPROVED`, and the next Worker sends it once. Lost after: the call is out and `SENT`; its answer comes.

### II.5.6 `COMPACT`

1. **Meaning:** replace the oldest whole rounds by a summary, archived first when `archive` is on.
2. **Precondition:** `compaction` set, `turn` set.
3. **Guards, in order:**
   1. `closer` set or `turn.stopped` → `compaction = None` (a late summary is dropped by H38); status `stopped`; answer the turn.
   2. `archive_on` and an event up to `through` not `acked` → rest (U7 writes; H39 acknowledges).
   3. an event up to `through` `failed` (archive refused, not `exists`) → `turn.compact_failed`; `compaction = None`; enter `PREPARE`.
   4. not `asked` → summary `infer` to `model` with `PendingCall {SUMMARY, gen: compaction.id}`; `asked`; rest.
   5. no answer yet → rest.
   6. answer `ok` with a text → events up to `through` replaced by the summary; `compaction = None`; enter `PREPARE`.
   7. answer `refused`, `uncertain` or unusable → nothing replaced; `turn.compact_failed`; `compaction = None`; enter
      `PREPARE` (which ends the turn `limit` if still over budget).
4. **State:** reads `events`, `compaction`; changes `events`, `summary`, `summary_through`, `compaction`, `turn`.
5. **Channels:** U (archive writes); the summary `infer`.
6. **Backend:** none.
7. **Commits:** U's; one for guard 4; one for guards 3, 6, 7.
8. **Next:** `PREPARE`, `IDLE`, `CLOSING`, or stays.
9. **Rest:** guards 2, 4, 5. Messages arriving meanwhile stay in `inbox`; they are not events yet.
10. **Recovery:** lost before guard 4's commit: nothing sent. A summary answer is matched by `compaction.id`; after a
    stop or a second compaction it cannot replace the wrong events.

### II.5.7 `CLOSING`

1. **Meaning:** nothing new starts; wait until every call is answered (a helper's `close` as W1 bounds it), answer
   last, hand every resolver over, give every end back, and end only with no unsettled duty of the Agent's own (B4).
2. **Precondition:** `closer` set; `turn` and `refresh` are `None`.
3. **Guards: the closing table.** After U and W: while `last_sent` is false, each row of C1–C11a that holds acts, and
   C12 only when none holds; while `last_sent` is true, only C13 and C14.

| # | Guard | Action | Waits for |
|---|---|---|---|
| C1 | inbox not empty | each job `refused(closed)` queued | – |
| C2 | an inference or summary pending | none (its answer is dropped) | its answer |
| C3 | `SENT` work | none; its result is recorded `late`, an `uncertain` becomes unsettled | its answer |
| C4 | `started` not stopped | all `due` (U6 sends) | stop answers; refused → leftover |
| C5 | a helper entry left, not `GIVEN_UP` | not `ENDED` and no `close` out: `close_due` (U9 sends `close` once it holds the helper's `end`, starting W1's clock; a `MAKING` helper waits for its `prov`, C11a) | `close` answer: `ok` → inherit; refused → leftover; none → W1 repeats it twice, then gives the helper up (A4); then U9 releases an `ENDED` one (`release_due`: `give_back` returned, end closed). A `GIVEN_UP` helper no longer holds CLOSING: its end goes with the last answer |
| C6 | a question to `interaction` pending | to `withdrawals` (U4) | its answer (`refused(withdrawn)`, `uncertain` or the answer) |
| C7 | relayed asks | withdrawn; the helper is closing too | their answers |
| C8 | unsettled entry without a resolver end, not `asked_end` and not `end_refused`, on a binding still held | `end_due` (U5 asks) | the answer; refused → the entry stays the Agent's own (`end_refused`), W2 asks again on its policy; it does not hold the last answer back, but holds the Agent in C14 (B4) |
| C9 | a `resolve` being decided | none | its `check_effect`/`record_resolution` answers |
| C10 | events `SENT`, or `NEW` while `room > 0`, with `archive` on | U7 writes | acks; events still `NEW` with no room once nothing else waits are named in one leftover `{what: "archive <first>–<last>", out: unresolved_effects}` |
| C11 | an owned Sandbox not given back | in one mutation: removed from `active_bindings`, its tools hidden, `DISPOSE_DUE` (U8 disposes once no command of it is open and invariant 6 holds) | `dispose` answer; not `ok` → leftover |
| C11a | any other `pending` entry: a `lookup`/`prov` with its binding `ASKED`, a source read (`describe`, `list`, `read`, `stat`, Registry `list`), `acquireCredential`/`resolveAuthorization`, Workspace `narrow`/Sandbox `bind`, a helper's `prov`/`narrow`/`derive`, a `reconcile` | none; the answer is taken by its handler: a late `lookup`/`prov` end goes `RELEASING` (`DISPOSE_DUE` if owned) and back by U8 (H30); a late helper `end` is closed by U9 (`close_due`, H46); a late narrowed or derived end goes to `give_back` and is returned with the helper; a late `ws_end` is given back with the last answer; a late credential reference is kept and unused | its answer |
| C12 | none of the above, and `pending` empty except calls to `GIVEN_UP` helpers and `resolver` calls W2 caused for entries whose `resolver` was refused before | the **last answer** (below) | – |
| C13 | `last_sent`; entries holding a resolver end not yet `given` | `askers` answered by U1 from what is left. `heir` None (its channel closed): the designated party `m = handover_ep` if set and not the gone heir (I.8.2; never the admin end, 26 December); `m` set → CLOSING sends `handover {unknown, resolvers, more, leftovers?}` itself, with as many resolver ends as fit, and marks those entries `given` in the same commit, `heir = m`; `m` None → nothing: the entries stay, their resolver ends kept (B4: never given back to the Tool) | `unresolved` from `heir` (H17); a new heir's channel |
| C14 | `last_sent`; entries with `end_refused`, or a `resolve` of one being decided | none beyond U5/W2 (`resolver` asked again on its policy; a `resolver` `ok` makes C13 hold for it); `resolve` served (H16) | a `resolver`, `reconcile`, `check_effect` or `record_resolution` answer; a `resolve` |
| – | `last_sent`; no unsettled entry left that is not `given`; no pending call | bindings still held given back (invariant 6); enter `ENDED` | – |

   **The last answer, one commit:** CLOSING sends it itself, not through `answers` and U1, so that an entry is
   `given` only in the commit that transfers its resolver end (B4): to `closer.task` its `TurnResult`, to
   `closer.job` (`close`) `ok {unknown, resolvers?, more, leftovers}`, and to `closer.stop` the `ended` notice, each
   that is set and whose channel is still open, each reply with its `records` entry written in the same commit. The
   resolver ends go with exactly one of them: the `task` answer if set, else the `close` answer, else `ended`; the
   others name the same `unknown` without resolvers (decision B5 of 28 December: the task's caller by default).
   `heir` is that answer's end, or, if its channel is already closed, the designated party as in C13 (with the answer's
   content in a `handover` notice sent in this commit); with neither, no resolver end is sent and the entries stay
   for C13. The entries whose resolver ends are transferred in this commit are marked `given` in it, and no others. Entries with `end_refused` are named in `unknown` without a resolver. Each `GIVEN_UP`
   helper's end is transferred with the same answer as its leftover's `ep`, and its pending entries removed (a late
   reply then reaches the new holder); the helper entry is removed. `leave` sent to a session Registry, if `member` was
   sent, before its end is given back; every tool hidden; every binding end not holding an `end_refused` entry, and a
   held `ws_end`, given back (`transfer(end, via=end)`; invariant 6 holds); `last_sent = true`; enter `ENDED` when no
   entry is left ungiven and nothing is pending, otherwise stay for C13 and C14.
4. **State:** reads everything that can be open; changes `inbox`, `started`, `helpers`, `withdrawals`, `unsettled`,
   `bindings`, `active_bindings`, `tools`, `leftovers`, `answers`, `records`, `heir`, `last_sent`; W's `close` and
   `end_*` fields.
5. **Channels:** U; W's repeated `close` and give-backs; the last answer, `ended` and a `handover` notice (C12,
   C13), sent by CLOSING itself with their transfers; transfers.
6. **Backend:** none.
7. **Commits:** U's; W's; one for the actions of C1–C11a that hold, together (refusals queued, `due` flags,
   `withdrawals`, `end_due`, C11's release); one for the last answer, its transfers, its `records` entries, the
   entries it carries `given` and the give-backs; one for a C13 hand-over (the notice, its transfers and `given`
   together); one for the exit.
8. **Next:** `ENDED`.
9. **Rest:** any of C2–C11a, or C13/C14, waiting, with U and W sending nothing; with W's `RetryLater` while a
   helper's `close` or a refused `resolver` has a deadline. With no heir, no designated party and entries left, the Agent
   rests here for good, holding no Worker (B4).
10. **Recovery:** every wait is on committed records; a lost Worker resumes from them. Lost before the last answer's
    commit: nothing was sent and nothing is `given`; the same commit is made again (with the designated party if the
    heir's channel closed meanwhile). Lost after it: the answers, their transfers, their `records` entries and
    `last_sent` are committed together, so C1–C12 never run again and no second last answer is made. An entry is never
    `given` while its resolver end is still the Agent's. Lost before a C13 hand-over's commit: nothing sent; the
    designated party is taken again from the same state.

**Turn ended and effects settled are kept apart:**

| Event | Turn ended (the user told) | Effects settled |
|---|---|---|
| `message` turn, final text | the reply, queued at INFER's commit and sent by the next U1 | at once if nothing is open; otherwise later, reported in the next answers |
| `stop` during `ACT` | the reply with `stopped` once nothing of the turn is unsent | when every `SENT` call answers and every unknown effect is settled or handed over |
| `once` task (B3) | the turn ends; the user is told only in CLOSING's last answer | before the last answer: every call answered (or a helper given up, W1), every resolver held, or the entry named as the Agent's own (C14) |
| `close`, `Stop` | the running turn is answered `stopped` | before the last answer or `ended` |

### II.5.8 Answering the turn (a step inside `PREPARE`, `INFER`, `ACT`, `COMPACT`)

In one commit: answer event appended; for a `message` turn, its `TurnResult` queued to `answers` with every unknown
effect not told yet (each marked `told`); U1 of the next activation sends it and writes its `records` entry, so a
repeat gets the same answer. For a `task`, `closer.task = {job, result: TurnResult}` (the `closer` made if none, its
`job` and `stop` kept), and CLOSING answers it last (II.5.7). Then `turn = None`; enter `CLOSING` if `closer` is set,
else `IDLE`. A text over half an answer is cut with `truncated`; the whole is in the transcript.

### II.5.9 `ENDED`

1. **Meaning:** everything is handed over; end once no peer holds an end to the Agent.
2. **Precondition:** no binding, no pending call; `last_sent`.
3. **Guards, in order:** U1, U2 and U10 only (the last answer and `ended` were sent by CLOSING; queued answers: `refused(closed)` for calls arriving now, recorded answers
   for repeats, `inspect`, `unresolved` from `heir`, each with its `records` entry; releases); then returned channels
   left → close them; no endpoint left → `terminate`; otherwise rest. No other U step has anything to send: nothing
   can be due without a binding, a helper or an unsettled entry not given.
4. **State:** `answers`, `records`, `askers` (U1). 5. **Channels:** replies, `close`. 6. **Backend:** none.
7. **Commits:** U1's; `terminate` only in the first commit of an activation (SDK §4.1); closing channels is one
   commit, and the next activation terminates.
8. **Next:** none. 9. **Rest:** an end still held by a peer, with nothing queued. 10. **Recovery:** idempotent; U1's
   records say what was sent.

### II.5.10 Flows across states

**Binding change** (H5, H10, H13, H26, H30; never waits for calls in flight). In the handler's mutation:
- a new `BindingId` for the role; `active_bindings[role]` set to it; the old binding `RELEASING` (`DISPOSE_DUE` if
  owned; U8 acts once invariant 6 holds) with every tool of it hidden; its unsettled entries without a resolver end `end_due`; pending calls keep
  their old `binding`, and their answers are matched by it; for `auth`, `credentials` emptied;
- every `ToolRec` of the role gets the new binding and `rev + 1`; the role's published-offer tools hidden; a
  `describe:<new>` source made due;
- offers with `follows: <role>`: `stale = new id`, tools hidden, a `stale` notice to `notices`;
- sources the role supplies made anew (`gen + 1`); `files_read` of the old binding stale;
- approvals naming the old binding removed; unsent work on it `refused(tool_changed)`;
- **Workspace switch also:** `working_dir` reset; Skills dropped (named in `skill_notes`) and `skills.index` due;
  helpers holding ends derived from the old Workspace `close_due`; an owned Sandbox removed from `active_bindings`, its
  tools hidden, `DISPOSE_DUE`, and a new `sandbox` binding `WANTED` (made at next need; its H30 sets `sandbox.ws` to the
  new Workspace binding, so a Sandbox is only ever attached to the Workspace current when it was made);
- **feature off:** its tools `hidden = "feature"`; its sources leave the next input; open calls finish;
- **user instructions:** `instructions.user` new `rev`; with `apply: now` in `INFER`, `inference.obsolete`.

**Skills** (Workspace calls only; the Workspace knows nothing of Skills):

| Transition | When | Calls | Records |
|---|---|---|---|
| locate | `skills.index` due and `skills_on` | `list {path}` per location (`glob`/`search` where offered) | names found |
| index | a new or changed name | `read {path: <loc>/<n>/SKILL.md, length: 4096}` | `{name, description, location, version}`, `LISTED` |
| select | the Model calls `skill__load {name}` | none (a work `OWN`) | the work names the Skill |
| load body | selected and not `LOADED` for its `gen` | `read {path}` | `body`, `body_version`, `LOADED` (≤ 8 loaded; the oldest unloaded first, named in `skill_notes`) |
| invalidate | a `files: "changes"` call under a location (or naming no path), `refresh`, a read with another version | none | `gen + 1`: `LOADED` → `STALE`, read again before the next inference (PREPARE row 4) |
| drop | Workspace switch; the file is gone | none | entry removed; its name to `skill_notes`, told in the next input |
| exclude | `skills` off | none | entries removed; `skill__load` hidden |

**Archive writes.** The one internal write: an exclusive write of an immutable, digest-named event file. An `uncertain`
answer is an unsettled entry like any other; writing the same bytes again under a new key is harmless (a late first
landing writes the same bytes to the same path), and `ok` or `refused(exists)` acknowledges the event.

**Unsettled entries** leave only as I.8.5 says: settled (by `reconcile`, `check_effect` and `record_resolution`, or
`superseded`), then told; or given with their resolver in a last answer, an `unresolved` answer or a `handover`
notice. Never by giving a resolver end back to its Tool (B4).

### II.5.11 Sandbox binding (no new control state)

The logical Sandbox is the `sandbox` binding; its progress is `Binding.status` and `SandboxUse.attach`, moved by
handlers H30 and H45 and by PREPARE rows 3 and 7:

| Step | Guard | Call | Next |
|---|---|---|---|
| make | `sandbox` feature on, no `sandbox` binding, a Sandbox provider active | `prov {type: std.sandbox, def: {mode}}` (`mode` `rw`/`r` with a Workspace, `standalone` without) | `ASKED` → `ACTIVE`, `owned` |
| narrow | `ACTIVE`, `owned`, `ws` set, `attach NONE` | Workspace `narrow {prefix: scope root, mode}` | `NARROWING` → `NARROWED` with `ws_end` (H45) |
| bind | `attach NARROWED` (a later activation than the narrow) | `bind {ws: ws_end}` through the management end, the end transferred, `ws_end = None` | `BINDING` → `BOUND` (H45) |
| use | `BOUND`, or standalone | `describe` (published offer) | tools registered |
| re-attach | Workspace switch | none: the binding leaves `active_bindings`, tools hidden, `DISPOSE_DUE`; a new binding `WANTED` (`ws` set at its H30) | made at next need |
| release | `DISPOSE_DUE`, no command open (U8) | `dispose`, `DISPOSING` | `RELEASING` (H45), given back by U8; not `ok` → leftover |

The runtime behind it (made at its first command, reused, released idle) is the Sandbox's own (`sandbox.md` §8).

### II.5.12 Helpers and stop

**Helpers.** Each `agent__*` call is an `OWN` work moved by ACT; each step is one call with its `PendingCall
{HELPER, helper}`:

| Model tool | Steps |
|---|---|
| `agent__task` | `prov {type: std.agent, def: {limits with depth - 1, once: true, features}}` → `end`; Workspace `narrow {prefix, mode}` and Auth `derive {resources}` (each per `delegation`) → `give_back`; relay end made if `relay_on`; `task {text, input, allow, bindings}` with those ends transferred → `WORKING`; answer → work result, inherit unknown and resolvers; the helper ends by itself |
| `agent__start` | the same without `once` and without `task`: `configure {bindings}` → `READY`; result `{helper}` |
| `agent__message` | `message` → `WORKING`; answer → result |
| `agent__steer`, `agent__inspect`, `agent__stop` | `steer`, `inspect` (→ `progress`), `stop` |
| `agent__close` | `close_due` (U9 sends it; W1 bounds the wait, A4); answer → inherit, `ENDED`, work result; given up by W1 → work result `{closed: false, given_up: true}`, the helper kept `GIVEN_UP` (counted in `helpers`) until the last answer hands its end over |

At most `limits.helpers` live helpers; calls to helpers count against `parallel_calls`. A setup step refused: ends in
`give_back` returned, a helper already made `close_due`, the work's result is the refusal.

**Stop rules** (H9, H19, H22; recorded by the handler, done by the state function):

| State | Recorded |
|---|---|
| `IDLE` | `ok {stopped: false}` |
| `PREPARE` without `turn` (a `refresh` served) | `ok {stopped: true}`; `refresh.stopped` (row 1 answers the `refresh` `refused(stopped)`) |
| `PREPARE` with `turn`, `COMPACT` | `turn.stopped`; answers awaited are dropped as not current |
| `INFER` | `turn.stopped`; `inference.obsolete` |
| `ACT` | `turn.stopped`; unsent work refused `stopped`, questions withdrawn, `started` of the turn due, helpers working for it `stop_due` |
| `CLOSING`, `ENDED` | `ok {stopped: false}`; nothing else |

**Which rule wins** when several hold: `close` and `Stop` before `stop` before `steer now` before anything of the turn;
within a state, the order of its guards; replies before new requests.

### II.5.13 Context building (pure)

`build_input(s) -> (request, report)` reads only state and returns the `infer` request and the `InputReport`:

1. `system`: the developer text and `instructions.system`; `instructions.user`; project instructions (each file
   labelled as project content); the Skill list (name, description) and loaded Skill bodies, both without the Skills
   named in `settings.disabled_skills` (E1); in this order, with headers; `skill_notes` as one short note.
2. `messages`: the summary (as the first message), the recent events (user, assistant with calls, tool results with
   `error` where the tool reported one, `late` results marked), the current request, then the `steer` guidance not yet
   shown.
3. `tools`: the visible `ToolRec`s (name, description, input schema), the Agent's own tools last (`skill__load` with
   `skills_on`; `agent__*` helper tools with `helpers_on`; `agent__plan` with `interaction` active and a shown tool
   needing approval).
4. Budget: the Model's `context_tokens − output_tokens` (or `request_chars − output_chars`); items 1, 2, 7, 8 of I.1.3
   are kept; project instructions, the Skill list and bodies are cut whole, last first, each cut named; the
   conversation over budget is the caller's to compact (PREPARE row 12).

### II.5.14 Races

| Race | What decides | Outcome |
|---|---|---|
| `stop`/`Stop` then a late Model answer | the stop handler marks the turn; INFER's guard 1 precedes guard 5; H37 drops an answer whose `inference.id` is gone | the turn is `stopped`; the answer never becomes calls or a final text, whatever the order of the two messages in one activation |
| an `uncertain` tool result at turn end | the turn is answered once nothing is unsent (`stop`) or after all results (normal); H43 records a late `uncertain` | the entry is named in the next answer, `inspect` and the last answer's resolvers (I.8.3) |
| old Workspace calls after a switch | `PendingCall.binding` | the answer counts for the old binding: shown `late`, `files_read` not updated, an `uncertain` kept on the old binding, whose end is kept until a resolver for it is held (invariant 6); never resent, never supersedes or is superseded by a new-binding call |
| a helper not answering `close` | W1's committed deadlines (A4) | `inspect` shows `waiting_for: ["helper <n>: close (k of 3)"]`; after the third wait the helper is `GIVEN_UP`, its end handed to the heir with the last answer; a `close` answer before the last answer is taken as usual, one after it reaches the new holder |
| the heir's channel closes before `unresolved` took everything | C13 | the rest goes to the designated party (`handover_ep`) in a `handover` notice, never to the admin end; with none, the entries and their resolver ends stay and the Agent does not end (B4, 26 December) |
| a plan answer after the turn ended or was stopped | `plan` removed, question withdrawn | dropped (H40a); no approval outlives its turn |
| `steer` racing the final answer | H8 runs before INFER's function in the same activation, or in an earlier one | `steer_shown < len(steer)` makes the final text not final |
| `configure` during an inference | `inference.shown` | calls to changed tools refused `tool_changed`; others go ahead |
| a summary answer after `stop` | `compaction.id` | dropped |
| an approval answer after the work was stopped | the work is gone | dropped; the question had been withdrawn |

### II.5.15 Plan approvals (E3; no new control state)

| Step | Where | What |
|---|---|---|
| propose | the Model calls `agent__plan` | nothing yet: a call in the inference's answer |
| record | INFER guard 8 (handler-free: the answer was recorded by H37) | `plan_check` (pure); `plan` `CANDIDATE` or the result `bad_plan`/`plan_pending` |
| ask | ACT guard 5 | `ask {kind: plan, …}` to `interaction`, `ASKED`, in the commit with its `PendingCall` |
| answer | H40a | approved steps become `approvals` with `range`; the tool's result recorded; `plan = None` |
| compare | ACT check 6 and guard 4, before every later call | a call within a step's `range` with the step's `binding`, `operation`, `revision` and `scope`, a use left, `until` current, is sent under the step; any other is asked on its own |
| end | turn end, stop, binding change | steps leave with their turn or binding (I.8.5); an open plan question is withdrawn |

## II.6 Backend interface

The Agent has no backend: every outside effect is a call to a binding, under that service's contract. Its
counterparts never decide the Agent's control state, the messages it sends, any widening of an end's authority, or
when it commits. What it requires of them is II.1, with README §2's three answers and §3's mapping on their side.

## II.7 Lifetime, clean-up and trust boundaries

Clean-up as I.8.5, each by the step named in II.3.2's "Created / removed" column. Trust boundaries as I.3.4. The state
stays within `bounds.state`: at half full new `task`/`message` are `busy`; the transcript leaves as it is archived and
summarized.

## II.8 Traces

**T1, normal turn.** `message` read (H7) → IDLE commit: turn, user event → PREPARE commit: `describe` to model, `list`
to `listing:files` → answers (H29, H31) → PREPARE commit: inference sent (`shown = {files__read: (b3, 1)}`) → INFER:
answer with one call → commit: work `CHECKED` → ACT commit: sent → answer (H43) → ACT: round done → PREPARE commit:
inference → INFER: final text → commit: `ok {text, status: completed}`, IDLE.

**T2, refused offer.** `offer_tool` with `name_taken` (H13): end to `returns`, refusal queued. U1 commit: transfer back
and `refused(name_taken)` together.

**T3, partly failed.** Two calls: `ok` and `uncertain {call_id: c9}`. Turn answer: `ok {text, status: completed,
unknown: [{call_id: c9, …}]}`. The same digest is refused later; `resolve` settles it (H16, U5, H49).

**T4, stopped in ACT.** One `SENT` (a Sandbox `start`), one `ASKING`. `stop` (H9): unsent refused, withdrawal recorded.
ACT commit: `withdraw` sent, turn answered `stopped`, IDLE. The `start` answers `run: r1` (H43): `late`, `Started` due
→ IDLE's U6 sends `cancel {run: r1}`.

**T5, recovered.** Worker lost after PREPARE's `infer` commit. Next Worker: INFER with `inference` set; it rests.
Nothing is sent twice.

**T6, Workspace switch.** `configure {bindings: {workspace: E2}}` in ACT with one open `read` on E1 (`b2`), an
approval for `workspace#2`, offer o3 `follows: workspace`, an owned Sandbox. H10: `b4` active, `b2` `RELEASING`,
`binding:workspace` tools hidden, o3 stale with a notice, approval removed, Skills dropped, Sandbox `RELEASING`, new
Sandbox `WANTED`. The `read` answers on E1: `late`. PREPARE reads E2's `describe` and the Skills; U8 disposes of the old
Sandbox and gives E1 back.

**T7, `Stop` with an open call.** `Stop` on the owner end during ACT, one `SENT` call (H22). ACT: turn stopped →
CLOSING. The call answers `uncertain {call_id: c4}`; `resolver` asked (C8); the owned Sandbox's `dispose` answers
`refused`. Last commit: `ended {unknown: [c4], resolvers: [...], leftovers: [{what: "sandbox", out: {refused: …}}]}`;
ends given back; ENDED.

**T8, steer racing the final answer.** `steer` accepted (H8) while an inference that did not show it is out; the
inference answers with final text: not final; PREPARE sends one more inference with the guidance.

**T9, Skill changed.** `skill__load {name: "deploy"}` → body read, `LOADED v1`. A Sandbox command with `files: changes`
under the Skill location → `skills.index` and `skill:deploy` `gen + 1`. PREPARE row 4: read again → `v2`; the body
replaced and the Model told.

**T10, compaction failed.** PREPARE over budget → COMPACT: summary `refused`. `compact_failed`; PREPARE still over
budget → turn `limit`, reason `context_full`. Nothing removed.

**T11, parallel helpers.** The Model calls `agent__task` twice: two `prov`s in one commit; each helper's `task` sent as
its ends arrive; answers arrive in either order; results shown in call order.

**T12, a helper never answers `close` (A4).** `close` from the owner (H19) with long-lived helper h1 `READY`. CLOSING
C5: `close_due`; U9 sends `close` (key k), `close = {k, sent: 1, next: t+10 s}`; rest, `RetryLater(10 s)`. Wake (R16):
W1 sends k again, `sent: 2`, next +30 s; wake: `sent: 3`, next +60 s; wake: h1 `GIVEN_UP`, leftover `{what: "helper
h1", out: {no_close_answer: 3}}`, its narrowed Workspace end returned to the Workspace. C12: last answer `ok {unknown,
resolvers, leftovers: [{…, ep}]}` with h1's end transferred; ENDED. h1's `close` answer later reaches the owner.

**T13, the heir goes away (B4).** Last answer to the `close` requester with `more: true` (70 entries; 64 fit). Its
channel closes before `unresolved`. The Agent was created with `handover: "separate"`. C13: `handover_ep` set →
`handover {unknown: [6], resolvers: [...], more: false}` to the handover end's holder, `heir` = it, those entries
`given` in the same commit; no entry ungiven → bindings given back, ENDED. Variant: the requester's channel is already
closed at C12: the last answer's commit sends the `handover` to the handover end instead, and only the entries it
carries are `given`. Variant: `handover: "creator"` and the creator was the heir: nobody. Variant: `handover: "none"`
with an `admin: "separate"` end open: nobody either (the admin end is never chosen). In both, the 6 resolver ends stay,
the Agent rests in CLOSING holding no Worker, `inspect` lists them.

**T14, a refused `resolver` (B4).** C8 asks `resolver` for c7; the Tool answers `refused(too_many_resolvers)`. H49:
`end_refused`, `end_wait` 60 s. Last answer names c7 without a resolver; the binding's end is kept. W2: `end_next`;
wake: `end_due`; U5 asks again; `ok` → C13 hands it to the heir (or the designated party); then bindings given back,
ENDED.

**T15, a plan (E3).** The Model calls `agent__plan {steps: [{tool: "workspace__write", input: {path: {under: "src"},
text: {any: true}}}], uses: 5}` where the entry's `any_fields` names `text`. INFER guard 8: candidate. ACT guard 5:
`ask {kind: plan}`. H40a: approved → one plan step. The next five `workspace__write` calls under `src` are sent with no
question; a sixth, or one to `docs/`, is asked on its own.

**T16, a Skill disabled (E1).** `configure {disabled_skills: ["deploy"]}` during INFER while `deploy` is `LOADED`.
H10: body dropped, note queued. The inference in flight keeps what it showed; its `skill__load {name: "deploy"}` is
answered `skill_disabled`; the next input lists no `deploy` and tells the Model it was disabled.

## II.9 [now] versus [new], and gaps found in the code

**Where Part I's [now] statements are in the code** (moved out of Part I):
- I.2.1: `agent.py:98`.
- I.2.2: `context.py:59`, `agent.py:243`, `discovery.py:36`, `discovery.py:89`.
- I.4.1: `effects.py:133-137`, `agent.py:128`.
- I.8.2: `agent.py:98-112` (no `Stop` handler).
- I.9: `harness.LIMITS` (`harness.py:21`), ceilings `harness.py:136`.

| Point | [now] | [new] |
|---|---|---|
| Control states | `STARTING IDLE WORKING CLOSING ENDED` (`state.py:17`) | `IDLE PREPARE INFER ACT COMPACT CLOSING ENDED`, one function each |
| Upkeep | `tend` runs discovery, compaction, children and effects in every phase (`agent.py:220-232`) | U sends only what is recorded; every decision in a state function |
| Bindings | `tools: dict[str, Endpoint]` by service name (`state.py:170`) | `bindings` by id, `active_bindings` by role; calls keep their binding |
| Correlation | `Pending.about` strings (`keyed.py:40`); turn seq for inference only (`agent.py:178`) | `pending: dict[CallId, PendingCall]` with binding and generation |
| Staleness | discovery once, again on `refresh` (`discovery.py:25`) | source generations; answers for an older generation dropped |
| Skills | front matter read once, no version (`discovery.py:145-162`) | locate, index, select, load, invalidate, drop, exclude (II.5.10) |
| Context | one fixed system text (`harness.py:41`), one size check (`harness.py:171`) | pure `build_input` in I.1.3's order; `inspect` input |
| Workspace | required (`agent.py:243`) | optional; separate `archive` binding |
| Model source | fixed at creation (`agent.py:33`, `discovery.py:89`) | a binding; `configure` may replace it |
| Authority over the Agent | every end served; only `unresolved` checked (`agent.py:105`) | rights per end; `narrow`; admin end |
| Tool table | recomputed from descriptions each time (`harness.py:228`) | `tools` with revisions; `tool_changed`, `tool_withdrawn` |
| MCP, Interaction | special code (`harness.py:179`, `tools.py:96`, `:98`, `:161`, `:280`) | a listing binding with a `ListingRule`; Interaction a binding |
| Standard tools | from Registry `operations` (`harness.py:228-240`) | the service's published offer |
| Approval | by tool name; free-text answer; plan binds names (`harness.py:63`, `tools.py:241-244`) | I.6.2 |
| Helpers | one-shot, a Registry made per child (`children.py:105-127`) | Agents driven by their Part I; bindings passed by `task`/`configure`; long-lived and parallel |
| Sandbox | one per session (`provider.py:186-197`) | one per Agent, made and attached through binding state; re-attached on a switch |
| Steer, configure, inspect, instruct | `unknown_op` | operations |
| Repeats | served again after the answer (no record) | `records` until `release` |
| `Stop` | no handler (`agent.py:98-112`) | taken from a `manage` end; `ended` with `leftovers` |
| Unknown-effect shape | `uncertain`, `more: int` (`effects.py:133-137`) | `unknown`, `resolvers`, `more: bool` |
| Credentials | `acquireCredential {resource}` (`tools.py:203`) | `{resource, scope}`; `resolveAuthorization` |
| Compaction | in `tend` in any phase (`context.py:77`) | the `COMPACT` state |
| Turn status | text only (`agent.py:327`) | `status` and `reason` |
| A helper silent on `close` | the parent waits for ever, unseen (`agent.py:346`, `children.py:38`) | 3 sends, then given up and its end handed over (W1, A4) |
| Ending with unsettled entries | resolver ends given back to the Tool, then ends | handed to the heir or the designated party (`handover`); otherwise the Agent does not end (C13, C14, B4) |
| Disabling one Skill | only the whole `skills` feature | `disabled_skills` (E1) |
| Plan approval | binds names for the turn (`tools.py:242-244`) | only by the Model's `agent__plan`, steps with ranges (E3) |

**Gaps found in the code** (each with its row or step above):
- Any end that can send may `message`, `stop` or `close` the Agent (`agent.py:98`).
- The tool table is rebuilt when the Model's answer is read (`agent.py:214`): a schema changed during the inference is
  applied silently.
- Approval is matched by tool name and read from free text; the input approved is not checked again before sending
  (`harness.py:63`, `tools.py:241`).
- MCP and Interaction have code paths of their own (`tools.py:96`, `:98`, `harness.py:179`).
- Archive and working files share one binding (`context.py:59`).
- Helpers receive every MCP service as a plain duplicate (`harness.py:199`).
- Discovery answers carry no generation (`discovery.py:134`): an older listing overwrites a newer one.
- The unknown-effect field is `uncertain` with a count in `more` (`effects.py:133-137`).
- No `Stop` handler (`agent.py:98-112`), and helpers have no way to ask the user.
- **[new found]** `keyed.py:187-191` defers every well-formed message without a handler, with no condition: for the
  Agent a `Stop`, a `withdraw`, a `member` or a stray `leave` stays unread for ever and blocks closing that channel
  (H22–H25 consume them).
- **[new found]** `discovery.py:57-63` defers an `env` that is not the expected first one, with no condition (H27).
- **[new found]** A repeat after its answer is served as a new request: `keyed.py:161` checks only waiting jobs and
  the Agent keeps no record, so a repeated `task` runs twice, against README §1 (H3, `records`).
- **[new found]** An archive write that landed but was answered `uncertain` or lost is sent again and refused
  `exists`, which counts as `failed` (`context.py:70-75`); it is retried at every message (`agent.py:267-269`) and,
  since `summary_through ≤ archived_through`, compaction stops for good (H39).
- **[new found]** A refused cancel of a started command is dropped with no leftover (`tools.py:302-304`; H44).
- **[new found]** `CLOSING` waits for every child with nothing reported (`agent.py:346`, `children.py:38`); a child
  that never answers `close` keeps the parent alive invisibly (W1, decision A4).
- **[new found]** A Skill's index entry is never invalidated: a changed or deleted `SKILL.md` keeps its old
  description, and a loaded body has no version (`discovery.py:145-162`; II.5.10).
- **[new found]** `tend` sends from helpers called inside it in every phase (`agent.py:220-232`): discovery,
  compaction and child steps are decisions not visible in the state functions (II.5.1).

## II.10 Tests

**Implementation tests** (against Part II):
- every handler row H1–H49: guard, mutation, disposition; late, reordered and duplicate answers; every defer taken
  when its condition holds; no message left unread for ever; no reply to an answer or notice;
- every state function: each guard in priority order; each commit position with the Worker lost right after it, the
  outcome unchanged; the PREPARE activation table row by row; the closing table row by row;
- binding change (T6) with an open call, a `follows` offer, an approval, a helper and an owned Sandbox, in one commit
  while the call is open; the old call answered afterwards on the old binding;
- source generations: an older listing, Skill read or project read never overwrites a newer one; only due sources
  asked; Skills: locate, index, load, invalidate after a `files: changes` call, drop on a switch, exclude when off;
- context: `build_input` order and cuts; `inspect` input equal to the request sent (digest);
- races of II.5.14; Compact failure (T10); archive `exists` after an `uncertain`;
- approvals, unknown effects and helpers as I.6 and I.1.4 state; the four checks of `superseded`; `inspected` never
  claimed by the Agent; bounded state over 200 turns with repeated offers, switches and helpers;
- [28 December] W1 with a helper that never answers (T12): exactly 3 sends at the stated waits (a fake clock), then
  `GIVEN_UP`, leftover with `ep`, `give_back` returned; a `close` answer before the last answer inherited; the Worker
  lost before and after each W commit; no repeat sent twice from one deadline;
- B4 (T13, T14): heir gone → `handover` to the end holding `handover` (`"separate"`, `"creator"`), else nothing and no
  `ENDED`; with `handover: "none"` and an open `admin` end, nothing is sent to the admin end; `handover_end` sent once
  at creation with `"separate"`; `narrow` asking `handover` is `wider` and `configure` cannot set it; the last
  answer and a `handover` sent, their resolver ends transferred, their `records` entries written and their entries
  `given` in one commit (invariant 23), with the Worker lost before and after it; the heir's channel closed before that
  commit → the designated party in the same commit, no entry `given` to the gone heir; a resolver end
  is never given back to its Tool; a refused `resolver` keeps the binding, is asked again on W2's schedule, and
  `resolve` is served for it in CLOSING;
- B3, B5: a `once` task's answer never precedes the settlement or hand-over of its effects; `close` and `Stop` during
  a `task` put the resolvers in the `task`'s answer only;
- E1 (T16): `disabled_skills` from the next inference, never for one already sent; `skill_disabled`; a body unloaded;
  a Skill found later under a disabled name stays out;
- E3 (T15): `agent__plan` checks (`bad_plan` per reason, `plan_pending`), one `ask {kind: plan}`, approval only on
  `choice == "approve"`, calls compared before every send, no plan asked for a large input, a plan answer after the
  turn dropped;
- E4: `reserved_name` for an offered `agent__x` or `skill__load`, and for a listing with `prefix: "agent"`.

**Protocol conformance tests** (from Part I alone, outside the Agent): every operation's answers and refusals; rights
and `unbound`; repeats and `release`; `steer` never lost; `stop`, `close` and `Stop` with `ended` and `leftovers`; a
silent helper given up and its end received as `ep`; `handover_end` and `handover` to the designated party only, never
to the admin end; the
session-target mapping; a Tool and an MCP server written from their Part I offered and used with no Agent change; I.10
runs without Registry, Provider or Session.

**Isolation:** counterparts with other internal states and commit counts; a swapped Tool implementation gives equal
traces; each counterpart answers `refused`, `uncertain` or restarts mid-call; a helper reaches no file outside its
`prefix` through any binding it was given (Workspace, Auth, MCP with `none` and `narrow {tools}`, Interaction by
relay); `same` refused for a binding with a scope or credential.

## II.11 No SDK change

Checked against SDK `docs/spec/sdk.md` §4: handlers use only `ctx.state`, `ctx.via`, `ctx.owns`, `ctx.view` and
`ctx.defer` (H4, H16, each with its condition); state functions use `send`, `duplicate`, `transfer`, `close`, `commit`,
`enter`, `terminate`; several commits per activation are §4.2's; resting is §4.3's empty commit; dictionaries keyed by
`Endpoint` and `int` and sets are §4.6 types. The two time policies (W, II.5.1a) use the SDK's existing `RetryLater`
with deadlines in committed state; nothing else waits on time. The Agent takes no external inputs, so `@on_input` is
not used. The new notices (`admin_end`, `stale`, `ended`) are `entelia_std` message
types. **No SDK change is needed.**

## II.12 One Agent, five configurations

The same `std.agent`, with no code of its own per case; only bindings, features and settings differ:

| Configuration | Bindings | Features on | What happens |
|---|---|---|---|
| **Chat** | `model` | `compaction` (optionally `archive` with an `archive` binding) | PREPARE asks only `describe:model`; every round is INFER → answer |
| **Coding** | `model`, `workspace`, `provider:sandbox` (or `sandbox`), `interaction` | `workspace`, `instructions`, `skills`, `sandbox`, `compaction`, `archive`; `approval: ["sandbox__*", "workspace__write"]` | project instructions and Skills from the Workspace; a Sandbox made and attached at first need; approvals through Interaction; a switch re-attaches |
| **MCP automation** | `model`, `listing:<server>` (a `bound` server's derived end), `auth` | `listings`; `once` | a plain executor sends one `task`; the listing rule maps MCP's `list`; approved calls carry `expect`; unknown effects come back with resolvers |
| **Multi-subagent** | `model`, `workspace`, `provider:agents`, `interaction` | `helpers` (`relay` optional), `limits.helpers` > 1 | the Model starts parallel helpers with `agent__task`/`agent__start`, talks to long-lived ones with `agent__message`/`agent__steer`, and closes them; each helper is this same Agent |
| **Edge** | `model` (a local Model), optionally `workspace` (a local Workspace) | `workspace`, `compaction`; no `archive`, `registry`, `provider` or `interaction` | small limits; no approvals asked (calls needing one are refused `not_approved: no one to ask`); runs with no Session, Registry or Provider (I.10) |

---

## Open questions

Settled on 26, 27 and 28 December and now contract text: see `open-questions.md` and the decisions cited in Part I
(28 December: A4 in I.8.2 and W1; B3 in I.4.1 `task`; B4 in I.8.2, C13, C14; B5 in I.8.2; E1 in I.1.2; E2 in I.8.4;
E3 in I.6.2 and II.5.15; E4 in I.1.4 and I.3.2).

Raised by applying them and settled by the owner on 26 December (`open-questions.md`, "Owner decisions of 26 December
(final)"): the names `agent__plan` (an official General Agent tool, not SEL protocol, like `skill__load`), `handover`
(the notice, the creation parameter, the right and the handover end), `reserved_name`, `disabled_skills`,
`skill_disabled`, `plan_pending`, `bad_plan` and `leftovers[].ep` are approved; the policy numbers are approved as
committed defaults (`settings.timing`): a helper's `close` waits 10 s, 30 s, 60 s, a refused `resolver` 60 s doubling
to at most 1 h; the hand-over of unsettled duties goes only to a designated party (I.8.2). This contract is final for
implementation.
