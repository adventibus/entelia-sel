"""State changes shared by handlers and state functions (agent.md II.5.10): making and releasing bindings, sources and
their generations, tool registration, the transcript's events, a work's result, unsettled entries, the stop rules.

Each changes the state only: none sends, transfers, closes or commits."""

from __future__ import annotations

from typing import Any

from entelia.raw import Endpoint
from entelia_std import bounds
from entelia_std import protocol as P

from . import harness as H
from .state import AgentState, Binding, Notice, Phase, SandboxUse, Source, ToolRec, Unsettled

BASIC = ("model", "workspace", "archive", "registry", "interaction", "auth", "sandbox")


# ---- sources (II.3.4) -----------------------------------------------------------------------------------------------


def invalidate(s: AgentState, name: str, supplier: int | None = None, required: bool = False) -> None:
    """``gen + 1``: an answer for an older generation never matches again."""
    x = s.sources.get(name)
    if x is None:
        s.sources[name] = Source(gen=1, supplier=supplier, required=required)
        return
    x.gen, x.failed, x.cursor = x.gen + 1, None, None
    if supplier is not None:
        x.supplier = supplier


def stale(s: AgentState, name: str) -> bool:
    x = s.sources.get(name)
    return x is not None and x.held != x.gen


def due(s: AgentState, name: str) -> bool:
    x = s.sources.get(name)
    return x is not None and x.held != x.gen and x.asked != x.gen


def drop_source(s: AgentState, name: str) -> None:
    s.sources.pop(name, None)


# ---- bindings (II.5.10) ---------------------------------------------------------------------------------------------


def role_of(s: AgentState, name: str) -> str:
    """A session target's ``tools.<name>`` as a role (I.4.7): the basic roles by name, a provider as
    ``provider:<name>``, a listing source (an MCP server, or a description carrying a listing rule) as
    ``listing:<name>``, and any other service as ``service:<name>``, whose tool entries are its published
    ``describe.offer`` (I.4.5), else the offer or operations its description ``descs.<name>`` carries."""
    desc = s.descs.get(name) if isinstance(s.descs.get(name), dict) else {}
    kind = desc.get("kind")
    if name == "ui" or kind == "interaction":
        return "interaction"
    if kind in ("agents", "provider"):                  # before the basic names: ``sandbox`` may be a Sandbox provider
        return f"provider:{name}"
    if name in BASIC:
        return name
    if ":" in name:
        return name
    if kind == "mcp" or desc.get("interface") == "mcp" or name == "mcp" or isinstance(desc.get("listing"), dict):
        return f"listing:{name}"
    return f"service:{name}"


def bind(s: AgentState, role: str, end: Endpoint | None, status: str = "ACTIVE", **kw: Any) -> int:
    """A new binding for ``role``, with everything that depends on it (I.7): the old one released."""
    old = s.active_bindings.get(role)
    if old is not None:
        release(s, old)
    bid, s.next_binding = s.next_binding, s.next_binding + 1
    s.held[bid] = Binding(role, status, end, **kw)
    s.active_bindings[role] = bid
    if status == "ACTIVE":
        made(s, bid)
    if old is not None:
        switched(s, role, old, bid)
    return bid


def made(s: AgentState, bid: int) -> None:
    """A binding's end is held: its sources made anew."""
    b = s.held[bid]
    if b.role in ("model", "workspace", "sandbox", "auth") or b.role.startswith(("listing:", "service:")):
        invalidate(s, f"describe:{bid}", bid, required=b.role == "model")
    if b.role.startswith("listing:"):
        invalidate(s, f"list:{bid}", bid)
    if b.role == "workspace":
        invalidate(s, "instr.project", bid)
        invalidate(s, "skills.index", bid)
    if b.role == "registry":
        invalidate(s, "registry.list", bid)
    if b.role == "interaction":
        register(s, bid, "interaction", [H.ask_entry(s)], "interaction")
    if b.role == "sandbox":
        b.sandbox = SandboxUse(s.active_bindings.get("workspace") if b.owned else None, "NONE" if b.owned else "BOUND")


def release(s: AgentState, bid: int) -> None:
    """The binding leaves ``active_bindings`` and its tools are hidden; its end goes back once invariant 6 holds (U8)."""
    b = s.held.get(bid)
    if b is None:
        return
    if s.active_bindings.get(b.role) == bid:
        del s.active_bindings[b.role]
    if b.status in ("WANTED", "ASKED", "FAILED"):
        b.status = "RELEASING"
        if b.end is None and not any(p.binding == bid for p in s.pending.values()):
            del s.held[bid]
    elif b.status == "ACTIVE":
        b.status = "DISPOSE_DUE" if b.owned else "RELEASING"
    for t in s.tool_table.values():
        if t.binding == bid and t.hidden is None:
            t.hidden = "released"
    for u in s.unsettled:
        if u.binding == bid and u.end is None and not u.given and not u.end_refused and not u.asked_end:
            u.end_due = True
    for name in [n for n, x in s.sources.items() if x.supplier == bid]:
        drop_source(s, name)


def switched(s: AgentState, role: str, old: int, new: int) -> None:
    """The rest of I.7's list for a role that got a new end."""
    for o in s.offers.values():
        if o.follows == role:
            o.stale = new
            for n in o.tools:
                if n in s.tool_table:
                    s.tool_table[n].hidden = "stale"
            s.notices.append(Notice(o.via, {"p": "stale", "source": o.source, "role": role, "binding": H.binding_name(s, new)}))
    for f in s.files_read.values():
        if f.get("binding") == old:
            f["stale"] = True
    gone = H.binding_name(s, old)
    s.approvals = [a for a in s.approvals if a.binding != gone]
    for name, w in list(s.work.items()):
        if w.binding == old and w.status not in ("SENT", "OWN"):
            result(s, name, P.refused("tool_changed"))
    if role == "auth":
        s.credentials = {}
    if role == "workspace":
        s.working_dir = ""
        for n in sorted(s.skill_index):
            s.skill_notes.append(f"{n} (dropped)")
        s.skill_index, s.located, s.project = {}, {}, []
        for c in s.helpers.values():
            if c.ws == old and c.status not in ("ENDED", "GIVEN_UP"):
                c.close_due = True
        sb = H.active_id(s, "sandbox")
        if sb is not None and s.held[sb].owned:
            release(s, sb)
            bid, s.next_binding = s.next_binding, s.next_binding + 1
            s.held[bid] = Binding("sandbox", "WANTED", None, owned=True, name="std.sandbox")
            s.active_bindings["sandbox"] = bid


def gone_binding(s: AgentState, bid: int) -> None:
    """A binding whose end went back: removed, with the tools of it."""
    s.held.pop(bid, None)
    for n in [n for n, t in s.tool_table.items() if t.binding == bid]:
        del s.tool_table[n]
    for k in [k for k, o in s.offers.items() if o.binding == bid]:
        del s.offers[k]


# ---- tools ----------------------------------------------------------------------------------------------------------


def register(s: AgentState, bid: int, prefix: str | None, entries: list, source: str) -> None:
    """Entries of a published offer or a listing for binding ``bid``, under ``<prefix>__<name>`` (offers: as named).
    A reserved name (E4), a name held by another source, a bad entry, or one past the tool limit is not registered and is
    listed in ``inspect``. Tools of this binding and source that are no longer listed go."""
    keep = set()
    for e in entries:
        why = H.entry_error(e)
        name = f"{prefix}__{e['name']}" if prefix and isinstance(e, dict) and isinstance(e.get("name"), str) else \
            e.get("name") if isinstance(e, dict) else None
        if not isinstance(name, str) or not H.NAME.match(name):
            continue
        if why is not None:
            s.excluded[name] = f"bad_contract: {why}"
            continue
        if H.reserved(name):
            s.excluded[name] = "reserved_name"
            continue
        held = s.tool_table.get(name)
        if held is not None and (held.binding != bid and held.binding is not None and held.binding in s.held
                                 and s.held[held.binding].status == "ACTIVE" or held.source != source):
            s.excluded[name] = "name_taken"
            continue
        if held is None and len(s.tool_table) >= H.limits(s)["tools"]:
            s.excluded[name] = "too_many_tools"
            continue
        entry = {**e, "name": name}
        if held is None:
            s.tool_table[name] = ToolRec(entry, bid, source)
        elif held.entry != entry or held.binding != bid or held.hidden is not None:
            held.entry, held.binding, held.rev, held.hidden = entry, bid, held.rev + 1, None
        s.excluded.pop(name, None)
        keep.add(name)
    for n in [n for n, t in s.tool_table.items() if t.source == source and n not in keep]:
        del s.tool_table[n]


# ---- the transcript -------------------------------------------------------------------------------------------------


def tell(s: AgentState, kind: str, **fields: Any) -> dict:
    """A new event, archived when the archive is on."""
    if kind == "result":
        fields["content"] = H.clip(fields["content"], bounds.answer() // 4)
    e = {"seq": s.next_seq, "kind": kind, **fields, "arch": "new" if H.archiving(s) else "none"}
    s.events.append(e)
    s.next_seq += 1
    return e


def result(s: AgentState, name: str, out: dict, error: bool = False) -> None:
    """The work ends with ``out``, an event with its call; ``late`` if its turn is over."""
    w = s.work.pop(name)
    if P.is_answer(out) and P.outcome(out) == "uncertain":
        out = {"uncertain": H.UNCERTAIN_NOTE}
    late = s.turn is None or s.turn.seq != w.turn or s.turn.end is not None or w.status == "LATE"
    tell(s, "result", cid=w.cid, content=out, **({"error": True} if error else {}), **({"late": True} if late else {}))
    if s.plan is not None and s.plan.work == name:
        s.plan = None


def unsettle(s: AgentState, bid: int, what: dict, digest: str, input_digest: str, call_id: str | None, scope: Any) -> Unsettled:
    """An ``uncertain`` answer kept (I.6.3); ``reconcile`` asked where the binding's describe offers it."""
    u = Unsettled(bid, what, digest, input_digest, call_id=call_id, scope=scope)
    b = s.held.get(bid)
    if call_id and H.effects_of(s, bid).get("reconcile") is True:
        u.next = "RECONCILE"
    if b is None or b.status != "ACTIVE" or s.closer is not None:
        u.end_due = call_id is not None and b is not None and b.end is not None
    s.unsettled.append(u)
    return u


def settle(s: AgentState, u: Unsettled) -> None:
    s.unsettled.remove(u)
    if u.call_id:
        s.settled = [*s.settled, u.call_id][-64:]


def what_of(tool: str, req: dict) -> dict:
    return {"tool": tool, "op": req.get("op"), "request": H.clip(req, 500)}


# ---- the stop rules (II.5.12) ---------------------------------------------------------------------------------------


def stop_rules(s: AgentState) -> bool:
    """Records what a ``stop`` does (II.5.29): the states named act on it. Whether a turn or refresh was running."""
    if s.closer is not None or s.phase is Phase.ENDED:
        return False
    if s.refresh is not None and s.turn is None:
        s.refresh.stopped = True
        return True
    t = s.turn
    if t is None or t.end is not None:
        return False
    t.stopped = True
    if s.inference is not None:
        s.inference.obsolete = True
    if any(w.turn == t.seq for w in s.work.values()):                 # a turn with open work: ACT and its states
        stop_work(s, t.seq)
    return True


def stop_work(s: AgentState, seq: int) -> None:
    """Unsent work refused ``stopped``, its questions to ``withdrawals``; started commands of the turn due; helpers
    working for it ``stop_due``. Sent and late calls stay and are answered later (I.8.3)."""
    for name, w in list(s.work.items()):
        if w.turn != seq:
            continue
        mine = [k for k, p in s.pending.items() if p.work == name]
        if w.status not in ("SENT", "LATE") and not (w.status == "OWN" and any(s.pending[k].purpose == "helper" for k in mine)):
            for k in mine:
                if s.pending[k].purpose in ("approve", "plan", "authorize") and k not in s.withdrawals:
                    s.withdrawals.append(k)
            result(s, name, P.refused("stopped"))
    s.plan = None
    for x in s.started:
        if x.turn == seq:
            x.due = True
    for c in s.helpers.values():
        if c.task is not None and c.status == "WORKING":
            c.stop_due = True
