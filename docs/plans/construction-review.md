# Construction review: the SDK's declarative API and SEL's programs

**Status:** R1 approved (2026-12-12) with the refinements in §3.1 and §4.1; R2 done (`entelia` `519c05d`). Written
2026-12-11. Basis: `entelia` `5be975b` (SDK), `entelia-sel`
`46746ef`. No code changed by it; one finding reproduced (F1). Nothing here changes Formal, the
Engine or the C9 translation.

## 1. Verdict

The C9 layer is sound: `StandardProgram` and `translate` realize `B_τ[P]`, deferred admission
(P-3), control relations, invariants, refinement and a replaceable schedule. The problem is one and
two levels up:

- the **declarative API** (`Program`, `@handle`, `@transition`) expresses one flat control field
  well, and nothing richer: no product of control components, no per-request machines, no check
  that a rule touches only its part of the state;
- **SEL's `Std`** fixes one construction for every program — a catch-all intake into `work`, one
  generic transition, `accept`/`serve`/`on_reply` hooks, a catch-all `drop`. Each program's control
  lives in `serve` branches, status strings and guard helpers (`next_move`, `session_to_create`,
  `request_to_do`). **No SEL program declares a control field**: every one has a single C9 control
  state, so the SDK's graph checks never see SEL's graphs.

The executions are legal; what is not checked is that they are the intended state machines. One
consequence is a real defect (F1). The fix is a small construction layer in the SDK that compiles
into the existing model, and a split of `Std` into reusable parts. It is not a new framework.

## 2. Findings

| # | Finding | Evidence | Severity |
|---|---|---|---|
| F1 | **Admission does not reserve.** The Agent's `accept` tests `task is None`, but only `serve` sets `task`. Two task calls read in one commit are both admitted; the second is served later and **overwrites the running task**. The first caller is never answered. | Reproduced with `translate` (below). | P0 bug |
| F2 | **Blanket `drop`.** `@handle(bytes)` in `Std` reads every message no other handler takes. A message that is not yet admissible, a duplicate and an invalid one are indistinguishable, and deferral (P-3) is unavailable to every SEL program. `@handle(P.Env)` has no guard: an `env` that is not acceptable is read and ignored, not deferred. | `base.py` `drop`, `take_env` | P0 design |
| F3 | **Replies matched by end and key only.** `_call_of` compares `via` and `key`. The echoed request (C3.4) is never compared with the call's, and no expected-observation contract exists per call; only `on_reply` interprets the result. | `base.py` `_call_of`, `take_reply` | P1 |
| F4 | **External policy in guards.** The Session Provider's guards (`session_to_create` → `waiting_for` → `allowed`) call `authz.allow`, the Worker's policy, at every evaluation. A policy change between `ask` and `create` changes which ends a session waits for and which names its table gets, with no decision recorded. TableGranted is then checked against a different `A(u,c,Λ)`. | `session.py` `allowed` | P1 |
| F5 | **Hidden control.** The Agent's control is a function, `next_move`, of `task`, `waiting`, `action` and owned ends; the Configurator has `phase` but does not declare it; the Session Provider and `U` have per-session and per-request status machines in dicts. None of this is declared, so `R_h`/`R_t` are trivial. | grep: no `control =`, no `source=`/`target=` in SEL | P1 |
| F6 | **One superclass, one graph.** `UserInteraction` inherits `ToolService` and disables `invoke_intent` by overriding it with a method that raises. It needs the keyed record, not the invocation graph. `Registry` threads migration items (`consent`, `detach`, `give`) through the same `work` queue as calls. | `interaction/__init__.py` L40, `registry.py` L301–338 | P2 |
| F7 | **Implicit rule priority.** The first enabled transition, by MRO and declaration order, is taken. SEL relies on it ("a program's own transitions come before these"; `free(g)`), but it is not visible in any graph. | `declarative.py` `transition` | P2 |
| F8 | **One outstanding call per Agent.** `waiting` is a single tag. That is a construction choice, but it is undeclared, and M2-C (subagents, compaction, parallel tools) needs several pending calls keyed by `purpose`. | `agent/__init__.py` | input to M2-C0 |

Not findings, but qualifications of the review:

- Invoking a backend inside a transition is legal for `read`, `idempotent` and `deduplicated`
  Tools: the commit may fail after the effect, and the class makes the repetition safe.
  Non-repeatable Tools already split intent and invocation (H_NR, `runtime.once`). The gap is
  that the class is a flag on one superclass, not a declared graph per class (F6).
- The Configurator is not affected by F1: its `serve` re-tests `phase != "idle"`.
- The Session Provider (`take_input`) and `U` (the ingress record) already reserve at admission.

**F1 reproduction:**

```python
A, B = Endpoint(Init(0), "+"), Endpoint(Init(1), "+")
p = Agent(); msg = lambda t: P.Call(1, {"op": "task", "text": t}).payload()
s = translate(p, View(p.typed_state(AgentState()), {A: msg("first"), B: msg("second")}), x=5, n=1).states[-1]
# task = first, work = [second]
s = translate(p, View(p.typed_state(s), {A: Payload([]), B: Payload([])}), x=6, n=1).states[-1]
# task = second, work = []: "first" was overwritten and is never answered
```

## 3. What the SDK should add (minimal; compiles into `StandardProgram`)

Each item is a declaration the class compiles at definition time into the existing `control`,
`R_h`, `R_t`, `invariant` and `translate` checks. The Engine, the wire format and the C9
translation stay the same.

| # | Addition | Compiles to | Needed by |
|---|---|---|---|
| S1 | **Control components.** `control = ("env", "task")`, the named fields, or `control = projection` (a function). Rules name a `component=` and give `source`/`target` over it. A rule changes no other component unless it lists it (`also=`). | `control(x)` is the tuple; `R_h`/`R_t` are the product edges the rules declare; `_settle` checks per component | Agent, Configurator, Sandbox |
| S2 | **Keyed machines.** `component=keyed("pending", "status")`: one machine per entry of a dict. A rule names the entry it moves, and changes only that entry's status along a declared edge. Adding an entry is a declared edge from "absent". | Same relations, over the map from keys to statuses; checked per entry | Session Provider, `U`, Configurator steps, Tool record |
| S3 | **Fragments with a write scope.** A fragment is a mixin of rules, which already compose through the MRO. New: `writes = ("env", "member")` declares the fields its rules may change. With `checks=True`, `translate` refuses a rule that changes a field outside its fragment's scope. | Checks only; no runtime | Every composite program |
| S4 | **Visible order.** `Program.describe()` lists components, edges, rules in their priority order, and each fragment's scope. `graph()` is extended, not replaced. An explicit `priority=` only if a reference program needs it. | Display | Review, M2-C0 |
| S5 | **View invariants.** `@view_invariant(view, x)` is checked by `translate` on the view after the commit, for example "the ends in `tools` are owned or recorded as given". It is kept apart from the C9 state invariant. | Check at the execution boundary | Agent, Session, Tools |
| S6 | **Trace.** `Commit.rules`: which handler or transition produced each fragment. Also a way to explain why an event was declined (no rule, source, or guard). | Data on `Commit` | Tests, conformance |

### 3.1 Refinements (R1 decision)

- **S1: field components and projections are two mechanisms.** A component that is a state field
  can have its target set by the SDK, as today. A projection, a function of the state, generally
  cannot be inverted, so the SDK never sets it. The program builds the successor state, and the
  SDK checks that `(π(x), π(x'))` is a declared edge. The two are not unified.
- **S2: a rule may move several entries.** Session end, Configurator failure cleanup and Agent Stop
  move many pending entries in one commit. A rule declares the edges it may take. The check
  compares the entries before and after the rule: every entry that changed status, appeared or
  disappeared took a declared edge. There is no limit of one entry per rule.
- **S3: explicit composition.** A program lists its fragments (`fragments = (Caller, Intake,
  Environment, …)`) in an order that is its rule priority. The SDK builds the rules from that list,
  not from the MRO. Changing base classes alone cannot reorder or add rules, and `describe()`
  shows the list.
- **S5: what a view invariant means.** It is a condition on the observation a commit was built on
  and on the execution built from it: the LocalView before the commit and the steps the commit
  makes. It says nothing about the current global state: other executors' states, messages that
  arrived after the observation, or external backends. `sdk.md` states this limit with S5.
- **Method:** construct the Session Provider, the Configurator and the Agent with the present API
  first. Extract into the SDK only what the present C9 API cannot express cleanly. S1–S6 are the
  expected extractions, not a commitment to build all six.

Not added: a workflow engine, an actor framework, hierarchical states, a DSL, `await`-style
effects. Two reference programs decide what is actually needed: `examples/python/orders.py`
(simple, unchanged) and a composite one — the Session Provider (S2 and S3), then the Agent (S1 and
S3). An item no reference needs is dropped.

## 4. What SEL should change

1. **Split `Std` into parts a program composes**, each a fragment (S3) with its own contract:
   - *Caller* (SEL3): `ctr`, `calls`, `send_call`. A reply is consumed only if it matches an
     outstanding call by end and key, its echoed request equals the call's, and the call's declared
     `expect` admits the result's shape. A reply that matches no call is a duplicate or invalid, and
     is handled as such (F3).
   - *Server intake*: a call becomes a job; refusals are answered.
   - *Environment* (C6.1, SEL5.4): an `env` is admitted only when acceptable; otherwise it is
     deferred, not read (F2).
   - *Keyed record*: repeated calls and conflicts (SEL4 T1–T3; the registry's and provider's
     records).
   - *Tool by effect class*: one keyed record and one observation intake, shared; each class adds
     only its own edges (read, idempotent and deduplicated: `absent → done` in the serving commit;
     non-repeatable: `absent → intent → done | uncertain`). Not four implementations. `UserInteraction`
     uses the keyed record and its own prompt graph, not `ToolService` (F6).
2. **No blanket drop.** A program reads what it admits. A message that is not yet admissible stays
   (P-3). A malformed message, or a reply without an outstanding call, is read by an explicit
   `invalid` handler that counts it. Whether deferred messages need a bound on a channel is checked
   on the references.
3. **Admission reserves (F1).** A handler that admits a request records the reservation in the same
   step: the Agent's task is `accepted` at intake; a second task is refused `busy`.
4. **Decisions are recorded (F4).** The Session Provider evaluates `A(u,c,Λ)` once, at intake, and
   records the allowed services in the pending session. Later steps read that record, never the
   policy. The same applies wherever an external decision justifies several commits. Recording the
   decision does not by itself give TableGranted. SEL7.2 evaluates `Prov_Session` on the view at
   the spawn, so the construction must state how the recorded decision relates to that view.
   `Allow` is an external hypothesis (C3.7) that is fixed for the session's construction: the
   decision is the policy's answer at intake, assumed stable until the spawn. Alternatively, the
   spawn commit re-checks the recorded names against the policy and refuses on any difference.
   Which of the two is chosen is stated in the Session Provider's construction (R4) and in the
   conformance status (R5).
5. **Each program declares its graph**, using components and keyed machines where its structure
   has them and a single state where it does not (§5).

## 5. The standard executors as constructions

For each executor: control projection; admitted events (H); transitions (T); rest; invariants;
external hypotheses. "One state" means no control component is warranted.

| Executor | Control projection | H (observations) | T (operations) | Rest | Invariants / hypotheses |
|---|---|---|---|---|---|
| Registry | one state; keyed migrations `μ → offered/consented/moved` | calls (lookup, resolve, list, register, …), `member`, `leave`, `offer`, `consent`, `moved` | answer, dup/xfer ends, member bookkeeping, migration steps | rests | entries owned; admins ⊆ owned; record monotone |
| Provider | one state; keyed record | `prov` calls | check policy (recorded decision), spawn, handover, answer | rests | Ok-policy (C4.1); record monotone |
| Configurator | `phase ∈ idle/running/failing/done/failed` × keyed steps `waiting/sent/done/failed` | `run`, `status`, step replies | send step, fail, drain, answer run | rests | sent ⇒ outstanding call; failing ⇒ no new sends |
| Session Provider | keyed sessions `requested → asked → binding → created / denied` | external `createSession` (authenticated, decision recorded), replies | ask, bind, spawn R and U, deliver env, move admin end, leave | released (K4) | TableGranted, AdminInitial on the recorded `A`; identity, policy: external hypotheses |
| User Session | keyed requests `accepted → deriving → ready → dispatched → done`; keyed prompts `pending → resolved` | external inputs (BoundAuthorized), replies, `prompt` | derive, dispatch, respond, expose | released | I0–I4; principal fixed |
| Agent | product of subgraphs (agent.md, M2-C0): environment, discovery, context, reasoning, invocation, delegation, ending | task, replies by `purpose`, `env`, `stop` | lookup, provision, infer, invoke, finish | rests while waiting | no inference before `InitReady`; pending keyed; uncertain never retried silently |
| Model | read Tool: one state + record | `infer` calls | invoke backend, answer | rests | read class; target resolved by the Worker, no fallback |
| Workspace | idempotent Tool; keyed scopes | calls, scope derivation | invoke storage, issue ends | rests | scopes narrow only; storage identity (gate 42) |
| Sandbox | `binding: unbound → bound` × non-repeatable record `intent → done/uncertain` | `bind`, `run`, Workspace replies | attach, invoke once, answer | rests | H_NR; one bind |
| MCP | connection component (M2-C4) × record | calls, `tools/list` | connect, discover, invoke | rests | effect class by server contract |
| Auth | idempotent Tool; keyed bindings | calls | bind, derive, answer | rests | a binding's principal fixed |
| Interaction | keyed prompts `pending → resolved` | `ask` calls, `respond` through ι | dup ι, send prompt, answer | rests | ι never reused; answered once |

The Agent and the persistent services (Sandbox runtimes, MCP connections, Workspace storage) are
the substantial witnesses of composition. The registry, provider and Tools should stay small.

## 6. Proposed order

| Step | Work |
|---|---|
| R1 | This review, decided. |
| R2 | SDK S1–S6 on two references: the Session Provider and `orders.py`. Keep only what they need. Tests in `sdk/python/tests`. |
| R3 | SEL `Std` split (§4.1), no blanket drop, the F1 and F4 fixes, with tests (F1's reproduction becomes one). |
| R4 | Declared graphs for Registry, Provider, Configurator, Session Provider, `U`, and the Tools (§5). |
| R5 | Conformance D–H, checked on the declared graphs. D (TableGranted) and F (contract checkers) depend on the Session and Tool constructions; doing them before R4 would mean writing them twice. |
| R6 | M2-C0 `docs/spec/agent.md` in the R2 vocabulary, then M2-C1–C5. |

WorkerPackage and the backend contract (steps 1–4) stand as committed. Step 5 (D–H) moves after R4.
The General Agent is not built on the present `Std`.
