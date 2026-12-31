---
title: "Choose a sandbox machine"
---

Use `docker` for local containers or a [Drukbox provider](https://github.com/getdruks/drukbox) for remote machines.

For `docker-sbx`, install Docker Sandboxes, add the service user to the `kvm` group, run `sbx login`, then run `sbx daemon start -d --policy balanced`. The SSH gateway connects to the microVMs. The daemon replaces secret placeholders itself.

A machine specifies a provider and optional size. Declare machines in `druks.toml`. This example defines `big`. To make it the default, also set `machine = "big"` under `[sandbox]`.

```toml
[sandbox]
provider = "docker-sbx"

[sandbox.machines.big]
provider = "docker-sbx"
cpu = 8
memory_gb = 16
```

| Key | Purpose |
| --- | --- |
| `sandbox.machine` | The name of the default machine. Without it, the default machine is `sandbox.provider` at the provider's default size |
| `sandbox.machines.<name>.provider` | Required. The Drukbox provider |
| `sandbox.machines.<name>.cpu`, `sandbox.machines.<name>.memory_gb` | Machine size. Omit both to use the provider’s default size |
| `sandbox.machines.<name>.instance_type` | Server type for providers such as Hetzner. If you set a type, omit `cpu` and `memory_gb` |

## Which machine runs a sandbox?

- A sandbox that specifies a provider uses that provider’s default size. Browser sessions use Docker.
- A [test rig](/use/rig) can select a machine with `rig.machine`.
- Other sandboxes, including Chat, workflow agents and rigs without a machine, use the default.

An unknown default machine blocks startup. An unknown rig machine fails repository profiling. Removing a machine that a profiled rig uses can fail agent calls. Run `druks doctor` to identify the repository. Drukbox checks whether the provider supports the size when it creates the first sandbox.

[Build sandbox images](/operate/images).
