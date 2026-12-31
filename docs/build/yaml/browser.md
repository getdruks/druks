---
title: "Drive a browser from an instruction"
---

Instructions and Step files with a `prompt` have browser tools unless the workflow uses a [shared sandbox](/build/yaml/shared-sandbox). Druks starts a browser when the agent opens a page and closes it at the end of the step. Give the agent the URL in the prompt.

**A page can try to control your agent.** Limit the [agent’s services](/build/yaml/agent#restrict-services-for-one-step) and browser access separately. This workflow needs no saved agent or login.

```yaml
apiVersion: druks/v1
kind: Workflow
name: check-pricing
runs:
  onDemand: true
instructions:
  - name: check
    prompt: |
      Open https://postmarkapp.com/pricing in the browser.
      Find the monthly price for 10,000 emails on Basic.
      Report the price and the cost per extra 1,000 emails.
      Say which values you could not verify.
    browser: {readOnly: true}
    outputs:
      - {name: prices, type: markdown}
steps:
  - {name: compare, instruction: check}
outputs:
  - name: prices
```

## Browser settings

Both keys are optional.

| Key | Effect |
| --- | --- |
| `readOnly: true` | Allow only GET requests on every site. Some pages use POST to load data. |
| `headless: true` | Run without a screen. [Recordings](/use/recordings) show screenshots only. |

## Sites that need a login

The browser loads [logins available to the workflow](/use/workflow-browser). Personal and shared logins use separate browsers. If the agent needs permission or a new login, the step can pause and start again. Keep actions that change data in a separate step.

Each profile’s **Read only** setting also applies to its domains. At the end of the step, Druks saves changes to writable logins. A later sign-in takes priority over a step that started earlier. If two steps change the same login, the last one to finish saves last.
