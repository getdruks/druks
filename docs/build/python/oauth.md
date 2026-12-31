---
title: "Declare OAuth sign-in"
---

Use `sign_in` for personal accounts. Use `oauth` for an app that an administrator installs. Both add a client ID and secret to the [service card](/build/python/service).

## Register a client

```python
from druks.services import Service, auth

class Acme(Service):
    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://acme.example/oauth/authorize",
            token_endpoint="https://acme.example/oauth/token",
            basic_auth=True,
            identity_endpoint="https://acme.example/oauth/userinfo",
            identity_scopes=("openid", "email"),
            identity_key="sub",
            extra_authorize_params={"access_type": "offline", "prompt": "consent"},
        )
```

- `basic_auth=True` sends the client secret using HTTP Basic. The default puts it in the request body.
- The authorization and token URLs can include card fields in braces, such as `{tenant_id}`.
- `identity_endpoint` returns the user’s details. Druks adds `identity_scopes` to the consent request. Override `Authentication.get_identity(access_token)` if you need a custom lookup.
- `identity_key` selects the field that identifies the provider account. A repeat sign-in by the same Druks user updates the matching connection, even if revoked. This key requires an identity endpoint or custom lookup.
- `extra_authorize_params` adds provider-specific consent parameters. By default, `read_grant` requires a refresh token.
- Override `get_consent_query`, `read_grant` or `is_grant_revoked` for a provider with different scope, token or error formats.

- Set `multiple_accounts=False` to replace the user’s other sign-ins to this service on a new sign-in.
- Override the service’s `get_callback_url()` when a provider requires a different redirect URL. Setup and sign-in use the same URL.

## Read a connection

A connection represents one signed-in provider account. Declare the scopes your app needs.

```python
from druks.apps import App

class NightWatch(App):
    name = "night_watch"
    acme = Acme.with_scopes("profile.read", "posts.write")
```

Pass the caller’s `Account`. In a workflow, use `self.account`. A [route](/build/python/routes) or [subject board](/build/python/subjects) can pass `account` when it has a caller. A subscriber that gets an ID loads the account with `await Account.get(id=account_id)`.

```python
connections = await NightWatch.acme.list_for_account(self.account)
for connection in connections:
    token = await connection.get_access_token()
```

One account can have several connections. Select the intended connection before you call a Python client. An empty list means no active sign-in.
For a stored ID, `await NightWatch.acme.get(connection_id)` returns a live connection or `None`. Check ownership before using a supplied ID.

Each connection has `id`, `account_id`, `login`, `connected_at` and `scopes`. The provider may omit scopes. Read identity details from `connection.row.identity`.
When you need only identity details, `await Acme.list_for_account(account)` requires no scope declaration.

See [connection ownership and renewal](/build/python/connection).

## Expose permissions to YAML

Set `access={"read": ("profile.read",)}` on a client with a configured service host. A [YAML step](/build/yaml/access) requests `acme.read`. A name can represent several scopes. For a service with no named grants, the step uses the slug alone.

Set `supports_narrow_tokens=False` if the provider issues only full tokens. Druks checks that the grant includes the requested scopes. **The sandbox then receives the permissions of the entire grant.**

## Install a service app

Use `oauth = auth.Oauth(...)`. Without `identity_key` this allows installation only. Supply `install_params` for the provider. Override `get_install_endpoint()` for a custom start page or `complete_install(tokens)` to check the installation and return extra secrets.

Read the service grant with `await Acme.get_grant()` and its token with `await Acme.get_access_token()` when using this authentication method.

## Revoke a grant

Druks ends access immediately on disconnect. Reinstalling replaces the service grant. Changing a plain card field revokes the service’s connections.

Set `revocation_endpoint` for providers that support RFC 7009. Druks submits the refresh token in the background and retries for about four minutes.
It skips remote revocation for managed services, missing refresh tokens and `invalid_grant` responses. Without a revocation endpoint the provider may continue to accept the token.
