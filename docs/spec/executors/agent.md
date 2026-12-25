# The general Agent as a SEL executor

**Status: first design, before implementation.** It builds on the shared contract (`README.md`) and on the master plan
(Part C, sections 5.5, 6, 7, 10, 12). **[now]** is the code at `entelia-sel` `2534320` (`packages/agent/src/entelia_agent`,
cited as `agent.py:N`, `tools.py:N` and so on). **[new]** is proposed. `docs/spec/agent.md` describes today's Agent and
stays as the record of what was built. This file says what the Agent becomes and how a caller uses it. Formal and the
Engine are not changed. Revised 26 and 27 December with the owner's decisions (`open-questions.md`, top).

---

# Part I: public contract

## I.1 Purpose and boundary

- **What it is.** `std.agent` holds one conversation. It asks a Model what to do, calls the tools it was given, and
  answers each request with a final text. It is an ordinary executor: state, handlers, transitions.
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
    executor, offered like any other.

## I.2 Ends and authority

### I.2.1 Ends to the Agent

| End | How one gets it | What it carries |
|---|---|---|
| **Owner end** | Kept by whoever created the Agent (a User Session, a parent Agent, a Provider's requester) | Every operation |
| **Narrowed end** [new] | `narrow {rights}` through an end that holds those rights; the new end comes in the `ok` | Only the operations named in `rights` |
| **Heir end** | The end that received the Agent's last answer | `unresolved`, in addition to its own rights |

- **Authority comes from the end, not from the request.** The Agent keeps a table from end to rights in its state.
- **A plain duplicate carries nothing** [new]. A duplicate made outside the Agent is not in the table: every request on it
  is `refused(unbound)`. [now] every end that can send is served (`agent.py:98`).
- **A narrowed end lacking a right** gets `refused(not_permitted)` for that operation (README §6).
- **`narrow` never widens.** The rights asked must be a subset of the asking end's rights.

| Right | Operations |
|---|---|
| `converse` | `task`, `message`, `steer`, `stop`, `refresh` |
| `configure` | `configure` |
| `observe` | `inspect` |
| `offer` | `offer_tool`, `withdraw_tool` (own offers only) |
| `settle` | `resolve` |
| `manage` | `close`, `narrow`; the `Stop` notice |
| `admin` | `instruct` (system instructions) |
| `relay` | `ask` (a helper's question to its parent, I.7) |

The owner end holds the first six. `admin` comes from the creation parameter `admin` [new]:
- `false` (the default): no end holds it; the system instructions are those of creation.
- `true`: the owner end also holds it, for a creator that is itself the administrator (a plain executor, I.8).
- `"separate"`: the owner end does **not** hold it. In its first commit the Agent makes one new end with only
  `admin` and transfers it to its creator in an `admin_end {end}` notice on the creation channel. The creator passes
  it on unused to whoever manages the Agent's system instructions. A User Session creates its Agents this way and
  hands the end to the managing party (`session.md` §3.4, "Administration"); the managing party calls `instruct`
  through it. User session rights and system administration are never held by one end.

The `admin` end cannot `narrow` (it lacks `manage`), and a plain duplicate of it carries nothing. `relay` is held
only by the end a parent makes for its own helper, and only when the parent gives its helpers one (I.7).

### I.2.2 Ends the Agent uses (bindings)

A binding is an end the Agent holds for one role. Only the Model is required.

| Binding | What it is for | Without it |
|---|---|---|
| `model` (**required**) | Inference, summaries, `describe` for limits (in the Model's own units, tokens) | The Agent refuses every `task` and `message`: `init_failed: no model` |
| `workspace` | File tools (the Workspace's published offer, I.3 "Standard bindings"), project instructions, Skills, the working directory | No file tools; only offered tools |
| `archive` | The full transcript, written before compaction drops text | Compaction loses the original text (chosen knowingly; `inspect` says so) |
| `registry` | Looking up services and reading their descriptions as tool candidates | Only bindings and offers given directly |
| `interaction` | Asking the user: approvals, consent, the Model's questions | A call that needs approval is `refused(not_approved: no one to ask)` |
| `auth` | Credential references for tools whose contract asks one (and the user's consent where Auth answers `ok {authorize}`); a derived end for a helper | Such a tool is `refused(no_credential)` |
| `provider:<name>` | Making a Sandbox, a helper Agent or a Model | No Sandbox of its own, no helpers |
| `sandbox` | Commands, through the Sandbox's own contract and published offer | No commands |
| `listing:<name>` | A tool listing source (an MCP server is one), with the listing rule it publishes or one the binder gives (I.3, "Listings") | Its tools are absent |
| `offer:<id>` | The end of one `offer_tool` | That offer's tools are absent |

- **Workspace and archive are separate bindings** [new]. Switching the working Workspace never moves the archive. [now]
  both use `tools["workspace"]` (`context.py:59`, `agent.py:243`).
- **Each binding is optional except `model`.** [now] a Workspace is required (`agent.py:243`, `docs/spec/agent.md` §4).
- **`model` comes at creation, or by a named `lookup` through the `registry` binding** before the first turn (as a
  session target, I.3) [now: `model_source`, `discovery.py:36`, `:89`].

## I.3 Operations

Every request is `call {key, req}` and is answered once with `ok`, `refused` or `uncertain` (README §1, §2). The Agent
itself never answers `uncertain` [new]: where an outside effect is unknown, it answers `ok` and names it (README §2 rule
5, §5). A repeat of the same key and request gets the recorded answer.

Shared types:

```
EndRef      = the reference of an end transferred in the same commit as the request
Unknown     = {call_id: str | null, what: {tool?: str, op?: str, request?: object}}    # README §5
Resolver    = {ep: EndRef, calls: [call_id]}            # transferred with the answer (README §5)
TurnResult  = {text: str,
               status: "completed" | "stopped" | "limit" | "failed",
               reason?: str,                              # why, when status is not completed
               truncated?: {chars: int, kept: int},
               unknown?: [Unknown], resolvers?: [Resolver],
               more?: bool}                               # present and true when the list was cut; the rest via `unresolved`
```

`unknown`, `resolvers` and `more` are exactly README §5's shape. [now] the field is named `uncertain` and `more` is a
count (`effects.py:133-137`).

### `task {text?, input?, bindings?, allow?}` (right `converse`)

- **Meaning:** a one-shot conversation. The Agent serves this one request and then closes. A helper Agent receives its
  work this way.
- `text?: str`, `input?: object`, at least one; together at most `message_chars` (`input` is shown to the Model as JSON
  after the text) [new: `input`; now `text` is required, `agent.py:128`]; `bindings?: {role: EndRef}` as in `configure`;
  `allow?: [str]` the only tool names it may show.
- **Result:** `ok TurnResult`. This is also its last answer: it carries resolvers for every unknown effect.
- **Refused:** `bad_request`, `too_long`, `busy`, `closed`, `init_failed: <why>`, `context_full`, `bad_binding`,
  `not_permitted`.
- **Composite rule:** `refused` only before any call went out. After that it is `ok` with `status` saying how it ended.
- **Repeat:** harmless (the recorded answer).

### `message {text?, input?}` (right `converse`)

- **Meaning:** one more user message in a long conversation (`text` and `input` as in `task`). Served one at a time, in
  the order accepted.
- **Result:** `ok TurnResult` (unknown effects named; resolvers come only with the last answer, to `close`).
- **Refused:** `bad_request`, `too_long`, `busy`, `closed`, `init_failed: <why>`, `context_full`, `not_permitted`.

### `steer {text?, input?, apply?}` (right `converse`) [new]

- **Meaning:** change the current turn without stopping it. `apply: "now"` drops an inference in flight and asks again
  with the guidance; `"next"` (the default when `apply` is absent) adds it to the next inference.
- **Never lost when racing the final answer.** Commit order decides: a `steer` accepted before the commit that
  answers the turn is applied in that turn. A final text from an inference that did not show it is not the answer; one
  more inference is made with the guidance. With no inference left, the turn ends `status: "limit"`, `reason:
  "steer_unapplied"`. A `steer` read after the answer's commit is `refused(no_turn)`.
- **Result:** `ok {applied: "now" | "next"}`.
- **Refused:** `no_turn` (nothing is running; send `message`), `too_long`, `closed`, `not_permitted`.
- **Repeat:** harmless. Effect class: none outside.

### `stop {}` (right `converse`)

- **Meaning:** end the current turn. Nothing new starts. Calls already sent are waited for; commands they started are
  cancelled through their own contract; unknown effects are reported.
- **Result:** `ok {stopped: bool}` at once; the stopped turn's own request is answered with `status: "stopped"`.
- **Refused:** `not_permitted` only.

### `configure {…}` (right `configure`) [new]

```
configure {
  user_instructions?: str | null,
  features?:  {feature: bool},                 # see I.4; "model" cannot be turned off
  approval?:  [str],                           # tool names or "<prefix>*" whose calls need the user's yes
  limits?:    {limit: int},                    # each up to its ceiling
  working_dir?: str,                           # relative to the working Workspace's scope root
  bindings?:  {role: EndRef | Listed | null},  # null: release that binding; Listed only for listing:<name> roles
  apply?:     "now" | "next"                   # for instruction changes during an inference; default "next"
}
```

- **Result:** `ok {revision: int, changed: [str], releasing: [role]}`. `releasing` lists bindings whose end goes back
  once their last call ends.
- **Refused:** `bad_request`, `unknown_feature`, `required` (turning `model` off, or releasing it with no new one),
  `above_ceiling`, `bad_binding` (an `EndRef` not transferred with the call), `closed`, `not_permitted`. A refused
  request changes nothing, and every end it carried is given back to the sender in the same commit.
- **A Workspace switch** is `bindings: {workspace: <new end>}` (I.5, "A binding changes").
- **A listing source** is bound as `bindings: {"listing:<name>": {end: EndRef, rule?: ListingRule}}` (see
  "Listings" below); without `rule` the source's published rule is used; `bad_binding` also covers a malformed one.
- **Settings are committed state.** Features, limits, `approval` and instructions are kept in the Agent's state from
  creation and `configure`; no Worker configuration changes what a request means.

### `instruct {system: str, apply?}` (right `admin`) [new]

- **Meaning:** replace the system instructions, at the next inference or, with `apply: "now"`, at once.
- **Result:** `ok {revision: int}`. **Refused:** `too_long`, `closed`, `not_permitted`.

### `inspect {parts?, limit?, cursor?}` (right `observe`) [new]

- **Result:** a committed summary, never a live stream:
  `ok {progress, phase, turn?: {seq, status, calls, inferences, waiting_for: [str]}, features, bindings: [{role,
  revision, open_calls, releasing}], tools: [{name, source, revision: str, hidden}], sources: [{name, status,
  version}], work: [{cid, tool, status}], unknown: [Unknown], limits, archive: bool, next?: str}`.
- `progress` is `session-target/v1`'s shape (`session.md` §3.4): `{status: "idle" | "working" | "waiting" |
  "closing", summary: str (at most 2,048 characters, the last committed turn event), through: int (the transcript
  `next_seq`)}`. It is answered from committed state, never queued behind a turn. `sources` lists stale offers
  (I.5) with `status: "stale"`.
- Lists are cut in README §7's one form: `next` is present if and only if something was cut; pass it as `cursor`.
- **Refused:** `bad_request` (bad cursor), `not_permitted`. Effect class `read`.

### `offer_tool {offer}` (right `offer`) [new]

The end named in `offer.endpoint` is transferred with the call, in the same commit.

```
Offer = {
  source:    str,                 # the offerer's name for this line of offers
  revision:  int >= 1,            # 1 first; each change is the next number
  endpoint:  EndRef,              # the target endpoint
  delegation?: "none" | "same" | {narrow: {op: str, fields: object}},    # default "none"; see I.7
  follows?:  Role,                # the offer depends on this binding (e.g. a tool that reaches the Workspace)
  tools: [ToolEntry]              # 1 to 32
}
ToolEntry = {
  name:          str,             # ^[A-Za-z0-9_-]{1,64}$, what the Model sees
  description:   str,             # at most 2 KiB
  operation:     str,             # the req.op sent to the endpoint
  fixed?:        object,          # fields sent with every call
  input_field?:  str,             # the Model's input goes under this field; absent: merged into req
  input_schema:  JSON Schema of type object,
  answer:        "result" | "content",
  effect_group?: str,             # operations that are one effect for the same input
  stop?:         {op: str, field: str},      # how something a call starts is stopped
  credential?:   {resource: str, scope?: str, field: str},  # a credential reference for (resource, scope) is put in this field
  paths?:        [str],           # input fields that are paths: resolved against the working directory
  files?:        "none" | "changes",         # whether a call may change files of the working Workspace
  revision?:     str,             # the Tool's own revision of this operation: describe.ops[op].revision (README §6)
  expect_field?: str,             # the request field that carries `revision` on an approved call (for MCP, "expect")
  any_fields?:   {field: reason}  # fields the operation's specification lets a plan range leave open (I.5)
}
```

`Offer.revision` is the offerer's sequence number for its line of offers, used only to order changes; it is not a
tool revision. The **tool revision** the Agent shows (in `inspect`) and binds approvals to is a string:
`"<entry.revision or ->/<Agent's rev of the entry>"`, so a changed Tool and a changed offer both count as a change.

- **The contract states, for each tool:** the target endpoint (`endpoint`), the operation (`operation` with `fixed`),
  the input schema, the answer representation, and how it is stopped or credentialed. Nothing else about the service is
  assumed. There is no transformation language and no workflow in an entry: a tool that needs more is its own
  executor.
- **The Model's input never overrides the entry.** `op`, the `fixed` fields, the `credential` field, the
  `expect_field` and the `input_field` are set by the entry. An input that names any of them (when merged into `req`) is
  `refused(bad_request)` as the call's result, never silently replaced.
- **Answer representations:**
  - `result`: the `ok` value is shown to the Model as JSON, cut to `result_chars`.
  - `content`: the `ok` value is `{content: [part], error?: bool}`. Parts are shown in order. `error: true` is shown as a
    failure the tool reported (README §2 rule 1). A part type the Model cannot take is named, never dropped.
  - `refused` is shown with its reason; `uncertain` is shown with the fixed note that it may have happened and is not
    repeated.
- **An MCP server is no exception.** It is bound as a listing (below); MCP's own `list` answer is used unchanged.
- **Who may register and change:**
  - an end with right `offer` may offer, and may change or withdraw only offers with its own `source` made through
    that same end;
  - the Agent itself may register entries from a listing source or Registry description that its owner bound
    (I.4), as its own transition;
  - the Model never can. A tool name the Model writes grants nothing.
  - A name already held by another source is `refused(name_taken)`. Nothing is shadowed silently.
- **Result:** `ok {offer: str, revision: int, tools: [str]}`. The names are shown from the next inference.
- **Refused:** `bad_contract: <field>`, `not_transferred` (the end was not transferred with the call), `name_taken`,
  `stale_revision` (not the next revision of that source), `too_many_tools`, `feature_off` (the `tools` feature is off),
  `closed`, `not_permitted`. On every refusal the end is given back to the offerer over the channel it came on, in the
  commit of the refusal.
- **End ownership:** from the `ok`, the end is the Agent's. **One end per offer:** tools of one offer share it; separate
  offers keep separate ends. A new revision with a new endpoint replaces the old binding; the old end goes back to its
  service once no call uses it.
- **Repeat:** harmless. Effect class: none outside.

### Listings [new]

A `listing:<name>` binding is an end plus a **listing rule**: the one the source publishes (`describe.listing`), or
one the binder gives (the owner's `configure`, a creator's `bindings`, a Registry description's `listing` field),
which takes precedence. The rule says how the source's own list answer becomes `ToolEntry` items, so the source is
used as it is and the Agent has no code for any kind of source:

```
ListingRule = {
  list_op:     str,                        # the req.op that lists, e.g. "list"; paged by README §7 {limit?, cursor?} → next
  operation:   str,                        # the req.op of every call, e.g. "invoke"
  name_field:  str,                        # the listed tool's name goes into this request field, e.g. "operation"
  input_field?: str,                       # the Model's input goes under this field, e.g. "input"
  answer:      "result" | "content",
  credential?: {resource: str, scope?: str, field: str},  # put on list and on every call, e.g. {resource: <MCP describe.resource>, field: "cred"}
  expect_field?: str,                      # where an approved call carries the listed item's revision, e.g. "expect"
  delegation?: "none" | "same" | {narrow: {op, fields}},   # as in Offer; default "none"
  prefix?:     str                         # Model-visible names are "<prefix>__<listed name>"; default "<name>"
}
```

- Each listed item `{name, description, input_schema, digest?}` becomes a `ToolEntry` with `operation`,
  `fixed: {<name_field>: <listed name>}`, `input_field`, `answer`, `credential`, `expect_field` from the rule, and
  `revision` from the item's own revision field (for MCP, its per-tool `digest`, `mcp.md` §3.1).
- For an MCP server the published rule is `{list_op: "list", operation: "invoke", name_field: "operation",
  input_field: "input", expect_field: "expect", answer: "content", credential: {resource: <describe.resource, default
  "mcp">, field: "cred"}}` (`mcp.md` §3.3).
- **`expect` by default on approved calls** [new, decision B3 of 27 December]. When an entry has `expect_field` and a
  call to it needs approval, the Agent puts in that field the revision the approval was given for (the item's
  `revision`, which the approval's tool revision contains). The source then refuses the call if the tool changed
  (`tool_changed`, shown to the Model like the Agent's own `tool_changed`); the approval is not used. The check has
  the source's stated limits: for MCP it is not atomic, one listing made just before the call (`mcp.md` §3.2). For a
  server whose tools are guaranteed not to change (`tools_fixed`), MCP checks the field against its fixed digests
  and lists nothing again, so the Agent sends it the same way at no extra cost. A call that needs no approval is sent
  without it.
- Entries are registered by the Agent's own transition, as source `listing:<name>`, with the same checks as an offer
  (`name_taken` and `bad_contract` items are listed in `inspect`, never shown). The registered call data is kept in
  the Agent's state (`ToolRec`), so every Worker sends the same request.

### Standard bindings: no hand-written mapping [new]

A developer using the standard Agent writes no `ToolEntry` or `ListingRule` for a Workspace, a Sandbox or an MCP
server. **The service publishes its own default offer**, as part of its contract: the Workspace and the Sandbox in
`describe.offer` (`{tools: [ToolEntry]}`, the same document a Registry description or a session's `descs` may
carry), an MCP server in `describe.listing` (above). When the `workspace`, `sandbox` or a `listing:<name>` role is
bound, the Agent reads it once and registers it against that binding's end, as source `binding:<role>`; a new end
for the role means reading it again (I.5). An explicit `offer_tool` or rule replaces the published one. For a service
that publishes none, an optional SEL helper (`entelia_std`) builds the document as data; the Agent never has
service-specific tool code. **An MCP server with `ends: bound`** (`mcp.md` §2) is never bound from a Registry
`lookup`, whose plain duplicate carries nothing: whoever binds the Agent passes an end that server made by `derive`
or `narrow {tools}` (a User Session through `tools.<name>`, `session.md` §3.4).

### `withdraw_tool {source, names?}` (right `offer`) [new]

- **Meaning:** the named tools (all of that source's, without `names`) are hidden from the commit of the `ok` on. A
  later call to one is refused `tool_withdrawn`. Calls already sent finish and are settled as usual.
- **Result:** `ok {withdrawn: [str], open_calls: int}`.
- **End return:** when no tool and no open call uses the offer's end, the Agent gives it back to its service (README
  §6).
- **Refused:** `unknown_offer` (no such source from this end), `not_permitted`.

### `refresh {}` (right `converse`)

- **Meaning:** read the listings, Registry descriptions and Skill index again before the next turn.
- **Result:** `ok {tools: [str], skills: [str], services: [str], cut?: true}`: at most 256 names each; `cut` iff
  one was cut, and `inspect` pages the rest (README §7).
- **Refused:** `closed`, `stopped` (a `stop` arrived first), `not_permitted`. Effect class `read`.

### `resolve {call_id, disposition, evidence?, note?, by, under?}` (right `settle`)

- **Meaning:** a person says what became of an unknown effect: `disposition` is `happened` or `not_happened`, with
  evidence about that call (README §5, "Three things are kept apart"). It says nothing about whether sending again is
  safe. `by` is the person; `under` (`"principal"` or `"delegation"`, as a User Session sends it) is recorded with the
  decision and not otherwise interpreted.
- **Result:** `ok {resolved: call_id}`. The first decision recorded is final.
- **Refused:** `bad_request`, `unknown_effect`, `already_resolved`, `closed`, `not_permitted`, or the Tool's own refusal of
  the evidence.

### `unresolved {}` (heir end only: the end that received the last answer or the `ended` notice)

- **Result:** `ok {unknown, resolvers, more?}`: the rest of what did not fit in the last answer, in README §5's shape.
- **Refused:** `not_yours`.

### `narrow {rights}` (right `manage`) [new]

- **Result:** `ok {end: EndRef}`, a new end to the Agent with exactly `rights`, transferred in the same commit.
- **Refused:** `bad_request`, `wider` (a right the asking end lacks), `closed`, `not_permitted`.

### `close {}` (right `manage`)

- **Meaning:** stop the turn, refuse what is queued, wait for every call sent, give every end back, end.
- **Result:** answered last: `ok {unknown?, resolvers?, more?, leftovers?}` (`leftovers` as for `Stop`, below).
- **Refused:** `closing` (a second `close`), `not_permitted`.

### Ending words (README §6)

The Agent accepts `stop` (ends the current turn, keeps the Agent) and `close` (ends the Agent and hands over its duties:
open calls are waited for, resolvers go with the last answer, every end goes back). It has no `dispose`: it owns no
resource for a caller.

**The `Stop` notice [new; now no handler in `agent.py`].** From an end with `manage`, `Stop` asks the Agent to end
(Formal: a request, never a forced kill). It is taken as a `close` with no requester: the turn stops, queued work is
refused `closed`, calls already sent are still waited for, every end goes back. That `Stop` was read and that the
Agent ended are two facts: it ends only when nothing it sent is open. What `close` would have answered goes in a
`ended {unknown?, resolvers?, more?, leftovers}` notice to the end `Stop` came on, transferring the resolvers (the
rest by `unresolved` on that end). `leftovers: [{what, out}]` names what was not cleaned up: an owned Sandbox whose
`dispose` was not `ok`, a started command whose cancel was not `ok`, a helper that did not end. A `Stop` from an end
without `manage` is a stray (counted); during `CLOSING` it changes nothing.

### As a session target (`session-target/v1`) [new]

The Agent meets `session.md` §3.4 with no adapter. What a User Session sends maps to the Agent's own contract:

| `U` sends | The Agent takes it as |
|---|---|
| `env` (an end to the session's Registry) | the `registry` binding; the `model` binding (and any other role the creation parameters name, such as `interaction`, `auth`, `provider:<name>`) is then obtained by a named `lookup` through it before the first turn, so `model` is not needed at creation in this case |
| `tools.<name>` (derived ends) | the binding of the role `<name>` (`workspace`, `auth`, …); its tool entries, if any, from `descs.<name>` (I.3, "Listings") |
| `once: true` | task mode: the conversation is the one `task` and the Agent closes after answering it |
| `home`, `descs`, `stream` | the archive location, the services' descriptions, the stream reference for inference deltas |
| the target's `init` | creation parameters (system instructions, features, limits, `approval`); `admin: "separate"` when `U` has a managing party (I.2.1) |
| (Agent → `U`) `admin_end {end}` | the separate `admin` end, which `U` passes unused to the managing party (`session.md` §3.4, "Administration") |
| `task`, `message`, `steer` with `{text?, input?}` | as I.3; `steer` without `apply` is `"next"` |
| `configure {settings}` | `configure` with the fields of `settings`; only the user-settable fields (`user_instructions`, `features`, `approval`, `limits`, `working_dir`, `apply`). `bindings` inside `settings` is `refused(bad_request)`: bindings come only from `U`'s creation and from the owner end. `U`'s owner end never holds `admin`: no user request reaches `instruct` |
| `inspect {}` | as I.3; the answer includes `progress` |
| `resolve {…, by, under}` | as I.3; `under` accepted |
| `stop`, `close`, `refresh`, `unresolved` | as I.3 |
| the `Stop` notice (on the spawn channel, which holds `manage`) | as I.3, "Ending words" |

- A missing `model` after the lookups makes every `task` and `message` `refused(init_failed: no model)`, as without
  the binding.
- The Agent answers every `session-target/v1` operation it does not have with `refused(unknown_op)`.

## I.4 Capabilities

`inspect` reports what is on. **Features** [new] are switches, each separate from who supplies it:

| Feature | Needs binding | What it adds |
|---|---|---|
| `workspace` | `workspace` | Project instructions; working directory; file tools from the Workspace's published offer (I.3) |
| `instructions` | `workspace` for project files | System, user and project instructions |
| `skills` | `workspace` or a Skills executor | The Skill index; bodies on request |
| `tools` | offers, `registry` | Offered tools and Registry candidates |
| `listings` | `listing:<name>` | Tools read from listing sources through their listing rule (C.7 calls this "MCP") |
| `sandbox` | `sandbox` or a `provider` | Commands; a Sandbox of its own on first need |
| `helpers` | a `provider` for Agents | Delegating a task to a helper Agent |
| `relay` | `helpers` and `interaction` | Helpers may ask the user through the parent (I.7); off by default |
| `archive` | `archive` | The full transcript kept outside state |
| `compaction` | `model` | Old conversation replaced by a summary |

- Only the Model is required. Each feature may be turned on or off while the Agent runs (I.5).
- **What may differ by binding:** the Model's limits (from its `describe`), the tools a listing gives, whether the
  Workspace reports versions. The Agent reads them; it does not assume them.

## I.5 Guarantees and limits

- **One turn at a time.** `message` and `task` are served in the order accepted. `stop`, `steer`, `inspect`,
  `configure`, `instruct`, `offer_tool`, `withdraw_tool` and `Stop` are served while a turn runs.
- **Changes take effect at defined points.**
  - A tool offered or withdrawn: from the commit of its `ok`. An inference already sent keeps what it showed; a call it
    returns to a changed tool is refused `tool_changed` and the Model is asked again with the new schema; a call to a
    withdrawn one is refused `tool_withdrawn`.
  - Instructions: at the next inference, or at once with `apply: "now"`.
  - A feature turned off: no new request for it from that commit; open calls finish and are settled; its tools and text
    leave the next context.
- **A binding changes in one commit, with everything that depends on it** [new]. When a role gets a new end (or is
  released), the same commit:
  1. raises the binding's `rev`, so every tool revision of that role changes and the old end is `releasing` (it goes
     back after its last call; answers on it are shown `late`);
  2. hides the tools registered from the role's published offer and reads the new end's offer before the next
     inference;
  3. marks every offer with `follows: <role>` **stale**: its tools are hidden and the offerer is told by a `stale
     {source, role, rev}` notice on its own channel; the offer comes back only with a new revision from the offerer
     (or is withdrawn);
  4. marks stale every context source the role supplies (project instructions, Skills, files read);
  5. drops every approval bound to the old binding (an approval names `"<role>#<rev>"`, so none could match again);
  6. refuses unsent work on the old end `tool_changed`; work already sent finishes and is settled as usual.

  A **Workspace switch** additionally resets the working directory, closes helpers made with ends of the old
  Workspace (their answers shown `late`), and disposes of a Sandbox the Agent made for it once its commands have ended
  (one Sandbox per Agent and Workspace; installed packages are not kept). A Sandbox that was bound to the Agent, not
  made by it, is not disposed of: its tools are hidden as in step 3 until the owner binds a Sandbox again.
- **Nothing is dropped silently.** If instructions and tools alone do not fit the Model's limit, the turn ends with
  that reason.
- **Never compacted:** instructions, bindings, approvals, open work, unknown effects, the list of loaded Skills.
- **Limits** (defaults from `harness.LIMITS`, `harness.py:21`; each has a ceiling, `harness.py:136`): tool calls per
  turn 32, inferences per turn 40, calls in parallel 4, inbox 8, unknown effects kept 64, helpers 2, helper depth 1;
  [new] offers 16, tools 128, sources 64. At a limit, the new request is refused; nothing held is forgotten.
- **State is bounded** (`bounds.state`). The transcript leaves state when archived and summarized.
- **Approvals bind to what they approve** [new], with Interaction's fields (`interaction.md` §3.5, README §6):
  - `binding` (`"<role>#<binding rev>"`), `operation`, `revision` (the tool revision string of I.3, so a changed offer
    or a changed Tool both ask again), `scope` (the authority of the binding's end, including its principal, as its
    service states it, or `null`; for an entry with `credential`, also the credential's `{principal, resource,
    scope}`, so a reference for another principal or scope is not covered);
  - `input_digest`: `sha256:` + hex of the JCS form of the **whole request actually sent**, exactly as README §6
    says: every field (`op`, the `fixed` fields, the input, the `expect_field`) after `paths` are mapped. The only
    field left out is the credential reference, which is obtained after the approval and may be renewed; its
    principal, resource and scope are bound through `scope`;
  - `expires {uses, until?}`: a number of calls (default 1) and, optionally, `"turn:<seq>"`. There is no expiry by time
    until a committed time input exists.

  Which calls need approval is the owner's `approval` list. Only `choice == "approve"` is a yes; `deny`, any other
  choice, `refused` and `uncertain` are no. Before a call is sent, the Agent re-checks every bound field against the
  request it is about to send; any difference means asking again.
- **A cut input is never approved** [decision B2 of 27 December]. The Agent always sends Interaction the whole
  request (`input`, never `cut`), and Interaction admits `approve` only from a person shown all of it
  (`interaction.md` §3.5). A request too large for one question (`too_long`) cannot be approved by digest: it is
  covered only by a plan step whose `range` contains it, or the call is `refused(not_approved: too_long)` as its
  result.
- **Plan approvals carry an explicit input range** [new]. A plan step (`kind: plan`) names `binding`, `operation`,
  `revision`, `scope` and `range` instead of `input_digest`. `range` names **every** field of the request to be sent
  (except `op`, the credential reference and the `expect_field`, which `revision` fixes) with one of `{is: value}`,
  `{one_of: [value]}` (≤ 16) or `{under: path}` (a mapped path field). The person sees each one
  (`interaction.md` §3.5). A request with a field the range does not name, or outside it, is not covered and is
  asked again. A plan step lasts `expires {uses, until: "turn:<seq>"}`, both shown.
- **No open field by default** [decision B1 of 27 December]. A range never leaves a field open unless the entry's
  `any_fields` names that field, with the reason its operation's specification gives (from the service's published
  offer or the offerer's contract). Only then may the step use `{any: <reason>}` for it, shown with the reason.
  Repeat safety is never such a reason, and the Agent refuses an offer or published entry whose `any_fields` gives
  none (`bad_contract: any_fields`).
- **Budgets are in the Model's units** [new]: the request is filled up to the Model's `describe` `context_tokens` less
  `output_tokens` (`model.md` §3.2), estimated per text; `limits.request_chars` is used only when `describe` gives
  `null`. Character limits (`message_chars`, `result_chars`) bound only what one message or result may be.
- **The Agent manages only its own task budget** [decision C8 of 27 December]: the per-turn limits and the context
  fill, both above. Spending across Agents is the Provider's and the Model backend's policy (`model.md`); the Agent
  keeps no per-end Model limit and no budget of another executor, and the SDK has no budget system. A helper's
  budget is its own Agent's, under the same rule.
- **Unknown effects and sending again** [new: README §5, "Three things are kept apart"].
  - The Agent never sends a call again by itself. An `uncertain` answer is recorded as an unsettled entry and shown to
    the Model as "may have happened; not repeated".
  - A later call with the same effect digest is `refused(uncertain_not_repeated)` while the entry is unsettled, unless
    both hold: the Tool's `describe.effects.repeat_safe` names the operation, and the Tool's `check_effect` has
    reported the first call **fenced** (`fenced` not `null`, `tool.md` §3.2). Then it is sent under a new key; the
    first entry stays.
  - An entry is closed only by evidence about that call (the Tool's `reconcile` or `check_effect`, or a person's
    `resolve`), or by `superseded` under all of README §5's conditions. A passed deadline, a gone process or a later
    success alone closes nothing.
  - **`inspected`, as the Agent uses it** [decision A1 of 27 December]: the Agent never claims an inspection of its
    own. What the Model saw (a file that looks unchanged, a listing) is not evidence that decides a call's effect. A
    person's `resolve {disposition: not_happened, evidence}` is passed to the Tool's `check_effect`, which allows it
    with basis `inspected` only while the call is fenced and only if the evidence decides the effect by the
    operation's own rule; otherwise the Tool's refusal (`may_still_complete`, `evidence_required`, …) is the answer.
  - **`superseded`, as the Agent uses it** [decision A2 of 27 December]: the Agent asks `check_effect {disposition:
    superseded, by}` through the entry's resolver only when **all** hold: (1) the Tool reported the first call fenced;
    (2) the later call went to the **same end**: the same binding at the same binding `rev` (after a binding change
    the new end's calls never supersede the old end's), with the same `scope` and the same request (equal
    `input_digest`); (3) the operation is in the Tool's `describe.effects.supersedable`; (4) the later call's result
    is `ok` and not a reported failure (`error: true`, a non-zero exit, a partial result). The Tool judges (4) by the
    operation's rule and may still answer `not_superseding`; then the entry stays. On `allowed`, the Agent records
    it with `record_resolution` (`tool.md` §3.2). `superseded` says the effect is covered, not that the first call
    did not happen.
  - At the bound (64 unsettled), new calls that may have an effect are refused `unresolved_effects`; nothing is
    forgotten.
- **Lifetime and clean-up** [new]. What leaves state, and when; nothing in flight, pending or owed leaves:
  - answered requests: on the caller's `release` (README §1);
  - transcript events: once archived (or, with `archive` off, knowingly) and summarized;
  - unsettled entries: only once settled and told, or handed over with their resolvers;
  - approvals: when their uses or their turn are used up, or their binding changes;
  - withdrawn or replaced offers and released bindings: once their end has gone back;
  - helpers: when they have ended and their resolvers have been taken;
  - files read: when stale, or beyond the newest `files_kept` (default 256).

  The Agent itself ends after a `task`'s answer, after `close`, or after `Stop`, each only once nothing it sent is open.
- **Trust boundaries.** Kept by the Agent's own code (its Worker is trusted for them): approvals and their re-check,
  the `allow` list, which tools are shown, `delegation`, helper limits, the "never overridden" rule above. Kept by the
  services: a Workspace end's scope (by the Workspace), a narrowed MCP end's tool list (by MCP), a credential's scope
  (by Auth). Kept by **nobody in the system**: what an MCP tool or other outside program reaches once called; the
  Agent claims no isolation for it.

## I.6 Failure and recovery, as the caller sees it

| Answer | What to do |
|---|---|
| `ok` with `status: completed` | Done |
| `ok` with `status: stopped`, `limit` or `failed` | The turn ended early; `reason` says why. Effects listed in `unknown` may have happened |
| `ok` with `unknown` | Settle each with `resolve`, or pass the `resolvers` on. Do not repeat the work before it is settled |
| `refused(busy)` | Nothing was done. Send again later under a new key |
| `refused(init_failed: …)` | The Model binding failed. `configure` a new `model` binding, or `close` |
| `refused(not_permitted)` | The end lacks the right. Ask the owner for a narrowed end |
| `refused(unbound)` | The end is a plain duplicate and carries nothing. Use an end the Agent made (`narrow`) |
| `refused` on `offer_tool` | Nothing was registered; the end came back to you |
| `stale` notice (offerer) | The binding your offer follows changed; send a new revision bound to the new end, or withdraw |
| `ended` notice (after `Stop`) | Settle or pass on `unknown`; report `leftovers` to whoever owns those resources |
| no answer yet | Not a failure. The Agent holds no Worker while it waits |

A Worker lost at any point changes nothing a caller sees: the next Worker continues from the last commit.

## I.7 Endpoint rules

- **Ends the Agent receives** come with `task`, `configure` or `offer_tool`, transferred in the same commit, or from
  `lookup` and `prov` answers it asked for.
- **Ends it gives back.** Each binding's end goes back to its service when the binding is released and no call uses it.
  A refused `configure` or `offer_tool` gives its ends back to the sender. At its end the Agent owns nothing.
- **Ends it passes on.** Only resolvers, with its answers; and to a helper, only what each binding's `delegation`
  allows:
  - `none` (default): no end to it is made for a helper;
  - `{narrow: {op, fields}}`: the Agent asks the service for a narrower end (`narrow` on a Workspace, `derive` on Auth,
    `narrow {tools}` on MCP) and passes only that. Narrowing limits what the service's own contract limits: for MCP,
    which tools, not what those tools reach;
  - `same`: the helper gets a duplicate, **only under strict conditions**, all checked when the binding or offer is
    accepted (`bad_contract: delegation` otherwise): (1) the service's published contract says a duplicate carries
    exactly the rights of the end duplicated, never more (a duplicate of a narrowed end keeps its narrowing); (2) the
    end carries no authority of the parent's own: no Workspace or Sandbox scope, no credential reference;
    (3) whoever binds it states it, and `inspect` shows it. The Model binding meets them; an MCP binding with a
    credential does not.
- **Helpers** [new as a contract; Sandbox route closed now]: a helper never receives the parent's Sandbox or
  Interaction end. It gets the Model, a narrowed Workspace end, a derived Auth end, and any binding whose
  `delegation` allows it. A helper that must run commands gets its own Sandbox, bound to its narrowed Workspace end.
- **Helpers may ask through the parent** [new; optional, not the common path]. A helper gets no `interaction`
  binding by default: its calls that need approval are `refused(not_approved: no one to ask)`, and work that needs
  the user's decisions stays with the parent. Only with the `relay` feature on (I.4) is the helper's `interaction`
  binding an end to the parent Agent with only the `relay` right, for an occasional question. The parent takes the
  helper's `ask` (Interaction's request, unchanged), sends it through its own
  `interaction` end with `tool` prefixed `"<helper>/"`, and answers the helper with Interaction's answer unchanged.
  The parent approves nothing itself; the helper checks its own approvals. A relayed `ask` is withdrawn when the
  helper withdraws it or ends; at most `parallel_calls` are open per helper. Without an `interaction` binding the
  parent answers `refused(unavailable)`, which the helper takes as no.

## I.8 Use with no Session, Registry or Provider

A plain executor creates an Agent with a Model end only, offers it one tool, and gives it a task:

```python
@state
def serve(self, ctx):
    s = ctx.state
    if s.agent is None:
        model = ctx.duplicate(s.model)                      # an end to a Model the caller holds
        s.agent = ctx.spawn("std.agent", lambda me: {"bindings": {"model": P.ref(model)}})
        ctx.transfer(model, via=s.agent)
        counter = ctx.duplicate(s.counter)                  # our own word-count executor
        ctx.transfer(counter, via=s.agent)
        self.call(ctx, s.agent, {"op": "offer_tool", "offer": {
            "source": "wc", "revision": 1, "endpoint": P.ref(counter),
            "tools": [{"name": "count_words", "description": "Count words in a text.",
                       "operation": "count", "input_schema": {"type": "object",
                       "properties": {"text": {"type": "string"}}, "required": ["text"]},
                       "answer": "result"}]}}, "offer")
        self.call(ctx, s.agent, {"op": "task", "text": "How many words are in 'to be or not to be'?"}, "task")
    self.tend(ctx)
```

The caller handles three answers to `task`: `ok` with a `status`, `refused` (nothing was done), and names in `unknown`
(here none, since `count` only reads).

---

# Part II: internal design

## II.1 State

`AgentState` extends `ServiceState` (`keyed.py:53`: `calls`, `answers`, `links`, `next_key`, `strays`).

### II.1.1 Fields

| Field | Type | Meaning and invariant |
|---|---|---|
| `phase` | `Phase` | `IDLE PREPARE INFER ACT COMPACT CLOSING ENDED` |
| `rights` | `dict[Endpoint, set[Right]]` | Ends to the Agent and their rights. The creation end has the six use rights, and `admin` only with `admin: true`. Only `narrow`, the separate `admin` end (`admin: "separate"`, made in the first commit) and a helper's `relay` end add an entry. No end holds both `admin` and a use right unless `admin: true` |
| `features` | `dict[Feature, bool]` | `model` always true |
| `bindings` | `dict[Role, Binding]` | One end per role; a `listing:<name>` binding also holds its `ListingRule` |
| `instructions` | `{system: Text, user: Text, apply_now: bool}` | `Text = {text: str, rev: int}`. `system` from the creation parameters and `instruct` only |
| `sources` | `dict[str, Source]` | What the context is built from (II.1.3) |
| `offers` | `dict[str, Offer]` | By offer id `o<n>` |
| `tools` | `dict[str, ToolRec]` | By name; names unique |
| `approval` | `list[str]` | The owner's names and `<prefix>*` |
| `approvals` | `list[Approval]` | Granted, with a use left, their turn current and their binding rev current |
| `relayed` | `dict[str, Relay]` | Helpers' asks sent on through `interaction`: `{helper, key, ask_key}` |
| `settings` | as `harness.LIMITS` and features | Committed at creation and by `configure`; never read from Worker configuration |
| `inbox` | `list[Job]` | `message`, `task`, `refresh`, in order; at most `limits.inbox` |
| `turn` | `Turn \| None` | Exists exactly in `PREPARE INFER ACT COMPACT` while serving a message or task |
| `inference` | `Inference \| None` | The one inference in flight; exists exactly in `INFER` |
| `work` | `dict[str, Work]` | The Model's calls of this turn and earlier ones still open |
| `started` | `list[Started]` | Things calls started that must be stopped [now `state.py:113`] |
| `helpers` | `dict[str, Child]` | [now `children`, `state.py:131`] |
| `working_dir` | `dict[Role, str]` | Per Workspace binding; grants nothing |
| `files_read` | `dict[str, FileSeen]` | By full path: `{binding_rev, version, stale}` |
| `events`, `next_seq`, `summary`, `summary_through`, `archived_through`, `archive_head` | as [now] `state.py:202–207` | The transcript window |
| `compaction` | `Compaction \| None` | Exists exactly in `COMPACT` |
| `uncertain`, `settled`, `heir`, `askers`, `closer` | as [now] `state.py:197–219` | Unknown effects and the last answer |
| `revision` | `int` | Raised by every `configure` that changes something |

### II.1.2 Records

```
Binding   = {end: Endpoint, rev: int, open: int, owned: bool, releasing: bool,
             delegation: "none" | "same" | {narrow: {op, fields}}, offer: str | None}
             # rev: raised when the role gets a new end. open: calls outstanding on it.
             # owned: the Agent made the resource behind it (a provisioned Sandbox): disposed of before giving back.
Offer     = {via: Endpoint, source: str, revision: int, role: Role, tools: [str], follows: Role | None,
             stale: int | None}     # stale: the followed binding's rev that made it stale; tools hidden
ToolRec   = {entry: ToolEntry, role: Role, rev: int, source: str, hidden: bool}
             # rev: raised whenever entry or role changes. hidden: withdrawn, or its feature off.
Inference = {id: int, turn: int, instr_rev: (int, int), shown: dict[str, (Role, int, int)], obsolete: bool}
             # shown: tool name -> (role, binding rev, tool rev) as sent
Turn      = {job: Job, seq: int, calls: int, inferences: int, stopped: bool, end: str | None,
             status: TurnStatus, steer: [str], steer_shown: int, once: bool}
             # steer_shown: how many of steer the last inference showed; a final text with fewer is not final
Work      = {cid: str, turn: int, tool: str, role: Role, binding_rev: int, tool_rev: int, req: dict,
             digest: str, input_digest: str, status: WorkStatus, approval: Approval | None, consents: int}
             # digest: the repeat guard of (role, operation, fixed, input) [now harness.py:482];
             # input_digest: "sha256:" + hex of JCS(the whole request sent, without only the credential reference), bound by approvals
WorkStatus = CHECKED | ASKING | APPROVED | CREDENTIAL | CONSENT | SENT
Approval  = {binding: str, operation: str, revision: str, input_digest: str | None, range: Range | None,
             scope: object | str | null, expires: {uses: int, until?: str}, used: int}
             # exactly one of input_digest (a single call) and range (a plan step, I.5)
Range     = {field: {is: v} | {one_of: [v]} | {under: path} | {any: reason}}
             # every field of the request but op, the credential reference and expect_field;
             # {any: reason} only for a field the entry's any_fields names, with its reason (I.5)
Unsettled = as [now] state.py `uncertain` entries, plus  fenced: bool, superseded_by: str | None
Source    = {kind: str, supplier: Role, version: str | None, status: due|asked|held|stale|failed,
             required: bool, limit: int, asked_rev: int}
Compaction = {through: int, archived: bool, asked: bool}
Child     = as [now] state.py:131, plus  passes: dict[Role, "dup" | "narrowed" | "derived"]
```

- `Pending.about` (`keyed.py:40`) carries, for every call, `"<purpose>:<name>:<rev>"`. `rev` is the binding, source or
  inference revision the answer must still match (II.2.3). The shared `Pending` type is unchanged.

### II.1.3 Sources

| Source | Supplier | Becomes `stale` when | Required |
|---|---|---|---|
| `instr.system` | creation parameter | never | yes |
| `instr.user` | owner's `configure` | the owner changes it | yes |
| `instr.project` | `workspace` | working dir or Workspace changes; the Agent edits such a file; a call with `files: changes` ran | no |
| `skills.index` | `workspace` or Skills executor | `refresh`, a switch, a change under the Skills folder | no |
| `skill:<name>` | same | its file changes | no |
| `model.limits` | `model` (`describe`) | the `model` binding changes | yes |
| `listing:<name>` | that binding | `refresh`, a list-changed notice, an `unknown_tool` answer | no |
| `registry.list` | `registry` | `refresh`, the binding changes | no |
| `binding:<role>` (published offer or rule) | that binding (`describe`) | the binding changes, `refresh` | no |
| `file:<path>` (files read) | `workspace` | a call with `files: changes` whose answer does not list every change; a switch | no |

`PREPARE` asks only for sources that are `due` or `stale` and needed by this turn. Entering it never re-reads
everything.

### II.1.4 Invariants (checked at every commit, as `check` does now, `agent.py:57`)

1. `turn` is set exactly in `PREPARE INFER ACT COMPACT`; `inference` exactly in `INFER`; `compaction` exactly in `COMPACT`.
2. `CLOSING` and `ENDED` are never left except `CLOSING → ENDED`.
3. At most one inference and one summary are outstanding.
4. Work is `SENT` exactly when a call for it is outstanding [now `agent.py:67`].
5. A `SENT` work's `binding_rev` and `tool_rev` equal those its inference showed, or the tool was not changed before it
   was sent.
6. `Binding.open` equals the number of outstanding calls to its end.
7. A binding's end is given back only with `open = 0` and no tool of it visible.
8. Every tool name maps to one `ToolRec`; every visible `ToolRec.role` has a binding.
9. An offer's end is held exactly while its offer exists or calls on it are open.
10. `summary_through ≤ archived_through` when `archive` is on [now `agent.py:69`]; with it off, compaction drops text and
    `inspect` says so.
11. An unknown effect leaves `uncertain` only as settled [now `agent.py:71`].
12. `SENT` work has an `approval` matching it whenever its tool needs approval.
13. A stopped turn has only `SENT` work.
14. No tool of a stale offer is visible; no approval names a binding rev other than the current one.
15. Every Model-input field of a `SENT` request is outside `op`, `fixed`, the credential field and `input_field`.

### II.1.5 Initial state, rest and termination

- **Initial:** `phase = IDLE`; `bindings` from the creation parameters; `sources` all `due`; `features` from the
  parameters, `model` true. No Workspace is required. With `admin: "separate"`, the first commit makes the `admin`
  end, enters it in `rights` and transfers it to the creator in `admin_end {end}` (I.2.1).
- **Rest:** an activation ends with nothing to send. The Agent holds no Worker in any phase while it waits for answers.
- **Termination:** in `ENDED` with no ends, `terminate` [now `agent.py:368`]. `ENDED` is reached from `close`, a
  one-shot `task`'s answer or `Stop`, only with no call open and every resolver handed over (I.5, "Lifetime").

## II.2 Handlers

### II.2.1 Requests

Common steps [now `keyed.py:147`]: too large → `refused(too_large)`; unknown op → `refused(unknown_op)`; no room or the
same call being served → defer. Then, per operation, after the rights check (`unbound` for an end not in `rights`,
`not_permitted` for one lacking the operation's right):

| Op | Accept | Refuse | Defer |
|---|---|---|---|
| `task`, `message` | well formed (`text` or `input`), not closing, inbox has room → `inbox` | `bad_request`, `too_long`, `closed`, `busy`, `bad_binding` | state over half full |
| `steer` | a turn exists → `turn.steer`; with `now` in `INFER`: `inference.obsolete = true` | `no_turn`, `too_long`, `closed` | — |
| `stop` | always: `ok {stopped}` queued; `stop_turn` (II.3.8) | — | — |
| `configure` | valid; ends named are owned → applied in the next transition's commit (II.3.9), whatever is in flight | as I.3; ends given back | another `configure` read in the same activation and not yet applied |
| `instruct` | → `instr.system` new `rev`; with `now` in `INFER`: `inference.obsolete` | `too_long`, `closed` | — |
| `ask` (`relay` end) | the helper exists, room → `relayed`, sent in the next transition | `unavailable` (no `interaction`), `busy` | — |
| `inspect` | always → answered in the next transition | `bad_request` | — |
| `offer_tool` | valid entry list; end owned; source and revision fit; names free → `offers_due` | as I.3; end given back | a withdraw of the same source not done |
| `withdraw_tool` | offer of this end and source exists → tools hidden now | `unknown_offer` | — |
| `refresh` | → `inbox` | `closed` | — |
| `resolve` | as [now `effects.py:41`] | as [now] | the same effect is being decided |
| `unresolved` | heir end → `askers` | `not_yours` | — |
| `narrow` | rights ⊆ asking end's → `narrows_due` | `wider`, `bad_request`, `closed` | — |
| `close` | first one → `closer`; `stop_turn` | `closing` | — |

`offer_tool` validation, in order: `feature_off`, `not_transferred`, `bad_contract: <field>` (schema, name pattern,
`answer` value, `stop.op` among the entry's own operations, `credential` with no `auth` feature is accepted but each call
is refused later), `stale_revision`, `name_taken`, `too_many_tools`.

### II.2.2 Notices

- `Env` (an end to a Registry) [now `discovery.py:57`]: becomes the `registry` binding.
- A list-changed notice from a listing binding: `sources["listing:<name>"].status = stale`.
- `give` notice of an end coming back to the Agent: the channel is closed when nothing names it [now `keyed.py:268`].
- `Stop` [new]: from an end with `manage`, as a `close` with no requester (`closer = stop:<end>`); otherwise a stray.
  [now] not handled, it stays unread.

### II.2.3 Answers: the late-answer rule

Every answer changes state only if what it was for is still current. The handler compares `Pending.about`'s `rev` with
the state:

| Purpose | Current when | If not current |
|---|---|---|
| `infer` | `inference.id` matches and not `obsolete` | Dropped; the call is settled |
| `summary` | `compaction` exists for the same `through` | Dropped |
| `source` (listing, Skill, file, describe) | `Source.asked_rev` matches the supplier binding's `rev` | Dropped; a newer listing never loses to an older one |
| `invoke` | the work exists | The result enters the transcript marked `late`; an `uncertain` is still recorded |
| `ask` (approval, consent) | the work exists and is `ASKING` | Withdrawn notice sent [now `tools.py:205`] |
| `credential` | a work for that role waits | Kept in `creds` |
| relayed `ask` | the `relayed` entry exists | Its answer goes to the helper unchanged; otherwise dropped and the question withdrawn |
| `resolver`, `check_effect`, `record_resolution` | as [now `effects.py`] | as [now] |
| helper stages | as [now `children.py:131`] | as [now] |

Every answer, current or not, lowers `Binding.open` of the end it came on.

## II.3 Transitions and control states

```
IDLE --inbox has task/message--> PREPARE      IDLE --inbox has refresh--> PREPARE (no turn)
PREPARE --ready, turn--> INFER                PREPARE --ready, no turn (refresh)--> IDLE
PREPARE --too large--> COMPACT --done or failed--> PREPARE
INFER --calls--> ACT                          INFER --final text--> IDLE (or CLOSING if once)
INFER --obsolete--> PREPARE                   ACT --round settled--> PREPARE
PREPARE, INFER, ACT, COMPACT --stopped--> IDLE once nothing of the turn is unsent
any --close--> CLOSING --nothing left--> ENDED
```

One control-state function per activation; several commits inside it are allowed; `ctx.enter` ends it [now SDK rule].
`tend` (II.3.1) runs at the start of every state's function.

### II.3.1 `tend` (every state)

In this order, each paced by `paced` [now `keyed.py:203`]:
1. send queued answers, release keys, close returned channels [now `keyed.py:287`];
2. apply accepted `offer_tool`, `withdraw_tool`, `narrow`, `inspect` answers (II.3.10, II.3.11);
3. withdraw questions nobody waits for [now `tools.py:205`]; send relayed asks and pass their answers on; send `stale`
   notices to offerers (I.5);
4. stop what is due in `started` [now `tools.py:221`];
5. move helpers on [now `children.py:27`];
6. settle effects [now `effects.py:56`]; [new] a `check_effect` answer with `fenced` set sets the entry's `fenced`;
   a due `superseded` is recorded through the entry's resolver (`check_effect`, then `record_resolution`);
7. archive new events, if `archive` is on [now `context.py:54`];
8. give back ends of released bindings with `open = 0` and no visible tool; dispose of an `owned` Sandbox first.

### II.3.2 `IDLE`

| Transition | Guard | Sends | Commit | Post |
|---|---|---|---|---|
| begin turn | inbox head is `task`/`message`; no `failed`; not `closer` | — | `turn` set; user event appended | enter `PREPARE` |
| begin refresh | inbox head is `refresh` | — | listing, registry and Skill sources marked `stale` | enter `PREPARE` |
| turn away | `model` binding failed | `refused(init_failed: …)` | inbox head removed | stays `IDLE` |
| close | `closer` set, or `once` answered | — | — | enter `CLOSING` |

### II.3.3 `PREPARE`

| Transition | Guard | Sends | Commit | Post |
|---|---|---|---|---|
| ask sources | a needed source is `due` or `stale`, its supplier bound, feature on | one call per source, together | sources `asked` with `asked_rev` | rest until answers |
| register candidates | a listing, registry or published-offer answer arrived | — | entries validated as an offer from source `listing:<name>` / `registry:<name>` / `binding:<role>`; invalid ones listed in `inspect` | — |
| fail optional | an optional source `failed` | — | noted for the context | — |
| fail required | a required source `failed` | — | `turn.end`, status `failed` | answer, enter `IDLE` |
| compact | ready, request over budget, `compaction` feature on, something to cut | — | `compaction` set | enter `COMPACT` |
| too large | ready, request over budget, nothing to cut, or compaction off | — | `turn.end = "context is full"`, status `limit` | answer, enter `IDLE` |
| infer | ready (no needed source `due` or `asked`), within budget, `inferences < limit` | `infer` to `model` | `inference` recorded with `shown` and `instr_rev` | enter `INFER` |
| refresh done | no turn, ready | `ok {tools, skills, services}` | refresh answered | enter `IDLE` |

**Building the request (pure, from state).** The Model's limit in its own units (`describe`'s `context_tokens` less
`output_tokens`, each text's size estimated in tokens; only when `describe` gives `null`, `limits.request_chars` less
`output_chars`) is filled in this order: (1) system, user and project instructions; (2) visible tool schemas; (3) open
work and unknown effects; (4) recent conversation; (5) loaded Skill bodies; (6) older results. If (1) and (2) do not
fit, the turn ends; nothing is dropped silently. (4) to (6) are cut from the oldest. [now] one fixed system text
(`harness.py:41`) and a size check over everything (`harness.py:171`).

### II.3.4 `INFER`

| Transition | Guard | Sends | Commit | Post |
|---|---|---|---|---|
| obsolete | `inference.obsolete` (steer now, user instructions with `apply: now`) | — | `inference = None`; its answer will be dropped | enter `PREPARE` |
| final | answer with no calls, `turn.steer_shown = len(turn.steer)` | — | answer event; `turn.end` | answer the turn (II.3.7) |
| steer pending | answer with no calls, a `steer` not shown | — | answer event kept as assistant text | enter `PREPARE` (one more inference; at the limit, `status: limit`, `reason: steer_unapplied`) |
| calls | answer with calls, `turn.calls + n ≤ limit` | — | assistant event; one `Work` per call, `CHECKED` (II.3.5) | enter `ACT` |
| over limit | `turn.calls + n > limit` | — | each call `refused(not_run)`; `turn.end` with status `limit` | answer the turn |
| model failed | `refused` or unusable | — | `turn.end`, status `failed` | answer the turn |

### II.3.5 `ACT`

Each piece of work moves `CHECKED → (ASKING → APPROVED) → (CREDENTIAL →) SENT → result`. Unrelated work runs in
parallel up to `parallel_calls`.

**Check, at the commit that creates the work:**
1. the name is in `tools` and not hidden, else `refused(unknown_tool)` or `refused(tool_withdrawn)`;
2. `ToolRec.rev` and the binding `rev` equal what `inference.shown` recorded, else `refused(tool_changed)`;
3. the input matches the schema and names none of `op`, the `fixed` fields, the credential field and `input_field`,
   else `refused(bad_request)`;
4. `paths` fields resolved against `working_dir`; the Workspace still checks scope;
5. `digest` of `(role, operation, fixed, canonical input)`, or of the `effect_group` [now `harness.py:482`]; a digest
   of an unsettled entry → `refused(uncertain_not_repeated)` [now `tools.py:105`], unless the operation is in the
   Tool's `describe.effects.repeat_safe` and the entry is `fenced` [new] (I.5); `input_digest` of the whole request
   to be sent (after `paths` are mapped, with the `expect_field` if the call needs approval), without only the
   credential reference, for approvals;
6. approval needed (the owner's `approval` names it) and no `Approval` matching `binding`, `operation`, `revision`,
   `scope`, and `input_digest` (or the request within `range`), with a use left and `until` current → `ASKING`.

| Transition | Guard | Sends | Commit | Post |
|---|---|---|---|---|
| ask | `CHECKED` needing approval, `interaction` bound, the request fits one question | `ask {kind: approve, tool, binding, operation, revision, input, input_digest, scope, expires}` (`interaction.md` §3.5); `input` is the whole request to be sent, never cut | `ASKING`; the asked fields kept | — |
| too long to approve | needing approval, the request larger than one question, no plan step covers it | — | `refused(not_approved: too_long)` as the call's result | — |
| no one to ask | needing approval, no `interaction` | — | `refused(not_approved: no one to ask)` | — |
| approved | `ok {answer: {choice: "approve"}}`, and the work's current fields equal those asked | — | `Approval` recorded from the asked fields; `APPROVED` | — |
| not approved | any other choice, `refused`, `uncertain` | — | `refused(not_approved)` as the call's result | — |
| credential | entry has `credential`, none held for its `(resource, scope)` | `acquireCredential {resource, scope}` to `auth` (`scope` from the entry; absent: Auth's default for the resource, `auth.md` §3.2) | `CREDENTIAL` | — |
| consent | `CREDENTIAL` answered `ok {authorize: url, pending}`, `consents < 2` [now `tools.py:24`], `interaction` bound | `ask {kind: authorize, about: {service, url}}` | `CONSENT`; `consents += 1` | on `done`: `resolveAuthorization {pending}` under a new key (`auth.md` §3.3); the reference must be for exactly the asked `(resource, scope)` |
| not authorized | `ok {authorize}` with no `interaction`, or `consents` used up, or the consent answer is not `done` | — | `refused(not_authorized)` as the call's result [now `tools.py:154`] | — |
| send | `CHECKED`/`APPROVED` ready, every bound field of the approval re-checked (the credential's principal, resource and scope among `scope`) and a use left (`used += 1`), binding owned, room | the call to the binding's end | `SENT`; `open += 1` | — |
| result | answer to a `SENT` work | — | result event; `uncertain` recorded if so; `stop` entry kept if the answer has the field; files marked stale if `files: changes`; a `tool_changed` refusal from the source (`expect`) shown as the Agent's own; an `ok` that is not a reported failure, for a repeat of a fenced entry through the same binding rev with the same `scope` and `input_digest`, of a `supersedable` operation → `superseded_by` set and a `superseded {by}` check due (I.5) | — |
| round settled | no work of the turn left | — | — | enter `PREPARE` |

The request sent is `{op: entry.operation, **entry.fixed, <input or input_field: input>, <credential.field>: ref,
<expect_field>: entry.revision (approved calls only)}`. The Agent adds nothing else. Results are recorded in the
order they arrive and shown to the Model in call order.

### II.3.6 `COMPACT`

| Transition | Guard | Sends | Commit | Post |
|---|---|---|---|---|
| archive first | `archive` on and chosen events not yet acknowledged | `write` to `archive` | — | rest |
| summarize | chosen events archived (or `archive` off) | `infer` summary to `model` | `compaction.asked` | rest |
| replace | summary answer current | — | exactly those events replaced by the summary | enter `PREPARE` |
| failed | summary refused or unusable | — | nothing changes; `compact_failed` for this turn | enter `PREPARE` (which then ends the turn if still too large) |

Messages arriving meanwhile are kept in `inbox`; they are not events yet.

### II.3.7 Answering the turn

In one commit: answer event appended, `TurnResult` sent with unknown effects not told yet, `turn = None`. A one-shot
Agent answers only when every call it sent is answered and every resolver is here [now `agent.py:317`]; then enters
`CLOSING`.

### II.3.8 Stop

| State | Effect |
|---|---|
| `IDLE` | `ok {stopped: false}` |
| `PREPARE`, `COMPACT` | answers awaited and dropped as not current; turn ends `stopped` |
| `INFER` | `inference.obsolete`; turn ends `stopped` |
| `ACT` | unsent work `refused(stopped)`; questions withdrawn; `started` entries of the turn due; helpers told to close; unknown effects reported in the turn's answer |
| `CLOSING` | nothing changes |

[now `tools.py:48`, `agent.py:149`].

### II.3.9 `configure` applied

In one commit, at once: a change **never waits for calls in flight to end** [decision of 27 December, a mismatch
fixed]. It is a dynamic binding change, as in I.5:
- **calls already sent keep their old binding and revision.** Each was recorded with its role, `binding_rev` and
  `tool_rev` (`Work`), and its end stays held (`releasing`) until its last answer; its answer is matched by that
  revision (II.2.3): shown `late` if the binding moved on, its `uncertain` recorded against the old binding, its
  resolver kept. An old call is never re-sent on the new end and never supersedes, or is superseded by, a call on it;
- **new calls use the new binding** from the commit on: they are checked against the new `rev` and need approvals
  naming it;
- the only wait is for the end itself: the old end goes back once its open count is 0 (`tend` step 8), and an owned
  Sandbox is disposed of once its own commands have ended. Neither delays the change.

What changes, in that commit:
- **user instructions:** `instr.user` new `rev`; with `apply: now` in `INFER`, `inference.obsolete`;
- **features:** guards of that feature become false; its tools `hidden`; its sources leave the next request;
- **bindings:** the six steps of I.5 "A binding changes", in this one commit: `rev + 1`; old end `releasing`;
  `binding:<role>` tools hidden and that source `due`; offers with `follows: <role>` get `stale = rev` and a `stale`
  notice queued; supplied sources `stale`; approvals naming the old rev removed; unsent work on it `tool_changed`;
- **Workspace switch:** additionally `files_read` emptied, `working_dir` reset, helpers holding old Workspace ends
  told to close, an `owned` Sandbox `releasing` (disposed of once its commands have ended); the `sandbox` feature
  provisions a new one on first need;
- **working dir:** the Agent's own state for the current Workspace binding; project instructions `stale`.

### II.3.10 `offer_tool`, commit by commit (C.6)

1. **Offerer, one commit:** duplicates its channel to the Tool service (or has the service issue a scoped end),
   transfers that end to the Agent, sends `offer_tool`.
2. **Agent handler:** checks II.2.1; owns the end; records the offer as due. Refusal → an answer queued and the end
   marked for return.
3. **Agent transition, one commit:** binding `offer:<id>` with the end, `ToolRec` per entry, `ok {offer, revision,
   tools}`. For a refusal: `transfer(end, via=offer channel)` with the `give` notice, and `refused(…)`.
4. **Next inference:** recorded with each shown name, its binding rev and tool rev.
5. **Model calls it:** checked against the current table (II.3.5), sent to the recorded binding. The Tool answers as to
   any caller.
6. **`withdraw_tool`:** hidden and refused from that commit on; calls already sent finish; the end goes back to its
   service once unused (`tend` step 8).

### II.3.11 Which transition runs when several could

`close` and `Stop` before `stop` before `steer now` before anything of the turn; within a state, the order of the tables above;
answers to the caller before new requests; inside `tend`, the order of II.3.1.

### II.3.12 Helpers (C.5.5)

As [now `children.py`]: `PROVISION → NARROW → DERIVE → START → RUN → (REST →) RETURN`. What the helper's own Registry
holds is decided per binding by its `delegation`, not by a list in the Agent's code [new]:

| Binding | Passed as |
|---|---|
| `model` | `same` (it reaches no files) |
| `workspace` | `narrow {prefix, mode}` by the Workspace |
| `auth` | `derive {resources}` by Auth |
| `sandbox` | never; a helper that needs commands gets its own Sandbox bound to its narrowed Workspace end [new, later] |
| `interaction` | none by default; with the `relay` feature on, an end to the parent with only `relay` (I.7) [new; now never] |
| an offer or listing | its `delegation`; default `none` |

[now] every MCP service is passed as a plain duplicate (`harness.py:199`). `2534320` closed only the Sandbox route; an
MCP server that itself offers file access or execution still reaches beyond the helper's `prefix`. Under this design an
MCP binding is passed only through `narrow {tools}` (or `same` under I.7's conditions). A narrowed end limits which
tools the helper may call, not what they reach; the Agent claims no more. Each route gets its own test (II.9).

## II.4 Ends held, lent and given back

| Field | Ends | Obtained | Given back |
|---|---|---|---|
| `rights` keys | ends to the Agent | creation; `narrow` | the peer gives them back; closed when both ends are here |
| `bindings[*].end` | ends to services | creation, `configure`, `offer_tool`, `lookup`, `prov` | to the service, when released and unused (`transfer(e, via=e)`) |
| refused offers and configures | the carried ends | the request | to the sender, over the request's channel |
| `helpers[*].end/files/auth/registry` | as [now `children.py`] | as [now] | as [now] |
| `uncertain[*].end` | resolvers | Tools, helpers | passed to the heir with the last answer |

At `ENDED` the Agent owns nothing [now `agent.py:364`].

## II.5 Backend contract

The Agent has no backend. Every outside effect is a call to a binding, under that service's contract. What the Agent
requires of its counterparts:
- each answers `ok`, `refused` or `uncertain` with README §2's meanings;
- a Tool that offers resolvers answers `resolver`, `check_effect`, `record_resolution` (README §5); one that does not
  leaves its unknown effects to the operator;
- the Model answers `describe` [new, C.4.6]; without it, `limits.request_chars` is used;
- a listing source answers its `list_op` with items `{name, description, input_schema, <revision field>?}`, as its own
  contract states; the binding's `ListingRule` maps them (I.3). MCP's `list` is used unchanged (`mcp.md` §3.1);
- Auth answers `acquireCredential` with `ok {cred}` or `ok {authorize: url}` (`auth.md` §3); Interaction answers
  approvals with `{choice, note?}` (`interaction.md` §3.5).

## II.6 Worker realization

The Agent never calls a backend, so every outside effect is a message sent in a commit. A Worker lost before a commit
leaves nothing sent; the next Worker reads the same messages and decides the same.

| Lost just before the commit that … | What follows |
|---|---|
| records an accepted `offer_tool` | The message is still unread; the end is still in the channel. The next Worker accepts it again |
| sends the inference | Nothing sent; `PREPARE` runs again and sends it |
| sends a call to a Tool | Nothing sent; the work is still `CHECKED`/`APPROVED`; sent by the next Worker |
| records a Tool's answer | The answer is still unread; read again. The Tool's own effect is the Tool's to account for |
| answers the turn | The answer is not sent; the next Worker sends it |
| gives an end back | The end is still held; given back by the next Worker |

A Worker lost after a commit loses nothing: the commit holds the sends.

## II.7 Traces

**T1, normal turn.** `message` read → IDLE commit: turn, user event → PREPARE commit: `describe` to model, `list` to
`listing:files` → answers → PREPARE commit: tools registered, inference sent (`shown = {files__read: (offer:o1, 1, 1)}`)
→ INFER: answer with one call → commit: work `CHECKED` → ACT commit: sent → answer `ok` → commit: result event → PREPARE
commit: inference → INFER: final text → commit: answer `ok {text, status: completed}`, IDLE.

**T2, offer then use.** Offerer commit: dup + transfer + `offer_tool`. Agent handler accepts. Agent commit: binding
`offer:o2`, `ok {offer: o2, revision: 1, tools: [count_words]}`. Next PREPARE shows it.

**T3, refused offer.** `offer_tool` with `name_taken`. Agent commit: `transfer(end, via=offer channel)` with `give`,
`refused(name_taken)`. Nothing else changed.

**T4, tool changed during an inference.** INFER in flight shows `count_words` rev 1. `offer_tool` revision 2 changes its
schema: commit, rev 2. Inference answers with a call to `count_words` → `refused(tool_changed)` as its result; other
calls of the same answer go ahead; next PREPARE shows rev 2.

**T5, stopped in ACT.** Two works: one `SENT` (a Sandbox `start`), one `ASKING`. `stop` → commit: `ok {stopped: true}`,
the asking work `refused(stopped)`, its question withdrawn. The `start` answers with `run: r1` → commit: result `late`,
`started` entry due → `tend` sends `cancel {run: r1}`. Turn answered `status: stopped`.

**T6, partly failed.** Two calls: `ok` and `uncertain {call_id: c9}`. Turn answer: `ok {text, status: completed,
unknown: [{call_id: c9, what: {tool: …}}]}`. The same digest is refused later; `resolve` settles it.

**T7, Worker lost after the inference was sent.** Commit with the inference; Worker lost. Next Worker: `INFER` with
`inference` set; it waits. Nothing is sent twice.

**T8, Workspace switch.** `configure {bindings: {workspace: E2}}` in ACT with one open `read` on E1, an approval for
`workspace#1`, and offer o3 with `follows: workspace`. One commit: binding rev 2, E1 `releasing`, `binding:workspace`
tools hidden and due, o3 stale with a `stale` notice queued, the approval removed, `files_read` emptied. The `read`
answers: shown `late`. PREPARE reads E2's `describe.offer`. `tend`: E1 given back.

**T10, `Stop` with an open call.** `Stop` on the owner end during ACT, one `SENT` call. Commit: `closer = stop`, turn
stopped. The call answers `uncertain {call_id: c4}`; the owned Sandbox's `dispose` answers `refused`. Commit: `ended
{unknown: [c4], resolvers: [...], leftovers: [{what: "sandbox", out: {refused: …}}]}` to the owner end; ends given back;
`ENDED`.

**T11, steer racing the final answer.** `steer {text}` is accepted while an inference that did not show it is out.
The inference answers with final text: not final (`steer_shown < 1`); PREPARE sends one more inference with the
guidance; its final text answers the turn.

**T9, feature off.** `configure {features: {listings: false}}`: commit hides those tools; an open `invoke` finishes and is
recorded; the next request has no such tools.

## II.8 [now] versus [new]

| Point | [now] | [new] |
|---|---|---|
| Control states | `STARTING IDLE WORKING CLOSING ENDED` (`state.py:17`) | `IDLE PREPARE INFER ACT COMPACT CLOSING ENDED` |
| Workspace | required (`agent.py:243`) | optional; separate `archive` binding |
| Model source | fixed at creation (`agent.py:33`, `discovery.py:89`) | a binding; `configure` may replace it |
| Instructions | one constant text (`harness.py:41`) | system, user, project, versioned sources |
| Discovery | everything at start and on `refresh` (`discovery.py:25`, `agent.py:262`) | sources `due`/`stale`, asked only when needed |
| Authority over the Agent | every end served; only `unresolved` checked (`agent.py:105`) | rights per end; `narrow` |
| Tool table | recomputed from descriptions each time (`harness.py:228`) | `tools` with revisions; `tool_changed`, `tool_withdrawn` |
| MCP | special code: `interface: mcp` (`harness.py:179`), `mcp` flag (`tools.py:96`), credential (`tools.py:161`, `:280`) | a `listing:<name>` binding with a `ListingRule`; MCP's `list` unchanged |
| File, command and MCP tools | from the `operations` of the Registry description or `descs` (`harness.py:228-240`); MCP by special code | the service's published offer (`describe.offer`, `describe.listing`); no hand-written mapping |
| Session target | init `env`, `tools`, `once`, `home`, `descs`, `stream`, `model_source` (`agent.py:49`); `text` required (`agent.py:128`) | I.3 "As a session target": the same inputs mapped to bindings; `input`, `under`, `inspect.progress` |
| Unknown-effect shape | `uncertain`, `more: int` (`effects.py:133-137`) | `unknown`, `resolvers`, `more: bool` (README §5) |
| Dispositions | `happened`, `not_happened` (`std/src/entelia_std/resolution.py:14`) | unchanged; no `retry_ok` |
| Budget units | characters (`harness.py:171`) | the Model's `describe` tokens; characters only as fallback |
| Consent | `ui` asks with `authorize`, 2 rounds (`tools.py:24`, `:153-162`) | the same through the `interaction` binding, as `CONSENT` |
| Interaction | special case for `ask` (`tools.py:98`) | a binding; the Model's question is an offered tool |
| Offering | none | `offer_tool`, `withdraw_tool` |
| Approval | by tool name pattern (`harness.py:63`); answer read as free text (`tools.py:241`); a plan binds tool names for the turn (`tools.py:242-244`) | Interaction's fields `binding`, `operation`, `revision`, `input_digest` of the whole request sent (only the credential reference left out), `scope` (with the credential's principal, resource and scope), `expires {uses, until: turn}`; plan steps with an explicit `range`, no open field unless `any_fields` names it; never a cut input; answer `{choice}`; re-checked before sending; `expect` on approved listing calls |
| Steer, configure, inspect, instruct | `unknown_op` | operations; `steer` never lost to the final answer; `instruct` under `admin` |
| Same effect again | always `uncertain_not_repeated` while unsettled (`tools.py:105`) | also sent when `repeat_safe` and fenced; closed by evidence or `superseded` |
| `Stop` | no handler (`agent.py:98-112`) | taken from a `manage` end as `close`; `ended` notice with `leftovers` |
| Helper questions | none: a helper has no Interaction | optional: relayed through the parent with the `relay` feature on; none by default |
| Changing system instructions | impossible: one constant text (`harness.py:41`) | `instruct` through a separate `admin` end (`admin: "separate"`), passed by a User Session to the managing party |
| Credentials | `acquireCredential {resource: <service>}`, no scope (`tools.py:203`) | `{resource, scope}`; consent completed by `resolveAuthorization` |
| Configuration change | none | at once, never waiting for calls in flight; old calls keep their binding and revision (II.3.9) |
| Binding change | none | one commit invalidating tools, `follows` offers, sources and approvals (I.5) |
| Late answers | turn seq check for inference only (`agent.py:178`) | revision on every call (II.2.3) |
| Compaction | in `tend` in any phase (`context.py:77`) | the `COMPACT` state |
| Budget | one size check (`harness.py:171`) | fill order (II.3.3) |
| Working dir, files read | none | per binding; staleness after `files: changes` |
| Helper services | every MCP service duplicated (`harness.py:199`) | per binding `delegation` |
| Turn status | text only (`agent.py:327`) | `status` and `reason` |
| Feature off | none | II.3.9 |

## II.9 Tests that prove it

**Per handler and transition:** guard and postcondition of each row of II.2 and II.3, including late, reordered and
duplicate answers, and a Worker lost after every commit with the outcome unchanged.

**Offering:** offer, revise, withdraw with an open call; refused offer gives the end back; one end per offer; end given
back only when unused; the Model cannot add a tool.

**Approvals:** an approval for one request does not cover another, including one that differs only after path mapping
or in a `fixed` field; a tool revised after approval asks again; a plan step covers only requests inside its `range`
and only for its turn. Only `choice == "approve"` is a yes; a changed `scope` (including a credential for another
principal or scope) or a used-up `expires` asks again; a renewed reference of the same principal and scope does not. A
range with an open field not named in `any_fields` is never sent; a request too large for one question is not asked
by digest. An approved listing call carries `expect`; a tool changed at the source is refused `tool_changed` there.

**Unknown effects:** an `uncertain` call is never sent again by the Agent; a repeat is refused unless `repeat_safe`
and fenced; a later `ok` closes the first only as `superseded`, and never when it went through another end (a binding
changed in between), with another `scope`, for an operation not `supersedable`, or reported a failure; a deadline
alone closes nothing; the Agent never records `inspected` without a person's evidence and the Tool's `allowed`.

**Binding change and ending:** a Workspace switch with an open call, a `follows` offer, an approval and a helper
(T8), applied in one commit while the call is open, the call answered on the old end afterwards; a Model input
naming `op` or a `fixed` field is refused; `Stop` with an open call and a failed dispose (T10);
`steer` racing the final answer (T11); a Worker lost after each of these commits.

**Session target and listings:** a User Session runs the Agent from `session.md` §3.4 alone (`env` lookup of `model`,
`tools`, `once`, `input`, `under`, `inspect.progress`, `configure {settings}` with `bindings` refused); an MCP server
bound with its `ListingRule` is used with MCP's `list` unchanged; a consent round (`ok {authorize}`) is asked through
`interaction` and gives up after two.

**Context:** only `due`/`stale` sources asked; an older listing does not overwrite a newer one; budget order; a summary
failure changes nothing; nothing in the "never compacted" list leaves state.

**Isolation (README §8, master plan Part 0):**
- **A new Tool from Part I alone:** an executor written from Part I is offered and used, with no Agent change. The same
  for an MCP server.
- **Counterpart internals changed:** a Workspace and an MCP server with different internal states and commit counts;
  no Agent change.
- **Swapped implementation:** an independently written executor with the same contract replaces the Tool; the Agent's
  traces are equal.
- **Used without Registry, Provider or Session:** I.8 runs.
- **Counterpart failure and restart:** each binding answers `refused`, `uncertain`, or restarts mid-call; the Agent acts
  only on the published answers.
- **Helper routes:** a helper reaches no file outside its `prefix` through any binding it was given, one test per route
  (Workspace, Auth, MCP with `none` and `narrow {tools}`, Interaction by relay); `same` is refused for a binding that
  carries a scope or a credential; a duplicate of a narrowed MCP end lists no other tool.

**Practical (C.10):** chat only; document analysis; research with helpers; a multi-file coding task with a Skill and an
approval; bounded state over 200 turns with repeated offers, switches and helpers.

---

## Open questions

Settled on 26 December and now contract text: plan approvals with a range (I.5), `refresh` under `converse`, helpers
asking through the parent and `delegation: same` conditions (I.7), `steer` and `apply` default `next` (I.3), the
Sandbox disposed of on a Workspace switch (I.5), `instruct` under `admin` (I.3), `Stop` (I.3, "Ending words").

Settled on 27 December and now contract text: the separate `admin` end a User Session passes to the managing party
(C2, I.2.1); no open plan field by default (B1, I.5); a cut input never approved (B2, I.5); `expect` on approved
listing calls (B3, I.3 "Listings"); `inspected` and `superseded` as the Agent uses them (A1, A2, I.5); the Agent's
own task budget only (C8, I.5); `relay` optional (I.7); the digest over the whole request without only the credential
reference, Auth calls with `scope`, and configuration changes that never wait for calls in flight (II.3.5, II.3.9).

None left.

## Gaps found in the code

- Any end that can send may `message`, `stop` or `close` the Agent; there is no per-end right (`agent.py:98`).
- The tool table is rebuilt from current state when the Model's answer is read (`agent.py:214`): a schema that changed
  during the inference is applied silently.
- Approval is matched by tool name only and read from free text (`harness.py:63`, `tools.py:241`); the input approved is
  not checked again before sending.
- MCP and Interaction have code paths of their own (`tools.py:96`, `tools.py:98`, `harness.py:179`), so a new kind of
  Tool would need Agent code.
- Archive and working files share one binding (`context.py:59`); a project switch would move the archive.
- Helpers receive every MCP service as a plain duplicate (`harness.py:199`), so a server with file or execution access
  is outside the helper's `prefix`.
- Discovery answers carry no revision (`discovery.py:134`): a listing that arrives after a newer one overwrites it.
- The answer field for unknown effects is `uncertain` with a count in `more` (`effects.py:133-137`), unlike README §5's
  `unknown` and `more: bool`.
- The Agent has no `Stop` handler (`agent.py:98-112`); a session target that never closes keeps its session from
  ending.
- A `steer`-like correction cannot reach a turn; a plan approval binds tool names for the turn, not inputs
  (`tools.py:242-244`).
- Helpers have no way to ask the user; they receive no Interaction end and no relay.
