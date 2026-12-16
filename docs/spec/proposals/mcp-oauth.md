# MCP OAuth (production.md C4): proposal

Status: **approved 2026-12-14**: the code exchange outside committed state; configured OAuth clients first, dynamic registration only by a server's opt-in. No
Formal change and no Engine primitive.

## 1. The requirement

production.md C4 says: "OAuth consent through Interaction and tokens through Auth, never in Agent
state or the journal".

An MCP server that needs OAuth (MCP 2025-06-18 authorization) answers 401 with
`WWW-Authenticate: Bearer resource_metadata=…`. The client must then:

1. discover the authorization server (RFC 9728, then RFC 8414);
2. register, either dynamically (RFC 7591) or with a configured client;
3. send the user through an authorization-code flow with PKCE, bound to the server's `resource`
   (RFC 8707);
4. exchange the code for tokens;
5. use the access token as the Bearer, refreshing it when it expires.

## 2. Where each piece lives

| Piece | Where | Never in |
|---|---|---|
| Discovery and client registration | the **Auth Worker's credential backend**: physical and per resource, cached in its vault | any state |
| A pending authorization: `state` nonce, PKCE verifier, resource, principal | **Auth state** records only `{auth_id, principal, resource, status}`. The verifier and nonce stay in the vault under `auth_id` | the journal |
| The consent URL | a **prompt** to the user through Interaction (the Agent never opens it): "Authorize access to *resource*", with the URL | Agent state (the Agent sees only `refused(authorization_required)` and the prompt's id) |
| The redirect (`?code&state`) | a **callback endpoint of the gateway**, `/v1/oauth/callback`. It hands `code` and `state` straight to the Auth Worker's credential backend over a local, authenticated channel. The backend checks `state`, exchanges the code, stores the tokens in the vault, and **then** submits an input to the Auth executor naming only `auth_id` and `ok/failed` | the journal: the code and tokens never enter an input or a state |
| Tokens and refresh | the vault, under `(principal, resource)`. A call's credential reference (`cred-…`, already used) resolves to a fresh access token, refreshed by the backend when it expires | everywhere else |
| Revocation | Auth `revoke(resource)`: the vault entry is deleted and the server's revocation endpoint called if it has one | — |

## 3. The trade-off to decide

**The code exchange happens outside committed state.** The gateway hands the code to the Auth
Worker's backend, and only the outcome is committed.

The alternative is to commit the code as an input and exchange it in a transition. That would put a
bearer-equivalent secret in the journal, which the directive forbids ("No raw secrets in committed
state, messages, journal, transcript or logs").

The cost is that the exchange is not replayed from the journal. If the Auth Worker is lost between
the exchange and the input, the authorization stays `pending`. The user then sees the prompt again
and re-authorizes, and the stale vault entry is overwritten. The Formal model's guarantees are
unaffected: the input is an ordinary external input whose content is non-secret.

**A second point to decide:** dynamic client registration (RFC 7591) where the server offers it,
or only operator-configured OAuth clients (`mcp_servers.<name>.oauth: {client_id,
client_secret_secret}`).

- **Recommended:** configured clients first, dynamic registration as an opt-in per server.
- **Why:** dynamic registration lets any MCP server URL in a definition create clients on our
  behalf.

## 4. Acceptance

- **A real authorization flow**, against a test authorization server (the MCP SDK's), through a
  deployment: a 401 becomes a prompt, the prompt's URL is followed, the callback lands, and the
  retried call succeeds with the token.
- **The secret scan** of states, the journal and logs finds no code, verifier or token.
- **Token expiry and revocation:** an expired token is refreshed without a prompt, and a revoked one
  leads to a new prompt.
- **Isolation between principals:** one principal's token is never used for another's call.

## 5. Implementation (2026-12-14)

**Where each piece is:**

- `entelia_std.oauth`: discovery, PKCE, the configured client, opt-in registration, `complete`,
  refresh and forget. Files in the vault are written owner-only.
- The vault's `issue` and `resolve`: a reference resolves to its own principal's token.
- Auth answers `ok({authorize: url})`.
- The Agent:
  - waits in `cred`, looks up `ui` on demand and asks the user (`tool.authorize`);
  - asks Auth again after the answer;
  - refuses the call `not_authorized` on "no", after two rounds, or when there is no `ui`;
  - forgets a credential that MCP answered `unauthorized`.
- The gateway: `GET /v1/oauth/callback`.

**Tests:**

- `test_oauth.py`, against a running authorization server: PKCE, the one-use state, refresh on
  expiry, revocation leading to a new consent, one principal's token never another's, registration
  opt-in, a forged or stale callback.
- `test_e2e.py`: the whole flow in a deployment, oracle-checked.
- **The secret scan** decodes the CBOR payloads of the recorded history, the states and every log.
  It finds no code, token or verifier. A positive control checks it does find the `state` nonce,
  which is in the consent URL by design: a CSRF binding, not a credential.

**Not yet:**

- the authorization server is the tests' own RFC-conformant one, not an external IdP;
- revocation at the server's revocation endpoint (RFC 7009);
- persistent MCP sessions.
