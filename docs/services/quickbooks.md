---
title: "QuickBooks Online"
---

## Connect an app of Intuit

Use separate [credentials](https://developer.intuit.com/app/developer/qbo/docs/get-started/get-client-id-and-client-secret) for sandbox and production.

1. On the [Intuit Developer portal](https://developer.intuit.com/), create an
   app with the scope `com.intuit.quickbooks.accounting`.
2. Open **My Hub → App dashboard**, then the app, then **Keys and
   credentials**. For a company in production, choose **Production**, and fill
   in the Production Key questionnaire: Intuit shows the Production keys after
   it approves the questionnaire. For a sandbox company, choose
   **Development**.
3. Add the redirect URI `https://<dashboard-host>/api/oauth/callback` to the
   app.
4. Turn on **Show credentials**, and copy the **Client ID** and the **Client
   secret**.
5. Find the company ID of the QuickBooks company: in QuickBooks, press
   Ctrl + Alt + ?, or Control + Option + ? on a Mac. See
   [Find your QuickBooks Online company ID](https://quickbooks.intuit.com/learn-support/en-us/help-article/customer-company-settings/find-quickbooks-online-company-id/L7lp8O9yU_US_en_US).
6. On the QuickBooks Online card in **Settings → Connections**,
   paste the company ID, the client ID and the client secret. For a sandbox
   company, enter `sandbox-quickbooks.api.intuit.com` as the API host.
7. Each person connects the company in **Settings → Connections**: they sign
   in to Intuit, and give the app access to that company.

Production uses `quickbooks.api.intuit.com`.
Druks requests [identity scopes](https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/openid-connect) `openid`, `profile` and `email`.
It verifies the selected [company](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/companyinfo) before saving the connection.
If Intuit returns [`invalid_grant`](https://developer.intuit.com/app/developer/qbo/docs/develop/troubleshooting/oauth-errors), reconnect the company.

## Access

**The [accounting scope](https://developer.intuit.com/app/developer/qbo/docs/learn/scopes) includes write access.**
`quickbooks.accounting` requests `com.intuit.quickbooks.accounting`.
It covers all accounting records the user can access in that company, including estimates.

A [YAML step](/build/yaml/access) uses `QUICKBOOKS` as a placeholder.
The proxy supplies the token only to the API host. Request JSON with `-H "Accept: application/json"`.

[QuickBooks Online client](/clients/quickbooks-online)
