---
title: "Script inputs and outputs"
---

A `run` step starts a separate sandbox. The default shell is Bash. Set `shell: python` to use Python 3. Pass data between steps through outputs. Each script reads one JSON object on stdin.

```json
{
  "record": {"name": "acme", "plans": [{"code": "team", "summary": null, "tier": "team"}]},
  "workflow": {"subject": "Plans"}
}
```

- `record` holds the fields of the current row, or `null` for a workflow without a record. Links expand to the linked row. A `many` field that lists records expands to a list of rows. Nested links hold IDs. See [file fields](/build/yaml/files) for file metadata.
- `workflow` holds the workflow inputs, [timestamps](/build/yaml/templates) and earlier step outputs.

## Return a result

Print one JSON object on stdout. Include every required output that has no `value`. Omit missing optional outputs. A script with no outputs can leave stdout empty. Send logs to stderr.

Druks checks names, types and limits. Later steps read each result as `workflow.<name>`. [Matching record fields](/build/yaml/records) receive the values.

Each attempt has a ten-minute timeout. A nonzero exit code or invalid result fails the workflow and leaves the fields unchanged. The error includes the step name and the end of stderr.
