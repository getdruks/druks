---
title: "WhatsApp Cloud API"
---

## Connect a phone number

Use this service for Meta’s business API. To link WhatsApp to Druks Chat, use [WAHA](/services/waha).

1. In the [App Dashboard](https://developers.facebook.com/apps), create an app
   with the use case **Connect with customers through WhatsApp**, and connect
   it to a WhatsApp Business account. See Meta's
   [Get started](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started).
2. On the **API Setup** page of the app, copy the **Phone number ID** of the
   number that Druks sends from. Meta gives the account a test number. The test
   number sends only to the numbers on its recipient list on that page. To send
   to anyone, add a business number and register it: see
   [Business phone numbers](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/phone-numbers).
3. In [Business settings](https://business.facebook.com/settings/), under
   **System users**, add a system user. Assign it the app and the WhatsApp
   Business account.
4. Generate a token of the system user for the app, with the permission
   `whatsapp_business_messaging`. If you choose an expiration, paste a new
   token on the card before the token expires.
5. Paste the token as the API key, and the phone number ID, on the card in
   **Settings → Connections**.

Druks checks the token with
[`GET /<phone-number-id>`](https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/whatsapp-business-account-phone-number-api),
and the card shows the display number and the verified name of the number.

## Access

`whatsapp_business_messaging` allows sending from every number in every WhatsApp Business account assigned to the system user. The phone number ID selects the sender. Limit the system user to the required accounts.

The card needs no other permission. Meta's guide also adds
`business_management` and `whatsapp_business_management`. The second reads and
changes the account, its numbers, and its templates. Add them only when an app
calls such an endpoint with the token.

[WhatsApp Cloud events](/events/whatsapp-cloud) · [WhatsApp Cloud client](/clients/whatsapp-cloud)
