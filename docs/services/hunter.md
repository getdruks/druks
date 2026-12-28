---
title: "Hunter"
---

## Connect an API key

1. Sign in to Hunter as the user whose credits your apps spend. On the
   [API keys](https://hunter.io/api-keys) page, create a key for Druks.
2. Paste the key as the API key on the Hunter card in **Settings → Connections**.

Druks checks the key with
[`GET /account`](https://hunter.io/api-documentation/v2#account), which costs
no credits, and the card shows the email of the user and the name of the plan.

Hunter can delete unused Free account keys. Replace an invalid key if Hunter returns HTTP 401.

## Access

The key can call every [Hunter endpoint](https://hunter.io/api-documentation/v2) as its creator. This includes editing leads, lists and sequences and creating or deleting API keys.

Searches and verifications use [team credits](https://hunter.io/api-documentation/v2#mcp-credits).
Check the balance with `GET /account`.

[Hunter client](/clients/hunter)
