---
title: "Use a connection as a subject"
---

Set `subject = Connection` on a [workflow](/build/python/subjects). Import `Connection` from `druks.services`.
The run belongs to the account that signed in. Only that account sees it.
Use the existing connection ID for your records. Druks keeps the identity after revocation.

## Check permission

In Settings, users choose which apps and Workflow files may run on each sign-in.
Druks lists apps with a connection workflow. You can also request permission explicitly when your app uses another person’s sign-in.

```python
class NightWatch(App):
    name = "night_watch"
    acme = Acme.with_scopes("posts.write", is_allowed_by_person=True)
```

**Your app must check that `connection.row.apps` includes its name.** The declaration makes the option visible in Settings. It does not enforce that choice.

## Connect or reconnect

Open `/api/oauth/acme/connect` in the user’s browser. For self-hosted OAuth clients, register `https://<dashboard-host>/api/oauth/callback` with the provider.

- To return to an app page, add `?next=/night_watch/accounts`. Use a path starting with `/` and no scheme or host.
- To request new scopes, add `?connection=<id>`. Druks requests the combined scopes of installed apps.
- Only the owner can reconnect or revoke a personal connection. Other accounts receive HTTP 404. Renewed consent reuses the ID and replaces the tokens. A matching identity can also restore a revoked connection.

## Follow changes

Subscribe in `subscribers.py`. All three signals include `provider`, `connection_id` and `account_id`.

| Signal | When |
| --- | --- |
| `oauth.connected` | Consent completes. `reconsent` is true when Druks reused a connection. |
| `oauth.apps_changed` | The owner changes the allowed apps or Workflow files. `apps` contains the current list. |
| `oauth.disconnected` | A grant ends. A service grant can have no account. |

```python
from druks.signals import subscribe

@subscribe("oauth.connected", provider="acme")
async def adopt_sign_in(
    provider: str, connection_id: str, account_id: str, reconsent: bool
) -> None:
    if not reconsent:
        WatchedAccount.adopt(connection_id, account_id)
```

Disconnecting a service or changing a plain field revokes its personal connections. Rotating a secret preserves them. Revoked connections remain visible in Settings history. [Connection lookups](/build/python/oauth#read-a-connection) return only active connections.

## Refresh a token

Call `await connection.get_access_token()` from a step or `prepare()`, outside `atomic()`.
Druks normally renews a token when fewer than five minutes remain. Concurrent requests for the same scopes share the refresh.
For `OauthRefreshError`, ask the user to reconnect.

- `scopes=("profile.read",)` requests a subset of the grant. [Some providers](/build/python/oauth#expose-permissions-to-yaml) always issue full tokens.
- `min_ttl_seconds=1800` requests at least 30 minutes of remaining validity. If the provider offers only shorter tokens, Druks logs a warning and returns a fresh token.
