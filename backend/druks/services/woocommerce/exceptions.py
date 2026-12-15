from druks.exceptions import DruksError


class WoocommerceError(DruksError):
    """WooCommerce did not accept a request. The message names the request, and WooCommerce's
    status, error code and message."""
