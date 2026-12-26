# Interaction (`std.ui`): the Human executor

**Status: first design, for review.** Builds on the shared contract in [`README.md`](README.md). **[now]** is the
code at `entelia-sel` `2534320` (its file:line references are in Part II §9); **[new]** is proposed. Formal: SEL10
(`lean/Entelia/SEL/UserInteraction.lean`) and SEL7.3, read-only. The lifecycle rules R1–R8 of
[`../proposals/interaction-lifecycle.md`](../proposals/interaction-lifecycle.md) (approved 2026-12-16) stand;
this file restates them as a contract and adds the [new] items. Nothing here changes Formal or the Engine. Revised
with the owner's decisions of 26 and 27 December (`open-questions.md`, top).

Paths in references (Part II): `ui/` is `packages/interaction/src/entelia_interaction/`, `std/` is `std/src/entelia_std/`.

---

# Part I: public contract

Part I is all a caller or a presenter needs.

## 1. Purpose

Interaction puts **one question to a person** and gives the asker **one answer**, or tells it that no answer will
come. Questions are plain questions, **approvals**, plan approvals, and consent requests. [new] It also shows one-way
notices that need no answer (`notify`). Nobody holds a Worker while a person thinks, for a minute or a month.

It has two counterparts, each with its own contract:
- the **asker**: any executor that holds an end to the service. It asks with a keyed call and may withdraw.
- the **presenter**: the one executor given at creation (`parent`; today the session's User executor `U`). It shows
  questions to people, authenticates them, applies its own policy, and sends their responses back (§4.6).

**It does:** record each question with an **identity channel ι** made for it, and show it on ι; admit a response only
through ι, naming ι, from a user the question admits, and resolve the call once; tell the asker the resolution, and
tell the presenter the outcome of each response it sent (**notices**); withdraw a question when its asker stops
waiting or the service is stopped.

**It does not:** authenticate people or decide by policy who may answer (the presenter's `allowed`); check an approval
against the call it approves, or make that call (the asker's, §4.5); read free text as a decision ([new] approvals have
typed choices); time a question out (there is no timer; an asker that stops waiting withdraws); choose a user
interface (a different presenter, a chat bridge or a test driver, meets the same contract).

## 2. Endpoint

- **How an asker gets an end:** from its environment Registry (`ui`, description `kind: interaction`), or passed by a
  holder. A session's Interaction is made by the Session Provider with `parent = U` [now:
  one for the whole session]. [new] **By default an
  Interaction serves one conversation** (decision E2 of 27 December; §8); a session's `U` makes one per conversation
  (`session.md` §4.4).
- **Lending ι:** for each shown question the service duplicates its parent channel; the presenter receives ι's far end
  together with the prompt.
- **Giving back:** on withdrawal the service transfers its end of ι back through ι. When the presenter gives its end
  back, the service closes ι. The asker gives its end back by transferring it over itself; its pending questions are
  then withdrawn, and the service closes the channel once nothing on it is needed.
- **No endpoint in any answer.**

## 3. Authority

| End | Who holds the far end | What it carries | A duplicate carries |
|---|---|---|---|
| **ask end** | an asker | `ask`, `notify` [new], `describe` [new]; `withdraw` of calls made **through this end** | the same right to ask; nothing over calls made through other ends |
| **parent end** | the presenter, fixed at creation | the service makes ι across it; `stop` is accepted only from it | — (the presenter does not duplicate it) |
| **ι** (one per shown question) | the presenter | exactly one question: the prompt, the responses to it and their notices | — (made only by the service) |

- **A call is named by its end and key.** One asker cannot see, withdraw or answer another's question.
- **A response grants itself nothing.** Only a response read on ι, naming ι, from a user the recorded question
  admits, resolves it.

## 4. Operations

### 4.1 `ask`

**Request** [now]:

| Field | Type | Meaning |
|---|---|---|
| `op` | `"ask"` | |
| `question` | `str` | the question in words, for a presenter that shows only text |
| `kind` | `"question" \| "approve" \| "plan" \| "authorize"`, default `"question"` | what is asked; set by the asking **code**, never by a model's words |
| `about` | per kind (below); absent for `question` | the fields of the kind, shown as they are |
| `responders` | `[str] \| null` | the users the asker accepts an answer from; `null`: anybody the presenter admits |
| `observers` | `[str] \| null` | who may see the question and its resolution; `null`: as `responders` |
| `conversation` | `str \| null` | the conversation the asker works for, shown to the user |
| `choices` [new] | `[str]`, 1–8 distinct, each ≤ 64 bytes | the answers allowed; default per kind. Absent for `question`: any answer |

`about` by kind [now; approve extended [new], §4.5]:

| `kind` | `about` | Default `choices` [new] |
|---|---|---|
| `question` | absent | none (free answer) |
| `approve` | [now] `{tool, input, cut?}`; [new] §4.5, without `cut` | `["approve", "deny"]` |
| `plan` | `{plan: [{tool, reason}]}`, 1–20 steps; [new] each step also `{binding, operation, revision, range, scope}` | `["approve", "deny"]` |
| `authorize` | `{service, url}`, `url` `http(s)://` | `["done", "deny"]` |

**Answer:** `ok {answer, by}`. `by` is the user who answered (a delegate is recorded as the delegate). `answer` is any
value for a free question; [new] `{choice: str, note?: str ≤ 1024 bytes}` for a question with `choices`.

### 4.2 `withdraw` (a message, not a call)

`{p: "withdraw", key}` on the same end as the `ask`. It has no reply of its own; the `ask`'s reply is its outcome (§5).
It is a message and not a keyed call, because a keyed call would get a `done` result that resolves no question (SEL10
`ResultFromIdentity`). Giving the ask end back withdraws every pending question asked through it, with no reply
(nobody could read one).

### 4.3 `notify` [new]

`{op: "notify", text: str, observers?: [str] | null, conversation?: str | null}` → `ok {}`, together with
`show {text, observers, conversation}` written to the presenter on the parent end. No ι is made; the presenter shows
it to whom `observers` and its policy allow, and keeps it as long as it likes.

### 4.4 `describe` [new]

`{op: "describe"}` → `ok {kinds: [str], max_question_bytes: int, choices: true, notify: true, ops: {<op>: {revision:
str}}}` (README §6): the service's own constants, for an asker that got its end without a Registry description.

### 4.5 Approvals [new]

An approval is the person's decision **bound to exactly what it approves**, never to a tool name alone.

**`about` of `kind: approve`:**

| Field | Type | Meaning |
|---|---|---|
| `tool` | `str` | the name shown to the person |
| `binding` | `str` | the asker's own name for the endpoint the call will go to (for the Agent: service and binding number, e.g. `"mcp.github#3"`) |
| `operation` | `str` | the operation that will be called |
| `revision` | `str` | the tool's revision when asked (README §6) |
| `input` | any | the **whole** request that will be sent, without only its credential reference; never cut (B2 of 27 December). A request larger than one question cannot be approved by digest; the asker covers it by a plan step or does not send it |
| `input_digest` | `"sha256:" + 64 hex` | README §6's digest of the **whole request actually sent** (JCS by `entelia_std.jcs`), the credential reference left out |
| `scope` | `str \| object \| null` | README §6's `scope` (the end's authority, including its principal), as its service states it, or `null` if it states none. Never a lifetime |
| `expires` | `{uses: int ≥ 1, until?: str}` | how many calls it allows (default 1), and the asker's turn it lasts until (B2). No time expiry: transitions read no clock |

**What Interaction checks:** the shapes above; that `cut` is absent; that `input_digest` is the digest of `input`.

**Seen whole before approved** (B2): the prompt carries the whole `input`. A presenter may fold a long input for
display, but it admits `approve` only from a person to whom it has shown all of it; otherwise the only choice it may
send for that person is `deny`. This is the presenter's promise, a trust boundary (§9).

**What the asker must check, before it sends the approved call** (in its own state and transitions):
0. the answer is `ok` and `answer.choice == "approve"`;
1. the call goes to the same `binding`, `operation` and `revision`;
2. the digest of the canonical input to be sent equals `input_digest`;
3. the endpoint's scope is still `scope` (not swapped or widened);
4. a use is left, and the turn named by `until` is still current.

If any differs, the approval does not cover the call: the asker asks again. `deny`, `refused` and `uncertain` mean
**not approved**. An approval is never moved to another tool, binding, revision or input.

**Plan approvals** (`kind: plan`, B1): each step names `{tool, reason, binding, operation, revision, scope, range}`,
and the plan has one `expires`. `range` names every field of the request that will be sent (except `op`, the
credential reference and a revision-check field such as MCP's `expect`), each `{is: v}`, `{one_of: [v, …]}` (≤ 16) or
`{under: path}` (`agent.md` I.6.2); a field it does not name must be absent. **No open field by default** (B1 of 27
December): a bare `"any"` is `bad_request`; a field may be left open only as `{any: <reason>}`, where the operation's
specification allows it for that named field; the reason is shown with the field. Interaction checks only that a
reason is there; that the specification allows it is the asker's check, and repeat safety is never such a reason. The
asker checks steps 0, 1, 3 and 4, and instead of step 2 that the request to be sent lies in the step's `range`.

### 4.6 The presenter's protocol (ι)

A presenter is any executor that holds the parent end. It must:
- read `prompt {question, kind, about?, responders, observers, conversation, choices?}` on each new ι and keep ι
  while the prompt is pending; [new] read `show {text, observers, conversation}` on the parent end and show it;
- authenticate each person, apply its own policy (`allowed`), and show a prompt and its resolution only to people both
  its policy and the question's `observers` allow;
- [new] for `kind: approve`, show the person the whole `input` and write `approve` only after it was shown whole; for
  `kind: plan`, show every step's `range`, each `{any: reason}` with its reason;
- [new] make one Interaction per conversation by default and stop it once the conversation has ended (§8);
- write **one `respond {iota, request, answer, principal}` at a time per prompt**, naming ι and a `request` of its own;
  write the next only after a `not_admitted` for the previous one (one written earlier is read only after the notice
  for the previous one has been written);
- treat `resolved` as the only resolution; never resolve a prompt itself;
- take a prompt as withdrawn only when it holds **both** ends of ι with nothing unread on either;
- drop a settled prompt by closing ι (if it holds both ends) or giving its end back through ι;
- send `stop` on the parent end to end the service.

Today `U` does all of this [now].

## 5. Results

**`ask` refusals** (nothing shown):

| Reason | When |
|---|---|
| `bad_request` | a field of the wrong type, an unknown `kind`, `about` not the kind's fields, a bad `url`, [new] bad `choices`, an approval whose `input_digest` does not match `input`, an approval with `cut`, a plan `range` with a bare `"any"` or an `{any}` without a reason; or the service has no presenter |
| `too_long` | the request is larger than `prompt()` bytes (34 815 at the default commit size) |
| `withdrawn` | the asker withdrew it before it was shown |
| `ending` [new] | the service was stopped (§8) before it was shown; it never will be (decision A3 of 28 December) |
| shared | `unknown_op`, `too_large`, `conflict`, `released` |

`notify` refusals: `bad_request` (also with no presenter), `too_long`, [new] `ending`. `describe`: shared only, [new]
`ending`.

**`uncertain`** (no `call_id`): the question **was shown** and will never be answered here: the asker withdrew it, the
asker's end came back, or the service was stopped while it was shown (§8). The person may have read it and acted (for example consented at a
URL). There is nothing to settle: no `check_effect`, no resolver; README §5 does not apply.

**What a `withdraw` leads to:** `refused(withdrawn)` if the question was not shown yet; `uncertain` if it was shown and
unanswered; the answer if the answer came first. A `withdraw` for a key the service does not know changes nothing; one
read before its `ask` waits for it.

**Asker:**

| Answer | What to do |
|---|---|
| `ok {answer, by}` | use it. For an approval: check §4.5 before sending, every time |
| `refused(bad_request \| too_long)` | the request is wrong; nothing was shown |
| `refused(withdrawn)` | nothing was shown; ask again under a new key if still wanted |
| `refused(ending)` [new] | nothing was shown; this Interaction will show nothing more. Ask through another one if still wanted |
| `uncertain` | shown, never answered. Treat an approval as **not approved**. For `authorize`, ask Auth again (harmless). For a question, ask again under a new key if still needed |
| no answer, the service gone | the same as `uncertain` for anything shown |

**Presenter** (notices on ι):

| Notice | Meaning |
|---|---|
| `resolved {iota, request, answer, by}` | the question is resolved so; it is the result of response `request` |
| `not_admitted {why: "not_responder"}` | this user is outside the question's `responders`; nothing changed, another may answer |
| `not_admitted {why: "unknown_prompt"}` | the call is no longer recorded (its asker released it) |
| `not_admitted {why: "bad_answer"}` [new] | not one of `choices`, or not `{choice, note?}`; the question stays pending |
| `not_admitted {why: "too_long"}` [new] | the answer is larger than `prompt()` bytes; the question stays pending |
| ι given back to you | withdrawn: no response gets a result |

## 6. Effects

- **Effect class:** Formal's non-repeatable class, with nothing invoked outside: a shown question is never shown twice,
  and nothing outside needs settling (SEL10). [`tool.md`](tool.md) §1 requires no shared Tool class or ledger.
- `notify` is shown once; a repeat gets the recorded `ok`.
- **Interaction makes no outside call.** What a person does after reading a question (consenting at a URL) is outside
  its knowledge; `uncertain` says so.

## 7. Concurrency

- **At most one resolution per question, and it never changes.** The first admitted response the service takes
  resolves it.
- **Answer against withdrawal: whichever the service takes first wins.** The service never gives ι back while
  anything is unread on it, so a response already written is read first and resolves the question. The loser of an
  answered question is told the answer.
- **Repeat:** the same key and request after the resolution gets the same answer. [new] While the question is still
  pending, a repeat gets no reply of its own: the one reply comes with the resolution or the withdrawal
  ([`tool.md`](tool.md) §7, "a repeat waits for the outcome"). [now] it is answered `uncertain` at once
  and the real answer follows later under the same key.
- **No order between questions.** Answers come in any order, matched by end and key.

## 8. Lifecycle

**One call:**

```
asked ──shown (recorded, prompt on ι)────────▶ shown ──first admitted response──▶ answered   → ok {answer, by}
  │                                                │
  ├──withdraw before shown──▶ refused(withdrawn)   └──withdraw / asker gone / stop──▶ withdrawn → uncertain
  └──stop before shown──▶ refused(ending) [new]
```

"Asked" is read and not yet shown; "shown" is recorded and written on ι.

- **A resolution is always delivered**, to the asker and on ι, even when the service is stopped, its Worker is lost,
  the asker releases the key, or the asker's end comes back.
- **No Worker is held while waiting.**
- **Ending:** on `stop` from the parent end, every pending question is withdrawn, every notice written, every end
  given back, and the service ends. Until then calls are still read, so none is left unread [new] (decision A3 of 28
  December): a call not yet shown when `stop` is read, and every new call read after it (`ask`, `notify`,
  `describe`), is answered `refused(ending)` and nothing is shown; a repeat of a recorded key still gets its recorded
  answer, and a pending question's resolution is still delivered if its response is read before the withdrawal.
  Ending words (README §6): only the ending of the executor, from the parent end
  (README's `Stop`, named `stop` [now]); no `stop` of current work, no `close`, no
  `dispose`. A `stop` from any other end is ignored [new].
- **One Interaction per conversation by default** (E2 of 27 December): the presenter's side makes one per
  conversation and stops it when that conversation has ended, so its withdrawn questions end with it. An Interaction
  shared by several conversations or kept for a long life is a deliberate choice of whoever makes it.

## 9. Limits

- **Sizes:** a question and its fields ≤ `prompt()` bytes; [new] an answer larger than `prompt()` bytes is not
  admitted (`too_long`); at most 32 calls waiting; past that a request is left unread until there is room.
- **No lists,** so nothing is cut.
- **Lifetime and clean-up:** a resolved call leaves when its asker releases the key (or gives its end back) and its
  notices are written; its ι when the presenter drops the settled prompt [now]; a `notify` leaves with its key; a
  question **withdrawn after it was shown** stays recorded for the service's life (Formal's record retention never
  removes a pending intent; SEL10, "A question nobody answers"), so a long-lived shared Interaction grows with them,
  bounded only by its state bound, past which new questions are not taken; nothing pending or owed leaves by clean-up.
- **Trust boundary:** who a responder is, who may see a question, and whether a person was shown an approval's whole
  input before approving, are the presenter's authentication, policy and display; Interaction checks only that the
  principal the presenter names is admitted by the question.

## 10. Examples (no Agent)

A deploy executor that asks a person before each deploy, through an Interaction end it was given:

```python
digest = "sha256:" + sha256(jcs(inp)).hexdigest()
about = {"tool": "deploy", "binding": "deployer#1", "operation": "deploy", "revision": "7",
         "input": inp, "input_digest": digest, "scope": None, "expires": {"uses": 1}}
self.call(ctx, s.ui, {"op": "ask", "kind": "approve", "question": f"Deploy {inp['app']}?", "about": about},
          "approve", name)
...
def answered(self, ctx, key, call, out):           # a handler: state only
    if call.purpose == "approve":
        yes = "ok" in out and out["ok"]["answer"].get("choice") == "approve"
        job = s.waiting.pop(call.about)
        if yes and digest_of(job.input) == call.req["about"]["input_digest"]:
            s.ready.append(job)                      # sent by the next state function
        else:
            self.answer_later(ctx, job.caller, P.refused("not_approved"))
```

A test presenter of a dozen lines (read `prompt`, write `respond`) replaces the User executor; no Session, Registry,
Provider or Agent is needed.

---

# Part II: reference implementation

SEL's Interaction is a `Recorded` service (`std/record.py`, `std/keyed.py`) with five control states (§5). The shared
code gives keyed bookkeeping (accepting calls, `release`, sending owed answers, closing returned channels); every row
and step below is nonetheless Interaction's own.

## 1. Contracts

**Provided:** Part I: the asker contract (§4.1–4.5) and the presenter protocol (§4.6).

**Required:** none. Interaction calls no executor and no backend; the presenter is a counterpart executor following
§4.6, not a service it calls.

## 2. Message inventory

**Received:**

| # | Message | End |
|---|---|---|
| R1 | `call {key, req}`: `ask`, `notify`, `describe` | ask (any end not ι) |
| R2 | `call` malformed; unknown `op`; too large; released key | ask |
| R3 | `call` repeating a key: after resolution, while pending (same request), or with another request | ask |
| R4 | `call` that cannot be taken now (full, the same call waiting, an earlier key unread) | ask |
| R5 | `withdraw {key}`: of a pending shown call, of a call not yet shown, of a resolved call, of an unknown key, before its `ask` is read | ask |
| R6 | `release {below}`, well formed or not | ask |
| R7 | `respond {iota, request, answer, principal}` on ι: admitted; `principal` outside `responders`; after the entry was released; `answer` not a choice [new]; `answer` too large [new]; on a resolved or withdrawn entry | ι |
| R8 | `respond` naming another channel, with a `request` that is no key, or on no ι the service holds | any |
| R9 | `stop` | parent; any other end |
| R10 | `reply` (the service asks nothing: always uncorrelated) | any |
| R11 | other protocol messages (`env`, `member`, `prompt`, `resolved`, `show`, …) | any |
| R12 | bytes that are no protocol message | any |
| R13 | a returned end (view change): ι given back by the presenter; an ask end given back by its asker | ι, ask |

**Sent:**

| # | Message | Through |
|---|---|---|
| S1 | `reply {key, req, out}` | the asker's end |
| S2 | ι made by `duplicate(parent)`, and `prompt {…}` on it | ι |
| S3 | `resolved {iota, request, answer, by}`, `not_admitted {iota, request, why}` | ι |
| S4 | `show {text, observers, conversation}` [new] | parent |
| S5 | ι transferred back through itself (withdrawal) | ι |
| S6 | a returned channel closed; at the end, every end given back | — |

## 3. State schema

`InteractionState` [now: `ui/__init__.py:35-41`] extends `RecordState` (`std/record.py:37-41`) and `ServiceState`
(`std/keyed.py:53-60`).

| Field | Type, initial | Fact it represents | Changed by | Created / removed | Invariant | Max size |
|---|---|---|---|---|---|---|
| `format` | int, 3 | the encoding | — | creation | constant | — |
| `parent` | Endpoint \| null, creator's | the end toward the presenter | — | creation | never changed; null ⇒ every `ask`/`notify` is `bad_request` [now, `:153`] | — |
| `step` | `SERVE \| NOTIFY \| WITHDRAW \| ENDING \| ENDED`, `SERVE` | the control state (§5) | `ctx.enter` in SF | — | `ENDING`, `ENDED` only with `stopping`; `ENDED` never left | — |
| `stopping` [new] | bool, false | `stop` was read from `parent` | H14 | — | only false → true | — |
| `questions` | dict[Endpoint, `Question {via, key, withdrawn}`], {} | which call each ι stands for, and whether its asker withdrew it | SF `SERVE` (add at `ask`), K (prune), H `withdraw` (`withdrawn = true`) | `ask` shown / ι gone and its entry gone | every `INTENT` entry has exactly one ι here, added in the commit that recorded it; ι names one call over the whole history (a channel name is never reused) | one per recorded call |
| `notices` | list[`Notice {iota, request, said}`], [] | notices owed on ι; `said` is `{answer, by}` or `{why}` | H11, H12 (append), SF (written, removed) | response read / written | each written once, in order, before its ι is given back; **at most one per ι** (H12a defers a further `respond` on that ι) | one per held ι, so bounded by the shown questions; each ≤ `prompt()` bytes |
| `record` | list[`Kept {job, st, out}`], [] | each shown call: `INTENT` (pending), `DONE` (`ok {answer, by}`, or `ok {}` for `notify`/`describe`), `UNCERTAIN` (withdrawn after shown) | SF (append at `ask`; settle at withdrawal), H `respond` (`INTENT → DONE`), H `release` (drop) | shown / `DONE`, released and told | `call_id` always null; an `INTENT` or `UNCERTAIN` entry is never dropped; a refused `ask` is not recorded | state bound |
| `work` | list[`Job`], [] | asked, not yet shown | H `call` (append), H `withdraw` (remove), SF (remove) | read / shown, refused or withdrawn | with `answers` ≤ 32 | 32 |
| `answers` | list[`Answer`], [] | replies owed, decided in handlers (resolutions, `refused(withdrawn)`, shared refusals) | H (append), SF (send) | decided / sent | — | 32 |
| `low` | dict[Endpoint, int], {} | released keys per asker | H `release` | first release / channel closed | only grows per end | — |
| `calls`, `links`, `next_key` | {}, {}, 0 | the service's own calls | never | — | always empty | — |
| `strays` | int, 0 | messages that name nothing it holds | H | — | only grows | — |

**Rest:** nothing in `work`, `answers` or `notices`, nothing to withdraw or close. **Termination:** `ENDED` with no end
left.

## 4. Handlers

Every row changes state only; replies, prompts, notices, transfers and closes are done by a state function.

| # | Contract | Message type | Endpoint | Authority | Control state | Validation | State mutation | Disposition | Subsequent transition |
|---|---|---|---|---|---|---|---|---|---|
| H1 | §4.1, §4.3, §4.4 | `call ask \| notify \| describe` (R1) | ask | any holder of an end may ask | not `stopping` | call shape; `op` ∈ OPS; size; key ≥ `low` [now, `std/keyed.py:146-165`, `std/record.py:65-68`] | `work += job` | consume | `SERVE` |
| H1a | §8 | `call ask \| notify \| describe` (R1), not a repeat (H3, H4 come first) [new] | ask | — | `stopping` (in `ENDED` every end is given back, so a call comes back to its sender unread) | as H1 | `answers += refused(ending)` (A3 of 28 December); nothing recorded, nothing shown | consume (or defer by H5 until `answers` has room) | K sends |
| H2 | README §1, §7 | malformed, unknown op, too large, released (R2) | ask | — | any | — | `strays += 1`, or `answers += refused(unknown_op \| too_large \| released)` | consume | `SERVE` |
| H3 | §7 | repeat after resolution, or with another request (R3) | ask | the same end | any | an entry for `(via, key)` | `work += job` (answered from the record, or `conflict`) | consume | `SERVE` |
| H4 | §7 | repeat of a pending `ask`, same request (R3) [new] | ask | the same end | any | the entry is `INTENT` and its request equals | none: the one reply comes with the resolution or withdrawal | consume | none |
| H5 | README §7 | `call` that cannot be taken now (R4) | ask | — | any | — | none | **defer**, until room is made (an answer sent, a question shown), the waiting copy is shown (then H4 takes it), or the earlier key is read | same |
| H6 | §4.2 | `withdraw` of a shown call (R5) | ask | calls made through this end | any | `(via, key)` names a `questions` entry [now, `ui/__init__.py:96-108`] | `withdrawn = true` (a resolved one is left as it is) | consume | `WITHDRAW` (S5) |
| H7 | §4.2 | `withdraw` of a call in `work` (R5) | ask | as H6 | any | `(via, key)` in `work` | remove it; `answers += refused(withdrawn)` | consume | `SERVE` |
| H8 | §4.2 | `withdraw` before its `ask` is read (R5) | ask | as H6 | any | a `call` with that key unread on the same end | none | **defer**, until that `ask` is read | same |
| H9 | §4.2 | `withdraw` of an unknown key (R5) | ask | — | any | none of the above | none | consume | none |
| H10 | README §1 | `release` (R6) | ask | the end's own keys | any | shared [now, `std/record.py:70-81`] | raise `low`; drop told `DONE` entries below it, except those with an unwritten notice (`ui/__init__.py:68-69`); malformed: `strays += 1` | consume; **defer** while a call of that end below `below` waits, until it is answered | same |
| H11 | §4.6, SEL10 | `respond` admitted (R7) | ι | the principal is admitted by `responders` (`P.may_respond`) | any | ι in `questions`; names ι; `request` a key [now, `:73-94`]; [new] `answer` meets `choices` and ≤ `prompt()` bytes | `INTENT`: `DONE`, `out = ok {answer, by}`, `answers += out`; then `notices += {ι, request, out.ok}` (or `{why: withdrawn}` for an `UNCERTAIN` entry, unreachable: ι is given back only with nothing unread) | consume | K (S1), `NOTIFY` (S3) |
| H12 | §5 | `respond` not admitted (R7) | ι | — | any | entry gone; principal outside `responders`; [new] bad answer; [new] too large | `notices += {ι, request, why: unknown_prompt \| not_responder \| bad_answer \| too_long}`; the question stays pending | consume | `NOTIFY` (S3) |
| H12a | §4.6 | `respond` on ι while a notice for ι is still in `notices` (R7, a presenter that did not wait) | ι | — | any | a `notices` entry names ι (checked before H11, H12) | none | **defer**, until that notice is written (by `NOTIFY`); then H11 or H12 takes it | same |
| H13 | SEL10 | `respond` not for us (R8) | any | — | any | — | `strays += 1` | consume; never answered | none |
| H14 | §8 | `stop` from `parent` (R9) | parent | the presenter | not `stopping` | — | `stopping = true`; [new] each job in `work` that is not a repeat is removed and `answers += refused(ending)` for it (asked, not shown: nothing is shown after `stop`) | consume | `SERVE` → `WITHDRAW` → `ENDING` |
| H15 | §8 | `stop` from `parent` (R9) | parent | — | `stopping` | — | none | consume | none |
| H16 | §8 | `stop` from another end (R9) | other | none | any | — | `strays += 1` [new; now deferred for ever, `:112-113`] | consume | none |
| H17 | README §8a | `reply` (R10) | any | — | any | — | `strays += 1` | consume; never answered | none |
| H18 | README §8a | other protocol messages (R11) | any | — | any | — | `strays += 1` [new; now deferred for ever, `std/keyed.py:187-191`] | consume; never answered | none |
| H19 | README §8a | bytes (R12) | any | — | any | — | `strays += 1` | consume | none |

R13 (a returned end) is a view change, seen by K and by `SERVE` (d) (§5).

## 5. State functions

[now] `serve` does five things in one activation (answers, showing questions, writing notices, withdrawing, tidying),
and `stopping` calls the `@state` function `serve` (`ui/__init__.py:119-146`). [new, README §8a] Control field `step`,
one responsibility per state; a committed `stopping` (set by H14) says that `stop` was read.

| State | Responsibility | Waits for | Sends | Next |
|---|---|---|---|---|
| `SERVE` | serve each call in `work` once: show an `ask`, `notify`, `describe`, answer a repeat | calls (H1, H3) | `prompt` on a new ι (S2), `show` (S4), replies (S1) | `NOTIFY`, `WITHDRAW`, `ENDING` by its guard (d); else stays |
| `NOTIFY` | write each owed notice on its ι | responses read (H11, H12) | `resolved`, `not_admitted` (S3) | `SERVE` |
| `WITHDRAW` | withdraw the questions nobody waits for (all pending ones once `stopping`) | a withdrawn question, a gone asker, `stop`; ι held with nothing unread | ι given back (S5); `uncertain` to the asker (S1) | `SERVE` |
| `ENDING` | give every end back | `stopping`, `quiet`, no notice, nothing to withdraw | every end (S6) | `ENDED` |
| `ENDED` | terminate | no end in view | — | — |

**Bookkeeping K**, at the top of every state function, starting no request: send each owed reply (S1; **C0**, a
commit of its own if large; what was read, if large); drop released entries (`std/record.py`); close each returned
channel not needed (S6); drop questions whose ι is gone and whose entry is gone.

### 5.1 `SERVE` [now, `ui/__init__.py:119-134`]

1. **Meaning.** Show each asked question once on its own ι; serve `notify`, `describe` and repeats.
2. **Precondition.** §3's invariants hold.
3. **Guards, in priority order.** (a) K; (b) `work` not empty → take each, oldest first; (c) — ; (d) with `work` empty:
   `notices` not empty → enter `NOTIFY`; an `INTENT` entry whose question is withdrawn, whose asker's end came back,
   or (with `stopping`) any `INTENT` entry, with ι held and nothing unread on ι → enter `WITHDRAW`; `stopping`,
   `quiet` (no `work`, `answers`, `INTENT`; no channel whose other end came back) and no `notices` → enter `ENDING`.
   None → return unchanged (Rest).
4. **Private state.** Reads all; changes `answers`, `work`, `record`, `questions`.
5. **Channel operations, in order.** K's; per job in `work`: a repeat → its recorded answer or `conflict` (S1); `ask`
   with bad fields, no `parent` held, or over `prompt()` bytes → `refused(bad_request | too_long)` (S1), nothing
   recorded; a valid `ask` → `ι = duplicate(parent)`, `prompt` on ι (S2); [new] `notify` → `show` on `parent` (S4)
   and `ok {}` (S1); [new] `describe` → `ok {…}` (S1). Once `stopping`, (b) finds only repeats (H14 and H1a answered
   every other call `refused(ending)`), so [new] nothing is shown after `stop`.
6. **Backend operations.** None.
7. **Commit positions.** **C1**, one per job: for `ask`, the `INTENT` entry, ι, `questions[ι]` and the prompt together
   (shown = recorded); for `notify`, the `DONE` entry, `show` and the reply together; otherwise the reply. The final
   commit holds the `ctx.enter` of (d).
8. **Next control state.** `NOTIFY`, `WITHDRAW`, `ENDING`, or `SERVE`.
9. **Rest or release.** Rest when no guard holds. No `RetryLater`: nothing outside the view.
10. **Recovery if the Worker is lost.** Before C1: the call is read again (or found in `work`) and shown once. After
    C1: the prompt is on ι, the entry `INTENT`. A `respond` read but not committed: still unread on ι, read again.
    No point exists where something outside may have happened.

### 5.2 `NOTIFY`

1. **Meaning.** Write each owed notice on its ι, so that a resolution reaches the presenter before ι can leave.
2. **Precondition.** `notices` not empty.
3. **Guards.** K; then each notice, in order.
4. **Private state.** `notices` (written ones removed).
5. **Channel operations.** Each notice on its ι, if ι is still held (S3).
6. **Backend operations.** None.
7. **Commit positions.** **C2**, as many as the notices need (`ui/__init__.py:180-190`); the last holds
   `ctx.enter(SERVE)`.
8. **Next.** `SERVE`.
9. **Rest.** Never.
10. **Recovery.** After a resolution's commit, before C2 or the reply: both are in `notices` and `answers` and written
    next (I-12).

**Why notices go before withdrawals:** a resolution read in this activation must reach the presenter before ι leaves;
otherwise the presenter could see ι come back and take the question as withdrawn. So `SERVE` (d) enters `WITHDRAW`
only with `notices` empty, and `WITHDRAW` goes back to `SERVE` (and so to `NOTIFY`) if a notice was recorded meanwhile.

### 5.3 `WITHDRAW`

1. **Meaning.** Withdraw the questions nobody waits for: withdrawn by the asker, or whose asker's end came back, and,
   once `stopping`, every pending one (the service is stopped).
2. **Precondition.** Such an `INTENT` entry with ι held and nothing unread on ι.
3. **Guards.** K; `notices` not empty → enter `SERVE` (it writes them first); else each such question.
4. **Private state.** `record` (`INTENT` → `UNCERTAIN`), `questions`.
5. **Channel operations.** Per question: transfer ι over itself (S5), then `uncertain` to the asker if it can read it
   (S1).
6. **Backend operations.** None.
7. **Commit positions.** **C3**: the withdrawals (ι transferred, entry `UNCERTAIN`, reply) with `ctx.enter(SERVE)`.
8. **Next.** `SERVE`.
9. **Rest.** Never.
10. **Recovery.** Before C3: nothing transferred; done again. After C3: ι is with the presenter, the entry
    `UNCERTAIN`.

### 5.4 `ENDING` (was `stopping`, `STOPPING`) [now, `ui/__init__.py:136-141`]

1. **Meaning.** Give every end back once `stop` was read and nothing is left.
2. **Precondition.** `stopping`; entered by `SERVE` (d).
3. **Guards.** K; anything in `work`, `answers`, `notices`, or a question to withdraw → enter `SERVE`; else act.
4. **Private state.** None but `step`.
5. **Channel operations.** Every end given back (S6): `parent`, ask ends, any ι still held.
6. **Backend operations.** None.
7. **Commit positions.** **C4**: the give-back and `ctx.enter(ENDED)`.
8. **Next control state.** `ENDED`, or `SERVE`.
9. **Rest or release.** Never rests; the waits (a response already written on ι to be read, a returned channel) are
   rests of `SERVE`.
10. **Recovery.** Before C4: `ENDING` again (or `SERVE`, if something was read).

### 5.5 `ENDED` [now, `ui/__init__.py:143-146`]

1. Meaning: terminate. 2. Precondition: every end given back at C4. 3. Guard: no end in the view → `terminate`.
4. State: unchanged. 5. Channels: none. 6. Backend: none. 7. Commit: `terminate`, the first commit of the activation.
8. Next: none. 9. Rest: never with no end. 10. Recovery: repeated.

## 6. Backend interface

None. Interaction calls nothing outside. Its counterpart on the human side is an executor (the presenter, §4.6), not a
backend: a different presenter is another executor holding the parent end.

## 7. Lifetime, clean-up, trust boundaries

| Record | Leaves when | Never dropped while |
|---|---|---|
| `record` `DONE` | its key is released (or its end given back) and its reply and notice are written | a reply or notice is owed |
| `record` `UNCERTAIN` | never: the service's life (Formal retention; hence one Interaction per conversation, Part I §8) | — |
| `questions` entry | its ι is gone and its record entry is gone | its entry is `INTENT` |
| `notices` entry | written | — |
| ι | the presenter drops the settled prompt, or a withdrawal gives it back | a notice for it is owed |

Trust boundary: Part I §9.

## 8. Traces

1. **Normal.** Agent `ask {kind: approve, …}` key 7 → C1: `INTENT`, ι₁, `prompt` on ι₁. `U` shows it; Alice answers;
   `U` writes `respond {iota: ι₁, request: 41, answer: {choice: "approve"}, principal: "alice"}`. H11: `DONE ok
   {answer, by: alice}`, reply and notice owed; K: C0 reply to key 7; `NOTIFY`: C2 `resolved {ι₁, 41, …}`.
2. **Refused.** `ask {kind: "approve", about: {tool: "x"}}` → C1 `refused(bad_request)`, nothing recorded or shown.
3. **Not admitted.** Bob, outside `responders`, answers first: H12 `not_admitted {why: not_responder}`; Alice's
   response, written next by `U`, resolves it.
4. **Repeat while pending** [new]. The Agent's Worker resends key 7 while ι₁ is pending: H4 consumes it; one reply
   comes, with Alice's answer.
5. **Race.** The Agent writes `withdraw {key: 7}` while Alice's `respond` is on ι₁; both read in one activation: H11
   resolves it, H6 finds it resolved and leaves it. The Agent gets `ok`, and ignores it because its work is gone.
6. **Withdrawn.** No response yet: `WITHDRAW` C3 transfers ι₁ back through ι₁ and answers key 7 `uncertain`. `U` holds both ends
   with nothing unread and marks the prompt withdrawn.
7. **Stopped.** `U` sends `stop`: H14 sets `stopping`; an `ask` (key 9) read in the same activation after it, and one in
   `work` not yet shown (key 8), are answered `refused(ending)` (H1a, H14) with no ι made; `NOTIFY`: notices
   written; `WITHDRAW`: pending questions withdrawn (their askers get `uncertain`); `ENDING`: C4 every end given back,
   `ENDED`: terminate.
8. **Recovered.** Worker lost after the resolution's commit: the next activation writes the reply and `resolved`.

## 9. [now] versus [new], and gaps

**Where Part I's [now] statements are in the code** (moved out of Part I):
- §2: one Interaction per session, made by the Session Provider: `packages/session/src/entelia_session/provider.py:18,228`.
- §4.1: the request `ui/__init__.py:148-165`; `about` by kind `std/protocol.py:106-120`.
- §4.6: what `U` does today: `packages/session/src/entelia_session/user.py:413-480, 697-739`.
- §7: a pending repeat answered `uncertain` at once: `std/record.py:107` (see the table below).
- §8: the ending notice `stop`: `ui/__init__.py:110-115`.

| Item | [now] | [new] |
|---|---|---|
| decisions | free text; the Agent reads "yes", "ok", … (`packages/agent/src/entelia_agent/harness.py:130`, `tools.py:233-250`) | `choices` and `{choice, note?}`; `bad_answer` |
| approval binding | `about = {tool, input, cut?}` (`std/protocol.py:114-115`); the Agent's approval holds for its work item and is sent to whatever end `tools[service]` is at send time (`tools.py:160-165`) | `binding`, `operation`, `revision`, `input_digest`, `scope`, `expires`; the asker's checks of §4.5 |
| plan approval | binds tool **names** for the rest of the turn (`tools.py:242-244`) | steps bind binding, operation, revision, scope and an explicit `range`; no open field except `{any: reason}` |
| cut input | `about.cut` accepted | refused: the whole input is sent and shown before `approve` |
| withdrawn questions | kept for the service's life; one Interaction per session (`provider.py:228`) | one Interaction per conversation by default |
| one-way notice | none | `notify` → `show` |
| repeat of a pending ask | `uncertain` at once, the answer later under the same key (`std/record.py:107`) | H4: consumed, one reply |
| answer size | not checked (`ui/__init__.py:90`); kept twice | `too_long` above `prompt()` |
| `stop` from a non-parent end | deferred for ever (`:112-113`) | H16: consumed |
| other protocol messages | deferred for ever (`std/keyed.py:187-191`) | H18: consumed |
| `stopping` | calls the `@state` function `serve` (`:136-141`) | states `SERVE`, `NOTIFY`, `WITHDRAW`, `ENDING`, `ENDED`, one responsibility each; `stopping` a flag (README §8a, 26 December) |
| a call read after `stop` | an `ask` shown on a new ι and withdrawn at once, `uncertain` (`:136-141`, `:167-178`) | `refused(ending)`, nothing shown (H1a, H14; A3 of 28 December) |
| `describe` | none | §4.4 |
| `not_admitted {why: withdrawn}` | coded (`:93`), unreachable | kept as defensive, listed as unreachable |

**Gaps found in the code:**

1. **A repeated `ask` while its question is pending gets a second final answer.** `repeated` (`std/record.py:106`)
   replies `k.out or P.UNCERTAIN`; for an `INTENT` entry `out` is null, so the repeat is answered `uncertain` at once
   (via `ui/__init__.py:126`), and the real answer then comes as a second reply under the same key. An asker that took
   the first reply as final loses the answer, and an approval the person gave is lost. **Fix:** H4: a repeat whose
   entry is `INTENT` with the same request is consumed in the handler with no state change and no reply; the one
   reply is the resolution or withdrawal, sent to the same `(end, key)`. A repeat with another request stays
   `conflict` (H3). Test: a repeat of a pending ask, then the answer: exactly one reply, the answer.
2. The answer of a response is not size-checked (`ui/__init__.py:90`) and is kept twice (record and notice): a large
   answer can push the state past its bound. Fix: H12 `too_long`.
3. A `stop` from any end other than `parent` is deferred for ever (`ui/__init__.py:112-113`), with no condition under
   which it is taken; the channel can never be closed. Fix: H16.
4. [new] Any other well-formed protocol message (a stray `prompt`, `env`, `member`) is deferred for ever by the shared
   fallback (`std/keyed.py:187-191`), with the same effect. Fix: H18.
5. Decisions are read from free text by the Agent (`harness.py:130`): "yes." approves, "yes, but not on prod" does not.
6. The Agent's approval is not bound to an endpoint, revision or scope (`tools.py:160-165`); a plan approval holds by
   tool name for the turn (`tools.py:242-244`).
7. `not_admitted {why: "withdrawn"}` cannot occur (`ui/__init__.py:93`): ι is given back only when nothing is unread.
8. An `ask` read after `stop` is shown on a new ι and withdrawn in the same activation (`stopping` runs the `ask`
   step, then the withdrawal step, `ui/__init__.py:136-141`, `:167-178`): the presenter receives a prompt and ι back
   at once, and the asker gets `uncertain` for a question nobody can answer. Fix (A3 of 28 December): H1a and H14
   answer `refused(ending)`, nothing shown.
9. A presenter that writes several `respond`s on one ι without waiting makes one notice each, with no bound
   (`ui/__init__.py:73-94`). Fix: H12a, at most one owed notice per ι.

## 10. Tests

**Implementation tests** (against this Part II; most exist in `tests/test_interaction_lifecycle.py`, I-01…I-14):

- every handler row H1–H19 and H1a, including each deferral and its condition (H5, H8, H10) and every consumed stray;
- the race both ways and a response written before the withdrawal is read (I-13);
- a resolution delivered across stop, Worker loss, release and the asker's end returned (I-12);
- [new] an `ask`, `notify` or `describe` read after `stop`, in the same activation or later, and an `ask` in `work`
  when `stop` is read: `refused(ending)`, no ι made, no prompt or `show` written; a repeat of a resolved key after
  `stop` gets its recorded answer; a presenter writing
  many `respond`s on one ι at once: one notice at a time, `notices` never above one per ι;
- [new] H4: a repeat of a pending ask gets exactly one reply; H12: `bad_answer` and `too_long` leave the question
  pending; H16, H18: a `stop` from another end and a stray `prompt` are consumed and the channel can be closed;
- each state function per guard, with a Worker lost after every commit position C0–C4 (I-07); `WITHDRAW` never runs
  with a notice owed; `SERVE` shows nothing once `stopping`;
- internals changed, no caller change: questions stored inside the record entries instead of `questions`.

**Protocol conformance** (from Part I alone): an asker written only from Part I asks, withdraws, repeats, and checks
approvals (refusing to send a call whose binding, revision, digest or scope changed, or, under a plan, whose request is
outside `range`); a presenter written only from §4.6 replaces `U`; a test presenter that writes `approve` without
showing the whole input fails the presenter test; an approval with a wrong `input_digest`, with `cut`, or a plan with a
bare `"any"` or a reasonless `{any}` is `bad_request`; `notify` is shown once and a repeat gets the recorded `ok`; an
Interaction made for one conversation and stopped at its end leaves no withdrawn question behind; a second Interaction
written from Part I passes the same asker and presenter tests; no Registry, Provider or Agent is needed; the asker
handles stop, Worker restart and the presenter's loss through §5 only.

---

## Open questions

Settled earlier and written in above: B1, B2, E2, `notify`, the digest over the request actually sent, leaving out
only the credential reference. Settled 28 December and written in above: A3 (a call read after `stop` is not shown:
`refused(ending)`).

No open question is left in this file.
