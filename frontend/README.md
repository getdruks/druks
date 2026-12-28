# Work on the Druks dashboard

[Start the local stack](../contributing/development.md). Vite proxies API requests
during development. FastAPI serves the repository’s `dist/` in production.
Use Node 22 and run the [frontend checks](../contributing/checks.md).

## Where to make a change

| Concern | Owner |
| --- | --- |
| Dock, app list, routing and shared screens | `src/App.tsx` |
| Page width, scrolling and spacing | `src/components/Page.tsx` |
| Built-in app screens | `src/apps/<name>/`, imported once in `src/apps/index.ts` |
| Python pages | `src/druksui/` and the [UI reference](../docs/build/ui/choose.md) |
| Requests | `src/api/client.ts` |
| Navigation, live updates and stale links | [Dashboard routing](../contributing/navigation.md) |
| Settings, schedules and agent drafts | [Editing and saving](../contributing/editing.md) |

Use `registerAppUI()` for bundled React routes. Supply `navigation` or
`navigationFor` for settings-dependent links. Vite resolves these modules
at build time. The backend discovers Python apps at runtime. See
[custom frontends](../docs/build/ui/frontend.md) for standalone modules.

When a response changes, update the camelCase TypeScript type, its consumer
and a focused test together. Activity and transcripts start with HTTP reads
and use server-sent events for updates. The experimental `types:openapi`
command needs a running server. Generated types stay outside the repository.

## Layout and controls

Use `<Page inset>` for outer spacing and `--page-gutter` for full-width rows.
Use `DetailLayout` with
`railWidth` for a desktop rail. Shared CSS stacks the panes on narrow screens.
The agent page puts its main panel before the independent right column.

Normal interface text uses IBM Plex Sans at 15 px. Technical values use
IBM Plex Mono. Phone inputs use at least 16 px.

Foundation supplies the tokens, logo, icons and controls. Use `druks-button`
for links that look like buttons. Replace `src/foundation/` and the icons in
`public/foundation/icons/` from the same upstream release. Keep the license
and `VERSION` with them.
