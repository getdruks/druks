---
title: "Give an instruction a service secret"
---

Declare the credential’s destination on the [service](/build/python/service). Give the [instruction](/build/python/instructions) only the fields it needs. This example uses the `ReportOutput` contract.

```python
from pydantic import BaseModel, Field, SecretStr

from druks.apps import App
from druks.services import Service, auth
from druks.workflows import Instruction

class Acme(Service):
    host = "api.acme.example"

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(title="Webhook secret")

class NightWatch(App):
    name = "night_watch"

    write_report = Instruction(
        prompt="night_watch/write_report.md",
        contract=ReportOutput,
        secrets=(Acme.fields.api_key,),
    )
```

## Restrict the destination

`Acme.fields` exposes service settings and authentication fields. The sandbox receives a placeholder in `ACME_API_KEY` and any plain facts, such as `ACME_ACCOUNT_ID`. The proxy sends the real key only to `api.acme.example`. The agent has no access to the unlisted `webhook_secret`.

By default, the proxy sets `Authorization: Bearer <key>`. Override `Authentication.get_authorization` for a different format. For an unprefixed header, use `auth.ApiKey(header="x-api-key")` or set `header` on `auth.Oauth`.

Use `host = "{region}.acme.example"` if a `region` field on the card selects the host. For `region="eu"`, the proxy sends credentials only to `eu.acme.example`. Validate this field. Reject a scheme, path or port.

Druks refuses to load an instruction that lists a field that is not a secret.
It also refuses a field of a service with no `host`, or of a service that
declares `jwt`. If a service with `required = False` is not connected, the
sandbox gets no variable for it. The prompt must handle that case.

## Grant access for one call

Pass `secrets=(Acme.fields.api_key,)` on a call to add a credential for that call only. A missing credential fails the call before startup, even for an optional service.

With `steps_reuse_sandbox = True`, Druks reuses a sandbox only for calls with the same secrets. A changed set starts a fresh sandbox. Earlier local files are then unavailable.

For a credential that depends on the subject, such as one account's connection,
override [`get_secrets(subject)`](/build/python/workspace) on the workspace.

**Check ownership before passing a personal sign-in.** Druks does not check the owner of `SandboxSecret`. Use only the run account’s sign-in.

```python
from druks.sandbox import SandboxSecret

secret = SandboxSecret(name="acme", secret_id=connection.id, host=Acme.host)
result = await NightWatch.write_report(secrets=(secret,), repo=repo, findings=findings)
```

A call requires a `host` for each `SandboxSecret`. The proxy replaces the `ACME` placeholder with a fresh token only for that host. For `github.com`, the placeholder is `GH_TOKEN`. The [GitHub token](/build/python/workspace) is read-only unless you request write access.

[YAML access rules](/build/yaml/access) check ownership automatically.
