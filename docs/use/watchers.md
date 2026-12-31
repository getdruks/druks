---
title: "Check or pause a watcher"
sidebarTitle: "Watchers"
---

A watcher checks a service for changes. Admins can open **Studio → Watchers** to see how often it checks and what uses its events.

1. Find the service. **Latest poll** shows the result. If the last check failed for any sign-in, you see the most recent failure.
2. Select the watcher to see the next poll. **Open the file** shows the definition. Every Watcher file opens read-only. For a built-in watcher, select **Copy** to [make a local replacement](/build/yaml/watcher).
3. To stop new polls **for all sign-ins**, select **Pause**. The row shows who paused it and when. Select **Resume** to restart polling.

**Not valid** means that Druks cannot start again with this file. Select the watcher to see each problem. [Correct the file on the server](/operate/install-files).

**Nothing takes its event** means there is no schedule to pause. [Check the subscription](/fix/triggers#a-watcher-is-missing-or-inactive).
