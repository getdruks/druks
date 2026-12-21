---
title: "Forgejo"
description: "Connect an access token of a Forgejo host and receive its pushes."
---

Druks has one Forgejo service: `forgejo`. It acts with one access token on one
Forgejo host, and receives the pushes of Forgejo webhooks. It reads the
[collections of skills](/configuration#skills) on that host. It is in an
installation when `[services.forgejo]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an access token

A token acts as its user in each repository that the user can reach. So make a
Forgejo user for Druks, and add it only to the repositories that Druks reads.

1. As that user, select **Settings → Applications**, then **Generate new
   token**.
2. Give the token a name, such as `Druks`.
3. Select the scopes `read:repository` and `read:user`.
4. Select **Generate token**, and copy the token. Forgejo shows it only once.
5. On the Forgejo card in **Settings → Connections → Services**, enter the host
   name of your Forgejo, such as `git.example.com`, and paste the token as the
   API key.

See [API usage](https://forgejo.org/docs/latest/user/api-usage/) and
[Token scopes](https://forgejo.org/docs/latest/user/authentication/token-scope/).
Forgejo takes the token in the header `Authorization: token <token>`. Druks
checks the token with `GET /api/v1/user`, and the card shows the login of the
user of the token.

## What the access token permits

`read:repository` reads each repository that the user of the token can see, and
`read:user` reads the user. Druks cannot narrow a token for an app, a step, or
a request, so `forgejo` gives no names for `access`.

A step of an App file that lists `forgejo.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy adds the token only to requests to the
host of the card, so the token never enters the box.

## Receive the pushes of a repository

1. In the repository, select **Settings → Webhooks**, then **Add webhook →
   Forgejo**.
2. In **Target URL**, enter:

   `https://<webhook-host>/_external/forgejo/events/`

3. Set **HTTP method** to `POST` and **POST content type** to
   `application/json`.
4. In **Secret**, enter a long random text.
5. In **Trigger on**, select **Push events**.
6. Select **Add webhook**.
7. Paste the secret in **Webhook secret** on the card.

Forgejo signs each delivery with the secret, and sends the signature in the
header `X-Forgejo-Signature`. See
[Webhooks](https://forgejo.org/docs/latest/user/webhooks/). Druks checks the
signature, and refuses a delivery with no signature or with another signature.
Druks deduplicates the deliveries by `X-Forgejo-Delivery`.

The webhook publishes `forgejo.repo_pushed`, when someone pushes to a branch. It
carries `repo`, the full name of the repository, such as `acme/skills`, and
`to_default_branch`, which is true for a push to the default branch of the
repository. Druks acknowledges each other event of Forgejo, and publishes
nothing for it.

## Forgejo in a Python app

`Forgejo.get_client()`, from `druks.services.forgejo`, gives the client of the
token on the host of the card. It makes these calls of the
[Forgejo API](https://forgejo.org/docs/latest/user/api-usage/). Each call names
the repository by its full name, such as `"acme/skills"`.

- `get_repo(repo)`: the repository, with its `default_branch`.
- `download_tarball(repo)`: the gzipped tarball of the default branch.

When Forgejo refuses a request, the client raises `ForgejoError`, from
`druks.services.forgejo`. Its message names the request, Forgejo's status, and
Forgejo's message.
