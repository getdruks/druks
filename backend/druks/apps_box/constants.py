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
