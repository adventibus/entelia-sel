"""What the MCP service needs from an MCP client (H_MCP, SEL15; docs/spec/executors/mcp.md II.6).

An MCP executor's state names its ``server``: the external server's identity. The Worker's
configuration says how to reach it, by transport::

    mcp_servers:
      <name>: {command: [...], env?: {...}}                            # stdio (transport omitted)
      <name>: {transport: http, url: https://…/mcp, secret?: <name>}   # Streamable HTTP

``secret`` names the connection's own credential in ``resource_secrets_file``; only ``list`` without
a ``cred`` uses it. ``invoke`` always needs the caller's credential reference, resolved by the
program at its own boundary, which goes to the server as ``MCP_TOKEN`` (stdio) or ``Authorization:
Bearer`` (HTTP). A secret is never in a state, a message or the journal.

**No fallback:** a server this Worker does not configure, or a transport it does not know, is
``Unresolvable``, raised before anything is recorded.

**What a client says** (README §3): a JSON-RPC response for each request it sent (the tool ran:
``result``, possibly ``isError``, or an ``error``; a 401 or 403 is an ``error`` with the message
``unauthorized``); ``NotSent`` when it knows nothing reached the server (it could not be started,
connected or initialized); ``Uncertain`` for a request sent whose response never came (the connection
dropped, the process died, a timeout, an unreadable answer). The call may then have taken effect, so it
is never reported as not run and never repeated (H_NR).

**Requests decided as it goes.** An element of ``requests`` may be a function of the responses so far
that gives the next request, or ``None`` to send no more: a listing that follows ``nextCursor``, or a
call sent only if the listing just before shows the tool unchanged, within one session.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, Union

from entelia_std.runtime import NotHere
from entelia_std.tool import NotSent

__all__ = ["McpClient", "NotSent", "Uncertain", "Unresolvable", "Request", "next_request"]


class Unresolvable(NotHere):
    """This Worker cannot reach the server the executor names."""


class Uncertain(RuntimeError):
    """A request was sent and its response is unknown: it may have taken effect. ``method`` names it."""

    def __init__(self, message: str, method: str | None = None) -> None:
        super().__init__(message)
        self.method = method


Request = Union[dict, Callable[[list], "dict | None"]]


def next_request(r: Request, got: list) -> dict | None:
    """The request ``r`` stands for, given the responses so far; ``None``: no more in this session."""
    return r(got) if callable(r) else r


class McpClient(Protocol):
    def session(self, server: str, requests: list[Any], secret: str | None) -> list[dict]:
        """One session with ``server``: initialize, then each request; their JSON-RPC responses, as many as were
        sent. ``NotSent`` if it could not be opened (an ``initialize`` refused with 401 or 403 answers every request
        ``unauthorized`` instead)."""
        ...
