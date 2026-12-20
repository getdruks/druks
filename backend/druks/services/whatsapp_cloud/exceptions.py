from druks.services.meta import MetaError


class WhatsappCloudError(MetaError):
    """Meta did not accept a request of the WhatsApp Cloud API. The message names the request,
    and Meta's status, message and details."""
