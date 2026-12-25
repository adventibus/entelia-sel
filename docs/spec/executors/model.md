# Model: one inference, one model, one backend

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) and
[`tool.md`](tool.md), and follows README §8. **[now]** is the code at `entelia-sel` `2534320`, with a `file:line`
reference; **[new]** is proposed. Formal and the Engine are not changed. Paths below are under
`packages/model/src/entelia_model/` unless written in full.

---

# Part I: public contract

## 1. Purpose and boundary

- **What it does.** A Model executor answers one inference request with the next text and the tool calls the model
  asks for. It serves one model on one backend, fixed when the executor is made [now, `__init__.py:49-54`].
- **What it does not do.**
  - It keeps no conversation. Every request carries all the messages it needs [now, `__init__.py:1-5`].
  - It never runs a tool. A tool call in its answer is data; what it means is the caller's [now, `protocol.py:9-11`].
  - It does not know who asks, or that an Agent exists.
  - It does not choose or switch models, and never falls back to another backend [now, `targets.py:36-40`]. Using
    another model means using another Model executor. [new] A provider's own fallback is asked for only if the
    creator set `fallback: true`; the answer always names the model that answered (decision F2).
  - It writes no system text of its own. The caller's system text and tools go to the backend as given [now,
    `claude.py:1-4`].

## 2. Ends and authority

- **Every end of a Model's channel carries the same rights:** `infer`, `describe` [new], and, where its class is not
  `read`, the settlement operations of [`tool.md`](tool.md) §3.2 for the calls made through that end.
- **No scope and no principal.** A Model binds no authority to an end. A duplicate of an end can do what the original
  can, and its calls are its own.
- **No narrower end and no management end.** Ending a Model is its creator's business (a Provider, or whoever spawned
  it).
- **How one is obtained:** from a Provider (`prov(std.model, def)`, within that Provider's policy), from a Registry
  `lookup`, or from the executor that made it. Holding an end is enough to use it.
- **Cost, a trust boundary.** Whoever holds an end can spend the backend's money. A Model keeps no budget [now] and
  binds none to an end (decision C8 of 27 December): limiting spend is the Provider's policy (at creation) or the
  backend account's; an Agent manages its own task budget from the `usage` it is answered. There is no budget system
  in the SDK. A per-end Model limit is added only when a shared Model is shown to need one; none exists now.

## 3. Operations

### 3.1 `infer`

**Request.**

| Field | Type | Required | Meaning |
|---|---|---|---|
| `op` | `"infer"` | yes | |
| `system` | `str` | no, default `""` | the system text |
| `messages` | `[Message]`, at least one | yes | the conversation so far, oldest first |
| `tools` | `[Tool]` | no, default `[]` | the tools the model may ask for |
| `stream` | `{ref: str, turn?: any}` | no | where text is shown while it is generated; a hint, not part of the call's identity [now, `__init__.py:97-98`] |
| `wait_s` | `int`, 1..`retry_s` | no, default `retry_s` | [new] a shorter bound on the retries of passing failures for this request (§5); part of the call's identity (decision F4 of 27 December) |

`Message` is one of [now, `protocol.py:25-42`]:
- `{role: "user", text: str}`; [new] or `{role: "user", parts: [Part]}`;
- `{role: "assistant", text?: str, calls?: [Call]}`;
- `{role: "tool", id: str, content: any}`, the result of the call with that `id`; [new] `error?: bool`, set when the
  tool reported a failure (for example an MCP `ok {error: true}`), passed to backends that have such a flag.

`Call` is `{id: str, name: str, input: object}`. `Tool` is `{name: str, description?: str, input_schema?: object}`;
`input_schema` defaults to `{"type": "object"}`.

`Part` [new] is `{type: "text", text: str}`. Other part types (`image`, `document`) are named here so that a
request carrying one is refused by name, never dropped: `refused("unsupported: image")`. A backend that accepts one
lists it in `describe.input_parts`. (Image input waits, by decision of 25 December.)

**Result: `ok`.**

| Field | Type | Meaning |
|---|---|---|
| `text` | `str` | the model's text, all text parts joined |
| `calls` | `[Call]` | the tool calls it asks for, in order |
| `stop` | `"end" \| "tool" \| "refusal" \| "max_tokens"` | why it stopped [now, `protocol.py:22`] |
| `usage` | `{input_tokens: int, output_tokens: int, cache_read_tokens?: int, cache_write_tokens?: int} \| null` | [new] what the backend counted; `null` if it said nothing |
| `model` | `str \| null` | [new] the model that answered, as the backend names it; it may differ from the executor's when the backend served a fallback |
| `parts` | `[{type: "text", text} \| {type: "call", id, name, input}]` | [new] text and calls in the order the model gave them; `text` and `calls` stay, made from it |

`stop` is `tool` when `calls` is not empty and the backend gave no other reason [now, `protocol.py:50-52`]. A
model's refusal to answer is `ok` with `stop: "refusal"`, not a refusal of the call.

**Refusals.**

| `why` | When | Status |
|---|---|---|
| `bad_request` | `system` not text, `messages` empty or not a list, `tools` not a list | [now, `protocol.py:27-29`]; [new] also `wait_s` not an integer in 1..`retry_s` |
| `bad_message` | a message of none of the three forms | [now, `protocol.py:30-39`] |
| `bad_tool` | a tool without a text `name` | [now, `protocol.py:40-41`] |
| `unsupported: <what>` | a part type, a message flag or an option this backend does not take (`describe` says which) | [new] |
| `too_long` | the backend said the request exceeds its context | [new] |
| `rate_limited` | the backend kept refusing for load past the retry bound (§5) | [new] |
| `unauthorized` | the backend refused the Worker's credential | [new] |
| `unknown_model` | the backend does not know the model | [new] |
| `rejected: <status>` | any other answer of the backend that it did nothing | [new]; replaces `backend_error` for this case |
| `bad_response` | class `read` only: the backend answered something that cannot be read as a result | [new]; replaces `backend_error` for this case |
| `unavailable` | class `read` only: the backend could not be reached or did not answer, past the retry bound | [new] |
| `backend_error` | [now] every backend failure that is not passing (`__init__.py:120-122`, `__init__.py:126-128`) | replaced by the rows above |
| `program_error` | [now] an unexpected exception, after 3 attempts, class `read` (`std/src/entelia_std/tool.py:358`) | [new] `bad_response` |

Plus the envelope refusals of [`tool.md`](tool.md) §3.1 (`unknown_op`, `too_large`, `released`, `conflict`,
`unresolved_effects`).

**`uncertain`.** Only where the class is not `read`: the request was sent and no usable answer came, so the backend
may have acted (charged, or done what a non-pure backend does). Settled as [`tool.md`](tool.md) §3.2 says. A `read`
Model never answers `uncertain`.

**Repeat.** The same key and request: the recorded answer, nothing sent (README §1). A new key: a new inference, paid
again, and the answer may differ.

**Effect class.** The executor's own, in its state: `read` unless its creator asked for a stricter one, and never
weaker than its backend's driver promises; it only ever gets stricter [now, `__init__.py:54`, `__init__.py:78-89`].
For the shipped drivers it is `read` [now, `claude.py:22`, `chat_completions.py:60`, `scripted.py:21`].

**What class `read` covers here, exactly.** *Covered:* the request changes nothing that a later request or another
party can observe through the backend: no stored conversation, file, tool run or other state. *Not covered, and may
happen once per attempt:* billing and token quota (a request is charged each time it is sent: each retry within the
bound and each resend after a lost Worker; the number of resends after lost Workers has no bound), rate-limit
counters, the provider's logs and retention, and a provider-side prompt cache. A backend that keeps state per
request (a stored response, an assistant thread, an upload) is not `read`, and its driver must say a stricter class.

### 3.2 `describe` [new]

- **Request:** `{op: "describe"}`.
- **Result:** `ok {model: str, context_tokens: int | null, output_tokens: int | null, input_parts: [str], tools: bool,
  streaming: bool, options: {maxTokens?: int, temperature?: number}, retry_s: int, fallback: bool, effects: Effects,
  ops: {infer: {revision: str}}}`.
  - Every value is read from the executor's committed state, fixed at creation (decision F1), never from the Worker's
    configuration, so every Worker answers the same.
  - `context_tokens`, `output_tokens`: the backend's limits as the creator gave them; `null` if unknown.
  - `input_parts`: always contains `"text"`.
  - `options`: what this executor sends with every request.
  - `effects`: as [`tool.md`](tool.md) §4; `repeat_safe` is `["infer"]` for class `read` (a second charge excluded, as
    above), and otherwise only if the driver or operator states that a repeat is safe under concurrent callers;
    `supersedable` is empty unless so stated (§3.3).
  - `ops.infer.revision` (README §6): a string, a digest of what `infer` takes and does: `model`, the limits,
    `input_parts`, `tools`, `streaming`, `options` and the class. It changes exactly when one of them changes.
- **Refusals:** the envelope ones only.
- **Why an operation:** an endpoint can arrive without a Registry; its holder must still learn what the Model takes
  (decision of 25 December).
- **Class:** local; it calls no backend. The answer is recorded under its key like any other.

### 3.3 Settlement operations

Only where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, and [new] `unsettled`, exactly as
[`tool.md`](tool.md) §3.2. A `read` Model refuses them `unknown_call` [now, `std/src/entelia_std/tool.py:225-226`].
`infer` is not `supersedable` unless the driver or operator states that superseding is safe for the backend; then,
besides the conditions of [`tool.md`](tool.md) §3.2 (fenced, `by` of the same end), `by` must have the same request
and be answered `ok`. `inspected` needs a fence and evidence from the backend that decides what the request did.

## 4. Capabilities

What may differ by backend, and is said in `describe`: context and output limits, accepted input parts, whether tools
and streaming are supported, which options are accepted, whether `usage` and `model` are reported, and the effect
class. The request and result forms are the same for every backend [now, `protocol.py:1-3`].

## 5. Guarantees and limits

- **No fallback inside Entelia:** a Worker that cannot serve the executor's target leaves the call unanswered for
  another Worker [now, `targets.py:36-40`]. [new] A backend that may itself answer with another model reports it in
  `model`.
- **Passing failures are retried, within a bound.** [now] a timeout, a lost connection or a status 408, 425, 429, 5xx,
  529 is retried after a growing pause, with no bound; the caller waits (`targets.py:32-35`,
  `std/src/entelia_std/runtime.py:125`). [new] Retried until `retry_s` (in state, set at creation, default 600) has
  passed since the first attempt, or the request's `wait_s` if it gave a shorter one; then `refused(rate_limited)` for
  429, else `refused(unavailable)` for `read` and `uncertain` for other classes. `wait_s` is in the request, so every
  Worker applies the same bound to the call.
- **Size:** an answer is at most `bounds.result()` (255 KiB at the default commit limit). A larger one is
  `refused(result_too_large: …)` for `read` and cut to `ok {truncated, bytes}` for other classes [now,
  `std/src/entelia_std/bounds.py:151-173`, `std/src/entelia_std/tool.py:222`].
- **Order:** answers come in any order (README §1); several requests are served one after another by one executor.
- **Streaming is a hint.** Text shown while it is generated is not committed and may differ from the answer; only the
  answer counts [now, `__init__.py:34-46`].
- **Kept:** each answer until its key is released. What a request says is not kept in the effect ledger, only its
  operation [now, `__init__.py:100-103`].
- **Lifetime and clean-up:** an answer leaves when its key is released or its end given back; nothing else outlasts a
  call (no conversation, no stream). Unsettled calls (non-read classes only) never leave by clean-up ([`tool.md`](tool.md) §5).

## 6. Failure and recovery as the caller sees it

| Answer | What the caller does |
|---|---|
| `ok` | use it; `stop: "max_tokens"` means it was cut, `stop: "refusal"` that the model declined |
| `refused(bad_* / unsupported)` | fix the request; nothing was sent |
| `refused(too_long)` | shorten the conversation (a caller's compaction), then send under a new key |
| `refused(rate_limited / unavailable)` | try later under a new key, or use another Model executor |
| `refused(unauthorized / unknown_model / rejected)` | an operator's matter; another Model executor may serve |
| `uncertain {call_id}` (non-read classes only) | the backend may have acted. A new call under a new key accepts a second charge and is no evidence about the first. Close the first call `happened` (basis `statement`), the usual close for a Model, or settle it as [`tool.md`](tool.md) §6 says |

## 7. Endpoint rules

- The Model passes no endpoint in its answers, except resolver ends ([`tool.md`](tool.md) §7).
- A caller gives its end back when it is done; a Model with no end out holds nothing and no Worker [now].
- **Ending words (README §6):** none accepted. A Model is ended by its creator.

## 8. Use with no Agent

```python
@state
def serve(self, ctx):
    s = ctx.state
    for name in list(s.texts):
        self.call(ctx, s.model, {"op": "infer", "system": "Summarise in one sentence.",
                                 "messages": [{"role": "user", "text": s.texts.pop(name)}]}, "infer", name)
    self.tend(ctx)

def answered(self, ctx, key, call, out):
    job = ctx.state.open.pop(call.about)
    if "ok" in out:
        self.answer_later(ctx, job, P.ok({"summary": out["ok"]["text"]}))
    elif "refused" in out:
        self.answer_later(ctx, job, P.refused(f"model: {out['refused']}"))
    else:
        self.answer_later(ctx, job, out)          # uncertain is passed on, never made a refusal
```

The same code serves any backend; `examples/compositions/analyst.py` is this pattern with a Workspace.

---

# Part II: internal design (the current `entelia/model` package)

## 1. State

`ModelState` (`__init__.py:49-54`) is [`tool.md`](tool.md) Part II's `ToolState` plus:

| Field | Type | Initial | Meaning |
|---|---|---|---|
| `format` | `int` | 3 | of this state |
| `target` | `dict` | `{"driver": "scripted"}` | one of `{driver, service}`, `{driver, endpoint}`, `{driver}` (`targets.py:66-74`) |
| `model` | `str` | `"echo"` | the backend's name for the model, at most 64 characters |
| `options` | `dict` | `{}` | `maxTokens` (1..200000), `temperature` |
| `limits` | `dict` | `{}` | [new] `context_tokens`, `output_tokens`, `input_parts`, `tools`, `streaming`, set at creation (F1) |
| `retry_s` | `int` | 600 | [new] the retry bound (F1) |
| `fallback` | `bool` | `false` | [new] whether the provider's own fallback may be asked for |
| `effect` | `str` | `"read"` | one of the four classes |

**Invariants.** `effect` only gets stricter (`__init__.py:78-80`). `target`, `model` and `options` are set by the creator
(`INIT`, `__init__.py:67`) and never written by the program. No secret, URL credential or conversation is in the state.
**Rest:** as every Tool; no state of its own outlasts a call. **Termination:** by its creator.

## 2. Handlers

None of its own: those of `ToolService` ([`tool.md`](tool.md) Part II §2). `OPS = {"infer"}` [now,
`__init__.py:66`], with the settlement operations added by `ToolService` because the type's class is
`nonrepeatable` (`__init__.py:65`, `std/src/entelia_std/tool.py:96-97`). [new] `describe`.

## 3. Transitions and control states

`serve` of `ToolService`, with one change: before a call is served for the first time, `effect` becomes the stricter of
itself and what the Worker's driver promises for the target (`__init__.py:85-89`). So the class a call was recorded
under holds for it on every Worker.

`invoke` (`__init__.py:108-129`):
1. `request_error` → `refused(bad_request | bad_message | bad_tool)`.
2. Resolve the adapter for the target (`targets.resolve`, `targets.py:160-170`).
3. Body `{system, messages, tools, options}`; stream through `infer_stream` if the adapter has it and the request has
   a usable `stream` (`__init__.py:116-119`).
4. `BackendError` → `refused(backend_error)`; a result whose `stop` is unknown → `refused(backend_error)`; else `ok`.

[new] Step 1 also refuses `unsupported: …`; step 4 maps the backend's typed outcome (§5).

## 4. Ends held, lent and given back

Only those of `ToolService`: calling ends and resolver ends. The Model calls no other executor.

## 5. Backend contract

**[now] `ModelBackend`** (`__init__.py:25-31`, `targets.py:21-40`):
- `effect`: the class a repeated request needs; a driver that says none is not loaded (`targets.py:135-136`).
  `deduplicated` also needs `dedup = {ttl_ms, equal, failed}`, else it counts as `nonrepeatable`
  (`targets.py:140-150`). An operator may declare a stricter class per service (`model_services.<name>.effect`).
- `__init__(cfg, connection)`, `connection = {endpoint, secret, ambient}`; `infer(model, request) -> result`;
  optional `infer_stream(model, request, on_delta)`.
- Raises `Unresolvable` (no such driver, service, secret or allowed endpoint), `Transient` (passing), or
  `BackendError` (permanent, or an answer outside the contract).

**The shipped drivers:**

| Driver | Class | Notes |
|---|---|---|
| `scripted` | `read` | scripts from `model_scripts`; `echo` built in (`scripted.py`) |
| `anthropic` | `read` | its SDK's retries off (`claude.py:36`); a `temperature` option raises `BackendError` (`claude.py:70-71`); asks for the provider's server-side fallback (`claude.py:96-97`) |
| `openai-compatible` | `read` | `model_timeout_s` default 120 (`chat_completions.py:67`); an error inside a stream after status 200 is `BackendError` (`chat_completions.py:103-104`); a stream that ends early is `Transient` (`chat_completions.py:120-121`) |

**[new] What a backend must say.**
- Every failure is `NotSent`, `Rejected(kind)` or `Unknown` ([`tool.md`](tool.md) Part II §5). `Rejected` kinds:
  `too_long`, `rate_limited`, `unauthorized`, `unknown_model`, `unsupported: <what>`, `rejected: <status>`. An answer
  that cannot be read after status 200 is `Unknown`, not `Rejected`.
- The result adds `usage` and `model` when the backend reports them, and `parts` in order.
- `limits(model) -> {context_tokens, output_tokens, input_parts, tools, streaming, options}`: what the creator (or a
  Provider making the executor) copies into `limits` at creation, from the driver's knowledge or the operator's
  `model_services.<name>.limits`; unknown values `null`. After creation `describe` reads only the state.

| Backend condition | `read` | other classes |
|---|---|---|
| target not resolvable on this Worker | no answer; another Worker | same |
| failed before sending | retried within the bound, then `unavailable` | same |
| 400 "too long", 401/403, 404, other 4xx | `refused(too_long / unauthorized / unknown_model / rejected: <status>)` | same |
| 429 | retried within the bound, then `refused(rate_limited)` | same |
| sent, then timeout, lost connection, 408, 5xx | retried within the bound, then `refused(unavailable)` | `uncertain` |
| 200 with an answer that cannot be read | `refused(bad_response)` | `uncertain` |

## 6. Worker realization

- **`read`** (every shipped driver): the inference runs inside the transition that commits its answer. A Worker lost
  before that commit: the call is read again and the inference made again, and paid again. Nothing is reserved in the
  effect ledger, and the Worker needs none (`__init__.py:74-76`).
- **Other classes:** as [`tool.md`](tool.md) Part II §6. Only the operation is kept in the ledger, and no result body
  (`__init__.py:100-103`).
- **Streaming:** deltas are posted by the Worker outside any commit; the poster is ended in every case
  (`__init__.py:118-125`).

## 7. Traces

1. **Normal:** `call(0, infer)` → transition: invoke → `ok {text, calls: [], stop: end}` → commit `DONE`, `reply`.
2. **Refused:** `call(1, infer {messages: []})` → `reply(1, refused(bad_request))`, nothing sent.
3. **Passing failure:** `call(2, infer)` → 503 → `Transient` → activation ends, nothing committed → later activation
   → `ok`. [new] past `retry_s`: `refused(unavailable)`.
4. **Stopped:** the caller withdraws on its own side; the Model still answers; the caller ignores the answer and
   releases the key.
5. **Recovered:** Worker lost after the inference and before the commit → next Worker reads `call(3)` again → infers
   again → `ok` (possibly a different text). The caller sees one answer.
6. **[new] Non-read class:** a service declared `idempotent` by the operator; the answer is lost after sending →
   `uncertain {call_id}`.

## 8. [now] versus [new]

| # | [now] | [new] |
|---|---|---|
| 1 | every permanent failure `refused(backend_error)` (`__init__.py:120-128`) | kinds: `too_long`, `rate_limited`, `unauthorized`, `unknown_model`, `unsupported`, `rejected`, `bad_response`, `unavailable` |
| 2 | an unreadable answer after status 200 is `refused(backend_error)` in every class (`claude.py:80-87`, `chat_completions.py:156-170`) | `uncertain` for classes other than `read` |
| 3 | passing failures retried with no bound, 429 included (`targets.py:32-35`) | bounded by `retry_s` (state) |
| 4 | an unexpected exception: `refused(program_error)` after 3 attempts (`std/src/entelia_std/tool.py:358`) | `bad_response` (`read`) or `uncertain` |
| 5 | no `usage`, no `model`, no `parts` in the result (`protocol.py:50-52`) | all three |
| 6 | no `describe`; Model has no description in its manifest (`entelia.yaml`) | `describe`, with `effects` and `ops.infer.revision` |
| 7 | user content is `text` only; a part of another type is `bad_message` | `parts`, unsupported types refused by name |
| 8 | a tool result has no error flag | `error?: bool` |
| 9 | the anthropic driver asks the provider for a fallback model and does not say which model answered (`claude.py:96-97`) | fallback only with `fallback: true`; `model` in the result always |
| 10 | a `temperature` option on an anthropic target fails every call with `backend_error` (`claude.py:70-71`) | `unsupported: temperature`, and `describe.options` so a Provider policy can refuse it at creation |
| 11 | `docs/spec/programs.md` §11 calls the Model "a read-only Tool" | a Tool of the executor's own class, `read` by default |
| 12 | limits and the retry wait would come from the Worker's configuration | `limits`, `retry_s` in state at creation (F1) |
| 13 | no way to wait less than the retry bound for one request | optional `wait_s` ≤ `retry_s`, in the call's identity (F4) |

## 9. Tests that prove it

- **Request schema:** each refusal reason from a crafted request, with nothing sent to the backend.
- **Backend faults** (a fake driver for each row of the §5 table): before sending, rejected with each kind, lost after
  sending, unreadable after 200, each under `read` and `idempotent`; check the answer and that `refused` never follows
  a possible effect in a non-read class.
- **Retry bound:** a driver that always answers 503 gets `refused(unavailable)` after `retry_s`, or after `wait_s` when
  the request gives one; `wait_s` above `retry_s` is `bad_request`; the same key with another `wait_s` is `conflict`.
- **Same meaning on every Worker:** two Workers with different configuration give the same `describe` and the same
  retry outcome for one executor.
- **Class only grows:** a Worker whose driver promises `nonrepeatable` makes a `read` executor `nonrepeatable` for good.
- **Worker lost** after each commit, for `read` and for a non-read service: one answer per key; never two outside calls
  for a non-read class.
- **Isolation:**
  - from Part I alone: a summariser like §8, written by someone given only Part I, runs against the scripted driver;
  - internals changed: the same tests pass when `ModelState` keeps its target in another layout;
  - backend swapped: the same caller passes against `scripted`, a fake `anthropic` and a fake `openai-compatible`
    server, with no caller change;
  - no Registry, Provider or Agent: the caller holds only the Model end, given by a test creator;
  - counterpart failure: a Model Worker restarted during a request is seen only as one of the three answers.

---

## Open questions

Settled 26 December and written in above: F1 (`limits`, `retry_s` in state), F2 (bounded retries; `model` and
`usage` in every answer; fallback only when the creator allows it), what class `read` covers. Settled 27 December and
written in above: C8 (budgets by Provider and backend policy, no per-end limits for now, no SDK budget system), F4
(optional `wait_s`).

None open.

## Gaps found in the code

- `request_error` accepts a `user` message whose `text` is a string but ignores any other field; a `tool` message's
  `content` may be any value with no size check beyond the envelope (`protocol.py:30-39`).
- An unreadable answer after status 200 is `refused` even for a non-read class (`claude.py:80-87`,
  `chat_completions.py:169-170`).
- 429 is retried forever, so a caller can wait without end while the backend refuses (`targets.py:32-35`).
- The anthropic driver may be answered by a fallback model, silently (`claude.py:96-97`).
- An executor created with `temperature` on an anthropic target can never answer `ok` (`claude.py:70-71`); nothing
  refuses it at creation.
- Streamed inferences of `openai-compatible` do not ask for usage (`chat_completions.py:141-142`).
