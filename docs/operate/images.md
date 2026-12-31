---
title: "Build sandbox images"
---

The installer builds sandbox templates. After a manual deployment or a change to the default [machine provider](/operate/machines), run this command from the Compose directory. A missing template fails the run.

```bash
docker compose exec web druks sandboxes build
```

The command builds templates in parallel. It prints each label, provider, current step and elapsed time. The set includes Chat, the browser and the shared agent toolchain (`druks.workflows:toolchain`). To build only one template, pass its label.

```bash
docker compose exec web druks sandboxes build druks.chat.bridge:sandboxes/chat.sh
```

A template works only on the provider that built it. Machines on the same provider share it. Druks uses the default machine’s provider unless the sandbox specifies another one. A [test rig](/use/rig) uses its own machine’s provider. Choose a provider that supports template builds.

## Check the build

`druks doctor` reports pending builds. Runs wait while a template builds. Druks allows up to one hour for image download and store loading. A failed build names the failed step.

Drukbox reuses a template if the image digest and setup script match. Existing hosts keep their image until release. Docker Sandboxes loads the refreshed base image into its own store. See [base image overrides](/operate/sandbox).
