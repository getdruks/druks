---
title: "Brevo"
---

## Connect an API key

1. [Verify your sender address](https://developers.brevo.com/docs/getting-started-with-senders-and-domains) in Brevo.
2. On the [API keys](https://app.brevo.com/settings/keys/api) page of Brevo,
   click **Generate a new API key**, and name the key.
3. Choose **Restricted access**, and give the key only the
   [permissions](https://help.brevo.com/hc/en-us/articles/40158277171474-About-API-key-permissions)
   that your apps need:
   - **Read** on **Account**. Druks checks the key with it, so each key needs
     it.
   - **Read** on **Contacts** for `get_contact`, or **All** for
     `create_contact` and `update_contact`
   - **All** on **Transactional email** for `send_email`. **Read** sends no
     email.
4. Click **Generate**, and copy the key. Brevo shows the key once.
5. Paste the key as the API key on the Brevo card in **Settings → Connections**.

Druks checks the key with
[`GET /v3/account`](https://developers.brevo.com/reference/get-account), and
the card shows the name of the company and the login email of the account.

If your account blocks unknown IP addresses, add the Druks server’s outbound IP address to [Authorized IPs](https://developers.brevo.com/docs/ip-security).

## Access

Each permission applies to the whole account. **All** on **Contacts** lets your apps read, change and delete contacts in every list.

[Brevo client](/clients/brevo)
