---
title: "Cloudinary"
description: "Connect a Cloudinary API key, and see what it permits."
---

Druks has one Cloudinary service: `cloudinary`. It acts with one API key of a
Cloudinary product environment and the API secret of the key. It is in an
installation when an enabled app uses it or `[services.cloudinary]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In the Cloudinary Console, open **Settings**, then **API Keys**, and click
   **Generate New API Key**. See
   [Where do I find my Cloudinary API key and API secret credentials?](https://cloudinary.com/documentation/developer_onboarding_faq_find_credentials)
2. Copy the cloud name, and the API key and the API secret of the new key.
3. On the Cloudinary card in **Settings → Connections → Services**, paste the
   cloud name. Paste Cloudinary's API key as the **Cloudinary API key**, and
   its API secret as the **API key**.
4. Change the **API host** only when Cloudinary keeps the product environment
   in its EU or AP data center: `api-eu.cloudinary.com` or
   `api-ap.cloudinary.com`. See the
   [Admin API overview](https://cloudinary.com/documentation/admin_api_overview).

Druks checks the key with
[`GET /usage`](https://cloudinary.com/documentation/admin_api_usage), and the
card shows the plan of the product environment.

## What the API key permits

A key acts in its product environment with the permissions of its role. Folder
roles can limit a key to some folders, and a custom role can limit a key to
some methods of the Upload API and the Admin API. See
[Where do I find my Cloudinary API key and API secret credentials?](https://cloudinary.com/documentation/developer_onboarding_faq_find_credentials)
Druks checks the key with `GET /usage`, so its role must permit that method.
Druks cannot narrow the key for an app, a step, or a request, so `cloudinary`
gives no names for `access`.

A step of an App file that lists `cloudinary.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the API secret only on
requests to the API host of the card, so the secret never enters the box. The
step sends the key as the Basic password, such as
`-u "user:$CLOUDINARY_API_KEY"`, and the proxy sends Cloudinary `Basic` of the
Cloudinary API key of the card and the real API secret.

## Cloudinary in a Python app

`Cloudinary.get_client()`, from `druks.services.cloudinary`, gives the client
of the key. Its calls return Cloudinary's answer as it is:

- `upload_file(content, resource_type="image", params=None)`: upload the bytes
  of a file, with
  [`POST /<resource_type>/upload`](https://cloudinary.com/documentation/image_upload_api_reference_upload)
- `upload_url(url, resource_type="image", params=None)`: upload the file that
  Cloudinary fetches from `url`, with the same call
- `get_asset(asset_id)`: an asset, with
  [`GET /resources/<asset_id>`](https://cloudinary.com/documentation/admin_api_resources_get_details_of_a_single_resource_by_asset_id)
- `delete_asset(asset_id)`: delete an asset, with
  [`DELETE /resources`](https://cloudinary.com/documentation/admin_api_resources_delete_resources_by_asset_id)

`params` holds Cloudinary's upload parameters, such as `public_id` and
`overwrite`. An asset that a call returns names its `asset_id`, which
`get_asset` and `delete_asset` take.

`get_delivery_url(asset, transformation)` gives the URL that delivers an asset
that a call returned, with a transformation as Cloudinary writes it in a URL,
such as `c_scale,w_300`. It puts the transformation in the `secure_url` of the
asset, before the version. See
[Transformation URL syntax](https://cloudinary.com/documentation/image_transformations).
It sends no request, so the key never goes to Cloudinary's CDN. It raises
`ValueError` for a transformation that would cut the asset out of the path,
such as one with an empty part, `?`, `#` or a space, and for an asset whose
URL has no version.

Upload in a step. When the run resumes, Druks reads the asset from the
checkpoint of the step. An upload that runs again after an interruption
uploads the file again. Without a `public_id`, Cloudinary gives the second
upload a public ID of its own, so the product environment keeps two assets.
With a `public_id`, `overwrite` decides whether Cloudinary replaces the asset.
A delete that runs again sends the delete again.

When Cloudinary refuses a request, the client raises `CloudinaryError`, from
`druks.services.cloudinary`. Its message names the request, and Cloudinary's
status and error message. The client sends each request once, so a request
over Cloudinary's rate limit raises `CloudinaryError` too. See the
[Admin API overview](https://cloudinary.com/documentation/admin_api_overview).
