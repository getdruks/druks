from druks.services import Service, auth

from .constants import GRAPH_VERSION


class MetaOauth(Service):
    """A Meta app that a person installs with Facebook Login. Each Meta service with an
    install signs in here."""

    abstract = True

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint=f"https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth",
            token_endpoint=f"https://graph.facebook.com/{GRAPH_VERSION}/oauth/access_token",
        )
