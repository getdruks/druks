---
title: "Supply a provider resource"
---

A resource is an item your app manages at a provider, such as a Cloudflare Worker.
Use a provider’s existing resource class when available.

```python
from druks.services.cloudflare import Cloudflare

worker = Cloudflare.Workers(site.id)
await worker.create()
state = await worker.update(domain="www.example.com")
```

## Define a resource for a new service

Nest the resource under its [service](/build/python/service). Implement the provider calls inside these methods. This example shows their signatures.

```python
from druks.services import Resource, Service, auth

class Hosting(Service):
    host = "api.hosting.example"

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    class Sites(Resource):
        async def create(self) -> None: ...
        async def update(self, *, domain: str | None) -> dict | None: ...
        async def delete(self) -> None: ...
```

- Pass the app’s key when creating the resource object. Druks keeps it in `key`. Use `name` with the provider. It includes the service’s `resource_prefix` from `druks.toml`.
- To derive a name, pass the derived value to `super().__init__`. The resource slug defaults to the class name in snake case. Set `slug` to override it.
- Update one attribute at a time. Pass `None` to remove it. Deleting a missing resource must succeed.
- Handle `ResourceError` and provider SDK errors. `ResourceError.reason` explains the failure. There is no `status_code` if the provider did not respond.

The only other public method you can declare is `get_token`. Use the provider SDK with that token for other calls.

## Select the token

**By default a resource uses the service card’s only secret.** This can grant access to more than one resource. Override `get_token` if the card has multiple secrets or you can issue a resource-specific token. Return the token and its expiry. Druks caches it until shortly before expiry.

```python
value, expires_at = await worker.get_token()
```

## Give a sandbox access

Add the resource’s secrets to the [workspace](/build/python/workspace).

```python
from druks.workspaces import RepoWorkspace

class SiteWorkspace(RepoWorkspace):
    @classmethod
    async def get_secrets(cls, site):
        worker = Cloudflare.Workers(site.id)
        return [*await super().get_secrets(site), *await worker.get_secrets()]
```

The sandbox gets a placeholder named `CLOUDFLARE_API_TOKEN`. The proxy supplies the token only to the service host. A sandbox can use one resource per service.

For a registered resource, Druks calls its `get_token()`. Other requests use `Authentication.issue_token(resources, name=..., access=...)`. An override must accept both `access` and `sign_in` as keyword arguments. `access` defaults to `""`. For a personal grant with an access level, Druks also passes the person’s vault row as `sign_in`. The default implementation refuses that case with `MissingSecretError`.

For a service credential, the default checks for a named secret, then the installed app’s token. Without either, an unknown field or an ambiguous choice raises `MissingSecretError`. A request without a field name can use the card’s only secret.
Override this method to restrict access or issue another token. Return the token and its expiry. Raise `MissingSecretError` if a person must act first.

## Prepare a sandbox

A service can override the async class method `prepare_sandbox(cls, host, connection)`. For example, GitHub sets the Git author.

Druks calls the method for each sign-in before a Chat turn. Before an agent call, it also passes each service credential supplied by the workspace. An installation credential has `connection.account_id = None`.
An exception stops the turn or call. Catch and log only errors the sandbox can tolerate.
