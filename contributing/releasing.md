# Release Druks

Druks publishes the backend and sandbox as container images. It publishes the
Python distribution to PyPI. `main` is the development version, the `main`
[channel](../docs/operate/upgrade.md) of the installer. A successful build
from `main` updates `latest` and publishes an immutable
`sha-<full-git-sha>` tag. A `v*` Git tag publishes the version tag and the
immutable SHA tag. It does not move `latest`.

## Prepare a release

1. Start from a clean checkout of the commit to release.
2. Run all backend, proof-app, frontend, package, secret, and workflow checks in
   [Development](development.md#verification).
3. Review migrations and workflow replay compatibility. A container rollback
   does not downgrade Postgres or DBOS state.
4. Update the version in `pyproject.toml`. Add the release section to
   [the changelog](https://github.com/getdruks/druks/blob/main/CHANGELOG.md).
5. Merge the release change and record the resulting full commit SHA.

Create a signed annotated tag from that exact commit:

```bash
git tag -s v0.1.0 <full-commit-sha> -m "Druks v0.1.0"
git push origin v0.1.0
```

Wait for both image workflows. Then make sure that GHCR contains the version and
SHA tags. Create the GitHub release from the same tag. The `stable`
[channel](../docs/operate/upgrade.md) then installs that release.

## Publish to PyPI

The GitHub release starts `release.yml`. This workflow builds the release tag
and uploads it through a PyPI Trusted Publisher. Druks does not store a token.
The `pypi` environment and the registered PyPI publisher authorize the upload.

If the release already exists, start the workflow manually. Give the workflow
the release tag:

```bash
gh workflow run release.yml -f tag=v0.1.0
```

PyPI rejects an existing version. Thus, you can publish a version one time. If
an upload is incorrect, publish a new version. Do not retry the old version.

[Install a release or roll back](../docs/operate/upgrade.md).
