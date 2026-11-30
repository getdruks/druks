from druks.exceptions import DruksError


class ManifestError(DruksError):
    """The check refused one or more manifest files. The message has one line for
    each refusal: the file, the key and the reason. When the lint needs a tool that is
    not installed, the message names that tool."""
