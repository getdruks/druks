---
title: "OAuth identity for external MCP servers"
---

When you connect or reconnect an [external MCP server](/operate/mcp) with OAuth, Druks records the account at the provider. It tries these sources in order:

1. The ID token in the token response. Druks checks its issuer, audience,
   time claims, and nonce. The token comes directly from the token endpoint
   over TLS. Thus, Druks does not check its signature.
2. The userinfo endpoint, if it is on the identity issuer's origin. Druks
   does not follow redirects.

Druks stores the issuer, the `sub` claim, the source, and the name and email
if they are present. It stores `email_verified` only if the provider sends a
Boolean.

`identity_status` is `resolved`, `unavailable` if the provider has no source, or
`failed`. A failed lookup does not change the connection.
`identity_error` records the reason for a failed lookup, such as an HTTP
status or an invalid identity response. It contains no provider response
body or token. The log carries the underlying error. A reconnect records a
new outcome.

The identity comes from the authorization server itself if it offers `openid`.
It comes from the OpenID provider at the origin root if that provider has the
same authorization and token endpoints. If a provider offers `openid`, Druks
adds `openid`, `email`, and `profile` to the requested scopes. It registers its
client with the same scopes.

Druks stores the `scope` field of the token response as the granted scopes.
If the field is missing, Druks assumes the provider granted the requested scopes. If the
field is missing and Druks requested no scopes, the value is `null`. These details do not change account ownership or login. Software Factory uses them to identify a Jira assignee or the person who moved a ticket. See [build accounts](/use/assignment).
