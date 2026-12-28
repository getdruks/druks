---
title: "Supply CLI configuration"
---

`paths.harness_config_root` points at optional CLI configuration that Druks
copies into sandboxes. The installer creates the root. Compose mounts it
read-only at `/harnesses`. Claude, Codex, and OpenCode each read their named
directory:

```text
~/.config/druks/harnesses/
├── claude/
│   ├── .claude.json
│   ├── CLAUDE.md
│   ├── settings.json
│   └── plugins/
├── codex/
│   ├── AGENTS.md
│   └── config.toml
└── opencode/
    └── AGENTS.md
```

Supply only the files you need. Keep credentials outside this directory. It removes the
`mcpServers` block from `.claude.json` before the copy. Druks supplies MCP credentials separately. Pi does not
read it.

Workflow agents run without interactive permission checks. OpenCode allows all actions and omits the `question` tool. Claude and Codex calls run with their
permission prompts turned off.
