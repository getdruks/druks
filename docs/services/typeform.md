---
title: "Typeform"
---

## Connect a personal access token

1. Sign in to Typeform as the user whose forms your apps use. In the menu next
   to your name, click **Account**, then **Personal tokens**, then
   **Generate a new token**. See
   [Personal access token](https://www.typeform.com/developers/get-started/personal-access-token/).
2. Name the token, and select the
   [scopes](https://www.typeform.com/developers/get-started/scopes/) that your
   apps need:
   - `accounts:read`, which Druks checks the token with
   - `forms:read` for `get_form`
   - `responses:read` for `list_responses`
   - `webhooks:write` for `create_webhook` and `delete_webhook`
3. Generate a webhook signing secret with
   `openssl rand -hex 32`.
4. On the Typeform card in **Settings → Connections**, paste the
   token as the API key, and the secret as the webhook signing secret. Leave
   the API host empty, unless your account keeps its responses in Typeform's EU
   Responses Data Center. See [The API host](#the-api-host).

Druks checks the token with `GET /me` at the API host of the card, and the card
shows the alias and the email of the account. See
[Get hands-on with practice requests](https://www.typeform.com/developers/get-started/hands-on/).

## The API host

The card takes one of the hosts of Typeform's API, and each call of Druks goes
to that host:

- `api.typeform.com`, which the card takes when you leave the API host empty
- `api.eu.typeform.com` or `api.typeform.eu`, for an Enterprise account with
  Typeform's EU Responses Data Center. Ask your Customer Success Manager at
  Typeform which one.

Typeform keeps the responses of an account in one region. At the host of
another region, `list_responses` finds no response, and a webhook that
`create_webhook` adds there does not work. `get_form` finds the form at
`api.typeform.com` and at `api.eu.typeform.com`, and the `responses` link in
its `_links` names the host of the responses of the form. The new EU region, at
`api.typeform.eu`, has tokens of its own. See
[Interacting with the EU Responses Data Center](https://www.typeform.com/developers/get-started/responses-data-center/).

## Access

The token inherits its owner’s access within the selected scopes. Use only the scopes required by your apps.

[Typeform events](/events/typeform) · [Typeform client](/clients/typeform)
