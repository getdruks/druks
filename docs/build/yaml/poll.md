---
title: "Write a poll method"
---

**Only run trusted poll code.** It runs inside `worker` with access to the database and vault. Use a read-only poll. Each attempt can execute the code again.

## Define the event

List each field under `emits.fields`. A name alone defaults to `markdown`. Other supported types are `text`, `number`, `boolean` and `time`. Use `many` for lists, as in `{name: attendees, type: text, many: true}`. The workflow editor uses these types for event inputs.

The first poll receives a null position. Return the new position and a list of event objects, which can be empty. Druks saves the position for this watcher and credential. Your poll decides which items are new. Druks keeps no list of previous deliveries.

## Call a client method

```yaml
call: <service>.<call>
with:
  <argument>: <value>
```

Use the service slug from `watches` and a [client method](/build/yaml/call) whose first argument is `position`.

## Write a Python poll

Define or import a top-level async `poll` function under `run`. Druks supplies the client, the saved position and any arguments from `with`. All sign-ins use the same JSON configuration. Each poll receives its own copy.

Check this watcher with the [acme_orders Service file](/build/yaml/service). Pass both paths to `druks check manifest`.

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-new-orders
watches: acme_orders
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme_orders.order_created
  label: A new order arrives
  fields: [order_id, customer, url]
run: |
  async def poll(orders, position):
      # With no "after", this API gives the cursor of now and no orders.
      page = await orders.request("GET", "/orders", params={"after": position} if position else {})
      return page["cursor"], page["orders"]
```

The checker inspects the client and Python without running the poll. Import errors can still surface at runtime.

The position must be a JSON value. Each item must be an object. Druks keeps only the keys listed in `emits.fields`. Missing fields stay absent and explicit nulls stay null. Times and decimal amounts become text, such as `2026-01-02T09:30:00Z` and `9.99`.

## Failures

A poll has 60 seconds. Druks can interrupt it only at a wait. A loop without `await` blocks the server.

Invalid credentials, an invalid response, a timeout or a top-level exception fails the run. Other failures can cause two more attempts from the same position. [Check which events can repeat](/build/yaml/watcher).
