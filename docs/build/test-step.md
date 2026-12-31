---
title: "Try a step with sample data"
---

**Scripts and service calls can change real data.** Druks runs the step as the account you specify. It uses that account’s sign-ins and the installation’s shared secrets. It saves no run, feed entry or record change.

## Test the greeting

Use a configured installation. Run the command from the directory with `druks.toml`, or set `DRUKS_CONFIG` to its path. Save the [greeting workflow](/build/first-workflow) as `greet-one-customer.yaml`. Replace `ana` with your username.

```bash
echo '{"workflow":{"customer":"Sam"}}' > sample.json
druks check manifest greet-one-customer.yaml --step greet-one-customer.greet --input sample.json --account ana
```

Look for `"greeting": "Hello, Sam!"`. Druks checks the supplied files with the installed files before it runs the step. Omit `--installation`.

## Test another step

Use `--step <workflow>.<step>`. For a shared Step file, supply both files and name the caller’s `uses` step.

The optional JSON sample accepts two objects. Both default to empty.

- `workflow` holds inputs and outputs from earlier steps. By default, `started_at` is the current time in the account’s time zone and `since` is empty.
- `record` supplies fields for a workflow that uses a record. Matching inputs take their values from these fields.

Druks rejects unknown names. It checks `needs`, `when` and required inputs. A skipped step prints the reason. A failure returns a nonzero exit code. With `repeat`, Druks runs the step once and evaluates `until`.

| Step | Result |
| --- | --- |
| Script or `value` | Prints JSON. Scripts run in a sandbox. For a repository, Druks checks out the latest commit on the default branch. |
| `call` | Calls the service and prints JSON. |
| `remove` | Lists matching sample rows under `removed`. |
| Agent instruction or prompt | Prints the prompt and output schema without calling an agent. Workspace values appear as placeholders such as `<workspace.repo_path>`. |

You cannot test `ask`, a step with `actor` or a call to another workflow this way.
