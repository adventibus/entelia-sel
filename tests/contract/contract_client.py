"""The test's own executor: an outside caller written with the Entelia SDK only.

It knows no executor's protocol. The test tells it, by external inputs (JSON), what to write on which of its ends,
which end to transfer over which, which end to duplicate and which channel to close; it records every message it
receives, decoded, with the end it came on. Everything the contract tests send is plain data shaped by Part I.

Input: ``{"id": str, "steps": [step]}``, all steps of one input in one commit, in order:

- ``{"send": {"end": Ref, "msg": value}}``: writes ``value`` (deterministic CBOR) on ``end``;
- ``{"give": {"end": Ref, "via": Ref}}``: transfers ``end`` to the owner of the other end of ``via``;
- ``{"dup": {"end": Ref, "as": str}}``: a new channel to the owner of ``end``'s other end; its new end of it is
  recorded in ``made[as]``;
- ``{"close": {"end": Ref}}``: closes the channel of ``end`` (the client holds both ends).

``Ref`` is ``Endpoint.to_json()``.
"""

from __future__ import annotations

import json
from typing import Any

from entelia import codec
from entelia.standard import StandardExecutor, State, handle, on_input, state
from entelia.wire import Endpoint


class ClientState(State):
    inbox: list[Any] = []        # [{"on": Ref, "m": value}], in the order read
    todo: list[Any] = []         # inputs not yet carried out
    done: list[str] = []         # the ids of inputs carried out
    made: dict[str, Any] = {}    # dup labels -> the new end
    unread: int = 0              # messages that were no CBOR value


class Client(StandardExecutor[ClientState]):
    type = "contract.client"

    @handle()
    def received(self, ctx, message) -> None:
        try:
            value = codec.decode(message.payload)
        except codec.EncodingError:
            ctx.state.unread += 1
            return
        ctx.state.inbox.append({"on": ctx.via.to_json(), "m": value})

    @on_input()
    def told(self, ctx, body: bytes) -> None:
        try:
            item = json.loads(body)
        except ValueError:
            return
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("steps"), list):
            ctx.state.todo.append(item)

    @state
    def serve(self, ctx) -> None:
        s = ctx.state
        for item in s.todo:
            for step in item["steps"]:
                if "send" in step:
                    ctx.send(Endpoint.from_json(step["send"]["end"]), codec.encode(step["send"]["msg"]))
                elif "give" in step:
                    ctx.transfer(Endpoint.from_json(step["give"]["end"]), Endpoint.from_json(step["give"]["via"]))
                elif "dup" in step:
                    made = ctx.duplicate(Endpoint.from_json(step["dup"]["end"]))
                    s.made[step["dup"]["as"]] = made.to_json()
                elif "close" in step:
                    ctx.close(Endpoint.from_json(step["close"]["end"]))
            s.done.append(item["id"])
        s.todo = []
