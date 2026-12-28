"""Pure functions of the Agent's committed state (agent.md Part II): settings and limits, the feature conditions
(II.3.6), tool entries and listings (I.4.3, I.4.4), the request a call sends, digests, approvals and plans (I.6.2),
the room for unknown effects (II.3.2), the Model's input (II.5.13), the transcript and its archive, ``inspect``.

Nothing here sends, commits or reads time: state functions and handlers call these and act on what they return."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
from typing import Any

from entelia_std import bounds, decimals, jcs
from entelia_std import protocol as P
from entelia_std import stream

from .state import TIMING, AgentState, Approval, Binding, Sent, ToolRec, Unsettled, Work

# ---- settings (I.9; README §8a: reference-implementation policy defaults, committed at creation) -------------------

LIMITS = {
    "turn_tool_calls": 32, "turn_inferences": 40, "parallel_calls": 4, "inbox": 8, "unknown": 64, "helpers": 2,
    "depth": 1, "offers": 16, "tools": 128, "sources": 64, "skills_listed": 64, "skills_loaded": 8, "ends": 64,
    "disabled_skills": 64, "plan_steps": 20, "message_chars": 16000, "result_chars": 4000, "request_chars": 64000,
    "output_chars": 8000, "summary_chars": 4000, "keep_chars": 8000, "context_chars": 24000, "files_kept": 256,
    "skill_chars": 16000, "waits": 2, "resolver_max_ms": 3_600_000,
}
# I.3.3: how a binding passes to helpers: nothing (default), a duplicate, or a narrower end the service makes
DELEGATION_SCHEMA = {"anyOf": [{"enum": ["none", "same"]},
                               {"type": "object", "additionalProperties": False, "required": ["narrow"],
                                "properties": {"narrow": {"type": "object", "additionalProperties": False, "required": ["op"],
                                                          "properties": {"op": {"type": "string"}, "fields": {"type": "object"}}}}}]}
def delegation_ok(d: Any) -> bool:
    """``d`` is a ``delegation`` (``DELEGATION_SCHEMA``)."""
    if d in ("none", "same"):
        return True
    n = d.get("narrow") if isinstance(d, dict) and set(d) == {"narrow"} else None
    return isinstance(n, dict) and isinstance(n.get("op"), str) and set(n) <= {"op", "fields"} \
        and isinstance(n.get("fields", {}), dict)


def same_refusal(role: str, rule: Any = None, entries: Any = (), describe: Any = None, delivery: bool = False) -> str | None:
    """Why ``same`` (I.3.3: a helper gets a duplicate) does not hold for a binding of ``role``, or None. At bind, from
    what the binding says: only a Model, a listing or an offer may be duplicated (every other role carries a scope, a
    credential, or the parent's own authority: its Workspace, Sandbox, Auth, Interaction, Registry, Providers), and none
    of its tool entries (its ``rule``, its offer's ``entries``) puts a credential reference on a call. At each delivery
    the same again over the entries as they stand, and for a listing its source's published ``describe`` says every end
    carries the same rights (``ends: "open"``): a duplicate of a ``bound`` end carries nothing."""
    if role == "model":
        return None
    if not role.startswith(("listing:", "offer:")):
        return "not_duplicable"
    if isinstance(rule, dict) and rule.get("credential") is not None \
            or any(isinstance(e, dict) and e.get("credential") is not None for e in entries or ()):
        return "credential"
    if delivery and role.startswith("listing:") and (describe or {}).get("ends") != "open":
        return "not_open"
    return None


FEATURES = {"workspace": True, "instructions": True, "skills": True, "tools": True, "listings": True, "sandbox": True,
            "helpers": True, "relay": False, "archive": True, "compaction": True, "model": True}
UNKNOWN_MAX = 64                            # unsettled entries plus reserved calls (I.6.3)
CHARS_PER_TOKEN = 3


def ceilings() -> dict:
    return {"turn_tool_calls": 256, "turn_inferences": 256, "parallel_calls": 8, "inbox": 32, "unknown": UNKNOWN_MAX,
            "helpers": 8, "depth": 4, "offers": 16, "tools": 128, "sources": 64, "skills_listed": 256, "skills_loaded": 16,
            "ends": 64, "disabled_skills": 64, "plan_steps": 20, "message_chars": bounds.result() // 4,
            "result_chars": bounds.answer(), "request_chars": 2 * bounds.result(), "output_chars": bounds.result(),
            "summary_chars": bounds.answer(), "keep_chars": bounds.result(), "context_chars": 2 * bounds.result(),
            "files_kept": 256, "skill_chars": bounds.answer(), "waits": 4, "resolver_max_ms": 86_400_000}


def limits(s: AgentState) -> dict:
    own, most = s.limits if isinstance(s.limits, dict) else {}, ceilings()
    out = {k: min(own[k] if type(own.get(k)) is int and own[k] >= 0 else v, most[k]) for k, v in LIMITS.items()}
    out["waits"] = max(1, out["waits"])                 # a due always gets a wake-up (II.5.3)
    return out


def features(s: AgentState) -> dict:
    own = s.features if isinstance(s.features, dict) else {}
    return {k: own[k] if isinstance(own.get(k), bool) else v for k, v in FEATURES.items()} | {"model": True}


def timing(s: AgentState) -> dict:
    """The timed settings in force (I.9): the creator's value of each, ``None`` (off) if it says ``null``, else the
    default."""
    own = s.timing if isinstance(s.timing, dict) else {}

    def setting(k: str) -> Any:
        v = own.get(k, TIMING[k])
        if v is None:
            return None
        if k == "close_waits_ms":
            return list(v) if isinstance(v, list) and v and all(type(w) is int and w > 0 for w in v) else TIMING[k]
        return v if type(v) is int and v > 0 else TIMING[k]
    return {k: setting(k) for k in TIMING}


def admin_mode(s: AgentState) -> str:
    return "separate" if s.admin == "separate" else "owner" if s.admin in (True, "owner") else "none"


# ---- bindings and the feature conditions (II.3.6) -----------------------------------------------------------------


def active(s: AgentState, role: str) -> Binding | None:
    """The role's current binding, if its end is held."""
    bid = s.active_bindings.get(role)
    b = s.held.get(bid) if bid is not None else None
    return b if b is not None and b.status == "ACTIVE" else None


def active_id(s: AgentState, role: str) -> int | None:
    bid = s.active_bindings.get(role)
    return bid if active(s, role) is not None else None


def provider_of(s: AgentState, kind: str) -> str | None:
    """The role of a ``provider:<name>`` binding (bound, or to be looked up) that makes ``kind``: by its description."""
    for role in sorted({*s.active_bindings, *(f"provider:{n}" for n in s.services)}):
        if not role.startswith("provider:"):
            continue
        name = role.removeprefix("provider:")
        desc = s.services.get(name) or s.descs.get(name) or {}
        if desc.get("kind") == kind or desc.get("kind") == "provider" and name == kind or kind == "agents" and name == "agents":
            return role
    return None


# Kinds and names a Registry entry may have that are bound under their own role, never as a described service.
OWN_ROLES = ("model", "workspace", "archive", "registry", "interaction", "auth", "sandbox", "ui", "mcp", "agents", "provider")


def described_ops(name: str, desc: Any) -> dict | None:
    """A Registry candidate (I.1.1 ``tools``): an entry whose description declares its operations and that is no basic
    role, provider or listing. Its operations, as kept: ``{op: {description, input_schema}}``."""
    if not isinstance(desc, dict) or name in OWN_ROLES or desc.get("kind") in OWN_ROLES or desc.get("interface") == "mcp" \
            or isinstance(desc.get("listing"), dict) or not NAME.match(name):
        return None
    ops = desc.get("operations")
    if not isinstance(ops, dict) or not ops:
        return None
    return {op: {"description": str(spec.get("description", ""))[:1024], "input_schema": spec.get("input_schema")}
            for op, spec in sorted(ops.items())[:32] if isinstance(op, str) and NAME.match(op) and isinstance(spec, dict)}


def described_offer(ops: dict, described: dict) -> list[dict]:
    """The tool entries of a Registry candidate's declared operations (I.4.5: the document its description carries),
    each with the revision its ``describe`` gives (an operation its ``describe`` does not list is not offered)."""
    revisions = described.get("ops") if isinstance(described.get("ops"), dict) else {}
    out = []
    for op, spec in sorted(ops.items()):
        rev = (revisions.get(op) or {}).get("revision") if isinstance(revisions.get(op), dict) else None
        if rev is None:
            continue
        schema = spec.get("input_schema") if isinstance(spec.get("input_schema"), dict) else {"type": "object"}
        out.append({"name": op, "description": spec.get("description", ""), "operation": op, "input_schema": schema,
                    "answer": "result", "revision": rev})
    return out


def sandbox_provider(s: AgentState) -> str | None:
    return provider_of(s, "sandbox")


def agent_provider(s: AgentState) -> str | None:
    return provider_of(s, "agents")


def skills_on(s: AgentState) -> bool:
    return features(s)["skills"] and active(s, "workspace") is not None and bool(s.skills)


def project_on(s: AgentState) -> bool:
    return features(s)["instructions"] and active(s, "workspace") is not None


def sandbox_on(s: AgentState) -> bool:
    return features(s)["sandbox"] and (active(s, "sandbox") is not None or sandbox_provider(s) is not None)


def helpers_on(s: AgentState) -> bool:
    return features(s)["helpers"] and agent_provider(s) is not None and limits(s)["depth"] > 0


def relay_on(s: AgentState) -> bool:
    return helpers_on(s) and features(s)["relay"] and active(s, "interaction") is not None


def archive_on(s: AgentState) -> bool:
    return features(s)["archive"] and active(s, "archive") is not None and bool(s.home)


def archiving(s: AgentState) -> bool:
    """With the archive on and a home, events are written before anything of them is dropped."""
    return features(s)["archive"] and bool(s.home) and ("archive" in s.active_bindings or bool(s.lookups.get("archive")))


def compact_on(s: AgentState) -> bool:
    return features(s)["compaction"] and (s.turn is None or not s.turn.compact_failed)


def role_on(s: AgentState, role: str) -> bool:
    """Whether the feature a role serves is on (its tools are shown only then)."""
    f = features(s)
    if role == "workspace":
        return f["workspace"]
    if role == "sandbox":
        return f["sandbox"]
    if role.startswith("listing:"):
        return f["listings"]
    if role.startswith("offer:") or role == "registry":
        return f["tools"]
    return True


def role_prefix(s: AgentState, role: str) -> str:
    if role.startswith("listing:"):
        rule = rule_of(s, role)
        return rule.get("prefix") if isinstance(rule.get("prefix"), str) and rule.get("prefix") else role.removeprefix("listing:")
    return role.split(":", 1)[-1]


def rule_of(s: AgentState, role: str) -> dict:
    bid = s.active_bindings.get(role)
    b = s.held.get(bid) if bid is not None else None
    return (b.rule if b is not None and isinstance(b.rule, dict) else None) or {}


def binding_name(s: AgentState, bid: int | None) -> str:
    """``"<role>#<id>"``: the name approvals bind to (I.6.2)."""
    return "agent" if bid is None else f"{s.held[bid].role}#{bid}" if bid in s.held else f"?#{bid}"


# ---- tool entries (I.4.3) ---------------------------------------------------------------------------------------

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SKILL_LOAD = "skill__load"
OWN_PREFIX = "agent__"
AGENT_TOOLS = ("agent__task", "agent__start", "agent__message", "agent__steer", "agent__inspect", "agent__stop", "agent__close")
PLAN_TOOL = "agent__plan"


def reserved(name: str) -> bool:
    return name.startswith(OWN_PREFIX) or name == SKILL_LOAD


def entry_error(e: Any) -> str | None:
    """Why ``e`` is not a ``ToolEntry`` (``bad_contract: <field>``), or None."""
    if not isinstance(e, dict):
        return "entry"
    if not isinstance(e.get("name"), str) or not NAME.match(e["name"]):
        return "name"
    if not isinstance(e.get("description", ""), str) or len(e.get("description", "")) > 2048:
        return "description"
    if not isinstance(e.get("operation"), str) or not e["operation"]:
        return "operation"
    if not isinstance(e.get("input_schema"), dict) or e["input_schema"].get("type") != "object":
        return "input_schema"
    if e.get("answer", "result") not in ("result", "content"):
        return "answer"
    for f, t in (("fixed", dict), ("input_field", str), ("paths", list), ("credential", dict), ("revision", str),
                 ("expect_field", str), ("any_fields", dict), ("effect_group", str), ("stop", dict)):
        if f in e and not isinstance(e[f], t):
            return f
    cred = e.get("credential")
    if cred is not None and not (isinstance(cred.get("resource"), str) and isinstance(cred.get("field"), str)):
        return "credential"
    if "any_fields" in e and not all(isinstance(v, str) and v.strip() for v in e["any_fields"].values()):
        return "any_fields"
    if e.get("files", "none") not in ("none", "changes"):
        return "files"
    return None


def from_listing(rule: dict, item: Any) -> dict | None:
    """A listed item as a ``ToolEntry`` by the listing rule (I.4.4), with the listed name; None if unusable."""
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        return None
    e = {"name": item["name"], "description": str(item.get("description", ""))[:2048],
         "operation": rule.get("operation", "invoke"),
         "input_schema": item["input_schema"] if isinstance(item.get("input_schema"), dict) and item["input_schema"].get("type") == "object"
         else {"type": "object"},
         "fixed": {rule.get("name_field", "operation"): item["name"]}, "answer": rule.get("answer", "content")}
    for f in ("input_field", "credential", "expect_field"):
        if f in rule:
            e[f] = rule[f]
    if isinstance(item.get("digest"), str):
        e["revision"] = item["digest"]
    return e


def ask_entry(s: AgentState) -> dict:
    """The Model's own questions to the user, through the ``interaction`` binding (I.2.2), as an entry of data: Interaction
    publishes no offer, so the Agent registers this one. ``kind`` is fixed: never the Model's word (interaction.md §4.1)."""
    conv = stream.conversation_of(s.stream)
    return {"name": "ask", "description": "Ask the user a question in words and wait for the answer.", "operation": "ask",
            "input_schema": {"type": "object", "required": ["question"], "additionalProperties": False,
                             "properties": {"question": {"type": "string"}}},
            "fixed": {"kind": "question", **({"conversation": conv} if conv else {})}, "answer": "result"}


def tool_revision(t: ToolRec) -> str:
    """The revision the Agent shows and binds approvals to: ``"<entry.revision or ->/<n>"`` (I.4.3)."""
    return f"{t.entry.get('revision') or '-'}/{t.rev}"


def visible(s: AgentState) -> dict[str, ToolRec]:
    """The tools the next inference shows: registered, not hidden, of an active binding whose feature is on, and within
    ``allow``."""
    out = {}
    for n, t in sorted(s.tool_table.items()):
        if t.hidden is not None or t.binding is None:
            continue
        b = s.held.get(t.binding)
        if b is None or b.status != "ACTIVE" or s.active_bindings.get(b.role) != t.binding or not role_on(s, b.role):
            continue
        if s.allow is not None and n not in s.allow:
            continue
        out[n] = t
    return out


def needs_approval(s: AgentState, tool: str) -> bool:
    return any(isinstance(p, str) and (p == tool or p.endswith("*") and tool.startswith(p[:-1])) for p in s.approval)


def own_tools(s: AgentState) -> list[dict]:
    """The Agent's own tools, last (II.5.13 step 3)."""
    out = []
    if skills_on(s) and s.skill_index:
        out.append({"name": SKILL_LOAD, "description": "Load a Skill's full instructions by its name.",
                    "input_schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}})
    if helpers_on(s):
        text = {"type": "string"}
        h = {"type": "object", "required": ["helper"], "properties": {"helper": text}}
        out += [
            {"name": "agent__task", "description": "Give a self-contained task to a new helper Agent and wait for its answer. "
             "It works inside `prefix` of your workspace (read-only unless `write`), with only the tools `allow` names.",
             "input_schema": {"type": "object", "required": ["text"], "properties": {
                 "text": text, "input": {"type": "object"}, "allow": {"type": "array", "items": text}, "prefix": text,
                 "write": {"type": "boolean"}}}},
            {"name": "agent__start", "description": "Start a long-lived helper Agent; answers its name.",
             "input_schema": {"type": "object", "properties": {"allow": {"type": "array", "items": text}, "prefix": text,
                                                               "write": {"type": "boolean"}}}},
            {"name": "agent__message", "description": "Send a message to a helper and wait for its answer.",
             "input_schema": {"type": "object", "required": ["helper", "text"], "properties": {
                 "helper": text, "text": text, "input": {"type": "object"}}}},
            {"name": "agent__steer", "description": "Guide a helper's current work.",
             "input_schema": {"type": "object", "required": ["helper", "text"], "properties": {
                 "helper": text, "text": text, "apply": {"type": "string", "enum": ["now", "next"]}}}},
            {"name": "agent__inspect", "description": "A helper's progress.", "input_schema": h},
            {"name": "agent__stop", "description": "Stop a helper's current work.", "input_schema": h},
            {"name": "agent__close", "description": "Close a helper.", "input_schema": h}]
    if active(s, "interaction") is not None and any(needs_approval(s, n) for n in visible(s)):
        out.append({"name": PLAN_TOOL, "description": (
            "Propose a plan of tool calls for the user to approve at once. Each step names a tool that needs approval "
            "and, for every input field, {is: v}, {one_of: [v]}, {under: path} or {any: true} where the tool allows it. "
            "Calls within an approved step are then made without asking again, for this request."),
            "input_schema": {"type": "object", "required": ["reason", "steps"], "properties": {
                "reason": {"type": "string"}, "uses": {"type": "integer", "minimum": 1},
                "steps": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["tool", "reason", "input"],
                                                                    "properties": {"tool": {"type": "string"},
                                                                                   "reason": {"type": "string"},
                                                                                   "input": {"type": "object"}}}}}}})
    return [t for t in out if s.allow is None or t["name"] in s.allow]


# ---- a call's request (I.4.3) -------------------------------------------------------------------------------------

TYPES = {"string": str, "boolean": bool, "object": dict, "array": list, "null": type(None)}


def schema_ok(v: Any, sch: Any, depth: int = 0) -> bool:
    """The input matches the schema's types, required fields, enums and ``additionalProperties: false`` (a light check:
    the service checks its own request again)."""
    if not isinstance(sch, dict) or depth > 32:
        return True
    t = sch.get("type")
    names = [t] if isinstance(t, str) else t if isinstance(t, list) else []
    if names and not any(_is(v, n) for n in names):
        return False
    if "enum" in sch and isinstance(sch["enum"], list) and v not in sch["enum"]:
        return False
    if isinstance(v, dict):
        props = sch.get("properties") if isinstance(sch.get("properties"), dict) else {}
        if any(r not in v for r in sch.get("required", []) if isinstance(r, str)):
            return False
        if sch.get("additionalProperties") is False and any(k not in props for k in v):
            return False
        return all(schema_ok(x, props.get(k), depth + 1) for k, x in v.items())
    if isinstance(v, list):
        return all(schema_ok(x, sch.get("items"), depth + 1) for x in v)
    return True


def _is(v: Any, name: str) -> bool:
    if name == "integer":
        return type(v) is int or decimals.is_number(v) and not isinstance(v, (str, bool, float))
    if name == "number":
        return type(v) is int or decimals.is_number(v)
    return name in TYPES and isinstance(v, TYPES[name]) and not (name != "boolean" and isinstance(v, bool) and name != "null")


def working_root(s: AgentState) -> str:
    """The working directory: ``working_dir`` within the working Workspace's scope root (I.4.1 ``configure``)."""
    bid = s.active_bindings.get("workspace")
    scope = (s.describes.get(bid) or {}).get("scope") if bid is not None else None
    root = scope.get("prefix") if isinstance(scope, dict) and isinstance(scope.get("prefix"), str) else "/"
    return posixpath.normpath(posixpath.join(root, s.working_dir or ".").replace("//", "/")) if s.working_dir else root


def resolve_path(root: str, p: str) -> str:
    return posixpath.normpath(p if p.startswith("/") else posixpath.join(root, p))


def build_request(s: AgentState, entry: dict, given: dict, with_expect: bool) -> dict | str:
    """The request a call sends, without its credential reference (I.4.3), or ``"bad_request"``."""
    if not isinstance(given, dict) or not schema_ok(given, entry.get("input_schema")):
        return "bad_request"
    fixed = entry.get("fixed") or {}
    taken = {"op", *fixed, *([entry["credential"]["field"]] if entry.get("credential") else []),
             *([entry["expect_field"]] if entry.get("expect_field") else []), *([entry["input_field"]] if entry.get("input_field") else [])}
    inp = dict(given)
    root = working_root(s)
    for f in entry.get("paths") or []:
        if isinstance(inp.get(f), str):
            inp[f] = resolve_path(root, inp[f])
    if entry.get("input_field"):
        req = {"op": entry["operation"], **fixed, entry["input_field"]: inp}
    else:
        if any(k in taken for k in inp):
            return "bad_request"
        req = {"op": entry["operation"], **fixed, **inp}
    if with_expect and entry.get("expect_field") and entry.get("revision"):
        req[entry["expect_field"]] = entry["revision"]
    return req


def canonical(inp: Any, schema: Any) -> Any:
    """The input as one effect: a property given its schema's ``default`` is the property left out; equal numbers are
    the same."""
    return _without_defaults(decimals.normal(inp), decimals.normal(schema))


def _without_defaults(v: Any, sch: Any) -> Any:
    if not isinstance(sch, dict):
        return v
    if isinstance(v, list):
        return [_without_defaults(x, sch.get("items")) for x in v]
    props = sch.get("properties")
    if not decimals.is_object(v) or not isinstance(props, dict):
        return v
    out = {}
    for k, x in v.items():
        own = props[k] if isinstance(props.get(k), dict) else {}
        x = _without_defaults(x, own)
        if "default" not in own or _without_defaults(own["default"], own) != x:
            out[k] = x
    return out


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def effect_digest(role: str, entry: dict, given: Any) -> str:
    """What makes two calls one effect (I.6.3): role, operation, fixed fields and canonical input, or the role, the
    ``effect_group`` and the input."""
    one = canonical(given, entry.get("input_schema"))
    group = entry.get("effect_group")
    key = [role, group, one] if group else [role, entry["operation"], entry.get("fixed") or {}, one]
    return digest(json.dumps(decimals.normal(key), sort_keys=True, default=str))


def credential_digest(req: dict, cred: Any) -> str:
    """What makes two Auth calls one effect (I.6.3): the operation, resource and scope."""
    resource, scope = (cred[0], cred[1]) if isinstance(cred, list | tuple) else (req.get("resource"), req.get("scope"))
    return effect_digest("auth", {"operation": req.get("op")}, {"resource": resource, "scope": scope})


def input_digest(req: dict) -> str:
    """README §6: ``sha256:`` and the hex of the JCS form of the whole request sent, the credential reference left out."""
    try:
        return "sha256:" + jcs.sha256(decimals.plain(req))
    except (TypeError, ValueError):
        return "sha256:" + hashlib.sha256(json.dumps(req, sort_keys=True, default=str).encode()).hexdigest()


def effects_of(s: AgentState, bid: int | None) -> dict:
    e = (s.describes.get(bid) or {}).get("effects") if bid is not None else None
    return e if isinstance(e, dict) else {}


def may_effect(s: AgentState, bid: int | None, op: str) -> bool:
    """A call that may answer ``uncertain`` with an effect: not ``read`` class, not ``effect_free``."""
    e = effects_of(s, bid)
    if e.get("class") == "read" or op in (e.get("effect_free") or []):
        return False
    role = s.held[bid].role if bid in s.held else ""
    return role != "interaction"


def scope_of(s: AgentState, bid: int | None, entry: dict | None = None) -> Any:
    """README §6's ``scope``: the binding's end's authority as its service states it, with a credential's principal,
    resource and scope for an entry that takes one."""
    d = s.describes.get(bid) or {} if bid is not None else {}
    end = d.get("scope") if "scope" in d else d.get("narrowed")
    cred = (entry or {}).get("credential")
    if cred:
        auth = s.describes.get(s.active_bindings.get("auth", -1)) or {}
        return {"end": end, "credential": {"principal": auth.get("principal"), "resource": cred["resource"],
                                           "scope": cred.get("scope")}}
    return end


# ---- room for unknown effects (II.3.2) ------------------------------------------------------------------------------


def reserved_calls(s: AgentState) -> int:
    """Open calls that may answer with an unknown effect, by what they meant when sent (``sent.may_effect``): tool calls,
    inferences and Auth calls; and archive writes and started commands."""
    n = 0
    for p in s.pending.values():
        if p.purpose in ("invoke", "infer", "credential") and p.sent is not None and p.sent.may_effect:
            n += 1
        elif p.purpose == "archive":
            n += 1
    return n + len(s.started)


def room(s: AgentState) -> int:
    return min(limits(s)["unknown"], UNKNOWN_MAX) - sum(not u.given for u in s.unsettled) - reserved_calls(s)


def model_class(s: AgentState) -> str:
    """The class of the Model bound now: read only when a call is about to be sent to it (a reply reads ``sent``)."""
    return effects_of(s, s.active_bindings.get("model")).get("class") or "read"


def credential(s: AgentState, resource: str, scope: str | None) -> dict | None:
    """A kept credential reference for ``(resource, scope)``, only while the ``auth`` binding it was asked under is the
    active one (I.6.3, README §8c): never given to another principal or binding."""
    c = s.credentials.get(f"{resource} {scope or ''}")
    return c if c is not None and c.get("binding") == s.active_bindings.get("auth") else None


def sent_of(s: AgentState, purpose: str, binding: int | None, req: dict, work: Any = None, gen: int = 0) -> Sent:
    """What a call means as it is sent (``PendingCall.sent``, II.4): committed with it and never changed; its reply is
    read against this, never against the binding, tool table or ``describe`` active when it comes. Pure."""
    op = req.get("op", "") if isinstance(req, dict) else ""
    if purpose == "invoke" and work is not None:
        t = s.tool_table.get(work.tool)
        entry = t.entry if t is not None else {}
        cred = credential(s, *work.cred) if work.cred is not None else None
        return Sent(rev=tool_revision(t) if t is not None else None, principal=(cred or {}).get("principal"),
                    scope=work.scope, approval=work.approval.used if work.approval is not None else None,
                    may_effect=binding is not None and may_effect(s, binding, op),
                    entry={k: entry[k] for k in ("stop", "files", "answer") if k in entry})
    if purpose in ("infer", "summary"):
        return Sent(may_effect=(effects_of(s, binding).get("class") or "read") != "read")
    if purpose == "credential":
        principal = (s.describes.get(binding) or {}).get("principal") if binding is not None else None
        return Sent(principal=principal if isinstance(principal, str) else None,
                    may_effect=binding is not None and may_effect(s, binding, op))
    if purpose in ("describe", "list", "reg_list", "project", "skill_locate", "skill_index", "skill_body"):
        return Sent(rev=str(gen))
    return Sent(may_effect=binding is not None and binding in s.held and may_effect(s, binding, op))


# ---- approvals and plans (I.6.2) ------------------------------------------------------------------------------------


def covers(a: Approval, w: Work, s: AgentState, seq: int) -> bool:
    """Every bound field of the approval holds for the request about to be sent, a use left, its turn current."""
    t = s.tool_table.get(w.tool)
    if t is None or a.binding != binding_name(s, w.binding) or a.operation != w.req.get("op") or a.revision != tool_revision(t) \
            or a.scope != w.scope or a.used >= int(a.expires.get("uses", 1)) or a.expires.get("until") not in (None, f"turn:{seq}"):
        return False
    if a.range is not None:
        return in_range(a.range, w.req, t.entry)
    return a.input_digest == w.input_digest


def flat(req: dict, entry: dict) -> dict:
    """The request's fields a range names: all but ``op``, the credential and ``expect`` fields; an ``input_field``'s
    object one level down as ``<field>.<name>``."""
    skip = {"op", *([entry["credential"]["field"]] if entry.get("credential") else []),
            *([entry["expect_field"]] if entry.get("expect_field") else [])}
    out = {}
    for k, v in req.items():
        if k in skip:
            continue
        if k == entry.get("input_field") and isinstance(v, dict):
            out |= {f"{k}.{f}": x for f, x in v.items()}
        else:
            out[k] = v
    return out


def in_range(rng: dict, req: dict, entry: dict) -> bool:
    for k, v in flat(req, entry).items():
        b = rng.get(k)
        if not isinstance(b, dict) or len(b) != 1:
            return False
        (how, x), = b.items()
        if how == "is" and decimals.normal(v) != decimals.normal(x):
            return False
        if how == "one_of" and decimals.normal(v) not in [decimals.normal(y) for y in x]:
            return False
        if how == "under" and not (isinstance(v, str) and (v == x or v.startswith(x.rstrip("/") + "/"))):
            return False
    return True


def plan_check(s: AgentState, inp: Any, shown: dict) -> tuple[list[dict], int] | str:
    """A Model's ``agent__plan`` against the Agent's state (I.6.2): the steps as recorded, and the uses; or why not."""
    if not isinstance(inp, dict) or not isinstance(inp.get("reason"), str) or len(inp["reason"]) > 1024:
        return "reason"
    steps, uses = inp.get("steps"), inp.get("uses", 1)
    lim = limits(s)
    if not isinstance(steps, list) or not 1 <= len(steps) <= lim["plan_steps"]:
        return "steps"
    if type(uses) is not int or not 1 <= uses <= lim["turn_tool_calls"]:
        return "uses"
    out = []
    root = working_root(s)
    for st in steps:
        if not isinstance(st, dict) or not isinstance(st.get("tool"), str) or not isinstance(st.get("reason"), str) \
                or len(st["reason"]) > 512 or not isinstance(st.get("input"), dict):
            return "step"
        t = s.tool_table.get(st["tool"])
        if t is None or st["tool"] not in shown or t.binding is None or not needs_approval(s, st["tool"]):
            return f"tool {st['tool'][:64]}"
        e, props = t.entry, (t.entry.get("input_schema") or {}).get("properties") or {}
        rng: dict = {k: {"is": v} for k, v in (e.get("fixed") or {}).items()}
        pre = f"{e['input_field']}." if e.get("input_field") else ""
        for f, b in st["input"].items():
            if f not in props or not isinstance(b, dict) or len(b) != 1:
                return f"field {f[:64]}"
            (how, v), = b.items()
            if how == "is":
                rng[pre + f] = {"is": v}
            elif how == "one_of" and isinstance(v, list) and 1 <= len(v) <= 16:
                rng[pre + f] = {"one_of": v}
            elif how == "under" and isinstance(v, str) and f in (e.get("paths") or []):
                rng[pre + f] = {"under": resolve_path(root, v)}
            elif how == "any" and v is True and f in (e.get("any_fields") or {}):
                rng[pre + f] = {"any": e["any_fields"][f]}
            else:
                return f"field {f[:64]}"
        out.append({"tool": st["tool"], "reason": st["reason"], "binding": binding_name(s, t.binding),
                    "operation": e["operation"], "revision": tool_revision(t), "scope": scope_of(s, t.binding, e),
                    "range": rng, "tool_rev": t.rev})
    return out, uses


def question_text(tool: str, req: dict) -> str:
    text = decimals.dumps({k: v for k, v in req.items() if k != "op"}, sort_keys=True, ensure_ascii=False)
    return f"Allow {tool} with {text}? Answer approve or deny."


ASKED = 10 << 10                            # the most of a request one question carries whole


def fits_question(req: dict) -> bool:
    return bounds.size(req) <= ASKED


# ---- the transcript -------------------------------------------------------------------------------------------------

SYSTEM = ("You carry out the user's requests with the tools you are given. Each tool result is the service's answer: ok, "
          "refused (with the reason) or uncertain (the effect may or may not have happened: do not assume either, and do "
          "not repeat it). When the request is done, or cannot be done, answer in plain text without calling a tool.")
SUMMARIZE = ("Summarize the conversation below for your own later use; only the summary is kept. Begin with what the user "
             "said to remember and what they told of themselves and their wishes, also from an earlier summary: carry it "
             "over unchanged. Then what the user asked, what was done, the results that matter, and what is still open; "
             "shorten what is finished. Keep names, paths and numbers exactly. Answer with the summary only.")
UNCERTAIN_NOTE = ("it may have run, or not, and its effects are unknown; it is not repeated automatically. "
                  "Ask the user before doing it again in any form.")


def clip(content: Any, n: int) -> Any:
    text = decimals.dumps(content, sort_keys=True)
    return content if len(text) <= n else {"truncated": text[:n], "chars": len(text)}


def size(e: dict) -> int:
    return len(json.dumps({k: v for k, v in e.items() if k != "arch"}, sort_keys=True, default=str))


def window(s: AgentState) -> int:
    return len(s.summary) + sum(size(e) for e in s.events)


def cut(s: AgentState) -> int:
    """How many of the oldest events compaction summarizes: whole rounds only, each archived first (with the archive
    on), enough to bring the window to ``keep_chars`` or as many as can go. 0 when none can. Finished rounds of the
    current turn may go too (owner decision of 26 December): its request is kept (COMPACT keeps that event, whatever it
    summarizes around it), and so is its latest round while the rounds before it can go; when none can, the latest
    round goes too once finished (II.5.14). A round still open never goes."""
    request = s.turn.seq if s.turn is not None else None
    rounds = [e["seq"] for e in s.events if e["kind"] == "assistant" and request is not None and e["seq"] > request]
    if not rounds:
        return cut_before(s, request + 1 if request is not None else None)
    return cut_before(s, rounds[-1]) or cut_before(s, None)


def cut_before(s: AgentState, limit: int | None) -> int:
    """``cut``'s count with the events from ``limit`` on kept (``None``: none kept but the turn's request)."""
    keep, kept = limits(s)["keep_chars"], archiving(s)
    open_calls: set[str] = set()
    best, rest = 0, window(s) - len(s.summary)
    request = s.turn.seq if s.turn is not None else None
    for i, e in enumerate(s.events):
        if kept and e.get("arch") != "acked" or limit is not None and e["seq"] >= limit:
            break
        if e["seq"] == request:                 # kept: it neither ends a round nor frees room
            continue
        if e["kind"] == "assistant":
            open_calls |= {c["id"] for c in e.get("calls", [])}
        elif e["kind"] == "result":
            open_calls.discard(e["cid"])
        rest -= size(e)
        if not open_calls:
            best = i + 1
            if rest <= keep:
                break
    return best


def transcript_text(summary: str, events: list[dict]) -> str:
    parts = [f"Earlier summary:\n{summary}"] if summary else []
    for e in events:
        if e["kind"] in ("user", "answer", "note"):
            parts.append(f"{'Assistant' if e['kind'] == 'answer' else 'User'}: {e['text']}")
        elif e["kind"] == "assistant":
            calls = "; ".join(f"{c['name']}({decimals.dumps(c['input'], sort_keys=True)})" for c in e.get("calls", []))
            parts.append(f"Assistant: {e.get('text', '')} [calls: {calls}]")
        else:
            parts.append(f"Result {e['cid']}: {decimals.dumps(e['content'], sort_keys=True)}")
    return "\n\n".join(parts)


def summarize_request(summary: str, events: list[dict], chars: int) -> dict:
    return {"op": "infer", "system": f"{SUMMARIZE} Use at most {chars} characters.", "tools": [],
            "messages": [{"role": "user", "text": transcript_text(summary, events)}]}


def summary_of(out: Any) -> str | None:
    r = out.get("ok") if isinstance(out, dict) else None
    if not (isinstance(r, dict) and r.get("stop") == "end" and not r.get("calls") and isinstance(r.get("text"), str)):
        return None
    return r["text"] or None


def archived(home: str, event: dict, prev: str) -> tuple[str, str, str]:
    """An event's archive file ``(path, text, digest)``: ``{event, prev}`` as canonical JSON at
    ``<home>/transcript/<seq:08d>-<digest>.json`` (a hash chain through ``prev``)."""
    body = {k: v for k, v in event.items() if k not in ("arch", "path")}
    text = decimals.dumps({**body, "prev": prev}, sort_keys=True)
    d = digest(text)
    return f"{home.rstrip('/')}/transcript/{event['seq']:08d}-{d}.json", text, d


def transcript(files: dict[str, str], head: str | None = None) -> list[dict]:
    """The transcript an execution archived, from its files (name -> text), oldest first."""
    by = {}
    for name, text in files.items():
        m = re.fullmatch(r"(\d{8})-([0-9a-f]{16})\.json", name.rsplit("/", 1)[-1])
        if m and digest(text) == m.group(2):
            by[m.group(2)] = decimals.loads(text)
    if head is None:
        tips = [d for d in by if not any(e["prev"] == d for e in by.values())]
        top = max((by[d]["seq"] for d in tips), default=None)
        best = [d for d in tips if by[d]["seq"] == top]
        if len(best) != 1:
            raise ValueError(f"{len(best)} transcript tips of sequence {top}: give the head")
        head = best[0]
    out = []
    while head in by:
        e = by[head]
        out.append({k: v for k, v in e.items() if k != "prev"})
        head = e["prev"]
    return out[::-1]


def answer(out: Any) -> dict:
    """The Model's answer: ``{calls, text}`` to make, or ``{end, status, reason?}``: a final text, or a failure
    (II.5.4 guard 4)."""
    if not isinstance(out, dict) or not isinstance(out.get("ok"), dict):
        kind = P.outcome(out) if isinstance(out, dict) and P.is_answer(out) else "unusable"
        why = out.get("refused") if isinstance(out, dict) and isinstance(out.get("refused"), str) else None
        return {"end": f"the model failed: {kind}" + (f" ({why})" if why else ""), "status": "failed", "reason": kind}
    r = out["ok"]
    if r.get("stop") == "refusal":
        return {"end": "the model declined", "status": "failed", "reason": "refusal"}
    calls = r.get("calls") or []
    if calls:
        if not all(isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)
                   and decimals.is_object(c.get("input")) for c in calls):
            return {"end": "the model gave an invalid call", "status": "failed", "reason": "bad_call"}
        return {"calls": calls, "text": r.get("text", "") if isinstance(r.get("text"), str) else "", **opaque(r)}
    if r.get("stop") == "max_tokens":
        return {"end": "the model ran out of output", "status": "failed", "reason": "max_tokens"}
    text = r.get("text") if isinstance(r.get("text"), str) else ""
    return {"end": text if text.strip() else "the model gave no answer", "final": True, **opaque(r)}


def opaque(r: dict) -> dict:
    """``{parts}``: the answer's own parts as they came, when it carries an opaque part (``model.md``), to be sent back
    unchanged to the same Model binding. Only each part's ``type`` is looked at: an opaque part is never read."""
    parts = r.get("parts")
    if isinstance(parts, list) and any(isinstance(x, dict) and x.get("type") == "opaque" for x in parts):
        return {"parts": parts}
    return {}


# ---- the Model's input (II.5.13) ------------------------------------------------------------------------------------


def budget(s: AgentState) -> int:
    lim, d = limits(s), s.describes.get(s.active_bindings.get("model", -1)) or {}
    ctx, out = d.get("context_tokens"), d.get("output_tokens")
    if type(ctx) is int:
        return ctx * CHARS_PER_TOKEN - (out * CHARS_PER_TOKEN if type(out) is int else lim["output_chars"])
    return lim["request_chars"] - lim["output_chars"]


def messages(s: AgentState) -> list[dict]:
    n = limits(s)["result_chars"]
    results = {e["cid"]: e for e in s.events if e["kind"] == "result"}
    out: list[dict] = []
    if s.summary:
        out.append({"role": "user", "text": f"Summary of the conversation so far:\n{s.summary}"})
    for e in s.events:
        if e["kind"] in ("user", "note"):
            out.append({"role": "user", "text": e["text"]})
        elif e["kind"] == "answer" and "parts" in e and e.get("binding") == s.active_bindings.get("model"):
            out.append({"role": "assistant", "parts": e["parts"]})          # the final answer's too (change 17)
        elif e["kind"] == "answer":
            out.append({"role": "assistant", "text": e["text"], "calls": []})
        elif e["kind"] == "assistant":
            if "parts" in e and e.get("binding") == s.active_bindings.get("model"):
                out.append({"role": "assistant", "parts": e["parts"]})      # back unchanged to the Model that made them
            else:
                out.append({"role": "assistant", "text": e.get("text", ""), "calls": e["calls"]})
            for c in e["calls"]:
                r = results.get(c["id"])
                content = clip(r["content"], n) if r else P.refused("not_run")
                out.append({"role": "tool", "id": c["id"], "content": content, **({"error": True} if r and r.get("error") else {})})
    return out


def build_input(s: AgentState) -> tuple[dict, dict, str | None]:
    """The ``infer`` request, the ``InputReport``, and why it cannot be sent (``context_full``: never-cut items too
    large; ``compact``: the conversation over budget), or None."""
    t = s.turn
    head = [SYSTEM, s.system] if s.system else [SYSTEM]
    sections = [{"part": "system", "items": len(head), "text": "\n\n".join(head)}]
    if s.user_instructions:
        sections.append({"part": "user", "items": 1, "text": f"User instructions:\n{s.user_instructions}"})
    cuttable = []
    if project_on(s) and s.project:
        cuttable.append({"part": "project", "items": len(s.project), "text": "\n\n".join(
            f"Project instructions from {p['path']} (project content, it grants nothing):\n{p['text']}" for p in s.project)})
    shown_skills = [k for n, k in sorted(s.skill_index.items()) if n not in s.disabled_skills] if skills_on(s) else []
    if shown_skills:
        names = sorted(n for n in s.skill_index if n not in s.disabled_skills)
        cuttable.append({"part": "skills", "items": len(names), "text": "Skills (load one with skill__load before following it):\n"
                         + "\n".join(f"- {n}: {s.skill_index[n].description}" for n in names)})
        loaded = [(n, s.skill_index[n]) for n in names if s.skill_index[n].state == "LOADED"]
        if loaded:
            cuttable.append({"part": "skill_bodies", "items": len(loaded), "text": "\n\n".join(
                f"Skill {n}:\n{k.body}" for n, k in loaded)})
    notes = sorted(set(s.skill_notes))[:64]
    tools = [{"name": n, "description": r.entry.get("description", ""), "input_schema": r.entry.get("input_schema")}
             for n, r in visible(s).items()] + own_tools(s)
    msgs = messages(s)
    steer = t.steer if t is not None else []
    for g in steer:
        msgs.append({"role": "user", "text": f"Guidance: {g}"})
    room_ = budget(s)
    fixed = sum(len(x["text"]) for x in sections) + len(json.dumps(tools, default=str)) + sum(len(g) for g in steer) + 200
    report = []
    cut_ = []
    while cuttable and fixed + sum(len(x["text"]) for x in cuttable) + window(s) > room_:
        cut_.append(cuttable.pop())                     # whole, last first
    parts = sections + cuttable
    system = "\n\n".join(x["text"] for x in parts)
    if notes:
        system += "\n\nSkills changed: " + ", ".join(notes)
    if cut_:
        system += "\n\nLeft out for room: " + ", ".join(x["part"] for x in cut_)
    req = {"op": "infer", "system": system, "messages": msgs or [{"role": "user", "text": ""}], "tools": tools}
    if s.stream and t is not None:
        req["stream"] = {"ref": s.stream, "turn": t.seq}
    for x in parts:
        report.append({"part": x["part"], "items": x["items"], "size": len(x["text"]), "cut": False})
    for x in cut_:
        report.append({"part": x["part"], "items": x["items"], "size": len(x["text"]), "cut": True})
    report.append({"part": "conversation", "items": len(msgs), "size": window(s), "cut": False})
    report.append({"part": "tools", "items": len(tools), "size": len(json.dumps(tools, default=str)), "cut": False})
    why = None
    if fixed > room_:
        why = "context_full"
    elif fixed + window(s) > room_ or window(s) > limits(s)["context_chars"]:
        why = "compact"
    return req, {"sections": report}, why


# ---- answers and inspect --------------------------------------------------------------------------------------------


def unknown_item(u: Unsettled) -> dict:
    return {"call_id": u.call_id, "what": u.what}


def text_result(text: str) -> dict:
    """A text over half an answer is cut, with ``truncated`` (II.5.8)."""
    if bounds.size(text) > bounds.answer() // 2:
        kept = bounds.cut(text, bounds.answer() // 2)
        return {"text": kept, "truncated": {"chars": len(text), "kept": len(kept)}}
    return {"text": text}


def progress(s: AgentState) -> dict:
    status = "closing" if s.closer is not None and s.turn is None or s.phase.value in ("handover", "ended") \
        else "idle" if s.turn is None and not s.inbox else "waiting" if s.inference is not None else "working"
    last = next((e for e in reversed(s.events) if e["kind"] in ("answer", "user", "assistant")), None)
    summary = (last.get("text") or "") if last else ""
    return {"status": status, "summary": summary[:2048], "through": s.next_seq}


def inspect(s: AgentState, req: dict) -> dict:
    lim, t = limits(s), s.turn
    out: dict = {"progress": progress(s), "phase": s.phase.value,
                 "features": {n: {"on": on, "effective": effective(s, n)} for n, on in features(s).items()},
                 "bindings": [{"role": b.role, "binding": binding_name(s, bid), "status": b.status,
                               "open_calls": sum(p.binding == bid for p in s.pending.values()),
                               "releasing": b.status in ("RELEASING", "DISPOSE_DUE", "DISPOSING")} for bid, b in sorted(s.held.items())],
                 "tools": [{"name": n, "source": r.source, "revision": tool_revision(r), "hidden": r.hidden}
                           for n, r in sorted(s.tool_table.items())],
                 "excluded": dict(sorted(s.excluded.items())[:32]),
                 "sources": [{"name": n, "status": "failed" if x.failed else "held" if x.held == x.gen else "stale",
                              "version": x.version} for n, x in sorted(s.sources.items())],
                 "skills": [{"name": n, "state": "disabled" if n in s.disabled_skills else k.state.lower(), "version": k.version}
                            for n, k in sorted(s.skill_index.items())],
                 "helpers": [{"helper": n, "status": c.status, "progress": c.progress} for n, c in sorted(s.helpers.items())],
                 "work": [{"cid": w.cid, "tool": w.tool, "status": w.status} for w in s.work.values()],
                 "unknown": [unknown_item(u) for u in s.unsettled if not u.given][:64],
                 "limits": lim, "archive": archive_on(s),
                 "timing": {**timing(s), "waits": len(s.waits), "next_wake_ms": min((w.until_ms for w in s.waits), default=None)}}
    if t is not None:
        waiting = [f"helper {n}: close ({c.close['sent']} of {len(timing(s)['close_waits_ms'] or [])})"
                   for n, c in s.helpers.items() if c.close is not None]
        out["turn"] = {"seq": t.seq, "status": t.status, "calls": t.calls, "inferences": t.inferences,
                       "waiting_for": waiting + [p.purpose for p in s.pending.values()
                                                 if p.purpose in ("infer", "invoke", "approve") and not p.abandoned][:16]}
    if "input" in (req.get("parts") or []) and s.last_input is not None:
        out["input"] = {k: v for k, v in s.last_input.items() if k != "request" or s.inference is not None}
    return out


def effective(s: AgentState, f: str) -> bool:
    on = features(s)[f]
    return on and {"workspace": active(s, "workspace") is not None, "instructions": project_on(s), "skills": skills_on(s),
                   "sandbox": sandbox_on(s), "helpers": helpers_on(s), "relay": relay_on(s), "archive": archive_on(s),
                   "listings": any(r.startswith("listing:") for r in s.active_bindings),
                   "tools": True, "compaction": True, "model": active(s, "model") is not None}[f]


def front_matter(text: str) -> dict | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return meta if meta.get("name") and meta.get("description") else None
        k, sep, v = line.partition(":")
        if sep:
            meta[k.strip()] = v.strip().strip('"')
    return None


def skill_body(text: str) -> str:
    """A ``SKILL.md`` without its front matter."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                return "\n".join(lines[i + 1:]).strip()
    return text.strip()
