from datetime import timedelta

# The DBOS workflow that does one action of the apps box.
ACTION_WORKFLOW = "apps_box.action"
ACTION_FAILED_REASON = "apps_box.action_failed"
# The DBOS workflow that gives one event to one app or Workflow file of the apps box.
EVENT_WORKFLOW = "apps_box.event"
EVENT_FAILED_REASON = "apps_box.event_failed"
# How long core tries an action or an event again.
GIVE_UP_AFTER = timedelta(days=1)
# How long the box keeps its answer to an event. Core asks for one no longer than a day.
EVENT_SEEN = timedelta(days=2)
# Where the box gets its secrets. No DNS answers the name. The secrets proxy serves this path,
# and no other, from web. It is no path of druks.internal, because the proxy keeps one path
# for each name, and that one is /mcp.
SECRETS_URL = "https://apps.druks.internal/api/apps-box/secrets"
