---
title: "Start after another workflow"
---

Use `onWorkflowFinished` to pass a result to the next workflow. In this App file fragment, `compare_peer` starts on the same row and receives the score from `score_peer`.

```yaml
workflows:
  - name: score_peer
    record: Peer
    runs: {onDemand: true}
    inputs:
      - {name: points, type: number}
    outputs:
      - {name: score, type: number}
    steps:
      - name: rate
        outputs:
          - {name: score, type: number, value: "{{ workflow.points * 10 }}"}
  - name: compare_peer
    record: Peer
    runs:
      onWorkflowFinished: [score_peer]
    needs: [score]
    inputs:
      - {name: score, type: number, optional: true}
    steps:
      - name: compare
        outputs:
          - {name: passes, type: boolean, value: "{{ workflow.score >= 50 }}"}
```

An App file can name its own workflows and standalone Workflow files. Local names take precedence. A standalone Workflow file can follow another standalone file.

## Which runs qualify?

A failed or canceled run starts nothing. **Stop** or **Reject** at an `ask` step also prevents a start. An empty `ask` that finishes without a question still counts as a finish.

The next workflow runs as the same account. If it uses the same record, the row must still exist. A workflow without a record runs independently.

## Pass values

Inputs receive matching inputs or outputs of the finished run. Druks omits empty values and skipped outputs. Inputs that match record fields read the row instead. Input defaults do not apply.

Druks checks input types and `needs` at runtime. Invalid values, missing requirements, access refusals and chain limits appear as `workflow.not_started` in the finished run’s feed. That run remains finished. DBOS records starts to prevent duplicates on replay.

## Avoid duplicate starts

Combining `onRecordChange` and `onWorkflowFinished` can start the same workflow twice. Runs on one row can share a queue entry. Workflows without a record can run concurrently unless you set [`overlap: false`](/build/yaml/overlap).

The manifest check rejects cycles. Druks also limits a file workflow to ten preceding runs, including starts from Python and record changes. Retries keep that count. At the limit, a `uses` call fails its step and a Python start raises `FatalError`.
