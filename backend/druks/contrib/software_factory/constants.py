# The github MCP server build ships into its own runs — build's requirement
# (there is no build without github), not an operator-facing catalog entry.
# Its token is per-repo, minted at workspace setup from the identity reviews
# act as (druks.contrib.software_factory.github).
GITHUB_MCP_NAME = "github"
GITHUB_MCP_URL = "https://api.githubcopilot.com/mcp/"
TICKET_TOOLS = (
    "software_factory_get_ticket",
    "software_factory_add_comment",
    "software_factory_set_status",
    "software_factory_update_ticket",
    "software_factory_create_ticket",
)
# The steps of a build, in the order that its status shows them.
BUILD_STEPS = ("Plan", "Implement", "Draft pull request", "Review")
# A repo with CI registers a check within this long of a push. With none by then, the
# repo has no CI, and the build goes on as if CI were green.
CI_REGISTER_SECONDS = 3 * 60
# CI still running after this long goes to the review unfinished.
CI_TTL_SECONDS = 60 * 60
# A webhook wakes the CI wait early. The poll catches a check that finished before the
# wait began, and a delivery that never came.
CI_POLL_SECONDS = 60
# The move of a PR onto the default branch wakes the wait for its blocker's merge. The
# hourly read catches a wake that the build missed.
BLOCKER_POLL_SECONDS = 60 * 60
# A blocker that does not merge in two weeks fails the build that waits for it.
BLOCKER_TTL_SECONDS = 14 * 24 * 60 * 60
# GitHub moves the head of a branch whose update it accepted, within seconds. A head that
# has not moved by then is read as not updated, so the build does not wait on it forever.
BRANCH_UPDATE_TTL_SECONDS = 60
# A person's words for GitHub's merge states that refuse a merge and that a person can fix.
MERGE_STATE_REASONS = {
    "behind": "it is behind its base branch",
    "dirty": "it has conflicts with its base branch",
    "blocked": "a branch rule blocks it, such as a required review or check",
    "draft": "it is still a draft",
}
# A suite that passed or did not apply.
CI_GREEN_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
# A Linear issue in a state of these types is finished or dropped, so it blocks nothing.
LINEAR_CLOSED_STATE_TYPES = frozenset({"completed", "canceled"})
