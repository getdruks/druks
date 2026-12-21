"""What the five memory scenarios share: two people who sign in through the identity
header, a fresh saved agent for each scenario, conversations through the chat API, the
review that ``propose_lesson.py`` starts without the 30 minutes' wait, and a report that
prints each check with its evidence.

"Memory scenarios" in ``docs/development.md`` says what the stack needs and how to run
them. The environment names the stack:

- ``DRUKS_URL``: the dashboard, by default ``http://127.0.0.1:8001``.
- ``DRUKS_OWNER_EMAIL`` and ``DRUKS_TEAMMATE_EMAIL``: the two people. The owner owns
  every agent that a scenario creates, and is the default account of the stack.
- ``DRUKS_INSTALL_DIR``: the install directory of the stack, by default
  ``~/druks-memory``.
- ``DRUKS_PYTHON``: the command that runs Python in the environment of the Druks under
  test, by default ``docker compose`` with the Compose files of the install directory,
  ``exec -T web python``. A host-run Druks takes ``uv run python``.
- ``SCENARIO_HARNESS`` and ``SCENARIO_MODEL``: what the agent runs on, by default the
  harness and the model of the shared defaults.

A scenario exits 0 on PASS and 1 on FAIL. It exits 2 when the stack lacks something
that it needs before it starts, such as a model credential, and 3 when the
script itself breaks.
"""

import os
import shlex
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

import httpx

DRUKS_URL = os.environ.get("DRUKS_URL", "http://127.0.0.1:8001")
OWNER_EMAIL = os.environ.get("DRUKS_OWNER_EMAIL", "owner@memory-scenarios.test")
TEAMMATE_EMAIL = os.environ.get("DRUKS_TEAMMATE_EMAIL", "teammate@memory-scenarios.test")
INSTALL_DIR = os.path.expanduser(os.environ.get("DRUKS_INSTALL_DIR", "~/druks-memory"))
# The install's .env names its Compose files relative to the install directory.
PYTHON_COMMAND = [
    "docker",
    "compose",
    "-f",
    f"{INSTALL_DIR}/compose.yaml",
    "-f",
    f"{INSTALL_DIR}/compose.override.yaml",
    "exec",
    "-T",
    "web",
    "python",
]
if "DRUKS_PYTHON" in os.environ:
    PYTHON_COMMAND = [os.path.expanduser(part) for part in shlex.split(os.environ["DRUKS_PYTHON"])]
HARNESS = os.environ.get("SCENARIO_HARNESS")
MODEL = os.environ.get("SCENARIO_MODEL")
# identity.header of the stack, as the e2e stack sets it.
IDENTITY_HEADER = "X-Forwarded-Email"

TURN_SECONDS = 600
POLL_SECONDS = 2
TURN_ENDS = ("replied", "failed", "interrupted", "cancelled")
RUN_ENDS = ("finished", "failed", "cancelled", "orphaned")

SIGN_IN = (
    f"Sign in to Claude as {OWNER_EMAIL} in Settings → Providers, fresh on this stack, or "
    "add the installation's Anthropic API key as that account and choose API key in Settings."
)

RELEASE_NOTES_AGENT = (
    "You write short release notes for the product team. Answer with the release note "
    "only, with no preamble."
)


class Blocked(Exception):
    """The stack lacks something that the scenario needs, so the scenario cannot judge."""


class Refused(Exception):
    """Druks refused a step of the scenario, or a turn or a review failed."""


class Person:
    """One operator, who signs in through the identity header."""

    def __init__(self, email: str) -> None:
        self.email = email
        self.client = httpx.Client(base_url=DRUKS_URL, headers={IDENTITY_HEADER: email}, timeout=60)
        try:
            response = self.client.get("/api/auth/me")
        except httpx.TransportError as error:
            raise Blocked(f"Druks does not answer at {DRUKS_URL}: {error}") from error
        if response.is_error or response.json()["authMode"] != "header":
            raise Blocked(
                f"Druks does not sign in {email} through the header {IDENTITY_HEADER}: "
                f"{response.text}. Set identity.mode = 'header' and identity.header = "
                f"'{IDENTITY_HEADER}' in druks.toml."
            )
        identity = response.json()
        self.id = identity["account"]["id"]
        self.is_default = identity["account"]["isDefault"]
        defaults = self.request("GET", "/api/settings")
        self.harness = HARNESS or defaults["defaultHarness"]
        self.default_model = defaults["defaultModel"]
        self.model = MODEL or self.default_model
        self.billing = defaults["defaultBilling"]

    def request(self, method: str, path: str, **kwargs) -> dict | list | None:
        response = self.client.request(method, path, **kwargs)
        if response.is_error:
            raise Refused(f"{method} {path} answered {response.status_code}: {response.text}")
        return response.json() if response.content else None

    def check_stack(self) -> None:
        """Refuse before the scenario starts, and so before any paid turn: when this person
        is not the default account, when ``DRUKS_PYTHON`` cannot load Druks, or when no
        credential pays for the agent and the review. A public agent runs on the
        installation's key, else on the default account's subscription. A review runs as
        the default account, on the shared defaults: their billing names the credential."""
        if not self.is_default:
            raise Blocked(
                f"{self.email} is not the default account of the stack. Run the scenarios "
                "on a fresh stack, where the owner's first request creates the first account."
            )
        loaded = subprocess.run(
            [*PYTHON_COMMAND, "-c", "import druks.settings"],
            capture_output=True,
            text=True,
            check=False,
        )
        if loaded.returncode:
            raise Blocked(
                f"{shlex.join(PYTHON_COMMAND)} cannot load Druks. Set DRUKS_PYTHON:\n"
                f"{loaded.stderr}"
            )
        response = self.client.get(
            "/api/agents/billing",
            params={
                "harness": self.harness,
                "model": self.model,
                "isPrivate": False,
                "ownerId": self.id,
            },
        )
        if response.is_error:
            raise Blocked(f"No credential pays for the agent: {response.text}. {SIGN_IN}")
        provider = self.default_model.partition("/")[0]
        billing = self.billing
        if billing == "subscription":
            credentials = [
                subscription
                for subscription in self.request("GET", "/api/providers/subscriptions")
                if subscription["connected"]
            ]
        else:
            credentials = self.request("GET", "/api/providers/keys")
        if not any(credential["provider"] == provider for credential in credentials):
            raise Blocked(
                f"The shared defaults bill {billing}, and the {provider} {billing} that the "
                f"review runs on is missing. {SIGN_IN}"
            )

    def create_agent(self, label: str, instructions: str, services: list[str]) -> dict:
        """A new public agent, so that both people talk to it, with a name of its own on
        each run."""
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        return self.request(
            "POST",
            "/api/agents",
            json={
                "name": f"Memory scenario {label} {stamp}",
                "description": "An agent that a memory scenario creates.",
                "instructions": instructions,
                "skills": [],
                "services": services,
                "harness": self.harness,
                "model": self.model,
                "isPrivate": False,
            },
        )

    def talk_to(self, agent: dict, body: str) -> "Conversation":
        """A new conversation with the agent, after the agent answers its first message."""
        detail = self.request(
            "POST", "/api/chat/conversations", json={"body": body, "agentId": agent["id"]}
        )
        conversation = Conversation(self, detail["id"])
        conversation.wait(detail["messages"][0]["id"])
        return conversation

    def list_lessons(self, agent: dict) -> list[dict]:
        return self.request("GET", f"/api/agents/{agent['id']}/lessons")

    def decide(self, agent: dict, lesson: dict, action: str) -> None:
        """Decide a lesson on the agent's page: accept, decline, retire."""
        self.request("POST", f"/api/agents/{agent['id']}/lessons/{lesson['id']}/{action}")


class Conversation:
    def __init__(self, person: Person, conversation_id: str) -> None:
        self.person = person
        self.id = conversation_id
        self.last_review: dict | None = None

    def read(self) -> dict:
        return self.person.request("GET", f"/api/chat/conversations/{self.id}")

    def send(self, body: str) -> list[dict]:
        """Send a message, and return what answered it once its turn ends."""
        message = self.person.request(
            "POST", f"/api/chat/conversations/{self.id}/messages", json={"body": body}
        )
        return self.wait(message["id"])

    def wait(self, message_id: str) -> list[dict]:
        deadline = time.monotonic() + TURN_SECONDS
        while time.monotonic() < deadline:
            detail = self.read()
            message = next(item for item in detail["messages"] if item["id"] == message_id)
            if message["state"] in TURN_ENDS and detail["activeMessageId"] != message_id:
                if message["state"] != "replied":
                    raise Refused(
                        f"The turn of message {message_id} in conversation {self.id} ended "
                        f"{message['state']}. The server log of the stack says why."
                    )
                return [item for item in detail["messages"] if item["replyTo"] == message_id]
            time.sleep(POLL_SECONDS)
        raise Refused(f"The turn of message {message_id} did not end in {TURN_SECONDS}s.")

    def last_turn(self) -> dict:
        """The person's newest message after its turn: the lessons that the turn read,
        the text of the replies, and the tool calls that the replies made."""
        messages = self.read()["messages"]
        sent = [item for item in messages if item["role"] == "user"][-1]
        replies = [item for item in messages if item["replyTo"] == sent["id"]]
        return {
            "lessons": sent["lessons"],
            "reply": "\n\n".join(reply["body"] for reply in replies),
            "tool_calls": [call for reply in replies for call in reply["toolCalls"]],
        }

    def review(self) -> list[dict]:
        """Review the conversation up to its newest message, as Druks does, and
        return the messages that the review added to the conversation. The review runs
        unattended, as the default account, and only that account sees its run: the owner
        follows it. The run stays in ``last_review``."""
        messages = [item for item in self.read()["messages"] if not item["isInternal"]]
        until = messages[-1]
        with (Path(__file__).parent / "propose_lesson.py").open() as script:
            started = subprocess.run(
                [*PYTHON_COMMAND, "-", self.id, until["id"]],
                stdin=script,
                capture_output=True,
                text=True,
                check=False,
            )
        if started.returncode:
            raise Blocked(
                f"{shlex.join(PYTHON_COMMAND)} could not start ProposeLesson:\n{started.stderr}"
            )
        run_id = started.stdout.strip().splitlines()[-1]
        deadline = time.monotonic() + TURN_SECONDS
        while time.monotonic() < deadline:
            review = self.person.request(
                "GET", f"/api/runs/{run_id}", headers={IDENTITY_HEADER: OWNER_EMAIL}
            )["run"]
            if review["state"] in RUN_ENDS:
                break
            time.sleep(POLL_SECONDS)
        else:
            raise Refused(f"ProposeLesson run {run_id} did not end in {TURN_SECONDS}s.")
        if review["state"] != "finished":
            raise Refused(
                f"ProposeLesson run {run_id} ended {review['state']}: {review['failure']}"
            )
        self.last_review = review
        messages = self.read()["messages"]
        return messages[[item["id"] for item in messages].index(until["id"]) + 1 :]

    def review_question(self) -> dict | None:
        """Review the conversation, and return the reply in which Druks asks about the
        proposal, or None."""
        return next((item for item in self.review() if item["question"]), None)


def quoted_rule(reply: dict) -> str:
    """The rule that a proposal reply quotes: its first block of quoted lines. The rules
    that the proposal replaces follow in later blocks."""
    rule = []
    for line in reply["body"].splitlines():
        if line.startswith(">"):
            rule.append(line.removeprefix(">").removeprefix(" "))
        elif rule:
            break
    return "\n".join(rule).strip()


def contains_any(text: str, words: list[str]) -> list[str]:
    return [word for word in words if word.casefold() in text.casefold()]


class Report:
    """The checks of one scenario. Every check prints with its evidence."""

    def __init__(self, title: str) -> None:
        self.failed = []
        print(f"== {title}")

    def note(self, label: str, evidence: object) -> None:
        print(f"   {label}: {evidence}")

    def check(self, label: str, ok: bool, evidence: object) -> bool:
        print(f"[{'ok' if ok else 'FAIL'}] {label}: {evidence}")
        if not ok:
            self.failed.append(label)
        return ok


def judge(title: str, scenario) -> None:
    """Play a scenario, and exit with its result."""
    report = Report(title)
    try:
        scenario(report)
    except Blocked as error:
        print(f"BLOCKED: {error}")
        sys.exit(2)
    except Refused as error:
        report.failed.append(str(error))
    except Exception:  # noqa: BLE001 — a broken script must not read as a FAIL
        traceback.print_exc()
        print("ERROR: the scenario script broke.")
        sys.exit(3)
    if report.failed:
        print(f"FAIL: {'; '.join(report.failed)}")
        sys.exit(1)
    print("PASS")
