from druks.services.github import GithubApp


class GithubReviewer(GithubApp):
    """A second GitHub App. GitHub accepts its verdict reviews on pull requests
    the operator authored. Without it, reviews publish as operator comments."""

    title = "GitHub Reviewer"
    required = False

    description = "Approves pull requests and requests changes."
    docs = "https://docs.druks.ai/configuration#review-identity-optional"
    # docs/configuration.md lists these permissions — keep the two in step.
    manifest = {
        "name": "druks-reviewer",
        "description": "Druks reviewer — approves pull requests and requests changes.",
        "public": False,
        "default_permissions": {
            "metadata": "read",
            "contents": "read",
            "pull_requests": "write",
        },
    }
