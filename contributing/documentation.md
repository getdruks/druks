# Edit the documentation

Use the [documentation rules](../AGENTS.md#documentation-discipline) before editing.
Find the task in [the sidebar](../docs/docs.json). A procedure ends with a result
the reader can check. A reference covers one object. A diagnosis starts with
a symptom. Register new pages once. Use site paths such as `/use/approvals`.

For a service, add one row to [Services](../docs/services.md) and its slug and
host to [Service slugs and hosts](../docs/connect/hosts.md). Link recipes, events,
client methods and vendor payloads from the provider page.

## Check the change

Install [House Rules](checks.md#before-pushing), Node 22, ShellCheck and the
development dependencies. Run these checks from the repository root.

```bash
druks-house-rules check --base origin/main
uv run python scripts/check_docs.py
uv run pytest --noconftest backend/tests/test_services.py::test_docs_of_each_service_names_a_heading_that_exists
```

[House Rules](https://github.com/getdruks/druks-house-rules#documentation)
requires one sidebar entry per page. List pages that help readers choose a
task in [choosers.yml](../.druks/house_rules/choosers.yml). Review warnings
about length, growth and repeated paragraphs. Keep necessary steps and safety notes.

`check_docs.py` checks the site configuration, links, anchors and redirects.
It runs `druks check manifest` on related examples together. Use `yaml template`
only when the reader must replace placeholders before the file can load.

## Read the result

Run `mint dev` from `docs/`. Start at the sidebar. Follow each path on a narrow
screen. Check that each heading, link and button leads where you expect.
Test a new installation and an existing account separately when both apply.
If automatic pagination points to a different setup, set
`hideFooterPagination: true` and link to the next task yourself.

Distinguish built-in features, included apps and examples a reader can build.
If a target moves, update product links and the read map in `AGENTS.md`.
Keep test reports in the pull request.

## Publication

The Mintlify GitHub App publishes `docs/` from `getdruks/druks` on `main`
and creates pull request previews. For site administration, see
[GitHub setup](https://www.mintlify.com/docs/deploy/github) and
[custom domains](https://www.mintlify.com/docs/customize/custom-domain).
