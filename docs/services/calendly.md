---
title: "Calendly"
---

## Connect a personal access token

1. Sign in to Calendly as the user whose event types your apps use. Open the
   **Profile menu**, select **Developer**, then
   [**Personal access tokens**](https://calendly.com/app/developer?tab=personal_access_tokens),
   and select **Create personal access token**. See
   [Personal Access Tokens](https://developer.calendly.com/docs/authentication/how-to-authenticate-with-personal-access-tokens).
2. Name the token, and select the scopes that your apps need:
   - `users:read` for the connection check and `get_current_user`
   - `event_types:read` for `list_event_types`
   - `scheduled_events:read` for `list_scheduled_events` and `list_invitees`,
     and to receive the invitees of a webhook subscription
   - `scheduling_links:write` for `create_scheduling_link`
   - `webhooks:write` for `create_webhook_subscription` and
     `delete_webhook_subscription`
3. Enter the code that Calendly sends to your email, and copy the token.
   Calendly shows it only once.
4. Generate a webhook signing key with `openssl rand -hex 32`.
5. On the Calendly card in **Settings → Connections**, paste the
   token as the API key, and the key as the webhook signing key.

Druks checks the token with
[`GET /users/me`](https://developer.calendly.com/api-docs/calendly-api/users/get-current-user),
and the card shows the email of the user. Calendly refuses a token without
`users:read` with HTTP 403, and the message of the card names the scope.

Calendly revokes the token when the user changes the login email, the password,
or the login method of the account. Paste a new token on the card then. See the
[Frequently Asked Questions](https://developer.calendly.com/docs/getting-started/frequently-asked-questions).

## Access

Calendly enforces both the user’s role and the [token scopes](https://developer.calendly.com/docs/authentication/scopes).
Older tokens without scopes have full user access.

| Who | Scheduled events | Webhook subscription |
| --- | --- | --- |
| Member | Own events with `user` in `params` | `"scope": "user"` |
| Group admin | Events in that group | `"scope": "group"` |
| Organization admin or owner | All events with `organization` in `params` | `"scope": "organization"` or `"scope": "group"` |

For HTTP 403 `Permission Denied`, check the role, token scopes and [webhook requirements](https://developer.calendly.com/docs/webhooks/overview#check-requirements).

[Calendly events](/events/calendly) · [Calendly client](/clients/calendly)
