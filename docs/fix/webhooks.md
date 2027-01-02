---
title: "Events do not arrive"
---

Start with the provider’s delivery log and the [service setup](/services). For a [polling watcher](/fix/triggers), check the workflow and sign-in instead.

On a self-hosted server, check the webhook path.

1. From `~/druks`, run `docker compose exec web druks doctor`.
2. If `webhook_ingress` fails, fix DNS, TLS, or edge routing before you examine the provider.
3. Compare the exact callback path with the service guide. For example, [Telegram](/events/telegram) uses `/updates/` and [Microsoft Teams](/services/teams-bot) uses `/messages/`.
4. Make sure that its webhook secret matches the service configuration in
   **Settings → Connections**. For 24 hours, the card of the service shows
   when Druks last refused a request because it could not verify the sender.
5. Check `docker compose logs web` for the request of the delivery and its status, and `docker compose logs worker` for [what it started](#a-subscriber-fails). If the provider got a 503, [start `worker`](/fix/startup#worker_unavailable-or-new-runs-stay-scheduled).

When you set `urls.webhook_host`, the doctor sends an unsigned GitHub probe and
expects HTTP 401 from Druks. A different response means the request did not
arrive at the webhook verifier.

Druks ignores a second delivery of an event that it accepted.
A handler failure returns an error so the provider can redeliver.

## A subscriber fails

The provider got its answer, but nothing started. Druks runs the subscribers of a
delivery in the `worker`, and five times at most when one raises. Search its log for
the last failure and for a start that Druks refused:

```bash
docker compose logs worker | grep -E "signal (failed for good|refused)"
```

Each line has the name of the event. After you fix the cause, trigger a new event at the
provider, such as another comment, because Druks ignores the delivery that it accepted. If
the signal came from a route or a command, do the change again. While no `worker` runs,
signals wait in the queue.

## Slack sends many events that start nothing

Slack sends the bot every message of each channel that the bot is in, tagged or
not. Druks ignores most of them, such as an untagged message or an edit. For most
ignored messages, the log has one info line with the channel id and the reason.
The line does not have the text of the message. To count the lines by channel,
run:

```bash
docker compose logs worker | grep -o "ignores a message in Slack channel [A-Z0-9]*" | sort | uniq -c | sort -rn
```

Use the channel ID to locate it in Slack. If the bot is not needed in a noisy channel,
remove it from that channel.
