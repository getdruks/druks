---
title: "Run project tests on a larger machine"
sidebarTitle: "Test rig"
---

For heavy builds, give the agent a separate test machine. Set `rig` in the repository’s [`.druks/software_factory/config.yml`](/use/repository).

```yaml
rig:
  setup: .druks/software_factory/setup.sh
  start: .druks/software_factory/start.sh
  env:
    DATABASE_URL: postgres://localhost/test
  machine: big
```

| Key | What to set |
| --- | --- |
| `setup` | Required script to build the image from the default branch. Install the toolchain and services here. |
| `start` | Script from the current checkout to start services and sync dependencies. Make it safe to repeat. |
| `env` | Plain boot variables. Keep secrets out of the repository. |
| `machine` | A [machine](/operate/machines) declared in `druks.toml`. Omit to use the default. |

Keep both scripts in `.druks/software_factory/`. Druks builds the image when it profiles the repository. A change to that folder on the default branch rebuilds it. A missing setup script, unknown machine or failed build leaves the last profile in place.

The agent copies work to the rig over a private tunnel. Each run gets at most one rig. It holds no credentials. Druks releases it at approval or when the run ends.
