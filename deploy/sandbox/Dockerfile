# Sandbox images for druks agents: a drukbox base (sshd and its boot
# contract) plus the tools the build prompts assume are on PATH (git, gh,
# node, claude, codex, opencode, pi). drukbox publishes one base per provider,
# and each druks image builds on the matching one — the ``toolchain`` stage runs
# toolchain.sh, the script that Druks also runs in the templates of agent and chat
# boxes, on whichever base ``BASE`` selects:
#
#   - ``sandbox`` (the default target, on ``docker-base``) serves the drukbox
#     docker provider, published as ghcr.io/getdruks/druks/sandbox. It adds
#     the non-root ``druks`` user because Claude Code refuses
#     ``--permission-mode bypassPermissions`` as root; the base entrypoint
#     seeds that user's key when drukbox runs with DOCKER_SSH_USERNAME=druks.
#     Point DRUKS_SANDBOX_IMAGE at it.
#   - ``sbx`` (build with ``--build-arg BASE=sbx-base``) serves the drukbox
#     docker-sbx provider as a Docker Sandboxes template, published as
#     ghcr.io/getdruks/druks/sandbox-sbx. The base's env-free entrypoint and
#     EXPOSE 22 stand unchanged: ``sbx create`` sends no environment
#     variables, and drukbox injects the SSH key and caller environment over
#     the exec channel after boot. Select the image with drukbox's
#     DOCKER_SBX_DEFAULT_IMAGE or the per-host image field.
#   - ``exe`` (build with ``--build-arg BASE=exe-base``) serves the drukbox exe
#     provider, published as ghcr.io/getdruks/druks/sandbox-exe. It also
#     carries the packages of chat's box. Select the image with drukbox's
#     EXE_DEFAULT_IMAGE.
#
# toolchain.sh and its lock belong to the druks package, so every build names
# their folder as the ``agent-toolchain`` context:
#
#   docker build --build-context agent-toolchain=backend/druks/sandbox/toolchain deploy/sandbox
#
# The ``exe`` target also needs the ``chat-sandbox`` context, backend/druks/chat/sandboxes.
#
# Every target is published by .github/workflows/publish-sandbox-image.yml.
ARG BASE=docker-base

FROM ghcr.io/getdruks/drukbox/sandbox:latest@sha256:c9ae8a63e104806087c71ba629e74a756a0032c25106da3f6f8cb60fbce4419f AS docker-base
FROM ghcr.io/getdruks/drukbox/sbx-sandbox:latest@sha256:4b090213f6b1a1b52dcf85fd1ac5f2bd761f9a7a9fe2f1789008a68ba3376997 AS sbx-base
FROM ghcr.io/boldsoftware/exeuntu:latest@sha256:c811379ec041d064427ad40e1d6e606bddf75a848b557ec41f06668341a7ed00 AS exe-base
# toolchain.sh keeps a tool that the base carries. Without exeuntu's own agent CLIs, it
# installs the versions of its lock.
RUN rm -rf /usr/local/bin/claude /usr/local/bin/codex /usr/local/bin/codex-code-mode-host \
    /usr/local/bin/opencode /usr/local/bin/pi /usr/local/lib/codex \
    /home/exedev/.local/bin/pi /home/exedev/.local/pi

FROM ${BASE} AS toolchain

COPY --from=agent-toolchain toolchain.sh package.json package-lock.json /tmp/druks-toolchain/

RUN sh /tmp/druks-toolchain/toolchain.sh \
    && rm -rf /tmp/druks-toolchain /var/lib/apt/lists/* /root/.npm

RUN useradd --create-home --shell /bin/bash druks

# The Docker Sandboxes template is the toolchain on sbx-base, boot contract
# untouched. Only valid with ``--build-arg BASE=sbx-base``.
FROM toolchain AS sbx

# The exe.dev image. Only valid with ``--build-arg BASE=exe-base``.
FROM toolchain AS exe
COPY --from=chat-sandbox chat.sh /tmp/chat.sh
RUN sh /tmp/chat.sh && rm -rf /tmp/chat.sh /root/.npm

# Docker provider image, the default target: the build command above builds
# this one. The toolchain as is: the base entrypoint boots it.
FROM toolchain AS sandbox
