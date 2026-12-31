---
title: "LinkedIn"
---

## What LinkedIn must approve

- The app needs the
  [Community Management API](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/community-management-api-migration-guide)
  at the **Standard tier**. LinkedIn first gives the Development tier, which
  sends no notifications. A super admin of your Page must verify the app
  before you request access.
- The install asks for two permissions of that product.
  `rw_organization_admin` reads the role of the member and creates the
  subscription to the notifications. `r_organization_social_feed` reads each
  comment.
- The member who approves the install must have the approved `ADMINISTRATOR`
  role on the Page. See
  [Organization Access Control by Role](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/organizations/organization-access-control-by-role).

## Connect the Page

Save the client secret in Druks before LinkedIn checks the webhook.

1. In the [LinkedIn Developer Portal](https://www.linkedin.com/developers/apps),
   open your app. In the **Auth** tab, add the redirect URL
   `https://<dashboard-host>/api/oauth/callback`.
2. On the LinkedIn card in **Settings → Connections**, paste:
   - the application ID: the number in the address of the app, such as
     `212345678` in `https://www.linkedin.com/developers/apps/212345678/auth`
   - the organization ID: the number in the address of the admin view of the
     Page, such as `2414183` in `https://www.linkedin.com/company/2414183/admin/`
   - the **Client ID** and the **Primary Client Secret** of the app, from its
     **Auth** tab
3. Save the card.
4. In the **Webhooks** tab of the app, register the address
   `https://<webhook-host>/_external/linkedin/events/`. Use the public HTTPS address configured in `urls.webhook_host` or `urls.endpoint`. Druks uses the client secret to answer LinkedIn’s check. See
   [Webhooks](https://learn.microsoft.com/en-us/linkedin/shared/api-guide/webhook-validation).
5. Select **Continue to LinkedIn**. Sign in to LinkedIn as an administrator of the
   Page, and allow the access.

Druks checks the administrator role and subscribes the Page to [organization notifications](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/organizations/organization-social-action-notifications). If either step fails, Druks saves no grant.

## Access

Druks uses the administrator’s grant to check roles, subscribe and read comments. The `rw_organization_admin` permission also permits Page management.
YAML steps cannot use the grant.

The subscription requires a valid grant and an active Page administrator.
Check the [token lifetime](https://learn.microsoft.com/en-us/linkedin/shared/authentication/programmatic-refresh-tokens) and select **Change access at LinkedIn** before the grant expires.
**Disconnect** removes access in Druks. Revoke access in LinkedIn separately.

[LinkedIn events](/events/linkedin)
