# MCP: one MCP server's tools as operations of one executor

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) and
[`tool.md`](tool.md), and follows README §8. **[now]** is the code at `entelia-sel` `2534320`, with a `file:line`
reference; **[new]** is proposed. Formal and the Engine are not changed. Paths below are under
`packages/mcp/src/entelia_mcp/` unless written in full.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it does.** An MCP executor stands for one MCP server, named when the executor is made [now,
  `__init__.py:63-71`]. It lists the server's tools (`list`) and calls one (`invoke`), as the principal whose
  credential the caller passes.
- **What it does not do.**
  - It keeps no tool list for its callers. A list belongs to one caller and one identity, so the caller keeps it
    (decision C.4.8). The executor only says whether what it saw changed (`fingerprint`, `digest`).
  - It does not decide whether a tool may be called. Approval is the caller's (an Agent with Interaction); the
    executor gives what an approval binds to (§4).
  - It does not offer MCP resources, prompts, sampling or server-to-client requests. They wait (decision of
    25 December).
  - It does not choose the server or how it is reached: the Worker's configuration does, and a Worker that cannot
    reach it leaves the call to another Worker [now, `backend.py:15-16`].
- **An Agent uses it with no code of its own for MCP:** the tools come from `list`, each is called through the one
  operation `invoke {operation, input, cred}`, as any other Tool's operation.

## 2. Ends and authority

- **Authority at the server comes from the credential, never from the end.** A call carries `cred`, a reference that
  Auth issued for this executor's `resource` (default `"mcp"`) [now, `__init__.py:138-145`]. The MCP Worker resolves it
  to the principal's secret; the secret is never in a state, a commit, the journal, a message or the ledger, however
  short-lived (Formal `H_cred`, decision C5 of 27 December): only the opaque reference travels [now,
  `backend.py:10-13`]. Holding
  an MCP end without a valid reference lets a caller `list` only what the connection itself may see.
- **Which tools an end may use** depends on `ends`, fixed at creation [new] (decision C1 of 27 December):
  - `bound` (**the default**): only ends the executor recorded carry rights: those its creator named, and those it
    made by `derive` (the same tools) or `narrow {tools}` (a subset). A plain duplicate, including a Registry `lookup`,
    carries nothing: `refused(unbound)`, as a Workspace's (README §1). So a duplicate of a narrowed end never regains
    the full set. A bound end is passed explicitly by its holder.
  - `open` (today's behaviour, **only when the creator chooses it explicitly**): every end, a plain duplicate or a
    Registry `lookup` included, may `list` and `invoke` every tool. `narrow` is `refused(unsupported)`. Such an
    executor is passed to a helper only under `delegation: same`, and only if every tool of the server reaches nothing
    the helper's scope would not (decision C1 of 26 December).
- **What narrowing limits:** which tools an end may name, never what a tool reaches. A tool that reads files or runs
  commands at the server reaches what the server and the credential allow. No isolation beyond that is claimed.
- **Trust boundary:** the tool list of an end is kept by this executor's own Worker code; the server sees only the
  credential and enforces only what that credential allows.
- **How one is obtained:** from a Provider or the executor's creator, passed explicitly; an `open` one also from a
  Registry `lookup`. The
  tool list needs no Registry: `list` on the end is enough. **A `bound` one is never usable through a Registry**: a
  `lookup` gives a plain duplicate, which carries nothing. Its holder passes ends it made by `derive` or `narrow`; in
  a session it is a `scoped` service, and each target gets a `derive`d end ([`session.md`](session.md) §3.4). A
  Registry entry may still carry its description.

## 3. Operations

### 3.1 `list`

- **Request:** `{op: "list", cred?: str, limit?: int, cursor?: str}`.
  - `cred` [new]: the credential to list as; the server may show each principal other tools. Without it, the
    connection's own credential, if the operator configured one [now, `__init__.py:131`].
  - `limit`, `cursor` [new]: README §7. `cursor` is the `next` of an earlier answer; it is the server's own
    `nextCursor` (wrapped), so it is stable only as long as the server keeps it.
- **Result:** `ok {tools: [ToolEntry], left_out?: {name: why}, fingerprint: str, next?: str}`.
  - `ToolEntry` is `{name: str, description: str, input_schema: object, output_schema?: object, digest: str}`
    [now without `digest`, `__init__.py:134-137`].
  - `digest` [new]: `sha256` of the canonical JSON of the entry without `digest`. It is the tool's **revision**
    (README §6: for MCP the revision is per tool and comes with the listing, not from `describe.ops`).
  - `fingerprint` [new]: `sha256` of the sorted `[name, digest]` pairs of this answer, with `cursor`. MCP servers give
    no revision, so this names what was seen.
  - `left_out` [now, `__init__.py:49-60`]: a tool no state can hold (nested deeper than 64 levels, or not representable),
    named with why. The server's other tools stay usable.
  - `next` [new]: present if and only if the list was cut, by the server's pages, by `limit` or by the answer's size.
- **Refusals:**

| `why` | When | Status |
|---|---|---|
| `store_unavailable` | the credential store could not be read; nothing sent | [now, `__init__.py:128-129`] |
| `bad_credential` | `cred` does not resolve for this resource | [new] for `list` |
| `unauthorized` | the server refused the credential | [now, `__init__.py:133`] |
| `unavailable` | the server could not be started or reached, or its `initialize` failed; nothing sent | [new]; today `server_error` |
| `rejected: <code>` | the server answered `tools/list` with a JSON-RPC error | [new]; today `server_error` |

- **`uncertain`:** only where the class is `nonrepeatable` or `deduplicated` and the Worker was lost during the call
  (one class per executor, decision A2). `list` is `effect_free` and `repeat_safe`: the caller lists again under a new
  key, and closes the old call `not_happened` with basis `no_effect` ([`tool.md`](tool.md) §3.2).
- **Repeat:** the recorded answer. A new key lists again. **Effect class:** the executor's.

### 3.2 `invoke`

- **Request:** `{op: "invoke", operation: str, input?: object (default {}), cred?: str}`.
  - `operation`: the tool's name, as listed.
  - `expect?: str` [new]: the tool's `digest` from the caller's last `list` (below). A caller that had the call
    approved sends it by default (decision B3 of 27 December); a client driven by `describe.listing` puts the entry's
    `digest` there (`expect_field`, §3.3).
  - `cred` and the call's identity: a renewed reference for the **same principal, resource and scope** leaves the same
    call [now, `__init__.py:118-119`, where any `cred` does]. [new] The identity includes the principal and scope the
    reference stands for (read from the store before the intent, never the secret): the same key with a reference of
    another principal or scope is `refused(conflict)`, and an approval given for one principal never covers another.
- **Result:** `ok {content: [Part], structured?: any, error: bool, omitted?: [{index: int, type: str, bytes?: int}]}`.
  - `Part` [new] is one of `{type: "text", text: str}`, `{type: "resource_link", uri: str, name?: str, mime_type?: str}`,
    `{type: "resource", uri: str, mime_type?: str, text: str}`.
  - A part of another type (`image`, `audio`, a binary resource) is not carried; it is named in `omitted`, never dropped.
  - `structured`: the server's `structuredContent`, always when present [new].
  - `error: true` when the server's result says `isError` [new]: **the tool ran and reported a failure.** It is a
    result, judged by the caller.
- **Refusals:**

| `why` | When | Status |
|---|---|---|
| `bad_request` | `operation` not text, `input` not an object | [new] |
| `store_unavailable` | the credential store could not be read; nothing sent | [now, `__init__.py:140-141`] |
| `bad_credential` | no `cred`, or it does not resolve (wrong resource, other trust domain, expired) | [now, `__init__.py:142-145`] |
| `unauthorized` | the server refused the credential (HTTP 401/403, or an `unauthorized` error) | [now, `__init__.py:149-150`] |
| `unavailable` | the server could not be started or reached, or `initialize` failed; nothing sent | [new]; today `tool_error` |
| `invalid_params: <message>` | JSON-RPC error -32602 (unknown tool, or arguments the server rejects): the tool did not run | [new]; today `tool_error` |
| `unsupported` | JSON-RPC error -32601: the server has no `tools/call` | [new]; today `tool_error` |
| `tool_changed {digest}` | `expect` was given and the tool's digest in a `tools/list` made in the same session just before differs (or, with `tools_fixed`, the tool is not one recorded at creation with that digest); `tools/call` not sent | [new] |
| `not_permitted` / `unbound` | the end may not name this tool, or (with `ends: bound`) carries nothing | [new] |
| `tool_error` | [now] `isError`, or any JSON-RPC error (`__init__.py:151-152`) | removed: see `error: true`, the rows above, and below |

  A JSON-RPC error with another code (for example -32603, internal error) is not proof that nothing ran. [new] It is
  `ok {content: [{type: "text", text: <message>}], error: true, rpc_error: {code: int, message: str}}`: the server
  ended the call and reported a failure. It says nothing about what the tool changed before failing (decision A5): the
  call is not unsettled, because it has its result, but the caller must not read it as "nothing happened".
- **What `expect` guarantees, and what not** (decision B3): the tool was unchanged at a listing made just before the
  call, in the same session. **It is not atomic:** it does not close the window inside the server, because MCP has no
  atomic check of a revision, so a server that changes the tool between the two requests is not caught. It costs one
  `tools/list` per call, **except** where the executor's definition states `tools_fixed: true` (the operator
  guarantees the server's tools never change): then the executor checks `expect` against the digests fixed in its
  state at creation and sends no `tools/list` (decision B3 of 27 December). A server whose tools may change is never
  declared `tools_fixed`.
- **`uncertain`:** the request was sent and no usable answer came: the connection dropped, the server process died, the
  wait (`mcp_timeout_s`, default 30 s) ran out, or the answer could not be read [now, `backend.py:18-21`]. The tool may
  have run. It is never sent again by itself.
- **Repeat:** the recorded answer. A new key is a new call; [`tool.md`](tool.md) §6 says when that is safe.
- **Effect class:** the executor's, fixed at creation from its definition: `nonrepeatable` unless the definition names
  a weaker one for a server known to honour it [now, `__init__.py:67-71`, `__init__.py:89-90`]. `invoke` is
  `repeat_safe` only if that definition also says a repeat is safe under concurrent callers; `idempotent` alone does
  not. For every class but
  `read` the call's `call_id` travels as `_meta.idempotencyKey` [now, `__init__.py:146-148`]; `deduplicated` means the
  server honours it.

### 3.3 `describe` [new]

- **Request:** `{op: "describe"}`.
- **Result:** `ok {server: str, resource: str, list_needs_cred: bool, ends: "open" | "bound", tools_fixed: bool, effects: Effects, listing: ListingRule, narrowed?: [str]}`.
  - `tools_fixed`: as fixed at creation (§3.2, `expect`).
  - `resource`: what Auth must grant for `cred`.
  - `list_needs_cred`: whether the connection has no credential of its own, so `list` without `cred` shows nothing.
  - `effects`: as [`tool.md`](tool.md) §4; `effect_free: ["list"]`; `repeat_safe` is `["list"]`, plus `invoke` only as
    the definition states; `supersedable` is empty, plus `invoke` only if the definition states superseding is safe
    for this server (§3.5); `reconcile` is always `false` (MCP has no way to ask what became of a call [now,
    `__init__.py:92-94`]); `fences` holds `deadline` only if the operator states that the server refuses requests older
    than `effect_deadline_ms`, and `process_gone` only for a stdio server.
  - No `ops` revisions: the server's tools change per principal and over time, so each tool's revision is its
    `digest` in `list`.
  - `listing` [new]: what a client needs to make one tool entry per listed tool, as data (`agent.md` I.3,
    "Listings"): `{list_op: "list", operation: "invoke", name_field: "operation", input_field: "input",
    expect_field: "expect", answer: "content", credential: {resource: <resource>, field: "cred"}}`. Fixed for every MCP
    executor. `expect_field` names where a client puts the listed entry's `digest` on an approved call.
  - `narrowed`: the tools this end is limited to, if it is narrowed.
- **Class:** local; no server call.

### 3.4 `narrow`, `derive` [new] (`ends: bound` only)

- **Request:** `{op: "narrow", tools: [str] (≥ 1, distinct)}` or `{op: "derive"}`.
- **Result:** `ok {ep}`: a new end limited to `tools` ∩ the caller's tools (`narrow`), or to the caller's tools
  (`derive`), transferred in the commit of the answer. A name the caller lacks is left out, never added.
- **Refused:** `unsupported` (`ends: open`), `unbound`, `bad_request`. **Class:** local; no server call.

### 3.5 Settlement operations

Where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, `unsettled`, exactly as
[`tool.md`](tool.md) §3.2. For `list`: `no_effect`. For `invoke`: `never_started`; `inspected` only while fenced, with
evidence from the server's side that decides what the tool did (the executor cannot judge it; the caller's evidence is
recorded); or `superseded {by}` only while fenced, where the definition states superseding is safe for this server,
`by` went through the same end with the same `operation`, `input`, principal and scope, and `by`'s result is
`ok {error: false}` with no `rpc_error`. Otherwise `may_still_complete`, and the caller may still close it `happened`.

## 4. Capabilities

- **What an approval binds to** (README §6): the MCP endpoint (binding), `invoke` with the `operation`, the tool's
  `digest` from the caller's last `list` as its revision, `input_digest` of the request actually sent
  (`{operation, input}` after fixed fields, without `cred`), and `scope`: the principal and scope of `cred` and, for a
  narrowed end, its tool list. A renewed reference of the same principal and scope keeps the approval; another
  principal or scope does not. `expires` is the asker's. To have the executor check the digest at the call, send it as
  `expect` (§3.2), with the limits stated there; an approved dynamic call carries it by default.
- **What differs by server:** its tools and their schemas, per principal; the class; `dedup_ttl_ms` and
  `effect_deadline_ms` if the operator states them [now, `__init__.py:104-108`]; the transport (stdio or HTTP), which
  callers never see.

## 5. Guarantees and limits

- **Outcomes** (decision C.4.8):

| What happened | Answer |
|---|---|
| never sent (no store, bad reference, server not started or reachable, `initialize` failed) | `refused` |
| the server refused before running (401/403, JSON-RPC -32601 or -32602) | `refused` |
| the tool ran and reported a failure (`isError`), or the server reported another JSON-RPC error | `ok {error: true}` |
| sent, and no usable answer | `uncertain` |
| a Worker that cannot reach the server at all | no answer; another Worker serves the call |

- **A list is the caller's.** The executor keeps none, so a caller's list is never stale by someone else's doing;
  it is stale when the server changed, which `fingerprint` shows.
- **Size:** an answer is at most `bounds.result()` (255 KiB at the default commit limit). A larger `invoke` answer is
  cut to `ok {truncated, bytes}` (classes other than `read`) [now, `std/src/entelia_std/bounds.py:151-173`]. [new] A
  larger `list` is cut at a tool boundary, with `next`.
- **Order:** answers come in any order.
- **Kept:** each answer until its key is released; in the effect ledger, the request without `cred` and the result
  body up to 64 KiB [now, `docs/spec/programs.md` §5.1].
- **Lifetime and clean-up:** an answer leaves when its key is released or its end given back; a narrowed or derived end
  leaves `narrowed` when its channel closes; a Worker's server session ends after `mcp_session_idle_s` (300 s) idle
  [now, `client.py:6-10`]; ledger rows as [`tool.md`](tool.md) §5. Unsettled calls never leave by clean-up.

## 6. Failure and recovery as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok {error: false}` | use `content` and `structured` |
| `ok {error: true}` | the tool ran and failed; show it to whoever decides (a model sees it as a failed tool result) |
| `refused(bad_credential)` | ask Auth for a new reference, then send under a new key: nothing was sent |
| `refused(unauthorized)` | the principal lacks access at the server; Auth may need the user's consent (`authorize {url}`) |
| `refused(unavailable / store_unavailable)` | try later under a new key |
| `uncertain {call_id}` of `list` | list again under a new key; close the first call `not_happened`, basis `no_effect` |
| `refused(invalid_params / unsupported / bad_request / tool_changed)` | fix the call; list again if the tool may have changed |
| `uncertain {call_id}` of `invoke` | the tool may have run. Settle it ([`tool.md`](tool.md) §6) before sending it again |

## 7. Endpoint rules

- No endpoint is passed in answers, except resolver ends ([`tool.md`](tool.md) §7) and [new] the end made by `narrow`
  or `derive`, transferred in the commit of its `ok`.
- A caller gives its end back when done. A narrowed end goes back the same way.
- **Ending words (README §6):** none accepted. The executor is ended by its creator (a Provider, or whoever spawned
  it).

## 8. Use with no Agent

`examples/compositions/word_count.py` holds an Auth end and an MCP end and calls one tool:

```python
self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp"}, "credential")
...
self.call(ctx, s.mcp, {"op": "invoke", "operation": "word_stats",
                       "input": {"text": job.req["text"]}, "cred": s.cred}, "invoke", name)
...
if "ok" in out and out["ok"]["error"]:          # [new] the tool ran and failed
    self.answer_later(ctx, job, P.ok({"failed": out["ok"]["content"]}))
elif "uncertain" in out:                        # keep P.uncertain_call(out), or hand a resolver up
    ...
```

---

# Part II: internal design (the current `entelia/mcp` package)

## 1. State

`McpState` (`__init__.py:63-71`) is [`tool.md`](tool.md) Part II's `ToolState` plus:

| Field | Type | Initial | Meaning |
|---|---|---|---|
| `format` | `int` | 4 | of this state |
| `server` | `str` | `""` | the server's name in the Worker's `mcp_servers` |
| `resource` | `str` | `"mcp"` | what a `cred` must be issued for |
| `effect` | `str` | `"nonrepeatable"` | the class, fixed at creation |
| `ends` | `"open" \| "bound"` | `"bound"` | [new] fixed at creation; `open` only when the creator asks for it |
| `narrowed` | `dict[Endpoint, list[str] \| None]` | the creator's ends, `None` | [new] (`bound` only) by the executor's end: its tools; `None` is every tool |
| `limits` | `{effect_deadline_ms?, dedup_ttl_ms?, repeat_safe_invoke: bool, supersedable_invoke: bool}` | from the definition | [new] fixed at creation (F1); [now] read from the Worker's configuration (`__init__.py:104-108`) |
| `fixed_tools` | `dict[str, str] \| None` | `None` | [new] with `tools_fixed: true`, each tool's name and `digest`, given in the definition at creation; `expect` is checked against it |

**Invariants.** `effect` never changes after creation (`__init__.py:89-90`). No secret or URL credential in the state.
[new] Each end in `narrowed` is a live end of this executor; a narrowed end's list is a subset of the list of the end
it was made from; with `ends: open`, `narrowed` is empty. **Rest and termination:** as every Tool.

## 2. Handlers

Those of `ToolService` ([`tool.md`](tool.md) Part II §2). `OPS = {"list", "invoke"}` [now, `__init__.py:82`], plus
the settlement operations unless the class is `read`. [new] `describe`, `narrow`, `derive`. With `ends: bound`, a call
through an end not in `narrowed` is `refused(unbound)`, and one naming a tool outside its list `refused(not_permitted)`,
in the handler, with nothing recorded; a `list` through it answers only its tools.

## 3. Transitions and control states

`serve` of `ToolService`. `invoke` of the executor (`__init__.py:124-155`):
1. Connect: the server's configuration and its own secret (`connect`, `__init__.py:18-36`); the store unreadable →
   `refused(store_unavailable)`.
2. `list`: one session with `tools/list` (no cursor), as the connection's own credential; a JSON-RPC error →
   `refused(unauthorized | server_error)`; else the listing, with what cannot be held left out.
3. `invoke`: resolve `cred` for `resource` in the server's trust domain (`trusted`, `__init__.py:39-46`); failures →
   `store_unavailable` or `bad_credential`. One session with `tools/call {name, arguments, _meta.idempotencyKey}`.
4. Map the response: `unauthorized` → refused; any JSON-RPC error or `isError` → `refused(tool_error)`; else
   `ok {content: [text…], structured?}`, where `structured` is given only if no part had text (`__init__.py:153-155`).

[new] Step 2 starts from the server cursor carried in `cursor`, follows `nextCursor` within the same session until
`limit` or the answer's room is used, takes `cred`, and adds `digest` and `fingerprint`. Step 3 reads the reference's
principal and scope from the store before the intent and puts them in the identity; with `expect`, it sends
`tools/list` in the same session first and stops with `tool_changed` if the digest differs (with `fixed_tools`, it
compares with that instead and sends no `tools/list`). Step 4 maps as §3.2 and §5
of Part I.

## 4. Ends held, lent and given back

Those of `ToolService`. [new] `narrowed` ends: made by duplicating the asking end's channel and recorded before any
message can arrive on them, in the commit of the `ok` (as Workspace `narrow` does); closed like any returned end, and
then removed from `narrowed`.

## 5. Backend contract

**[now] `McpClient`** (`backend.py:38-42`): `session(server, requests, secret) -> [response]`: one MCP session,
`initialize` first, then each JSON-RPC request; an `initialize` that fails answers every request with that error.
It raises `Uncertain` for a request sent whose response never came (`backend.py:18-21`, `backend.py:34-35`).

| Client | Sessions | Failure mapping |
|---|---|---|
| `StdioClient` (`client.py`) | one process per server and credential digest, reused; ended after `mcp_session_idle_s` (300 s), on failure, after `Uncertain`, at exit (`client.py:6-10`) | write fails before sending → reopen once (`client.py:141-148`); process closes or answer unreadable after sending → `Uncertain` (`client.py:182-192`); minimal environment, credential as `MCP_TOKEN` (`client.py:90`) |
| `HttpClient` (`http.py`) | one session per URL and credential digest; 404 on the session id → reopened and sent once more (`http.py:126-131`) | connect error → error answer (`http.py:85-86`); other transport error after sending → `Uncertain` (`http.py:87-89`); 401/403 → `unauthorized` with `WWW-Authenticate` (`http.py:91-93`); status ≥ 500 or no readable answer → `Uncertain` (`http.py:132-134`) |

**[new] What a client must say.** Each result is one of: `NotSent` (could not start, connect or initialize),
`Rejected(kind)` (401/403, JSON-RPC -32601/-32602), a JSON-RPC response (the tool ran: `result`, possibly `isError`, or
another error code), or `Unknown` (sent, no usable answer). Any exception from the client counts as `Unknown`, except
`NotSent`, which a client raises only when it knows nothing was written to the server.

## 6. Worker realization

- **`nonrepeatable`** (the default): as [`tool.md`](tool.md) Part II §6. `list` too goes through an intent and the
  ledger, because a `nonrepeatable` Tool has no reads (`std/src/entelia_std/tool.py:94-95`).
- **`deduplicated`:** a call is sent again with the same `_meta.idempotencyKey` while `dedup_ttl_ms` allows; then
  `uncertain`.
- **`idempotent`, `read`:** a call is sent again after a lost Worker. [now] `Uncertain` is retried 3 times at once by
  `invoke_again`, then `refused(program_error)` for `idempotent` (`std/src/entelia_std/tool.py:349-358`); [new]
  `uncertain`, per [`tool.md`](tool.md).
- **Sessions are the Worker's,** never committed: a replacement Worker opens its own (`http.py:16-17`).

## 7. Traces

1. **Normal:** `call(0, list {cred: c})` → `ok {tools, fingerprint: f}`; `call(1, invoke {operation: "send", input, cred: c})`
   → commit intent `call_id=k` → reserve → `tools/call` with `_meta.idempotencyKey: k` → result → commit, `ok {content, error: false}`.
2. **Refused:** `call(2, invoke …)` with an expired reference → `refused(bad_credential)`; nothing sent.
3. **Partly failed:** the tool answers `isError: true` → `ok {content: [{type: text, text: "quota exceeded"}], error: true}`.
4. **Stopped:** the HTTP connection drops after the POST → `Uncertain` → `uncertain {call_id: k}`; the session is closed
   and never reused.
5. **Recovered:** Worker lost after the reservation of `k` → next Worker: `uncertain {call_id: k}`, never sent again;
   the caller settles it or hands a resolver up.

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| 1 | `isError` → `refused(tool_error)` (`__init__.py:151-152`) | `ok {…, error: true}` |
| 2 | server not started, connect error, failed `initialize` → `refused(tool_error)` or `server_error` (`client.py:95-98`, `http.py:85-86`, `__init__.py:132-133`) | `refused(unavailable)` |
| 3 | every JSON-RPC error → `refused(tool_error)` | -32601/-32602 refused by name; other codes `ok {error: true, rpc_error}` |
| 4 | content: only `text` of each part, `null` for any other part (`__init__.py:153`) | typed parts; other types named in `omitted` |
| 5 | `structured` only when no part has text (`__init__.py:154-155`) | always when present |
| 6 | `list` takes no `cred`; uses the connection's secret (`__init__.py:131`) | `cred` |
| 7 | `list` reads only the first page of `tools/list` (`__init__.py:131`, `params: {}`) | follows `nextCursor`; `{limit?, cursor?}`, cut with `next` |
| 13 | an `uncertain` `list` can only be settled `happened` by statement | `list` `effect_free`: closed with basis `no_effect` |
| 8 | no revision of a tool or a list | `digest` per tool, `fingerprint` per answer |
| 9 | no `describe` | `describe` |
| 10 | every end may call every tool | `ends: bound` by default, with `narrow`/`derive`, plain duplicates unbound; `ends: open` keeps today's behaviour when chosen explicitly |
| 14 | `cred` is left out of the identity, whatever principal it stands for (`__init__.py:118-119`) | principal and scope in the identity |
| 15 | no check of a tool's digest at the call | `expect` → `tool_changed`, sent by default on approved calls; no re-list with `tools_fixed` |
| 16 | `effect_deadline_ms`, `dedup_ttl_ms` from the Worker's configuration (`__init__.py:104-108`) | in state at creation |
| 11 | `invoke` input not checked: a non-object `input` goes to the server | `refused(bad_request)` |
| 12 | `backend.py:10-12` says the connection's secret is used when a call carries no credential; the code refuses `invoke` without one (`__init__.py:144-145`) | the code's behaviour, and the comment corrected |

## 9. Tests that prove it

- **Outcomes:** a fake server (stdio and HTTP) for each row of the Part I §5 table: not started, connect refused,
  `initialize` error, 401, -32601, -32602, -32603, `isError`, connection dropped after the request, process killed after
  the request, answer unreadable. Check the answer, and that the tool never runs twice for `nonrepeatable`.
- **Parts:** a server answering text, resource links, an image and structured content; nothing dropped silently.
- **Listing:** three pages of tools; a tool too deep to hold; a list larger than the answer bound (cut with `next`); the
  same server listed under two credentials with different tools; `fingerprint` changes exactly when a tool changes.
- **Narrowing:** a narrowed end cannot invoke or see other tools; a narrowed end of a narrowed end is never wider; a
  plain duplicate of a narrowed end (and a Registry `lookup` of a `bound` executor) is `unbound`.
- **Identity:** the same key with a renewed reference of the same principal gets the recorded answer; with another
  principal's, `conflict`. `expect` with a changed tool sends no `tools/call`; with `tools_fixed`, no `tools/list` is
  sent and an unknown digest is `tool_changed`.
- **Defaults:** an executor created without `ends` is `bound`; a Registry `lookup` of it is `unbound`.
- **Worker lost** after each commit of `invoke` and of `list`: one answer per key, one `tools/call` at most.
- **Isolation:**
  - from Part I alone: an executor written from Part I only (like `word_count.py`) calls a tool and handles every answer;
  - internals changed: the same tests pass with `McpState` laid out differently and the stdio pool replaced;
  - backend swapped: the same caller passes against the stdio and the HTTP client and an independently written fake
    MCP executor, with no change;
  - no Registry, Provider or Agent: the caller holds only an MCP end and an Auth end from a test creator;
  - counterpart failure: a server restart and a Worker restart are seen only through the published answers.

---

## Open questions

Settled 26 December and written in above: C1 (`narrow` with `ends: bound`), B3 (`expect`), A5 (other JSON-RPC errors
are `ok {error: true}`, apart from settlement), A2 (`list` stays under the executor's one class), the credential rule.
Images and binary parts wait (decided earlier). Settled 27 December and written in above: C1 (`bound` by default,
`open` an explicit choice), B3 (`expect` by default on approved dynamic calls, not atomic, no re-list with
`tools_fixed`; `expect_field` in `listing`), C5 (no secret in commits, journal or messages), A1/A2 (`inspected` and
`superseded` for `invoke`).

None open.

## Gaps found in the code

- `tools/list` pagination is ignored: tools after the server's first page are silently missing (`__init__.py:131`).
- Non-text content parts become `null` in `content`, and `structuredContent` is hidden when any text exists
  (`__init__.py:153-155`).
- A stdio server whose command cannot be started raises from `subprocess.Popen` (`client.py:91-92`): nothing was sent,
  yet a `nonrepeatable` executor answers `uncertain`, and an `idempotent` one `program_error`.
- A connect error before sending is `refused(tool_error)`, the same name as a tool's own failure (`http.py:85-86`,
  `__init__.py:151-152`).
- `invoke` does not check that `operation` is text and `input` an object (`__init__.py:146-148`).
- A same-key call with another principal's reference is taken as the same call (`__init__.py:118-119`).
- The comment on credentials in `backend.py:10-12` does not match the code.
