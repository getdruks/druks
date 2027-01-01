import re

# An address that names its own host.
ABSOLUTE_URL = re.compile(r"https?://", re.IGNORECASE)

# The words that the dashboard writes for the work on a subject.
NEEDS_YOU = "Needs you"
FAILED = "Failed"
WORKING = "Working"
STOPPED = "Stopped"
NEEDS_APPROVAL = "Needs your approval"
