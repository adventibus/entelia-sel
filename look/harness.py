"""Stand-in for today's ``entelia_agent.harness`` (its functions read today's state fields)."""
from entelia_agent.harness import named  # noqa: F401
from entelia_std import protocol as P


def catalog(s):
    return {f"{n}__{op}": {"service": n, "op": op} for n, d in s.services.items() for op in (d or {}).get("ops", ())}


def request(s):
    results = {e["cid"]: e["content"] for e in s.events if e["kind"] == "result"}
    ms = []
    for e in s.events:
        if e["kind"] == "user":
            ms.append({"role": "user", "text": e["text"]})
        elif e["kind"] == "answer":
            ms.append({"role": "assistant", "text": e["text"], "calls": []})
        elif e["kind"] == "assistant":
            ms.append({"role": "assistant", "text": e["text"], "calls": e["calls"]})
            ms += [{"role": "tool", "id": c["id"], "content": results.get(c["id"], P.refused("not_run"))} for c in e["calls"]]
    return {"op": "infer", "system": "", "messages": ms, "tools": [{"name": n} for n in catalog(s)]}
