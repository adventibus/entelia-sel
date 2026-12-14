"""What the MCP service needs from an MCP client (H_MCP, SEL15; production.md C4).

An MCP executor's state names its ``server``: the external server's identity. The Worker's
configuration says how to reach it, by transport::

    mcp_servers:
      <name>: {command: [...], env?: {...}}                            # stdio (transport omitted)
      <name>: {transport: http, url: https://…/mcp, secret?: <name>}   # Streamable HTTP

``secret`` names the connection's own credential in ``resource_secrets_file``; it is used when a
call carries none. A call's credential, resolved by the program from its reference, goes to the
server as ``MCP_TOKEN`` (stdio) or ``Authorization: Bearer`` (HTTP). It is never in a state, a
message or the journal.

**No fallback:** a server this Worker does not configure, or a transport it does not know, is
``Unresolvable``, raised before anything is recorded.

**Uncertain:** a call sent whose response never came (the connection dropped, the process died, a
timeout) raises ``Uncertain``. The call may have taken effect, so it is never reported as not run
and never repeated (H_NR).
"""

from __future__ import annotations

from entelia_std.runtime import NotHere

from typing import Protocol


class Unresolvable(NotHere):
    """This Worker cannot reach the server the executor names."""


class Uncertain(RuntimeError):
    """A call was sent and its response is unknown: it may have taken effect."""


class McpClient(Protocol):
    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        """One session with ``server``: initialize, then each request; their JSON-RPC responses.
        An ``initialize`` that fails answers every request with that error (nothing was sent)."""
        ...
