---
title: "Forgejo"
---

## Connect an access token

Create a Forgejo user for Druks. Add it only to repositories that Druks needs to read.

1. As that user, select **Settings → Applications**, then **Generate new
   token**.
2. Give the token a name, such as `Druks`.
3. Select the scopes `read:repository` and `read:user`.
4. Select **Generate token**, and copy the token. Forgejo shows it only once.
5. On the Forgejo card in **Settings → Connections**, enter the host
   name of your Forgejo, such as `git.example.com`, and paste the token as the
   API key.

See [API usage](https://forgejo.org/docs/latest/user/api-usage/) and
[Token scopes](https://forgejo.org/docs/latest/user/authentication/token-scope/).
Druks checks the token with `GET /api/v1/user`. Check the username on the service page.

## Access

`read:repository` covers all repositories visible to this user. `read:user` lets Druks verify the account.

[Forgejo events](/events/forgejo) · [Forgejo client](/clients/forgejo)
