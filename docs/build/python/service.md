---
title: "Declare a service in Python"
---

A service gives an installation one connection card for a tool. Check the [service directory](/services) first. If Druks already supports the service, import its class, such as `from druks.services.gmail import Gmail`. Include any required package extra, such as `druks[cloudflare]`.

Use [app settings](/build/python/settings) for a credential that only your app needs.

## Add a service

Declare a class in `services.py`. Package an optional `logo.svg` beside it. Services in the module share the logo. A provider with several integrations can share an `abstract = True` base. Only its concrete subclasses register cards.

```python
import base64

from pydantic import BaseModel

from druks.services import Service, auth

class Acme(Service):
    description = "Reads account activity from Acme."
    docs = "https://docs.example.com/acme"
    host = "api.acme.example"
    mcp_host = "mcp.acme.example"
    required = False

    class Settings(BaseModel):
        email: str

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login) -> str:
            credentials = f"{login.identity['email']}:{login.secrets['api_key']}"
            return f"Basic {base64.b64encode(credentials.encode()).decode()}"
```

Druks derives the slug from the class name (`GoogleCalendar` → `google_calendar`). The slug identifies stored credentials. Set `slug` explicitly to preserve it across a class rename. Use `title` for special capitalization. The card links to `docs` unless [configuration manages the card](/connect/access).

## Choose authentication

Use the exact field and type for each supported method.

| Field | Declaration | Credential |
| --- | --- | --- |
| `api_key` | `auth.ApiKey()` | API key |
| `jwt` | `auth.Jwt()` | PEM private key |
| `oauth` | `auth.Oauth(...)` | An app that the administrator installs |
| `sign_in` | `auth.SignIn(...)` | A client for personal sign-ins |

Both [OAuth options](/build/python/oauth) add the client ID and secret. Choose only one. A service acts with one installation credential at a time. Installing its OAuth app replaces a pasted key. Pasting a key revokes the installation grant.

To offer a shared key or personal sign-ins, declare both `api_key` and `sign_in`. The card holds one at a time. Saving a key signs everyone out. Saving the sign-in client removes the key.

Define `get_client(cls, connection=None)` for that service. Use the supplied connection for a personal request and the card’s key when the caller omits it. With a database session, use `await cls.has_sign_in(session)` to check whether the card holds a sign-in client.

If the provider signs webhooks with a credential field, set `webhook_secret_stored_in` to that field’s name.

Use `Settings` only for additional fields. Druks encrypts `SecretStr` values and stores plain fields in `identity`. A field with a default can stay empty.

## Check the connection

An optional `verify(cls, settings)` async class method checks submitted credentials before Druks stores them. Return a dictionary of verified account details. Raise `ServiceConnectError` with a safe message if verification fails. Druks also checks pasted keys daily. Raise `ServiceStoppedError` when the provider rejects a stored key so admins see **Needs attention**.

- `await Acme.is_connected()` checks whether Druks has the required credentials.
- `await Acme.get()` returns the stored card or raises `ServiceNotConnectedError`.
- With `required = False`, `druks doctor` reports a missing connection as a note.

## Offer an account picker

If an installation grants access to several accounts, implement the async class method `list_granted_accounts(cls)`. Return a dictionary of account IDs to display names in a stable order. Return `{}` before installation. An App file can then use your [service slug as a field type](/build/yaml/service-accounts).

## Authorize requests

The example uses HTTP Basic. Omit `get_authorization` for a bearer token. Use `auth.ApiKey(header="x-api-key")` for a custom key header. The [sandbox proxy](/build/python/secrets) sends credentials only to `host`.

Set `mcp_host` when the service also authenticates to an MCP server. With OAuth, each account uses its own sign-in. For a pasted login, only the default account uses the installation credential. Other accounts connect separately.

Mount any app-specific endpoints under `/api/apps/<app>/services/<slug>/` using [app routes](/build/python/routes).
