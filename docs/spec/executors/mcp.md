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

- **Every end of an MCP channel carries the same rights** [now]: `list`, `invoke`, `describe` [new], and, where the
  class is not `read`, the settlement operations of [`tool.md`](tool.md) §3.2 for its own calls. A duplicate can do
  what the original can.
- **Authority at the server comes from the credential, never from the end.** A call carries `cred`, a reference that
  Auth issued for this executor's `resource` (default `"mcp"`) [now, `__init__.py:138-145`]. The MCP Worker resolves it
  to the principal's secret; the secret is never in a state, a message or the ledger [now, `backend.py:10-13`]. Holding
  an MCP end without a valid reference lets a caller `list` only what the connection itself may see.
- **[new, for decision] `narrow {tools: [str]}`** makes a new end that may `list` and `invoke` only the named tools.
  From a narrowed end only a narrower one can be made. This is what a parent passes to a subagent, so that an MCP
  server is no route around the parent's limits (master plan C.5.5). Without it, every holder of an MCP end may call
  every tool of the server.
- **How one is obtained:** from a Registry `lookup`, a Provider, or the executor that made it. The tool list needs no
  Registry: `list` on the end is enough.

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
  (§5, [`tool.md`](tool.md) open question 4). `list` is **repeat-safe** (it has no outside effect; `describe.effects.repeat_safe`
  names it): the caller lists again under a new key, then closes the old call with `record_resolution`
  `not_happened` (basis `repeatable`) or `happened`, so it does not count against the bound.
- **Repeat:** the recorded answer. A new key lists again. **Effect class:** the executor's; `list` is repeat-safe in
  every class.

### 3.2 `invoke`

- **Request:** `{op: "invoke", operation: str, input?: object (default {}), cred?: str}`.
  - `operation`: the tool's name, as listed.
  - `cred` is not part of the call's identity: the same call sent again with a renewed reference is the same call
    [now, `__init__.py:118-119`].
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
| `tool_error` | [now] `isError`, or any JSON-RPC error (`__init__.py:151-152`) | removed: see `error: true`, the rows above, and below |

  A JSON-RPC error with another code (for example -32603, internal error) is not proof that nothing ran. [new] It is
  `ok {content: [{type: "text", text: <message>}], error: true, rpc_error: {code: int, message: str}}`: the server
  ended the call and reported a failure.
- **`uncertain`:** the request was sent and no usable answer came: the connection dropped, the server process died, the
  wait (`mcp_timeout_s`, default 30 s) ran out, or the answer could not be read [now, `backend.py:18-21`]. The tool may
  have run. It is never sent again by itself.
- **Repeat:** the recorded answer. A new key is a new call; [`tool.md`](tool.md) §6 says when that is safe.
- **Effect class:** the executor's, fixed at creation from its definition: `nonrepeatable` unless the definition names
  a weaker one for a server known to honour it [now, `__init__.py:67-71`, `__init__.py:89-90`]. For every class but
  `read` the call's `call_id` travels as `_meta.idempotencyKey` [now, `__init__.py:146-148`]; `deduplicated` means the
  server honours it.

### 3.3 `describe` [new]

- **Request:** `{op: "describe"}`.
- **Result:** `ok {server: str, resource: str, list_needs_cred: bool, effects: Effects, narrowed?: [str]}`.
  - `resource`: what Auth must grant for `cred`.
  - `list_needs_cred`: whether the connection has no credential of its own, so `list` without `cred` shows nothing.
  - `effects`: as [`tool.md`](tool.md) §4; `repeat_safe` is `["list"]`, plus `invoke` when the class is
    `idempotent`; `reconcile` is always `false` (MCP has no way to ask what became of a call [now,
    `__init__.py:92-94`]).
  - No `ops` revisions: the server's tools change per principal and over time, so each tool's revision is its
    `digest` in `list`.
  - `narrowed`: the tools this end is limited to, if it is narrowed.
- **Class:** local; no server call.

### 3.4 Settlement operations

Where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, [new] `unsettled`, exactly as
[`tool.md`](tool.md) §3.2. `check_effect(not_happened)` can be allowed only by basis `never_started`, `deadline` (if the
operator states `effect_deadline_ms` for the server) or `repeatable` [new] (for `list` in every class, for `invoke`
only when the class is `idempotent`); otherwise `may_still_complete`.

## 4. Capabilities

- **What an approval binds to** (README §6): the MCP endpoint (binding), `invoke` with the `operation`, the tool's
  `digest` from the caller's last `list` as its revision, `input_digest` of the whole `input`, and `scope`: the
  authority of the end the call goes through, which for MCP is the principal of `cred` and, for a narrowed end, its
  `narrowed` list. How long the approval lasts (`expires`) is the asker's, not the executor's. The executor cannot
  prove that the server did not change the tool between `list` and `invoke` (open question 2).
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

## 6. Failure and recovery as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok {error: false}` | use `content` and `structured` |
| `ok {error: true}` | the tool ran and failed; show it to whoever decides (a model sees it as a failed tool result) |
| `refused(bad_credential)` | ask Auth for a new reference, then send under a new key: nothing was sent |
| `refused(unauthorized)` | the principal lacks access at the server; Auth may need the user's consent (`authorize {url}`) |
| `refused(unavailable / store_unavailable)` | try later under a new key |
| `uncertain {call_id}` of `list` | list again under a new key; then `record_resolution` `not_happened` (basis `repeatable`) or `happened` for the first call |
| `refused(invalid_params / unsupported / bad_request)` | fix the call; list again if the tool may have changed |
| `uncertain {call_id}` of `invoke` | the tool may have run. Settle it ([`tool.md`](tool.md) §6) before sending it again |

## 7. Endpoint rules

- No endpoint is passed in answers, except resolver ends ([`tool.md`](tool.md) §7) and [new] the end made by `narrow`,
  transferred in the commit of its `ok`.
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
| `narrowed` | `dict[Endpoint, list[str]]` | `{}` | [new] by the executor's end: the tools it is limited to |

**Invariants.** `effect` never changes after creation (`__init__.py:89-90`). No secret or URL credential in the state.
[new] Each end in `narrowed` is a live end of this executor; a narrowed end's list is a subset of the list of the end
it was made from. **Rest and termination:** as every Tool.

## 2. Handlers

Those of `ToolService` ([`tool.md`](tool.md) Part II §2). `OPS = {"list", "invoke"}` [now, `__init__.py:82`], plus
the settlement operations unless the class is `read`. [new] `describe`, `narrow`; a call through a narrowed end naming a
tool outside its list is answered `refused(not_permitted)` in the handler, with nothing recorded; a `list` through it
answers only its tools.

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
`limit` or the answer's room is used, takes `cred`, and adds `digest` and `fingerprint`. Step 4 maps as §3.2 and §5 of Part I.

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
| 13 | an `uncertain` `list` can only be settled `happened` by statement | `list` repeat-safe: basis `repeatable` after a retry |
| 8 | no revision of a tool or a list | `digest` per tool, `fingerprint` per answer |
| 9 | no `describe` | `describe` |
| 10 | every end may call every tool | `narrow {tools}` (for decision) |
| 11 | `invoke` input not checked: a non-object `input` goes to the server | `refused(bad_request)` |
| 12 | `backend.py:10-12` says the connection's secret is used when a call carries no credential; the code refuses `invoke` without one (`__init__.py:144-145`) | the code's behaviour, and the comment corrected |

## 9. Tests that prove it

- **Outcomes:** a fake server (stdio and HTTP) for each row of the Part I §5 table: not started, connect refused,
  `initialize` error, 401, -32601, -32602, -32603, `isError`, connection dropped after the request, process killed after
  the request, answer unreadable. Check the answer, and that the tool never runs twice for `nonrepeatable`.
- **Parts:** a server answering text, resource links, an image and structured content; nothing dropped silently.
- **Listing:** three pages of tools; a tool too deep to hold; a list larger than the answer bound (cut with `next`); the
  same server listed under two credentials with different tools; `fingerprint` changes exactly when a tool changes.
- **Narrowing:** a narrowed end cannot invoke or see other tools; a narrowed end of a narrowed end is never wider.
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

1. **`narrow {tools}`:** add it now (subagent isolation, master plan C.5.5), or wait for the general narrowing contract?
2. **Changed tools between `list` and `invoke`:** should `invoke` take an optional `expect: digest`, making the executor
   list again in the same session before calling and refuse `changed` if the digest differs? It costs one more round
   trip per call, and still cannot close the window inside the server.
3. **JSON-RPC errors other than -32601/-32602:** `ok {error: true}` (proposed) or `uncertain`? The server answered, but
   an internal error may come after part of the work.
4. **`list` at a `nonrepeatable` executor** can answer `uncertain` and count against the bound until the caller closes
   it (§3.1). Whether it could answer `refused(unavailable)` instead: [`tool.md`](tool.md) open question 4.
5. **Images and binary parts:** named in `omitted` now; carried (with a size bound) when image input is decided.

## Gaps found in the code

- `tools/list` pagination is ignored: tools after the server's first page are silently missing (`__init__.py:131`).
- Non-text content parts become `null` in `content`, and `structuredContent` is hidden when any text exists
  (`__init__.py:153-155`).
- A stdio server whose command cannot be started raises from `subprocess.Popen` (`client.py:91-92`): nothing was sent,
  yet a `nonrepeatable` executor answers `uncertain`, and an `idempotent` one `program_error`.
- A connect error before sending is `refused(tool_error)`, the same name as a tool's own failure (`http.py:85-86`,
  `__init__.py:151-152`).
- `invoke` does not check that `operation` is text and `input` an object (`__init__.py:146-148`).
- The comment on credentials in `backend.py:10-12` does not match the code.
