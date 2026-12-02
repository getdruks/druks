import json
import subprocess
import sys
from pathlib import Path

import pytest
from druks.harnesses.claude import ClaudeHarness
from druks.harnesses.codex import CodexHarness
from druks.harnesses.opencode import OpenCodeHarness

CLI = """import json
import os
import sys
from pathlib import Path

name = Path(sys.argv[0]).name
login = {}
if name == "codex":
    auth = Path.home() / ".codex/auth.json"
    login = json.loads(auth.read_text())
    assert auth.stat().st_mode & 0o777 == 0o600
elif name == "claude":
    login = {"token": os.environ["ANTHROPIC_AUTH_TOKEN"]}
else:
    login = {"key": os.environ["ANTHROPIC_API_KEY"],
             "config": json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])}
print(json.dumps({"login": login, "args": sys.argv[1:]}))
"""


@pytest.mark.parametrize(
    "harness,billing",
    [
        (CodexHarness, "subscription"),
        (CodexHarness, "api_key"),
        (ClaudeHarness, "subscription"),
        (OpenCodeHarness, "api_key"),
    ],
)
def test_one_off_reply_prepares_a_fresh_home(tmp_path: Path, harness, billing):
    home = tmp_path / "home"
    home.mkdir()
    binary = tmp_path / harness.command
    binary.write_text(f"#!{sys.executable}\n{CLI}")
    binary.chmod(0o700)
    identity = (
        {"email": "person@example.com", "account_id": "account-1", "plan": "pro"}
        if billing == "subscription"
        else {}
    )
    prompt = "Keep 'quotes' and $(literal) as text."
    result = subprocess.run(
        harness.reply_command(prompt, model=harness.default_model, identity=identity),
        env={
            "HOME": str(home),
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "CODEX_SUBSCRIPTION_TOKEN": "subscription-placeholder",
            "CODEX_API_KEY": "key-placeholder",
            "ANTHROPIC_AUTH_TOKEN": "subscription-placeholder",
            "ANTHROPIC_API_KEY": "key-placeholder",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    reply = json.loads(result.stdout)
    assert reply["args"][-1] == prompt
    model = harness.default_model.partition("/")[2] if harness.provider else harness.default_model
    assert reply["args"][reply["args"].index("--model") + 1] == model
    if harness == CodexHarness:
        if billing == "subscription":
            assert reply["login"]["tokens"]["access_token"] == "subscription-placeholder"
            assert reply["login"]["tokens"]["account_id"] == "account-1"
        else:
            assert reply["login"] == {"auth_mode": "apikey", "OPENAI_API_KEY": "key-placeholder"}
    elif harness == ClaudeHarness:
        assert reply["login"]["token"] == "subscription-placeholder"
    else:
        assert reply["login"]["key"] == "key-placeholder"
        assert reply["login"]["config"]["enabled_providers"] == ["anthropic"]
        assert reply["login"]["config"]["model"] == harness.default_model
