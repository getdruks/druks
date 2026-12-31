---
title: "Zoom events"
---

[Set up the Zoom webhook](/services/zoom) to receive `zoom.recording_completed` when a cloud recording is ready.

Each event includes `meeting_id`, `meeting_uuid`, `topic`, `host_id`, `host_email`, `started_at` and `duration_minutes`. Use `meeting_uuid` to distinguish occurrences of a recurring meeting with the same `meeting_id`.

`host_id` identifies the owner. The event contains no file or token. With the [recording list scope](/services/zoom#receive-recording-events), a sandbox can list recordings but cannot download them.
