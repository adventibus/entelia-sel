# Interaction (`std.ui`): the human resource

**Status: v0.1 design, 28 December (Phase 0).** Builds on [`README.md`](README.md) (§8a the standard, §8b timed
duties, §8c late answers) and [`timing.md`](timing.md) (`std.wait`). Part I unmarked text is what
the code at `d0172a4` does; **[v0.1]** marks a contract change of this round. Part II rows are marked **[now]** or
**[change n]** (Part II §9). Formal: SEL10 (`lean/Entelia/SEL/UserInteraction.lean`) and SEL7.3, read-only. The
lifecycle rules R1–R8 of [`../proposals/interaction-lifecycle.md`](../proposals/interaction-lifecycle.md) stand.
Nothing here changes Formal, the Engine or the SDK.

Paths in Part II: `ui/` is `packages/interaction/src/entelia_interaction/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

Part I is all an asker or a presenter needs.

## 1. Purpose

Interaction is **a general human resource**: any executor that holds an end can put a structured question to a person
and get one answer, or learn that none will come; or show a person a one-way notice. Questions are free text, single
or [v0.1] multiple choice, approvals of an exact call or plan, and consent requests. Nobody holds a Worker while a
person thinks; a question nobody answers ends by [v0.1] **expiry** (`expired`, never a denial), by withdrawal, or when
the service is stopped. No Agent is needed, and no user interface is assumed.

It has two counterparts, each with its own contract:
- the **asker**: any executor that holds an end to the service. It asks with a keyed call and may withdraw.
- the **presenter**: the one executor given at creation (`parent`; today the session's User executor `U`). It shows
  questions to people, by any interface (web, CLI, chat bridge, test driver), authenticates them, applies its own
  policy, and sends their responses back (§4.6).

**Responsibilities**, each exact:

| Responsibility | Operation | What it promises |
|---|---|---|
| **ask** | `ask` | the question is recorded and shown once, on an identity channel ι made for it |
| **notify** | `notify` | a one-way notice (progress, information) is shown once; no answer |
| **resolve** | a presenter's `respond` on ι | the first admitted response resolves the question once; the asker gets the answer, the presenter a notice |
| **withdraw** | `withdraw`; the asker's end given back; `Stop`; [v0.1] expiry | a question nobody waits for any more is taken back from the presenter, and the asker told how it ended |

**It does not:** authenticate people or decide by policy who may answer (the presenter's); check an approval against
the call it approves, or make that call (the asker's, §4.5); read free text as a decision (decisions are `choices`);
choose a user interface.

## 2. Endpoint

- **How an asker gets an end:** from its environment Registry (`ui`, description `kind: interaction`), or passed by a
  holder. By default an Interaction serves one conversation; a session's `U` makes one per conversation
  (`session.md` §4.4).
- **Lending ι:** for each shown question the service duplicates its parent channel; the presenter receives ι's far end
  with the prompt.
- **Giving back:** on withdrawal or expiry the service transfers its end of ι back through ι. When the presenter gives
  its end back, the service closes ι. The asker gives its end back by transferring it over itself; its pending
  questions are then withdrawn, and the service closes the channel once nothing on it is needed.
- [v0.1] The service may hold the parent end of a `std.wait` it spawned for an expiry ([`timing.md`](timing.md)); it
  is never passed.
- **No endpoint in any answer.**

## 3. Authority

| End | Who holds the far end | What it carries | A duplicate carries |
|---|---|---|---|
| **ask end** | an asker | `ask`, `notify`, `describe`; `withdraw` of calls made **through this end** | the same right to ask; nothing over calls made through other ends |
| **parent end** | the presenter, fixed at creation | the service makes ι across it and writes `show` on it; `Stop` is accepted only from it | — |
| **ι** (one per shown question) | the presenter | exactly one question: the prompt, the responses to it and their notices | — (made only by the service) |

- **A call is named by its end and key.** One asker cannot see, withdraw or answer another's question.
- **A response grants itself nothing.** Only a response read on ι, naming ι, from a user the question admits, resolves.

## 4. Operations

### 4.1 `ask`

| Field | Type | Meaning |
|---|---|---|
| `op` | `"ask"` | |
| `question` | `str` | the question in words, for a presenter that shows only text |
| `kind` | `"question" \| "approve" \| "plan" \| "authorize"`, default `"question"` | what is asked; set by the asking **code**, never by a model's words |
| `about` | per kind (below); absent for `question` | the fields of the kind, shown as they are |
| `choices` | `[str]`, 1–8 distinct, each 1–64 bytes | the answers allowed; default per kind; absent for `question`: a free answer |
| `select` [v0.1] | `"one" \| "many"`, default `"one"` | with `"many"`, the person may pick several of `choices`; only for `kind: question` with `choices` |
| `expiry_ms` [v0.1] | `int` 1 000 … `describe.expiry.max_ms`, or `null` | how long the question may stay unanswered once shown; absent: the service's `expiry_ms` setting (§8); `null`: it never expires |
| `responders` | `[str] \| null` | the users the asker accepts an answer from; `null`: anybody the presenter admits |
| `observers` | `[str] \| null` | who may see the question and its resolution; `null`: as `responders` |
| `conversation` | `str \| null` | the conversation the asker works for, shown to the user |

| `kind` | `about` | Default `choices` |
|---|---|---|
| `question` | absent | none (free answer) |
| `approve` | §4.5 | `["approve", "deny"]` |
| `plan` | `{plan: [step], expires?}`, 1–20 steps, §4.5 | `["approve", "deny"]` |
| `authorize` | `{service, url}`, `url` `http(s)://` | `["done", "deny"]` |

**Answer:** `ok {answer, by}`. `by` is the user who answered (a delegate is recorded as the delegate). `answer` is:
a free question: any JSON value the presenter sends (text, for a person typing); a question with `choices`:
`{choice: str, note?: str ≤ 1024 bytes}`; [v0.1] with `select: "many"`: `{choices: [str], note?}`, one or more distinct
entries of `choices`.

### 4.2 `withdraw` (a message, not a call)

`{p: "withdraw", key}` on the same end as the `ask`. It has no reply of its own; the `ask`'s reply is its outcome (§5).
It is a message and not a keyed call, because a keyed call would get a `done` result that resolves no question (SEL10
`ResultFromIdentity`). Giving the ask end back withdraws every pending question asked through it, with no reply.

### 4.3 `notify`

`{op: "notify", text: str, observers?: [str] | null, conversation?: str | null}` → `ok {}`, with
`show {text, observers, conversation}` written to the presenter on the parent end. No ι is made; the presenter shows it
to whom `observers` and its policy allow. It is how an executor reports progress to a person.

### 4.4 `describe`

`{op: "describe"}` → `ok {kinds: [str], max_question_bytes: int, choices: true, notify: true, select: ["one",
"many"] [v0.1], expiry: {default_ms: int | null, max_ms: int} [v0.1], ops: {<op>: {revision: str}}}` (README §6, §8b).

### 4.5 Approvals

An approval is the person's decision **bound to exactly what it approves**, never to a tool name alone.

**`about` of `kind: approve`:**

| Field | Type | Meaning |
|---|---|---|
| `tool` | `str` | the name shown to the person |
| `binding` | `str` | the asker's own name for the endpoint the call will go to (for the Agent: `"<role>#<id>"`) |
| `operation` | `str` | the operation that will be called |
| `revision` | `str` | the tool's revision when asked (README §6) |
| `input` | any | the **whole** request that will be sent, without only its credential reference; never cut. A request larger than one question cannot be approved by digest; the asker covers it by a plan step or does not send it |
| `input_digest` | `"sha256:" + 64 hex` | README §6's digest of the whole request actually sent (JCS), the credential reference left out |
| `scope` | `str \| object \| null` | README §6's `scope` (the end's authority, including its principal), as its service states it, or `null`. Never a lifetime |
| `expires` | `{uses: int ≥ 1, until?: str}` | how many calls it allows (default 1), and the asker's turn it lasts until. This is the approval's validity, not the question's expiry |

**What Interaction checks:** the shapes above; that `input_digest` is the digest of `input`.

**Seen whole before approved:** the prompt carries the whole `input`. A presenter may fold a long input for display, but
admits `approve` only from a person to whom it has shown all of it; otherwise the only choice it may send for that
person is `deny` (a trust boundary, §9).

**What the asker must check, before it sends the approved call:** 0. the answer is `ok` and `answer.choice ==
"approve"`; 1. the call goes to the same `binding`, `operation` and `revision`; 2. the digest of the canonical input to
be sent equals `input_digest`; 3. the endpoint's scope is still `scope`; 4. a use is left, and the turn named by `until`
is still current. If any differs, the approval does not cover the call: the asker asks again. `deny`, `refused` (an expiry included)
and `uncertain` mean **not approved**. An approval is never moved to another tool, binding, revision
or input. The decision is read from `answer.choice` only, never from words.

**Plan approvals** (`kind: plan`): each step names `{tool, reason, binding, operation, revision, scope, range}`, and the
plan has one `expires`. `range` names every field of the request that will be sent (except `op`, the credential
reference and a revision-check field such as MCP's `expect`), each `{is: v}`, `{one_of: [v, …]}` (≤ 16) or
`{under: path}`; a field it does not name must be absent. No open field by default: a field may be left open only as
`{any: <reason>}`, where the operation's specification allows it; the reason is shown with the field. Interaction
checks only that a reason is there. The asker checks steps 0, 1, 3 and 4, and instead of step 2 that the request lies
in the step's `range`.

### 4.6 The presenter's protocol (ι)

A presenter is any executor that holds the parent end. It must:
- read `prompt {question, kind, about?, responders, observers, conversation, choices?, select?, expires_at?}` on each new
  ι and keep ι while the prompt is pending ([v0.1] `select` and `expires_at`, milliseconds since the epoch, written only
  when set); read `show {text, observers, conversation}` on the parent end and show it;
- authenticate each person, apply its own policy, and show a prompt and its resolution only to people both its policy
  and the question's `observers` allow;
- for `kind: approve`, show the person the whole `input` and write `approve` only after it was shown whole; for `kind:
  plan`, show every step's `range`, each `{any: reason}` with its reason;
- write **one `respond {iota, request, answer, principal}` at a time per prompt**, naming ι and a `request` of its own;
  `iota` is ι's channel name (`{"alloc": [x, n, i]}` or `{"init": k}`), the form `resolved {iota}` echoes; an endpoint
  reference `{chan, sign}` of ι is refused `not_admitted {why: "bad_request"}`;
  write the next only after the notice for the previous one;
- treat `resolved` as the only resolution; never resolve a prompt itself;
- take a prompt as withdrawn only when it holds **both** ends of ι with nothing unread on either; [v0.1] if it read
  `expired {iota}` on ι first, the prompt expired (show it so, not as withdrawn);
- drop a settled prompt by closing ι (if it holds both ends) or giving its end back through ι;
- make one Interaction per conversation by default and send `Stop` on the parent end once the conversation has ended.

## 5. Results

**`ask` refusals** (nothing shown, except for `expired`):

| Reason | When |
|---|---|
| `bad_request` | a field of the wrong type, an unknown `kind`, `about` not the kind's fields, a bad `url`, bad `choices`, [v0.1] `select: "many"` without `choices` or with a kind other than `question`, an `expiry_ms` out of range; an approval whose `input_digest` does not match `input`; a plan `range` with an open field and no reason; or the service has no presenter |
| `too_long` | the request is larger than `prompt()` bytes (34 815 at the default commit size) |
| `withdrawn` | the asker withdrew it before it was shown (§7: an `ask` and its `withdraw` read in one activation count as before) |
| `ending` | the service was stopped before it was shown; it never will be |
| `expired` [v0.1] | it **was shown** and nobody answered within its `expiry_ms`; no decision was recorded and none will be (below) |
| shared | `unknown_op`, `too_large`, `conflict`, `released` |

`notify` refusals: `bad_request` (also with no presenter), `too_long`, `ending`. `describe`: shared only, `ending`.

**`uncertain`** (no `call_id`): the question **was shown** and will never be answered here: the asker withdrew it, the
asker's end came back, or the service was stopped while it was shown. The person may have read it and acted (for
example consented at a URL); there is nothing to settle (no `check_effect`, no resolver; README §5 does not apply).

[v0.1] **`refused(expired)`**: the question was shown and its own expiry ended it. The outcome is known: no decision
was taken here, and none will be. It promises nothing about what the person did outside after reading it (for
`authorize`, Auth is asked again). **An expiry is not a denial** (a person's `deny` is an `ok` with that choice).

**Asker:**

| Answer | What to do |
|---|---|
| `ok {answer, by}` | use it. For an approval: check §4.5 before sending, every time |
| `refused(bad_request \| too_long)` | the request is wrong; nothing was shown |
| `refused(withdrawn)` | nothing was shown; ask again under a new key if still wanted |
| `refused(ending)` | nothing was shown; this Interaction will show nothing more |
| `refused(expired)` [v0.1] | shown, nobody answered in time; **not approved**, never a denial. Ask again under a new key if still needed |
| `uncertain` | shown, never answered. An approval is **not approved**. For `authorize`, ask Auth again (harmless). For a question, ask again under a new key if still needed |
| no answer, the service gone | the same as `uncertain` for anything shown |
| an answer after the asker stopped waiting | still a real outcome (§8.1) |

**Presenter** (notices on ι):

| Notice | Meaning |
|---|---|
| `resolved {iota, request, answer, by}` | the question is resolved so; it is the result of response `request` (also for a response read after the resolution: the same answer) |
| `not_admitted {why: "not_responder"}` | this user is outside the question's `responders`; nothing changed |
| `not_admitted {why: "unknown_prompt"}` | the call is no longer recorded (its asker released it) |
| `not_admitted {why: "bad_answer"}` | not an answer the question allows (§4.1); the question stays pending |
| `not_admitted {why: "too_long"}` | the answer is larger than `prompt()` bytes; the question stays pending |
| `not_admitted {why: "bad_request"}` | `iota` is an endpoint reference of ι, not ι's channel name; nothing changed |
| `expired {iota}` [v0.1] | nobody answered in time; ι comes back next |
| ι given back | withdrawn (or, after `expired`, expired): no response gets a result |

## 6. Effects

- **Effect class:** Formal's non-repeatable class, with nothing invoked outside: a shown question is never shown twice,
  and nothing needs settling (SEL10). [`tool.md`](tool.md) requires no shared Tool class or ledger here.
- `notify` is shown once; a repeat gets the recorded `ok`.
- **Interaction makes no outside call.** What a person does after reading a question is outside its knowledge;
  `uncertain` says so. It makes no calls; [v0.1] it spawns `std.wait` for its expiries.

## 7. Concurrency

- **At most one resolution per question, and it never changes.** The first admitted response the service takes
  resolves it. A later response, by the same or another person, is told the same resolution.
- **Answer against withdrawal or expiry: whichever the service takes first wins.** The service never gives ι back while
  anything is unread on it, so a response already written is read first and resolves the question, even after its
  `expires_at`. A Wait's `woke` is a wake, never proof that nobody answered.
- [v0.1] **`ask` against `withdraw` before showing.** A question is shown only by a state function, after every handler
  of its activation has run. So an `ask` and its `withdraw` read in **the same activation**, in either order, are
  answered `refused(withdrawn)` and nothing is shown. A `withdraw` read in a later activation than the one that showed
  the question gets `uncertain`. No outcome depends on the order in which one activation reads its messages.
- [v0.1] **`withdraw` against `Stop` before showing:** a question both withdrawn and caught by `Stop` before it was shown
  is `refused(withdrawn)`. **After showing:** an asker's withdrawal, its end coming back and `Stop` give `uncertain`;
  `refused(expired)` only when the question's own expiry is the only reason it ended.
- **Repeat:** the same key and request after the resolution gets the same answer. While the question is pending, a
  repeat gets no reply of its own: the one reply comes with the resolution, withdrawal or expiry.
- **No order between questions.** Answers come in any order, matched by end and key.

## 8. Lifecycle

```
asked ──shown (recorded, prompt on ι)──▶ shown ──first admitted response──▶ answered      → ok {answer, by}
  │                                        │
  ├──withdraw before shown──▶ refused(withdrawn)   ├──withdraw / asker gone / Stop──▶ withdrawn → uncertain
  └──Stop before shown──▶ refused(ending)          └──expiry_ms passed, unanswered──▶ expired   → refused(expired) [v0.1]
```

- **A resolution is always delivered**, to the asker and on ι, even when the service is stopped, its Worker is lost,
  the asker releases the key, or the asker's end comes back.
- **No Worker is held while waiting.**
- **Creation:** with `parent` and [v0.1] the timed setting **`expiry_ms`** (README §8b: milliseconds or `null`;
  default 600 000, 10 minutes; a question's own `expiry_ms` overrides it; `null`: questions never expire unless they
  say so). An expiry is never acted on before `expires_at`; no latency bound is promised (`timing.md` Part I: how late is an
  operational metric).
- **Ending:** on `Stop` from the parent end, every pending question is withdrawn, every notice written, every end given
  back, and the service ends. Until then calls are still read: a call not yet shown when `Stop` is read, and every new
  call read after it, is answered `refused(ending)` and nothing is shown; a repeat of a recorded key still gets its
  recorded answer, and a pending question's resolution is still delivered if its response is read before the
  withdrawal. Only the ending of the executor, from the parent end (README §6); no `close`, no `dispose`. A `Stop` from
  any other end is read and has no effect.
- **One Interaction per conversation by default:** the presenter's side makes one per conversation and stops it when
  that conversation has ended. A shared or long-lived Interaction is a deliberate choice of whoever makes it.

### 8.1 Repeated and late answers [v0.1]

- **A person answers twice, or two people answer:** one at a time per ι; the first admitted resolves; every later one is
  told `resolved` with that same answer.
- **A person answers after the question was withdrawn or expired:** the presenter already holds ι back; its response
  reaches nobody, and the presenter shows the prompt as withdrawn or expired (its own policy). An answer written before
  the service gave ι back is read first and resolves the question.
- **The asker stopped waiting** (its own deadline; README §8c): an answer that comes later is still the real outcome.
  The asker digests it (records it, ends its call record) but does not use it as the result of work that has moved on;
  an approval that arrives late approves nothing for a later turn (§4.5 check 4).
- **A late `woke`** for a question already settled changes nothing.

## 9. Limits

- **Sizes:** a question and its fields ≤ `prompt()` bytes; an answer larger than `prompt()` bytes is not admitted; at
  most 32 calls waiting; past that a request is left unread until there is room.
- **Expiry:** `expiry_ms` up to `describe.expiry.max_ms` (default 30 days).
- **No lists,** so nothing is cut.
- **Lifetime and clean-up:** a resolved call leaves when its asker releases the key (or gives its end back) and its
  notices are written; its ι when the presenter drops the settled prompt; a `notify` leaves with its key; a question
  withdrawn after it was shown stays recorded for the service's life (Formal's record retention; SEL10), so
  a long-lived shared Interaction grows with them, bounded by its state bound; nothing pending or owed leaves by
  clean-up.
- **Trust boundary:** who a responder is, who may see a question, and whether a person was shown an approval's whole
  input, are the presenter's authentication, policy and display; Interaction checks only that the principal the
  presenter names is admitted by the question.

## 10. Example (no Agent)

A deploy executor that asks a person before each deploy:

```python
digest = "sha256:" + sha256(jcs(inp)).hexdigest()
about = {"tool": "deploy", "binding": "deployer#1", "operation": "deploy", "revision": "7",
         "input": inp, "input_digest": digest, "scope": None, "expires": {"uses": 1}}
self.call(ctx, s.ui, {"op": "ask", "kind": "approve", "question": f"Deploy {inp['app']}?", "about": about,
                      "expiry_ms": 3_600_000}, "approve", name)
...
def answered(self, ctx, key, call, out):           # a handler: state only
    if call.purpose == "approve":
        ans = out["ok"]["answer"] if "ok" in out else None   # refused(expired), uncertain: not approved
        job = s.waiting.pop(call.about)
        if isinstance(ans, dict) and ans.get("choice") == "approve" \
                and digest_of(job.input) == call.req["about"]["input_digest"]:
            s.ready.append(job)                      # sent by the next state function
        else:
            self.answer_later(ctx, job.caller, P.refused("not_approved"))
```

A test presenter of a dozen lines (read `prompt`, write `respond`) replaces the User executor; no Session, Registry,
Provider or Agent is needed.

---

# Part II: reference implementation (`ui/__init__.py`)

`UserInteraction` is a `Recorded` service (`std/record.py`, `std/keyed.py`), not a `ToolService`: it has no ledger
and no settlement. The shared code gives keyed bookkeeping (accepting calls, `release`, owed answers, closing returned
channels, own calls and their replies); every row and state below is Interaction's own.

## 1. What it provides

Part I: the asker contract (§4.1–4.5) and the presenter protocol (§4.6). **Required:** no backend, no executor; [change 3] it spawns
`std.wait` (`timing.md` Part I) for expiries. The presenter is a counterpart executor following
§4.6, not a service it calls.

## 2. Message inventory

| # | Message | Through | Keyed | Answer forms |
|---|---|---|---|---|
| R1 | `call ask`, `notify`, `describe` | ask end (any end not ι, not a Wait's) | yes | `ok`, `refused`, `uncertain` (shown questions) |
| R2 | `call` malformed; unknown `op`; too large; released key | ask end | yes | `refused(unknown_op \| too_large \| released)`, or counted |
| R3 | `call` repeating a key: after resolution, while pending, or with another request | ask end | yes | the recorded answer, none yet, or `refused(conflict)` |
| R4 | `call` that cannot be taken now (full, the same call waiting, an earlier key unread) | ask end | yes | later |
| R5 | `withdraw {key}` | ask end | no | none (the `ask`'s reply) |
| R6 | `release {below}` | ask end | no | none |
| R7 | `respond {iota, request, answer, principal}` | ι | no | a notice on ι (S3) |
| R8 | `respond` naming another channel, with no key, or on no ι held | any | no | none (counted) |
| R9 | `Stop` | parent end; any other end | no | none |
| R10 | `woke {id}` [change 3] | the parent end of a Wait it spawned | no (notice) | none |
| R11 | `reply` not to one of its calls; other protocol messages; bytes | any | no | none (counted) |
| R12 | a returned end (view change): ι given back by the presenter; an ask end given back | ι, ask end | — | — |
| S1 | `reply {key, req, out}` | the asker's end | — | — |
| S2 | ι made by `duplicate(parent)`, and `prompt {…}` on it | ι | — | — |
| S3 | `resolved`, `not_admitted`, [change 3] `expired {iota}` | ι | — | — |
| S4 | `show {text, observers, conversation}` | parent end | — | — |
| S5 | ι transferred back through itself | ι | — | — |
| S6 | [change 3] spawn of a `std.wait {until_ms, id}`; its end given back to cancel it | — | — | R10 |
| S7 | a returned channel closed; at the end, every end given back | — | — | — |

## 3. Handlers

Every row changes state only; replies, prompts, notices, spawns, transfers and closes are done by a state function.

| # | Message | Checks | State change | Code function | Mark |
|---|---|---|---|---|---|
| H1 | R1, not a repeat, not `stopping` | call shape; `op` ∈ OPS; size; key ≥ `low`; [change 1] an unread `withdraw {key}` on the same end → H1w | `work += job` | `Service.on_call` → `asked` | [now] |
| H1w | R1 with its `withdraw` unread on the same end (any control state) | as H1 | `answers += refused(withdrawn)`; nothing recorded; the `withdraw` is then consumed by H9 (at the latest in the next activation) | `asked` | [change 1] |
| H1a | R1, not a repeat, `stopping`, no unread `withdraw` for it | as H1 | `answers += refused(ending)`; nothing recorded or shown | `asked` | [now] |
| H2 | R2 | shared; released keys in `asked` | `strays += 1`, or `answers += refused(unknown_op \| too_large \| released)` | `Service.on_call`, `asked` | [now] |
| H3 | R3 after resolution, or another request under the key | an entry for `(via, key)` | `work += job` (answered from the record, or `conflict`) | `asked` | [now] |
| H4 | R3 while pending, same request | the entry is `INTENT` and its request equals | none: its one reply comes with the resolution, withdrawal or expiry | `asked` | [now] |
| H5 | R4 | shared (`full`, `out_of_turn`) | none; **defer** until room is made, the waiting copy is shown, or the earlier key is read | `Service.on_call` | [now] |
| H6 | R5 of a shown call | `(via, key)` names a `questions` entry | `withdrawn = true` (a resolved one is left) | `on_withdraw` | [now] |
| H7 | R5 of a call in `work` | `(via, key)` in `work` | removed; `answers += refused(withdrawn)` | `on_withdraw` | [now] |
| H8 | R5 before its `ask` is read | a `call` with that key unread on the same end | none; **defer** until that `ask` is read (H1w then answers it) | `on_withdraw` | [now] |
| H9 | R5 of an unknown key | none of the above | none | `on_withdraw` | [now] |
| H10 | R6 | shared | raise `low`; drop told `DONE` entries below it, except those with an unwritten notice; **defer** while a call below `below` waits | `Recorded.on_release` | [now] |
| H11 | R7 admitted | ι in `questions`; names ι; `request` a key; principal admitted (`P.may_respond`); entry `INTENT`; `answer` ≤ `prompt()` bytes and allowed (`fits`; [change 2] `{choices: [...]}` under `select: "many"`) | entry `DONE`, `out = ok {answer, by}`, `answers += out`; `notices += {ι, request, out.ok}` | `on_respond` | [now]; `select` [change 2] |
| H12 | R7 not admitted | `iota` an endpoint reference of ι (`bad_request`); entry gone; principal outside `responders`; bad answer; too large; or already resolved (told its answer) | `notices += {ι, request, why \| the resolution}`; the question stays as it was | `on_respond` | [now] |
| H12a | R7 while a notice for ι is owed | a `notices` entry names ι | none; **defer** until that notice is written | `on_respond` | [now] |
| H13 | R8 | — | `strays += 1` | `on_respond` | [now] |
| H14 | R9 from `parent`, not `stopping` | — | `stopping = true`; each job in `work` that is not a repeat removed, with `answers += refused(withdrawn)` if its `withdraw` is unread on its end [change 1], else `refused(ending)` | `on_stop` | [now]; precedence [change 1] |
| H15 | R9 from `parent`, `stopping` | — | none | `on_stop` | [now] |
| H16 | R9 from another end | — | `strays += 1` | `on_stop` | [now] |
| H17 | R10 | a `WaitRec` in `waits` with this end and `id` | that `WaitRec` removed; nothing marked expired (`WITHDRAW` compares `expires_at` with the clock, `timing.md` rule B4); no match (stale, or crossing a cancel): `strays += 1` | `on_woke` (new) | [change 3] |
| H18 | R11 | — | `strays += 1` | `Service.on_reply`, `Service.on_other` | [now] |

R12 (a returned end) is a view change, seen by the upkeep and by `SERVE`'s guard (§5).

## 4. Private state

`InteractionState` (`ui/__init__.py`) extends `RecordState` (`std/record.py`) and `ServiceState` (`std/keyed.py`).
**Format 4 → 5** [change 6]: `expiry_ms`, `waits`, `wait_seq`, `max_waits`, `last_spawn_ms`; `Question` gains `expires_at`; the control
value `NOTIFY` becomes `RESOLVE` and `WAKE` is added.

| Field | Type, initial | Fact | Changed by | Invariant | Mark |
|---|---|---|---|---|---|
| `parent` | `Endpoint \| null` | the end toward the presenter | creator | constant; null ⇒ every `ask`/`notify` is `bad_request` | [now] |
| `expiry_ms` | `int \| null`, 600000 | the default expiry of a shown question | creator | constant; > 0 when set | [change 3] |
| `step` | `SERVE \| RESOLVE \| WITHDRAW \| WAKE \| ENDING \| ENDED` | the control state | `ctx.enter` | `ENDING`, `ENDED` only with `stopping`; `ENDED` never left | [now]; values [change 4, 5] |
| `stopping` | `bool`, false | `Stop` was read from `parent` | H14 | false → true only | [now] |
| `questions` | `{ι: Question {via, key, withdrawn, expires_at}}` | which call each ι stands for; whether its asker withdrew it; [change 3] when it expires (`null`: never) | `SERVE` adds at `ask`; H6 marks; upkeep prunes | every `INTENT` entry has exactly one ι here, added in the commit that recorded it; ι names one call for ever; an entry stays while ι is held or its record entry exists | [now]; `expires_at` [change 3] |
| `notices` | `[Notice {iota, request, said}]` | notices owed on ι | H11, H12 add; `RESOLVE`, `WITHDRAW` write | at most one per ι (H12a); each written before ι is given back | [now] |
| `record` | `[Kept {job, st, out}]` | each shown call: `INTENT` (pending), `DONE`, `UNCERTAIN` (withdrawn after shown), or [change 3] `DONE` with `refused(expired)` | `SERVE` appends; H11 settles; `WITHDRAW` settles; H10 drops | `call_id` always null; `INTENT` and `UNCERTAIN` entries never dropped; a refused `ask` is not recorded | [now] |
| `work`, `answers` | `[Job]`, `[Answer]` | asked and not shown; replies owed | handlers; `SERVE`, upkeep | together ≤ 32 | [now] |
| `low`, `strays` | shared | released keys; counted strays | handlers | only grow | [now] |
| `waits`, `wait_seq`, `max_waits` | `[WaitRec]`, `[]`; `int`, 0; `int`, 2 | the tracked Waits it spawned (`timing.md` III.1); the last Wait `id`; their bound | `WAKE`, `ENDING`; H17 | `len(waits) ≤ max_waits` | [change 3] |
| `last_spawn_ms` | `int \| null`, null | when `WAKE` last spawned a Wait (rule B3: at most one new Wait per slice) | `WAKE` | set in the commit of a spawn | [change 3] |

**Rest:** nothing in `work`, `answers` or `notices`; nothing to withdraw or close; `waits` as `wait_plan` wants them. **Termination:** `ENDED`
with no end left.

## 5. State functions

The upkeep (`upkeep`, every state; README §8a): send owed replies (`send_answers`), commit what was read if large
(`keep_what_came`), drop released entries (`drop_released`), close returned channels (`close_returned`), prune
`questions` entries no longer needed. It starts nothing.

| State | One responsibility | Entry condition | Outside calls | Commits | Next | Recovery (Worker lost) | Code function | Mark |
|---|---|---|---|---|---|---|---|---|
| `SERVE` | serve each call in `work` once: **ask** (record, ι, prompt, `expires_at`), **notify** (`show`), `describe`, repeats | default | none (channel writes only) | one per call (C1): for `ask` the `INTENT` entry, ι, `questions[ι]` with `expires_at = now + expiry_ms`, and the prompt together; for `notify` the entry and `show`, then its `ok` | `RESOLVE`, `WITHDRAW`, `WAKE`, `ENDING` by its guard; else rests | before C1: the call is read again (or found in `work`) and shown once; after: shown and recorded, its Wait still to spawn (`WAKE`) | `serve` → `take`, `repeated`, `answer_known` | [now]; `expires_at` [change 3] |
| `RESOLVE` | write each owed notice on its ι (**resolve**: the presenter learns the outcome of its response) | `notices` non-empty | none | as many as the notices need (C2); the last with `ctx.enter(SERVE)` | `SERVE` | after a resolution's handler commit, before C2: notices and reply still owed and written next | `resolving` (renamed from `notify`) | [now]; name [change 4] |
| `WITHDRAW` | **withdraw** the questions nobody waits for: withdrawn by the asker, its end gone, `stopping`, or [change 3] expired; ι given back, the asker told | such an `INTENT` question, ι held, nothing unread on ι, no notice owed | none | one (C3): per question, [change 3] `expired {iota}` on ι if it expired, ι transferred over itself, the entry `UNCERTAIN` with reply `uncertain`, or [change 3] `DONE` with reply `refused(expired)`; `ctx.enter(SERVE)` | `SERVE` | before C3: nothing transferred, done again; after: ι with the presenter, the entry settled | `withdrawing`, `withdrawable` | [now]; expiry [change 3] |
| `WAKE` | keep the Waits for the questions' expiries: spawn one for the earliest uncovered `expires_at`, give back those no longer needed (`timing.md` rules B3, B5, B6) | `wait_plan(expiries, waits, max_waits, last_spawn_ms, now)` is not `(None, [])`, `expiries` = `expires_at` of each `INTENT` question not withdrawn | spawn of a `std.wait {until_ms, id}`; transfer of each given-back Wait's end over itself | one: the spawn, the transfers, `waits`, `wait_seq`, `last_spawn_ms`, `ctx.enter(SERVE)` | `SERVE` | before the commit: nothing spawned, done again; after: the Waits are as recorded | `waking` (new) | [change 3] |
| `ENDING` | give every end back | `stopping`; `quiet`: nothing in `work`, `answers`, `notices`, nothing to withdraw | none | one (C4): every live Wait given back (`timing.md` rule B7), every end given back (`parent`, ask ends, ι still held), `ctx.enter(ENDED)` | `ENDED`, or `SERVE` | before C4: `ENDING` again, or `SERVE` if something was read | `ending` | [now]; Waits [change 5] |
| `ENDED` | terminate | every end given back | none | `ctx.terminate()` in the first commit of an activation with no end in view | — | repeated | `ended` | [now] |

**`SERVE`'s guard** (after its calls, in this order): `notices` → `RESOLVE` (a resolution reaches the presenter before
any ι leaves); a withdrawable question (H6's mark, an asker gone, `stopping`, or `expires_at ≤ now`) → `WITHDRAW`; `wait_plan`
wants a change → `WAKE`; `stopping` and `quiet` → `ENDING`;
else rest with no hint. Once `stopping`, `SERVE` finds only repeats in `work` (H14, H1a, H1w answered every other call),
so nothing is shown after `Stop`.

**`WITHDRAW`.** It re-checks every question: an entry no longer `INTENT` (a response read in this activation resolved
it) is left alone; ι with anything unread waits (the response is read first). The reason is `withdrawn` if the asker
withdrew, its end is gone, or `stopping`; else `expired` (`expires_at ≤ now`, the Worker clock read once). If a notice
became owed, it enters `SERVE` first.

## 6. Ends

- **Obtained:** `parent` at creation; the parent end of each Wait (`WAKE`) [change 3]; ask ends from holders; ι by `ctx.duplicate(parent)`
  in `take`.
- **Passed:** the far end of each ι, with its prompt (S2). Nothing else; never `parent` or a Wait's end.
- **Given back:** ι through itself on withdrawal or expiry (`withdrawing`); channels given back to it are closed by the
  upkeep; at the end every end it holds (`give_back` in `ending`), live Waits' ends included (a cancel).
- **Narrowed:** none.

## 7. Lifecycle, timed behaviour, late answers

- **Lifecycle:** Part I §8; states after `Stop`: `SERVE` (repeats) → `RESOLVE` → `WITHDRAW` → `ENDING` (gives back the Waits) →
  `ENDED`.
- **Timed behaviour** [change 3] (Pattern B, `timing.md` III.2): one due time per shown question with an expiry,
  `expires_at`, fixed in the show's commit (so it never moves). `WAKE` keeps at most `max_waits` Waits, for the
  earliest; when it wakes, `WITHDRAW` expires every question past its time and `WAKE` covers the next. A question
  settled first leaves the expiries; a Wait no question needs is given back. No state rests with a retry hint.
- **Late answers:** Part I §8.1; a stale `woke` is counted by `on_woke` and changes nothing.
- **Traces.** *Normal:* Agent `ask {kind: approve, …}` key 7 → C1: `INTENT`, ι₁, `prompt`, `expires_at = t + 600 s`;
  `WAKE`: spawns a Wait `{until_ms: t + 600 s, id: 1}`. Alice answers; H11: `DONE`, reply and notice owed; `RESOLVE`:
  `resolved`; the reply goes by the upkeep; `WAKE`: the Wait given back. *Expired:* nobody answers; `woke {id: 1}`
  (H17 drops the Wait); `WITHDRAW`: `expired {iota: ι₁}`, ι₁ back, key 7 answered `refused(expired)`. *Race:* Alice's
  `respond` and `woke` read in one activation: H11 resolves; `WITHDRAW` finds the entry `DONE` and leaves it; the
  answer wins. *Ask and withdraw together* [change 1]: `ask` key 9 and `withdraw {key: 9}` arrive before the service
  runs; in either reading order the `ask` is answered `refused(withdrawn)` (H1w, or H8 then H1w) and no ι is made.
  *Stopped:* `U` sends `Stop`; H14: key 8 in `work` → `refused(ending)`; `RESOLVE`, `WITHDRAW` (pending questions
  `uncertain`), `ENDING` (gives back the Waits), `ENDED`.

## 8. Replaceability

An independent Interaction must honour Part I only: one resolution per question, never changed; a shown question shown
once; `refused` only when nothing was shown, except `refused(expired)`; `uncertain` once shown and unanswered, or `refused(expired)` when its own
expiry ended it; expiry not before `expires_at`, never a denial, and never winning over a response already written; the
same-activation rules of §7; repeats; `Stop` with `refused(ending)` for what was not shown; the presenter protocol of
§4.6. It may store questions in another layout, wait in any way (README §8b), and be built with
other states.

**Conformance tests (from Part I alone):** an asker written only from Part I asks (free, single, multiple choice),
withdraws, repeats, and checks approvals (refusing a call whose binding, revision, digest or scope changed, or, under a
plan, whose request is outside `range`); an expired question is `refused(expired)` and an asker treats it
as not approved; a presenter written only from §4.6 replaces `U` and shows `expired`; a presenter that writes
`approve` without showing the whole input fails; `notify` is shown once; a second Interaction written from Part I
passes the same tests; no Registry, Provider or Agent is needed.

**Implementation tests** are in `tests/test_interaction_executor.py` (one or more per row of §3 and §5) and
`tests/test_interaction_lifecycle.py` (I-01…I-14, the deployment), plus the regression tests of §9.

## 9. Changes from d0172a4

1. **An `ask` and its `withdraw` in one activation have one outcome.** Today the result depends on the order the SDK
   offers the two messages (rotated by the right id): the `ask` first → H7 → `refused(withdrawn)`; the `withdraw` first →
   H8 defers it, the question is shown, and the later `withdraw` gets `uncertain`. The test change of `b0cbbfa`
   (`test_an_ended_askers_channel_takes_its_told_results_and_no_other`, `_run_ended`) only made the scenario settle the
   `ask` first. Code: `asked` answers `refused(withdrawn)` when a `withdraw {key}` for the call is unread on the same end
   (H1w), before H1a; `on_stop` (H14) uses the same test for each removed job. The `b0cbbfa` settle stays (it tests the
   shown case). Regression tests: `test_an_ask_and_its_withdraw_in_one_activation_show_nothing_in_either_order` (both
   offer orders forced; no ι, no prompt, one `refused(withdrawn)`, the `withdraw` consumed);
   `test_withdrawn_beats_ending_before_a_question_is_shown` (`ask`, `Stop`, `withdraw` in one activation, all orders).
2. **Multiple choice.** `ask.select`; `is_ask` checks it (only `kind: question` with `choices`); `fits` takes `{choices:
   [...]}` under `"many"`; `P.Prompt` gains `select` (written only when set); `described` adds `select`. Regression
   test: `test_a_multiple_choice_question_takes_only_distinct_entries_of_its_choices`.
3. **Expiry through Waits (Pattern B).** Fields `expiry_ms`, `waits`, `wait_seq`, `max_waits`, `last_spawn_ms`, `Question.expires_at`;
   `ask.expiry_ms` in `is_ask`; `take` sets `expires_at`; new `@state` `waking` (`WAKE`, with `timing.wait_plan`); new
   handler `on_woke` (H17); `withdrawable` includes questions past `expires_at`; `withdrawing` writes `expired {iota}`
   (new `P.Expired`) and answers `refused(expired)` (entry `DONE`); `P.Prompt` gains `expires_at`; `described` adds
   `expiry`. Regression tests: `test_an_unanswered_question_expires_at_its_time_woken_by_a_wait` (no other traffic;
   `refused(expired)`, `expired` then ι on the presenter's side), `test_a_response_written_before_the_expiry_is_read_wins`,
   `test_a_resolved_question_gives_its_wait_back`, `test_an_earlier_expiry_gets_a_second_wait_and_never_more_than_two`,
   `test_a_stale_woke_changes_nothing`, `test_expiry_off`.
4. **`NOTIFY` renamed `RESOLVE`.** The state that writes resolutions was named like the `notify` operation, which
   `SERVE` serves. Code: the constant `NOTIFY` → `RESOLVE`, `notify` → `resolving`. Regression test:
   `test_a_response_is_answered_in_serve_and_its_notice_written_on_iota_by_notify` renamed `…_by_resolve`.
5. **`ENDING` gives back the live Waits.** `ending` gives back every `waits` end in C4. Regression test:
   `test_stop_withdraws_every_question_and_gives_back_every_wait`.
6. **Format 5.** `InteractionState.format = 5`; `tests/state_versions.json` and the conformance layout updated
   (`test_state_formats.py`). No reader of format 4 is kept (unreleased).
7. **New revisions (README §6).** A revision changes exactly when what an operation takes or does changes. `ask` takes
   `select` and `expiry_ms` and may answer `refused(expired)`; `describe` says `select` and `expiry`: their revisions
   are `"2"`; `notify`'s stays `"1"`. Code: `REVISIONS` in place of the one `REVISION`. Regression test:
   `test_describe_says_the_services_constants`.
8. **Each record entry keeps its call's target and request digest** ([`tool.md`](tool.md) §II.12 change 7).
   `Kept.target`, `Kept.req_digest` in `InteractionState`'s `record`. Interaction records no call in the effect
   ledger, so it never sets them; its record entries are the library's `Kept`, and so its state changes. Format 5 → 6
   (`entelia.yaml`, the descriptor's `format`, `formats.md`, `state_versions.json`, the conformance layout). Tests:
   tool.md change 7's.
