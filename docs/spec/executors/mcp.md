# MCP: one MCP server's tools as operations of one executor

**Status: final design (Phase 0, 28 December), for the owner's review.** It builds on [`README.md`](README.md) and
[`tool.md`](tool.md), and follows README §8 and §8a. Part I is the contract; **[v0.1]** marks what this design changes
in it. In Part II every row is **[now]** (the code at `entelia-sel` `d0172a4` does it, function named) or **[change
n]** (item n of §II.9). Formal, the Engine and the SDK are not changed. Paths in Part II are under
`packages/mcp/src/entelia_mcp/` unless written in full.

---

# Part I: public contract

## 1. Purpose

- **What it does.** An MCP executor stands for one MCP server, named when the executor is made. It lists the server's
  tools (`list`) and calls one (`invoke`), as the principal whose credential the caller passes. It is a complete
  resource on its own: an end is enough to use it, with no Registry, Provider or Agent.
- **What it does not do.**
  - It keeps no tool list for its callers. A list belongs to one caller and one identity, so the caller keeps it
    (decision C.4.8). The executor only says whether what it saw changed (`fingerprint`, `digest`).
  - It does not decide whether a tool may be called. Approval is the caller's (an Agent with Interaction); the
    executor gives what an approval binds to (§4.6).
  - It does not choose the server or how it is reached: the Worker's configuration does. A Worker that cannot reach it
    leaves the call to another Worker.
  - **The caller never sees the transport or the MCP session.** Stdio or HTTP, `initialize`, session ids, pages of
    `tools/list` and re-opened sessions are the Worker's. A caller sees `list`, `invoke`, `describe` and the three
    answers.
- **Scope of v0.1 [v0.1]:** tool listing and invocation only. MCP resources, prompts and sampling come later, as
  operations added beside `list` and `invoke`. Nothing else in this contract, in the Tool contract or in the Agent is
  shaped by their absence. The Worker's client offers the server no client capabilities. A request the server sends
  during a session anyway is answered: `ping` with an empty result, any other with JSON-RPC error -32601. It is never
  left unanswered.
- **An Agent uses it with no code of its own for MCP:** the tools come from `list`, and each is called through the one
  operation `invoke {operation, input, cred}`, as any other Tool's operation, following `describe.listing`.

## 2. Endpoint

- **How one is obtained:** from a Provider or the executor's creator, passed explicitly; an `open` one (§3) also from a
  Registry `lookup`. **A `bound` one is never usable through a Registry**: a `lookup` gives a plain duplicate, which is
  unbound. Its holder passes ends it made by `derive` or `narrow`. In a session it is a `scoped` service, and each
  target gets its own `derive`d end, given back when the target ends ([`session.md`](session.md) §4.4). A Registry
  entry may still carry its description. **Registry metadata is not access** (decision D1 of 28 December): a
  description found in a Registry grants nothing, and `describe` through the plain end a `lookup` gives of a `bound`
  executor is `refused(unbound)` like every other operation (§4.3).
- **Ends in answers:** resolver ends ([`tool.md`](tool.md) §2) and the end made by `narrow` or `derive`, transferred
  with its `ok`. No other.
- **Given back:** a caller gives its end back when done. A narrowed or derived end goes back the same way.
- **The management end** (decision A1 of 28 December) is the creator's, named at creation, or none. It is never lent,
  `narrow` and `derive` never make it, and a duplicate of it carries what any plain duplicate carries (with
  `ends: bound`, nothing). It is the only end through which `Stop` is accepted (§8).

## 3. Authority

- **Authority at the server comes from the credential, never from the end.** A call carries `cred`, a reference that
  Auth issued for this executor's `resource` (default `"mcp"`). The MCP Worker resolves it to the principal's secret.
  The secret is never in a state, a commit, the journal, a message or the ledger, however short-lived (Formal
  `H_cred`, decision C5 of 27 December): only the opaque reference travels. Holding an MCP end without a valid
  reference lets a caller `list` only what the connection itself may see.
- **Which tools an end may use** depends on `ends`, fixed at creation (decision C1 of 27 December):
  - `bound` (**the default**): only ends the executor recorded carry rights: those its creator named, and those it
    made by `derive` (the same tools) or `narrow {tools}` (a subset). A plain duplicate, a Registry `lookup` included,
    carries nothing: `refused(unbound)`, as a Workspace's (README §1). So a duplicate of a narrowed end never regains
    the full set.
  - `open` (**only when the creator chooses it explicitly**): every end, a plain duplicate or a Registry `lookup`
    included, may `list` and `invoke` every tool. `narrow` is `refused(unsupported)`. Such an executor is passed to a
    helper only under `delegation: same`, and only if every tool of the server reaches nothing the helper's scope
    would not (decision C1 of 26 December).
- **Resolver ends** carry only the settlement rights of [`tool.md`](tool.md) §3.
- **The management end** carries `describe` and the `Stop` notice only; any other operation through it is
  `refused(not_permitted)`. It is never a calling end, whatever `ends` says.
- **What narrowing limits:** which tools an end may name, never what a tool reaches. A tool that reads files or runs
  commands at the server reaches what the server and the credential allow. No isolation beyond that is claimed.
- **Trust boundary:** the tool list of an end is kept by this executor's own Worker code; the server sees only the
  credential and enforces only what that credential allows.

## 4. Operations

### 4.1 `list`

- **Request:** `{op: "list", cred?: str, limit?: int, cursor?: str}`.
  - `cred`: the credential to list as; the server may show each principal other tools. Without it, the connection's
    own credential, if the operator configured one.
  - `limit`, `cursor`: README §7. `cursor` is the `next` of an earlier answer. It wraps the server's own `nextCursor`,
    so it is stable only as long as the server keeps it.
- **Result:** `ok {tools: [ToolEntry], left_out?: {name: why}, fingerprint: str, next?: str}`.
  - `ToolEntry` is `{name: str, description: str, input_schema: object, output_schema?: object, digest: str}`.
  - `digest`: `"sha256:"` + the hex SHA-256 of the canonical JSON (JCS, RFC 8785, as `programs.md` uses it) of the
    entry without `digest`. It is the tool's **revision** (README §6:
    for MCP the revision is per tool and comes with the listing, not from `describe.ops`).
  - `fingerprint`: `"sha256:"` + the hex SHA-256 of the JCS form of the sorted `[name, digest]` pairs of this answer,
    with `cursor`. MCP servers give no
    revision, so this names what was seen.
  - `left_out`: a tool no state can hold (nested deeper than 64 levels, or not representable), named with why. The
    server's other tools stay usable.
  - `next`: present if and only if the list was cut, by the server's pages, by `limit` or by the answer's size.
  - Through a narrowed end, only its tools are listed.

### 4.2 `invoke`

- **Request:** `{op: "invoke", operation: str, input?: object (default {}), cred: str, expect?: str}`.
  - `operation`: the tool's name, as listed.
  - `expect`: the tool's `digest` from the caller's last `list`. A caller that had the call approved sends it by
    default (decision B3 of 27 December); a client driven by `describe.listing` puts the entry's `digest` there
    (`expect_field`, §4.3).
  - `cred`: required; see §7 for what it does to the call's identity.
- **Result:** `ok {content: [Part], structured?: any, error: bool, omitted?: [{index: int, type: str, bytes?: int}],
  rpc_error?: {code: int, message: str}}`.
  - `Part` is one of `{type: "text", text: str}`, `{type: "resource_link", uri: str, name?: str, mime_type?: str}`,
    `{type: "resource", uri: str, mime_type?: str, text: str}`. These are parts of a tool's result, carried as the
    server gives them; they are not the MCP resources feature.
  - A part of another type (`image`, `audio`, a binary resource) is not carried; it is named in `omitted`, never
    dropped.
  - `structured`: the server's `structuredContent`, always when present.
  - `error: true` when the server's result says `isError`, or the server reported a JSON-RPC error other than those
    refused (§5), then with `rpc_error`.

### 4.3 `describe`

- **Request:** `{op: "describe"}`.
- **Result:** `ok {server: str, resource: str, list_needs_cred: bool, ends: "open" | "bound", tools_fixed: bool,
  effects: Effects, listing: ListingRule, narrowed?: [str], timed: …, sizes: {request_bytes: int, result_bytes: int}}`
  (`sizes`: [`tool.md`](tool.md) §4.3).
  - `tools_fixed`: as fixed at creation (§5, `expect`). `resource`: what Auth must grant for `cred`.
  - `list_needs_cred`: whether the connection has no credential of its own, so `list` without `cred` shows nothing.
  - `effects`: as [`tool.md`](tool.md) §4.3; `effect_free: ["list"]`; `repeat_safe` is `["list"]`, plus `invoke` only
    as the definition states; `supersedable` is empty, plus `invoke` only if the definition states superseding is
    safe for this server (§6); `reconcile` is always `false` (MCP has no way to ask what became of a call); `fences`
    holds `deadline` only if the operator states that the server refuses requests older than `effect_deadline_ms`,
    and `process_gone` only for a stdio server.
  - No `ops` revisions: the server's tools change per principal and over time, so each tool's revision is its
    `digest` in `list`.
  - `listing`: what a client needs to make one tool entry per listed tool, as data (`agent.md` I.4.4, "Listings"):
    `{list_op: "list", operation: "invoke", name_field: "operation", input_field: "input", expect_field: "expect",
    answer: "content", credential: {resource: <resource>, field: "cred"}}`. Fixed for every MCP executor.
  - `narrowed`: the tools this end is limited to, if it is narrowed.
  - **[v0.1]** `timed`: the shared adoption setting `adopt_ms` (`tool.md` §4.3). MCP has no timed setting of its own.
- **Through which ends** (decision D1 of 28 December): with `ends: bound`, only an end that carries rights and the
  management end; through a plain end it is `refused(unbound)`. With `ends: open`, through every end.

### 4.4 `narrow`, `derive` (`ends: bound` only)

- **Request:** `{op: "narrow", tools: [str] (≥ 1, distinct)}` or `{op: "derive"}`.
- **Result:** `ok {ep}`: a new end limited to `tools` ∩ the caller's tools (`narrow`), or to the caller's tools
  (`derive`), transferred with the answer. A name the caller lacks is left out, never added.

### 4.5 Settlement operations

Where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, `unsettled`, exactly as
[`tool.md`](tool.md) §4.2. `reconcile` is not offered.

### 4.6 What an approval binds to (README §6)

The MCP endpoint (binding), `invoke` with the `operation`, the tool's `digest` from the caller's last `list` as its
revision, `input_digest` of the request actually sent (`{operation, input}` after fixed fields, without `cred`), and
`scope`: the principal and scope of `cred` and, for a narrowed end, its tool list. A renewed reference of the same
principal and scope keeps the approval; another principal or scope does not. `expires` is the asker's. To have the
executor check the digest at the call, send it as `expect` (§5: sent by default on an approved call, and not atomic).

## 5. Results

**`list`, refused:**

| `why` | When |
|---|---|
| `store_unavailable` | the credential store could not be read; nothing sent |
| `bad_credential` | `cred` does not resolve for this resource |
| `unauthorized` | the server refused the credential |
| `unavailable` | the server could not be started or reached, `initialize` failed, or no usable answer came; it changes nothing outside (README §2 rule 4) |
| `rejected {code}` | the server answered `tools/list` with a JSON-RPC error |
| `unbound`, `bad_request` | `ends: bound` and the end carries nothing; `limit` or `cursor` malformed |

`list` is `uncertain` only where the class is `nonrepeatable` or `deduplicated` and the Worker was lost during the
call (one class per executor, decision A2).

**`invoke`, refused:**

| `why` | When |
|---|---|
| `bad_request` | `operation` not text, `input` not an object |
| `store_unavailable` | the credential store could not be read; nothing sent |
| `bad_credential` | no `cred`, or it does not resolve (wrong resource, other trust domain, expired) |
| `unauthorized` | the server refused the credential (HTTP 401/403, or an `unauthorized` error) |
| `unavailable` | the server could not be started or reached, or `initialize` failed; nothing sent |
| `invalid_params {message}` | JSON-RPC error -32602 (unknown tool, or arguments the server rejects): the tool did not run |
| `unsupported` | JSON-RPC error -32601: the server has no `tools/call` |
| `tool_changed {digest}` | `expect` was given and the tool's digest in a `tools/list` made in the same session just before differs (or, with `tools_fixed`, the tool is not one recorded at creation with that digest); `tools/call` not sent ; `digest` is the digest found, or `null` when the tool is not there |
| `not_permitted` / `unbound` | the end may not name this tool, or (with `ends: bound`) carries nothing |

- **`ok {error: true}`: the tool ran and reported a failure.** A JSON-RPC error with a code other than -32601/-32602
  (for example -32603) is not proof that nothing ran: `ok {content: [{type: "text", text: <message>}], error: true,
  rpc_error}`. It says nothing about what the tool changed before failing (decision A5). The call is not unsettled,
  because it has its result, but the caller must not read it as "nothing happened".
- **`uncertain`:** the request was sent and no usable answer came: the connection dropped, the server process died,
  the wait (`timeout_s`) ran out, or the answer could not be read. The tool may have run. It is never sent again by
  itself.
- **What `expect` guarantees, and what not** (decision B3): the tool was unchanged at a listing made just before the
  call, in the same session. **It is not atomic:** MCP has no atomic check of a revision, so a server that changes the
  tool between the two requests is not caught. It costs one `tools/list` per call, **except** where the executor's
  definition states `tools_fixed: true` (the operator guarantees the server's tools never change): then `expect` is
  checked against digests fixed at creation and no `tools/list` is sent.

**`describe`:** envelope refusals, `unbound` (a plain end of a `bound` executor). **`narrow`, `derive`:**
`unsupported` (`ends: open`), `unbound`, `bad_request`.

**Every operation:** `not_permitted` through the management end (any operation but `describe`); `ending` after the
executor accepted `Stop` (§8): it takes no new call, nothing was sent.

**Outcomes** (decision C.4.8):

| What happened | Answer |
|---|---|
| never sent (no store, bad reference, server not started or reachable, `initialize` failed) | `refused` |
| the server refused before running (401/403, JSON-RPC -32601 or -32602) | `refused` |
| the tool ran and reported a failure (`isError`), or the server reported another JSON-RPC error | `ok {error: true}` |
| sent, and no usable answer | `uncertain` |
| a Worker that cannot reach the server at all | no answer; another Worker serves the call |

**What the caller does:**

| Answer | What the caller does |
|---|---|
| `ok {error: false}` | use `content` and `structured` |
| `ok {error: true}` | the tool ran and failed; show it to whoever decides (a model sees it as a failed tool result) |
| `refused(bad_credential)` | ask Auth for a new reference, then send under a new key: nothing was sent |
| `refused(unauthorized)` | the principal lacks access at the server; Auth may need the user's consent |
| `refused(unavailable / store_unavailable)` | try later under a new key |
| `refused(invalid_params / unsupported / bad_request / tool_changed)` | fix the call; list again if the tool may have changed |
| `uncertain {call_id}` of `list` | list again under a new key; close the first `not_happened` with basis `no_effect` (§6) |
| `uncertain {call_id}` of `invoke` | the tool may have run. Settle it ([`tool.md`](tool.md) §6) before sending it again |
| `refused(ending)` | nothing was sent; this executor takes no new call. Use another MCP executor |

## 6. Effects

- **Effect class:** the executor's, fixed at creation from its definition: `nonrepeatable` unless the definition names
  a weaker one for a server known to honour it. For every class but `read` the call's `call_id` travels as
  `_meta.idempotencyKey`; `deduplicated` means the server honours it.
- **`list`** is `effect_free` and `repeat_safe`: an unknown one is closed `not_happened` with basis `no_effect`
  ([`tool.md`](tool.md) §5).
- **`invoke`** is `repeat_safe` only if the definition also says a repeat is safe under concurrent callers; `idempotent`
  alone does not. It is settled by `never_started`; by `inspected` only while fenced, with evidence from the server's
  side that decides what the tool did; or by `superseded {by}` under the conditions of [`tool.md`](tool.md) §6, where
  the definition states superseding is safe for this server, `by` has the same `operation`, `input`, principal and
  scope, and `by`'s result is `ok {error: false}` with no `rpc_error`. Otherwise `may_still_complete`, and the caller
  may still close it `happened`.
- **Kept:** each answer until its key is released; in the effect ledger, the request without `cred` and the result body
  up to 64 KiB (`docs/spec/programs.md` §5.1).

## 7. Concurrency

- **Order:** answers come in any order.
- **Repeat:** the recorded answer. A new key is a new call; [`tool.md`](tool.md) §6 says when that is safe.
- **`cred` and the call's identity:** the identity includes the principal and scope the reference stands for, never
  the secret. A renewed reference for the **same principal, resource and scope** is the same call; the same key with a
  reference of another principal or scope is `refused(conflict)`.
- **A list is the caller's.** The executor keeps none, so a caller's list is never stale by someone else's doing; it
  is stale when the server changed, which `fingerprint` shows.

## 8. Lifecycle

- **Creation:** by a Provider or a creator, with `server`, `resource`, the class, `ends`, `tools_fixed` (with the
  fixed digests), the stated limits, `timeout_s` (**[v0.1]** 1..300 s) and the management end (or none), all fixed
  then (`tool.md` §8).
- **Ending words (README §6)** (decision A1 of 28 December): only the `Stop` notice, and only through the management
  end. A `Stop` through any other end, a second `Stop`, and every other notice are read and have no effect (`tool.md`
  §8). An executor created with no management end accepts no `Stop` and is ended by its creator's lifecycle. After
  `Stop` it takes no new call: each is answered `refused(ending)`, except a repeat (its recorded answer) and, for
  classes other than `read`, `check_effect`, `record_resolution`, `unsettled`. Calls read before `Stop` are served and
  answered as usual, `uncertain` included. Then every end is given back and the executor ends. A call that reaches an
  end after that comes back to its sender unread (`returned`). Unsettled calls stay in the effect ledger, where the
  operator settles them (`tool.md` §3).
- **Three facts, kept apart:** `Stop` accepted; the executor ended (every end given back, terminated); the server
  sessions closed. A server session is the Worker's, never committed. It ends by the Worker's own rule (idle,
  failure, exit), not when the executor ends, and a call in flight at the server is not recalled.
- **Late answers [v0.1]** (README §8c). A server response that comes after `timeout_s` is never read: the client ends
  that stdio process, or drops that HTTP session and never reuses it. The call stays `uncertain` and is never sent
  again. A caller's own deadline ends its wait, not the call; the executor still answers and records.
- **Lifetime and clean-up:** an answer leaves when its key is released or its end given back; a narrowed or derived
  end leaves with its channel; ledger rows as [`tool.md`](tool.md) §8. Unsettled calls never leave by clean-up.

## 9. Limits

- **Size:** an answer is at most `bounds.result()` (255 KiB at the default commit limit). A larger `invoke` answer is
  cut to `ok {truncated, bytes}` (classes other than `read`). A larger `list` is cut at a tool boundary, with `next`.
- **Wait:** `timeout_s` (default 30, committed at creation) per request; past it, `uncertain`. It is a synchronous wait
  inside one activation, not a timed duty; **[v0.1]** its bound of 300 s keeps it inside an
  activation's budget.
- **What differs by server:** its tools and their schemas, per principal; the class; `dedup_ttl_ms` and
  `effect_deadline_ms` if the operator states them; the transport (stdio or HTTP), which callers never see.

## 10. Examples

An executor that holds an Auth end and an MCP end calls one tool:

```python
self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp"}, "credential")     # in a state function
...
self.call(ctx, s.mcp, {"op": "invoke", "operation": "word_stats",
                       "input": {"text": job.req["text"]}, "cred": s.cred}, "invoke", name)
...
if "ok" in out and out["ok"]["error"]:          # in the handler: the tool ran and failed
    self.answer_later(ctx, job, P.ok({"failed": out["ok"]["content"]}))
elif "uncertain" in out:                        # keep P.uncertain_call(out), or hand a resolver up
    ...
```

---

# Part II: reference implementation (`entelia/mcp`)

## II.1 What it provides

`Mcp` (`__init__.py`): one MCP server's tools as two operations, `list` and `invoke`, plus `describe`, `narrow`,
`derive` and, for non-read classes, settlement. It is built from the [`tool.md`](tool.md) library (Part II §II.2) and
owns its states: `SERVE`, `RECOVER`, `ADOPT`, `ENDING`, `ENDED` **[change 1]**.

**Library functions it uses** (`tool.md` §II.2): the envelope handlers H1–H11, H14–H16; `keep_what_came`, `repeated`
(extended by `Mcp.repeated`), `settle`, `upkeep`, `next_call`, `serve_call`, `lost_intents`, `recover`; the ledger
path (`ledger_call`, `invoke_once`, `invoke_again`); `orphans`, `adopt_due`, `adopt_found`; `act_local` with
`effects.serve`, `make_resolver`, `list_unsettled`; `described`, `revision`, `fences`, `bounds.fit`;
`timing.wait_plan`.

**Required:** no executor by call; a `cred` is a reference issued by Auth (`auth.md` §4), resolved in MCP's own Worker
(`credentials.resolve`). It spawns `std.wait` (`timing.md` Pattern B) for adoption only. Outside Entelia: the MCP server through an
`McpClient` (stdio or HTTP) as the Worker's `mcp_servers` configures it; the trust domain's credential store, read
only; the effect ledger unless `read`.

## II.2 Message inventory

| Message | Direction, end | Keyed | Answer forms |
|---|---|---|---|
| `call list` | in, bound or open end | yes | `ok {tools, left_out?, fingerprint, next?}`; refusals of §5; `uncertain` (lost Worker, non-read classes) |
| `call invoke` | in, bound or open end | yes | `ok {content, structured?, error, omitted?, rpc_error?}`; refusals of §5; `uncertain {call_id}` |
| `call describe` | in, bound or open end, `manage` | yes | `ok` (§4.3) |
| `call narrow`, `derive` | in, bound end | yes | `ok {ep}`; `unsupported`, `unbound`, `bad_request` |
| `call` settlement | in, calling or resolver end (non-read) | yes | `tool.md` §4.2 |
| `call` other op (`reconcile` included) | in | yes | `refused(unknown_op)` |
| any `call` through an unbound plain end | in | yes | `refused(unbound)` |
| any new `call` after `Stop` | in | yes | `refused(ending)` |
| `Stop` | in, `manage` (accepted once) or any other end (no effect) | no | none |
| `release`, `reply`, other notices, uninterpretable | in | — | as `tool.md` §II.2.1 |
| `woke {id}` | in, from a Wait it spawned | no | H16 |
| `reply`, a narrowed or derived end with its `ok`, resolver ends, `close` | out | — | — |
| spawn of a `std.wait` (adoption); a Wait's end given back | out, by `ADOPT`; given back by `ADOPT` or `ENDING` **[change 2]** | — | `woke {id}` (`timing.md` Part I) |
| every end given back over itself | out, in `ENDING` | — | — |

## II.3 Handlers

The library's envelope rows H1–H11, H14–H16 (`tool.md` §II.2.1) come first. X1–X7 are taken while `stopping` is false; X14–X15 replace
them once it is true; X13 comes before both.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| X1 [now] | `call`, any op but settlement through a resolver, `describe` included | calling end not in `narrowed`, not `manage`, `ends: bound` | answer later `refused(unbound)` | `Mcp.asked` → `tools_of` |
| X2 [now] | `call invoke` | `operation` text, `input` object, `expect` text; the tool in the end's list | answer later `refused(bad_request \| not_permitted)` when a check fails | `Mcp.asked` → `malformed` |
| X3 [now] | `call list` / `invoke`, valid | as X2; `list`: `limit ≥ 1`, `cursor` ours | `work += Job` | `Mcp.asked` → `ToolService.asked` |
| X4 [now] | `call describe` | envelope | `work += Job` | `Mcp.asked` → `ToolService.asked` |
| X5 [now] | `call narrow` / `derive` | `ends: open` → `refused(unsupported)`; `narrow`: `tools` a non-empty distinct list of text, else `refused(bad_request)` | `work += Job`, or answer later that refusal | `Mcp.asked` → `malformed` |
| X6 [now] | `call` settlement | resolver rights (H6) | `work += Job` | `ToolService.asked` |
| X7 [now] | `call reconcile` | — | answer later `refused(unknown_op)` | `Mcp.asked` |
| X10 [now] | `Stop` through an end other than `manage`, or a second `Stop`; other notices | — | `strays += 1` | `Mcp.on_stop`, `Service.on_other` |
| X12 [now] | `Stop` through `manage` | not `stopping` | `stopping = true` | `Mcp.on_stop` |
| X13 [now] | `call` through `manage` | op ≠ `describe` → `refused(not_permitted)`; `describe` after `Stop` → `refused(ending)` | answer later the refusal, or `work += Job` | `Mcp.asked` |
| X14 [now] | after `Stop`: a call with a kept entry (a repeat), or (non-read) `check_effect`, `record_resolution`, `unsettled` | `stopping` | `work += Job` | `Mcp.asked` |
| X15 [now] | after `Stop`: any other well-formed `call` | `stopping` | answer later `refused(ending)` | `Mcp.asked` |

## II.4 Private state

`McpState` is the library's `ToolState` (`tool.md` §II.2.7) plus these fields. **Format 6 → 7** [change 1].

| Field | Type, initial | Fact | Changed by | Invariant, max |
|---|---|---|---|---|
| `step` [change 1] | `SERVE \| RECOVER \| ADOPT \| ENDING \| ENDED`, `SERVE` | the control state | `ctx.enter` | `RECOVER` only while an `INTENT` exists |
| `server` [now] | `str`, `""` | the server's name in the Worker's `mcp_servers` | creator only | constant |
| `resource` [now] | `str`, `"mcp"` | what a `cred` must be issued for | creator only | constant |
| `effect` [now] | `str`, `"nonrepeatable"` | the class | creator only | constant |
| `ends` [now] | `"bound" \| "open"`, `"bound"` | whether ends are bound | creator only | constant |
| `timeout_s` [now] | `int`, 30 | the wait per request, past which a call is `uncertain` | creator only | constant; [change 3] 1..300 |
| `narrowed` [now] | `list[Bound {end, tools: [str] \| None}]`, the ends the creator named | with `ends: bound`, the ends that carry rights and their tools (`None`: every tool) | creator; `SERVE` adds in the commit of a `narrow`/`derive` `ok`; `closed` removes | each a live end; a made end's tools ⊆ its maker's; empty with `ends: open` |
| `limits` [now] | `Limits {effect_deadline_ms?, dedup_ttl_ms?, repeat_safe_invoke, supersedable_invoke}` | the server's stated guarantees (F1) | creator only | constant |
| `manage` [now] | `Endpoint \| None`, `None` | the management end | creator; cleared when its channel closes | never in `narrowed` |
| `stopping` [now] | `bool`, `false` | `Stop` came through `manage` | X12 | only false → true |
| `fixed_tools` [now] | `dict[str, str] \| None`, `None` | with `tools_fixed: true`, each tool's name and `digest` | creator only | constant |

No secret, URL credential or tool list for callers is ever in the state.

## II.5 State functions

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery, Worker lost before / after each commit | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 1] | serve each call once: `list`, `invoke`, `describe`, `narrow`, `derive`, settlement | creation; entered by the other states; a message | `connect` (configuration, the connection's own secret); `credentials.grant` and `credentials.resolve` (the store, read only); `client.session` (`initialize`, then `tools/list` and/or `tools/call`); the ledger unless `read` | `keep_what_came`; per call, as `tool.md` §II.3.1 | `RECOVER` (guard a); what `Mcp.select` names; else rest, no hint | `tool.md` §II.3.1; `nonrepeatable`: after the intent and before the reservation `never_started`, after it `uncertain`, never sent again. Sessions are the Worker's: a replacement Worker opens its own | `Mcp.serving` → `upkeep`, `keep_what_came`, `next_call`, `serve_call`, `Mcp.invoke`, `list_tools`, `call_tool`, `Mcp.local` |
| `RECOVER` [change 1] | answer `uncertain` once for each intent a lost activation left | an `INTENT` at `SERVE`'s start | the ledger | one per intent, with its reply; the last holds `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Mcp.recovering` → `lost_intents`, `recover` |
| `ADOPT` [change 1] | adopt the operator's resolutions for orphans; keep the adoption Wait | `Mcp.select`: `adopt_due`, or `wait_plan` for the adoption due asks for a change | the ledger (read); a Wait spawned or given back | one, with `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Mcp.adopting` → `orphans`, `adopt_due`, `adopt_found`, `timing.wait_plan` |
| `ENDING` [change 2] | give every end back once `Stop` came and nothing is owed | `Mcp.select`: `stopping` | transfer of each tracked Wait's end (cancel) | (b) one: the Waits given back; (c) one: the give-back with `enter(ENDED)` | `SERVE` (guard a), `ENDED` | before (c): the messages are read again and (a) or (c) holds again; after: `ENDED` | `Mcp.ending` |
| `ENDED` [now] | terminate | entered by `ENDING` | — | the first commit of an activation with no end in view | — | checked again | `Mcp.ended` |

**`LIST` and `INVOKE` are the two step sequences of `SERVE`, not states.** Each is one call to the same server,
answered in one commit by the same class path, with nothing left pending. A state each would add an activation at
every switch and no recovery point (README §8a: one serving state for independent calls).

**`Mcp.select`** [change 1] (replaces `after_serving`), a pure lookup: `ENDING` when `stopping`; else `ADOPT` under its
entry condition; else `None`.

**`SERVE`, the steps of one call** (`serve_call`; the class path of `tool.md` §II.3.1). Guards per call: `repeated`
(`Mcp.repeated`: a renewed reference of the same principal and scope gets the recorded answer, `renewed`) → the bound
→ `unfit` (the principal and scope of `cred` read from the store into the identity, never the secret;
`store_unavailable` on failure) → `reachable` (`connect`; `Unresolvable` leaves the call to another Worker) → the
ledger. A `nonrepeatable` executor records an intent for `list` too (`tool.md` §6: one class).

- **LIST** (`Mcp.invoke` → `list_tools`):
  1. Connect; the store unreadable → `refused(store_unavailable)`.
  2. With `cred`, resolve it (`secret`): `bad_credential` / `store_unavailable`. Else the connection's own secret.
  3. One session: `tools/list` from the server cursor in `cursor`, following `nextCursor` up to 64 pages, until
     `limit` or the answer's room.
  4. A JSON-RPC error → `refused(unauthorized | rejected {code})`; no usable answer (`Uncertain`) →
     `refused(unavailable)`.
  5. Filter by the end's tools; leave out what no state can hold (`left_out`); add each `digest`, the `fingerprint`,
     and `next` at a tool boundary.
- **INVOKE** (`Mcp.invoke` → `call_tool`):
  1. Resolve `cred` for `resource` in the server's trust domain (`secret`): `bad_credential` / `store_unavailable`.
  2. With `expect` and `fixed_tools`: compare, sending nothing; a different digest → `refused(tool_changed {digest})`.
     With `expect` and no `fixed_tools`: `tools/list` first in the same session; `tools/call` only if the tool is
     there unchanged, else `refused(tool_changed {digest})`.
  3. `tools/call {name, arguments, _meta.idempotencyKey: call_id}` (the key for every class but `read`).
  4. Map as §5: `Uncertain` during the listing → `refused(unavailable)`; after `tools/call` → `Unknown`, which is
     `uncertain`; an `error` → `rpc_error` (`refused(unauthorized | unsupported | invalid_params {message})` or
     `ok {error: true, rpc_error}`); a result → `ok {content, structured?, error, omitted?}` (`parts`).
- **Local:** `describe` (`Mcp.act_local` → `Mcp.describe`); `narrow`, `derive` (`Mcp.local`): duplicate the asking
  end, record `Bound(mine, tools)`, `ok {ep}`, all three in one commit, so the new end is recorded before any message
  can arrive on it.

**`ENDING` in order** (`Mcp.ending`):
- (a) `work`, `answers` or an `INTENT` entry (X14's repeats and settlement calls, read in this activation) → enter
  `SERVE`.
- (b) A tracked Wait → give back its end (`timing.md` rule B7), commit [change 2].
- (c) Give every end back (bound, plain, resolver, `manage`), close each channel given back with nothing unread, and
  `enter(ENDED)`. `UNCERTAIN` entries stay in the ledger. No server session is closed.

Callers that keep sending settlement calls keep MCP between `SERVE` and `ENDING` as long as they send; each is
answered.

### II.5.1 Backend interface

**`McpClient`** [now] (`backend.py`): `session(server, requests, secret) -> [response]`: one MCP session, `initialize`
first, then each JSON-RPC request. A request may be a function of the responses so far (`next_request`): a listing
that follows `nextCursor`, or a call sent only if the listing just before shows the tool unchanged. It raises
`NotSent` when nothing reached the server (not started, connect failed, `initialize` refused) and `Uncertain` for a
request sent whose response never came.

| Client | Sessions | Failure mapping |
|---|---|---|
| `StdioClient` (`client.py`) | one process per server and credential digest, reused; ended after `mcp_session_idle_s` (300 s), on failure, after `Uncertain`, at exit | a write that fails before sending → reopened once; the process closes, or no answer within `timeout_s`, or an unreadable answer after sending → `Uncertain`; minimal environment, credential as `MCP_TOKEN` |
| `HttpClient` (`http.py`) | one session per URL and credential digest; 404 on the session id → reopened and sent once more | connect error → `NotSent`; other transport error after sending → `Uncertain`; 401/403 → `unauthorized`; status ≥ 500 or no readable answer → `Uncertain` |

**[change 4]** A request from the server inside a session (a JSON-RPC message with a `method` and an `id`) is
answered by the client at once: `ping` with `{}`, any other with error -32601. Both clients declare no client
capabilities in `initialize`.

**A client never decides** which end may name which tool, the call's identity, the answer to a recorded call, or when
Entelia commits. It never sees a reference, only the resolved secret, and never writes it anywhere.

## II.6 Ends

- **Obtained:** its channel from creation; `narrowed` ends and `manage` named by the creator; the parent end of each
  Wait `ADOPT` spawns.
- **Passed:** a narrowed or derived end, a duplicate of the asking end, with its `ok` (`Mcp.local`); resolver ends
  (`tool.md`).
- **Given back:** a Wait no orphan needs by `ADOPT`; every Wait and every end in `ENDING`; a session's derived ends by the session when its target
  ends (`session.md` §4.4).
- **Narrowed:** `narrow` gives the intersection of the asked tools and the asker's; `derive` the asker's tools; a plain
  duplicate of a bound end gets nothing (X1). Ends stay bound per session target as now.

## II.7 Lifecycle, timed behaviour, late answers

- **Lifetime:** `Kept` entries and ledger rows as `tool.md` §II.10; a `narrowed` entry leaves when its channel closes;
  `manage` when its channel closes (after that the executor can no longer be stopped). A server session is the
  Worker's and ends after `mcp_session_idle_s`, on failure or after `Uncertain`.
- **Timed behaviour:** no timed setting of its own. `timeout_s` is a synchronous backend wait. Adoption (`adopt_ms`)
  is kept by `ADOPT`, as `tool.md` §II.10 (Pattern B); `ENDING` gives back a tracked Wait [change 2].
- **Late answers:** a server response after `timeout_s` is never read; the stdio process is ended, or the HTTP session
  dropped (`StdioClient.session`, `HttpClient.session`). A stale `woke` is dropped (H16).
- **Trust boundaries:** the tool list of an end is enforced only by this Worker's code (§3). The reference is resolved
  only for `resource` and the server's trust domain, by this Worker's code, which reads the store directly.

## II.8 Replaceability

An independent MCP executor honours Part I only: `list` and `invoke` with their answers and refusals by name; parts
carried or named in `omitted`; `digest`, `fingerprint`, `next`; `ends` and narrowing; the identity rule for `cred`;
`describe.listing`; `Stop` through `manage` only. It may use any MCP client or transport. Conformance from Part I
alone:
- every refusal and outcome by name; a fake server (stdio and HTTP) for each row of the outcomes table: not started,
  connect refused, `initialize` error, 401, -32601, -32602, -32603, `isError`, connection dropped after the request,
  process killed after the request, answer unreadable;
- listing: three pages; a tool too deep to hold; a list larger than the answer bound (cut with `next`); two
  credentials with different tools; `fingerprint` changes exactly when a tool changes;
- narrowing: a narrowed end cannot invoke or see other tools; a narrowed end of a narrowed end is never wider; a plain
  duplicate of a narrowed end, and a Registry `lookup` of a `bound` executor, are `unbound` for every operation,
  `describe` included; an executor created without `ends` is `bound`;
- ending: `Stop` through the management end ends the executor with every end given back; through any other end it
  changes nothing; a call after the give-back comes back `returned`;
- identity: the same key with a renewed reference of the same principal gets the recorded answer; another principal's
  is `conflict`;
- isolation: an executor written from Part I only (like `examples/compositions/word_count.py`) calls a tool and handles
  every answer against the stdio client, the HTTP client and an independently written fake MCP executor; no Registry,
  Provider or Agent.

**Traces.**
1. **Normal:** `call(0, list {cred: c})` → `ok {tools, fingerprint: f}`; `call(1, invoke {operation: "send", input,
   cred: c})` → commit intent `call_id=k` → reserve → `tools/call` with `_meta.idempotencyKey: k` → result → commit,
   `ok {content, error: false}`.
2. **Refused:** an expired reference → `refused(bad_credential)`; nothing sent. Through a plain duplicate of a bound
   end → X1 records `refused(unbound)`; upkeep sends it.
3. **Partly failed:** the tool answers `isError: true` → `ok {content: [{type: text, text: "quota exceeded"}],
   error: true}`.
4. **Ended:** `Stop` through `manage` (X12). `SERVE` answers an `invoke` read before `Stop`; a new `invoke` is
   `refused(ending)` (X15); a `check_effect` on `k` is served (X14); then `ENDING` gives back a tracked Wait, gives
   every end back, and `ENDED` terminates. `k` stays `UNCERTAIN` in the ledger.
5. **Recovered:** Worker lost after the reservation of `k` → next Worker: `uncertain {call_id: k}`, never sent again.

## II.9 Changes from d0172a4

1. **Its own states on the library** (`tool.md` §II.12 items 1–3). New `Mcp.serving` (`SERVE`), `Mcp.recovering`
   (`RECOVER`), `Mcp.adopting` (`ADOPT`), `Mcp.select` (replaces `after_serving`), the `step` field; format 6 → 7.
   Regression: `test_mcp_states_are_its_own`; `test_adoption_wait_is_kept_by_adopt_and_given_back_when_no_orphan_is_
   left`; `tests/test_state_formats.py`.
2. **Ending gives back every Wait.** `Mcp.ending` gives back each live Wait's end in (b), then every end, without
   waiting for own calls. Regression (`tests/test_mcp_reference.py`):
   `test_ending_with_a_live_adoption_wait_gives_it_back_before_every_end`.
3. **`timeout_s` within an activation.** `Mcp.check` refuses `timeout_s > 300`. Regression:
   `test_creation_with_timeout_s_above_300_is_refused`.
4. **Server requests answered.** `StdioClient._call` writes the answer to a server request read while it waits;
   `_Session.request` posts it for one found in a response stream (`_answer`). `ping` gets `{}`, anything else
   -32601, and the client goes on waiting for its own response. Regression (`tests/test_mcp_reference.py`, `tests/test_mcp_http.py`):
   `test_a_server_ping_during_a_call_is_answered_and_the_call_completes`;
   `test_a_sampling_request_from_the_server_is_refused_with_method_not_found`.
5. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
   `Kept.target`, `Kept.req_digest` in `McpState`'s `record`: the target of §7 (the principal and scope a credential
   reference stands for, never the reference nor its secret), the request without `cred` by its digest. Its calls name
   them where the library does (`Kept.named`), so an operator's recovery of a lost ledger rebuilds an open call's row as the call its `call_id`
   names. Format 7 → 8 (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the
   conformance layout). Tests: tool.md change 7's.
6. **`describe.sizes` [v0.1]** ([`tool.md`](tool.md) §II.12 change 10; owner's decision C8). `Mcp.describe` adds
   `sizes` (`ToolService.sizes`). No state changes, so no format bump. Tests: tool.md change 10's.

**Gaps found in the code:** none open beyond these. Every gap of the earlier version of this file (notices never read,
pagination ignored, non-text parts, `isError` refused, connect errors named `tool_error`, `input` unchecked, another
principal's reference taken as the same call) is closed at d0172a4.

---

## Open questions

Settled 26 to 28 December and written in above: C1, B3, A5, A2, the credential rule, C5, A1/A2 (`inspected`,
`superseded`), A1 (`Stop` through `manage`), D1, and the v0.1 scope (tools only).

None open in this file.
