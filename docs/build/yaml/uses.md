---
title: "Call a workflow from a step"
sidebarTitle: "Call a workflow"
---

Set `uses` to a Workflow file’s name. The caller waits for a separate run under the same account.

**Check access before passing customer data.** The called [standalone workflow](/build/yaml/workflow) has its own visibility rules. By default, everyone can see its runs and results, even if the calling app belongs to one team.

Druks matches inputs by name, first in the workflow, then on the record. Missing inputs can use the called workflow’s defaults.

## Start one run per item

Save this file alongside the [greeting workflow](/build/first-workflow), `greet-one-customer.yaml`. Use `forEach` to supply a list for one input. Each other input stays the same across runs.

```yaml
apiVersion: druks/v1
kind: Workflow
name: greet-customers
runs:
  onDemand: true
inputs:
  - {name: customers, type: text, many: true}
steps:
  - name: greet
    uses: greet-one-customer
    forEach:
      customer: "{{ workflow.customers }}"
outputs:
  - name: greeting
```

With `Sam` and `Jo`, the calls run in parallel. The result is `["Hello, Sam!", "Hello, Jo!"]` even if Jo’s run finishes first. An empty list starts no runs and gives empty lists. If a previous step can skip the list, use [`needs`](/build/yaml/steps#skip-or-fail-a-step) to skip this step too.

## Read the results

Each output becomes a list. A matching record field needs `many: true`.

- A missing optional value leaves `null` in its place. Templates can read the list. Questions omit empty items. Make the output required before passing the list to another workflow, table, edit form or workflow output.
- A `many` output joins the lists in input order. Return a separate single value per run if you need to identify the source.

## Retry failed calls

The caller waits for all calls. A failed, stopped or refused call fails the step. A workflow with [`overlap: false`](/build/yaml/overlap) refuses a call while an earlier run is queued or running, so `forEach` with more than one item fails there. **Try again** starts only unsuccessful calls. [Continue on the current file](/fix/runs#continue-on-the-current-file) repeats every call of the step where the caller stopped. [Request changes](/build/yaml/revisions) reads the current list and repeats every call.

## Stop a workflow

**Stop** cancels the caller and all unfinished workflows it is waiting for, including nested and parallel calls. Completed results stay available. Independent runs started by a record change or `onWorkflowFinished` continue.

Stopping a called workflow alone fails the waiting step. A stopped workflow has no **Try again**. Start the caller again to repeat its calls.
