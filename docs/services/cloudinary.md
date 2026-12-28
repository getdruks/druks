---
title: "Cloudinary"
---

## Connect an API key

1. In the Cloudinary Console, open **Settings**, then **API Keys**, and click
   **Generate New API Key**. See
   [Where do I find my Cloudinary API key and API secret credentials?](https://cloudinary.com/documentation/developer_onboarding_faq_find_credentials)
2. Copy the cloud name, and the API key and the API secret of the new key.
3. On the Cloudinary card in **Settings → Connections**, paste the
   cloud name. Paste Cloudinary's API key as the **Cloudinary API key**, and
   its API secret as the **API key**.
4. Change the **API host** only when Cloudinary keeps the product environment
   in its EU or AP data center: `api-eu.cloudinary.com` or
   `api-ap.cloudinary.com`. See the
   [Admin API overview](https://cloudinary.com/documentation/admin_api_overview).

Druks checks the key with
[`GET /usage`](https://cloudinary.com/documentation/admin_api_usage), and the
card shows the plan of the product environment.

## Access

The key’s role must allow `GET /usage` for the connection check.
Use folder roles to limit access to specific folders or a custom role to limit Upload and Admin API calls.

[Cloudinary client](/clients/cloudinary)
