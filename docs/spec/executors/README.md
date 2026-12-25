# The shared contract of the standard executors

**Status: proposal, for approval before any service changes.** Every executor specification in this folder builds on
it. **[now]** is how the code behaves at the commit this branch starts from; **[new]** is proposed. Formal and the
Engine are not changed by anything here.

## 1. Request and answer

- **Request [now]:** `call {key, req}` through the caller's own end; `req.op` names the operation.
- **Answer [now]:** `reply {key, req, out}` on the same channel, matched by end, key and request, in any order. `out` has exactly
  one of `ok`, `refused`, `uncertain`.
- **Repeat [now]:** the same key and request gets the recorded answer. The same key with another request is
  `refused(conflict)`. `release {below}` says which keys the caller will not use again.
- **Authority [now]:** it comes from the end a request arrived through, never from what the request says. An ID, a path or a
  name grants nothing.

## 2. What the three answers promise

| Answer | Promise to the caller |
|---|---|
| `ok` | The operation ended, and this is its result. A failure that the tool itself reported is a result |
| `refused` | This call changed nothing outside, and never will |
| `uncertain` | What happened outside is not known. The service will not try again by itself |

**Four rules follow:**

1. **A tool that ran and failed is `ok`** with the failure inside: a command's exit code [now], an MCP tool's `isError` [new:
   `ok {content, error: true}`].
2. **A caller never turns `uncertain` into `refused`.** An executor whose own answer depends on an uncertain one answers `uncertain`,
   or `ok` with the unknown effect named in it.
3. **`refused` after something was sent needs proof** that nothing happened: the other system said so.
4. **An operation that only reads may answer `refused(unavailable)`** whenever it cannot read, because rule 3 is met without proof.

### Where the code breaks these rules today

| Executor | Today | Proposed |
|---|---|---|
| Workspace | `refused(unavailable)` after a `write` or `delete` that may have landed | `uncertain` for a change; unchanged for a read |
| Every Tool that may repeat a call | `refused(program_error)` after its last attempt, though an attempt may have landed (`idempotent`) | `uncertain`, as `deduplicated` already does |
| MCP | `refused(tool_error)` when the tool ran and said `isError` | `ok {content, error: true}` |
| MCP | `refused(tool_error)` also when the server could not be started | `refused(unavailable)`: true today, wrongly named |
| Model | `refused(backend_error)` for every failure | by kind: rejected → `refused(<kind>)`; lost after sending → `uncertain`, except with a `read` driver |

**Checked and already right:** an MCP server that did its work and died before answering is `uncertain`.

**To check with the Sandbox specification:** a container command whose runtime stops answering is reported `ok` with exit -1.

## 3. What a backend must tell its service [new]

A backend's failure is one of three, and says which. A service maps them and never guesses:

| Backend says | Meaning | Answer |
|---|---|---|
| `NotSent` | Nothing reached the other system | `refused`, or served later by another Worker |
| `Rejected(kind)` | The other system answered that it did nothing | `refused(kind)` |
| `Unknown` | Sent, and no usable answer | `uncertain`; for a pure read, `refused(unavailable)` |

Any other exception counts as `Unknown`. A new backend is tested by making it fail before, during and after its work.

## 4. Effect classes and commits [now]

One executor has one class, the most demanding that any of its operations needs.

| Class | Calls the backend | If the Worker is lost before the result is committed |
|---|---|---|
| `read`, `idempotent` | in the commit that records the result | called again |
| `deduplicated` | the same, with `call_id` as the backend's key | called again while the backend still knows the key; then `uncertain` |
| `nonrepeatable` | after a commit of the intent, once | `uncertain`; never called again |

```
nonrepeatable:  read call → commit intent → reserve in ledger → call backend → commit result and reply
                                         └── Worker lost anywhere here ──→ next Worker: commit `uncertain` and reply
```

`uncertain` is said only of an intent already committed. Formal requires it, and the shared code does it on every path.

## 5. Settling an unknown outcome

**[now]** The holder of the call's channel may ask `check_effect` and `record_resolution`, or make a `resolver`: a channel that
can do only that, for the calls it names, to keep or give away. An unsettled entry is never forgotten. At 64 of them from one
end, the Tool refuses every new effect through that end with `unresolved_effects`.

**The gap.** Only the Agent does this, in code of its own. An ordinary executor that passes `uncertain` on, as rule 2 demands,
loses the call's name. Nobody can settle it, and after 64 such calls the executor can never use that Tool again. This was
reproduced with `examples/compositions/word_count.py`: calls 65 to 70 were all refused
(`tests/test_compositions.py`).

**Proposed: whoever answers `uncertain` keeps the duty until someone takes it over.** One small part in `entelia_std`, used
by the Agent and by everyone else, with no change to the SDK:

- the caller's state keeps each unsettled call: whose it is, its `call_id` and its request's name;
- where the Tool can find out by itself (`reconcile`), the caller asks it to;
- otherwise the caller hands a `resolver` to the one it answers.

**Open question for approval: how a resolver travels.** Refusals and `uncertain` carry no endpoint [now, `programs.md` §2.1]. So either:

- **(a) recommended:** the answer is `ok {unknown: [{call_id, what}], resolvers: [...]}`, which is what the Agent does today; plain
  `uncertain` stays for a Tool's own calls; or
- **(b)** `uncertain` may carry one endpoint. That changes a protocol rule, and Formal would have to be checked first.

**One sentence of `programs.md` §2.2 needs a warning:** "a caller that still wants the effect retries under a new key". That can do the
effect twice, so it may be done only after the first call is settled, or by someone who accepts that.

## 6. Endpoints

- **Lending [now]:** a service that gives access duplicates its own channel and transfers the new end in the commit of its `ok`.
- **Giving back [now]:** the holder transfers the end over itself; the service then holds both ends and closes the channel. An end is
  given back only when no open call uses it.
- **Narrower access is made only by the service itself** (`narrow`, `derive`) [now]. A duplicate carries everything the original
  could do, so an executor never passes a duplicate to someone who should have less.
- **Using and managing are different ends [new]:** operations that end or suspend something for everybody need a management end.
- **An answer about something another caller started needs that caller's end [new]:** otherwise it is `unknown`, as for one that
  never existed.

## 7. Limits

- **Every executor states its largest state [now, `bounds`],** and leaves a request unread while its answer has no room.
- **Every list says when it was cut [new]** and how to go on.
- **An idle executor holds no Worker [now]** and names every outside resource it still keeps [new].

## 8. What every specification in this folder contains

1. **Public contract:** operations, request, result, refusals, authority, and what `uncertain` means for each.
2. **Program design:** the state's fields and invariants; each handler's accept, refuse and defer; each transition's guard, sends,
   commit and postcondition; ends held, lent and given back; rest and termination.
3. **Backend contract:** what a backend guarantees, by section 3's kinds, and its limits.
4. **Worker realization:** the outside call against the commits, with the Worker lost at each point.
5. **Composition:** one use with no Agent.

## 9. What the first three examples showed

`examples/compositions` holds three executors that use the standard services with no Agent: `analyst` (Workspace, Model),
`word_count` (Auth, MCP), `script_runner` (Workspace, Sandbox). Each scenario also runs once for every commit with the Worker lost
right after it. No outside work ran twice, and every outcome was the same or `uncertain`.

- **The execution model held up.** Handlers note what arrived, one transition sends. None of the three needed an SDK feature.
- **All three repeat the same bookkeeping:** `waiting`, `needs`, a table of open requests and a counter for names. A mistake there
  overfills the state or closes a channel too early, and nothing says so when the program is written.
- **Answers are told apart by strings,** and every program must remember the `uncertain` case itself.
- **Section 5's gap** affects every program that uses a `nonrepeatable` Tool.
