---
title: "Give an instruction a browser"
---

Declare a [browser session](/build/python/browser) and select `BrowserClient.PINCHTAB`. A site can try to control the agent through its pages. Set `include_plugins=False` and `include_mcp=False` for untrusted sites.

```python
from druks.schemas import InstructionOutput
from druks.workflows import Instruction
from druks.apps import App
from druks.browser import BrowserClient, BrowserSession

class Balance(InstructionOutput):
    amount_due: str
    due_date: str

class Payables(App):
    name = "payables"
    supplier = BrowserSession(site="supplier.example", read_only=True)

    read_balance = Instruction(
        prompt="payables/read_balance.md",
        contract=Balance,
        browser=supplier,
        browser_client=BrowserClient.PINCHTAB,
        include_plugins=False,
        include_mcp=False,
    )
```

Save the prompt in `templates/read_balance.md`.

```markdown
Open https://supplier.example/account with browser_navigate. Read what the
account owes and when it is due. browser_snapshot reads the page.
browser_evaluate runs JavaScript in it. Only read. Never submit a form.
```

A workflow calls it like any other instruction: `await Payables.read_balance()`.

Druks borrows the session inside each call and starts PinchTab beside Chrome.
With a fixed site, the `browser` MCP server provides five tools:
`browser_navigate`, `browser_evaluate`, `browser_snapshot`, `browser_text`, and
`browser_action`. They work in one tab, which `browser_navigate` opens.
`browser_action` takes a PinchTab action, for example `click` with a `ref` from
`browser_snapshot`.

Each tool runs in Druks against the call's browser. The sandbox has no access to
the browser, its debugger port, its profile, or the bridge's network log.

The key permits only these browser tools. Druks revokes it and releases the browser when the call ends, fails, times out or is canceled.

For multiple sites, declare `BrowserSession()` without a site. The agent can open public URLs and use [logins allowed for this workflow](/use/workflow-browser). A sixth tool, `browser_sign_in`, requests a login for a URL. An approval or sign-in restarts the step.

Each call of an instruction with `browser=` gets its own sandbox, even in a
workflow that sets `steps_reuse_sandbox = True`. A replay of a completed call
starts no browser. An interrupted call borrows the browser again. The call gets
prompt context only. Druks opens no page for it. `BrowserClient.PINCHTAB` is the
only client that an instruction can use.
