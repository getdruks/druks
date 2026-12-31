---
title: "Reuse a Step file"
sidebarTitle: "Step"
---

Use a Step file to share one script or prompt. To start a separate run, [call a Workflow file](/build/yaml/uses).

## Share one step

Save this as `format-customer-name.yaml`.

```yaml
apiVersion: druks/v1
kind: Step
name: format-customer-name
inputs:
  - {name: customer, type: text}
outputs:
  - {name: display_name, type: text}
shell: python
run: |
  import json
  import sys

  customer = json.load(sys.stdin)["workflow"]["customer"]
  print(json.dumps({"display_name": customer.strip()}))
```

In the caller, supply `customer` as a workflow value or record field.

```yaml
steps:
  - name: format_name
    uses: format-customer-name
```

Druks checks the workflow first, then the record, then the input default. A missing required value or invalid type fails the run. Use [conditions](/build/yaml/steps) to skip work.

A script in a Step file receives `record: null`. The `workflow` object holds inputs, `started_at` and `since`. A repository input holds the repository name. If the caller has a [checkout](/build/yaml/repository), the script uses it.

A prompt step can declare skills. Calls to the same prompt file in one run share an agent session. Outputs update [matching fields](/build/yaml/records) or stay in the run.
