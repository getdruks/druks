---
title: "What repeats after a restart?"
sidebarTitle: "Recovery"
---

Druks uses DBOS and Postgres to keep the state of a run. DBOS determines the run status. A run can finish before someone merges its pull request. Use the repository’s merge event to confirm the merge.

## Replay

The workflow starts again from the top. Completed durable steps return their saved results. Code outside a step runs again.

For example, a run reads a ticket, sends an email and saves the message ID. If the worker stops after delivery but before the checkpoint, a retry can send another email. Use a provider idempotency key or check for the previous result before repeating the write.

A worker can reattach to a compatible sandbox that survived. If the sandbox is gone, the interrupted operation can run again. A restart cannot guarantee exactly one external effect.

## Which version of a file a run uses

A run keeps the version of the [manifest files](/manifest-files) that it started on, even if it waits for days on an approval. A workflow that it calls with [`uses`](/build/yaml/uses) runs in the same version.

Saved agents, connections, settings and Service files are not part of that version. A step reads the current ones when it runs.

[Write a Python workflow](/build/python/workflows) · [Handle a failed run](/fix/runs)
