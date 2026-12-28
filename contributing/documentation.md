# Edit the documentation

Use the [documentation rules](../AGENTS.md#documentation-discipline) before editing.
Find the reader task in [the sidebar](../docs/docs.json). Register every new page there.
Use site paths such as `/use/approvals` in public links.

## Check the change

From `docs/`, run these commands with the Mintlify CLI.

```bash
mint validate
mint broken-links --check-anchors --check-redirects
mint dev
```

Start at the sidebar. Follow each path on a narrow screen. For each heading,
link and button, predict what you will see next and check the destination.
Test a new installation and an existing account separately when both apply.
If automatic pagination points to a different setup, set
`hideFooterPagination: true` and link to the next task yourself.

Review choosers over 100 words and procedures over 350. Keep the warning,
example and result. Move detailed fields to the reference for that object.
Search for the old title, URL and renamed settings in the whole repository.
Service cards link to exact headings. Run the service link test from the root.

```bash
uv run pytest --noconftest backend/tests/test_services.py::test_docs_of_each_service_names_a_heading_that_exists
```

## Publication

The Mintlify GitHub App publishes `docs/` from `getdruks/druks` on `main`
and creates pull request previews. For site administration, see
[GitHub setup](https://www.mintlify.com/docs/deploy/github) and
[custom domains](https://www.mintlify.com/docs/customize/custom-domain).
