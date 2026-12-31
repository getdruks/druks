---
title: "Borrow a browser session"
---

Declare a `BrowserSession` on the app class. For a site, a direct borrow uses the current account’s [profile](/use/browser#create-a-profile) or a shared profile. It needs a ready login and does not ask for approval.

```python
from druks.apps import App
from druks.browser import BrowserSession

class FieldNotes(App):
    name = "field_notes"
    atlas = BrowserSession(site="atlas.example", persist=True)
```

## Use Playwright

A workflow borrows the signed-in browser as a Playwright handle. The app
declares Playwright as its dependency. Druks owns the browser container and its
lifecycle. The browser starts in a container on the Druks host. It stops with
the block. Druks exports and stores the profile of a `persist` session before
the stop:

```python
async with FieldNotes.atlas.playwright() as browser:
    page = await browser.new_page()
    await page.goto("https://atlas.example/species")
```

`playwright()` yields the signed-in browser context. Pages that you open in
this context use the session. `FieldNotes.atlas.cdp()` borrows the same browser
and yields the raw CDP URL. Use this URL with a test suite, a raw CDP client, or
a custom wrapper.

## Use PinchTab

`pinchtab()` borrows the same browser through a PinchTab bridge. The app needs
no other dependency:

```python
async with FieldNotes.atlas.pinchtab() as browser:
    await browser.navigate("https://atlas.example/species")
    title = await browser.evaluate("document.title")
```

The client has five methods: `navigate`, `evaluate`, `snapshot`, `text`,
and `action`. They work in one tab, which `navigate` opens.
`evaluate` returns the JSON value of the expression and waits for a promise.
`action` takes a PinchTab action, for example `action("click", ref="e5")`.
`snapshot` returns the page as text, with one line for each element. The line
of an element starts with its ref.

If the browser refuses a command, the method
raises `BrowserCommandError`. Druks starts the bridge beside Chrome and stops
it with the block. With a site set, the bridge opens only that site and its subdomains.
It disables its cookie commands.

## Set session options

`read_only=True` or the profile’s **Read only** switch blocks requests other than GET. The rule covers tabs, popups, workers and service workers. Druks disables shared workers for read-only sessions. The login window remains writable.

`persist=True` writes rotated state after each borrow. Use it for sites that
expire an unused login. `headless=True` is an optional optimization for sites
that do not fingerprint headless browsers.

For a public page, declare `BrowserSession()` without a site. A direct borrow starts empty, bypasses the proxy and can reach any [public address the container allows](/operate/browser). `persist=True` requires a site. An [agent instruction](/build/python/browser-agent) can use approved logins even without a site.

## Report an expired login

If a borrowed browser returns to the login page, raise
`BrowserSessionSignedOutError` from `druks.browser`. Druks marks the profile
that the run used as stale. The pane shows this state, and Druks stops new
borrows of it. The run fails with the same reason. After the owner signs in
again, the next scheduled run can proceed.

[Give an instruction a browser](/build/python/browser-agent).
