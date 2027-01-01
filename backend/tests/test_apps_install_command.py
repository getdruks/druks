"""``druks apps install``, which asks the running web for an install."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from druks.app_server.install.secrets import get_install_token
from druks.testing import make_settings


class Web(BaseHTTPRequestHandler):
    """A web that refuses the first install, does the second one, and fails at the third."""

    bearers: list[str] = []
    bodies: list[dict] = []

    def do_POST(self) -> None:
        self.bearers.append(self.headers["Authorization"])
        self.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if len(self.bearers) == 1:
            status, answer = 422, {"detail": "greet.yaml: 'nonsense' names no type."}
        elif len(self.bearers) == 2:
            status, answer = 200, {"apps": ["jotter"], "seconds": 5.1}
        else:
            status, answer = 500, "Internal Server Error"
        body = json.dumps(answer).encode() if status != 500 else answer.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def run_command(tmp_path, port: int, *flags: str, given: str = "") -> subprocess.CompletedProcess:
    environment = os.environ | {"DRUKS_WEB_PORT": str(port), "DRUKS_DATA_DIR": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-m", "druks.cli", "apps", "install", *flags],
        env=environment,
        input=given,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_command_asks_web_with_its_bearer_and_shows_the_refusal_or_the_result(tmp_path):
    web = HTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        refused = run_command(tmp_path, web.server_port)
        package = ["--repository", "https://git.example/guests", "--commit", "c0", "--token-stdin"]
        done = run_command(
            tmp_path, web.server_port, "--confirm", *package, "--remove", "acme-old", given="key\n"
        )
        failed = run_command(tmp_path, web.server_port)
    finally:
        web.shutdown()
        web.server_close()

    assert refused.returncode == 1
    assert refused.stderr.strip().endswith(
        "druks apps install: greet.yaml: 'nonsense' names no type."
    )
    assert (done.returncode, json.loads(done.stdout)) == (0, {"apps": ["jotter"], "seconds": 5.1})
    nothing = {"confirm": False, "repository": "", "commit": "", "token": "", "remove": ""}
    assert Web.bodies == [
        nothing,
        {
            "confirm": True,
            "repository": "https://git.example/guests",
            "commit": "c0",
            "token": "key",
            "remove": "acme-old",
        },
        nothing,
    ]
    # An error of web is no text of a refusal, and the log of web has it.
    assert failed.returncode == 1
    assert failed.stderr.strip().endswith(
        "druks apps install: Druks answered 500. Read its log for the error: "
        "docker compose logs web"
    )
    assert set(Web.bearers) == {f"Bearer {get_install_token(make_settings(tmp_path))}"}


def test_the_command_says_that_druks_does_not_run(tmp_path):
    with HTTPServer(("127.0.0.1", 0), Web) as nobody:
        port = nobody.server_port

    refused = run_command(tmp_path, port)

    assert refused.returncode == 1
    assert f"Druks does not answer at http://127.0.0.1:{port}" in refused.stderr
    assert "Start Druks, then run the command again." in refused.stderr
