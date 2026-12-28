---
title: "WordPress"
---

## Connect an application password

1. Choose a WordPress user. Give them the [role](#access) required for your app.
2. In wp-admin, open **Users**, edit the user, and add an application password
   under **Application Passwords**. Copy the password. See
   [Basic Authentication with Application Passwords](https://developer.wordpress.org/rest-api/using-the-rest-api/authentication/#basic-authentication-with-application-passwords).
3. On the WordPress card in **Settings → Connections**, enter the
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

## Access

Each request with the application password acts as its user, with the role of
the user. Author is the narrowest role that can upload media and publish posts.
It can publish and manage the posts of the user. A Contributor can write drafts,
but cannot upload media or publish them. An Editor can also publish and change
the posts of other users. See
[Roles and Capabilities](https://wordpress.org/documentation/article/roles-and-capabilities/).
In this YAML step, replace `ana` and `blog.example.com` with the username and domain on your card.

```yaml
steps:
  - name: list_drafts
    run: curl -s -u "ana:$WORDPRESS_API_KEY" "https://blog.example.com/wp-json/wp/v2/posts?status=draft"
    secrets: [wordpress.api_key]
```

[WordPress client](/clients/wordpress)
