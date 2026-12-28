# Model: one inference, one model, one backend

**Status: final design (Phase 0, 28 December), for the owner's review.** It builds on [`README.md`](README.md) and
[`tool.md`](tool.md), and follows README §8 and §8a. Part I is the contract; **[v0.1]** marks what this design changes
in it. In Part II every row is **[now]** (the code at `entelia-sel` `d0172a4` does it, function named) or **[change
n]** (item n of §II.9). Formal, the Engine and the SDK are not changed. Paths in Part II are under
`packages/model/src/entelia_model/` unless written in full.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Model executor is a general inference resource. It answers one inference request with the
  model's next text and the tool calls the model asks for. It serves one model on one backend, fixed when the
  executor is made. **[v0.1]** Anyone with an end may use it: an Agent, a composition that summarises or classifies
  (`examples/compositions/analyst.py`), any other executor. Nothing in it assumes an Agent.
- **What it does not do.**
  - It keeps no conversation. Every request carries all the messages it needs.
  - It never runs a tool. A tool call in its answer is data; what it means is the caller's.
  - It does not know who asks.
  - It does not choose or switch models, and never falls back to another backend. Using another model means using
    another Model executor. A provider's own fallback is asked for only if the creator set `fallback: true`; the
    answer always names the model that answered (decision F2).
  - It writes no system text of its own. The caller's system text and tools go to the backend as given.
  - It exposes no provider detail: no driver, endpoint, service, account or credential appears in an answer or in
    `describe`. Refusal kinds are the contract's (§5).

## 2. Endpoint

- **How one is obtained:** from a Provider (`prov(std.model, def)`, within that Provider's policy), from a Registry
  `lookup`, or from the executor that made it. Holding an end is enough to use it.
- **Duplicated:** a duplicate is an equal end; its calls are its own (`tool.md` §3).
- **Given back:** a caller gives its end back when it is done. A Model with no end out holds nothing and no Worker.
- **Ends in answers:** none, except resolver ends ([`tool.md`](tool.md) §2).
- **The management end** (decision A1 of 28 December) is the creator's, named at creation, or none. It is never lent,
  and a duplicate of it is an ordinary calling end. It is the only end through which `Stop` is accepted (§8).

## 3. Authority

- **Every end of a Model's channel carries the same rights:** `infer`, `describe`, and, where its class is not `read`,
  the settlement operations of [`tool.md`](tool.md) §4.2 for the calls made through that end.
- **No scope and no principal.** A Model binds no authority to an end.
- **No narrower end.** One management end (§2), for `describe` and the `Stop` notice only: `infer` and the settlement
  operations through it are `refused(not_permitted)`. Ending a Model is its creator's business, through that end.
- **Cost, a trust boundary.** Whoever holds an end can spend the backend's money. A Model binds no budget to an end
  (decision C8 of 27 December). **[v0.1]** Two limits are the executor's, fixed at creation: `max_attempts`, the most
  backend attempts of one call (§6), and an optional `budget`, a **limit on the executor's confirmed usage** (tokens,
  or those tokens priced at stated prices); once the confirmed usage reaches it, `infer` is
  `refused(budget_exhausted)`. **The budget is not a cost cap:** it counts only the usage that recorded answers report;
  the usage of an answer that was lost, cut or never reported, or of a Worker that crashed during a call, is not
  counted, though the backend may bill it (`max_attempts` bounds those attempts). Beyond them, limiting spend is the
  Provider's policy (at creation) or the backend account's. An Agent manages its own task budget from the `usage` it
  is answered.

## 4. Operations

### 4.1 `infer`

**Request.**

| Field | Type | Required | Meaning |
|---|---|---|---|
| `op` | `"infer"` | yes | |
| `system` | `str` | no, default `""` | the system text |
| `messages` | `[Message]`, at least one | yes | the conversation so far, oldest first |
| `tools` | `[Tool]` | no, default `[]` | the tools the model may ask for |
| `stream` | `{ref: str, turn?: any}` | no | where text is shown while it is generated; a display hint, not part of the call's identity |
| `wait_s` | `int`, 1..`retry_s` | no, default `retry_s` | a shorter bound on the retries of passing failures for this request (§9); part of the call's identity (decision F4 of 27 December) |

`Message` is one of:
- `{role: "user", text: str}` or `{role: "user", parts: [Part]}`;
- `{role: "assistant", text?: str, calls?: [Call]}`, or **[v0.1]** `{role: "assistant", parts: [OutPart]}`: the
  answer's own `parts` sent back as they came, so text, calls and opaque parts keep their order;
- `{role: "tool", id: str, content: any, error?: bool}`, the result of the call with that `id`; `error` is set when
  the tool reported a failure (for example an MCP `ok {error: true}`).

`Call` is `{id: str, name: str, input: object}`. `Tool` is `{name: str, description?: str, input_schema?: object}`;
`input_schema` defaults to `{"type": "object"}`. `Part` is `{type: "text", text: str}`; `image` and `document` are
named so that a request carrying one is refused by name, never dropped: `refused(unsupported {what: "image"})`. A backend
that accepts one lists it in `describe.input_parts` (image input waits, by decision of 25 December). `OutPart` is
`{type: "text", text} | {type: "call", id, name, input} | {type: "opaque", data: object}` **[v0.1]**.

**Opaque parts [v0.1]** (owner decision of 28 December). A block the backend gives that the caller needs only to send
back (a thinking or reasoning block, with whatever signature it carries) is an opaque part: kept in order in `parts`,
never interpreted by the Model's caller, and sent back unchanged in a later request's assistant `parts`. `data` is the
driver's own form; the caller never reads it, so no provider format reaches the caller. A driver sends back an opaque
part it made; one it cannot take (made by another driver) it leaves out and counts in the answer's `opaque_dropped`.
An opaque part is not text: it never appears in `text`.

**Result `ok`.**

| Field | Type | Meaning |
|---|---|---|
| `text` | `str` | the model's text, all text parts joined |
| `calls` | `[Call]` | the tool calls it asks for, in order |
| `stop` | `"end" \| "tool" \| "refusal" \| "max_tokens"` | why it stopped |
| `usage` | `{input_tokens: int, output_tokens: int, cache_read_tokens?: int, cache_write_tokens?: int} \| null` | what the backend counted; `null` if it said nothing |
| `model` | `str \| null` | the model that answered, as the backend names it; it may differ from the executor's when the backend served a fallback |
| `parts` | `[OutPart]`, optional | text, calls and opaque parts in the order the model gave them; `text` and `calls` are made from it. Written when that order says more than `text` followed by `calls`, and always when the answer has an opaque part |
| `omitted` | `[{index: int, type: str}]`, optional **[v0.1]** | output blocks the backend gave that are neither text, a call nor a block the driver keeps as opaque, named, never silently dropped |
| `opaque_dropped` | `int`, optional **[v0.1]** | opaque parts of the request this backend could not take and left out |

**Carried without loss [v0.1].** Every message, part, call and tool result of a request reaches the backend in order,
or the request is refused by name (`unsupported {what}`), with nothing sent. A tool result's `error` reaches the
backend: as its own flag where the backend's protocol has one, else inside the content the backend reads. Every text
and call of the answer is carried, in order. A call whose `input` is not an object makes the answer unreadable (§5);
it is never replaced by `{}`.

### 4.2 `describe`

- **Request:** `{op: "describe"}`.
- **Result:** `ok {model: str, context_tokens: int | null, output_tokens: int | null, input_parts: [str], tools: bool,
  streaming: bool, options: {maxTokens?: int, temperature?: number}, retry_s: int | null, max_attempts: int,
  budget: Budget | null, spent: {tokens: int, priced: str} | null, fallback: bool, effects: Effects,
  ops: {infer: {revision: str}}, timed: {retry_s: int | null, adopt_ms: int | null}, sizes: {request_bytes: int,
  result_bytes: int}}`.
  - Every value but `spent` is fixed when the executor is made (decision F1), never taken from a Worker's
    configuration, so every Worker answers the same. `spent` is the confirmed usage: what the recorded answers' `usage`
    has counted so far (never the usage of an answer that was not recorded).
  - **[v0.1]** `Budget` is `{tokens?: int, priced?: str, price?: {input: str, output: str}}`, a limit on confirmed
    usage: a token total, and/or a total of those tokens priced (a decimal string) at the price per million input and
    output tokens; `priced` needs `price`. Neither is a cap on what the backend bills (§3, §6).
  - `context_tokens`, `output_tokens`: the backend's limits as the creator gave them; `null` if unknown.
  - `input_parts`: always contains `"text"`. `options`: what this executor sends with every request.
  - `effects`: as [`tool.md`](tool.md) §4.3. `repeat_safe` is `["infer"]` for class `read` (a second charge
    excluded, §6), else empty. `supersedable` is empty. `reconcile: false`.
  - `ops.infer.revision` (README §6): a digest of `model`, the limits, `options` and the class. It changes exactly
    when one of them changes.
  - **[v0.1]** `timed`: the retry bound (§9) and the shared adoption setting (README §8b, `tool.md` §4.3).
  - **[v0.1]** `sizes`: as [`tool.md`](tool.md) §4.3: no request up to `request_bytes` is `too_large`; `result_bytes`
    is the largest answer (§9, "Size").
- **Why an operation:** an endpoint can arrive without a Registry; its holder must still learn what the Model takes.

### 4.3 Settlement operations

Only where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, `unsettled`, exactly as
[`tool.md`](tool.md) §4.2. A `read` Model refuses them `unknown_call`. `reconcile` is not offered (`unknown_op`).

## 5. Results

**`infer`.** `stop` is `tool` when `calls` is not empty and the backend gave no other reason. A model's refusal to
answer is `ok` with `stop: "refusal"`, not a refusal of the call.

| `why` | When |
|---|---|
| `bad_request` | `system` not text, `messages` empty or not a list, `tools` not a list, `wait_s` not an integer in 1..`retry_s` |
| `bad_message` | a message of none of the forms of §4.1 |
| `bad_tool` | a tool without a text `name` |
| `unsupported {what}` | a part type, `tools`, or an option this backend does not take (`describe` says which) |
| `too_long` | the backend said the request exceeds its context |
| `rate_limited` | the backend kept refusing for load past the retry bound (§9) |
| `unauthorized` | the backend refused the Worker's credential |
| `unknown_model` | the backend does not know the model |
| `rejected {status}` | any other answer of the backend that it did nothing |
| `bad_response` | class `read` only: the backend answered something that cannot be read as a result |
| `budget_exhausted` **[v0.1]** | the executor's confirmed usage (recorded answers' `usage`) has reached its `budget`, a limit on confirmed usage and not on the bill; nothing was sent |
| `unavailable` | class `read` only: the backend could not be reached or did not answer, past the retry bound |

Plus the envelope refusals of [`tool.md`](tool.md) §5, `not_permitted` (an operation through the management end other
than `describe`), and `ending`: the Model accepted `Stop` (§8) and takes no new call; nothing was sent. `uncertain`
only where the class is not `read`: the request was sent and no usable answer came, so the backend may have acted
(charged, or done what a non-pure backend does). A `read` Model never answers `uncertain`.

**`describe`:** the envelope refusals only.

**What the caller does:**

| Answer | What the caller does |
|---|---|
| `ok` | use it; `stop: "max_tokens"` means it was cut, `stop: "refusal"` that the model declined |
| `refused(bad_* / unsupported)` | fix the request; nothing was sent |
| `refused(too_long)` | shorten the conversation, then send under a new key |
| `refused(rate_limited / unavailable)` | try later under a new key, or use another Model executor |
| `refused(unauthorized / unknown_model / rejected)` | an operator's matter; another Model executor may serve |
| `refused(budget_exhausted)` | nothing was sent; this executor sends nothing more (its confirmed usage reached its `budget`; what the backend billed may be more). Use another Model executor or stop |
| `refused(ending)` | nothing was sent; this Model takes no new call. Use another Model executor |
| `uncertain {call_id}` (non-read classes only) | the backend may have acted. A new call under a new key accepts a second charge and is no evidence about the first. Close the first call `happened` (basis `statement`), the usual close for a Model, or settle it as [`tool.md`](tool.md) §6 says |

## 6. Effects

- **Effect class.** The executor's own: `read` unless its creator asked for a stricter one, and never weaker than its
  backend's driver promises; it only ever gets stricter. For the shipped drivers it is `read`.
- **What class `read` covers here, exactly.** *Covered:* the request changes nothing that a later request or another
  party can observe through the backend: no stored conversation, file, tool run or other state. *Not covered:*
  billing and token quota, rate-limit counters, the provider's logs and retention, and a provider-side prompt cache.
  A backend that keeps state per request (a stored response, an assistant thread, an upload) is not `read`, and its
  driver must say a stricter class.
- **The cost of a repeated inference [v0.1].** Each attempt that reaches the backend may be charged, whether or not
  its answer arrives. **Attempts are bounded in committed state:** before each backend call the Model commits the
  call's attempt count, so attempts after a lost Worker count too. A call gets at most `max_attempts` attempts
  (default 16), whatever made them: passing failures within the retry bound (§9) and lost Workers alike. At the bound
  it is answered as a passed retry bound: `refused(rate_limited)` after a 429, else `refused(unavailable)` for `read`
  and `uncertain` for other classes. An attempt counted with no result committed (a lost Worker) is taken as possibly
  landed. A non-read class is never attempted again after a possible landing unless its class allows it. A new key
  from the caller is always a new, paid inference.
- **The budget [v0.1]: a limit on confirmed usage, not a cost cap.** `spent` grows by each recorded answer's
  `usage`, in the answer's commit. Before each attempt, a budget the confirmed usage has reached is
  `refused(budget_exhausted)`. The usage of an attempt whose answer was not recorded (lost, cut, not reported, or
  made by a Worker that crashed during the call) is **not counted**, though the backend may bill it; so the budget
  bounds confirmed usage, never the bill, and `max_attempts` bounds the uncounted attempts.
- **Settlement specifics.** `infer` is not `supersedable`. `inspected` needs a fence and evidence from the backend
  that decides what the request did.
- **No fallback inside Entelia:** a Worker that cannot serve the executor's target leaves the call unanswered for
  another Worker. A backend that may itself answer with another model reports it in `model`.
- **Streaming is a display hint.** Text shown while it is generated is not committed and may differ from the answer;
  only the committed answer is the result. **[v0.1]** Each attempt's stream events carry an `attempt` mark (the time it
  started), and an attempt that does not become the answer ends its stream with `abandoned: true`, so a display can
  drop its text.
- **Kept:** each answer until its key is released. Only the operation of a request is kept in the effect ledger, never
  what it says. An `uncertain` call has no result the Model received: `check_effect(happened)` answers `kept: false`
  (`tool.md` §5).

## 7. Concurrency

- **Order:** answers come in any order (README §1); several requests are served one after another by one executor. A
  request waiting out a passing failure (§9) does not hold up the others.
- **Repeat:** the same key and request gets the recorded answer, nothing sent (README §1). A new key is a new
  inference, paid again, and the answer may differ.

## 8. Lifecycle

- **Creation:** by a Provider or any creator, with `target`, `model`, `options`, the class, `limits`, `retry_s`,
  **[v0.1]** `max_attempts` and `budget`, `fallback` and the management end (or none), all fixed then.
- **Ending words (README §6)** (decision A1 of 28 December): only the `Stop` notice, and only through the management
  end. A `Stop` through any other end, a second `Stop`, and every other notice are read and have no effect (`tool.md`
  §8). A Model created with no management end accepts no `Stop`. After `Stop` the Model takes no new call: each is
  answered `refused(ending)`, except a repeat (its recorded answer) and, for classes other than `read`,
  `check_effect`, `record_resolution`, `unsettled`. Calls read before `Stop` are answered. One waiting out a passing
  failure is answered at once: `refused(ending)` if no attempt may have landed, else `uncertain`. Then every end is
  given back and the Model ends. A call that reaches an end after that comes back to its sender unread
  (`returned`). Unsettled calls stay in the effect ledger, where the operator settles them (`tool.md` §3), or, in a
  Model that keeps them itself (`tool.md` §6, "Where unsettled calls are kept"), are kept by the Model until settled:
  it then does not end before every one is settled, and serves settlement meanwhile. Accepting
  `Stop`, ending and the backend's own clean-up are three facts: a Model holds no outside resource after its last
  answer.
- **Late answers [v0.1]** (README §8c). A caller's deadline ends its wait, not the inference: the Model still answers
  and records the answer under the key. A backend answer that arrives after the driver stopped waiting is never read;
  that attempt counts as lost (§9). Every attempt and its answer are interpreted against what the call recorded when it
  was first served (its class and the backend's guarantee, recorded in its `Try`; `wait_s`; its attempt count; its
  first attempt's time), never against the executor's values now nor a Worker's configuration.
- **Lifetime and clean-up:** an answer leaves when its key is released or its end given back. Nothing else outlasts a
  call (no conversation, no stream). Unsettled calls (non-read classes only) never leave by clean-up.

## 9. Limits

- **Passing failures are retried, within a bound.** A failure before sending, a 429, and a loss after sending (a
  timeout, a lost connection, 408, 5xx) of a `read` call are passing. They are retried until `retry_s` (fixed at
  creation, default 600) has passed since the first attempt, or the request's `wait_s` if shorter. Then the answer is
  `refused(rate_limited)` after a 429, else `refused(unavailable)` for `read` and `uncertain` for other classes once an
  attempt may have landed. Every Worker applies the same bound to the call. While one request waits between
  attempts, other requests are served.
- **[v0.1] Retry with no other traffic** (README §8b). The next attempt is made at its time even if no message
  arrives (`timing.md` Pattern B), never before it. `retry_s: null` turns retrying off: a passing failure is answered at
  once, as if the bound had passed.
- **[v0.1] Attempts:** at most `max_attempts` (1..64, default 16) per call, lost Workers included (§6).
- **Size:** an answer is at most `bounds.result()` (255 KiB at the default commit limit). A larger one is
  `refused(result_too_large: …)` for `read` and cut to `ok {truncated, bytes}` for other classes.
- **What may differ by backend**, said in `describe`: context and output limits, accepted input parts, whether tools
  and streaming are supported, which options are accepted, whether `usage` and `model` are reported, and the effect
  class. The request and result forms are the same for every backend.

## 10. Examples

```python
@state
def serve(self, ctx):
    s = ctx.state
    for name in list(s.texts):
        self.call(ctx, s.model, {"op": "infer", "system": "Summarise in one sentence.",
                                 "messages": [{"role": "user", "text": s.texts.pop(name)}]}, "infer", name)
    self.tend(ctx)

def answered(self, ctx, key, call, out):              # handler: records the answer to send
    job = ctx.state.open.pop(call.about)
    if "ok" in out:
        self.answer_later(ctx, job, P.ok({"summary": out["ok"]["text"]}))
    elif "refused" in out:
        self.answer_later(ctx, job, P.refused(f"model: {out['refused']}"))
    else:
        self.answer_later(ctx, job, out)          # uncertain is passed on, never made a refusal
```

The same code serves any backend.

---

# Part II: reference implementation (`entelia/model`)

## II.1 What it provides

`Model` (`__init__.py`) answers `infer` against one backend (`targets.resolve`: a driver and a service or endpoint from
the Worker's configuration), counts and bounds its attempts in committed state, retries passing failures within a
committed bound, keeps its budget, and serves `describe` and, for non-read classes, settlement. Users: the Agent,
compositions, any executor; operators read `describe`. It is built from the [`tool.md`](tool.md) library (Part II
§II.2) and owns its states: `SERVE`, `RECOVER`, `ADOPT`, `RETRY`, `ENDING`, `ENDED` **[change 1]**.

**Library functions it uses** (`tool.md` §II.2): the envelope handlers H1–H11, H14–H16; `keep_what_came`, `repeated`,
`settle`, `upkeep`, `next_call`, `serve_call` (for `nonrepeatable` and local calls), `lost_intents`, `recover`;
`ledger_call`, `reserve`, `Call.run`, `told`; `orphans`, `adopt_due`, `adopt_found`; `described`, `revision`,
`bounds.fit`; `effects.serve` through `act_local`; `timing.wait_plan`.

**Required:** no executor by call; it spawns `std.wait` (`timing.md` Pattern B) for its retries and for adoption.
Outside Entelia: the driver's backend; the effect ledger for a non-read class; for streaming, the gateway's stream
endpoint (`stream_url`, `stream_key`), outside any commit.

## II.2 Message inventory

| Message | Direction, end | Keyed | Answer forms |
|---|---|---|---|
| `call infer` | in, any calling end | yes | `ok` result (§4.1); `refused(why)` (§5); `uncertain {call_id}` (non-read) |
| `call describe` | in, any end, `manage` included | yes | `ok` (§4.2) |
| `call` settlement | in, calling or resolver end (non-read classes) | yes | `tool.md` §4.2; `unknown_call` for `read` |
| `call` other op (`reconcile` included) | in | yes | `refused(unknown_op)` |
| `call` through `manage`, not `describe` | in | yes | `refused(not_permitted)` |
| any new `call` after `Stop` | in | yes | `refused(ending)` |
| `Stop` | in, `manage` (accepted once) or any other end (no effect) | no | none |
| `withdraw`, other notices, `release`, uninterpretable | in | — | as `tool.md` §II.2.1 |
| `woke {id}` from a Wait | in | no | H16 |
| `reply`, other | in | — | uncorrelated: counted (H13) |
| `reply` | out | — | — |
| resolver ends | out (non-read) | — | — |
| spawn of a `std.wait`; a Wait's end given back | out, by `RETRY`, `ADOPT`, `ENDING` | — | `woke {id}` |
| every end given back over itself | out, in `ENDING` | — | — |

## II.3 Handlers

The library's H1–H11 and H14–H16 come first (`tool.md` §II.2.1). M1–M5 are taken while `stopping` is false; M12–M13
replace them once it is true; M11 comes before both.

| Handler | Message | Checks | State change | Code function |
|---|---|---|---|---|
| M1 [now] | `call infer` | envelope; `request_error` against `limits` and `retry_s` passes | `work += Job` | `Model.asked` → `ToolService.asked` |
| M2 [now] | `call infer`, out of form | `request_error` fails | answer later `refused(<why>)`; nothing reaches the ledger | `Model.asked`, `protocol.request_error` |
| M3 [now] | `call describe` | envelope | `work += Job` | `Model.asked` → `ToolService.asked` |
| M4 [now] | `call` settlement | resolver rights (H6) | `work += Job` | `Model.asked` → `ToolService.asked` |
| M5 [now] | `call reconcile` | — | answer later `refused(unknown_op)` | `Model.asked` |
| M7 [now] | `reply`, uncorrelated | correlation fails | `strays += 1` (H13) | `Service.on_reply` |
| M8 [now] | `Stop` through an end other than `manage`, or a second `Stop` | — | `strays += 1` | `Model.on_stop` |
| M8a [now] | `Stop` through `manage` | not `stopping` | `stopping = true` | `Model.on_stop` |
| M9 [now] | `withdraw {key}` | — | `strays += 1`; the call is still served and answered | `Service.on_other` |
| M11 [now] | `call` through `manage`, op ≠ `describe` | — | answer later `refused(not_permitted)` | `Model.asked` |
| M12 [now] | after `Stop`: a repeat of a kept call, or (non-read) `check_effect`, `record_resolution`, `unsettled` | `stopping` | `work += Job` | `Model.asked` |
| M13 [now] | after `Stop`: any other well-formed `call` | `stopping` | answer later `refused(ending)` | `Model.asked` |

A Wait's `woke` (H16) marks no `Try` done: `Model.select` reads `next` against the clock.

## II.4 Private state

`ModelState` is the library's `ToolState` (`tool.md` §II.2.7) plus these fields. **Format 5 → 6** [change 1, 2, 6].

| Field | Type, initial | Fact | Changed by | Invariant, max |
|---|---|---|---|---|
| `step` [change 1] | `SERVE \| RECOVER \| ADOPT \| RETRY \| ENDING \| ENDED`, `SERVE` | the control state | `ctx.enter` | `RECOVER` only while an `INTENT` exists |
| `target` [now] | `dict`, `{"driver": "scripted"}` | which backend: `{driver, service}`, `{driver, endpoint}` or `{driver}` | creator only | no secret or URL credential |
| `model` [now] | `str`, `"echo"` | the backend's name for the model | creator only | ≤ 64 characters |
| `options` [now] | `dict`, `{}` | `maxTokens` (1..200000), `temperature` | creator only | constant |
| `effect` [now] | `str`, `"read"` | the executor's class | creator; `SERVE` makes it stricter at a call's first serving | only gets stricter |
| `limits` [now] | `dict`, `{}` | `context_tokens`, `output_tokens`, `input_parts`, `tools`, `streaming` | creator only | constant |
| `retry_s` [change 2] | `int \| null`, 600 | the retry bound; `null`: retrying off (README §8b) | creator only | 1..86 400 or `null`, constant |
| `max_attempts` [change 6] | `int`, 16 | the most attempts of one call | creator only | 1..64, constant |
| `budget` [change 6, 8] | `Budget \| null`, `null` | the executor's limit on confirmed usage (§4.2); not a cost cap | creator only | constant; `priced` only with `price` |
| `spent` [change 6, 8] | `{tokens: int, priced: str}`, zero | the confirmed usage: what recorded answers' `usage` counted | each answer's commit | only grows |
| `fallback` [now] | `bool`, `false` | whether the provider's own fallback may be asked for | creator only | constant |
| `manage` [now] | `Endpoint \| None`, `None` | the management end | creator; cleared when its channel closes | never a calling end |
| `dedup_ttl_ms`, `effect_deadline_ms` [now] | `int \| None` | what the backend guarantees | creator; `dedup_ttl_ms` also from the driver's promise at a first serving | once set, constant |
| `stopping` [now] | `bool`, `false` | `Stop` came through `manage` | M8a | only false → true |
| `trying` [change 6] | `list[Try]`, `[]` | one per `infer` job in `work` with an attempt counted; replaces `retrying` | `SERVE`, `RETRY` add and change; answers, `ENDING`, `closed` remove | ≤ 32; each names a job in `work` |

`Try {via, key, attempts, since, next, last, landed, effect, dedup_ttl_ms}` [change 6, 7] (was `Retry`). `attempts`: attempts counted so far,
committed before each backend call. `since`: the first attempt (ms, Worker clock); the retry bound counts from it on
every Worker and it never changes. `next`: the earliest time of the next attempt, or `null` while an attempt is under
way. `last`: what a passed bound answers (`rate_limited` after a 429, else `unavailable`). `landed`: an attempt may
have taken effect (non-read class), so giving up is `uncertain`. A `Try` found with `next: null` at an activation's
start is an attempt a lost Worker left: it counts, and is taken as possibly landed when its recorded class is not
`read`. **[change 7]** `effect`: the class the call is recorded under, and `dedup_ttl_ms`: the backend's guarantee
taken with it (`deduplicated`), both taken at the first attempt and never changed (`Model.check`); never
`nonrepeatable` (that class has no `Try`). Every later attempt, the judgement of a lost Worker's attempt, `give_up`,
recovery, the ledger row (its `class` and limits) and the fitting of the answer read them, never the executor's
`effect` now nor a Worker's configuration, which may since have changed.

No conversation, secret or stream position is ever in the state.

## II.5 State functions

| State | One responsibility | Entry condition | Outside calls | Commits | Next state | Recovery, Worker lost before / after each commit | Code function |
|---|---|---|---|---|---|---|---|
| `SERVE` [change 1, 6] | serve each new call once: a first `infer` attempt, `describe`, settlement | creation; entered by the other states; a message | the backend (`targets.resolve`, `infer` or `infer_stream`); the stream poster (outside commits); the ledger for non-read classes | per call: for `infer`, (1) the `Try` with `attempts = 1`, then (2) the answer (the `Try` removed, `spent`) or `next` set; others as `serve_call` | `RECOVER` (guard a); what `Model.select` names; else rest, no hint | before (1): read again, nothing sent; after (1), before (2): the `Try` has `next: null`, so `RETRY` counts that attempt and goes on; after (2): answered, or waiting for `RETRY` | `Model.serving` → `upkeep`, `keep_what_came`, `next_call`, `Model.serve_call`, `try_once`, `attempt`, `invoke` |
| `RECOVER` [change 1] | answer `uncertain` once for each intent a lost activation left (non-read classes) | an `INTENT` at `SERVE`'s start | the ledger | one per intent, with its reply; the last holds `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Model.recovering` → `lost_intents`, `recover` |
| `ADOPT` [change 1] | adopt the operator's resolutions for orphans; keep the adoption Wait | `Model.select`: `adopt_due`, or `wait_plan` for the adoption due asks for a change | the ledger (read); a Wait spawned or given back | one, with `enter(SERVE)` | `SERVE` | as `tool.md` §II.8 | `Model.adopting` → `orphans`, `adopt_due`, `adopt_found`, `timing.wait_plan` |
| `RETRY` [change 2, 6] | retry: attempt each due `Try` again, or give it up at its bound; keep the retry Wait | `Model.select`: not `stopping`, and a `Try` is due (`next` null or past), or its caller is gone, or `wait_plan` for the retry dues asks for a change | the backend, once per attempted job; a Wait spawned or given back | per job: (1) `attempts += 1`, `next = null`; (2) answered, given up, or a later `next`; then one for the Waits with `enter(SERVE)` | `SERVE` | before (1): unchanged, attempted again; after (1): that attempt counts (possibly landed); after (2): as committed; before the Wait commit: planned again | `Model.retrying_` → `try_once`, `give_up`, `timing.wait_plan` |
| `ENDING` [change 3] | ending: answer the jobs waiting between attempts, give back every Wait, then give every end back | `Model.select`: `stopping` and `work` holds only jobs with a `Try` | transfer of each Wait's end (cancel) | (b) one: the answers, the Waits given back, `trying` and the jobs removed; (c) one: the give-back with `enter(ENDED)` | `SERVE` (guard a), `ENDING`, `ENDED` | before (b): the same jobs answered again, once; before (c): read again, (a) or (c) holds again; after: `ENDED` | `Model.ending` |
| `ENDED` [now] | terminate | entered by `ENDING` | — | the first commit of an activation with no end in view | — | checked again | `Model.ended` |

**`Model.select`** [change 1] (replaces `after_serving`), a pure lookup, in order: `RETRY` under its entry condition;
`ENDING` when `stopping` and `len(work) == len(trying)`; `ADOPT` under its entry condition; else `None`. The retry dues
are the `next` of every `Try`, while not `stopping`.

**`SERVE`, the steps of one `infer`** (`Model.serve_call`):
1. `repeated` → the recorded answer. Ends.
2. The class this call is recorded under: `effect = stricter(effect, driver promise)` (`targets.promise`), and
   `dedup_ttl_ms` from the promise for `deduplicated`, committed with this call, so it holds on every Worker.
3. `budget` spent → `refused(budget_exhausted)`, nothing sent [change 6].
4. `nonrepeatable` → the library's `serve_call` path (intent first). The ledger keeps only `{op}` (`shown`) and no
   result body (`retain_results = False`).
5. Otherwise the bound (`over_bound`); **commit** `Try {attempts: 1, since: now, next: null, effect, dedup_ttl_ms}`
   [change 6, 7], the class and guarantee of step 2; then one
   attempt (`try_once` → `attempt`): `reachable`, then for a `Try` of class `read` the backend directly; for other
   classes, reserved in the ledger first, under the `Try`'s class and guarantee (`Model.ledger_call`).
6. The answer is settled in the call's commit, the `Try` removed and `spent` grown by its `usage`. A passing failure
   (`(last, landed)` from `attempt`) depends on the setting: with `retry_s` set, `next = now + 1 000`; with
   `retry_s: null`, or at `max_attempts`, it is answered at once as a passed bound would be [change 2]. No second
   attempt and no spawn happen here.

`describe` is local: `model`, the limits, `options`, `retry_s`, `max_attempts`, `budget`, `spent`, `fallback`,
`effects`, `ops`, `timed`.

**`RETRY` in order** (`Model.retrying_`): upkeep; `keep_what_came`; then for each due `Try`, oldest `since` first:
- (a) `stopping` → stop: the rest is `ENDING`'s.
- (b) its caller is gone, `now − since ≥ min(retry_s, wait_s)`, or `attempts ≥ max_attempts` → `give_up`:
  `refused(last)`, or `uncertain` with its call's name after an intent committed when `landed`.
- (c) `budget` spent → `refused(budget_exhausted)` when nothing may have landed, else `give_up` as (b).
- (d) due → **commit** `attempts += 1`, `next = null`; `try_once`, under the `Try`'s recorded class [change 7]. An
  answer removes the job and its `Try`. A passing
  failure again sets `next = now + min(max(now − since, 1 000), 60 000)`, `last`, `landed`. **Commit.**
- Then the retry Wait: `wait_plan` over the remaining `next`s and the Waits named `retry`; give back, spawn; one commit
  with `enter(SERVE)`.

**`ENDING` in order** (`Model.ending`):
- (a) A job without a `Try`, an owed answer, or an `INTENT` → enter `SERVE`.
- (b) Jobs with a `Try`: `give_up(…, "ending")` each (`refused(ending)`, or `uncertain` when `landed`). Give back every
  tracked Wait (`timing.md` rule B7). One commit.
- (c) Give every end back (calling, resolver, `manage`), close each channel given back, `enter(ENDED)`.

### II.5.1 Backend interface

**`ModelBackend`** [now] (`__init__.py`, `targets.py`): `effect` (the class a repeated request needs; a driver that
says none is not loaded; `deduplicated` also needs `dedup = {ttl_ms, equal, failed}`, else it counts as
`nonrepeatable`; an operator may declare a stricter class per service); `__init__(cfg, connection)`;
`infer(model, request) -> result`; optional `infer_stream(model, request, on_delta)`; optional `limits(model)` (what a
creator copies into `limits`). It raises `Unresolvable` (no such driver, service, secret or allowed endpoint),
`NotSent`, `Rejected(kind)` (`too_long`, `rate_limited`, `unauthorized`, `unknown_model`, `unsupported {what}`,
`rejected {status}`), or `Unknown` as `Lost` (sent, then a timeout, a lost connection, 408 or 5xx) or `Unreadable`
(status 200 with an answer that cannot be read; any other exception after sending counts as this).

| Backend condition | `read` | other classes |
|---|---|---|
| target not resolvable on this Worker | no answer; another Worker | same |
| failed before sending (`NotSent`) | retried within the bound, then `unavailable` | same |
| 400 "too long", 401/403, 404, other 4xx | `refused(too_long / unauthorized / unknown_model / rejected {status})` | same |
| 429 | retried within the bound, then `refused(rate_limited)` | same |
| sent, then timeout, lost connection, 408, 5xx (`Lost`) | retried within the bound, then `refused(unavailable)` | retried, `landed`; past the bound `uncertain` |
| 200 with an answer that cannot be read (`Unreadable`) | `refused(bad_response)` at once | `uncertain` |

| Driver | Class | Notes |
|---|---|---|
| `scripted` | `read` | scripts from `model_scripts`; `echo` built in |
| `anthropic` | `read` | its SDK's retries off; `temperature` → `Rejected(unsupported {what: "temperature"})`; fallback only with `fallback: true`; adaptive thinking on; thinking and redacted-thinking blocks become opaque parts and are sent back as they came [change 4] |
| `openai-compatible` | `read` | `model_timeout_s` (default 120) is the Worker's wait; an error inside a stream after status 200 is `Unreadable`; a stream that ends early is `Lost` |

**A backend never decides** the class a call is recorded under after its first serving, the answer to a recorded call,
whether another model may stand in (only `fallback`), the retry bound, or when Entelia commits.

## II.6 Ends

- **Obtained:** its channel from creation; `manage` from its creator; the parent end of each Wait `RETRY` or `ADOPT`
  spawns.
- **Passed:** resolver ends with the `ok` of `resolver` (non-read classes), as `tool.md`.
- **Given back:** settled resolvers by upkeep; a Wait no due needs by the state that owns its duty (`RETRY`, `ADOPT`);
  every Wait and every end in `ENDING`.
- **Narrowed:** none; every calling end is equal (§3).

## II.7 Lifecycle, timed behaviour, late answers

- **Lifetime and clean-up:** records as `tool.md` §II.10; a `Try` leaves with its call or its channel. `manage` leaves
  when its channel closes; after that the Model can no longer be stopped. For class `read`, nothing is reserved in the
  effect ledger, and the Worker needs none.
- **Timed behaviour** [change 2]. Pattern B (`timing.md` §III.2), two duties, each kept by its own state: the retries
  (`retry_s`; `RETRY` keeps the Wait for the earliest `Try.next`, named `retry`) and adoption (`adopt_ms`; `ADOPT`, as
  `tool.md` §II.10). A Wait whose `Try` was answered meanwhile is given back by `RETRY` when no due needs it, or wakes
  and its `woke` is dropped (H16). `ENDING` gives back every tracked Wait.
- **Late answers.** A backend answer after the driver's own wait is never read; the attempt is `Lost` and was already
  counted. Each attempt is interpreted against the call's own `Try` and the class recorded in it (§8). A stale `woke` is
  digested and dropped. A caller that stopped waiting still gets the recorded answer (README §8c).
- **Trust boundary:** spend is limited by `max_attempts`, the `budget` (confirmed usage only: not a cost cap) and, beyond them, the
  Provider's policy and the backend account (§3).

## II.8 Replaceability

An independent Model honours Part I only: the request and result forms, carried without loss; the refusal kinds; the
class rules and the retry bound from a fixed start; `describe` fixed at creation; `Stop` through `manage` only. It may
use any backend, retry scheduler or state. Conformance from Part I alone:
- each refusal of §5 from a crafted request; `wait_s` above `retry_s` is `bad_request`; the same key with another
  `wait_s` is `conflict`;
- an answer with interleaved text and calls is sent back as an `assistant` message with `parts` and reaches the backend
  in the same order; a tool result with `error: true` reaches a backend with and without an error flag;
- two Workers with different configuration give the same `describe` and the same retry outcome for one executor;
- `Stop` through the management end ends the Model with every end given back; through any other end it changes
  nothing; a call after the give-back comes back `returned`;
- a summariser like §10 runs against the scripted driver, a fake `anthropic` and a fake `openai-compatible` server,
  with no caller change; no Registry, Provider or Agent; a Model restart is seen only as one of the three answers.

**Traces.**
1. **Normal:** `call(0, infer)` → `SERVE`: invoke → `ok {text, calls: [], stop: end}` → commit `DONE`, `reply`.
2. **Refused:** `call(1, infer {messages: []})` → M2 records `refused(bad_request)`; upkeep sends it; nothing sent.
3. **Passing failure, no other traffic:** `call(2, infer)` → `SERVE` commits `Try {attempts: 1}` → 503 → commits
   `next` → `Model.select` → `RETRY`: not due, spawns a Wait until `next` (commit) → `SERVE` rests, no hint → `woke`
   (H16) → `SERVE` selects `RETRY` → commits `attempts: 2` → attempt → `ok` (commit). Past `retry_s` or at
   `max_attempts`: `RETRY` answers `refused(unavailable)`.
4. **Stopped:** `Stop` through `manage` (M8a). A new `infer` → `refused(ending)` (M13). `SERVE` selects `ENDING`, which
   answers a waiting job `refused(ending)` and gives back its Wait (commit), then gives every end back (commit,
   `ENDED`).
5. **Recovered:** Worker lost after `Try {attempts: 1}` was committed and before the answer → the next activation
   finds the `Try` with `next: null` → `RETRY` counts the attempt, commits `attempts: 2`, infers again → `ok` (perhaps
   another text). The caller sees one answer; at most `max_attempts` attempts were made.

## II.9 Changes from d0172a4

1. **Its own states on the library** (`tool.md` §II.12 items 1–3). New `Model.serving` (`SERVE`), `Model.recovering`
   (`RECOVER`), `Model.adopting` (`ADOPT`), `Model.select` (replaces `after_serving`), the `step` field; `Model.dues`
   and `Model.clock_ms` removed; format 5 → 6. Regression: `tests/test_model_reference.py::test_a_retry_wakes_by_itself_
   and_new_input_waits_a_tick_at_most` is replaced by item 2's tests; `test_model_states_are_its_own` (every state of
   `ModelState.step` is a `Model` function); `tests/test_state_formats.py`.
2. **Retry woken by a Wait `RETRY` keeps (Pattern B).** `retry_s` may be `null`; `Model.serve_call` answers at once
   with `retry_s: null`; `Model.retrying_` attempts, sets `next` and plans the `retry` Wait (`timing.wait_plan`);
   `Model.described` adds `timed.retry_s`. Regression: `test_a_retry_is_woken_by_a_wait_with_no_other_traffic`;
   `test_serve_never_spawns_a_wait`; `test_retry_off_answers_a_passing_failure_at_once`;
   `test_a_woke_for_an_answered_retry_is_dropped`; `test_an_earlier_retry_gets_a_new_wait_within_max_waits`.
3. **Ending gives back every Wait.** `Model.ending` gives back each tracked Wait in (b) and no longer waits for own
   calls. Regression: `test_ending_gives_back_every_live_wait_then_every_end`.
4. **Content carried without loss.** (a) `protocol.message_error` accepts `{role: assistant, parts}` with `opaque`
   parts; `ClaudeBackend.messages` and `ChatCompletions.messages` keep their order. (b) `ClaudeBackend.infer`: a
   `tool_use` whose `input` is not an object raises `Unreadable` (today it becomes `{}`). (c) `ClaudeBackend.infer`
   keeps `thinking` and `redacted_thinking` blocks as `{type: "opaque", data}` parts and sends them back from a later
   request's assistant `parts`; other unknown blocks are named in `omitted`; a driver leaves out an opaque part it did
   not make and counts it in `opaque_dropped`; `protocol.result` and `protocol.readable` carry `parts`, `omitted`,
   `opaque_dropped`. (d) `ChatCompletions.messages` sends user `parts` as a content array, and a tool result with
   `error` as `{"error": true, "content": …}`; `ChatCompletions._infer` reads `message.refusal` as `stop: "refusal"`.
   Regression (`tests/test_model_backends.py`): `test_assistant_parts_reach_each_backend_in_order`;
   `test_a_non_object_tool_input_is_unreadable`; `test_thinking_blocks_come_back_as_opaque_parts_and_are_sent_back`;
   `test_an_opaque_part_of_another_driver_is_dropped_and_counted`; `test_unknown_response_blocks_are_named_in_omitted`;
   `test_a_tool_error_reaches_a_backend_without_an_error_flag`; `test_user_parts_keep_their_boundaries`;
   `test_a_chat_completions_refusal_is_stop_refusal`.
5. **Stream attempts.** `poster` takes an `attempt` mark (the Worker-clock ms at which the attempt starts; no new
   state); `Poster.delta` and `Poster.end` carry it; `Model.invoke` ends a failed attempt's stream with
   `abandoned: true`. Regression: `test_a_retried_inference_streams_each_attempt_apart`.
6. **Attempts and budget in committed state [v0.1].** `Retry` becomes `Try` (`attempts`, `next` nullable), the field
   `retrying` becomes `trying`; new fields `max_attempts`, `budget`, `spent`; `Model.serve_call` and
   `Model.retrying_` commit `attempts` before each backend call and give up at `max_attempts`; a `Try` found with
   `next: null` counts as a lost, possibly landed attempt; `budget_exhausted` checked before each attempt; `spent`
   grown in each answer's commit; `Model.check` keeps `max_attempts` and `budget` constant and `spent` growing;
   `Model.described` adds them. Regression: `test_a_read_call_lost_with_its_worker_is_attempted_at_most_max_attempts_
   times`; `test_each_attempt_is_counted_in_a_commit_before_the_backend_call`;
   `test_a_spent_budget_refuses_before_sending`; `test_spent_grows_by_each_answers_usage`.

7. **Each call's class recorded in its `Try` (revision 5, P0).** The class and the backend's guarantee were read
   from the executor's `effect` and `dedup_ttl_ms` at each attempt, so a call first attempted as `read` was retried,
   judged after a lost Worker and given up under a stricter class another call had brought since (a configuration
   change). `Try.effect`, `Try.dedup_ttl_ms` (set in `Model.serve_call`); `Model.count_lost`, `Model.attempt`,
   `Model.give_up`, `Model.recover`, `Model.settle` and the new `Model.ledger_call` read them; `Model.check` keeps them
   constant and refuses a `nonrepeatable` `Try`. Format 7 → 8 (`entelia.yaml`, `formats.md`, `state_versions.json`,
   `layout.py` FORMS). Regression (`tests/test_model_reference.py`):
   `test_a_retry_reads_the_class_its_call_recorded_at_its_first_attempt_never_the_executors_now`;
   `test_a_lost_workers_attempt_is_judged_by_the_class_recorded_before_it`;
   `test_a_nonrepeatable_call_lost_with_its_worker_stays_uncertain_whatever_the_driver_says_after`;
   `test_a_try_keeps_its_recorded_class_and_guarantee`.
8. **The budget named a limit on confirmed usage (revision 5, P1).** §3, §4.2, §5, §6, II.4 say what it counts and
   that it is not a cost cap; the field `cost` of `Budget` and `spent` becomes `priced` (those tokens at the stated
   prices), in `BUDGET_SCHEMA`, `budget_ok`, `Spent`, `Model.exhausted`, `Model.spend`, `Model.described`, the
   descriptor `init/std.model.json` (format 8, with change 7). Tests: `test_spent_grows_by_each_answers_usage`,
   `test_a_spent_budget_refuses_before_sending` with `priced`.
9. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
   `Kept.target`, `Kept.req_digest` in `ModelState`'s `record`. Its calls name them where the library does
   (`Kept.named`), so an operator's recovery of a lost ledger rebuilds an open call's row as the call its `call_id`
   names. Format 8 → 9 (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the
   conformance layout). Tests: tool.md change 7's.
10. **`describe.sizes`; `kept: false` [v0.1]** ([`tool.md`](tool.md) §II.12 changes 9, 10; owner's decisions C4, C8).
   `sizes` from the library's `described`; a non-read Model keeps no result body (`retain_results = False`), so
   `check_effect(happened)` answers `kept: false`. No state changes, so no format bump. Tests: tool.md changes 9, 10.

**Gaps found in the code** (not changed here):
- `openai-compatible` streams ask for `usage` only through `stream_options`; a server that ignores it answers
  `usage: null`, which the budget cannot count.

---

## Open questions

Settled 26 to 28 December and written in above: F1, F2, what class `read` covers, C8, F4, A1; reasoning blocks are
opaque parts (owner decision of 28 December); attempts bounded in committed state, with an optional budget.

None open in this file.
