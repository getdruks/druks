---
title: "Protect the dashboard"
---

Keep the dashboard on loopback behind an identity proxy. In `none` mode anyone who can reach the listener can use the installation.

In `druks.toml`, set `mode` under `[identity]`. Use `header` for a trusted proxy or `jwt` for signed assertions. Set `header` in both modes.

**Before opening access**, configure the edge to terminate TLS, set HSTS, remove any client copy of the identity header and supply the authenticated value. Keep [public integrations](/operate/network) separate.

| Key | Meaning |
| --- | --- |
| `identity.mode` | `none` (default, no authentication, single operator), `header` (edge-asserted identity), or `jwt` (validated edge-signed assertion) |
| `identity.header` | The trusted identity header. The shipped Caddy edge also uses it. Header and JWT modes have no default and require it |
| `identity.jwks_url` | `jwt` mode: where the edge publishes its signing keys |
| `identity.jwt_issuer` | `jwt` mode: required `iss` claim value |
| `identity.jwt_audience` | `jwt` mode: required `aud` claim value |
| `identity.jwt_identity_claim` | `jwt` mode: the JSON Pointer to the account identity in the verified payload (default `/email`) |

## How Druks identifies a request

1. **Personal access token.** If an `Authorization` header is present, it must
   authenticate. A malformed or inactive bearer returns a 401. Druks does not
   continue to another mode.
2. **Header mode (`header`).** The edge authenticates the operator. The edge can
   be exe.dev, Teleport, or Cloudflare Access. It supplies exactly one nonblank
   `identity.header` value. Druks removes outer whitespace and maps the value to
   an account. Druks creates the account at first access.

   The edge controls who can access Druks. Account values are case-insensitive.
3. **JWT mode (`jwt`).** This mode uses the assertion channel from `header`
   mode. Its value is a signed JWT. Druks validates the RS256 signature
   against `identity.jwks_url`. It caches keys for one hour. A token signed with
   an unknown key ID makes Druks fetch the keys again at once.

   The token must be unexpired. `iss` and `aud` must match the configuration. Druks
   resolves `identity.jwt_identity_claim` in the verified payload and maps the
   selected value to an account. A validation error returns a 401 without token
   material. Druks uses a fixed RS256 configuration and does not negotiate it.
4. **No-authentication mode (`none`).** This mode has no authentication or
   identity edge. Druks resolves the only account. In an installation with no
   account, the first visit creates the operator account with the username
   `operator`. A provider connection does not create or rename an account.

   Druks refuses requests and startup if it finds more than one account in `none` mode.

## Choose a JWT claim

In JWT mode, `identity.jwt_identity_claim` uses
[JSON Pointer (RFC 6901)](https://www.rfc-editor.org/rfc/rfc6901.html).
Set the claim inside the existing `[identity]` table.

```toml
jwt_identity_claim = "/traits/email"
```

`/email` selects a top-level claim. `/traits/email` selects a nested claim.
`/people/0/email` selects a claim from the first object in an array.

Dots are literal key characters. Within a key, encode `/` as `~1` and `~` as
`~0`. For example, `/https:~1~1id.example~1email` selects the key
`https://id.example/email`.

Druks refuses invalid pointer syntax at startup in JWT mode. Druks does not
accept bare claim names or dot paths.

The selected value must be a nonblank string. Druks removes its outer
whitespace. A missing path, invalid traversal, or another result shape
returns a 401. Druks then creates no account.

After the restart, sign in through the proxy. Check the account in **Settings → People**. An invalid assertion must fail. See [Dashboard access](/fix/access).
