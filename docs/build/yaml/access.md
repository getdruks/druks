---
title: "Use a sign-in in a step"
---

**Give each step only the access it needs.** Content from a service can include instructions for the agent. Some providers issue only a full token for the sign-in. Find your provider in the [service directory](/services) and check what the token permits.

Set `access` on a script, instruction, [client call](/build/yaml/call) or Step file. Name the service and permission. A [sign-in row](/build/yaml/sign-ins) supplies its key. A [standalone workflow](/build/yaml/sign-in-events) or Step file supplies an input typed with that service.

This App file fragment tests access to a mailbox without storing the labels.

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
workflows:
  - name: check_access
    record: Mailbox
    runs:
      onDemand: true
    steps:
      - name: check_labels
        run: 'curl --fail --silent --show-error --output /dev/null -H "Authorization: Bearer $GMAIL" https://gmail.googleapis.com/gmail/v1/users/me/labels'
        access: [gmail.read]
```

## What reaches a script or agent

The variable name is usually the service slug in uppercase. Its value is a placeholder. The proxy supplies the access token only to the [service host](/connect/hosts). The refresh token stays outside the sandbox. Without a host, `access` fails validation.

Consent covers the combined requests of all steps, shared steps and subscribed watchers. Druks requests a narrower token for each step where the provider supports it. A provider with fixed grants can give the step every permission on the sign-in.

## GitHub permissions

For a step with a [repository](/build/yaml/repository#github-access), grants apply to that repository. Without a repository, `github.read` needs the App installed on exactly one owner account. With `github.write`, the sandbox gets the full sign-in token.

These grants select permissions the sign-in already has. They add no consent scopes. Use `GH_TOKEN` in the sandbox.

## Check a failure

Druks rechecks ownership, revocation and permissions before starting each sandbox. A revoked grant can fail the step after an approval. If revocation happens after the check, the proxy cannot supply the token.

The owner can inspect `GET /api/runs/<run>/secrets` for the vault row and failure reason. **Keep request headers out of script output.** A script can print a token that a service echoes.

[Diagnose a sign-in failure](/fix/triggers).
