from druks.exceptions import DruksError


class GitlabError(DruksError):
    """GitLab refused a request. The message names the request, GitLab's status, and GitLab's
    message or error."""
