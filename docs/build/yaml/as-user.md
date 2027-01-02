---
title: "Act for a user"
---

On a step, set `actor` to the name of a `user` field or input. Only that step uses the named person’s sign-in. The run stays with the person who started it. Other app users can still see the shared record and its run.

To select the account for a whole run, [set the webhook actor](/build/yaml/events#choose-who-runs-the-workflow).

This example checks whether the lead owner can read Gmail labels. It does not store the labels.

```yaml
apiVersion: druks/v1
kind: App
name: lead_desk
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true}
      - {name: owner, type: user, editable: true}
workflows:
  - name: check_owner_access
    record: Lead
    runs:
      onRecordAdd: true
    inputs:
      - {name: owner, optional: true}
    steps:
      - name: check_labels
        actor: owner
        access: [gmail.read]
        run: |
          curl --fail --silent --show-error --output /dev/null \
            -H "Authorization: Bearer $GMAIL" \
            https://gmail.googleapis.com/gmail/v1/users/me/labels
```

## Select a user

A `user` field, input or output holds one account. Forms list people who can use the app. Scripts, agents and API callers supply a username. Druks ignores case, stores the account ID and returns the account’s spelling.

An unknown or unauthorized username causes HTTP 422 in an action or fails a step that writes the value. Druks cannot delete an account that a row references.

## Allow the app to use a sign-in

Under **Settings → Connections**, the named user must allow this app on one sign-in for each service in `access`. A new sign-in grants no app access by default.

| Condition | Result |
| --- | --- |
| The user value is empty | Druks skips this step and continues. |
| No sign-in allows the app | Druks asks the named user to connect or allow one. |
| Several sign-ins allow the app | The step fails. Allow the app on only one. |
| The account lost access or the sign-in was revoked during the run | The step fails. [Check access](/fix/triggers). |
| The sign-in lacks the required permission | The step fails. Connect again with the required permission. |

Only the named user can answer the request. **I have allowed it** checks the sign-ins again. **Stop the work** finishes the run and adds a stopped entry to the feed. Druks rechecks access before the step starts.

A [repository step](/build/yaml/repository#github-access) with `actor: owner` and `access: [github.read]` reads GitHub as that owner.

## Limits

- A step can act as one user. A `user` field cannot use `many`.
- A record keyed by a [sign-in](/build/yaml/sign-ins) already acts as its owner. Omit `actor`.
- When [saving events](/build/yaml/save-event), only a watcher on a sign-in can fill a `user` field. It supplies the person who signed in.
- [Single-step tests](/build/test-step) cannot run a step with `actor`.
