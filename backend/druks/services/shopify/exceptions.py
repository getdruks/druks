from druks.exceptions import DruksError


class ShopifyError(DruksError):
    """Shopify did not accept a request. The message names the request and Shopify's errors:
    the message of an HTTP status, the message of each error of a query, or the field and the
    message of each user error of a mutation."""
