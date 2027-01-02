---
title: "Check a manifest file"
---

Save your file in the Compose directory (normally `~/druks`). From that directory, run this check for the [refund app](/build/first-app). Substitute your filename for `refunds.yaml` in the first line.

```bash
file=refunds.yaml
docker compose run --rm --no-deps -v "$PWD/$file:/tmp/$file:ro" web \
  druks check manifest "/tmp/$file"
```

With a local Druks CLI, run `druks check manifest refunds.yaml`. The check needs no database. Success prints `ok` for each file. Fix the file and key in each error.

- **[Agent files](/build/agent-file)** — Set `file=release-notes.md` above. Give each Markdown file by path. The check validates the format and rejects duplicate slugs. Druks looks up skills, services, parents and guest apps when it loads the file.
- **YAML files** — Use UTF-8 and camelCase keys. Druks checks for duplicate or unknown keys and validates [names](/build/yaml/names), references and scripts.

Give related files in one command. To check them with the installed files, [export those](/operate/install-files#read-remove-or-restore-files) and name the folder with `--installation`. It adds only YAML files. A supplied file replaces one with the same name for this check only. Druks reads `DRUKS_CONFIG` or the local `druks.toml` and also checks watchers from enabled services.

## Script checks

| Script | Parser | Linter |
| --- | --- | --- |
| Bash, the default for `run` | `bash -n` | ShellCheck |
| `shell: python` or a Watcher poll | Python `compile()` | Ruff |

If you use the local CLI, install the tools locally. For an imported `poll`, use Ruff 0.7.0 or later. The linters use their defaults. An error names the file, key and script line. Use `--no-lint` to skip linting and keep syntax checks.

[Test one step with sample input](/build/test-step).
