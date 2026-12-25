# Interaction (`std.ui`): the Human executor

**Status: first design, for review.** Builds on the shared contract in [`README.md`](README.md). **[now]** is the
code at `entelia-sel` `2534320` (file:line); **[new]** is proposed. Formal: SEL10
(`lean/Entelia/SEL/UserInteraction.lean`) and SEL7.3, read-only. The lifecycle rules R1–R8 of
[`../proposals/interaction-lifecycle.md`](../proposals/interaction-lifecycle.md) (approved 2026-12-16) stand;
this file restates them as a contract and adds the [new] items. Nothing here changes Formal or the Engine. Revised
with the owner's decisions of 26 and 27 December (`open-questions.md`, top).

---

# Part I: public contract

Part I is all a caller needs. Nothing in Part II is needed to use Interaction.

## 1. Purpose and boundary

Interaction puts **one question to a person** and gives the asker **one answer**, or tells it that no answer will
come. Questions are plain questions, **approvals**, plan approvals, and consent requests. [new] It also shows one-way
notices that need no answer (`notify`). Nobody holds a Worker
while a person thinks, for a minute or a month.

It has two counterparts, each with its own contract:
- the **asker**: any executor that holds an end to the service. It asks with a keyed call and may withdraw.
- the **presenter**: the one executor given at creation (`parent`; today the session's User executor `U`). It shows
  questions to people, authenticates them, applies its own policy, and sends their responses back.

**It does:**
- record each question with an **identity channel ι** made for it, and show it on ι;
- admit a response only through ι, naming ι, from a user the question admits, and resolve the call once;
- tell the asker the resolution, and tell the presenter the outcome of each response it sent (**notices**);
- withdraw a question when its asker stops waiting or the service is stopped.

**It does not:**
- authenticate people or decide by policy who may answer: that is the presenter's (`allowed`);
- check an approval against the call it approves, or make that call: that is the asker's (§3.5);
- read free text as a decision: [new] approvals have typed choices;
- time a question out: there is no timer; an asker that stops waiting withdraws;
- choose a user interface. A different presenter (a chat bridge, a test driver) meets the same contract.

## 2. Ends and authority

| End | Who holds the far end | What it carries | A duplicate carries |
|---|---|---|---|
| **ask end** | an asker | `ask`, `notify` [new]; `withdraw` of calls made **through this end**; `describe` [new] | the same right to ask; nothing over calls made through other ends |
| **parent end** | the presenter, fixed at creation | the service makes ι across it; `stop` is accepted only from it | — (it is one end; the presenter does not duplicate it) |
| **ι** (one per shown question) | the presenter | exactly one question: the prompt, the responses to it and their notices | — (made only by the service) |

- **A call is named by its end and key.** One asker cannot see, withdraw or answer another's question.
- **A response grants itself nothing.** Only a response read on ι, naming ι, from a user the recorded question
  admits, resolves it.
- **How an asker gets an end:** from its environment Registry (`ui`, description `kind: interaction`), or passed by
  a holder. A session's Interaction is made by the Session Provider with `parent = U` [now:
  `packages/session/src/entelia_session/provider.py:18,228`, one for the whole session]. [new] **By default an
  Interaction serves one conversation** (decision E2 of 27 December): the presenter's side makes one per
  conversation and stops it when the conversation has ended, so the questions withdrawn in that conversation end
  with it (§5, "Lifetime"). A session's `U` does this (`session.md` §3.4, "Interaction per conversation").

## 3. Operations

### 3.1 `ask`

**Request** [now: `packages/interaction/src/entelia_interaction/__init__.py:148-165`]:

| Field | Type | Meaning |
|---|---|---|
| `op` | `"ask"` | |
| `question` | `str` | the question in words, for a presenter that shows only text |
| `kind` | `"question" \| "approve" \| "plan" \| "authorize"`, default `"question"` | what is asked; set by the asking **code**, never by a model's words |
| `about` | per kind (below); absent for `question` | the fields of the kind, shown as they are |
| `responders` | `[str] \| null` | the users the asker accepts an answer from; `null`: anybody the presenter admits |
| `observers` | `[str] \| null` | who may see the question and its resolution; `null`: as `responders` |
| `conversation` | `str \| null` | the conversation the asker works for, shown to the user |
| `choices` [new] | `[str]`, 1–8 distinct, each ≤ 64 bytes | the answers allowed; default per kind (below). Absent for `question`: any answer |

`about` by kind [now: `std/src/entelia_std/protocol.py:106-120`; approve extended [new], §3.5]:

| `kind` | `about` | Default `choices` [new] |
|---|---|---|
| `question` | absent | none (free answer) |
| `approve` | [now] `{tool, input, cut?}`; [new] §3.5, without `cut` | `["approve", "deny"]` |
| `plan` | `{plan: [{tool, reason}]}`, 1–20 steps; [new] each step also `{binding, operation, revision, range, scope}` (§3.5) | `["approve", "deny"]` |
| `authorize` | `{service, url}`, `url` `http(s)://` | `["done", "deny"]` |

**Result:** `ok {answer, by}`. `by` is the user who answered (a delegate is recorded as the delegate). `answer` is
what they gave: any value for a free question; [new] `{choice: str, note?: str ≤ 1024 bytes}` for a question with
`choices`, so that a decision is never read from free text.

**Refusals:**

| Reason | When | Anything shown? |
|---|---|---|
| `bad_request` | a field of the wrong type, an unknown `kind`, `about` not the kind's fields, a bad `url`, [new] bad `choices`, [new] an approval whose `input_digest` does not match `input`, an approval with `cut`, a plan `range` with a bare `"any"` or an `{any}` without a reason (§3.5); or the service has no presenter | no |
| `too_long` | the request is larger than `prompt()` bytes (34 815 at the default commit size) | no |
| `withdrawn` | the asker withdrew it before it was shown | no |
| shared | `unknown_op`, `too_large`, `conflict`, `released` | no |

**`uncertain`** (no `call_id`): the question **was shown** and will never be answered here: the asker withdrew it,
the asker's end came back, or the service was stopped. The person may have read it and acted (for example consented
at a URL). There is nothing to settle: Interaction has no `check_effect` and no resolver. It is not an outside
effect of unknown outcome for the asker's own callers (README §5 does not apply).

**Repeat:** the same key and request after the resolution gets the same answer. [new] While the question is still
pending, a repeat gets no second reply: the one reply comes with the resolution or the withdrawal (the shared rule of
[`tool.md`](tool.md) §3.1, "a repeat waits for the outcome"). [now] it is
answered `uncertain` at once (`std/src/entelia_std/record.py:107`), and the real answer follows later under the
same key: see "Gaps".

**Effect class:** Formal's non-repeatable class, with nothing invoked outside: a shown question is never shown
twice, and nothing outside needs settling (SEL10; Part II §6). [`tool.md`](tool.md) §1 requires no shared Tool class or ledger, so this
meets the shared contract as it is.

**Lifecycle of one call:**

```
asked ──shown (recorded, prompt on ι)────────▶ shown ──first admitted response──▶ answered   → ok {answer, by}
  │                                                │
  └──withdraw before shown──▶ refused(withdrawn)   └──withdraw / asker gone / stop──▶ withdrawn → uncertain
```

"Asked" is read and not yet shown; "shown" is recorded and written on ι.

### 3.2 `withdraw` (a message, not a call)

`{p: "withdraw", key}` on the same end as the `ask`. It has no reply of its own; the `ask`'s reply is its outcome:
`refused(withdrawn)` if the question was not shown yet, `uncertain` if it was shown and unanswered, or the answer if
the answer was committed first. A `withdraw` for a key the service does not know changes nothing. A `withdraw`
read before its `ask` waits for it. It is a message and not a keyed call, because a keyed call would get a `done`
result that resolves no question (SEL10 `ResultFromIdentity`).

Giving the ask end back has the same effect as withdrawing every pending question asked through it, with no reply
(nobody could read one).

### 3.3 `notify` [new]

`{op: "notify", text: str, observers?: [str] | null, conversation?: str | null}` → `ok {}` in the commit that writes
`show {text, observers, conversation}` to the presenter on the parent end. Nothing is answered and no ι is made; the
presenter shows it to whom `observers` and its policy allow, and keeps it as long as it likes. Refusals: `bad_request`
(also with no presenter), `too_long` (above `prompt()` bytes). Repeat: the recorded answer; shown once.

### 3.4 `describe` [new]

`{op: "describe"}` → `ok {kinds: [str], max_question_bytes: int, choices: true, notify: true, ops: {<op>:
{revision: str}}}` (README §6). A read of the
service's own constants, for an asker that got its end without a Registry description.

### 3.5 Approvals [new]

An approval is the person's decision **bound to exactly what it approves**, never to a tool name alone.

**`about` of `kind: approve`:**

| Field | Type | Meaning |
|---|---|---|
| `tool` | `str` | the name shown to the person |
| `binding` | `str` | the asker's own name for the endpoint the call will go to (for the Agent: service and binding number, e.g. `"mcp.github#3"`) |
| `operation` | `str` | the operation that will be called |
| `revision` | `str` | the tool's revision when asked (README §6; `agent.md` `offer_tool`) |
| `input` | any | the **whole** request that will be sent, without only its credential reference; never cut (decision B2 of 27 December). [now] `cut: true` marked an input cut for showing; [new] an approval with `cut` is `bad_request`. A request larger than one question (`too_long`) cannot be approved by digest; the asker covers it by a plan step or does not send it |
| `input_digest` | `"sha256:" + 64 hex` | of the canonical JSON (JCS, `entelia_std.jcs`) of the **whole request actually sent**: after path mapping and fixed fields, not a model's raw input. The only field left out is a credential reference, whose principal, resource and scope are in `scope` (README §6) |
| `scope` | `str \| object \| null` | the authority of the end the call goes through, **including its principal**, as its service states it (for example a Workspace `{prefix, mode}`, an MCP end's credential principal), or `null` if it states none (README §6). Never a lifetime |
| `expires` | `{uses: int ≥ 1, until?: str}` | how long the approval lasts, a separate field: how many calls it allows (default 1), and the asker's turn it lasts until (decision B2). No time expiry: transitions read no clock; it comes later with a committed time input |

**What Interaction checks:** the shapes above; that `cut` is absent; and that `input_digest` is the digest of
`input`, else `bad_request`. `input` is the request without its credential reference (the one field README §6 leaves
out), so the two always match. It records them with the call, shows them unchanged, and returns `ok {answer:
{choice, note?}, by}`.

**Seen whole before approved** [new, decision B2]: the prompt carries the whole `input`. A presenter may fold a long
input for display, but it admits `approve` only from a person to whom it has shown all of it (§6.1); otherwise the
only choice it may send for that person is `deny`. Interaction cannot see what a person was shown: this is the
presenter's promise, a trust boundary (§5).

**What the asker must check, before it sends the approved call** (part of this contract, done in the asker's own
state and transitions):
0. the answer is `ok` and its `answer.choice == "approve"`;
1. the call goes to the same `binding`, `operation` and `revision`;
2. the digest of the canonical input to be sent equals `input_digest`;
3. the endpoint's scope is still `scope` (it has not been swapped or widened);
4. a use is left, and the turn named by `until` is still current.

If any differs, the approval does not cover the call: the asker asks again. `deny`, `refused` and `uncertain` mean
**not approved**. An approval is never moved to another tool, binding, revision or input.

**Plan approvals** (`kind: plan`) [new, decision B1]: each step names `{tool, reason, binding, operation, revision,
scope, range}`, and the plan has one `expires`. `range` is shown to the person exactly as checked: an object naming
every field of the request that will be sent (except `op`, the credential reference and a revision-check field such
as MCP's `expect`, which `revision` fixes), each `{is: v}`, `{one_of: [v, …]}` (≤ 16) or `{under: path}` (a path
field, within that directory) (`agent.md` I.5); a field it does not name must be absent.

**No open field by default** (decision B1 of 27 December). A bare `"any"` is `bad_request`. A field may be left open
only as `{any: <reason>}`, where the operation's specification allows it for that named field and gives the reason;
the reason is shown with the field. Interaction checks only that a reason is there; that the specification allows
it is the asker's check, and repeat safety is never such a reason.

The asker checks steps 0, 1, 3 and 4 above, and instead of step 2 that the request to be sent lies in the step's
`range`; a call outside it asks again.

## 4. Capabilities

- [now] The Registry description is `kind: interaction` with the `ask` schema (`entelia.yaml:205-210`).
- [new] `describe` (§3.4), `notify` (§3.3).
- **Nothing differs by backend:** there is none. What differs is the presenter (how questions are shown and who may
  answer), which the asker never sees.

## 5. Guarantees and limits

- **At most one resolution per question, and it never changes.** The first admitted response the service commits
  resolves it.
- **Answer against withdrawal: whichever the service commits first wins.** The service never gives ι back while
  anything is unread on it, so a response already written is read first and resolves the question. The loser of an
  answered question is told the answer.
- **A resolution is always delivered**, to the asker and on ι, even when the service is stopped, its Worker is
  lost, the asker releases the key, or the asker's end comes back (notices are committed state).
- **No Worker is held while waiting.**
- **Bounds:** a question and its fields ≤ `prompt()` bytes; at most 32 calls waiting; state within
  `bounds.state()`. [new] An answer larger than `prompt()` bytes is not admitted (`too_long`).
- **What is kept:** a resolved call until its asker releases the key and its notices are written; ι until the
  presenter drops the settled prompt.
- **No lists,** so nothing is cut.
- **No order between questions.** Answers come in any order, matched by end and key.
- **Lifetime and clean-up:**
  - a resolved call leaves when its asker releases the key (or gives its end back) and its notices are written; its ι
    when the presenter drops the settled prompt [now];
  - a `notify` leaves with its key, like any answer; the presenter decides how long it shows it;
  - a question **withdrawn after it was shown** stays recorded for the service's life: Formal's record retention never
    removes a pending intent, and nothing outside needs settling (SEL10, "A question nobody answers"). [new] **It
    therefore lives per conversation** (decision E2 of 27 December): by default an Interaction serves one
    conversation and is stopped when that conversation has ended (§2), so its withdrawn questions end with it. An
    Interaction shared by several conversations or kept for a long life is a deliberate choice of whoever makes it;
    it then grows with withdrawn questions, bounded only by `bounds.state()`, past which new questions are not
    taken;
  - nothing pending or owed leaves by clean-up.
- **Trust boundary:** who a responder is, who may see a question, and whether a person was shown an approval's whole
  input before approving, are the presenter's authentication, policy and display; Interaction checks only that the
  principal the presenter names is admitted by the question.

## 6. Failure and recovery, as the caller sees it

**Asker:**

| Answer | What to do |
|---|---|
| `ok {answer, by}` | use it. For an approval: check §3.5 before sending, every time |
| `refused(bad_request \| too_long)` | the request is wrong; nothing was shown |
| `refused(withdrawn)` | nothing was shown; ask again under a new key if still wanted |
| `uncertain` | shown, never answered. Treat an approval as **not approved**. For `authorize`, ask Auth again (harmless). For a question, ask again under a new key if still needed |
| no answer, the service gone | the same as `uncertain` for anything shown |

**Presenter** (notices on ι):

| Notice | Meaning |
|---|---|
| `resolved {iota, request, answer, by}` | the question is resolved so; it is the result of response `request` |
| `not_admitted {why: "not_responder"}` | this user is outside the question's `responders`; nothing changed, another may answer |
| `not_admitted {why: "unknown_prompt"}` | the call is no longer recorded (its asker released it) |
| `not_admitted {why: "bad_answer"}` [new] | not one of `choices`, or not `{choice, note?}`; the question stays pending |
| `not_admitted {why: "too_long"}` [new] | the answer is too large; the question stays pending |
| ι given back to you | withdrawn: no response gets a result |

### 6.1 The presenter's contract (the ι protocol)

A presenter is any executor that holds the parent end. It must:
- read `prompt {question, kind, about?, responders, observers, conversation, choices?}` on each new ι and keep ι
  while the prompt is pending; [new] read `show {text, observers, conversation}` on the parent end and show it;
- authenticate each person, apply its own policy (`allowed`), and show a prompt and its resolution only to
  people both its policy and the question's `observers` allow;
- [new] for `kind: approve`, show the person the whole `input` (folded for display if long, but all of it reachable)
  and write `approve` for that person only after it was shown whole; for `kind: plan`, show every step's `range`,
  each `{any: reason}` with its reason (§3.5);
- [new] make one Interaction per conversation by default and stop it once the conversation has ended (§2, §5);
- write **one `respond {iota, request, answer, principal}` at a time per prompt**, naming ι and a `request` of its
  own; write the next only after a `not_admitted` for the previous one;
- treat `resolved` as the only resolution; never resolve a prompt itself;
- take a prompt as withdrawn only when it holds **both** ends of ι with nothing unread on either;
- drop a settled prompt by closing ι (if it holds both ends) or giving its end back through ι;
- send `stop` on the parent end to end the service.

Today `U` does all of this [now: `packages/session/src/entelia_session/user.py:413-480, 697-739`].

## 7. Endpoint rules

- **Lending:** for each shown question the service duplicates its parent channel; the presenter receives ι's far end
  in the commit that records the question.
- **Giving back:** on withdrawal the service transfers its end of ι back through ι. When the presenter gives its end
  back, the service closes ι.
- **Asker's ends:** the asker gives its end back by transferring it over itself, after which its pending questions are
  withdrawn. The service closes the channel once nothing on it is needed.
- **No endpoint in any answer.**
- **On `stop`:** every pending question is withdrawn, every notice written, every end given back, and the service
  ends.
- **Ending words (README §6):** Interaction accepts only the ending of the executor, from the parent end. In README's
  words that is `Stop`; the message is named `stop` [now, `__init__.py:110-115`]. It has no `stop` of current work,
  no `close` and no `dispose`.

## 8. Use with no Agent

A deploy executor that asks a person before each deploy, through an Interaction end it was given:

```python
digest = "sha256:" + sha256(jcs(inp)).hexdigest()
about = {"tool": "deploy", "binding": "deployer#1", "operation": "deploy", "revision": "7",
         "input": inp, "input_digest": digest, "scope": None, "expires": {"uses": 1}}
self.call(ctx, s.ui, {"op": "ask", "kind": "approve", "question": f"Deploy {inp['app']}?", "about": about},
          "approve", name)
...
def answered(self, ctx, key, call, out):
    if call.purpose == "approve":
        yes = "ok" in out and out["ok"]["answer"].get("choice") == "approve"
        job = s.waiting.pop(call.about)
        if yes and digest_of(job.input) == call.req["about"]["input_digest"]:
            s.ready.append(job)                      # sent by the next transition
        else:
            self.answer_later(ctx, job.caller, P.refused("not_approved"))
```

A test presenter of a dozen lines (read `prompt`, write `respond`) replaces the User executor; no Session,
Registry, Provider or Agent is needed.

---

# Part II: internal design

For whoever builds or replaces Interaction. A caller never needs it.

## 1. State

`InteractionState` [now: `__init__.py:35-41`] extends the record (`record.py:37-41`) and the keyed service state
(`keyed.py:53-60`).

| Field | Type | Meaning | Invariant |
|---|---|---|---|
| `format` | `int` = 3 | state format | constant |
| `parent` | `Endpoint \| None` | the end toward the presenter | set at creation, never changed |
| `questions` | `dict[Endpoint, Question]` | by ι: `Question {via: Endpoint, key: int \| str, withdrawn: bool}` | an entry exists while the service holds ι or a record entry names `(via, key)` (`__init__.py:134`); ι names one call over the whole history (a channel name is never reused) |
| `notices` | `list[Notice]` | `Notice {iota, request, said}`; `said` is `{answer, by}` or `{why}` | each written once, in order; kept until written |
| `phase` | `Phase` | `OPEN → STOPPING → ENDED` | only advances |
| `record` | `list[Kept]` | each shown call: `st` and `out` | `INTENT`: shown, pending; `DONE`: `out = ok {answer, by}`; `UNCERTAIN`: withdrawn after shown, ι given back. `call_id` is always `None` |
| `work` | `list[Job]` | asked, not yet shown | ≤ 32 with `answers` |
| `low` | `dict[Endpoint, int]` | released keys per asker | only grows |
| `answers` | `list[Answer]` | replies decided in handlers | sent by the next transition |
| `calls`, `next_key`, `links` | | the service makes no calls | `calls` empty |
| `strays` | `int` | messages that name nothing it holds | only grows |

- **Every `INTENT` entry has exactly one ι in `questions`,** allocated in the commit that recorded it
  (`IdentityAllocated`, `__init__.py:161-165`).
- **A refused `ask` is not recorded** (`bad_request`, `too_long`: `__init__.py:155,158`); a repeat is checked anew,
  with the same outcome.
- **Initial:** `parent` from creation; all else default. With `parent = None` every `ask` is `bad_request` [now:
  `__init__.py:153`].
- **Rest:** nothing in `work`, `answers` or `notices`. **Termination:** `ENDED` with no ends left.

## 2. Handlers

| Message | Accept | Refuse / ignore | Defer |
|---|---|---|---|
| `call` (`keyed.py:146-165`, `record.py:65-68`) | to `work` | stray if malformed; `too_large`; `unknown_op`; `released` | no room; the same call already waiting; an earlier call of the same caller unread |
| `release` (`record.py:70-81`) | raise `low`; drop told `DONE` entries below it, except those with an unwritten notice (`__init__.py:68-69`) | stray if malformed | while a call below it waits |
| `respond` (`__init__.py:73-94`) | read on ι held in `questions`, naming ι, `request` a key: if the entry is gone, notice `unknown_prompt`; if the user is outside `responders`, notice `not_responder`; else if `INTENT`, it becomes `DONE` with `ok {answer, by}` and the asker's reply is queued; then the notice tells the resolution (or `withdrawn` if `UNCERTAIN`). [new] before resolving: `bad_answer` if `choices` are set and not met, `too_long` above `prompt()` | stray: on no ι, naming another channel, `request` not a key | — |
| `withdraw` (`__init__.py:96-108`) | a shown call of this end: `withdrawn = true` (a settled one is left as it is); an asked call in `work`: removed, `refused(withdrawn)` queued | an unknown key: nothing | its `ask` still unread on the same end |
| `stop` (`__init__.py:110-115`) | from `parent` in `OPEN`: enter `STOPPING` | in `STOPPING`/`ENDED`: nothing | [now] from any other end: deferred for ever; [new] stray |
| other well-formed | — | — | kept unread |

## 3. Transitions and control states

| State | Function | Does |
|---|---|---|
| `OPEN` | `serve` (`__init__.py:119-134`) | the steps below |
| `STOPPING` | `stopping` (`__init__.py:136-141`) | `serve`; then if quiet and no notices: give every end back, enter `ENDED` |
| `ENDED` | `ended` (`__init__.py:143-146`) | terminate when no end is left |

**`serve`, in order:**
1. **send answers** queued by handlers (resolutions, `refused(withdrawn)`);
2. **keep what came** (a commit of its own if large);
3. **for each call in `work`, one commit each:** a repeat gets its recorded answer (or `conflict`); otherwise
   **`ask`**:
   - guard: fields valid, the parent end held, size ≤ `prompt()`; else reply `bad_request` / `too_long`, record
     nothing;
   - channel: `ι = duplicate(parent)`;
   - sends: `prompt` on ι;
   - state: `Kept(job)` with `INTENT`; `questions[ι] = Question(via, key)`;
   - commit: the intent, ι and the prompt are one commit. Postcondition: shown.
   - [new] **`notify`**: guard as `ask`; sends `show` on the parent end; state: `Kept(job)` `DONE` with `ok {}`; one
     commit with the reply. No ι, nothing in `questions`.
4. **send notices**, as many commits as they need (`__init__.py:180-190`), **before** any ι is given back;
5. **withdraw** (`__init__.py:167-178`): for each `INTENT` whose question is withdrawn, or whose asker is gone
   (`there` false), or when `STOPPING`; guard: the service holds ι and nothing is unread on ι. Channel: transfer ι
   over itself. State: settle `uncertain` (replied if the asker can read it). The entry stays (T0);
6. drop released results; close returned channels; forget questions whose ι is gone and whose entry is gone.

**Why notices go before withdrawals:** a resolution read in this activation must reach the presenter before ι
leaves; otherwise the presenter could see ι come back and take the question as withdrawn.

## 4. Ends held, lent and given back

| Field | Held | Lent | Given back |
|---|---|---|---|
| `parent` | the service's end toward the presenter | never | at `STOPPING` → `ENDED` (`give_back`) |
| `questions` keys | the service's end of each ι | the far end, at `ask` | through ι, on withdrawal or at the end; closed when the presenter gives its end back |
| askers' ends | the service's end of each asker's channel | — | at the end; closed when the asker gives its end back and nothing names it |

## 5. Backend contract

None. Interaction calls nothing outside. Its counterpart on the human side is an executor (the presenter, §6.1 of
Part I), not a backend: a different presenter is another executor holding the parent end.

## 6. Worker realization

Every step is a commit of Engine state only; a lost Worker is replaced and the next activation continues from what
was committed. There is no point where something outside may have happened.

| Worker lost | Next activation |
|---|---|
| after the call was read, before `ask` commits | the call is read again (or found in `work`) and shown once |
| after `ask` commits | the prompt is on ι; the entry is `INTENT` |
| after a `respond` was read, before its commit | the `respond` is still unread on ι; read again |
| after the resolution commit, before its notice or reply is written | both are in committed state (`notices`, `answers`) and written next (I-12) |
| after a withdrawal commit | ι is with the presenter; the entry is `UNCERTAIN` |

## 7. Traces

**Normal.** Agent `ask {kind: approve, …}` key 7 → commit: `INTENT`, ι₁ made, `prompt` on ι₁. `U` shows it; Alice
answers; `U` writes `respond {iota: ι₁, request: 41, answer: {choice: "approve"}, principal: "alice"}`. Service:
`DONE ok {answer, by: alice}`; reply to key 7; `resolved {ι₁, 41, …}` on ι₁. `U` marks it `resolved`.

**Refused.** `ask {kind: "approve", about: {tool: "x"}}` → `refused(bad_request)`, nothing recorded or shown.

**Not admitted.** Bob, outside `responders`, answers first: `not_admitted {why: not_responder}`; the prompt stays
pending; Alice's response, written next by `U`, resolves it.

**Race.** The Agent's turn is stopped and it writes `withdraw {key: 7}` while Alice's `respond` is on ι₁. The
service reads both in one activation: the `respond` resolves it (handler), the withdrawal finds a settled call and
does nothing. The Agent gets `ok`, and ignores it because its work is gone.

**Withdrawn.** No response yet: the service transfers ι₁ back through ι₁ and answers key 7 `uncertain`. `U` holds
both ends with nothing unread and marks the prompt `withdrawn`.

**Stopped.** `U` sends `stop` at the session's end: pending questions are withdrawn, notices written, every end
given back, `ENDED`, terminate.

**Recovered.** Worker lost after the resolution commit: the next activation writes the reply and `resolved`.

## 8. [now] versus [new]

| Item | [now] | [new] |
|---|---|---|
| decisions | free text; the Agent reads "yes", "ok", … (`packages/agent/src/entelia_agent/harness.py:130`, `tools.py:233-250`) | `choices` and `{choice, note?}`; `bad_answer` |
| approval binding | `about = {tool, input, cut?}` (`protocol.py:114-115`); the Agent's approval holds for its work item and is sent to whatever end `tools[service]` is at send time (`tools.py:160-165`) | `binding`, `operation`, `revision`, `input_digest`, `scope`, `expires`; the asker's checks of §3.5 |
| plan approval | binds tool **names** for the rest of the turn (`tools.py:242-244`) | steps bind binding, operation, revision, scope and an explicit `range`; no open field except `{any: reason}`, a bare `"any"` refused |
| cut input | `about.cut` accepted (`protocol.py:114-115`) | refused: the whole input is sent and shown before `approve` |
| withdrawn questions | kept for the service's life; one Interaction per session (`provider.py:228`) | one Interaction per conversation by default; withdrawn questions end with it |
| one-way notice | none | `notify` → `show` on the parent end |
| approval digest | — | over the request actually sent (README §6) |
| repeat of a pending ask | `uncertain` at once, the answer later under the same key (`record.py:107`) | no reply until resolved or withdrawn |
| answer size | not checked (`__init__.py:90`); kept twice, in the record and the notice | `too_long` above `prompt()` |
| `stop` from a non-parent end | deferred for ever (`__init__.py:112-113`) | stray |
| `describe` | none | §3.4 |
| `not_admitted {why: withdrawn}` | coded (`__init__.py:93`) but unreachable: ι is given back only with nothing unread | removed from the list of notices, or kept as defensive |

## 9. Tests that prove it

**Contract** (most exist in `tests/test_interaction_lifecycle.py`, I-01…I-14):
- the lifecycle and every refusal of §3; a refused ask records nothing;
- the race both ways: answer first (asker gets `ok`), withdrawal first (`uncertain`), response written before the
  withdrawal is read (I-13, line 759);
- a resolution delivered across stop, Worker loss, release and the asker's end returned (I-12, lines 629-650);
- [new] `bad_answer` and `too_long` leave the question pending; a repeat of a pending ask gets one reply only;
- [new] an approval with a wrong `input_digest`, with `cut`, or a plan with a bare `"any"` or a reasonless `{any}` is
  `bad_request`; the asker refuses to send a call whose binding, revision, digest or scope changed after approval,
  or, under a plan, whose request is outside `range`;
- [new] a test presenter that writes `approve` without showing the whole input fails the presenter contract test;
  an Interaction made for one conversation and stopped at its end leaves no withdrawn question behind;
- [new] `notify` is shown once, and a repeat gets the recorded `ok`;
- a Worker lost after every commit (I-07).

**Isolation:**
- *From Part I alone:* an asker written only from Part I asks, withdraws and checks approvals; a **presenter**
  written only from §6.1 replaces `U`.
- *Internals changed, no caller change:* store questions inside the record entries instead of `questions`; the
  asker's and presenter's tests pass unchanged.
- *Independent implementation:* a second Interaction written from Part I passes the same asker and presenter tests.
- *No Registry, Provider or Agent:* an executor with an ask end given at creation and a test presenter.
- *Failure through published answers only:* the asker handles the service's stop, a Worker restart and the
  presenter's loss using §6 only.

---

## Open questions

Settled 26 December and written in above: B1 (plans with an explicit `range`), B2 (expiry by uses and turn; time
later), `notify`, the digest over the request actually sent.

Settled 27 December and written in above: B1 (no open range field except a named `{any: reason}`), B2 (a cut input
is never approved; the whole input is shown first), E2 (an Interaction per conversation by default), the digest
leaving out only the credential reference.

None left.

## Gaps found in the code

1. A repeated `ask` while its question is pending is answered `uncertain` at once (`record.py:107` via
   `__init__.py:126`), and the real answer then comes as a second reply under the same key. An asker that took the
   first reply as final loses the answer.
2. The answer of a response is not size-checked (`__init__.py:90`) and is kept twice (record and notice): a large
   answer can push the state past its bound.
3. A `stop` from any end other than `parent` is deferred for ever (`__init__.py:112-113`) and stays unread.
4. Decisions are read from free text by the Agent (`harness.py:130`): "yes." approves, "yes, but not on prod" does
   not.
5. The Agent's approval is not bound to an endpoint, revision or scope: an approved work item is sent to whatever end
   `tools[service]` holds at send time (`tools.py:160-165`). A plan approval holds by tool name for the turn
   (`tools.py:242-244`).
6. `not_admitted {why: "withdrawn"}` cannot occur (`__init__.py:93`): ι is given back only when nothing is unread
   on it.
