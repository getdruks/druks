---
title: "Ship a custom frontend"
---

Druks provides [Python pages](/druks-ui) and a board for each subject. If you need a custom JavaScript interface, ship an ES module in the Python package. It runs in the dashboard document beside the dock.

## Provide the entry point

Leave `App.navigation` empty. Build your own navigation inside the module. For Night Watch, put the output in `druks_night_watch/dist/`.

- `entry.js` must export `shellApi = 1` and `mount(el, ctx)`. Render into `el` and return a cleanup function. A missing `mount` or incompatible version displays an error panel.
- `ctx` supplies `apiBase` (`/api/apps/<name>`), `navigate(path)`, `theme.accent` and `markdown(source)`.
- The dashboard loads `dist/style.css` when present. Its CSS variables also apply to your module. Each location change emits a `popstate` event while the module is mounted.

## Build the bundle

Build the bundle in Vite library mode. Keep `react`, `react-dom`,
`react-dom/client`, and `react/jsx-runtime` external. The shell import map
resolves them to its copy. Thus, one React instance serves the document.
Bundle other dependencies as usual. To route, read `location.pathname` under
`/<name>/`.

## Contribute a built-in interface

Built-in React apps compile into the dashboard image. Changing their UI requires a new dashboard build. Follow the [frontend guide](https://github.com/getdruks/druks/blob/main/frontend/README.md).
