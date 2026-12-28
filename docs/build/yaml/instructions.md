---
title: "Give an agent an instruction"
---

Define the prompt and outputs under `instructions`. An `instruction` step refers to one of these names. Its prompt can read `record` and `workflow` as in [script inputs](/build/yaml/scripts). Missing values appear as empty text.

Druks registers each instruction as `<app>.<name>` or `<workflow file name>.<name>` in Settings.

## Skills and tools

Each instruction has [browser tools](/build/yaml/browser). By default, it gets only the skills you list and no service tools or plugins. If you give `skills` without a prompt, Druks tells the agent to follow those skills. [Install and enable them](/operate/skills) first. A missing or disabled skill fails the step before its sandbox starts.

For a workflow with a [saved agent](/build/yaml/agent), configure skills and services on that agent.

## Output types

The agent returns JSON for each output without a `value`. Druks fills outputs that have a `value` after the agent answers. These templates can use the new answers as `workflow.<name>`.

| Output | Answer |
| --- | --- |
| `text`, `markdown`, `slug` | Text, at most `maxLength` characters. With no `maxLength`, `text` holds 2,000 characters and `markdown` 64,000. |
| `repository` | A [GitHub repository](/build/yaml/repository) in `owner/name` format. Default length limit 140. |
| `number` | A number from `minimum` to `maximum`. |
| `boolean` | True or false. |
| `time` | A time. A time with no offset is UTC. |
| `user` | The username of a person who can use the app. |
| `agent` | The slug of a public agent. |
| `file` | Path to a [file](/build/yaml/files) in the sandbox. Return the input file to keep it. |
| `choices` | One of the choices. |
| A record | Text: the key of one row. |
| `many` with a plain type | A list of at most `maxItems` values. |
| `many` with a record | Rows with all fields except approvals. Only the key must have a value. Use [`writes`](#limit-the-fields-an-agent-writes) to select fields. |
| `fields` | One row with these fields. A field of the row can be empty only when it is `optional`. |

Druks explains an invalid answer to the agent and retries once. A second invalid answer fails the workflow. Check the named outputs and adjust the prompt.

An output with only a name inherits its type, choices, list setting and limits from the matching record field or workflow output. If several workflows use the instruction, the first one in the file supplies the type. An empty optional answer keeps the field value except during a [revision](/build/yaml/revisions#what-survives-a-revision).

## Limit the fields an agent writes

In an App file, use `writes` on an instruction output that returns a list of [rows with a key](/build/yaml/records#update-a-list). For example, each plan has a `code` key, a summary and a tier.

```yaml
instructions:
  - name: tier_plans
    prompt: "Give each plan of {{ record.name }} its tier."
    outputs:
      - {name: plans, writes: [tier]}
```

The agent returns only `code` and `tier`. Existing summaries stay unchanged. New rows have empty summaries. Later steps see only the returned fields in `workflow.plans`.

Name at least one field. Exclude the key and approvals. Omit `value` on this output.

## Reuse a session

In this App file fragment, both steps call `discover`. The second call continues the first agent session. Use a different instruction to start a fresh session.

```yaml
instructions:
  - name: discover
    prompt: "Find the plans of {{ record.repo }}."
    outputs:
      - {name: questions, type: text, many: true}
      - {name: asked, type: number, value: "{{ workflow.questions | length }}"}
      - {name: report, type: markdown, label: Vendor report}
workflows:
  - name: research_vendor
    record: Vendor
    steps:
      - {name: scout, instruction: discover}
      - {name: enrich, needs: [questions], instruction: discover}
```

Druks saves one `markdown` output per instruction call as a document. The title is the output label or name. For a run without a record, the run page shows these documents, text results and Markdown from scripts.
