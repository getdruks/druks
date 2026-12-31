---
title: "Attio"
---

## Connect an access token

A workspace admin creates the access token in Attio. Attio's help calls it an
[API key](https://attio.com/help/apps/other-apps/generating-an-api-key).

1. In Attio, open the menu beside the name of the workspace, and click
   **Workspace settings**. On the **Developers** tab, click
   **+ New access token**, and give the token a name.
2. Under **Scopes**, give the token the scopes that your apps need:
   - `record_permission:read` and `object_configuration:read` for
     `query_records`
   - `record_permission:read-write` and `object_configuration:read` for
     `assert_record`
   - `list_entry:read-write` and `list_configuration:read` for `assert_entry`
   - `note:read-write`, `record_permission:read`, and
     `object_configuration:read` for `create_note`

   Give the token `record_permission:read-write` in place of
   `record_permission:read` only when an app makes or changes records.
3. Copy the access token. Paste it as the API key on the Attio card in
   **Settings → Connections**.

Druks checks the token with
[`GET /v2/self`](https://docs.attio.com/rest-api/endpoint-reference/meta/identify),
and the card shows the name of the workspace. The token does not expire. When
an admin deletes it, paste a new access token on the card.

## Access

The token grants workspace-wide access within the selected scopes. An Attio admin can change these scopes without replacing the token in Druks.

[Attio client](/clients/attio)
