---
title: "Mailchimp"
---

## Connect an API key

A user with the role Manager, Admin, or Owner creates the
[API key](https://mailchimp.com/help/about-api-keys/) in Mailchimp. An Author
or a Viewer cannot.

1. In Mailchimp, click your profile icon and choose **Profile**. Click the
   **Extras** drop-down, then choose **API keys**.
2. Under **Your API Keys**, click **Create A Key**. Name the key, such as
   `druks`, and click **Generate Key**.
3. Click **Copy Key to Clipboard**. Mailchimp shows the key only once.
4. Paste the key as the API key on the Mailchimp card in
   **Settings → Connections**.

Druks checks the key with
[`GET /3.0/`](https://mailchimp.com/developer/marketing/api/root/list), and the
card shows the name of the account and the role of the user who created the
key, such as `manager`.

Check the expiration date and replace the key before it expires. Removing the user also removes their keys.

## Access

The key follows the creator’s current [role](https://mailchimp.com/help/manage-user-levels-in-your-account/) across the account. A Manager key can change contacts in every audience and send campaigns.
[Mailchimp keys](https://mailchimp.com/developer/marketing/api-concepts/authentication/api-keys) cannot limit access to specific endpoints.

[Mailchimp client](/clients/mailchimp)
