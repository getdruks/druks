---
title: "Write your first Workflow file"
sidebarTitle: "First Workflow file"
---

This workflow returns a greeting. It needs a sandbox and no external service. Use an admin account on a [local installation](/start/local) or your own server. You need to [restart the server](/operate/install-files) to load this file.

Every account can use this workflow. For team restrictions, use an [App file](/build/first-app).

Open **Studio → Workflows → New workflow → YAML**. Replace the contents with this example.

```yaml
apiVersion: druks/v1
kind: Workflow
name: greet-one-customer
runs:
  onDemand: true
inputs:
  - {name: customer, type: text}
outputs:
  - name: greeting
steps:
  - name: greet
    shell: python
    run: |
      import json
      import sys

      customer = json.load(sys.stdin)["workflow"]["customer"]
      print(json.dumps({"greeting": f"Hello, {customer}!"}))
    outputs:
      - {name: greeting, type: text}
```

1. When the editor shows **Valid**, select **Save**. Druks saves `greet-one-customer.yaml` on the server.
2. [Load the saved workflow](/operate/install-files).
3. In **Workflows**, open **Greet one customer**. Under **Start now**, enter `Sam` for **Customer** and select **Greet one customer**.
4. Open the run and look for `Hello, Sam!` in the result.

If you prefer the command line, save the example as `greet-one-customer.yaml` and [check the file](/build/check) before you [install it](/operate/install-files).
