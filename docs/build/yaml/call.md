---
title: "Call a service client"
---

A `call` step runs on the Druks server. Choose a method that the [service](/services) exposes to steps. Replace the angle-bracket placeholders with your names.

```yaml
steps:
  - name: <step>
    call: <service>.<call>
    with:
      <argument>: "{{ workflow.<name> }}"
    outputs:
      - {name: <output>, type: text}
```

## Arguments and results

The client’s argument type controls how Druks reads a template in `with`.

- Text preserves leading zeros, such as `0042`.
- For lists, objects, numbers and booleans, use one expression. `labels: "{{ record.labels }}"` gives a list for a `many` field.
- For `druks.files.File`, use one expression such as `file: "{{ record.asset }}"`, `file: "{{ record.creative.asset }}"` or `file: "{{ workflow.asset }}"`. The client gets the name and content type and can read chunks with `file.stream()`.

Nested templates always yield text. To keep a list in an object, use `query: "{{ {'labels': record.labels} }}"`. Literal YAML values keep their types.

Druks validates the arguments before calling the service. Outputs use matching result keys. Use `from` to choose a different key.

```yaml
outputs:
  - {name: private_receipt, type: text, from: message_id}
```

Druks first looks for the full key in `from`. If it finds no such key, the
first dot separates the name of an object from the key inside it.

```yaml
  - {name: sender_email, type: text, from: sender.email}
```

A `File` result requires a file output. A call returning `None` needs no outputs.

```yaml
steps:
  - name: fetch
    call: <service>.<download>
    with:
      file_id: "{{ record.remote_id }}"
    outputs:
      - {name: asset}
  - name: upload
    call: <service>.<upload>
    with:
      file: "{{ record.asset }}"
```

## Credentials

For a shared key, omit `access`. For a personal sign-in, set `access` for the called service only. The step needs one source for that sign-in.

- [The step’s actor](/build/yaml/as-user)
- [The record key](/build/yaml/sign-ins)
- [The sign-in that started the workflow](/build/yaml/sign-in-events)

If a service offers both methods, [write the step for one](/recipes/notion-read-a-page). A record key or workflow input of that service’s type requires `access`. The file check does not read the card. The call fails if the card uses the other method.

Druks checks the sign-in again before it calls the client. The client can receive a token with all permissions on that sign-in. Check the [service grants](/services) before you run the workflow.

## Interrupted calls

A call can fail after the service accepts it. Check the destination before retrying.

Use `once: true` to stop on an unknown result. For an [approved draft](/build/yaml/approval), check the approval and send the reviewed record field, including edits.

```yaml
steps:
  - name: send_reply
    needs: [approval]
    once: true
    call: <service>.<call>
    with:
      text: "{{ record.reply }}"
```

Druks records the start before calling the client. A restart with no saved answer fails the run. The service might have received zero or one call. **Try again** and **Continue on the current file** can call it again. You cannot combine `once` with `repeat`.
