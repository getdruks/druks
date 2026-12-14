---
title: "WordPress"
description: "Connect an application password of a WordPress site, and see what it permits."
---

Druks has one WordPress service: `wordpress`. It acts on one WordPress site
that you host, as one user of the site, with an application password of the
user. It is in an installation when an enabled app uses it or
`[services.wordpress]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an application password

1. Give the user that your apps act as the **Author** role. See
   [What the application password permits](#what-the-application-password-permits).
2. In wp-admin, open **Users**, edit the user, and add an application password
   under **Application Passwords**. Copy the password. See
   [Basic Authentication with Application Passwords](https://developer.wordpress.org/rest-api/using-the-rest-api/authentication/#basic-authentication-with-application-passwords).
3. On the WordPress card in **Settings → Connections → Services**, enter the
   domain of the site, such as `blog.example.com`, with no `https://`, path, or
   port. Enter the username of the user, and paste the application password as
   the API key. The password that the user signs in with does not go on the
   card.

WordPress gives application passwords only to a site that it serves over
HTTPS, and a site can turn them off. See the
[Application Passwords integration guide](https://make.wordpress.org/core/2020/11/05/application-passwords-integration-guide/).

Druks checks the password with
[`GET /wp/v2/users/me`](https://developer.wordpress.org/rest-api/reference/users/),
and the card shows the display name and the roles of the user.

Druks calls the REST API at `https://<domain>/wp-json/`, so the site needs
pretty permalinks. See [Key concepts](https://developer.wordpress.org/rest-api/key-concepts/).
The client follows no redirect. When the domain redirects, such as
`example.com` to `www.example.com`, enter the domain that it redirects to.

## What the application password permits

Each request with the application password acts as its user, with the role of
the user. Author is the narrowest role that can upload media and publish posts.
It can publish and manage the posts of the user. A Contributor can write drafts,
but cannot upload media or publish them. An Editor can also publish and change
the posts of other users. See
[Roles and Capabilities](https://wordpress.org/documentation/article/roles-and-capabilities/).
Druks cannot narrow the password for an app, a step, or a request, so
`wordpress` gives no names for `access`.

A step of an App file that lists `wordpress.api_key` in `secrets` holds the
whole reach of the password. The secrets proxy puts in the password only on
requests to the domain on the card, so the password never enters the box. The
step sends the password as the Basic password, after the username, and the
proxy sends WordPress `Basic` of the username on the card and the real
password:

```yaml
steps:
  - name: list_drafts
    run: curl -s -u "ana:$WORDPRESS_API_KEY" "https://blog.example.com/wp-json/wp/v2/posts?status=draft"
    secrets: [wordpress.api_key]
```

## WordPress in a Python app

`Wordpress.get_client()`, from `druks.services.wordpress`, gives the client of
the site. Its calls return WordPress's answer as it is:

- `list_posts(params=None)`: each post that `params` selects, from every page
  of [`GET /wp/v2/posts`](https://developer.wordpress.org/rest-api/reference/posts/#list-posts)
- `get_post(post_id, params=None)`: one post, with
  [`GET /wp/v2/posts/<id>`](https://developer.wordpress.org/rest-api/reference/posts/#retrieve-a-post)
- `create_draft(fields)`: a new draft, with
  [`POST /wp/v2/posts`](https://developer.wordpress.org/rest-api/reference/posts/#create-a-post)
- `update_draft(post_id, fields)`: new fields for a draft, with
  [`POST /wp/v2/posts/<id>`](https://developer.wordpress.org/rest-api/reference/posts/#update-a-post)
- `upload_media(filename, content)`: the bytes of a file, such as an image, as
  a new media item, with
  [`POST /wp/v2/media`](https://developer.wordpress.org/rest-api/reference/media/#create-a-media-item)
- `publish_post(post_id)`: the post, published, with
  [`POST /wp/v2/posts/<id>`](https://developer.wordpress.org/rest-api/reference/posts/#update-a-post)

`params` holds WordPress's query parameters, such as `status` and `context`.
`fields` holds the fields of a post, such as `title`, `content`, `slug`,
`categories`, `tags`, and `featured_media`. `create_draft` sets `status` to
`draft`, so only `publish_post` publishes a post. `update_draft` first reads
the post and refuses a post that is not a draft, and it sends no `status`. A
step that runs again after the post is published thus does not take the post
offline. Another editor can still publish the post between the read and the
write.

This code uploads the bytes of a JPEG in `image`, makes a draft with the image
as its featured media, and then publishes the draft:

```python
from druks.services.wordpress import Wordpress

client = await Wordpress.get_client()
media = await client.upload_media("cover.jpg", image)
draft = await client.create_draft(
    {"title": "Spring menu", "content": "<p>Asparagus is back.</p>", "featured_media": media["id"]}
)
await client.publish_post(draft["id"])
```

Call the client in a step. When the run resumes, Druks reads the answer from
the checkpoint of the step. WordPress takes no idempotency key. A step that
runs again after an interruption sends its calls again: `create_draft` makes
another draft, and `upload_media` makes another media item.

When WordPress refuses a request, the client raises `WordpressError`, from
`druks.services.wordpress`. Its message names the request, and WordPress's
status, error code, and message. The client sends each request once. See
[the error of the REST API](https://developer.wordpress.org/rest-api/extending-the-rest-api/adding-custom-endpoints/).
