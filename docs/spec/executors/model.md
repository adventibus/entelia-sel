# Model: one inference, one model, one backend

**Status: first design, for approval before any code changes.** It builds on [`README.md`](README.md) and
[`tool.md`](tool.md), and follows README §8 and §8a. **[now]** is the code at `entelia-sel` `2534320` (its
`file:line` references are in Part II §II.9); **[new]** is proposed. Formal and the Engine are not changed. Paths
in Part II are under `packages/model/src/entelia_model/` unless written in full.

---

# Part I: public contract

## 1. Purpose

- **What it does.** A Model executor answers one inference request with the next text and the tool calls the model
  asks for. It serves one model on one backend, fixed when the executor is made [now].
- **What it does not do.**
  - It keeps no conversation. Every request carries all the messages it needs [now].
  - It never runs a tool. A tool call in its answer is data; what it means is the caller's [now].
  - It does not know who asks, or that an Agent exists.
  - It does not choose or switch models, and never falls back to another backend [now]. Using
    another model means using another Model executor. [new] A provider's own fallback is asked for only if the
    creator set `fallback: true`; the answer always names the model that answered (decision F2).
  - It writes no system text of its own. The caller's system text and tools go to the backend as given [now].

## 2. Endpoint

- **How one is obtained:** from a Provider (`prov(std.model, def)`, within that Provider's policy), from a Registry
  `lookup`, or from the executor that made it. Holding an end is enough to use it.
- **Duplicated:** a duplicate is an equal end; its calls are its own (`tool.md` §3).
- **Given back:** a caller gives its end back when it is done; a Model with no end out holds nothing and no Worker [now].
- **Ends in answers:** none, except resolver ends ([`tool.md`](tool.md) §2).
- **The management end [new]** (decision A1 of 28 December) is the creator's, named at creation, or none; it is never
  lent, and a duplicate of it is an ordinary calling end. It is the only end through which `Stop` is accepted (§8).

## 3. Authority

- **Every end of a Model's channel carries the same rights:** `infer`, `describe` [new], and, where its class is not
  `read`, the settlement operations of [`tool.md`](tool.md) §4.2 for the calls made through that end.
- **No scope and no principal.** A Model binds no authority to an end.
- **No narrower end.** [new] **One management end** (§2), for `describe` and the `Stop` notice only: `infer` and the
  settlement operations through it are `refused(not_permitted)`. Ending a Model is its creator's business (a Provider,
  or whoever spawned it), through that end.
- **Cost, a trust boundary.** Whoever holds an end can spend the backend's money. A Model keeps no budget [now] and
  binds none to an end (decision C8 of 27 December): limiting spend is the Provider's policy (at creation) or the
  backend account's; an Agent manages its own task budget from the `usage` it is answered. There is no budget system
  in the SDK. A per-end Model limit is added only when a shared Model is shown to need one; none exists now.

## 4. Operations

### 4.1 `infer`

**Request.**

| Field | Type | Required | Meaning |
|---|---|---|---|
| `op` | `"infer"` | yes | |
| `system` | `str` | no, default `""` | the system text |
| `messages` | `[Message]`, at least one | yes | the conversation so far, oldest first |
| `tools` | `[Tool]` | no, default `[]` | the tools the model may ask for |
| `stream` | `{ref: str, turn?: any}` | no | where text is shown while it is generated; a hint, not part of the call's identity [now] |
| `wait_s` | `int`, 1..`retry_s` | no, default `retry_s` | [new] a shorter bound on the retries of passing failures for this request (§9); part of the call's identity (decision F4 of 27 December) |

`Message` is one of [now]:
- `{role: "user", text: str}`; [new] or `{role: "user", parts: [Part]}`;
- `{role: "assistant", text?: str, calls?: [Call]}`;
- `{role: "tool", id: str, content: any}`, the result of the call with that `id`; [new] `error?: bool`, set when the
  tool reported a failure (for example an MCP `ok {error: true}`), passed to backends that have such a flag.

`Call` is `{id: str, name: str, input: object}`. `Tool` is `{name: str, description?: str, input_schema?: object}`;
`input_schema` defaults to `{"type": "object"}`.

`Part` [new] is `{type: "text", text: str}`. Other part types (`image`, `document`) are named here so that a
request carrying one is refused by name, never dropped: `refused("unsupported: image")`. A backend that accepts one
lists it in `describe.input_parts`. (Image input waits, by decision of 25 December.)

**Result `ok`.**

| Field | Type | Meaning |
|---|---|---|
| `text` | `str` | the model's text, all text parts joined |
| `calls` | `[Call]` | the tool calls it asks for, in order |
| `stop` | `"end" \| "tool" \| "refusal" \| "max_tokens"` | why it stopped [now] |
| `usage` | `{input_tokens: int, output_tokens: int, cache_read_tokens?: int, cache_write_tokens?: int} \| null` | [new] what the backend counted; `null` if it said nothing |
| `model` | `str \| null` | [new] the model that answered, as the backend names it; it may differ from the executor's when the backend served a fallback |
| `parts` | `[{type: "text", text} \| {type: "call", id, name, input}]`, optional | [new] text and calls in the order the model gave them; `text` and `calls` stay, made from it. Written only when that order says more than `text` followed by `calls` (absent: one text part, if any, then the calls), so that an answer does not carry its text twice for nothing (stage 2 integration, 26 December: the duplicate halved the largest answer that fits the result bound) |

### 4.2 `describe` [new]

- **Request:** `{op: "describe"}`.
- **Result:** `ok {model: str, context_tokens: int | null, output_tokens: int | null, input_parts: [str], tools: bool,
  streaming: bool, options: {maxTokens?: int, temperature?: number}, retry_s: int, fallback: bool, effects: Effects,
  ops: {infer: {revision: str}}}`.
  - Every value is fixed when the executor is made (decision F1), never taken from a Worker's configuration, so every
    Worker answers the same.
  - `context_tokens`, `output_tokens`: the backend's limits as the creator gave them; `null` if unknown.
  - `input_parts`: always contains `"text"`. `options`: what this executor sends with every request.
  - `effects`: as [`tool.md`](tool.md) §4.3; `repeat_safe` is `["infer"]` for class `read` (a second charge excluded,
    §6), and otherwise only if the driver or operator states that a repeat is safe under concurrent callers;
    `supersedable` is empty unless so stated (§6); `reconcile: false`.
  - `ops.infer.revision` (README §6): a digest of `model`, the limits, `input_parts`, `tools`, `streaming`, `options`
    and the class. It changes exactly when one of them changes.
- **Why an operation:** an endpoint can arrive without a Registry; its holder must still learn what the Model takes
  (decision of 25 December).

### 4.3 Settlement operations

Only where the class is not `read`: `check_effect`, `record_resolution`, `resolver`, and [new] `unsettled`, exactly as
[`tool.md`](tool.md) §4.2. A `read` Model refuses them `unknown_call` [now].
`reconcile` is not offered (`unknown_op`).

## 5. Results

**`infer`.** `stop` is `tool` when `calls` is not empty and the backend gave no other reason [now]. A model's refusal to answer is `ok` with `stop: "refusal"`, not a refusal of the call.

| `why` | When | Status |
|---|---|---|
| `bad_request` | `system` not text, `messages` empty or not a list, `tools` not a list | [now]; [new] also `wait_s` not an integer in 1..`retry_s` |
| `bad_message` | a message of none of the three forms | [now] |
| `bad_tool` | a tool without a text `name` | [now] |
| `unsupported: <what>` | a part type, a message flag or an option this backend does not take (`describe` says which) | [new] |
| `too_long` | the backend said the request exceeds its context | [new] |
| `rate_limited` | the backend kept refusing for load past the retry bound (§9) | [new] |
| `unauthorized` | the backend refused the Worker's credential | [new] |
| `unknown_model` | the backend does not know the model | [new] |
| `rejected: <status>` | any other answer of the backend that it did nothing | [new]; replaces `backend_error` for this case |
| `bad_response` | class `read` only: the backend answered something that cannot be read as a result | [new]; replaces `backend_error` for this case |
| `unavailable` | class `read` only: the backend could not be reached or did not answer, past the retry bound | [new] |
| `backend_error` | [now] every backend failure that is not passing | replaced by the rows above |
| `program_error` | [now] an unexpected exception, after 3 attempts, class `read` | [new] `bad_response` |

Plus the envelope refusals of [`tool.md`](tool.md) §5 (`unknown_op`, `too_large`, `released`, `conflict`,
`unresolved_effects`), [new] `not_permitted` (an operation through the management end other than `describe`), and
[new] `ending`: the Model accepted `Stop` (§8) and takes no new call; nothing was sent. `uncertain` only where the class is not `read`: the request was sent and no usable answer came,
so the backend may have acted (charged, or done what a non-pure backend does). A `read` Model never answers
`uncertain`.

**`describe`:** the envelope refusals only.

**What the caller does:**

| Answer | What the caller does |
|---|---|
| `ok` | use it; `stop: "max_tokens"` means it was cut, `stop: "refusal"` that the model declined |
| `refused(bad_* / unsupported)` | fix the request; nothing was sent |
| `refused(too_long)` | shorten the conversation (a caller's compaction), then send under a new key |
| `refused(rate_limited / unavailable)` | try later under a new key, or use another Model executor |
| `refused(unauthorized / unknown_model / rejected)` | an operator's matter; another Model executor may serve |
| `refused(ending)` [new] | nothing was sent; this Model takes no new call. Use another Model executor |
| `uncertain {call_id}` (non-read classes only) | the backend may have acted. A new call under a new key accepts a second charge and is no evidence about the first. Close the first call `happened` (basis `statement`), the usual close for a Model, or settle it as [`tool.md`](tool.md) §6 says |

## 6. Effects

- **Effect class.** The executor's own: `read` unless its creator asked for a stricter one, and never weaker than its
  backend's driver promises; it only ever gets stricter [now]. For the shipped
  drivers it is `read` [now].
- **What class `read` covers here, exactly.** *Covered:* the request changes nothing that a later request or another
  party can observe through the backend: no stored conversation, file, tool run or other state. *Not covered, and may
  happen once per attempt:* billing and token quota (a request is charged each time it is sent: each retry within the
  bound and each resend after a lost Worker; the number of resends after lost Workers has no bound), rate-limit
  counters, the provider's logs and retention, and a provider-side prompt cache. A backend that keeps state per
  request (a stored response, an assistant thread, an upload) is not `read`, and its driver must say a stricter class.
- **Settlement specifics.** `infer` is not `supersedable` unless the driver or operator states that superseding is safe
  for the backend; then, besides the conditions of [`tool.md`](tool.md) §6 (fenced, `by` of the same end), `by` must
  have the same request and be answered `ok`. `inspected` needs a fence and evidence from the backend that decides
  what the request did.
- **No fallback inside Entelia:** a Worker that cannot serve the executor's target leaves the call unanswered for
  another Worker [now]. [new] A backend that may itself answer with another model reports it in
  `model`.
- **Streaming is a hint.** Text shown while it is generated is not committed and may differ from the answer; only the
  answer counts [now].
- **Kept:** each answer until its key is released. Only the operation of a request is kept in the effect ledger, never
  what it says [now].

## 7. Concurrency

- **Order:** answers come in any order (README §1); several requests are served one after another by one executor.
  [new] A request waiting out a passing failure (§9) does not hold up the others: later requests are served while it
  waits.
- **Repeat:** the same key and request gets the recorded answer, nothing sent (README §1). A new key is a new
  inference, paid again, and the answer may differ.

## 8. Lifecycle

- **Creation:** by a Provider or any creator, with `target`, `model`, `options`, the class and [new] `limits`,
  `retry_s`, `fallback` and the management end (or none), all fixed then.
- **Ending words (README §6)** [new] (decision A1 of 28 December): only the `Stop` notice, and only through the
  management end. A `Stop` through any other end, a second `Stop`, and every other notice are read and have no effect
  (`tool.md` §8); a Model created with no management end accepts no `Stop`. After `Stop` the Model takes no new call:
  each is answered `refused(ending)`, except a repeat (its recorded answer) and, for classes other than `read`, the
  settlement operations `check_effect`, `record_resolution`, `unsettled` (served, so callers can still settle
  `uncertain` calls). Calls read before `Stop` are answered: one waiting out a passing failure (§9) is answered
  `refused(ending)` at once, because its last attempt was not sent, was refused, or (class `read`) could change
  nothing. Then every end is given back and the Model ends. A call that reaches an end after that comes back to its
  sender unread (`returned`). Unsettled calls stay in the effect ledger, where the operator settles them (`tool.md`
  §3); a Model has no `reconcile` that could settle them first. Accepting `Stop`, ending and the backend's own clean-up
  are three facts: a Model holds no outside resource after its last answer, so ending leaves nothing to clean up
  there.
- **Lifetime and clean-up:** an answer leaves when its key is released or its end given back; nothing else outlasts a
  call (no conversation, no stream). Unsettled calls (non-read classes only) never leave by clean-up
  ([`tool.md`](tool.md) §8).

## 9. Limits

- **Passing failures are retried, within a bound.** [now] a timeout, a lost connection or a status 408, 425, 429, 5xx,
  529 is retried after a growing pause, with no bound; the caller waits. [new] Retried until `retry_s` (fixed at creation, default 600) has passed
  since the first attempt, or the request's `wait_s` if it gave a shorter one; then `refused(rate_limited)` for 429,
  else `refused(unavailable)` for `read` and `uncertain` for other classes. Every Worker applies the same bound to
  the call. [new] While one request waits between attempts, other requests of the same executor are served.
- **Size:** an answer is at most `bounds.result()` (255 KiB at the default commit limit). A larger one is
  `refused(result_too_large: …)` for `read` and cut to `ok {truncated, bytes}` for other classes [now].
- **What may differ by backend**, said in `describe`: context and output limits, accepted input parts, whether tools
  and streaming are supported, which options are accepted, whether `usage` and `model` are reported, and the effect
  class. The request and result forms are the same for every backend [now].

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

`Model` is a [`tool.md`](tool.md) Part II `ToolService`: it reuses the shared bookkeeping, handlers H1–H15 and
`SERVE`, `RECOVER` and `ADOPT`. What follows is Model's own: its rows, its state, the steps of `SERVE` that differ,
[new] its own control states `RETRY`, `ENDING` and `ENDED`, and its backend.

## II.1 Contracts

- **Provided:** Part I (`infer`, `describe` [new], the settlement operations for non-read classes).
- **Required (other executors):** none. A Model calls no executor; `calls` and `links` stay empty.
- **Required outside Entelia:** the driver's backend, reached as the Worker's configuration says (`targets.py`); for a
  non-read class, the effect ledger; for streaming, the gateway's stream endpoint (`stream_url`, `stream_key`), outside
  any commit.

## II.2 Message inventory

**Received on any end** (every end but the management end is a calling end; resolver ends only for non-read classes;
[new] the management end, `manage`, takes `describe` and `Stop`):

| Kind | Variants |
|---|---|
| `call infer` | valid; schema-invalid (`bad_request`, `bad_message`, `bad_tool`, [new] `unsupported: …`, `wait_s` out of range); a repeat; any envelope case of `tool.md` §II.2 |
| `call describe` [new] | valid |
| `call` settlement (`check_effect`, `record_resolution`, `resolver`, [new] `unsettled`) | class `read`; class not `read`; through a resolver |
| `call` other op (`reconcile` included) | unknown op |
| `release` | as `tool.md` §II.2 |
| `reply` | always uncorrelated (a Model makes no calls) |
| `Stop` | from its creator (for example a session's `U`, `session.md` §4.4): [new] through `manage` (accepted once), or through any other end (no effect) |
| any `call` after `Stop` [new] | a repeat; a settlement call; any other (answered `ending`) |
| `call` through `manage` [new] | `describe`; any other op (`not_permitted`) |
| `withdraw {key}` | from a caller that stopped waiting |
| other notices, uninterpretable bytes | as `tool.md` §II.2 |

**Sent:** `reply` per call; resolver ends (non-read only); `close` of given-back channels; [new] in `ENDING`, every
end given back over itself.

## II.3 State schema

`ModelState` (`__init__.py:49-54`) is `ToolState` (`tool.md` §II.3) plus:

| Field | Type, initial | Fact | Changed by | Created / removed | Invariant, max |
|---|---|---|---|---|---|
| `format` | `int`, 3 | layout | never | creation | constant |
| `target` | `dict`, `{"driver": "scripted"}` | which backend: `{driver, service}`, `{driver, endpoint}` or `{driver}` (`targets.py:66-74`) | creator only (`INIT`, `__init__.py:67`) | creation | no secret or URL credential |
| `model` | `str`, `"echo"` | the backend's name for the model | creator only | creation | ≤ 64 characters |
| `options` | `dict`, `{}` | `maxTokens` (1..200000), `temperature` | creator only | creation | schema `__init__.py:69-72` |
| `effect` | `str`, `"read"` | the executor's class | creator; `SERVE` makes it stricter before a call's first serving (`__init__.py:85-89`) | creation | only gets stricter (`__init__.py:78-80`) |
| `limits` | `dict`, `{}` | [new] `context_tokens`, `output_tokens`, `input_parts`, `tools`, `streaming` (F1) | creator only | creation | constant |
| `retry_s` | `int`, 600 | [new] the retry bound (F1) | creator only | creation | constant |
| `fallback` | `bool`, `false` | [new] whether the provider's own fallback may be asked for | creator only | creation | constant |
| `manage` | `Endpoint \| null`, `null` | [new] the management end (A1 of 28 December) | creator only; cleared when its channel closes | creation | never a calling end; ≤ 1 |
| `step` | `SERVE \| RECOVER \| ADOPT \| RETRY \| ENDING \| ENDED`, `SERVE` | [new] the control state (`tool.md` §II.5; §II.5 here) | `ctx.enter` in state functions | creation | `ENDING`, `ENDED` only with `stopping` |
| `stopping` | `bool`, `false` | [new] `Stop` came through `manage` | M8a | — | only false → true |
| `retrying` | `list[Retry]`, `[]` | [new] `Retry {via, key, since: int, next: int}`: `since`, the first passing failure of a call not yet answered; `next`, the earliest time of its next attempt; both in ms from the Worker's clock (a backend fact, like the ledger's `at`) | `SERVE` adds on a first passing failure; `RETRY` sets `next` or removes; `ENDING` removes; `since` never changes; removed also when its channel closes | first passing failure / settled | one per job in `work`, so ≤ 32 |

No conversation, secret or stream position is ever in the state.

## II.4 Handlers

Model has no handler class of its own; these are the rows of `tool.md` §II.4 as they apply to Model's messages. M1–M5
are taken while `stopping` is false; [new] M12–M13 replace them once it is true (M11 in both, before M1); the others
always, in every control state. "Answer later" is recorded in `answers` and sent by K1 of the next state function.

| # | Contract | Message type | Endpoint | Authority | Validation | State mutation | Disposition | Then |
|---|---|---|---|---|---|---|---|---|
| M1 | §4.1 | `call infer` | any | any end | envelope (H1–H7); [new] `request_error` and the `unsupported`/`wait_s` checks against `limits` and `retry_s` | `work += Job` | consume (or defer by H5) | `SERVE` 7.1–7.4 |
| M2 | §5 | `call infer`, schema-invalid | any | any end | [new] the checks of M1 fail | answer later `refused(<why>)`; nothing reaches the ledger | consume | K1 sends. [now] found only in `invoke`, after any intent |
| M3 | §4.2 | `call describe` [new] | any | any end | envelope | `work += Job` | consume | `SERVE`, local |
| M4 | §4.3 | `call` settlement | calling or resolver | resolver rights (H6) | envelope | `work += Job` | consume | `SERVE`: for class `read`, `unknown_call` (`tool.py:225-226`) |
| M5 | §5 | `call`, other op | any | — | `op ∉ OPS` | answer later `unknown_op` (H4) | consume | K1 sends |
| M6 | `tool.md` §4.1 | `release` | calling | — | H9–H11 | as H11 | consume / defer by H10 | — |
| M7 | README §8a | `reply` | any | — | never correlated | `strays += 1` (H13) | consume | — |
| M8 | §8 | `Stop` | any end but `manage`; or `manage` once `stopping` | — | well-formed | [now] none; [new] `strays += 1` | [now] defer, no condition (H14); [new] consume, no effect | — |
| M8a | §8 | `Stop` [new] | `manage` | management | well-formed; not `stopping` | `stopping = true` | consume | `SERVE` (d) → `ENDING` |
| M9 | `tool.md` §5 | `withdraw {key}` | calling | — | well-formed | [now] none; [new] `strays += 1` | [now] defer, no condition; [new] consume: the call is still served and answered | — |
| M10 | — | other notices; uninterpretable | any | — | — | `strays += 1` [new for notices] | consume | — |
| M11 | §3 | `call` other than `describe` [new] | `manage` | none for it | op ≠ `describe` | answer later `refused(not_permitted)` | consume | K1 sends |
| M12 | §8 | `call`, after H1–H7: a repeat of a kept call (same end, key, request), or (class not `read`) `check_effect`, `record_resolution`, `unsettled` [new] | calling or resolver (H6) | as before `Stop` | `stopping` | `work += Job` (a repeat is answered from `record`) | consume (or defer by H5, taken once `SERVE` has served `work`) | `SERVE` |
| M13 | §8 | any other well-formed `call` (a new `infer` or `describe`, `resolver` included) [new] | any | — | `stopping`; well-formed (else H1–H4) | answer later `refused(ending)` | consume: an unread call would block the give-back (README §8a) | K1 sends |

## II.5 State functions

[now] one state function, `serve` (the shared one), which also retries passing failures inside the call. [new] The
shared states `SERVE`, `RECOVER`, `ADOPT` of `tool.md` §II.5, and Model's own, one responsibility each (README §8a):

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SERVE` | serve each new call once (`infer` attempted once) | calls (M1, M3, M4, M12) | the call's reply | `RECOVER`, `ADOPT` (shared); `RETRY` when a `Retry` is due; `ENDING` when `stopping` and nothing is owed; else stays |
| `RETRY` | retry scheduling: attempt again each job whose `Retry.next` has come, or give it up at its bound | `Retry.next` (time) | the reply of a job answered or given up | `SERVE` |
| `ENDING` | ending: refuse the jobs waiting between attempts, then give every end back | `work`, `answers`, `INTENT` empty | `refused(ending)`; every end given back | `SERVE` (something to serve), `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

### II.5.1 `SERVE` (Model's steps)

1. **Meaning.** Answer every new `infer` and `describe` read, each attempted once here.
2. **Precondition.** As `tool.md` §II.5.1.
3. **Guards in priority order.** As `tool.md` §II.5.1 (a)–(c); per `infer`: `repeated` → (first serving) class made
   stricter → class path → `reachable` (`targets.resolve`, `__init__.py:105-106`). [new] A job with a `Retry` is not
   served here (it is `RETRY`'s); the oldest job without one is next, so a waiting job never holds up the others.
   (d), Model's own, in order: a `Retry` with `next ≤ now` → enter `RETRY`; `stopping`, and `work` holds only jobs
   with a `Retry` or nothing → enter `ENDING`. Then (e) of `tool.md`.
4. **State read and changed.** As `tool.md`, plus `effect`, [new] `retrying` (added only).
5. **Channel operations.** `reply`; for non-read classes, resolver ends.
6. **Backend operations.** `targets.resolve` and `infer` or `infer_stream`; the stream poster (outside commits); the
   ledger only for non-read classes.
7. **Execution order and commits.** K, then per call:
   1. `repeated` → recorded answer. Ends.
   2. If the call has no entry: `effect = stricter(effect, driver promise)` (`__init__.py:85-89`); this change goes into
      the call's first commit, so the class a call was recorded under holds on every Worker.
   3. Class `read` (every shipped driver): `invoke` once (`__init__.py:108-129`): [now] `request_error` → refused;
      resolve the adapter; body `{system, messages, tools, options}`; stream through `infer_stream` if the adapter has
      it and the request has a usable `stream`; the poster is ended in every case; `BackendError` or an unknown `stop`
      → `refused(backend_error)`; else `ok`. **Commit** the result and the reply together.
   4. [new] A passing failure (`Transient`): add `Retry {via, key, since: now, next: now + 1000}`, leave the job in
      `work`, **commit**, go on with the next call. No second attempt and no bound decision here: both are `RETRY`'s.
   5. Other classes: the `idempotent`/`deduplicated`/`nonrepeatable` paths of `tool.md` §II.5.1, with the ledger
      keeping only `{op}` (`shown`, `__init__.py:100-101`) and no result body (`retain_results = False`).
   `describe` [new]: local; reads `model`, `limits`, `options`, `retry_s`, `fallback`, `effect`; **commit** with the reply.
8. **Next control state.** `RECOVER`, `ADOPT`, `RETRY`, `ENDING`, or `SERVE`.
9. **Rest or release.** Rest as `tool.md`; with a `Retry` whose `next` is later, `RetryLater(min(min(next) − now,
   tick_ms))` (README §8a: a call arriving meanwhile waits at most a tick), whose wake runs `SERVE`, which enters
   `RETRY` once a `next` has come. `Unresolvable` (no such driver, service, secret or allowed
   endpoint): the activation ends with nothing committed; another Worker serves. [now] `Transient` ends the activation
   with nothing committed and no bound.
10. **Recovery, Worker lost:**

| Lost | Next activation | Outside |
|---|---|---|
| during or after the inference, before its commit (`read`) | the call is read again and inferred again | paid again; the caller sees one answer |
| after the `Retry` commit [new] | the job waits for `RETRY`, with the same `since` and `next`: the bound is not restarted, and the calls behind it are served | — |
| non-read class | as `tool.md` §II.5.1 item 10 | as there |

### II.5.2 `RETRY` [new]

1. **Meaning.** Retry scheduling: each job whose `Retry.next` has come is attempted again, or given up at its bound.
2. **Precondition.** `step = RETRY`, entered by `SERVE` (d); at least one `Retry` with `next ≤ now` (`now` read once).
3. **Guards, per due `Retry`, oldest `since` first.** (a) `now − since ≥ min(retry_s, wait_s)` → give up; (b) `stopping`
   → leave it (it is `ENDING`'s); (c) otherwise attempt.
4. **State.** `retrying`, `work`, `record`.
5. **Channels.** K's; the reply of each job answered or given up.
6. **Backend.** `invoke` once per attempted job, as `SERVE` 7.3 (class `read`) or 7.5.
7. **Commits.** Per job: give up → `refused(rate_limited)` (429) or `refused(unavailable)` (`read`) / `uncertain` (other
   classes), `Retry` and job removed, **commit**; attempt → answer: result and reply, `Retry` and job removed,
   **commit**; `Transient` again → `next = now + min(max(now − since, 1000), 60000)` (the pause grows with the time
   already waited, at most a minute), **commit**. The last commit holds `ctx.enter(SERVE)`.
8. **Next.** `SERVE`.
9. **Rest.** Never: it acts on each due job, then enters `SERVE`.
10. **Recovery.** Lost before a job's commit: its `Retry` is unchanged; it is attempted again (class `read`: paid
    again, one answer). After: answered, or a later `next` committed.

### II.5.3 `ENDING` [new]

1. **Meaning.** Finish ending once `Stop` came through `manage` (A1 of 28 December): refuse the jobs that wait between
   attempts, then give every end back.
2. **Precondition.** `stopping` (M8a), entered by `SERVE` (d).
3. **Guards in priority order.** (a) a job in `work` without a `Retry`, an `answer` owed or an `INTENT` entry (read by
   M12 or M13 in this or an earlier activation) → enter `SERVE`, nothing else; (b) jobs with a `Retry` → answer each
   `refused(ending)`; (c) none of the above → give every end back.
4. **State.** `work`, `retrying`, `answers`.
5. **Channels.** K's; the refusals; `transfer(e, via=e)` of every end it holds (calling, resolver and `manage`).
6. **Backend.** None; for a non-read class the reservation of a refused job is closed as for a call refused before
   sending (`tool.md` §II.5.1). Its last attempt was `NotSent`, `Rejected(rate_limited)`, or (class `read`)
   `Unknown(lost)` with no effect to settle, so this refusal is not a guess about an effect.
7. **Commits.** (b): one, the refusals with the `Retry`s and jobs removed. (c): one, the give-back with
   `ctx.enter(ENDED)`. `UNCERTAIN` entries stay in the ledger, where the operator settles them (`tool.md` §3).
8. **Next.** `SERVE` (a), `ENDING` after (b), `ENDED` after (c).
9. **Rest.** Never while it holds an end. Callers that keep sending settlement calls keep the Model between `SERVE` and
   `ENDING` as long as they send; each is answered.
10. **Recovery.** Lost before (b)'s commit: the same jobs are refused again, once. Lost before (c)'s commit: the
    messages are read again and (a) or (c) holds again. After: `ENDED`.

### II.5.4 `ENDED` [new]

Terminate in the first commit of an activation with no end in view; else Rest. Recovery: checked again.

## II.6 Backend interface

**[now] `ModelBackend`** (`__init__.py:25-31`, `targets.py:21-40`):
- `effect`: the class a repeated request needs; a driver that says none is not loaded (`targets.py:135-136`).
  `deduplicated` also needs `dedup = {ttl_ms, equal, failed}`, else it counts as `nonrepeatable`
  (`targets.py:140-150`). An operator may declare a stricter class per service (`model_services.<name>.effect`).
- `__init__(cfg, connection)`, `connection = {endpoint, secret, ambient}`; `infer(model, request) -> result`;
  optional `infer_stream(model, request, on_delta)`.
- Raises `Unresolvable` (no such driver, service, secret or allowed endpoint), `Transient` (passing), or
  `BackendError` (permanent, or an answer outside the contract).

| Driver | Class | Notes |
|---|---|---|
| `scripted` | `read` | scripts from `model_scripts`; `echo` built in (`scripted.py`) |
| `anthropic` | `read` | its SDK's retries off (`claude.py:36`); a `temperature` option raises `BackendError` (`claude.py:70-71`); asks for the provider's server-side fallback (`claude.py:96-97`) |
| `openai-compatible` | `read` | `model_timeout_s` default 120 (`chat_completions.py:67`); an error inside a stream after status 200 is `BackendError` (`chat_completions.py:103-104`); a stream that ends early is `Transient` (`chat_completions.py:120-121`) |

**[new] What a backend must say.**
- Every failure is `NotSent`, `Rejected(kind)` or `Unknown(why)` ([`tool.md`](tool.md) §II.6). `Rejected` kinds:
  `too_long`, `rate_limited`, `unauthorized`, `unknown_model`, `unsupported: <what>`, `rejected: <status>`. `Unknown`
  says why: `lost` (sent, then a timeout, a lost connection, 408 or 5xx: a passing failure) or `unreadable` (status
  200 with an answer that cannot be read; any other exception after sending counts as this). Neither is `Rejected`:
  the backend may have acted.
- **Model's mapping of `Unknown`**, refining `tool.md` §II.6 for class `read`: `lost` is retried within the bound,
  then `refused(unavailable)`; `unreadable` is `refused(bad_response)` at once, not retried. For other classes both
  are `uncertain`. This is the table below.
- The result adds `usage` and `model` when the backend reports them, and `parts` in order.
- `limits(model) -> {context_tokens, output_tokens, input_parts, tools, streaming, options}`: what the creator (or a
  Provider making the executor) copies into `limits` at creation; unknown values `null`.

| Backend condition | `read` | other classes |
|---|---|---|
| target not resolvable on this Worker | no answer; another Worker | same |
| failed before sending | retried within the bound, then `unavailable` | same |
| 400 "too long", 401/403, 404, other 4xx | `refused(too_long / unauthorized / unknown_model / rejected: <status>)` | same |
| 429 | retried within the bound, then `refused(rate_limited)` | same |
| sent, then timeout, lost connection, 408, 5xx | retried within the bound, then `refused(unavailable)` | `uncertain` |
| 200 with an answer that cannot be read | `refused(bad_response)` | `uncertain` |

**A backend never decides** the class it is recorded under after the first serving, the answer to a recorded call,
whether another model may stand in (only `fallback`), the retry bound, or when Entelia commits.

## II.7 Lifetime, clean-up, trust boundaries

- `Kept` entries as `tool.md` §II.7; `retrying` entries leave with their call. Nothing else is kept per request.
  [new] `manage` leaves when its channel closes; after that the Model can no longer be stopped and lives until its
  creator's lifecycle ends it, as one created with no management end.
- For class `read`, nothing is reserved in the effect ledger, and the Worker needs none (`__init__.py:74-76`).
- Trust boundary: spend is limited only by the Provider's policy and the backend account (§3).

## II.8 Traces

1. **Normal:** `call(0, infer)` → `SERVE`: invoke → `ok {text, calls: [], stop: end}` → commit `DONE`, `reply`.
2. **Refused:** `call(1, infer {messages: []})` → [new] M2 records `refused(bad_request)`; K1 sends it; nothing
   sent to the backend.
3. **Passing failure:** `call(2, infer)` → 503 → [now] `Transient`, nothing committed, later `ok`. [new] `SERVE`: `Retry {since}`
   committed, `RetryLater`; at `next`, `RETRY` attempts again; past `retry_s`, `RETRY` answers `refused(unavailable)`.
4. **Stopped:** the caller stops waiting on its own side (or sends `withdraw`, read by M9 and ignored); the Model still
   answers; the caller ignores the answer and releases the key. [new] **Ended:** the creator sends `Stop` through
   `manage`: M8a sets `stopping`. `SERVE` answers a call read before `Stop`, K1 a new `infer` `refused(ending)` (M13),
   `SERVE` a repeat from its record (M12); then `SERVE` enters `ENDING`, which answers a job waiting for its
   `Retry.next` `refused(ending)` (commit) and, with nothing owed, gives every end back (commit, `ENDED`); the next
   activation terminates. A
   `Stop` through a duplicate of `manage` is read and changes nothing (M8).
5. **Recovered:** Worker lost after the inference and before the commit → next Worker reads `call(3)` again → infers
   again → `ok` (possibly a different text). The caller sees one answer.
6. **[new] Non-read class:** a service declared `idempotent` by the operator; the answer is lost after sending →
   `uncertain {call_id}`.

## II.9 [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I; `tool.py`, `bounds.py`, `runtime.py` are in
`std/src/entelia_std/`):
- §1: `__init__.py:49-54`, `__init__.py:1-5`, `protocol.py:9-11`, `targets.py:36-40`, `claude.py:1-4`.
- §4.1: `__init__.py:97-98` (stream a hint), `protocol.py:25-42` (`Message`), `protocol.py:22` (`stop`).
- §4.3: `tool.py:225-226`.
- §5: `protocol.py:50-52`; `bad_request` `protocol.py:27-29`, `bad_message` `protocol.py:30-39`, `bad_tool`
  `protocol.py:40-41`, `backend_error` `__init__.py:120-122` and `__init__.py:126-128`, `program_error` `tool.py:358`.
- §6: `__init__.py:54`, `__init__.py:78-89`; shipped drivers `claude.py:22`, `chat_completions.py:60`, `scripted.py:21`;
  `targets.py:36-40`, `__init__.py:34-46`, `__init__.py:100-103`.
- §9: `targets.py:32-35`, `runtime.py:125`; `bounds.py:151-173`, `tool.py:222`; `protocol.py:1-3`.
- §10: `examples/compositions/analyst.py` is the example's pattern with a Workspace.

| # | [now] | [new] |
|---|---|---|
| 1 | every permanent failure `refused(backend_error)` (`__init__.py:120-128`) | kinds: `too_long`, `rate_limited`, `unauthorized`, `unknown_model`, `unsupported`, `rejected`, `bad_response`, `unavailable` |
| 2 | an unreadable answer after status 200 is `refused(backend_error)` in every class (`claude.py:80-87`, `chat_completions.py:156-170`) | `uncertain` for classes other than `read` |
| 3 | passing failures retried with no bound, 429 included (`targets.py:32-35`) | bounded by `retry_s`, from a committed `Retry.since` |
| 4 | an unexpected exception: `refused(program_error)` after 3 attempts (`std/src/entelia_std/tool.py:358`) | `bad_response` (`read`) or `uncertain` |
| 5 | no `usage`, no `model`, no `parts` in the result (`protocol.py:50-52`) | all three |
| 6 | no `describe`; no description in the manifest (`entelia.yaml`) | `describe`, with `effects` and `ops.infer.revision` |
| 7 | user content is `text` only; a part of another type is `bad_message` | `parts`, unsupported types refused by name |
| 8 | a tool result has no error flag | `error?: bool` |
| 9 | the anthropic driver asks for a fallback model and does not say which model answered (`claude.py:96-97`) | fallback only with `fallback: true`; `model` in the result always |
| 10 | a `temperature` option on an anthropic target fails every call with `backend_error` (`claude.py:70-71`) | `unsupported: temperature`, and `describe.options` so a Provider policy can refuse it at creation |
| 11 | `docs/spec/programs.md` §11 calls the Model "a read-only Tool" | a Tool of the executor's own class, `read` by default |
| 12 | limits and the retry wait would come from the Worker's configuration | `limits`, `retry_s` in state at creation (F1) |
| 13 | no way to wait less than the retry bound for one request | optional `wait_s` ≤ `retry_s`, in the call's identity (F4) |
| 14 | the request schema is checked in `invoke`, after the intent and the ledger reservation for a non-read class | checked by the handler (M2): nothing recorded |
| 15 | `Stop` and `withdraw` deferred for ever (`keyed.py:187-191`) | `withdraw` read and ignored (M9); `Stop` accepted through `manage` only (M8a, `stopping`), elsewhere read and ignored (M8) |
| 16 | no management end, never ends | `manage`; `stopping`, states `ENDING`, `ENDED`; `refused(ending)`, `not_permitted` through `manage` |
| 17 | retries are made inside the serving of the call (`targets.py:32-35`) | retry scheduling in its own state `RETRY`; `SERVE` attempts a call once (README §8a, 26 December) |

**Gaps found in the code.**
- **A `Stop` or `withdraw` that reaches a Model is never read** (`keyed.py:187-191`): the channel it came on can never be
  closed. (A session's `U` sends `Stop` to its children, `user.py:629-636`; a Model cannot be one today, having no
  `parent` field, but any creator that sends `Stop` blocks its own channel.)
- **The retry bound has no committed start.** The [new] bound "since the first attempt" needs the first attempt's time
  in committed state; a `Transient` ends the activation with nothing committed, so neither the code nor the earlier
  design kept one. `Retry.since` (§II.3) is the fix.
- `request_error` accepts a `user` message whose `text` is a string but ignores any other field; a `tool` message's
  `content` may be any value with no size check beyond the envelope (`protocol.py:30-39`).
- The request schema is checked after the intent for a non-read class (`__init__.py:110-112`), so an invalid request is
  reserved in the ledger before it is refused.
- An unreadable answer after status 200 is `refused` even for a non-read class (`claude.py:80-87`,
  `chat_completions.py:169-170`).
- 429 is retried forever, so a caller can wait without end while the backend refuses (`targets.py:32-35`).
- The anthropic driver may be answered by a fallback model, silently (`claude.py:96-97`).
- An executor created with `temperature` on an anthropic target can never answer `ok` (`claude.py:70-71`); nothing
  refuses it at creation.
- Streamed inferences of `openai-compatible` do not ask for usage (`chat_completions.py:141-142`).

## II.10 Tests

**Implementation tests:**
- one per row M1–M13: each schema refusal recorded by the handler with nothing sent and no ledger row (M2); `Stop`
  through a calling end or a duplicate of `manage`, and `withdraw`, read with no effect, after which a given-back
  channel closes (M8, M9); `Stop` through `manage` sets `stopping` and `SERVE` enters `ENDING` (M8a); `infer` through `manage` is
  `not_permitted` (M11); after `Stop` a repeat answered from the record and a settlement call served (M12), a new call
  `refused(ending)` and nothing left unread at the give-back (M13); an uncorrelated reply dropped with no reply (M7);
- `ENDING`: a job waiting for its `next` answered `ending` with no backend attempt; a call read in the same activation
  sends it back to `SERVE` first; every end given back only with nothing owed; `ENDED` terminates in the next
  activation; the Worker lost before and after each commit;
- `SERVE`: the class grows before the first serving and never after (a Worker whose driver promises `nonrepeatable`
  makes a `read` executor `nonrepeatable` for good); a passing failure is attempted once and recorded, never retried in
  `SERVE`; a call waiting for its `next` while a later call is served and answered;
- `RETRY`: entered only with a due `Retry`; the bound from a committed `since`, kept across a lost Worker; `wait_s`
  shorter than `retry_s`; the pause grows and is at most a minute; the Worker lost before and after each job's commit;
- backend faults (a fake driver for each row of §II.6): before sending, rejected with each kind, lost after sending,
  unreadable after 200 (`bad_response` at once for `read`, never retried), under `read` and `idempotent`;
- Worker lost after each commit, for `read` and for a non-read service: one answer per key; never two outside calls for
  a non-read class.

**Protocol conformance (from Part I alone):**
- each refusal of §5 from a crafted request; `wait_s` above `retry_s` is `bad_request`; the same key with another
  `wait_s` is `conflict`;
- two Workers with different configuration give the same `describe` and the same retry outcome for one executor;
- `Stop` through the management end ends the Model with every end given back; through any other end it changes
  nothing; a call after the give-back comes back `returned`;
- a summariser like §10 runs against the scripted driver, a fake `anthropic` and a fake `openai-compatible` server, with
  no caller change; no Registry, Provider or Agent; a Model restart is seen only as one of the three answers.

---

## Open questions

Settled 26 December and written in above: F1 (`limits`, `retry_s` in state), F2 (bounded retries; `model` and
`usage` in every answer; fallback only when the creator allows it), what class `read` covers. Settled 27 December and
written in above: C8 (budgets by Provider and backend policy, no per-end limits for now, no SDK budget system), F4
(optional `wait_s`). Settled 28 December and written in above: A1 (`Stop` only through the management end fixed at
creation; `refused(ending)` after it; `stopping`).

No open question is left in this file.
