import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import textwrap
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
import yaml
from blinker import signal
from conftest import (
    PINNED,
    connect_provider,
    connect_service,
    make_agent_result,
    snapshot_apps,
)
from dbos import DBOS
from druks import doctor
from druks.accounts.context import current_account_id, current_conversation_id
from druks.accounts.dependencies import current_account
from druks.accounts.enums import Role
from druks.accounts.models import Account, PersonalAccessToken
from druks.api import runs as runs_api
from druks.api.dashboard import list_current_schedules
from druks.apps import loader
from druks.chat.models import Conversation, Message
from druks.core.apis.exceptions import RepositoryNotFoundError
from druks.core.apis.github import GitHubAppClient, GitHubClient
from druks.database import configure_session, get_session, session_scope
from druks.durable import AgentCall, FatalError, Run, RunState, WorkflowError
from druks.durable.constants import REPLACE_WAITING_WORKFLOW, REPLACED_FAILURE
from druks.durable.engine import (
    apply_schedules,
    configure_engine,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
    trigger_schedule,
)
from druks.durable.enums import AgentCallStatus
from druks.durable.models import Artifact
from druks.durable.reads import get_subject_response
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.harnesses.providers import AnthropicProvider
from druks.manifests import actions, schemas, steps, watchers
from druks.manifests import loader as manifest_loader
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import StepCheckError
from druks.manifests.models import WatcherPosition
from druks.models import Base
from druks.notifications.constants import SEND_WORKFLOW
from druks.notifications.models import Notification
from druks.notifications.services import get_rendered_ask, validate_in_app_answer
from druks.registry import (
    app_registry,
    event_fields,
    get_instruction,
    get_workflow,
    service_registry,
    webhook_registry,
)
from druks.sandbox.host import Host
from druks.sandbox.layout import get_repo_root, get_work_root
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.secrets.datastructures import Audience
from druks.secrets.enums import IdentityStatus
from druks.secrets.models import VaultSecret
from druks.services import Service, auth
from druks.services.oauth import OauthClient
from druks.settings import Settings, configure_settings, get_settings
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import Skill, SkillCollection
from druks.teams.models import Team
from druks.testing import asgi_client, init_db, worker_name
from druks.user_settings.models import SettingsOverride
from druks.webhooks import Webhook
from druks.webhooks.router import router as webhooks_router
from druks.workflows import Workflow, _fail_replay, _make_step
from fastapi import FastAPI
from fastapi import Response as HTTPResponse
from fastapi.responses import JSONResponse
from githubkit.exception import RequestFailed, RequestTimeout
from githubkit.response import Response
from pydantic import ValidationError, create_model
from sqlalchemy import NullPool, create_engine, delete, func, insert, select, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

# A run of a workflow of an App file needs a launched engine: DBOS takes a workflow
# only before it starts, and only a real run writes its failure.

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_manifest_apps_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"

APP_FILE = """
apiVersion: druks/v1
kind: App
name: run_peers
instructions:
  - name: scout
    prompt: >-
      Look at {{ record.repo }}.{% if workflow.answers %} Answers: {{ workflow.answers }}{% endif %}
    outputs:
      - {name: questions, type: text, many: true}
      - {name: copy, type: markdown}
  - name: review
    prompt: >-
      Review {{ record.repo }} for {{ workflow.title }}.{% if workflow.questions %}
      Asked: {{ workflow.questions | join(", ") }}{% endif %}
    outputs:
      - {name: questions, type: text, many: true}
      - name: stars
      - {name: report, type: markdown, label: Peer report, optional: true}
      - {name: asked, type: number, value: "{{ workflow.questions | length }}"}
  - name: locate
    prompt: Find the home of {{ record.repo }}.
    outputs:
      - {name: home, type: repository}
  - name: audit
    skills: [alpha]
    outputs:
      - {name: verdict, type: text}
  - name: audit_unready
    skills: [alpha, gamma, delta]
    outputs:
      - {name: verdict, type: text}
records:
  - name: Peer
    fields:
      - name: repo
        type: text
        key: true
      - name: stars
        type: number
      - {name: rival, type: Peer}
  - name: Asset
    fields:
      - {name: name, type: text, key: true}
      - {name: size, type: number}
  - name: Release
    fields:
      - {name: tag, type: text, key: true}
      - {name: assets, type: Asset, many: true}
  - name: Sighting
    fields:
      - {name: place, type: text}
  - name: Desk
    fields:
      - {name: code, type: text, key: true}
      - {name: label, type: text}
  - name: Lead
    fields:
      - {name: email, type: text, key: true}
      - {name: desk, type: Desk}
  - name: Product
    fields:
      - {name: repo, type: text, key: true}
      - {name: peers, type: Peer, many: true}
      - {name: releases, type: Release, many: true}
      - {name: sightings, type: Sighting, many: true}
workflows:
  - name: read_product
    record: Product
    steps:
      - name: read
        run: cat
        outputs:
          - {name: releases, optional: true}
          - {name: sightings, optional: true}
  - name: watch_product
    record: Product
    steps:
      - name: watch
        outputs:
          - {name: seen, type: text, value: "{{ record.repo }}"}
      - {name: confirm, ask: [seen, peers]}
      - {name: tell, run: cat}
  - name: check_peer
    record: Peer
    steps:
      - {name: check, uses: check-a-peer}
  - name: sum_up_peer
    record: Peer
    steps:
      - {name: sum, uses: sum-up-a-peer}
      - {name: tell, run: cat}
  - name: ask_peer
    record: Peer
    inputs:
      - {name: brief, type: markdown, optional: true}
      - {name: questions, type: text, many: true, optional: true}
    steps:
      - {name: clarify, ask: [brief, questions]}
      - {name: tell, run: cat}
  - name: ask_after_review
    record: Peer
    inputs:
      - {name: title, type: text}
    steps:
      - {name: first, instruction: review}
      - {name: clarify, ask: [questions]}
  - name: ask_peer_twice
    record: Peer
    inputs:
      - {name: questions, type: text, many: true}
    steps:
      - {name: clarify, ask: [questions]}
      - {name: confirm, ask: [questions]}
      - {name: tell, run: cat}
  - name: price_peer
    record: Peer
    inputs:
      - {name: amount, type: number, optional: true}
      - {name: currency, type: text, optional: true}
      - {name: tags, type: text, many: true, optional: true}
      - {name: rating, type: text, optional: true}
      - {name: is_public, type: boolean, optional: true}
    outputs:
      - name: price
    steps:
      - name: total
        outputs:
          - name: price
            type: text
            value: "{{ workflow.amount }} {{ workflow.currency | upper }}"
          - {name: stars, type: number, value: "{{ workflow.amount }}"}
          - {name: code, optional: true, value: "{{ workflow.amount }}"}
          - {name: labels, type: text, many: true, optional: true, value: "{{ workflow.tags }}"}
          - {name: rank, type: number, optional: true, value: "{{ workflow.rating }}"}
      - name: publish
        needs: [is_public, stars]
        run: cat
      - name: close
        run: cat
  - name: rate_peer
    record: Peer
    inputs:
      - {name: stars, optional: true}
    steps:
      - {name: rate, needs: [stars], run: "true"}
      - {name: stamp, needs: [started_at], run: "true"}
  - name: track_peer
    record: Peer
    inputs:
      - {name: stars, default: 5}
      - name: rival
    steps:
      - {name: rate, needs: [rival.stars], run: "true"}
      - {name: tell, run: cat}
  - name: score_peer
    record: Peer
    inputs:
      - name: title
        type: text
      - name: stars
        optional: true
      - name: depth
        type: number
        optional: true
      - name: subject
        type: text
        optional: true
    outputs:
      - name: note
    steps:
      - name: look
        run: cat
        outputs:
          - {name: note, type: text}
      - name: score
        shell: python
        run: |
          print('{"stars": 12}')
        outputs:
          - name: stars
  - name: review_peer
    record: Peer
    inputs:
      - {name: title, type: text}
    steps:
      - {name: first, instruction: review}
      - {name: second, needs: [questions], instruction: review}
      - {name: close, run: cat}
  - name: locate_peer
    record: Peer
    steps:
      - {name: locate, instruction: locate}
  - name: audit_peer
    record: Peer
    steps:
      - {name: audit, instruction: audit}
  - name: audit_peer_unready
    record: Peer
    steps:
      - {name: audit, instruction: audit_unready}
  - name: audit_peer_with_resend
    record: Peer
    steps:
      - {name: audit, instruction: audit, secrets: [resend.api_key]}
  - name: research_peer
    record: Peer
    runs:
      onDemand: true
    needs: [stars]
    inputs:
      - {name: count, type: number, optional: true, default: 3}
      - name: stars
      - {name: repo, optional: true, default: getdruks/other}
    steps:
      - {name: research, run: "true"}
  - name: greet_lead
    record: Lead
    runs:
      onRecordAdd: true
    inputs:
      - {name: note, type: text}
      - {name: tone, type: text, optional: true, default: warm}
    steps:
      - {name: greet, run: cat}
  - name: route_lead
    record: Lead
    runs:
      onRecordAdd: true
    needs: [desk.label]
    inputs:
      - {name: desk, optional: true}
      - {name: backup, type: Desk, optional: true}
      - {name: weight, type: number, optional: true, default: 2}
    steps:
      - {name: route, run: tee}
"""


def _pg_up() -> bool:
    try:
        psycopg.connect(f"{PG_BASE}/postgres", connect_timeout=2).close()
        return True
    except psycopg.Error:
        return False


pytestmark = [
    pytest.mark.skipif(not _pg_up(), reason="test Postgres not reachable"),
    pytest.mark.asyncio(loop_scope="module"),
]

WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: count-open-peers
runs:
  onDemand: true
needs: [floor]
inputs:
  - {name: floor, type: text, optional: true, default: low}
steps:
  - {name: count, run: "true"}
"""
INSTRUCTION_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: name-a-peer
runs:
  onDemand: true
inputs:
  - {name: topic, type: text}
instructions:
  - name: suggest
    prompt: "Name a peer for {{ workflow.topic }}."
    outputs:
      - {name: peer, type: text}
outputs:
  - name: peer
steps:
  - {name: pick, instruction: suggest}
"""
MAIL_APP_FILE = """
apiVersion: druks/v1
kind: App
name: read_mail
instructions:
  - name: sum_up
    prompt: Sum up the mail of {{ record.account }}.
    outputs:
      - {name: summary, type: text}
records:
  - name: Mailbox
    fields:
      - {name: account, type: mailhost, key: true}
      - {name: summary, type: text}
workflows:
  - name: fetch_mail
    record: Mailbox
    steps:
      - {name: fetch, run: "true", secrets: [account]}
  - name: sum_up_mail
    record: Mailbox
    steps:
      - {name: sum_up, instruction: sum_up, secrets: [account]}
  - name: label_mail
    record: Mailbox
    steps:
      - {name: label, uses: label-my-mail}
  - name: confirm_then_fetch
    record: Mailbox
    inputs:
      - {name: questions, type: text, many: true}
    steps:
      - {name: confirm, ask: [questions]}
      - {name: fetch, run: "true", secrets: [account]}
"""
MAIL_STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: label-my-mail
inputs:
  - {name: account, type: mailhost}
secrets: [account]
run: "true"
"""
USES_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: check-any-peer
runs:
  onDemand: true
inputs:
  - {name: repo, type: text, optional: true}
steps:
  - {name: look, uses: check-a-peer}
"""
REPO_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: read-a-repo
runs:
  onDemand: true
inputs:
  - {name: repo, type: repository, optional: true}
steps:
  - {name: read, run: cat}
  - {name: count, run: cat}
"""
REPOS_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: scan-many-repos
runs:
  onDemand: true
inputs:
  - {name: repos, type: repository, many: true}
steps:
  - {name: scan, run: cat}
"""
SITE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: sum_sites
records:
  - name: Codebase
    fields:
      - {name: repo, type: repository, key: true}
      - {name: summary, type: text}
instructions:
  - name: write
    prompt: "Read the code in {{ workspace.repo_path }}."
    outputs:
      - {name: summary, type: text}
workflows:
  - name: sum_up
    record: Codebase
    runs:
      onDemand: true
    inputs:
      - {name: questions, type: text, many: true}
    steps:
      - {name: count, run: cat}
      - {name: clarify, ask: [questions]}
      - {name: write, instruction: write}
"""
# The tick of review_site starts a run on each row of Website, so only its own tests add one.
REPO_SCHEDULE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: review_sites
records:
  - name: Website
    fields:
      - {name: repo, type: repository, key: true}
workflows:
  - name: review_site
    record: Website
    runs:
      onSchedule: "0 0 1 1 *"
    steps:
      - {name: read, run: cat}
"""
STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: check-a-peer
inputs:
  - {name: repo, type: text}
  - {name: depth, type: number, default: 2}
outputs:
  - {name: stars, type: number}
secrets: [resend.api_key]
shell: python
run: |
  print('{"stars": 3}')
"""
PROMPT_STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: sum-up-a-peer
inputs:
  - {name: repo, type: text}
outputs:
  - {name: summary, type: text}
secrets: [resend.api_key]
prompt: "Sum up {{ workflow.repo }}."
skills: [alpha]
"""
# A Rival names its Brand in ``brand``, and a Brand lists its Rivals in ``rivals``.
CHANGE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: track_brands
records:
  - name: Brand
    fields:
      - {name: name, type: text, key: true}
      - {name: profile, type: text, editable: true}
      - {name: summary, type: text}
      - {name: rivals, type: Rival, many: true}
  - name: Rival
    fields:
      - {name: repo, type: text, key: true}
      - {name: profile, type: text, editable: true}
      - {name: due, type: time, editable: true}
      - {name: brand, type: Brand, editable: true}
workflows:
  - name: compare_rival
    record: Rival
    runs:
      onRecordAdd: true
      onRecordChange: [Rival, Brand]
    inputs:
      - {name: brand, optional: true}
    steps:
      - {name: compare, run: compare}
  - name: sum_up_brand
    record: Brand
    runs:
      onRecordChange: [Brand]
    needs: [profile]
    steps:
      - name: sum
        run: sum
        outputs:
          - {name: summary, optional: true}
      - {name: tell, run: tell}
  - name: score_brand
    record: Brand
    steps:
      - name: score
        run: score
        outputs:
          - {name: profile, optional: true}
          - {name: rivals, optional: true}
"""

# ``compare_team`` runs after ``score_team`` on the same Squad, and ``report_scans`` runs
# after the Workflow file ``scan-all-teams``, with no row. ``rate_team`` calls the Workflow
# file ``rate-a-team``.
FINISH_APP_FILE = """
apiVersion: druks/v1
kind: App
name: follow_teams
records:
  - name: Squad
    fields:
      - {name: name, type: text, key: true}
      - {name: coach, type: text}
workflows:
  - name: score_team
    record: Squad
    inputs:
      - {name: brief, type: text, optional: true}
      - {name: title, type: text, optional: true}
      - {name: coach, optional: true}
    outputs:
      - {name: score, optional: true}
      - {name: grade, optional: true}
      - {name: opponent, optional: true}
    steps:
      - name: rate
        run: rate
        outputs:
          - {name: score, type: number, optional: true}
          - {name: grade, type: text, optional: true}
          - {name: opponent, type: text, optional: true}
          - {name: coach, optional: true}
      - {name: confirm, ask: [brief]}
  - name: compare_team
    record: Squad
    runs:
      onWorkflowFinished: [score_team]
    needs: [score]
    inputs:
      - {name: brief, type: text, optional: true}
      - {name: title, type: text, optional: true}
      - {name: score, type: number, optional: true}
      - {name: grade, type: number, optional: true}
      - {name: opponent, type: Squad, optional: true}
      - {name: coach, optional: true}
    steps:
      - {name: compare, run: compare}
  - name: report_scans
    runs:
      onWorkflowFinished: [scan-all-teams]
    inputs:
      - {name: findings, type: text, optional: true}
    steps:
      - {name: report, run: report}
  - name: rate_team
    record: Squad
    steps:
      - {name: rate, uses: rate-a-team}
      - {name: tell, run: tell}
"""
RATE_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: rate-a-team
inputs:
  - {name: name, type: text}
outputs:
  - name: rating
steps:
  - name: judge
    run: judge
    outputs:
      - {name: rating, type: number}
"""
SCAN_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: scan-all-teams
outputs:
  - {name: findings, optional: true}
steps:
  - name: scan
    run: scan
    outputs:
      - {name: findings, type: text, optional: true}
"""
FILE_REPORT_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: file-scan-report
runs:
  onWorkflowFinished: [scan-all-teams]
inputs:
  - {name: findings, type: text, optional: true}
steps:
  - {name: file, run: file}
"""

# Each tick starts a run on each row of the record, so no other test adds a Contender. The
# cron never fires during the tests: a test fires a tick with trigger_schedule.
SIGN_IN_SCHEDULE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: sort_inboxes
records:
  - name: Inbox
    fields:
      - {name: account, type: linear, key: true}
  - name: Outbox
    fields:
      - {name: account, type: linear, key: true}
      - {name: due, type: time}
workflows:
  - name: sort_inbox
    record: Inbox
    runs:
      onSchedule: "0 0 1 1 *"
    steps:
      - {name: sort, run: "true"}
  - name: send_outbox
    record: Outbox
    runs:
      onSchedule: due
    steps:
      - {name: send, run: "true"}
"""
SCHEDULE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: watch_contenders
records:
  - name: Market
    fields:
      - {name: name, type: text, key: true}
      - {name: profile, type: text}
  - name: Contender
    fields:
      - {name: repo, type: text, key: true}
      - {name: stars, type: number}
      - {name: market, type: Market}
      - {name: due, type: time, editable: true}
      - {name: reminders, type: Reminder, many: true}
  - name: Reminder
    fields:
      - {name: note, type: text, key: true}
      - {name: at, type: time}
workflows:
  - name: check_contender
    record: Contender
    runs:
      onSchedule: "0 0 1 1 *"
    needs: [market.profile]
    inputs:
      - {name: stars}
      - {name: note, type: text, optional: true, default: Hello}
    steps:
      - {name: check, run: check}
  - name: remind_contender
    record: Contender
    runs:
      onSchedule: due
    needs: [market.profile]
    steps:
      - {name: remind, run: remind}
  - name: welcome_contender
    record: Contender
    runs:
      onRecordAdd: true
    inputs:
      - {name: market}
      - {name: due}
    steps:
      - {name: welcome, run: welcome}
  - name: plan_contender
    record: Contender
    steps:
      - name: plan
        run: plan
        outputs:
          - {name: due, optional: true}
          - {name: reminders, optional: true}
  - name: ping_reminder
    record: Reminder
    runs:
      onSchedule: at
    steps:
      - {name: ping, run: ping}
  - name: sum_up_week
    runs:
      onSchedule: "0 0 1 1 *"
    steps:
      - {name: sum, run: sum}
"""

# The webhook ``Pushes`` of the runtime publishes these events. A test gives each push a repo
# of its own, so that it starts runs only on its own rows.
EVENT_APP_FILE = """
apiVersion: druks/v1
kind: App
name: hear_pushes
records:
  - name: Site
    fields:
      - {name: repo, type: text, key: true}
      - {name: branch, type: text}
      - {name: note, type: text}
      - {name: mirrors, type: Mirror, many: true}
  - name: Mirror
    fields:
      - {name: repo, type: text, key: true}
workflows:
  - name: publish_site
    record: Site
    runs:
      onEvent:
        site.pushed: {to_default_branch: true}
    needs: [note]
    inputs:
      - {name: branch, optional: true}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: publish, run: publish}
  - name: mirror_site
    record: Mirror
    runs:
      onEvent:
        site.pushed: {}
    steps:
      - {name: mirror, run: mirror}
  - name: note_push
    runs:
      onEvent:
        site.pushed: {branch: main}
        site.forked: {}
    inputs:
      - {name: repo, type: text}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: note, run: note}
"""

# The webhook ``Pushes`` publishes the events that these files save. A test gives each issue
# a url of its own.
SAVE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: save_issues
records:
  - name: Board
    fields:
      - {name: board, type: text, key: true}
  - name: Remark
    fields:
      - {name: text, type: text, key: true}
  - name: Issue
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text, maxLength: 20}
      - {name: labels, type: text, many: true}
      - {name: due, type: time}
      - {name: seen, type: time, many: true}
      - {name: count, type: number}
      - {name: closed, type: boolean}
      - {name: stage, type: text, editable: true}
      - {name: board, type: Board}
      - {name: notes, type: Remark, many: true}
    saves:
      onEvent:
        issue.saved: {}
        issue.filed: {kind: bug}
workflows:
  - name: triage_issue
    record: Issue
    runs:
      onRecordAdd: true
    needs: [title]
    inputs:
      - {name: brief, type: text}
    steps:
      - {name: triage, run: triage}
  - name: sum_up_issue
    record: Issue
    runs:
      onRecordChange: [Issue]
    needs: [title]
    steps:
      - {name: sum, run: sum}
  - name: note_issue
    record: Issue
    runs:
      onEvent:
        issue.saved: {}
    steps:
      - {name: note, run: note}
  - name: remind_issue
    record: Issue
    runs:
      onSchedule: due
    steps:
      - {name: remind, run: remind}
"""

LOG_APP_FILE = """
apiVersion: druks/v1
kind: App
name: log_issues
records:
  - name: Entry
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text}
    saves:
      onEvent:
        issue.saved: {}
"""
# A watcher runs the Python file that SCRIPT names, which a test writes.
MAIL_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: mailhost-watch-inbox
watches: mailhost
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: mailhost.mail_received
  fields: [sender, subject, name]
shell: python
run: |
  exec(open("SCRIPT").read())
"""
TRIAGE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: triage_mail
records:
  - name: Mailbag
    fields:
      - {name: account, type: mailhost, key: true}
workflows:
  - name: triage
    record: Mailbag
    runs:
      onEvent:
        mailhost.mail_received: {}
    inputs:
      - {name: sender, type: text, optional: true}
      - {name: name, type: text, optional: true}
    steps:
      - {name: triage, run: triage}
"""
BOUNCE_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: resend-watch-bounces
watches: resend
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: resend.bounced
  fields: [address, reason]
run: |
  python3 SCRIPT
"""
BOUNCE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: keep_bounces
records:
  - name: Bounce
    fields:
      - {name: address, type: text, key: true}
      - {name: reason, type: text}
    saves:
      onEvent:
        resend.bounced: {}
workflows:
  - name: note_bounce
    runs:
      onEvent:
        resend.bounced: {}
    inputs:
      - {name: address, type: text}
    steps:
      - {name: note, run: note}
"""
IDLE_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: resend-watch-idle
watches: resend
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: resend.idled
run: echo
"""


@pytest.fixture(scope="module", autouse=True)
async def runtime(tmp_path_factory):
    """A launched engine on a database of its own, with the app of the App file above
    and one row of its record."""
    original_settings = get_settings()
    apps = dict(app_registry._items)
    services = dict(service_registry._items)
    restore_apps = snapshot_apps()
    tables = set(Base.metadata.tables)
    admin = psycopg.connect(f"{PG_BASE}/postgres", autocommit=True)
    admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {DB}")
    admin.close()

    data_dir = tmp_path_factory.mktemp("data")
    (data_dir / "manifests").mkdir()
    (data_dir / "manifests" / "run-peers.yaml").write_text(APP_FILE)
    (data_dir / "manifests" / "count-open-peers.yaml").write_text(WORKFLOW_FILE)
    (data_dir / "manifests" / "name-a-peer.yaml").write_text(INSTRUCTION_WORKFLOW_FILE)
    (data_dir / "manifests" / "check-a-peer.yaml").write_text(STEP_FILE)
    (data_dir / "manifests" / "sum-up-a-peer.yaml").write_text(PROMPT_STEP_FILE)
    (data_dir / "manifests" / "check-any-peer.yaml").write_text(USES_WORKFLOW_FILE)
    (data_dir / "manifests" / "read-a-repo.yaml").write_text(REPO_WORKFLOW_FILE)
    (data_dir / "manifests" / "scan-many-repos.yaml").write_text(REPOS_WORKFLOW_FILE)
    (data_dir / "manifests" / "sum-sites.yaml").write_text(SITE_APP_FILE)
    (data_dir / "manifests" / "review-sites.yaml").write_text(REPO_SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "read-mail.yaml").write_text(MAIL_APP_FILE)
    (data_dir / "manifests" / "label-my-mail.yaml").write_text(MAIL_STEP_FILE)
    (data_dir / "manifests" / "track-brands.yaml").write_text(CHANGE_APP_FILE)
    (data_dir / "manifests" / "watch-contenders.yaml").write_text(SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "sort-inboxes.yaml").write_text(SIGN_IN_SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "follow-teams.yaml").write_text(FINISH_APP_FILE)
    (data_dir / "manifests" / "rate-a-team.yaml").write_text(RATE_WORKFLOW_FILE)
    (data_dir / "manifests" / "scan-all-teams.yaml").write_text(SCAN_WORKFLOW_FILE)
    (data_dir / "manifests" / "file-scan-report.yaml").write_text(FILE_REPORT_WORKFLOW_FILE)
    (data_dir / "manifests" / "hear-pushes.yaml").write_text(EVENT_APP_FILE)
    (data_dir / "manifests" / "save-issues.yaml").write_text(SAVE_APP_FILE)
    (data_dir / "manifests" / "log-issues.yaml").write_text(LOG_APP_FILE)
    scripts = tmp_path_factory.mktemp("scripts")
    (data_dir / "manifests" / "mailhost-watch-inbox.yaml").write_text(
        MAIL_WATCHER_FILE.replace("SCRIPT", str(scripts / "mailhost.py"))
    )
    (data_dir / "manifests" / "triage-mail.yaml").write_text(TRIAGE_APP_FILE)
    (data_dir / "manifests" / "resend-watch-bounces.yaml").write_text(
        BOUNCE_WATCHER_FILE.replace("SCRIPT", str(scripts / "resend.py"))
    )
    (data_dir / "manifests" / "keep-bounces.yaml").write_text(BOUNCE_APP_FILE)
    (data_dir / "manifests" / "resend-watch-idle.yaml").write_text(IDLE_WATCHER_FILE)
    shutil.copy(Path(__file__).parent / "vendor-review.yaml", data_dir / "manifests")
    shutil.copy(Path(__file__).parent / "resend.yaml", data_dir / "manifests")
    webhooks = dict(webhook_registry._items)
    declared = {name: set(fields) for name, fields in event_fields.items()}

    class Pushes(Webhook):
        """Publishes the event ``event`` of the body with its ``facts``, as the GitHub user
        ``person``, and then raises the error ``fail`` of the body, if any. The check of the
        files reads its events."""

        provider = "github"
        category = "file-pushes"
        events = {
            "site.pushed": ["repo", "to_default_branch", "paths", "branch"],
            "site.forked": ["repo", "is_fork", "author_is_bot", "author_can_write"],
            "issue.saved": ["url", "title", "brief"],
            "issue.filed": [
                "url",
                "kind",
                "board",
                "brief",
                "is_fork",
                "author_is_bot",
                "author_can_write",
            ],
        }

        async def request_is_authentic(self):
            return True

        def get_delivery_key(self):
            return self.data["key"]

        def get_action(self):
            return "push"

        def get_actor_id(self):
            return self.data["person"]

        async def on_push(self):
            await self.publish(self.data["event"], **self.data["facts"])
            if fail := self.data.get("fail"):
                raise {"error": RuntimeError("down"), "refused": PermissionDenied("refused")}[fail]
            return JSONResponse({"ok": True})

    class Edits(Pushes):
        """Publishes each field of an issue. ``Pushes`` publishes a few of them, so a
        delivery of ``Pushes`` lacks the others."""

        path = "github/issue-edits/"
        events = {
            "issue.saved": [
                "url",
                "title",
                "brief",
                "labels",
                "due",
                "count",
                "closed",
                "board",
                "notes",
                "seen",
            ]
        }

    class Mailhost(Service):
        """A service that people sign in to, and whose host takes their sign-in."""

        host = "api.mailhost.example"

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://login.mailhost.example/authorize",
                token_endpoint="https://login.mailhost.example/token",
                identity_endpoint="https://login.mailhost.example/me",
                identity_key="email",
                app_file_scopes=("mail.read",),
            )

    configure_settings(Settings(database_url=URL, data_dir=data_dir))  # pyright: ignore[reportCallIssue]
    loader.load_installed_apps()
    workflow = get_workflow("run_peers.score_peer")

    class Scout(Workflow):
        """Calls the instruction of the App file once, at the level of the body, so that
        DBOS keeps its answer as a step result."""

        app = ""
        kind = "scout-peer"
        subject = workflow.subject

        async def run_multistep(self) -> dict:
            peer = await self.subject
            # The key of a row is its text, and ``repo`` is the key of Peer.
            return await get_instruction("run_peers.scout")(record={"repo": str(peer)})

    class AskAgain(Workflow):
        """Starts ``ask_peer`` on its own Peer from its body, and returns the new run."""

        app = ""
        kind = "ask-peer-again"
        subject = workflow.subject

        async def run_multistep(self, questions: list[str]) -> str:
            peer = await self.subject
            return await get_workflow("run_peers.ask_peer").start(
                {"questions": questions}, subject=peer
            )

    class Relay(Workflow):
        """Starts itself ``depth`` times, each run from the body of the run before, and
        the last run starts ``score_peer`` on the Peer with the id ``peer_id``."""

        app = ""
        kind = "relay-peer"

        async def run_multistep(self, depth: int, peer_id: int) -> str:
            if depth:
                return await Relay.start(subject=None, depth=depth - 1, peer_id=peer_id)
            async with get_session(engine) as session:
                peer = await session.get(workflow.subject, peer_id)
            return await workflow.start({"title": "Hop", "stars": 3}, subject=peer)

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    with Session(schema_engine, expire_on_commit=False) as session:
        # A run gives its times in the time zone of its account.
        session.add(Account(username="op@example.com", is_default=True, timezone="Asia/Kolkata"))
        session.execute(insert(workflow.subject.__table__).values(repo="getdruks/druks"))
        peer = session.scalar(select(workflow.subject))
        session.commit()
    schema_engine.dispose()
    engine = create_async_engine(URL, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    # An earlier module can leave a client that it built on its own database.
    get_dbos_client.cache_clear()
    async with session_scope(engine):
        await connect_provider(AnthropicProvider, {"claudeAiOauth": {"accessToken": "token"}})
    async with session_scope(engine) as session:
        await SkillCollection.create(
            session,
            source="https://github.com/o/r",
            name="o/r",
            skills=[
                InstalledSkill(name=name, description=name, path=f"/p/{name}", content_hash=name)
                for name in ("alpha", "beta", "gamma")
            ],
        )
        (await Skill.get(session, "gamma")).enabled = False
    init_dbos()
    await launch()
    try:
        yield SimpleNamespace(
            engine=engine,
            workflow=workflow,
            scout=Scout,
            ask_again=AskAgain,
            relay=Relay,
            peer=peer,
            scripts=scripts,
        )
    finally:
        shutdown()
        await engine.dispose()
        configure_settings(original_settings)
        webhook_registry._items = webhooks
        event_fields.clear()
        event_fields.update(declared)
        app_registry._items.clear()
        app_registry._items.update(apps)
        service_registry._items.clear()
        service_registry._items.update(services)
        restore_apps()
        for name in set(Base.metadata.tables) - tables:
            Base.metadata.remove(Base.metadata.tables[name])
        for name in [name for name in sys.modules if name.startswith("druks_manifest_")]:
            del sys.modules[name]


async def test_a_start_is_refused_with_a_required_input_missing_or_a_wrong_type(runtime):
    with pytest.raises(ValidationError) as refused:
        await runtime.workflow.start(subject=runtime.peer, depth=2, stars="many")

    # ``stars`` has only a name, so it takes the type of the field ``stars``.
    assert {error["loc"][0] for error in refused.value.errors()} == {"title", "stars"}


async def test_a_start_takes_the_inputs_as_one_mapping_or_as_keywords_never_both(runtime):
    with pytest.raises(WorkflowError, match="Pass one of them"):
        await runtime.workflow.start({"title": "Druks"}, subject=runtime.peer, depth=2)


async def wait_for_the_end(engine, run_id, *, timeout: float = 15):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(engine) as session:
            run = await session.get(Run, run_id)
        if run and run.state in (RunState.FINISHED, RunState.FAILED, RunState.CANCELLED):
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"The run {run_id} did not end.")


async def wait_for_the_state(engine, run_id, state):
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(engine) as session:
            run = await session.get(Run, run_id)
        if run and run.state == state:
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"The run {run_id} is not {state}.")


@pytest.fixture
def box(monkeypatch):
    """The fake boxes of a run. A test gives it what its scripts, as ``script``, and its
    agent answer. Each box that a run asks for is a new one, ``host-1`` and up. ``log``
    holds when each box started, ran an agent and was released. ``secrets`` holds the
    entries that each box started with. ``checkouts`` holds each git command of a clone,
    with its box."""
    host = SimpleNamespace(log=[], secrets=[], checkouts=[])

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, secrets=None, **_kwargs):
        host.secrets.append(secrets)
        opened = sum(event == "start" for event, _ in host.log)
        record = SimpleNamespace(id=f"host-{opened + 1}", ssh_username="root")
        each = Host(record=record)  # type: ignore[arg-type]

        async def exec(command, **kwargs):
            # The workspace makes its work root before each command.
            if command[0] == "mkdir":
                return subprocess.CompletedProcess(command, 0, "", "")
            # The checkout of a run's repository: each box is new, and holds no clone.
            if command[0] == "test":
                return subprocess.CompletedProcess(command, 1, "", "")
            if command[0] == "git" or "git clone" in command[-1]:
                host.checkouts.append((each.id, command))
                return subprocess.CompletedProcess(command, 0, "", "")
            return await host.script(command, **kwargs)

        async def run_agent(*args, **kwargs):
            host.log.append(("agent", each.id))
            return await host.run_agent(*args, **kwargs)

        each.exec = exec
        each.run_agent = run_agent
        host.log.append(("start", each.id))
        try:
            yield each
        finally:
            host.log.append(("release", each.id))

    @asynccontextmanager
    async def lease(self, *, host_id):
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)
    monkeypatch.setattr("druks.sandbox.client.Client.lease", lease)
    return host


def printing(answer: dict) -> subprocess.CompletedProcess:
    """A command that prints ``answer`` as JSON and ends well."""
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(answer), stderr="")


async def add_row(engine, model, **values):
    table = model.__table__
    async with get_session(engine) as session:
        row_id = await session.scalar(insert(table).values(values).returning(table.c.id))
        await session.commit()
        return await session.get(model, row_id)


async def get_times(engine, run_id: str) -> dict:
    """The times that Druks gives to the run, when no run on its row finished before."""
    async with get_session(engine) as session:
        run = await session.get(Run, run_id)
    zone = ZoneInfo(run.account.local_timezone)
    return {"started_at": run.created_at.astimezone(zone).isoformat(), "since": None}


async def get_result(engine, run_id: str):
    """The result of the run, as its finished event holds it, once DBOS ends the run."""
    await (await get_dbos_client().retrieve_workflow_async(run_id)).get_result()
    async with get_session(engine) as session:
        return await session.scalar(
            select(Event.payload["result"]).where(
                Event.type == "workflow.finished", Event.payload["run"].astext == run_id
            )
        )


async def test_a_run_step_reads_its_row_on_stdin_and_the_run_returns_the_outputs(runtime, box):
    review = get_workflow("vendor_review.review_buyer")
    buyer = await add_row(runtime.engine, review.subject, name="acme")
    plan_class = sys.modules[review.__module__].Plan
    await add_row(runtime.engine, plan_class, code="team", tier="team", _buyer_id=buyer.id)
    box.script = AsyncMock(return_value=printing({"plans": []}))

    run_id = await review.start(subject=buyer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert box.script.await_args.args[0] == ["bash", "-c", "echo '{\"plans\": []}'\n"]
    assert json.loads(box.script.await_args.kwargs["stdin"]) == {
        "record": {"name": "acme", "plans": [{"code": "team", "summary": None, "tier": "team"}]},
        "workflow": await get_times(runtime.engine, run_id),
    }
    assert await get_result(runtime.engine, run_id) == {"plans": []}


async def test_a_later_step_reads_an_answer_and_an_answer_named_like_a_field_goes_to_the_row(
    runtime, box
):
    peers = runtime.workflow.subject
    first = await add_row(runtime.engine, peers, repo="getdruks/first")
    rival = await add_row(runtime.engine, peers, repo="getdruks/rival", stars=3, rival=first.id)
    peer = await add_row(runtime.engine, peers, repo="getdruks/steps", rival=rival.id)
    box.script = AsyncMock(side_effect=[printing({"note": "busy"}), printing({"stars": 12})])

    # An input of a file can take the name of an argument of start().
    run_id = await runtime.workflow.start({"title": "Druks", "subject": "Plans"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    look, score = box.script.await_args_list
    # A link holds the fields of the linked row, and a link in that row holds an id.
    assert json.loads(look.kwargs["stdin"]) == {
        "record": {
            "repo": "getdruks/steps",
            "stars": None,
            "rival": {"repo": "getdruks/rival", "stars": 3, "rival": first.id},
        },
        "workflow": {"title": "Druks", "stars": None, "depth": None, "subject": "Plans"}
        | await get_times(runtime.engine, run_id),
    }
    assert score.args[0] == ["python3", "-c", "print('{\"stars\": 12}')\n"]
    assert json.loads(score.kwargs["stdin"])["workflow"]["note"] == "busy"
    table = peers.__table__
    async with get_session(runtime.engine) as session:
        stars = await session.scalar(select(table.c.stars).where(table.c.id == peer.id))
        lines = await session.scalars(
            select(Event.payload).where(
                Event.type == "fields.written", Event.subject_id == str(peer.id)
            )
        )
        summaries = [line["summary"] for line in lines]
    assert (stars, summaries) == (12, ["score: stars"])
    assert await get_result(runtime.engine, run_id) == {"note": "busy"}


async def test_a_step_with_no_outputs_of_a_workflow_file_reads_no_record_and_prints_nothing(
    runtime, box
):
    box.script = AsyncMock(return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""))

    run_id = await get_workflow("count-open-peers").start({"floor": "low"}, subject=None)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert json.loads(box.script.await_args.kwargs["stdin"]) == {
        "record": None,
        "workflow": {"floor": "low"} | await get_times(runtime.engine, run_id),
    }


async def test_a_script_that_exits_with_an_error_fails_the_run_and_names_its_step(runtime, box):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/exit")
    box.script = AsyncMock(
        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="no network")
    )

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'look' of the workflow 'run_peers.score_peer' exited with the code 1. "
        "The end of its stderr:\nno network",
    )


async def test_an_answer_of_a_wrong_type_fails_the_run_and_changes_no_field(runtime, box):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/wrong")
    box.script = AsyncMock(side_effect=[printing({"note": "busy"}), printing({"stars": "many"})])

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    table = runtime.workflow.subject.__table__
    async with get_session(runtime.engine) as session:
        stars = await session.scalar(select(table.c.stars).where(table.c.id == peer.id))
    assert (run.state, run.failure, stars) == (
        RunState.FAILED,
        "The step 'score' of the workflow 'run_peers.score_peer' printed an answer that does "
        "not fit its outputs: stars.int: Input should be a valid integer, unable to parse "
        "string as an integer; stars.float: Input should be a valid number, unable to parse "
        "string as a number. Print one JSON object with the outputs of the step, and write "
        "each other line to stderr.",
        None,
    )


async def test_a_recovered_run_does_not_run_a_finished_step_again(runtime, box):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/recover")
    box.script = AsyncMock(
        side_effect=[printing({"note": "busy"}), asyncio.CancelledError(), printing({"stars": 1})]
    )

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    # The process stops in the second step. Recovery runs the body again.
    deadline = asyncio.get_event_loop().time() + 15
    while box.script.await_count < 2 and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    await DBOS.resume_workflow_async(run_id)

    assert await get_result(runtime.engine, run_id) == {"note": "busy"}
    assert [call.args[0][0] for call in box.script.await_args_list] == [
        "bash",
        "python3",
        "python3",
    ]


async def answer_rows(runtime, box, kind, owner, **answer):
    """Run the workflow ``kind`` on the row ``owner`` with a script that prints
    ``answer``. Give the ended run and the feed lines of its written fields."""
    box.script = AsyncMock(return_value=printing(answer))
    run_id = await get_workflow(kind).start(subject=owner)
    run = await wait_for_the_end(runtime.engine, run_id)
    async with get_session(runtime.engine) as session:
        feed = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "fields.written", Event.payload["run"].astext == run_id
            )
        )
        return run, feed.all()


async def list_rows(engine, model, *names, **owner):
    """The values of the columns ``names`` of each row of ``model`` that the row
    ``owner`` lists, from the oldest row."""
    table = model.__table__
    async with get_session(engine) as session:
        rows = await session.execute(
            select(*[table.c[name] for name in names]).filter_by(**owner).order_by(table.c.id)
        )
        return [tuple(row) for row in rows]


async def test_an_answer_named_like_a_many_field_saves_its_rows_by_key(runtime, box):
    review = get_workflow("vendor_review.review_buyer")
    plan_class = sys.modules[review.__module__].Plan
    buyer = await add_row(runtime.engine, review.subject, name="keyed")
    other_buyer = await add_row(runtime.engine, review.subject, name="other")
    await add_row(runtime.engine, plan_class, code="free", tier="free", _buyer_id=buyer.id)
    await add_row(runtime.engine, plan_class, code="team", summary="Old", _buyer_id=buyer.id)
    await add_row(runtime.engine, plan_class, code="enterprise", _buyer_id=other_buyer.id)

    run, feed = await answer_rows(
        runtime,
        box,
        "vendor_review.review_buyer",
        buyer,
        plans=[
            {"code": "team", "summary": None, "tier": "team"},
            {"code": "enterprise", "summary": "Call us", "tier": "enterprise"},
        ],
    )

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    columns = ("code", "summary", "tier")
    assert await list_rows(runtime.engine, plan_class, *columns, _buyer_id=buyer.id) == [
        ("free", None, "free"),
        ("team", None, "team"),
        ("enterprise", "Call us", "enterprise"),
    ]
    # A key names a row only among the rows of one owner row.
    assert await list_rows(runtime.engine, plan_class, *columns, _buyer_id=other_buyer.id) == [
        ("enterprise", None, None)
    ]
    assert feed == ["read: plans (1 added, 1 updated)"]


async def test_an_answer_with_a_key_twice_fails_the_run_and_saves_no_row(runtime, box):
    watch = get_workflow("run_peers.watch_product")
    release_class = sys.modules[watch.__module__].Release
    product = await add_row(runtime.engine, watch.subject, repo="getdruks/twice")
    asset = {"name": "wheel", "size": 1}

    run, _feed = await answer_rows(
        runtime,
        box,
        "run_peers.read_product",
        product,
        releases=[{"tag": "v1", "assets": [asset, asset]}],
    )

    assert run.state == RunState.FAILED
    assert run.failure == (
        "The step 'read' of the workflow 'run_peers.read_product' saved no row of "
        "'assets': the key 'wheel' is in the answer more than once. Give each row a key of "
        "its own."
    )
    # The step saved the release before its assets, and the failure takes it back.
    assert not await list_rows(runtime.engine, release_class, "tag", _product_id=product.id)


async def test_an_answer_replaces_the_rows_of_a_listed_record_with_no_key(runtime, box):
    watch = get_workflow("run_peers.watch_product")
    sighting_class = sys.modules[watch.__module__].Sighting
    product = await add_row(runtime.engine, watch.subject, repo="getdruks/seen")
    for place in ("Pune", "Oslo"):
        await add_row(runtime.engine, sighting_class, place=place, _product_id=product.id)

    run, feed = await answer_rows(
        runtime, box, "run_peers.read_product", product, sightings=[{"place": "Lima"}]
    )

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, sighting_class, "place", _product_id=product.id) == [
        ("Lima",)
    ]
    assert feed == ["read: sightings (2 removed, 1 added)"]


async def test_a_listed_row_that_lists_rows_saves_them_under_its_own_row(runtime, box):
    watch = get_workflow("run_peers.watch_product")
    module = sys.modules[watch.__module__]
    product = await add_row(runtime.engine, watch.subject, repo="getdruks/released")
    release = await add_row(runtime.engine, module.Release, tag="v1", _product_id=product.id)
    await add_row(runtime.engine, module.Asset, name="wheel", size=1, _release_id=release.id)

    run, _feed = await answer_rows(
        runtime,
        box,
        "run_peers.read_product",
        product,
        releases=[
            {"tag": "v1", "assets": [{"name": "wheel", "size": 2}, {"name": "sdist", "size": 3}]},
            {"tag": "v2", "assets": None},
        ],
    )

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, module.Release, "tag", _product_id=product.id) == [
        ("v1",),
        ("v2",),
    ]
    assert await list_rows(
        runtime.engine, module.Asset, "name", "size", _release_id=release.id
    ) == [("wheel", 2), ("sdist", 3)]


async def start_pricing(runtime, repo, **inputs):
    """Start ``price_peer`` for a new Peer, and give the row and the ended run."""
    price = get_workflow("run_peers.price_peer")
    peer = await add_row(runtime.engine, price.subject, repo=repo)
    run_id = await price.start(inputs, subject=peer)
    return peer, await wait_for_the_end(runtime.engine, run_id)


async def test_a_step_fills_its_value_outputs_with_their_types_and_the_next_step_reads_them(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))

    _peer, run = await start_pricing(
        runtime, "getdruks/price", amount=12, currency="usd", tags=["new", "big"], is_public=True
    )

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # The step ``total`` has no script, so the first box is the box of ``publish``.
    publish, _close = box.script.await_args_list
    given = json.loads(publish.kwargs["stdin"])
    assert given["record"]["stars"] == 12
    # ``code`` has a value and no type, so it is a text.
    assert {name: given["workflow"][name] for name in ("price", "stars", "code", "labels")} == {
        "price": "12 USD",
        "stars": 12,
        "code": "12",
        "labels": ["new", "big"],
    }
    assert "rank" not in given["workflow"]
    assert await get_result(runtime.engine, run.id) == {"price": "12 USD"}


async def test_a_value_of_a_wrong_type_fails_the_run_and_names_the_step_and_the_output(runtime):
    _peer, run = await start_pricing(runtime, "getdruks/rank", amount=1, rating="high")

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'total' of the workflow 'run_peers.price_peer' filled a value that does not "
        "fit its output: rank.int: Input should be a valid integer, unable to parse string as "
        "an integer; rank.float: Input should be a valid number, unable to parse string as a "
        "number. Correct the 'value' of the output, or its type.",
    )


async def test_an_empty_value_of_an_output_that_is_not_optional_fails_the_run(runtime):
    _peer, run = await start_pricing(runtime, "getdruks/no-amount", currency="usd")

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'total' of the workflow 'run_peers.price_peer' filled a value that does not "
        "fit its output: stars: Field required. Correct the 'value' of the output, or its type.",
    )


async def test_a_step_with_an_empty_need_is_skipped_and_the_step_below_runs(runtime, box):
    box.script = AsyncMock(return_value=printing({}))

    peer, run = await start_pricing(runtime, "getdruks/skip", amount=5)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "step.skipped", Event.subject_id == str(peer.id)
            )
        )
        assert lines.all() == ["publish"]
    # The one box is the box of ``close``, and ``publish`` gave the run no answer.
    assert box.script.await_count == 1


async def test_a_need_reads_the_field_of_the_row_when_the_run_has_no_value_for_it(runtime, box):
    rate = get_workflow("run_peers.rate_peer")
    peer = await add_row(runtime.engine, rate.subject, repo="getdruks/rate", stars=3)
    box.script = AsyncMock(return_value=printing({}))

    await wait_for_the_end(runtime.engine, await rate.start(subject=peer))

    assert [call.args[0] for call in box.script.await_args_list] == [["bash", "-c", "true"]] * 2


async def test_a_need_that_names_a_fact_of_the_run_never_skips_its_step(runtime, box):
    rate = get_workflow("run_peers.rate_peer")
    peer = await add_row(runtime.engine, rate.subject, repo="getdruks/stamp")
    box.script = AsyncMock(return_value=printing({}))

    await wait_for_the_end(runtime.engine, await rate.start(subject=peer))

    # ``rate`` needs the empty ``stars``, and ``stamp`` needs ``started_at``.
    assert box.script.await_count == 1


async def track(runtime, box, repo, start=None, **fields):
    """Run ``track_peer`` on a new Peer with ``fields``, and ``start`` as the inputs. Give
    the row as it is after the run, its feed lines of written fields, and the values that
    the step read."""
    tracking = get_workflow("run_peers.track_peer")
    table = tracking.subject.__table__
    peer = await add_row(runtime.engine, tracking.subject, repo=repo, **fields)
    box.script = AsyncMock(return_value=printing({}))
    await wait_for_the_end(runtime.engine, await tracking.start(start, subject=peer))
    async with get_session(runtime.engine) as session:
        row = (await session.execute(select(table).where(table.c.id == peer.id))).mappings().one()
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "fields.written", Event.subject_id == str(peer.id)
            )
        )
        return row, lines.all(), json.loads(box.script.await_args.kwargs["stdin"])["workflow"]


async def test_a_run_reads_an_input_that_the_start_left_out_from_the_field_of_the_row(runtime, box):
    _, _, values = await track(runtime, box, "getdruks/left-out", stars=7)

    assert values["stars"] == 7


async def test_a_run_writes_an_input_of_the_start_to_the_row_and_the_feed_shows_it(runtime, box):
    # The number 0 is an input that the start gave.
    row, feed, values = await track(runtime, box, "getdruks/given", {"stars": 0}, stars=7)

    assert (values["stars"], row["stars"], feed) == (0, 0, ["inputs: stars"])


async def test_a_run_writes_no_input_that_the_row_holds_already(runtime, box):
    row, feed, _ = await track(runtime, box, "getdruks/same", {"stars": 7}, stars=7)

    assert (row["stars"], feed) == (7, [])


async def test_a_default_fills_an_input_named_like_a_field_when_the_field_is_empty_too(
    runtime, box
):
    row, _, values = await track(runtime, box, "getdruks/default")

    assert (values["stars"], row["stars"]) == (5, None)


async def test_a_link_input_reads_the_key_of_the_linked_row_and_writes_the_id_of_a_row(
    runtime, box
):
    model = get_workflow("run_peers.track_peer").subject
    old_rival = await add_row(runtime.engine, model, repo="getdruks/old-rival", stars=3)
    new_rival = await add_row(runtime.engine, model, repo="getdruks/new-rival")

    _, _, read = await track(runtime, box, "getdruks/linked", rival=old_rival.id)
    # ``rate`` needs ``rival.stars``, and it reads them through the link of the row.
    boxes = box.script.await_count
    row, feed, _ = await track(
        runtime, box, "getdruks/relinked", {"rival": "getdruks/new-rival"}, rival=old_rival.id
    )

    # The new rival has no stars, so ``rate`` did not run for it.
    assert (boxes, box.script.await_count, read["rival"], row["rival"], feed) == (
        2,
        1,
        "getdruks/old-rival",
        new_rival.id,
        ["inputs: rival"],
    )


async def test_a_link_input_whose_key_names_no_row_fails_the_run_with_the_reason(runtime, box):
    tracking = get_workflow("run_peers.track_peer")
    peer = await add_row(runtime.engine, tracking.subject, repo="getdruks/no-rival")

    run_id = await tracking.start({"rival": "getdruks/nobody"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The inputs of the workflow 'run_peers.track_peer' wrote no field: 'rival' gives the "
        "key 'getdruks/nobody', and it names no row of 'Peer'. Give the key of one row.",
    )


async def test_a_retry_keeps_the_values_that_the_run_first_read(runtime, box):
    tracking = get_workflow("run_peers.track_peer")
    table = tracking.subject.__table__
    peer = await add_row(runtime.engine, tracking.subject, repo="getdruks/retry", stars=7)
    box.script = AsyncMock(
        side_effect=[subprocess.CompletedProcess([], 1, stdout="", stderr=""), printing({})]
    )

    first_id = await tracking.start(subject=peer)
    await wait_for_the_end(runtime.engine, first_id)
    async with session_scope(runtime.engine) as session:
        await session.execute(update(table).where(table.c.id == peer.id).values(stars=9))
        retry_id = await (await session.get(Run, first_id)).retry()
    await wait_for_the_end(runtime.engine, retry_id)

    # The step reads the row again, and the values of the run are those of the first run.
    read = json.loads(box.script.await_args.kwargs["stdin"])
    assert (read["record"]["stars"], read["workflow"]) == (
        9,
        {"stars": 7, "rival": None} | await get_times(runtime.engine, first_id),
    )


async def test_a_recovered_run_keeps_its_started_at_in_the_time_zone_of_its_account(runtime, box):
    tracking = get_workflow("run_peers.track_peer")
    peer = await add_row(runtime.engine, tracking.subject, repo="getdruks/started")
    box.script = AsyncMock(side_effect=[asyncio.CancelledError(), printing({})])

    run_id = await tracking.start(subject=peer)
    # The process stops in the step. Recovery runs the body again.
    deadline = asyncio.get_event_loop().time() + 15
    while box.script.await_count < 1 and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    times = await get_times(runtime.engine, run_id)
    # A body that read the time again would now read another one.
    async with get_session(runtime.engine) as session:
        run = await session.get(Run, run_id)
        run.created_at -= timedelta(hours=1)
        await session.commit()
    await DBOS.resume_workflow_async(run_id)
    await wait_for_the_end(runtime.engine, run_id)

    assert times["started_at"].endswith("+05:30")
    assert [
        json.loads(call.kwargs["stdin"])["workflow"]["started_at"]
        for call in box.script.await_args_list
    ] == [times["started_at"]] * 2


async def test_since_is_the_started_at_of_the_last_run_on_the_row_that_finished(runtime, box):
    tracking = get_workflow("run_peers.track_peer")
    peer = await add_row(runtime.engine, tracking.subject, repo="getdruks/since")

    async def run_once(script, hours_ago):
        """Run the workflow on the row to its end, as a run that started ``hours_ago``.
        Give the run and the ``since`` that its step read."""
        box.script = AsyncMock(return_value=script)
        run = await wait_for_the_end(runtime.engine, await tracking.start(subject=peer))
        started_at = run.created_at - timedelta(hours=hours_ago)
        async with get_session(runtime.engine) as session:
            await session.execute(update(Run).where(Run.id == run.id).values(created_at=started_at))
            await session.commit()
        since = json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["since"]
        return started_at.astimezone(ZoneInfo(run.account.local_timezone)).isoformat(), since

    first_started_at, first_since = await run_once(printing({}), hours_ago=3)
    _, second_since = await run_once(
        subprocess.CompletedProcess([], 1, stdout="", stderr=""), hours_ago=2
    )
    _, third_since = await run_once(printing({}), hours_ago=1)

    assert (first_since, second_since, third_since) == (None, first_started_at, first_started_at)


async def test_a_need_that_is_false_skips_the_step_and_the_number_0_does_not(runtime, box):
    box.script = AsyncMock(return_value=printing({}))

    await start_pricing(runtime, "getdruks/false", amount=5, is_public=False)
    skipped = box.script.await_count
    await start_pricing(runtime, "getdruks/zero", amount=0, is_public=True)

    assert (skipped, box.script.await_count - skipped) == (1, 2)


async def test_a_run_that_a_chat_starts_reports_the_outputs_of_the_workflow_there(runtime, box):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/chat")
    async with get_session(runtime.engine) as session:
        account = await Account.get_or_create(session, "chat@example.com")
        conversation = await Conversation.create(session, account_id=account.id, body="Score it")
        await session.commit()
    box.script = AsyncMock(side_effect=[printing({"note": "busy"}), printing({"stars": 12})])

    # A tool call from a chat binds its account and its conversation.
    account_token = current_account_id.set(account.id)
    conversation_token = current_conversation_id.set(conversation.id)
    try:
        run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    finally:
        current_account_id.reset(account_token)
        current_conversation_id.reset(conversation_token)
    await get_result(runtime.engine, run_id)

    async with get_session(runtime.engine) as session:
        report = await session.scalar(
            select(Message.body)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.id.desc())
            .limit(1)
        )
    assert '{"note":"busy"}' in report


async def test_an_instruction_of_an_app_file_runs_and_its_answer_is_a_step_result(runtime, box):
    answer = {"questions": ["Which plan?"], "copy": "# Druks"}
    box.run_agent = AsyncMock(return_value=make_agent_result(answer, agent="run_peers.scout"))

    run_id = await runtime.scout.start(subject=runtime.peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # The prompt reads a value that this step does not have, and the value is empty.
    assert box.run_agent.await_args.kwargs["prompt"] == "Look at getdruks/druks."
    async with get_session(runtime.engine) as session:
        (call,) = await AgentCall.list_for_run(session, run_id)
    assert call.agent == "run_peers.scout"
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    assert [step["output"] for step in steps if step["function_name"].endswith(".scout")] == [
        answer
    ]


def answering(*answers: dict | BaseException, agent: str = "run_peers.review") -> AsyncMock:
    """An agent of ``agent`` that gives ``answers`` in turn, and raises an answer that is
    an error. It keeps a session file for each call, as a harness does."""

    async def run_agent(harness, manifest, *, artifact_dir, call_id, **_kwargs):
        (artifact_dir / call_id).mkdir(parents=True)
        (artifact_dir / call_id / harness.session_filename).write_text("")
        answer = next(remaining)
        if type(answer) is dict:
            return make_agent_result(answer, agent=agent)
        raise answer

    remaining = iter(answers)
    return AsyncMock(side_effect=run_agent)


async def review(runtime, box, repo, *answers):
    """Run ``review_peer`` for a new Peer with an agent that gives ``answers`` in turn.
    The last step prints what it read. Give the row and the id of the ended run."""
    workflow = get_workflow("run_peers.review_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo=repo)
    box.run_agent = answering(*answers)
    box.script = AsyncMock(return_value=printing({}))
    run_id = await workflow.start({"title": "Druks"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    return peer, run_id


FIRST_ANSWER = {"questions": ["Which plan?", "Which tier?"], "stars": 7, "report": "# Druks"}
SECOND_ANSWER = {"questions": [], "stars": 9, "report": None}


async def test_an_instruction_step_fills_its_prompt_and_a_later_step_reads_its_answer(runtime, box):
    _, run_id = await review(runtime, box, "getdruks/prompt", FIRST_ANSWER, SECOND_ANSWER)

    first, second = [call.kwargs["prompt"] for call in box.run_agent.await_args_list]
    assert first == "Review getdruks/prompt for Druks."
    assert second == "Review getdruks/prompt for Druks. Asked: Which plan?, Which tier?"
    # An output that the agent answers with a null keeps the answer of the step above.
    read = json.loads(box.script.await_args.kwargs["stdin"])
    assert read["workflow"] == {
        "title": "Druks",
        "questions": [],
        "stars": 9,
        "report": "# Druks",
        "asked": 0,
    } | await get_times(runtime.engine, run_id)


async def locate(runtime, box, repo, *answers):
    """Run ``locate_peer`` for a new Peer with an agent that gives ``answers`` in turn,
    and give the ended run."""
    workflow = get_workflow("run_peers.locate_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo=repo)
    box.run_agent = answering(*answers, agent="run_peers.locate")
    return await wait_for_the_end(runtime.engine, await workflow.start(subject=peer))


async def test_an_answer_that_is_no_repository_goes_back_to_the_agent_with_the_reason(runtime, box):
    run = await locate(
        runtime,
        box,
        "getdruks/located",
        {"home": "https://github.com/acme/site"},
        {"home": "acme/site"},
    )

    second = box.run_agent.await_args_list[1].kwargs["prompt"]
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert "'https://github.com/acme/site' is no repository. Give it as 'owner/name'" in second


async def test_a_second_answer_that_does_not_fit_fails_the_run_in_words_that_a_person_reads(
    runtime, box
):
    run = await locate(runtime, box, "getdruks/lost", {"home": "acme"}, {"home": "acme"})

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The agent of the step 'locate' of the workflow 'run_peers.locate_peer' gave an answer "
        "that does not fit its outputs: home: 'acme' is no repository. Give it as "
        "'owner/name', such as 'acme/site' (the agent gave \"acme\"). The answer must fit "
        "these outputs. When a run fails with this reason, start the workflow again, or make "
        "the prompt of the instruction 'run_peers.locate' ask for these outputs.",
    )


async def test_two_steps_on_one_instruction_are_two_checkpoints_in_one_session_and_two_boxes(
    runtime, box
):
    _, run_id = await review(runtime, box, "getdruks/twice", FIRST_ANSWER, SECOND_ANSWER)

    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    names = [step["function_name"] for step in steps]
    assert [name for name in names if ".step." in name] == [
        "run_peers.review_peer.step.first.read",
        "run_peers.review_peer.step.first",
        "run_peers.review_peer.step.first.write",
        "run_peers.review_peer.step.second.read",
        "run_peers.review_peer.step.second",
        "run_peers.review_peer.step.second.write",
        "run_peers.review_peer.step.close",
        "run_peers.review_peer.step.close.write",
    ]
    first, second = box.run_agent.await_args_list
    assert first.args[0].continued_session is None
    assert second.args[0].continued_session == (
        first.kwargs["artifact_dir"] / first.kwargs["call_id"] / first.args[0].session_filename
    )
    # Druks releases the box of a call before the next step starts its own.
    assert box.log == [
        ("start", "host-1"),
        ("agent", "host-1"),
        ("release", "host-1"),
        ("start", "host-2"),
        ("agent", "host-2"),
        ("release", "host-2"),
        ("start", "host-3"),
        ("release", "host-3"),
    ]


async def test_an_answer_of_an_agent_named_like_a_field_goes_to_the_row(runtime, box):
    peer, run_id = await review(runtime, box, "getdruks/field", FIRST_ANSWER, SECOND_ANSWER)

    async with get_session(runtime.engine) as session:
        stars = await session.scalar(
            select(type(peer).__table__.c.stars).where(type(peer).__table__.c.id == peer.id)
        )
        feed = (
            await session.scalars(
                select(Event.payload["summary"].astext)
                .where(Event.type == "fields.written", Event.payload["run"].astext == run_id)
                .order_by(Event.id)
            )
        ).all()
    assert stars == 9
    assert feed == ["first: stars", "second: stars"]


async def test_the_markdown_output_of_an_instruction_is_an_artifact_under_its_label(runtime, box):
    _, run_id = await review(runtime, box, "getdruks/document", FIRST_ANSWER, SECOND_ANSWER)

    async with get_session(runtime.engine) as session:
        artifacts = (
            await session.execute(
                select(Artifact.kind, Artifact.title)
                .join(AgentCall, AgentCall.id == Artifact.agent_call_id)
                .where(AgentCall.run_id == run_id)
            )
        ).all()
    # The second call answered no document.
    assert artifacts == [("markdown", "Peer report")]


async def test_druks_fills_a_value_output_of_an_instruction_from_the_answer_of_the_agent(
    runtime, box
):
    _, run_id = await review(runtime, box, "getdruks/value", FIRST_ANSWER, SECOND_ANSWER)

    assert "asked" not in box.run_agent.await_args.kwargs["schema"]["properties"]
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    written = {step["function_name"]: step["output"] for step in steps}
    assert written["run_peers.review_peer.step.first.write"]["answer"]["asked"] == 2


async def test_an_instruction_step_with_an_empty_need_calls_no_agent(runtime, box):
    _, run_id = await review(runtime, box, "getdruks/no-agent", {**FIRST_ANSWER, "questions": []})

    assert box.run_agent.await_count == 1
    async with get_session(runtime.engine) as session:
        skipped = await session.scalar(
            select(Event.payload["summary"].astext).where(
                Event.type == "step.skipped", Event.payload["run"].astext == run_id
            )
        )
    assert skipped == "second"


async def test_a_recovered_run_does_not_call_the_agent_of_a_finished_step_again(runtime, box):
    workflow = get_workflow("run_peers.review_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/again")
    box.run_agent = answering(FIRST_ANSWER, SECOND_ANSWER)
    box.script = AsyncMock(side_effect=[asyncio.CancelledError(), printing({})])

    run_id = await workflow.start({"title": "Druks"}, subject=peer)
    # The process stops in the last step. Recovery runs the body again.
    deadline = asyncio.get_event_loop().time() + 15
    while not box.script.await_count and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    await DBOS.resume_workflow_async(run_id)
    await get_result(runtime.engine, run_id)

    assert box.script.await_count == 2
    assert box.run_agent.await_count == 2


async def test_a_run_that_stops_before_the_write_of_a_step_keeps_the_answer_of_its_agent(
    runtime, box, monkeypatch
):
    workflow = get_workflow("run_peers.review_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/before-write")
    box.run_agent = answering(FIRST_ANSWER, SECOND_ANSWER)
    box.script = AsyncMock(return_value=printing({}))
    get_link_columns = actions.get_link_columns
    # The process stops in the write of the first step, after its agent answered.
    stopped = AsyncMock(side_effect=[asyncio.CancelledError()])
    monkeypatch.setattr(actions, "get_link_columns", stopped)

    run_id = await workflow.start({"title": "Druks"}, subject=peer)
    deadline = asyncio.get_event_loop().time() + 15
    while not stopped.await_count and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    monkeypatch.setattr(actions, "get_link_columns", get_link_columns)
    await DBOS.resume_workflow_async(run_id)
    await get_result(runtime.engine, run_id)

    assert stopped.await_count == 1
    # Recovery writes the answer that the run kept, and calls only the agent of the
    # second step.
    assert [call.kwargs["prompt"] for call in box.run_agent.await_args_list] == [
        "Review getdruks/before-write for Druks.",
        "Review getdruks/before-write for Druks. Asked: Which plan?, Which tier?",
    ]
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    written = {step["function_name"]: step["output"] for step in steps}
    assert written["run_peers.review_peer.step.first.write"]["answer"]["stars"] == 7


async def test_a_run_that_stops_in_the_write_of_a_script_step_runs_its_script_once(
    runtime, box, monkeypatch
):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/script-write")
    box.script = AsyncMock(side_effect=[printing({"note": "busy"}), printing({"stars": 12})])
    get_link_columns = actions.get_link_columns
    # The process stops in the write of the step that writes 'stars', after its script
    # printed.
    stopped = AsyncMock(side_effect=[asyncio.CancelledError()])
    monkeypatch.setattr(actions, "get_link_columns", stopped)

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    deadline = asyncio.get_event_loop().time() + 15
    while not stopped.await_count and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    monkeypatch.setattr(actions, "get_link_columns", get_link_columns)
    await DBOS.resume_workflow_async(run_id)
    await get_result(runtime.engine, run_id)

    assert (stopped.await_count, box.script.await_count) == (1, 2)


async def test_a_call_whose_box_is_gone_after_a_stop_starts_again_in_a_new_box(
    runtime, box, monkeypatch
):
    workflow = get_workflow("run_peers.review_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/dead-box")
    box.run_agent = answering(asyncio.CancelledError(), FIRST_ANSWER, SECOND_ANSWER)
    box.script = AsyncMock(return_value=printing({}))
    # A process that dies does not close its call. The call stays running.
    monkeypatch.setattr(AgentCall, "fail", AsyncMock())

    run_id = await workflow.start({"title": "Druks"}, subject=peer)
    deadline = asyncio.get_event_loop().time() + 15
    while not box.run_agent.await_count and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    await DBOS.resume_workflow_async(run_id)
    await get_result(runtime.engine, run_id)

    async with get_session(runtime.engine) as session:
        calls = await AgentCall.list_for_run(session, run_id)
    assert sorted(call.status for call in calls) == [
        AgentCallStatus.ABANDONED,
        AgentCallStatus.SUCCEEDED,
        AgentCallStatus.SUCCEEDED,
    ]
    assert [host for event, host in box.log if event == "agent"] == ["host-1", "host-2", "host-3"]
    # The call that starts again does not go on in the session of the call that died.
    assert box.run_agent.await_args_list[1].args[0].continued_session is None


async def test_an_instruction_step_of_a_workflow_file_calls_the_instruction_of_its_file(
    runtime, box
):
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"peer": "getdruks/druks"}, agent="name-a-peer.suggest")
    )

    run_id = await get_workflow("name-a-peer").start({"topic": "agents"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    assert {step["function_name"]: step["output"] for step in steps}[
        "name-a-peer.step.pick.write"
    ] == {
        "answer": {"peer": "getdruks/druks"},
        "written": [],
        "starts": [],
    }
    assert box.run_agent.await_args.kwargs["prompt"] == "Name a peer for agents."


async def test_an_instruction_of_a_file_gets_only_the_skills_that_it_lists(runtime, box):
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"verdict": "fine"}, agent="run_peers.audit")
    )

    run_id = await get_workflow("run_peers.audit_peer").start({}, subject=runtime.peer)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    _, manifest = box.run_agent.await_args.args
    assert manifest.skills == ("alpha",)


async def test_an_instruction_of_a_file_that_lists_no_skill_gets_none(runtime, box):
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"peer": "getdruks/druks"}, agent="name-a-peer.suggest")
    )

    run_id = await get_workflow("name-a-peer").start({"topic": "agents"}, subject=None)

    await wait_for_the_end(runtime.engine, run_id)
    _, manifest = box.run_agent.await_args.args
    assert manifest.skills == ()


async def test_a_listed_skill_that_is_disabled_or_not_added_fails_the_step_before_a_box(
    runtime, box
):
    run_id = await get_workflow("run_peers.audit_peer_unready").start({}, subject=runtime.peer)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert run.state == RunState.FAILED
    assert "not added or are disabled: gamma, delta." in run.failure
    assert "Settings → Skills" in run.failure
    assert box.log == []


async def test_a_uses_step_runs_the_script_of_its_step_file_on_its_inputs(
    runtime, box, resend_card
):
    check = get_workflow("run_peers.check_peer")
    peer = await add_row(runtime.engine, check.subject, repo="getdruks/uses", stars=1)
    box.script = AsyncMock(return_value=printing({"stars": 3}))

    run_id = await check.start(subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert box.script.await_args.args[0] == ["python3", "-c", "print('{\"stars\": 3}')\n"]
    # The Step file reads its inputs, never the record or a value that is no input.
    assert json.loads(box.script.await_args.kwargs["stdin"]) == {
        "record": None,
        "workflow": {"repo": "getdruks/uses", "depth": 2} | await get_times(runtime.engine, run_id),
    }
    [secrets] = box.secrets
    assert secrets["resend_api_key"].auth_variable == "RESEND_API_KEY"
    table = check.subject.__table__
    async with get_session(runtime.engine) as session:
        assert await session.scalar(select(table.c.stars).where(table.c.id == peer.id)) == 3


async def test_a_uses_step_calls_the_prompt_of_its_step_file_and_a_later_step_reads_its_answer(
    runtime, box, resend_card
):
    sum_up = get_workflow("run_peers.sum_up_peer")
    peer = await add_row(runtime.engine, sum_up.subject, repo="getdruks/prompt-file")
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"summary": "A peer."}, agent="sum-up-a-peer")
    )
    box.script = AsyncMock(return_value=printing({}))

    run = await wait_for_the_end(runtime.engine, await sum_up.start(subject=peer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert box.run_agent.await_args.kwargs["prompt"] == "Sum up getdruks/prompt-file."
    _, manifest = box.run_agent.await_args.args
    assert manifest.skills == ("alpha",)
    assert box.secrets[0]["resend_api_key"].auth_variable == "RESEND_API_KEY"
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["summary"] == "A peer."


async def test_two_workflows_on_one_step_file_keep_a_checkpoint_each_by_the_name_of_their_step(
    runtime, box, resend_card
):
    check = get_workflow("run_peers.check_peer")
    peer = await add_row(runtime.engine, check.subject, repo="getdruks/two")
    box.script = AsyncMock(return_value=printing({"stars": 3}))

    run_ids = [
        await check.start(subject=peer),
        await get_workflow("check-any-peer").start({"repo": "getdruks/any"}, subject=None),
    ]

    checkpoints = []
    for run_id in run_ids:
        run = await wait_for_the_end(runtime.engine, run_id)
        assert (run.state, run.failure) == (RunState.FINISHED, None)
        steps = await get_dbos_client().list_workflow_steps_async(run_id)
        checkpoints += [
            step["function_name"] for step in steps if ".step." in step["function_name"]
        ]
    assert checkpoints == [
        "run_peers.check_peer.step.check",
        "run_peers.check_peer.step.check.write",
        "check-any-peer.step.look",
        "check-any-peer.step.look.write",
    ]


async def test_a_uses_step_with_an_empty_required_input_fails_and_names_the_input(runtime, box):
    run_id = await get_workflow("check-any-peer").start({}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.failure == (
        "The step 'look' of the workflow 'check-any-peer' did not get the inputs of the "
        "Step file 'check-a-peer': repo: Field required. Give each of these inputs a "
        "value that fits, in a field of the record or in an earlier step."
    )
    assert box.log == []


@pytest.fixture
async def resend_card(runtime):
    """The card of the Service file resend with a pasted key, for one test."""
    async with session_scope(runtime.engine):
        await connect_service("resend", identity={}, secrets={"api_key": "re-key"})
    yield
    async with session_scope(runtime.engine) as session:
        await service_registry.get("resend").disconnect(session)


async def test_a_run_step_gets_the_secrets_that_it_lists_and_never_the_key(
    runtime, box, resend_card
):
    shortlist = get_workflow("vendor_review.shortlist")
    buyer = await add_row(runtime.engine, shortlist.subject, name="globex")
    box.script = AsyncMock(return_value=printing({"plans": []}))

    run = await wait_for_the_end(runtime.engine, await shortlist.start(subject=buyer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [secrets] = box.secrets
    entry = secrets["resend_api_key"]
    assert (entry.auth_variable, entry.host) == ("RESEND_API_KEY", "api.resend.com")
    assert "re-key" not in repr(secrets)


async def test_an_instruction_step_gives_its_secrets_to_the_box_of_the_agent(
    runtime, box, resend_card
):
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"verdict": "fine"}, agent="run_peers.audit")
    )
    audit = get_workflow("run_peers.audit_peer_with_resend")

    run = await wait_for_the_end(runtime.engine, await audit.start({}, subject=runtime.peer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [secrets] = box.secrets
    assert secrets["resend_api_key"].auth_variable == "RESEND_API_KEY"


async def test_a_step_whose_card_is_not_filled_fails_before_a_box_and_names_the_service(
    runtime, box
):
    shortlist = get_workflow("vendor_review.shortlist")
    buyer = await add_row(runtime.engine, shortlist.subject, name="initech")

    run = await wait_for_the_end(runtime.engine, await shortlist.start(subject=buyer))

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "resend is not connected. Connect it in Settings → Connections → Services.",
    )
    assert box.log == []


async def test_a_step_of_a_service_that_configuration_turns_off_fails_before_a_box(runtime, box):
    shortlist = get_workflow("vendor_review.shortlist")
    buyer = await add_row(runtime.engine, shortlist.subject, name="umbrella")
    settings = get_settings()
    configure_settings(settings.model_copy(update={"services": {"resend": {"enabled": False}}}))
    try:
        run = await wait_for_the_end(runtime.engine, await shortlist.start(subject=buyer))
    finally:
        configure_settings(settings)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "Configuration disables resend. Remove [services.resend].",
    )
    assert box.log == []


async def test_doctor_names_an_instruction_that_lists_a_skill_that_is_not_added(runtime):
    result = await doctor.check_skills(get_settings())

    # A disabled skill is added, so only the missing one shows.
    assert (result.ok, result.pending) == (False, True)
    assert "run_peers.audit_unready (delta)" in result.detail


async def test_a_remove_cancels_the_live_runs_of_the_row_and_of_its_listed_rows_then_deletes(
    runtime, monkeypatch
):
    async def wait(self, **inputs):
        await asyncio.Event().wait()

    watch = get_workflow("run_peers.watch_product")
    monkeypatch.setattr(watch, "run_multistep", wait)
    monkeypatch.setattr(runtime.workflow, "run_multistep", wait)
    products = watch.subject.__table__
    peers = runtime.workflow.subject.__table__
    async with get_session(runtime.engine) as session:
        product_id = await session.scalar(
            insert(products).values(repo="getdruks/druks").returning(products.c.id)
        )
        peer_id = await session.scalar(
            insert(peers)
            .values(repo="getdruks/drukbox", _product_id=product_id)
            .returning(peers.c.id)
        )
        await session.commit()
        product = await session.get(watch.subject, product_id)
        peer = await session.get(runtime.workflow.subject, peer_id)
    run_ids = [
        await watch.start(subject=product),
        await runtime.workflow.start({"title": "Druks"}, subject=peer),
    ]
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        removed = await client.delete(f"/api/run_peers/actions/records/product/{product_id}")

    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]
    assert removed.status_code == 200
    assert [(run.state, run.failure) for run in runs] == [
        (RunState.CANCELLED, "The Product was removed.")
    ] * 2
    async with get_session(runtime.engine) as session:
        assert not await session.scalar(select(peers.c.id).where(peers.c.id == peer_id))


async def test_a_start_with_no_body_runs_as_the_caller_with_the_defaults_and_a_second_one_waits(
    runtime, monkeypatch
):
    started = []

    async def wait(self, **inputs):
        started.append(self.input.model_dump())
        await asyncio.Event().wait()

    research = get_workflow("run_peers.research_peer")
    monkeypatch.setattr(research, "run_multistep", wait)
    peers = research.subject.__table__
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "caller@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="start")
        peer_id = await session.scalar(
            insert(peers).values(repo="getdruks/start", stars=5).returning(peers.c.id)
        )
        await session.commit()
    api = FastAPI()
    loader.load(api)
    path = f"/api/run_peers/actions/records/peer/{peer_id}/workflows/research_peer/start"

    async with asgi_client(api) as client:
        first = await client.post(path, headers={"Authorization": f"Bearer {token}"})
        deadline = asyncio.get_event_loop().time() + 15
        while not started and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.1)
        second = await client.post(path, headers={"Authorization": f"Bearer {token}"})

    async with get_session(runtime.engine) as session:
        run = await session.get(Run, first.json())
        waiting = await session.get(Run, second.json())
        await research.cancel(await session.get(research.subject, peer_id))
    assert (first.status_code, second.status_code) == (202, 202)
    assert waiting.state == RunState.SCHEDULED
    assert run.account_id == caller.id
    # ``stars`` and ``repo`` are named like fields: the start requires neither, and the
    # field holds the value, not the default.
    assert started == [{"count": 3, "stars": None, "repo": None}]


async def test_an_add_starts_a_run_on_the_new_row_as_the_caller_with_the_inputs_and_the_defaults(
    runtime, monkeypatch
):
    started = []

    async def wait(self, **inputs):
        started.append(self.input.model_dump())
        await asyncio.Event().wait()

    research = get_workflow("vendor_review.research_vendor")
    monkeypatch.setattr(research, "run_multistep", wait)
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "adder@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="add")
        await session.commit()
    api = FastAPI()
    loader.load(api)

    async with asgi_client(api) as client:
        added = await client.post(
            "/api/vendor_review/actions/records/vendor/add",
            json={
                "repo": "getdruks/druks",
                "subject": "tools",
                "brief": {"goal": "pick", "deadline": None},
            },
            headers={"Authorization": f"Bearer {token}"},
        )

    deadline = asyncio.get_event_loop().time() + 15
    while not started and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    async with get_session(runtime.engine) as session:
        runs = (await session.scalars(select(Run).where(Run.kind == research.kind))).all()
        await research.cancel(await session.get(research.subject, added.json()["id"]))
    assert added.json()["started"] == [{"workflow": "research_vendor", "run": runs[0].id}]
    assert [(run.account_id, run.subject_key) for run in runs] == [(caller.id, "getdruks/druks")]
    assert started == [
        {
            "subject": "tools",
            "from": None,
            "count": 3,
            "brief": {"goal": "pick", "deadline": None},
        }
    ]


async def add_lead(runtime, **lead):
    """Add a Lead with the add action, wait for the end of each run that the add
    started, and give the answer of the add."""
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)
    async with asgi_client(api) as client:
        added = await client.post("/api/run_peers/actions/records/lead/add", json=lead)
    for each in added.json().get("started", []):
        await wait_for_the_end(runtime.engine, each["run"])
    return added


async def test_an_add_starts_each_workflow_and_a_run_reads_only_the_inputs_of_its_workflow(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))
    route = get_workflow("run_peers.route_lead")
    await add_row(runtime.engine, sys.modules[route.__module__].Desk, code="north", label="North")

    added = await add_lead(runtime, email="first@example.com", note="hello", desk="north")

    values = {}
    for call in box.script.await_args_list:
        read = json.loads(call.kwargs["stdin"])["workflow"]
        values[call.args[0][2].strip()] = {
            name: value for name, value in read.items() if name not in ("started_at", "since")
        }
    assert [each["workflow"] for each in added.json()["started"]] == ["greet_lead", "route_lead"]
    # ``note`` is no field of Lead, and the run step reads it as ``workflow.note``.
    assert values == {
        "cat": {"note": "hello", "tone": "warm"},
        "tee": {"desk": "north", "backup": None, "weight": 2},
    }


async def test_an_add_starts_no_run_of_a_workflow_with_an_empty_need_and_starts_the_others(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))
    route = get_workflow("run_peers.route_lead")
    await add_row(runtime.engine, sys.modules[route.__module__].Desk, code="bare")

    added = await add_lead(runtime, email="second@example.com", note="hello", desk="bare")

    async with get_session(runtime.engine) as session:
        runs = (await session.scalars(select(Run))).all()
    assert added.status_code == 201
    assert added.json() == {
        "id": added.json()["id"],
        "key": "second@example.com",
        "started": [{"workflow": "greet_lead", "run": added.json()["started"][0]["run"]}],
        "not_started": [
            {"workflow": "route_lead", "row": added.json()["id"], "needs": ["desk.label"]}
        ],
    }
    assert [run.id for run in runs if run.subject_key == "second@example.com"] == [
        added.json()["started"][0]["run"]
    ]


async def test_an_add_that_is_refused_leaves_no_row_and_no_run(runtime, box):
    box.script = AsyncMock(return_value=printing({}))
    route = get_workflow("run_peers.route_lead")

    added = await add_lead(runtime, email="third@example.com", note="hello")
    taken = await add_lead(runtime, email="third@example.com", note="again")
    # ``greet_lead`` starts before the link of ``route_lead`` refuses the add.
    unknown = await add_lead(runtime, email="fourth@example.com", note="hello", backup="zz")

    leads = route.subject.__table__
    async with get_session(runtime.engine) as session:
        emails = await session.scalars(
            select(leads.c.email).where(
                leads.c.email.in_(["third@example.com", "fourth@example.com"])
            )
        )
        runs = (await session.scalars(select(Run))).all()
    assert (taken.status_code, unknown.status_code) == (409, 422)
    assert emails.all() == ["third@example.com"]
    assert [
        run.id for run in runs if run.subject_key in ("third@example.com", "fourth@example.com")
    ] == [added.json()["started"][0]["run"]]


async def test_a_start_of_a_workflow_file_runs_once_as_the_caller_with_no_record(runtime):
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "files@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="file")
        await session.commit()
    api = FastAPI()
    loader.load(api)
    path = "/api/workflows/count-open-peers/start"
    headers = {"Authorization": f"Bearer {token}"}

    async with asgi_client(api) as client:
        started = await client.post(path, headers=headers)
        refused = await client.post(path, json={"floor": ""}, headers=headers)

    await wait_for_the_end(runtime.engine, started.json())
    async with get_session(runtime.engine) as session:
        runs = (
            await session.scalars(
                select(Run).where(Run.kind == "count-open-peers", Run.account_id == caller.id)
            )
        ).all()
    assert started.status_code == 202
    assert refused.status_code == 422
    assert [(run.id, run.account_id, run.subject_key) for run in runs] == [
        (started.json(), caller.id, None)
    ]


async def test_a_run_of_a_start_reads_a_repository_as_github_names_it(runtime, box, monkeypatch):
    async def get_public_repository(repo):
        return {"full_name": repo.lower()}

    monkeypatch.setattr("druks.core.apis.github.get_public_repository", get_public_repository)
    box.script = AsyncMock(return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""))
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        started = await client.post("/api/workflows/read-a-repo/start", json={"repo": "ACME/Site"})

    await wait_for_the_end(runtime.engine, started.json())
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["repo"] == "acme/site"


def get_pins(box) -> list[tuple[str, str]]:
    """Each box that cloned, with the commit that it moved the default branch to."""
    return [
        (host_id, command[-1])
        for host_id, command in box.checkouts
        if command[:4] == ["git", "-C", get_repo_root("root"), "reset"]
    ]


def answer_head(repo: str, status_code: int):
    """GitHub's answer to the read of the head commit of ``repo`` with ``status_code``, as
    githubkit raises it."""
    request = httpx.Request("GET", f"https://api.github.com/repos/{repo}/commits/HEAD")
    return RequestFailed(Response(httpx.Response(status_code, request=request), Any))


async def test_a_run_pins_the_head_of_its_repository_once_and_each_box_clones_it_there(
    runtime, box, monkeypatch
):
    reads = []

    async def get_public_head_commit(repo):
        reads.append(repo)
        # A push after the pin moves the head.
        return PINNED if len(reads) == 1 else "f" * 40

    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", get_public_head_commit)
    box.script = AsyncMock(return_value=printing({}))
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"summary": "small"}, agent="sum_sites.write")
    )
    summing = get_workflow("sum_sites.sum_up")
    site = await add_row(runtime.engine, summing.subject, repo="acme/site")

    run_id = await summing.start({"questions": ["Which part?"]}, subject=site)
    await wait_for_the_ask(runtime.engine, run_id)
    await replay(run_id)
    await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {"0": "All"})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert reads == ["acme/site"]
    assert get_pins(box) == [("host-1", PINNED), ("host-2", PINNED)]
    clones = [command[-1] for _, command in box.checkouts if command[0] == "sh"]
    assert len(clones) == 2
    assert all("git clone https://github.com/acme/site " in clone for clone in clones)
    assert box.script.await_args.kwargs["cwd"] == get_repo_root("root")
    assert box.run_agent.await_args.kwargs["prompt"] == (
        f"Read the code in {get_repo_root('root')}."
    )
    # The App does not cover the repository, so no box holds a GitHub token.
    assert not any("github" in secrets for secrets in box.secrets)


@pytest.fixture
async def github_app(runtime, monkeypatch):
    """A GitHub App connected for one test, which covers each repository."""

    async def get_installation(self, owner_or_repo):
        return SimpleNamespace(id=7, app_slug="acme-druks", permissions=SimpleNamespace())

    async def create_installation_token(self, installation_id, repositories=()):
        return "ghs_run", datetime.now(UTC) + timedelta(hours=1)

    async def get_head_commit(self, repo):
        return PINNED

    async def get_public_head_commit(repo):
        raise AssertionError("the App covers the repository")

    monkeypatch.setattr(GitHubAppClient, "get_installation", get_installation)
    monkeypatch.setattr(GitHubAppClient, "create_installation_token", create_installation_token)
    monkeypatch.setattr(GitHubClient, "get_head_commit", get_head_commit)
    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", get_public_head_commit)
    async with session_scope(runtime.engine):
        await connect_service(
            "github", identity={"app_id": "1", "slug": "acme-druks"}, secrets={"private_key": "pem"}
        )
    yield
    async with session_scope(runtime.engine) as session:
        await service_registry.get("github").disconnect(session)


async def test_each_box_of_a_run_on_a_covered_repository_gets_a_token_for_it(
    runtime, box, github_app
):
    box.script = AsyncMock(return_value=printing({}))

    run_id = await get_workflow("read-a-repo").start({"repo": "acme/site"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert get_pins(box) == [("host-1", PINNED), ("host-2", PINNED)]
    assert [secrets["github"].host for secrets in box.secrets] == ["github.com"] * 2
    async with get_session(runtime.engine) as session:
        resources = await session.scalars(
            select(SecretRef.resources)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id, SecretRef.name == "github")
        )
        assert resources.all() == [["acme/site"]] * 2


async def test_a_run_on_a_repository_that_github_does_not_find_fails_at_once(
    runtime, box, monkeypatch
):
    head = AsyncMock(side_effect=answer_head("acme/gone", 404))
    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", head)

    run_id = await get_workflow("read-a-repo").start({"repo": "acme/gone"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        str(RepositoryNotFoundError("acme/gone", app="")),
    )
    assert head.await_count == 1
    assert box.log == []


async def test_a_run_on_an_empty_repository_fails_in_plain_words(runtime, box, monkeypatch):
    monkeypatch.setattr(
        "druks.core.apis.github.get_public_head_commit",
        AsyncMock(side_effect=answer_head("acme/new", 409)),
    )

    run_id = await get_workflow("read-a-repo").start({"repo": "acme/new"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The repository 'acme/new' is empty. Push a first commit to it, then start the "
        "workflow again.",
    )


async def test_a_failure_of_github_that_passes_gets_another_read(runtime, box, monkeypatch):
    head = AsyncMock(side_effect=[answer_head("acme/site", 502), PINNED])
    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", head)
    box.script = AsyncMock(return_value=printing({}))

    run_id = await get_workflow("read-a-repo").start({"repo": "acme/site"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure, head.await_count) == (RunState.FINISHED, None, 2)
    assert get_pins(box) == [("host-1", PINNED), ("host-2", PINNED)]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (answer_head("acme/site", 502), "GitHub answered with the status 502"),
        (RequestTimeout(httpx.ConnectTimeout("no answer")), "GitHub did not answer"),
    ],
)
async def test_a_failure_of_github_that_stays_fails_the_run_and_names_github(
    runtime, box, monkeypatch, answer, said
):
    head = AsyncMock(side_effect=answer)
    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", head)

    run_id = await get_workflow("read-a-repo").start({"repo": "acme/site"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id, timeout=60)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"Druks could not read the head commit of the repository 'acme/site': {said}. "
        "Start the workflow again later.",
    )
    assert (head.await_count, box.log) == (5, [])


async def test_a_run_with_no_repository_value_reads_nothing_and_clones_nothing(
    runtime, box, monkeypatch
):
    head = AsyncMock(return_value=PINNED)
    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", head)
    box.script = AsyncMock(return_value=printing({}))

    first = await get_workflow("read-a-repo").start({}, subject=None)
    listed = await get_workflow("scan-many-repos").start({"repos": ["acme/site"]}, subject=None)

    for run_id in (first, listed):
        run = await wait_for_the_end(runtime.engine, run_id)
        assert (run.state, run.failure) == (RunState.FINISHED, None)
    head.assert_not_awaited()
    assert box.checkouts == []
    assert {call.kwargs["cwd"] for call in box.script.await_args_list} == {get_work_root("root")}


async def test_a_start_with_an_empty_need_is_refused_and_starts_no_run(runtime):
    research = get_workflow("run_peers.research_peer")
    peers = research.subject.__table__
    async with get_session(runtime.engine) as session:
        peer_id = await session.scalar(
            insert(peers).values(repo="getdruks/empty").returning(peers.c.id)
        )
        await session.commit()
        runs = select(Run.id).where(Run.kind == research.kind)
        before = (await session.scalars(runs)).all()
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        refused = await client.post(
            f"/api/run_peers/actions/records/peer/{peer_id}/workflows/research_peer/start",
            json={"count": 2},
        )

    async with get_session(runtime.engine) as session:
        after = (await session.scalars(runs)).all()
    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "The workflow 'research_peer' cannot start, because these needs are empty: "
        "'stars'. Give each a value in the call or in the row, then start the workflow "
        "again."
    )
    assert after == before


async def wait_for_the_ask(engine, run_id, after=None):
    """The ask that the run waits on, once it parks after the time ``after``."""
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(engine) as session:
            run = await session.get(Run, run_id)
            if run and run.state == RunState.PARKED and run.input_requested_at != after:
                return run, await run.get_ask()
        await asyncio.sleep(0.1)
    raise AssertionError(f"The run {run_id} did not park.")


async def answer_the_ask(engine, run_id, control, answers):
    """Answer the ask of the parked run as its account, as the resume route does."""
    async with get_session(engine) as session:
        run = await session.get(Run, run_id)
        reply = await validate_in_app_answer(
            session, run, account_id=run.account_id, control=control, answers=answers, note=""
        )
        await run.resume(**reply)


async def ask_peer(runtime, box, repo, **inputs):
    """Start ``ask_peer`` for a new Peer. Its last step prints what it read."""
    workflow = get_workflow("run_peers.ask_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo=repo)
    box.script = AsyncMock(return_value=printing({}))
    return peer, await workflow.start(inputs, subject=peer)


async def test_an_ask_step_parks_the_run_with_its_questions_under_its_markdown(runtime, box):
    _, run_id = await ask_peer(
        runtime, box, "getdruks/ask", brief="# Plans", questions=["Which plan?", "Which tier?"]
    )

    run, ask = await wait_for_the_ask(runtime.engine, run_id)

    assert run.input_gate == "ask"
    assert ask["label"] == "Clarify"
    assert ask["context"] == [{"block": "markdown", "text": "# Plans"}]
    assert ask["questions"] == [
        {"id": "0", "prompt": "Which plan?", "options": []},
        {"id": "1", "prompt": "Which tier?", "options": []},
    ]
    assert [control["id"] for control in ask["controls"]] == ["continue", "stop"]
    async with get_session(runtime.engine) as session:
        message = await get_rendered_ask(session, await session.get(Run, run_id))
    # A channel with inputs, such as Slack, shows one text input for each question.
    assert [(field["field"], field["name"]) for field in message["fields"]] == [
        ("text_area", "question:0"),
        ("text_area", "question:1"),
    ]
    assert [action["id"] for action in message["actions"]] == ["continue", "stop"]
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def test_an_ask_step_shows_no_document_of_a_step_above(runtime, box):
    workflow = get_workflow("run_peers.ask_after_review")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/no-document")
    box.run_agent = answering(FIRST_ANSWER)
    run_id = await workflow.start({"title": "Druks"}, subject=peer)

    _, ask = await wait_for_the_ask(runtime.engine, run_id)

    # The report of ``first`` is the last document of the run.
    assert (ask["label"], ask["artifact_id"]) == ("Clarify", None)
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def test_continue_gives_the_step_below_an_answer_for_each_question_in_order(runtime, box):
    _, run_id = await ask_peer(
        runtime, box, "getdruks/continue", questions=["Which plan?", "Which tier?", "Why?"]
    )
    await wait_for_the_ask(runtime.engine, run_id)

    await answer_the_ask(runtime.engine, run_id, "continue", {"1": "Team"})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # A question that the person left empty is an empty text.
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["answers"] == [
        "",
        "Team",
        "",
    ]


async def test_a_later_ask_step_replaces_the_answers_of_the_ask_step_above(runtime, box):
    workflow = get_workflow("run_peers.ask_peer_twice")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/twice-asked")
    box.script = AsyncMock(return_value=printing({}))
    run_id = await workflow.start({"questions": ["Which plan?", "Which tier?"]}, subject=peer)
    first, _ = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {"0": "Free", "1": "Low"})
    await wait_for_the_ask(runtime.engine, run_id, after=first.input_requested_at)

    await answer_the_ask(runtime.engine, run_id, "continue", {"0": "Team", "1": "High"})

    await wait_for_the_end(runtime.engine, run_id)
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["answers"] == [
        "Team",
        "High",
    ]


async def test_stop_ends_the_run_as_finished_and_the_feed_names_the_person(runtime, box):
    peer, run_id = await ask_peer(runtime, box, "getdruks/stop", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, run_id)

    await answer_the_ask(runtime.engine, run_id, "stop", {})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    box.script.assert_not_awaited()
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "run.stopped", Event.subject_id == str(peer.id)
            )
        )
        assert lines.all() == ["clarify: stopped by op@example.com"]


async def test_an_ask_step_with_nothing_to_ask_ends_the_run_and_asks_nobody(runtime, box):
    peer, run_id = await ask_peer(runtime, box, "getdruks/nothing", questions=[])

    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    box.script.assert_not_awaited()
    async with get_session(runtime.engine) as session:
        parks = await session.scalars(
            select(Event.id).where(
                Event.type == "workflow.parked", Event.subject_id == str(peer.id)
            )
        )
        assert parks.all() == []


async def test_an_ask_step_with_no_question_shows_a_text_and_rows_as_its_context(runtime, box):
    watch = get_workflow("run_peers.watch_product")
    product = await add_row(runtime.engine, watch.subject, repo="getdruks/rows")
    await add_row(
        runtime.engine,
        runtime.workflow.subject,
        repo="getdruks/listed",
        stars=4,
        _product_id=product.id,
    )
    box.script = AsyncMock(return_value=printing({}))
    run_id = await watch.start(subject=product)

    _, ask = await wait_for_the_ask(runtime.engine, run_id)

    text, table = ask["context"]
    assert (text["block"], text["text"]) == ("text", "getdruks/rows")
    assert [column["label"] for column in table["columns"]] == ["Repo", "Stars"]
    assert [[cell["text"] for cell in row["cells"]] for row in table["rows"]] == [
        ["getdruks/listed", "4"]
    ]
    assert ask["questions"] == []
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["answers"] == []


async def replay(run_id):
    """Run the body of the run again from its first step, as a recovery after a restart
    does."""
    await DBOS.cancel_workflow_async(run_id)
    await DBOS.resume_workflow_async(run_id)


async def list_failure_notifications(engine, run_id):
    async with get_session(engine) as session:
        notifications = await session.scalars(
            select(Notification).where(
                Notification.run_id == run_id, Notification.reason == "run.failed"
            )
        )
        return notifications.all()


async def test_a_replay_that_meets_a_renamed_finished_step_fails_the_run_and_tells_once(
    runtime, box, monkeypatch
):
    workflow = get_workflow("run_peers.watch_product")
    product = await add_row(runtime.engine, workflow.subject, repo="getdruks/renamed")
    async with get_session(runtime.engine) as session:
        account = await Account.get_or_create(session, "renamed@example.com")
        conversation = await Conversation.create(session, account_id=account.id, body="Watch it")
        await session.commit()
    # The chat of the run is active, and it still cannot report this failure.
    account_token = current_account_id.set(account.id)
    conversation_token = current_conversation_id.set(conversation.id)
    try:
        run_id = await workflow.start(subject=product)
    finally:
        current_account_id.reset(account_token)
        current_conversation_id.reset(conversation_token)
    await wait_for_the_ask(runtime.engine, run_id)
    # A file that renames the finished step ``watch`` gives it this checkpoint.
    method = getattr(workflow, "step.watch").__wrapped__
    renamed = _make_step(kind=workflow.kind, name="step.find", method=method, retries=0)
    monkeypatch.setattr(workflow, "step.watch", renamed)

    await replay(run_id)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.input_gate) == (RunState.FAILED, None)
    assert run.failure == (
        "The run did the step 'step.watch'. The workflow now has the step 'step.find' "
        "there, so the run cannot go on. Start the workflow again."
    )
    [notification] = await list_failure_notifications(runtime.engine, run_id)
    assert run.failure in notification.body
    assert await DBOS.get_workflow_status_async(f"{SEND_WORKFLOW}:{notification.id}")

    # A second replay of the run finds its failure.
    await _fail_replay(run_id, subject=None, failure="The run fails again.")
    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, run_id)).failure == run.failure
    assert len(await list_failure_notifications(runtime.engine, run_id)) == 1


async def test_a_replay_fails_the_run_when_the_workflow_no_longer_takes_its_input(
    runtime, box, monkeypatch
):
    workflow = get_workflow("run_peers.ask_peer")
    _, run_id = await ask_peer(runtime, box, "getdruks/input", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, run_id)
    changed_inputs = create_model("changed", __base__=workflow._run_input_model, budget=(int, ...))
    monkeypatch.setattr(workflow, "_run_input_model", changed_inputs)

    await replay(run_id)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.input_gate) == (RunState.FAILED, None)
    assert run.failure == (
        "The workflow no longer takes the input of the run: budget: Field required. "
        "Start the workflow again."
    )


async def test_a_start_on_a_row_with_a_going_run_waits_and_a_newer_start_replaces_it(runtime, box):
    workflow = get_workflow("run_peers.ask_peer")
    peer, going_id = await ask_peer(runtime, box, "getdruks/line", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, going_id)

    replaced_id = await workflow.start({"questions": ["Which tier?"]}, subject=peer)
    waiting_id = await workflow.start({"questions": ["Which price?"]}, subject=peer)

    await wait_for_the_end(runtime.engine, replaced_id)
    async with get_session(runtime.engine) as session:
        going = await session.get(Run, going_id)
        waiting = await session.get(Run, waiting_id)
        status = (
            await get_subject_response(
                session,
                peer.subject_type,
                str(peer.id),
                summary=peer.get_summary(),
                kinds=[workflow.kind],
            )
        ).status
    assert (going.state, waiting.state) == (RunState.PARKED, RunState.SCHEDULED)
    assert (status.run, status.gate) == (going_id, "ask")

    await answer_the_ask(runtime.engine, status.run, "continue", {"0": "Team"})

    assert (await wait_for_the_end(runtime.engine, going_id)).state == RunState.FINISHED
    _, ask = await wait_for_the_ask(runtime.engine, waiting_id)
    assert [question["prompt"] for question in ask["questions"]] == ["Which price?"]
    # DBOS commits a cancel before the task commits its reason, so the reason is read last.
    async with get_session(runtime.engine) as session:
        replaced = await session.get(Run, replaced_id)
    assert (replaced.state, replaced.failure) == (RunState.CANCELLED, REPLACED_FAILURE)
    await workflow.cancel(peer)


async def test_a_start_that_is_rolled_back_makes_no_run_and_replaces_nothing(runtime, box):
    workflow = get_workflow("run_peers.ask_peer")
    peer, going_id = await ask_peer(runtime, box, "getdruks/rollback", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, going_id)
    waiting_id = await workflow.start({"questions": ["Which tier?"]}, subject=peer)

    with pytest.raises(RuntimeError):
        async with session_scope(runtime.engine):
            rolled_back_id = await workflow.start({"questions": ["Which price?"]}, subject=peer)
            raise RuntimeError

    async with get_session(runtime.engine) as session:
        waiting = await session.get(Run, waiting_id)
    assert waiting.state == RunState.SCHEDULED
    assert not await DBOS.get_workflow_status_async(rolled_back_id)
    assert not await DBOS.get_workflow_status_async(f"{REPLACE_WAITING_WORKFLOW}:{rolled_back_id}")
    await workflow.cancel(peer)


async def test_a_remove_cancels_the_going_run_and_the_waiting_run_of_the_row(runtime, box):
    workflow = get_workflow("run_peers.ask_peer")
    peer, going_id = await ask_peer(runtime, box, "getdruks/remove", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, going_id)
    waiting_id = await workflow.start({"questions": ["Which tier?"]}, subject=peer)
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        removed = await client.delete(f"/api/run_peers/actions/records/peer/{peer.id}")

    assert waiting_id != going_id

    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in (going_id, waiting_id)]
    assert removed.status_code == 200
    assert [run.state for run in runs] == [RunState.CANCELLED] * 2


async def test_a_retry_goes_in_the_line_of_its_row_and_a_start_during_it_waits(runtime, box):
    tracking = get_workflow("run_peers.track_peer")
    peer = await add_row(runtime.engine, tracking.subject, repo="getdruks/retry-line")
    release = asyncio.Event()
    answers = iter([subprocess.CompletedProcess([], 1, stdout="", stderr="")])

    async def script(command, **kwargs):
        if answer := next(answers, None):
            return answer
        await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    failed_id = await tracking.start(subject=peer)
    await wait_for_the_end(runtime.engine, failed_id)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, failed_id)).retry()
    await wait_for_the_state(runtime.engine, retry_id, RunState.RUNNING)

    waiting_id = await tracking.start(subject=peer)
    # DBOS reads its queues each second, so a run that does not wait goes within it.
    await asyncio.sleep(2)

    async with get_session(runtime.engine) as session:
        waiting = await session.get(Run, waiting_id)
    assert waiting.state == RunState.SCHEDULED
    release.set()
    for run_id in (retry_id, waiting_id):
        assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def test_a_start_in_a_workflow_body_waits_and_replaces_the_waiting_run(runtime, box):
    workflow = get_workflow("run_peers.ask_peer")
    peer, going_id = await ask_peer(runtime, box, "getdruks/body", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, going_id)
    replaced_id = await workflow.start({"questions": ["Which tier?"]}, subject=peer)

    starter_id = await runtime.ask_again.start(subject=peer, questions=["Which price?"])

    await wait_for_the_end(runtime.engine, starter_id)
    await wait_for_the_end(runtime.engine, replaced_id)
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, peer.subject_type, str(peer.id), kind=workflow.kind
        )
    assert [run.state for run in runs] == [
        RunState.SCHEDULED,
        RunState.CANCELLED,
        RunState.PARKED,
    ]
    await workflow.cancel(peer)


def answering_scripts(box, **answers):
    """Give each script of a run step the answer named like the script, and an empty
    answer to each other script."""

    async def script(command, **kwargs):
        return printing(answers.get(command[2], {}))

    box.script = AsyncMock(side_effect=script)


def track_api():
    api = FastAPI()
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)
    return api


async def add_brand(runtime, name, **fields):
    return await add_row(
        runtime.engine, get_workflow("track_brands.sum_up_brand").subject, name=name, **fields
    )


async def add_rival(runtime, repo, brand=None, **fields):
    """Add a Rival. A Rival of ``brand`` names it and is in its list."""
    if brand:
        fields |= {"brand": brand.id, "_brand_id": brand.id}
    return await add_row(
        runtime.engine, get_workflow("track_brands.compare_rival").subject, repo=repo, **fields
    )


async def list_started(runtime, answer: dict) -> list[tuple[str, str]]:
    """Wait for the end of each run that an action names in ``started``, and give each
    workflow with the key of the row of its run."""
    started = []
    for entry in answer["started"]:
        run = await wait_for_the_end(runtime.engine, entry["run"])
        started.append((entry["workflow"], run.subject_key))
    return sorted(started)


async def list_runs(runtime, kind, row):
    """The runs of the workflow ``kind`` on ``row``, each once it ended."""
    workflow = get_workflow(f"track_brands.{kind}")
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, workflow.subject.subject_type, str(row.id), kind=workflow.kind
        )
    return [await wait_for_the_end(runtime.engine, run.id) for run in runs]


async def run_to_the_end(runtime, kind, row) -> Run:
    run_id = await get_workflow(f"track_brands.{kind}").start(subject=row)
    return await wait_for_the_end(runtime.engine, run_id)


async def list_not_started_lines(runtime, run_id):
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "workflow.not_started", Event.payload["run"].astext == run_id
            )
        )
        return lines.all()


async def test_an_edit_that_changes_a_field_starts_the_listener_on_the_row_as_the_editor(
    runtime, box
):
    answering_scripts(box)
    rival = await add_rival(runtime, "getdruks/edit-field")
    async with get_session(runtime.engine) as session:
        editor = await Account.get_or_create(session, "editor@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=editor.id, name="edit")
        await session.commit()
    api = FastAPI()
    loader.load(api)

    async with asgi_client(api) as client:
        edited = await client.post(
            f"/api/track_brands/actions/records/rival/{rival.id}/edit",
            json={"profile": "New"},
            headers={"Authorization": f"Bearer {token}"},
        )

    [run] = await list_runs(runtime, "compare_rival", rival)
    assert edited.json() == {
        "id": rival.id,
        "started": [{"workflow": "compare_rival", "run": run.id}],
        "not_started": [],
    }
    assert run.account_id == editor.id


async def test_an_edit_that_gives_each_value_as_it_was_starts_nothing(runtime, box):
    brand = await add_brand(runtime, "same-values")
    rival = await add_rival(
        runtime,
        "getdruks/same-values",
        brand,
        profile="Old",
        due=datetime(2026, 1, 1, 12, tzinfo=UTC),
    )

    async with asgi_client(track_api()) as client:
        edited = await client.post(
            f"/api/track_brands/actions/records/rival/{rival.id}/edit",
            # The key of the Brand, and the same time in another offset.
            json={"profile": "Old", "brand": "same-values", "due": "2026-01-01T13:00:00+01:00"},
        )

    assert edited.json() == {"id": rival.id, "started": [], "not_started": []}
    assert await list_runs(runtime, "compare_rival", rival) == []


async def test_an_edit_of_a_brand_starts_the_listener_on_each_rival_that_links_to_it(runtime, box):
    answering_scripts(box)
    brand = await add_brand(runtime, "fan-out")
    other = await add_brand(runtime, "fan-out-other")
    for repo in ("getdruks/fan-1", "getdruks/fan-2"):
        await add_rival(runtime, repo, brand)
    outside = await add_rival(runtime, "getdruks/fan-3", other)

    async with asgi_client(track_api()) as client:
        edited = await client.post(
            f"/api/track_brands/actions/records/brand/{brand.id}/edit",
            json={"profile": "New"},
        )

    assert await list_started(runtime, edited.json()) == [
        ("compare_rival", "getdruks/fan-1"),
        ("compare_rival", "getdruks/fan-2"),
        ("sum_up_brand", "fan-out"),
    ]
    assert await list_runs(runtime, "compare_rival", outside) == []


async def test_an_edit_that_moves_a_rival_starts_the_listeners_of_both_brands_and_of_the_rival_once(
    runtime, box
):
    answering_scripts(box)
    old = await add_brand(runtime, "move-old", profile="Old")
    await add_brand(runtime, "move-new", profile="New")
    rival = await add_rival(runtime, "getdruks/move", old)

    async with asgi_client(track_api()) as client:
        edited = await client.post(
            f"/api/track_brands/actions/records/rival/{rival.id}/edit",
            json={"brand": "move-new"},
        )

    assert await list_started(runtime, edited.json()) == [
        ("compare_rival", "getdruks/move"),
        ("sum_up_brand", "move-new"),
        ("sum_up_brand", "move-old"),
    ]


async def test_an_add_of_a_rival_starts_the_listeners_of_its_brand_and_only_onrecordadd_on_it(
    runtime, box
):
    answering_scripts(box)
    brand = await add_brand(runtime, "add-owner", profile="Owner")
    await add_rival(runtime, "getdruks/add-sibling", brand)

    async with asgi_client(track_api()) as client:
        added = await client.post(
            "/api/track_brands/actions/records/rival/add",
            json={"repo": "getdruks/add-new", "brand": "add-owner"},
        )

    assert await list_started(runtime, added.json()) == [
        ("compare_rival", "getdruks/add-new"),
        ("compare_rival", "getdruks/add-sibling"),
        ("sum_up_brand", "add-owner"),
    ]


async def test_a_remove_of_a_rival_starts_the_listeners_of_its_brand_and_answers_200(runtime, box):
    answering_scripts(box)
    brand = await add_brand(runtime, "remove-owner", profile="Owner")
    removed_rival = await add_rival(runtime, "getdruks/remove-listed", brand)
    await add_rival(runtime, "getdruks/remove-kept", brand)

    async with asgi_client(track_api()) as client:
        removed = await client.delete(f"/api/track_brands/actions/records/rival/{removed_rival.id}")
        removed_brand = await client.delete(f"/api/track_brands/actions/records/brand/{brand.id}")

    assert removed.status_code == 200
    assert await list_started(runtime, removed.json()) == [
        ("compare_rival", "getdruks/remove-kept"),
        ("sum_up_brand", "remove-owner"),
    ]
    # Postgres deletes the Rivals of the Brand with it, and they change nothing.
    assert removed_brand.json() == {"started": [], "not_started": []}


async def test_a_step_that_writes_a_field_starts_each_other_listener_and_not_its_own_workflow(
    runtime, box
):
    answering_scripts(box, sum={"summary": "Busy"})
    brand = await add_brand(runtime, "step-write", profile="Profile")
    rival = await add_rival(runtime, "getdruks/step-write", brand)

    run = await run_to_the_end(runtime, "sum_up_brand", brand)

    [compared] = await list_runs(runtime, "compare_rival", rival)
    assert compared.account_id == run.account_id
    assert [each.id for each in await list_runs(runtime, "sum_up_brand", brand)] == [run.id]


async def test_a_step_that_saves_the_same_rows_starts_nothing_and_one_more_row_starts_the_owner(
    runtime, box
):
    brand = await add_brand(runtime, "step-rows", profile="Profile")
    empty = {"profile": None, "due": None, "brand": None}
    rows = [{"repo": "getdruks/rows-a"} | empty]
    counts = []
    for rivals in (rows, rows, [*rows, {"repo": "getdruks/rows-b"} | empty]):
        answering_scripts(box, score={"rivals": rivals})
        await run_to_the_end(runtime, "score_brand", brand)
        counts.append(len(await list_runs(runtime, "sum_up_brand", brand)))

    assert counts == [1, 1, 2]


async def test_a_replay_of_the_run_that_wrote_starts_no_second_run(runtime, box):
    release = asyncio.Event()

    async def script(command, **kwargs):
        if command[2] == "tell":
            await release.wait()
        return printing({"summary": "Replayed"} if command[2] == "sum" else {})

    box.script = AsyncMock(side_effect=script)
    brand = await add_brand(runtime, "step-replay", profile="Profile")
    rival = await add_rival(runtime, "getdruks/step-replay", brand)
    run_id = await get_workflow("track_brands.sum_up_brand").start(subject=brand)
    deadline = asyncio.get_event_loop().time() + 15
    while not await list_runs(runtime, "compare_rival", rival):
        assert asyncio.get_event_loop().time() < deadline
        await asyncio.sleep(0.1)

    await replay(run_id)
    release.set()

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert len(await list_runs(runtime, "compare_rival", rival)) == 1


async def test_a_replay_finishes_after_a_row_that_the_run_started_a_run_on_was_removed(
    runtime, box
):
    release = asyncio.Event()

    async def script(command, **kwargs):
        if command[2] == "tell":
            await release.wait()
        return printing({"summary": "Removed"} if command[2] == "sum" else {})

    box.script = AsyncMock(side_effect=script)
    brand = await add_brand(runtime, "replay-removed", profile="Profile")
    rival = await add_rival(runtime, "getdruks/replay-removed", brand)
    run_id = await get_workflow("track_brands.sum_up_brand").start(subject=brand)
    deadline = asyncio.get_event_loop().time() + 15
    while not await list_runs(runtime, "compare_rival", rival):
        assert asyncio.get_event_loop().time() < deadline
        await asyncio.sleep(0.1)
    async with asgi_client(track_api()) as client:
        await client.delete(f"/api/track_brands/actions/records/rival/{rival.id}")
    # The remove changed the brand, so a newer sum_up_brand waits in line. Its task that
    # cancels the runs waiting before it must end before the replay puts the run back in line.
    workflow = get_workflow("track_brands.sum_up_brand")
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, workflow.subject.subject_type, str(brand.id), kind=workflow.kind
        )
    (newer,) = [run.id for run in runs if run.id != run_id]
    await (await DBOS.retrieve_workflow_async(f"{REPLACE_WAITING_WORKFLOW}:{newer}")).get_result()

    await replay(run_id)
    release.set()

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)


async def test_a_listener_with_an_empty_need_gets_no_run_and_its_writer_tells_it(runtime, box):
    answering_scripts(
        box,
        score={
            "rivals": [{"repo": "getdruks/need-a", "profile": None, "due": None, "brand": None}]
        },
    )
    brand = await add_brand(runtime, "empty-need", profile="Profile")

    async with asgi_client(track_api()) as client:
        edited = await client.post(
            f"/api/track_brands/actions/records/brand/{brand.id}/edit",
            json={"profile": None},
        )
    run = await run_to_the_end(runtime, "score_brand", brand)

    assert edited.json() == {
        "id": brand.id,
        "started": [],
        "not_started": [{"workflow": "sum_up_brand", "row": brand.id, "needs": ["profile"]}],
    }
    assert await list_not_started_lines(runtime, run.id) == [
        f"sum_up_brand on row {brand.id}: empty needs profile"
    ]
    assert await list_runs(runtime, "sum_up_brand", brand) == []


async def test_a_start_refused_for_the_account_of_the_writer_is_a_feed_line_and_the_writer_ends(
    runtime, box, monkeypatch
):
    async def can_use_workflow(self, workflow):
        return workflow.kind != "track_brands.compare_rival"

    monkeypatch.setattr(Account, "can_use_workflow", can_use_workflow)
    answering_scripts(box, sum={"summary": "Refused"})
    brand = await add_brand(runtime, "step-refused", profile="Profile")
    rival = await add_rival(runtime, "getdruks/step-refused", brand)

    run = await run_to_the_end(runtime, "sum_up_brand", brand)

    assert run.state == RunState.FINISHED
    [line] = await list_not_started_lines(runtime, run.id)
    assert line.startswith(f"compare_rival on row {rival.id}: op@example.com cannot use the app")
    assert await list_runs(runtime, "compare_rival", rival) == []


async def test_changes_while_a_run_goes_leave_one_run_waiting_and_replace_a_started_one(
    runtime, box
):
    release = asyncio.Event()

    async def script(command, **kwargs):
        await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    compare = get_workflow("track_brands.compare_rival")
    await add_brand(runtime, "line-owner")
    rival = await add_rival(runtime, "getdruks/line")
    async with asgi_client(track_api()) as client:
        path = f"/api/track_brands/actions/records/rival/{rival.id}/edit"
        [going] = (await client.post(path, json={"profile": "First"})).json()["started"]
        await wait_for_the_state(runtime.engine, going["run"], RunState.RUNNING)
        started_id = await compare.start({"brand": "line-owner"}, subject=rival)
        [second] = (await client.post(path, json={"profile": "Second"})).json()["started"]
        [third] = (await client.post(path, json={"profile": "Third"})).json()["started"]
        await wait_for_the_end(runtime.engine, second["run"])
    release.set()

    runs = {run.id: run for run in await list_runs(runtime, "compare_rival", rival)}
    assert (runs[started_id].state, runs[started_id].failure) == (
        RunState.CANCELLED,
        REPLACED_FAILURE,
    )
    assert [runs[each["run"]].state for each in (going, second, third)] == [
        RunState.FINISHED,
        RunState.CANCELLED,
        RunState.FINISHED,
    ]


async def test_an_answer_with_the_same_rows_of_a_record_with_no_key_keeps_them(runtime, box):
    workflow = get_workflow("run_peers.read_product")
    product = await add_row(runtime.engine, workflow.subject, repo="getdruks/same-sightings")
    sightings = [{"place": "Pune"}, {"place": "Goa"}]

    await answer_rows(runtime, box, workflow.kind, product, sightings=sightings)
    run, feed = await answer_rows(runtime, box, workflow.kind, product, sightings=sightings)

    assert (run.state, feed) == (RunState.FINISHED, [])


async def test_an_edit_whose_start_is_refused_changes_no_field_and_starts_no_run(
    runtime, box, monkeypatch
):
    async def can_use_workflow(self, workflow):
        return workflow.kind != "track_brands.sum_up_brand"

    monkeypatch.setattr(Account, "can_use_workflow", can_use_workflow)
    brand = await add_brand(runtime, "edit-refused", profile="Old")
    rival = await add_rival(runtime, "getdruks/edit-refused", brand)

    # The edit starts compare_rival on the Rival before Druks refuses sum_up_brand.
    with pytest.raises(PermissionDenied):
        async with asgi_client(track_api()) as client:
            await client.post(
                f"/api/track_brands/actions/records/brand/{brand.id}/edit",
                json={"profile": "New"},
            )

    brands = type(brand).__table__
    async with get_session(runtime.engine) as session:
        assert (
            await session.scalar(select(brands.c.profile).where(brands.c.id == brand.id)) == "Old"
        )
    assert await list_runs(runtime, "compare_rival", rival) == []


@pytest.fixture
async def contenders(runtime):
    """The workflow ``check_contender``, on a record with no row yet."""
    workflow = get_workflow("watch_contenders.check_contender")
    async with get_session(runtime.engine) as session:
        await session.execute(delete(workflow.subject.__table__))
        await session.commit()
    return workflow


async def add_contender(runtime, repo, *, profile):
    """Add a Contender with 5 stars in a Market of its own, whose profile is ``profile``."""
    workflow = get_workflow("watch_contenders.check_contender")
    market_model = sys.modules[workflow.__module__].Market
    market = await add_row(runtime.engine, market_model, name=repo, profile=profile)
    return await add_row(runtime.engine, workflow.subject, repo=repo, stars=5, market=market.id)


async def tick(kind):
    """Fire one tick of the cron of ``kind`` now, and give the result of the tick once it
    ended."""
    tick_id = await trigger_schedule(kind)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    return await DBOS.get_event_async(tick_id, "rows", timeout_seconds=0)


async def get_default_account_id(engine):
    async with get_session(engine) as session:
        return await session.scalar(select(Account.id).where(Account.is_default))


async def test_a_tick_starts_a_run_on_each_row_whose_needs_are_full_as_the_default_account(
    runtime, box, contenders
):
    box.script = AsyncMock(return_value=printing({}))
    first = await add_contender(runtime, "getdruks/first", profile="Tools")
    empty = await add_contender(runtime, "getdruks/empty", profile=None)
    last = await add_contender(runtime, "getdruks/last", profile="Apps")

    result = await tick(contenders.kind)

    runs = [await wait_for_the_end(runtime.engine, entry["run"]) for entry in result["started"]]
    assert [(entry["id"], entry["key"]) for entry in result["started"]] == [
        (first.id, "getdruks/first"),
        (last.id, "getdruks/last"),
    ]
    assert result["empty_needs"] == [
        {"id": empty.id, "key": "getdruks/empty", "needs": ["market.profile"]}
    ]
    default_account_id = await get_default_account_id(runtime.engine)
    assert [(run.state, run.account_id) for run in runs] == [
        (RunState.FINISHED, default_account_id)
    ] * 2
    # A tick gives no inputs: an input named like a field reads the row, and a default
    # fills no input.
    read = [
        json.loads(call.kwargs["stdin"])["workflow"]
        for call in box.script.await_args_list
        if call.args[0][2] == "check"
    ]
    assert [(values["stars"], values["note"]) for values in read] == [(5, None)] * 2


async def test_a_tick_on_a_row_with_a_going_run_waits_and_replaces_the_waiting_run(
    runtime, box, contenders
):
    release = asyncio.Event()

    async def script(command, **kwargs):
        await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    row = await add_contender(runtime, "getdruks/going", profile="Tools")
    going_id = await contenders.start(subject=row)
    await wait_for_the_state(runtime.engine, going_id, RunState.RUNNING)

    [first_tick] = (await tick(contenders.kind))["started"]
    mine_id = await contenders.start({"note": "Mine"}, subject=row)
    [second_tick] = (await tick(contenders.kind))["started"]

    for run_id in (mine_id, second_tick["run"]):
        task = await DBOS.retrieve_workflow_async(f"{REPLACE_WAITING_WORKFLOW}:{run_id}")
        await task.get_result()
    async with get_session(runtime.engine) as session:
        replaced = [await session.get(Run, run_id) for run_id in (first_tick["run"], mine_id)]
    assert [(run.state, run.failure) for run in replaced] == [
        (RunState.CANCELLED, REPLACED_FAILURE)
    ] * 2
    release.set()
    for run_id in (going_id, second_tick["run"]):
        assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def test_a_replay_of_a_tick_starts_no_run_again_also_after_a_row_was_removed(
    runtime, box, contenders
):
    box.script = AsyncMock(return_value=printing({}))
    removed = await add_contender(runtime, "getdruks/removed", profile="Tools")
    kept = await add_contender(runtime, "getdruks/kept", profile="Tools")
    tick_id = await trigger_schedule(contenders.kind)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    async with asgi_client(track_api()) as client:
        deleted = await client.delete(
            f"/api/watch_contenders/actions/records/contender/{removed.id}"
        )
    assert deleted.status_code == 200

    # A fork from past the last step runs the body again on its recorded steps, as a
    # recovery after a restart does.
    replayed = await DBOS.fork_workflow_async(tick_id, 1000)
    await replayed.get_result()

    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, kept.subject_type, str(kept.id), kind=contenders.kind
        )
    assert len(runs) == 1


async def test_a_tick_of_a_record_with_no_row_starts_nothing(runtime, contenders):
    assert await tick(contenders.kind) == {
        "started": [],
        "empty_needs": [],
        "up_to_date": [],
        "not_checked": [],
    }


async def test_a_tick_of_a_workflow_with_no_record_is_one_run_as_the_default_account(runtime, box):
    box.script = AsyncMock(return_value=printing({}))

    tick_id = await trigger_schedule("watch_contenders.sum_up_week")

    run = await wait_for_the_end(runtime.engine, tick_id)
    default_account_id = await get_default_account_id(runtime.engine)
    assert (run.state, run.account_id) == (RunState.FINISHED, default_account_id)


async def sign_in_to(runtime, service, username, scopes=()):
    """An account signed in to ``service`` with ``scopes``, and the id of its sign-in."""
    async with session_scope(runtime.engine) as session:
        account = await Account.get_or_create(session, username)
        sign_in = await VaultSecret.connect(
            session,
            Audience.service(service),
            account_id=account.id,
            refresh_token=f"refresh-{username}",
            scopes=list(scopes),
            identity={"email": username},
        )
    return account, sign_in.id


async def test_a_tick_starts_a_row_with_a_sign_in_as_its_owner_and_a_refused_owner_is_a_feed_line(
    runtime, box, monkeypatch
):
    box.script = AsyncMock(return_value=printing({}))
    workflow = get_workflow("sort_inboxes.sort_inbox")
    ana, ana_sign_in = await sign_in_to(runtime, "linear", "ana-inbox@example.com")
    bo, bo_sign_in = await sign_in_to(runtime, "linear", "bo-inbox@example.com")
    ana_row = await add_row(runtime.engine, workflow.subject, account=ana_sign_in)
    bo_row = await add_row(runtime.engine, workflow.subject, account=bo_sign_in)

    async def can_use_workflow(self, workflow):
        return self.id != bo.id

    monkeypatch.setattr(Account, "can_use_workflow", can_use_workflow)

    result = await tick(workflow.kind)

    [started] = result["started"]
    run = await wait_for_the_end(runtime.engine, started["run"])
    assert (started["id"], run.state, run.account_id) == (ana_row.id, RunState.FINISHED, ana.id)
    # The Schedules page shows the tick to each person who can use the app.
    assert started["key"] == f"row {ana_row.id}"
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "workflow.not_started",
                Event.subject_type == workflow.subject.subject_type,
                Event.subject_id == str(bo_row.id),
            )
        )
        assert lines.all() == [
            f"sort_inbox on row {bo_row.id}: bo-inbox@example.com cannot use the app "
            "sort_inboxes. Ask an admin to add bo-inbox@example.com to a team that lists "
            "the app."
        ]


async def test_the_cron_of_a_file_is_a_schedule_that_an_override_changes_and_pauses(runtime):
    kind = "watch_contenders.check_contender"
    assert (await DBOS.get_schedule_async(kind))["schedule"] == "0 0 1 1 *"
    assert not await DBOS.get_schedule_async("watch_contenders.remind_contender")

    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind=kind, field="schedule", value="0 0 2 1 *"
        )
        await SettingsOverride.set_workflow_setting(
            session, kind=kind, field="schedule_enabled", value=False
        )
    async with session_scope(runtime.engine) as session:
        await apply_schedules(session)

    schedule = await DBOS.get_schedule_async(kind)
    assert (schedule["schedule"], schedule["status"]) == ("0 0 2 1 *", "PAUSED")
    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind=kind, field="schedule", value=None
        )
        await SettingsOverride.set_workflow_setting(
            session, kind=kind, field="schedule_enabled", value=None
        )
        await apply_schedules(session)


REMIND = "watch_contenders.remind_contender"


@pytest.fixture(scope="module")
async def writer(runtime):
    """An account that writes times, the header of its token, and the API that it calls."""
    async with get_session(runtime.engine) as session:
        account = await Account.get_or_create(session, "writer@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=account.id, name="write")
        await session.commit()
    api = FastAPI()
    loader.load(api)
    return SimpleNamespace(id=account.id, headers={"Authorization": f"Bearer {token}"}, api=api)


def soon(seconds=6):
    """A time ``seconds`` from now, in whole seconds. Each write of a test ends before
    it."""
    return (datetime.now(UTC) + timedelta(seconds=seconds)).replace(microsecond=0)


def get_timer_id(kind, row_id, time):
    return f"{steps.TIMER_WORKFLOW}:{kind}:{row_id}:{time.astimezone(UTC).isoformat()}"


async def wait_for_the_timer(kind, row_id, time):
    await (await DBOS.retrieve_workflow_async(get_timer_id(kind, row_id, time))).get_result()


async def has_timer(kind, row_id, time):
    return bool(await DBOS.get_workflow_status_async(get_timer_id(kind, row_id, time)))


async def call_contenders(writer, method, path, body=None):
    """Call an action of watch_contenders as ``writer``."""
    async with asgi_client(writer.api) as client:
        return await client.request(
            method,
            f"/api/watch_contenders/actions/records/{path}",
            json=body,
            headers=writer.headers,
        )


async def edit_due(writer, contender, due):
    return await call_contenders(
        writer, "POST", f"contender/{contender.id}/edit", {"due": due and due.isoformat()}
    )


async def list_ended_runs(runtime, kind, row_id):
    """The runs of the workflow ``kind`` on the row ``row_id``, each once it ended."""
    workflow = get_workflow(kind)
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, workflow.subject.subject_type, str(row_id), kind=kind
        )
    return [await wait_for_the_end(runtime.engine, run.id) for run in runs]


async def test_an_add_with_a_time_starts_one_run_at_that_time_as_the_account_of_the_add(
    runtime, box, writer
):
    box.script = AsyncMock(return_value=printing({}))
    market_model = sys.modules[get_workflow(REMIND).__module__].Market
    await add_row(runtime.engine, market_model, name="timed-add", profile="Tools")
    due = soon()

    added = await call_contenders(
        writer,
        "POST",
        "contender/add",
        {"repo": "getdruks/timed-add", "market": "timed-add", "due": due.isoformat()},
    )

    row_id = added.json()["id"]
    assert await list_ended_runs(runtime, REMIND, row_id) == []
    await wait_for_the_timer(REMIND, row_id, due)
    [run] = await list_ended_runs(runtime, REMIND, row_id)
    assert (run.state, run.account_id) == (RunState.FINISHED, writer.id)
    assert run.created_at >= due


async def test_an_edit_to_a_new_time_starts_one_run_at_the_new_time_and_none_at_the_old_time(
    runtime, box, writer
):
    box.script = AsyncMock(return_value=printing({}))
    contender = await add_contender(runtime, "getdruks/timed-move", profile="Tools")
    old, new = soon(6), soon(7)

    await edit_due(writer, contender, old)
    await edit_due(writer, contender, new)

    await wait_for_the_timer(REMIND, contender.id, old)
    await wait_for_the_timer(REMIND, contender.id, new)
    # A run at the old time would start before the new time.
    [run] = await list_ended_runs(runtime, REMIND, contender.id)
    assert run.created_at >= new


async def test_an_edit_that_empties_the_time_starts_nothing(runtime, box, writer):
    contender = await add_contender(runtime, "getdruks/timed-empty", profile="Tools")
    due = soon()

    await edit_due(writer, contender, due)
    await edit_due(writer, contender, None)

    await wait_for_the_timer(REMIND, contender.id, due)
    assert await list_ended_runs(runtime, REMIND, contender.id) == []


async def test_a_removed_row_starts_nothing_at_its_time(runtime, box, writer):
    contender = await add_contender(runtime, "getdruks/timed-remove", profile="Tools")
    due = soon()
    await edit_due(writer, contender, due)

    removed = await call_contenders(writer, "DELETE", f"contender/{contender.id}")

    assert removed.status_code == 200
    await wait_for_the_timer(REMIND, contender.id, due)
    assert await list_ended_runs(runtime, REMIND, contender.id) == []


async def test_a_step_that_writes_the_time_starts_a_run_at_that_time_as_the_account_of_the_run(
    runtime, box, writer
):
    contender = await add_contender(runtime, "getdruks/timed-step", profile="Tools")
    due = soon(7)
    box.script = AsyncMock(return_value=printing({"due": due.isoformat()}))

    run_id = await get_workflow("watch_contenders.plan_contender").start(
        subject=contender, account_id=writer.id
    )

    await wait_for_the_end(runtime.engine, run_id)
    await wait_for_the_timer(REMIND, contender.id, due)
    [run] = await list_ended_runs(runtime, REMIND, contender.id)
    assert (run.state, run.account_id) == (RunState.FINISHED, writer.id)


async def test_a_step_that_saves_a_listed_row_with_a_time_starts_the_workflow_on_that_row(
    runtime, box, writer
):
    contender = await add_contender(runtime, "getdruks/timed-list", profile="Tools")
    at = soon(7)
    box.script = AsyncMock(
        return_value=printing({"reminders": [{"note": "call", "at": at.isoformat()}]})
    )

    run_id = await get_workflow("watch_contenders.plan_contender").start(
        subject=contender, account_id=writer.id
    )

    await wait_for_the_end(runtime.engine, run_id)
    reminders = sys.modules[get_workflow(REMIND).__module__].Reminder.__table__
    async with get_session(runtime.engine) as session:
        reminder_id = await session.scalar(
            select(reminders.c.id).where(reminders.c._contender_id == contender.id)
        )
    ping = "watch_contenders.ping_reminder"
    await wait_for_the_timer(ping, reminder_id, at)
    [run] = await list_ended_runs(runtime, ping, reminder_id)
    assert (run.state, run.account_id) == (RunState.FINISHED, writer.id)


async def test_a_failure_that_passes_at_the_time_gets_another_attempt(
    runtime, box, writer, monkeypatch
):
    box.script = AsyncMock(return_value=printing({}))
    contender = await add_contender(runtime, "getdruks/timed-retry", profile="Tools")
    list_empty_needs = actions.list_empty_needs
    failures = [RuntimeError("The database went away.")]

    async def failing_once(*args, **kwargs):
        if failures:
            raise failures.pop()
        return await list_empty_needs(*args, **kwargs)

    monkeypatch.setattr(actions, "list_empty_needs", failing_once)
    due = soon()
    await edit_due(writer, contender, due)

    await wait_for_the_timer(REMIND, contender.id, due)
    [run] = await list_ended_runs(runtime, REMIND, contender.id)
    assert (failures, run.state) == ([], RunState.FINISHED)


async def test_a_timer_whose_workflow_no_longer_runs_on_a_time_field_starts_nothing(
    runtime, writer
):
    contender = await add_contender(runtime, "getdruks/timed-gone", profile="Tools")
    due = datetime.now(UTC).isoformat()

    for kind in ("watch_contenders.check_contender", "watch_contenders.gone"):
        timer = await DBOS.start_workflow_async(steps.run_timer, kind, contender.id, due, writer.id)
        assert await timer.get_result() is None

    assert await list_ended_runs(runtime, "watch_contenders.check_contender", contender.id) == []


async def test_the_same_time_written_twice_starts_one_run(runtime, box, writer):
    box.script = AsyncMock(return_value=printing({}))
    contender = await add_contender(runtime, "getdruks/timed-twice", profile="Tools")
    due, later = soon(8), soon(9)

    await edit_due(writer, contender, due)
    await edit_due(writer, contender, later)
    # The same instant in another offset.
    await edit_due(writer, contender, due.astimezone(ZoneInfo("Asia/Kolkata")))

    await wait_for_the_timer(REMIND, contender.id, later)
    assert len(await list_ended_runs(runtime, REMIND, contender.id)) == 1


async def test_a_time_that_has_passed_when_it_is_written_sets_no_timer(runtime, writer):
    contender = await add_contender(runtime, "getdruks/timed-past", profile="Tools")
    future, past = soon(60), soon(-60)

    await edit_due(writer, contender, future)
    await edit_due(writer, contender, past)

    assert [await has_timer(REMIND, contender.id, time) for time in (future, past)] == [
        True,
        False,
    ]


async def test_a_row_with_an_empty_need_at_the_time_gets_no_run_and_one_feed_line(runtime, writer):
    workflow = get_workflow(REMIND)
    market_model = sys.modules[workflow.__module__].Market
    market = await add_row(runtime.engine, market_model, name="timed-need", profile="Tools")
    contender = await add_row(
        runtime.engine, workflow.subject, repo="getdruks/timed-need", market=market.id
    )
    due = soon()
    await edit_due(writer, contender, due)

    # Druks reads the needs at the time, not when the time is written.
    markets = market_model.__table__
    async with get_session(runtime.engine) as session:
        await session.execute(update(markets).where(markets.c.id == market.id).values(profile=None))
        await session.commit()

    await wait_for_the_timer(REMIND, contender.id, due)
    assert await list_ended_runs(runtime, REMIND, contender.id) == []
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext).where(
                Event.type == "workflow.not_started",
                Event.subject_type == workflow.subject.subject_type,
                Event.subject_id == str(contender.id),
            )
        )
        assert lines.all() == [
            f"remind_contender on row {contender.id}: empty needs market.profile"
        ]


async def test_a_start_of_druks_sets_one_timer_for_a_row_that_holds_a_time_ahead(
    runtime, box, caplog
):
    box.script = AsyncMock(return_value=printing({}))
    caplog.set_level(logging.INFO, logger=steps.__name__)
    contender_model = get_workflow(REMIND).subject
    market_model = sys.modules[contender_model.__module__].Market
    market = await add_row(runtime.engine, market_model, name="timed-start", profile="Tools")
    due = soon()
    held = await add_row(
        runtime.engine, contender_model, repo="getdruks/timed-start", market=market.id, due=due
    )
    app = app_registry.get("watch_contenders")

    await app.on_startup()
    await app.on_startup()

    await wait_for_the_timer(REMIND, held.id, due)
    [run] = await list_ended_runs(runtime, REMIND, held.id)
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)
    assert (run.state, run.account_id) == (RunState.FINISHED, default.id)
    logged = [record.getMessage() for record in caplog.records if record.name == steps.__name__]
    assert any(line.startswith(f"{REMIND}: ") for line in logged)


async def test_a_start_of_druks_sets_a_timer_that_runs_a_row_with_a_sign_in_as_its_owner(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))
    workflow = get_workflow("sort_inboxes.send_outbox")
    ana, ana_sign_in = await sign_in_to(runtime, "linear", "ana-outbox@example.com")
    due = soon()
    row = await add_row(runtime.engine, workflow.subject, account=ana_sign_in, due=due)

    await app_registry.get("sort_inboxes").on_startup()

    await wait_for_the_timer(workflow.kind, row.id, due)
    [run] = await list_ended_runs(runtime, workflow.kind, row.id)
    assert (run.state, run.account_id) == (RunState.FINISHED, ana.id)


async def test_a_write_that_rolls_back_sets_no_timer(runtime, box, writer):
    contender = await add_contender(runtime, "getdruks/timed-rollback", profile="Tools")
    plan = get_workflow("watch_contenders.plan_contender")
    kept, rolled_back = soon(60), soon(61)
    # The second step writes the time first, then fails on the key twice, in one
    # transaction.
    box.script = AsyncMock(
        side_effect=[
            printing({"due": kept.isoformat()}),
            printing(
                {
                    "due": rolled_back.isoformat(),
                    "reminders": [{"note": "call"}, {"note": "call"}],
                }
            ),
        ]
    )

    ended = [
        await wait_for_the_end(
            runtime.engine, await plan.start(subject=contender, account_id=writer.id)
        )
        for _ in range(2)
    ]

    assert [run.state for run in ended] == [RunState.FINISHED, RunState.FAILED]
    assert [await has_timer(REMIND, contender.id, time) for time in (kept, rolled_back)] == [
        True,
        False,
    ]


SCORE = "follow_teams.score_team"
COMPARE = "follow_teams.compare_team"


async def add_team(runtime, name, **fields):
    return await add_row(runtime.engine, get_workflow(SCORE).subject, name=name, **fields)


async def list_team_runs(runtime, kind, team):
    """The runs of the workflow ``kind`` on ``team``, each once it ended."""
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(session, team.subject_type, str(team.id), kind=kind)
    return [await wait_for_the_end(runtime.engine, run.id) for run in runs]


async def list_caused_runs(runtime, kind, cause):
    """The runs of the workflow ``kind`` that the run ``cause`` started, each once it
    ended."""
    async with get_session(runtime.engine) as session:
        run_ids = await session.scalars(
            select(Run.id).where(Run.kind == kind, Run.caused_by == cause)
        )
        run_ids = run_ids.all()
    return [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]


def list_stdins(box, script):
    """What each call of the script ``script`` read on stdin."""
    return [
        json.loads(call.kwargs["stdin"])
        for call in box.script.await_args_list
        if call.args[0][2] == script
    ]


async def test_a_finished_run_starts_its_listener_on_its_row_with_its_values_by_name(runtime, box):
    answering_scripts(box, rate={"score": 7, "coach": "New"})
    team = await add_team(runtime, "finish-values", coach="Old")

    run_id = await get_workflow(SCORE).start({"title": "In"}, subject=team)

    finished = await wait_for_the_end(runtime.engine, run_id)
    [compare] = await list_team_runs(runtime, COMPARE, team)
    assert (finished.state, compare.state) == (RunState.FINISHED, RunState.FINISHED)
    assert (compare.caused_by, compare.account_id) == (run_id, finished.account_id)
    # The run read 'coach' from the row, which the step wrote after the finished run read it.
    [read] = list_stdins(box, "compare")
    assert {name: read["workflow"][name] for name in ("title", "score", "coach", "grade")} == {
        "title": "In",
        "score": 7,
        "coach": "New",
        "grade": None,
    }
    assert finished.caused_by is None


async def test_a_finished_workflow_file_starts_listeners_with_no_row_and_a_retry_keeps_the_cause(
    runtime, box
):
    filed = []

    async def script(command, **kwargs):
        if command[2] == "file":
            filed.append(kwargs["stdin"])
            # The first run of the listener Workflow file fails, and its retry ends well.
            return subprocess.CompletedProcess([], len(filed) == 1, stdout="{}", stderr="")
        return printing({"findings": "Two"} if command[2] == "scan" else {})

    box.script = AsyncMock(side_effect=script)

    scan_id = await get_workflow("scan-all-teams").start(subject=None)

    await wait_for_the_end(runtime.engine, scan_id)
    [report] = await list_caused_runs(runtime, "follow_teams.report_scans", scan_id)
    [filing] = await list_caused_runs(runtime, "file-scan-report", scan_id)
    assert (report.state, filing.state) == (RunState.FINISHED, RunState.FAILED)
    assert [read["workflow"]["findings"] for read in list_stdins(box, "report")] == ["Two"]
    api = FastAPI()
    api.include_router(runs_api.router)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)
    async with asgi_client(api) as client:
        shown = await client.get(f"/api/runs/{filing.id}")
        retried = await client.post(f"/api/runs/{filing.id}/retry")
    assert (shown.json()["subject"], shown.json()["run"]["causedBy"]) == (None, scan_id)
    retry = await wait_for_the_end(runtime.engine, retried.json()["run"])
    assert (retry.state, retry.caused_by) == (RunState.FINISHED, scan_id)


RATE = "follow_teams.rate_team"


async def test_a_uses_step_calls_a_workflow_file_and_a_later_step_reads_its_outputs(runtime, box):
    answering_scripts(box, judge={"rating": 8})
    team = await add_team(runtime, "call-rated")

    run_id = await get_workflow(RATE).start(subject=team)

    caller = await wait_for_the_end(runtime.engine, run_id)
    [called] = await list_caused_runs(runtime, "rate-a-team", run_id)
    assert (caller.state, caller.failure) == (RunState.FINISHED, None)
    assert (called.state, called.account_id) == (RunState.FINISHED, caller.account_id)
    # The Workflow file reads its input from the row of the caller.
    assert [read["workflow"]["name"] for read in list_stdins(box, "judge")] == ["call-rated"]
    assert [read["workflow"]["rating"] for read in list_stdins(box, "tell")] == [8]


async def test_a_called_workflow_that_fails_fails_its_caller_and_a_retry_calls_it_again(
    runtime, box
):
    judged = []

    async def script(command, **kwargs):
        if command[2] == "judge":
            judged.append(kwargs["stdin"])
            # The first run of the Workflow file fails, and the next one ends well.
            return subprocess.CompletedProcess(
                [], len(judged) == 1, stdout='{"rating": 8}', stderr=""
            )
        return printing({})

    box.script = AsyncMock(side_effect=script)
    team = await add_team(runtime, "call-failed")

    run_id = await get_workflow(RATE).start(subject=team)

    failed = await wait_for_the_end(runtime.engine, run_id)
    [called] = await list_caused_runs(runtime, "rate-a-team", run_id)
    assert (failed.state, called.state) == (RunState.FAILED, RunState.FAILED)
    assert failed.failure.startswith(
        "The step 'rate' of the workflow 'follow_teams.rate_team' did not finish, because "
        f"the run {called.id} of the workflow 'rate-a-team' failed: "
    )
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)
    [again] = await list_caused_runs(runtime, "rate-a-team", retry_id)
    assert (retry.state, again.state) == (RunState.FINISHED, RunState.FINISHED)


async def test_a_run_that_a_person_stops_at_an_ask_starts_nothing(runtime, box):
    answering_scripts(box, rate={"score": 7})
    team = await add_team(runtime, "finish-stop")

    run_id = await get_workflow(SCORE).start({"brief": "Go on?"}, subject=team)
    await wait_for_the_state(runtime.engine, run_id, RunState.PARKED)
    await answer_the_ask(runtime.engine, run_id, "stop", {})

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert await list_team_runs(runtime, COMPARE, team) == []


async def test_a_listener_with_an_empty_need_gets_no_run_and_one_feed_line(runtime, box):
    answering_scripts(box)
    team = await add_team(runtime, "finish-need")

    run_id = await get_workflow(SCORE).start(subject=team)

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert await list_not_started_lines(runtime, run_id) == ["compare_team: empty needs score"]
    assert await list_team_runs(runtime, COMPARE, team) == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            {"grade": "A"},
            "compare_team: grade.int: Input should be a valid integer, unable to parse string as "
            "an integer; grade.float: Input should be a valid number, unable to parse string as "
            "a number",
        ),
        (
            {"opponent": "nobody"},
            "compare_team: 'opponent' gives the key 'nobody', and it names no row of 'Squad'. "
            "Give the key of one row.",
        ),
    ],
)
async def test_a_value_that_does_not_fit_the_listener_starts_nothing_and_gives_one_feed_line(
    runtime, box, answer, reason
):
    answering_scripts(box, rate={"score": 7} | answer)
    team = await add_team(runtime, f"finish-{next(iter(answer))}")

    run_id = await get_workflow(SCORE).start(subject=team)

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert await list_not_started_lines(runtime, run_id) == [reason]
    assert await list_team_runs(runtime, COMPARE, team) == []


async def test_a_replay_of_a_finished_run_starts_its_listener_not_again(runtime, box):
    answering_scripts(box, rate={"score": 7})
    team = await add_team(runtime, "finish-replay")
    run_id = await get_workflow(SCORE).start(subject=team)
    await wait_for_the_end(runtime.engine, run_id)
    await list_team_runs(runtime, COMPARE, team)

    # A fork from past the last step runs the body again on its recorded steps, as a
    # recovery after a restart does.
    replayed = await DBOS.fork_workflow_async(run_id, 1000)
    await replayed.get_result()

    assert len(await list_team_runs(runtime, COMPARE, team)) == 1


@pytest.mark.parametrize(("depth", "state"), [(9, RunState.FINISHED), (10, RunState.FAILED)])
async def test_a_run_of_a_file_with_more_than_10_runs_above_it_fails_before_its_first_step(
    runtime, box, depth, state
):
    box.script = AsyncMock(side_effect=[printing({"note": "Hop"}), printing({"stars": 12})])
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo=f"getdruks/hop-{depth}")

    await runtime.relay.start(subject=None, depth=depth, peer_id=peer.id)

    deadline = asyncio.get_event_loop().time() + 30
    runs = []
    while not runs and asyncio.get_event_loop().time() < deadline:
        async with get_session(runtime.engine) as session:
            runs = await Run.list_for_subject(
                session, peer.subject_type, str(peer.id), kind=runtime.workflow.kind
            )
        await asyncio.sleep(0.1)
    run = await wait_for_the_end(runtime.engine, runs[0].id)
    table = runtime.workflow.subject.__table__
    async with get_session(runtime.engine) as session:
        assert await (await session.get(Run, run.id)).get_hops() == depth + 1
        stars = await session.scalar(select(table.c.stars).where(table.c.id == peer.id))
    assert run.state == state
    if state == RunState.FAILED:
        assert "the limit is 10" in run.failure
        assert stars is None


PUBLISH = "hear_pushes.publish_site"
MIRROR = "hear_pushes.mirror_site"
NOTE = "hear_pushes.note_push"


async def add_site(runtime, repo, **fields):
    return await add_row(runtime.engine, get_workflow(PUBLISH).subject, repo=repo, **fields)


async def deliver(event, *, person=None, key=None, fail=None, path="file-pushes", **facts):
    """Deliver the event ``event`` with ``facts`` to the webhook ``Pushes``, or the one of
    ``path``, as the GitHub user ``person``, with the delivery key ``key`` or a new one.
    ``fail`` names the error that the webhook raises after it published the event."""
    api = FastAPI()
    api.include_router(webhooks_router)
    async with asgi_client(api) as client:
        return await client.post(
            f"/_external/github/{path}/",
            json={
                "event": event,
                "facts": facts,
                "person": person,
                "key": key or str(uuid4()),
                "fail": fail,
            },
        )


def push(repo, *, to_default_branch=True, branch="main", paths=("index.html",)):
    return {
        "repo": repo,
        "to_default_branch": to_default_branch,
        "payload": {"paths": list(paths), "branch": branch},
    }


async def list_run_ids(runtime, kind):
    async with get_session(runtime.engine) as session:
        return set((await session.scalars(select(Run.id).where(Run.kind == kind))).all())


async def list_new_runs(runtime, kind, before):
    """The runs of the workflow ``kind`` whose ids are not in ``before``, oldest first,
    each once it ended."""
    async with get_session(runtime.engine) as session:
        run_ids = await session.scalars(
            select(Run.id).where(Run.kind == kind, Run.id.not_in(before)).order_by(Run.id)
        )
        run_ids = run_ids.all()
    return [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]


async def list_row_lines(runtime, row):
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext)
            .where(
                Event.type == "workflow.not_started",
                Event.subject_type == row.subject_type,
                Event.subject_id == str(row.id),
            )
            .order_by(Event.id)
        )
        return lines.all()


async def link_github_user(runtime, username, user_id):
    """An account whose GitHub sign-in is the GitHub user ``user_id``."""
    async with session_scope(runtime.engine) as session:
        account = await Account.get_or_create(session, username)
        await VaultSecret.connect(
            session,
            audience=Audience.mcp("github"),
            account_id=account.id,
            refresh_token="token",
            scopes=[],
            identity={"authority": "https://github.com", "subject": user_id},
            identity_status=IdentityStatus.RESOLVED,
        )
    return account


async def test_a_push_starts_the_workflow_on_the_row_of_its_key_and_one_with_no_row_as_the_person(
    runtime, box
):
    answering_scripts(box)
    ana = await link_github_user(runtime, "ana@example.com", "ana-gh")
    site = await add_site(runtime, "acme/push", branch="dev", note="ready")
    notes = await list_run_ids(runtime, NOTE)

    delivered = await deliver("site.pushed", person="ana-gh", **push("acme/push"))

    assert delivered.status_code == 200
    [published] = await list_team_runs(runtime, PUBLISH, site)
    [noted] = await list_new_runs(runtime, NOTE, notes)
    assert [run.state for run in (published, noted)] == [RunState.FINISHED] * 2
    assert (published.account_id, noted.account_id) == (ana.id, ana.id)
    assert (published.caused_by, noted.caused_by) == (None, None)
    # 'branch' is a field of Site, so the run reads it from the row, and the push writes
    # nothing to the row.
    [read] = list_stdins(box, "publish")
    assert (read["workflow"]["branch"], read["workflow"]["paths"]) == ("dev", ["index.html"])
    [noted_read] = list_stdins(box, "note")
    assert (noted_read["workflow"]["repo"], noted_read["workflow"]["paths"]) == (
        "acme/push",
        ["index.html"],
    )
    async with get_session(runtime.engine) as session:
        sites = type(site).__table__
        assert await session.scalar(select(sites.c.branch).where(sites.c.id == site.id)) == "dev"


async def test_a_filter_on_a_top_field_and_one_on_the_payload_each_stop_another_value(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/filters", note="ready")
    notes = await list_run_ids(runtime, NOTE)

    # 'publish_site' filters on the top field 'to_default_branch', and 'note_push' on the
    # field 'branch' of the payload.
    await deliver("site.pushed", **push("acme/filters", to_default_branch=False))
    [noted] = await list_new_runs(runtime, NOTE, notes)
    await deliver("site.pushed", **push("acme/filters", branch="dev"))

    [published] = await list_team_runs(runtime, PUBLISH, site)
    assert (noted.state, published.state) == (RunState.FINISHED, RunState.FINISHED)
    assert await list_new_runs(runtime, NOTE, notes | {noted.id}) == []


async def test_druks_drops_a_fork_a_bot_and_a_person_who_cannot_write_for_each_workflow(
    runtime, box
):
    answering_scripts(box)
    notes = await list_run_ids(runtime, NOTE)
    allowed = {"repo": "acme/drops", "is_fork": False, "author_is_bot": False}

    for dropped in ({"is_fork": True}, {"author_is_bot": True}, {"author_can_write": False}):
        await deliver("site.forked", **{**allowed, "author_can_write": True, **dropped})
    await deliver("site.forked", **allowed, author_can_write=True)

    [noted] = await list_new_runs(runtime, NOTE, notes)
    assert noted.state == RunState.FINISHED


async def test_a_key_of_no_row_starts_nothing_and_one_that_two_listed_rows_share_starts_each(
    runtime, box
):
    answering_scripts(box)
    mirror_model = sys.modules[get_workflow(MIRROR).__module__].Mirror
    owners = [await add_site(runtime, f"acme/owner-{number}") for number in (1, 2)]
    mirrors = [
        await add_row(runtime.engine, mirror_model, repo="acme/listed", _site_id=owner.id)
        for owner in owners
    ]
    events = await list_row_lines(runtime, owners[0])

    await deliver("site.pushed", **push("acme/nowhere"))
    await deliver("site.pushed", **push("acme/listed"))

    for mirror in mirrors:
        [run] = await list_team_runs(runtime, MIRROR, mirror)
        assert run.state == RunState.FINISHED
    assert await list_row_lines(runtime, owners[0]) == events


async def test_an_empty_need_a_value_that_does_not_fit_and_a_refused_account_are_lines(
    runtime, box, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=steps.__name__)
    answering_scripts(box)
    site = await add_site(runtime, "acme/skips")
    sites = type(site).__table__
    notes = await list_run_ids(runtime, NOTE)

    needing = await deliver("site.pushed", **push("acme/skips"))
    # The other workflow of the event still starts.
    [noted] = await list_new_runs(runtime, NOTE, notes)
    async with get_session(runtime.engine) as session:
        await session.execute(update(sites).where(sites.c.id == site.id).values(note="ready"))
        await session.commit()
    not_fitting = await deliver(
        "site.pushed", **push("acme/skips") | {"payload": {"paths": "index.html", "branch": "main"}}
    )

    async def exists_for_app(cls, session, app):
        return True

    monkeypatch.setattr(Team, "exists_for_app", classmethod(exists_for_app))
    refused = await deliver("site.pushed", person="cy-gh", **push("acme/skips"))

    assert [each.status_code for each in (needing, not_fitting, refused)] == [200] * 3
    assert noted.state == RunState.FINISHED
    assert await list_team_runs(runtime, PUBLISH, site) == []
    lines = await list_row_lines(runtime, site)
    assert lines[0] == f"publish_site on row {site.id}: empty needs note"
    assert lines[1].startswith(f"publish_site on row {site.id}: paths")
    assert lines[2].startswith(
        f"publish_site on row {site.id}: A person with no account cannot use the app hear_pushes"
    )
    assert len(lines) == 3
    logged = [record.getMessage() for record in caplog.records if record.name == steps.__name__]
    assert [line.split(":")[0] for line in logged] == [
        "The event site.pushed did not start note_push"
    ] * 2


async def test_a_delivery_with_no_person_starts_the_run_as_the_default_account(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/no-person", note="ready")

    await deliver("site.pushed", **push("acme/no-person"))

    [run] = await list_team_runs(runtime, PUBLISH, site)
    assert run.account.username == "op@example.com"


async def test_a_subscriber_that_raises_rolls_the_starts_back(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/rollback", note="ready")

    # The webhook raises after every subscriber of the event ran.
    with pytest.raises(RuntimeError):
        await deliver("site.pushed", fail="error", **push("acme/rollback"))
    refused = await deliver("site.pushed", fail="refused", **push("acme/rollback"))
    await deliver("site.pushed", **push("acme/rollback"))

    assert refused.json() == {"accepted": False, "refused": True}
    [run] = await list_team_runs(runtime, PUBLISH, site)
    assert run.state == RunState.FINISHED


async def test_the_same_delivery_twice_starts_one_run(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/twice", note="ready")
    key = str(uuid4())

    for _ in range(2):
        await deliver("site.pushed", key=key, **push("acme/twice"))

    [run] = await list_team_runs(runtime, PUBLISH, site)
    assert run.state == RunState.FINISHED


async def wait_for_the_replace(run_id):
    """Wait until the task that cancels the runs waiting before ``run_id`` ended."""
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        status = await DBOS.get_workflow_status_async(f"{REPLACE_WAITING_WORKFLOW}:{run_id}")
        if status and status.status == "SUCCESS":
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"The replace task of {run_id} did not end.")


async def has_a_replace(run_id):
    return bool(await DBOS.get_workflow_status_async(f"{REPLACE_WAITING_WORKFLOW}:{run_id}"))


def holding_publish(box):
    """The script ``publish`` waits for the returned event, and each other script ends
    well."""
    release = asyncio.Event()

    async def script(command, **kwargs):
        if command[2] == "publish":
            await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    return release


async def test_pushes_on_a_row_with_a_going_run_each_wait_and_a_later_start_replaces_none(
    runtime, box
):
    workflow = get_workflow(PUBLISH)
    release = holding_publish(box)
    site = await add_site(runtime, "acme/line", note="ready")
    going_id = await workflow.start(subject=site)
    await wait_for_the_state(runtime.engine, going_id, RunState.RUNNING)

    for _ in range(3):
        await deliver("site.pushed", **push("acme/line"))
    later_id = await workflow.start(subject=site)
    await wait_for_the_replace(later_id)

    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, site.subject_type, str(site.id), kind=workflow.kind
        )
    assert [run.state for run in sorted(runs, key=lambda run: run.id)] == [
        RunState.RUNNING,
        *[RunState.SCHEDULED] * 4,
    ]
    assert later_id in {run.id for run in runs}
    pushed = {run.id for run in runs} - {going_id, later_id}
    assert [await has_a_replace(run_id) for run_id in pushed] == [False] * 3
    release.set()
    ended = [await wait_for_the_end(runtime.engine, run.id) for run in runs]
    assert [run.state for run in ended] == [RunState.FINISHED] * 5


async def test_a_push_replaces_no_waiting_run_and_a_later_start_does_not_replace_its_retry(
    runtime, box
):
    workflow = get_workflow(PUBLISH)
    release = asyncio.Event()
    failures = iter([True])

    async def script(command, **kwargs):
        if command[2] == "publish":
            if next(failures, False):
                return subprocess.CompletedProcess([], 1, stdout="", stderr="")
            await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    site = await add_site(runtime, "acme/retry-turn", note="ready")
    await deliver("site.pushed", **push("acme/retry-turn"))
    [failed] = await list_team_runs(runtime, PUBLISH, site)
    going_id = await workflow.start(subject=site)
    await wait_for_the_state(runtime.engine, going_id, RunState.RUNNING)
    waiting_id = await workflow.start(subject=site)

    await deliver("site.pushed", **push("acme/retry-turn"))
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, failed.id)).retry()
    later_id = await workflow.start(subject=site)
    await wait_for_the_replace(later_id)

    release.set()
    ended = {run.id: run.state for run in await list_team_runs(runtime, PUBLISH, site)}
    # A push queues no replace task, so it cancels no waiting run, and the later start
    # replaced the run of the first start only.
    pushed = set(ended) - {failed.id, going_id, waiting_id, retry_id, later_id}
    assert [await has_a_replace(run_id) for run_id in (*pushed, retry_id)] == [False] * 2
    assert ended.pop(waiting_id) == RunState.CANCELLED
    assert ended.pop(failed.id) == RunState.FAILED
    assert {ended[run_id] for run_id in (going_id, retry_id, later_id)} == {RunState.FINISHED}
    assert sorted(ended.values()) == [RunState.FINISHED] * 4


TRIAGE = "save_issues.triage_issue"
SUM_UP = "save_issues.sum_up_issue"
NOTE_ISSUE = "save_issues.note_issue"
REMIND_ISSUE = "save_issues.remind_issue"
# A time far ahead, so that its timer never runs in a test.
FAR = datetime(2100, 1, 1, tzinfo=UTC)


async def get_saved(runtime, model, url):
    """The row of ``model`` with the key ``url``, by the name of each field, or None."""
    table = model.__table__
    async with get_session(runtime.engine) as session:
        rows = await session.execute(select(table).where(table.c.url == url))
        return rows.mappings().one_or_none()


def get_issue_model():
    return get_workflow(TRIAGE).subject


def get_board_model():
    return sys.modules[get_issue_model().__module__].Board


def get_entry_model():
    return sys.modules["druks_manifest_log_issues.manifest"].Entry


async def get_issue(runtime, url):
    table = get_issue_model().__table__
    async with get_session(runtime.engine) as session:
        return await session.scalar(select(get_issue_model()).where(table.c.url == url))


def edit(url, **facts):
    """Each field of the issue ``url`` as the webhook ``Edits`` publishes it, with
    ``facts``. ``notes`` lists a record, so it takes nothing from the event."""
    issue = {"title": "T", "brief": "b", "labels": [], "due": None, "count": None, "closed": None}
    return {
        "path": "issue-edits",
        "url": url,
        **issue,
        "board": None,
        "notes": [],
        "seen": [],
        **facts,
    }


async def test_a_new_key_adds_the_row_and_starts_each_add_workflow_and_then_the_event_workflow(
    runtime, box
):
    answering_scripts(box)
    bo = await link_github_user(runtime, "bo@example.com", "bo-gh")
    url = "https://issues/new"

    delivered = await deliver(
        "issue.saved", person="bo-gh", url=url, title="Crash", payload={"brief": "Look at it"}
    )

    assert delivered.status_code == 200
    saved = await get_saved(runtime, get_issue_model(), url)
    assert (saved["title"], saved["labels"], saved["stage"]) == ("Crash", None, None)
    issue = await get_issue(runtime, url)
    [triaged] = await list_team_runs(runtime, TRIAGE, issue)
    [noted] = await list_team_runs(runtime, NOTE_ISSUE, issue)
    assert (triaged.state, noted.state) == (RunState.FINISHED, RunState.FINISHED)
    assert (triaged.account_id, noted.account_id) == (bo.id, bo.id)
    [read] = list_stdins(box, "triage")
    assert read["workflow"]["brief"] == "Look at it"
    # An add is no change of the new row.
    assert await list_team_runs(runtime, SUM_UP, issue) == []
    # A file with no workflow saves the row too.
    assert (await get_saved(runtime, get_entry_model(), url))["title"] == "Crash"


async def test_a_known_key_writes_the_values_that_differ_and_starts_the_change_workflows(
    runtime, box
):
    answering_scripts(box)
    di = await link_github_user(runtime, "di@example.com", "di-gh")
    url = "https://issues/known"
    times = {"due": FAR.isoformat(), "seen": [FAR.isoformat()]}
    await deliver("issue.saved", **edit(url, title="A", **times))
    issue = await get_issue(runtime, url)

    await deliver("issue.saved", person="di-gh", **edit(url, title="B", **times))
    [summed] = await list_team_runs(runtime, SUM_UP, issue)
    # The same times: with no offset, which is UTC, and in another time zone.
    in_kolkata = FAR.astimezone(ZoneInfo("Asia/Kolkata")).isoformat()
    await deliver(
        "issue.saved", **edit(url, title="B", due="2100-01-01T00:00:00", seen=[in_kolkata])
    )

    assert (summed.state, summed.account_id) == (RunState.FINISHED, di.id)
    assert [run.id for run in await list_team_runs(runtime, SUM_UP, issue)] == [summed.id]
    saved = await get_saved(runtime, get_issue_model(), url)
    assert (saved["title"], saved["due"], saved["seen"]) == ("B", FAR, [FAR])
    assert len(await list_team_runs(runtime, TRIAGE, issue)) == 1


async def test_a_name_that_the_delivery_lacks_keeps_its_field_and_an_empty_value_is_written(
    runtime, box
):
    answering_scripts(box)
    url = "https://issues/empty"
    in_kolkata = FAR.astimezone(ZoneInfo("Asia/Kolkata")).isoformat()
    full = {
        "labels": ["a"],
        "count": 3,
        "closed": True,
        "due": FAR.isoformat(),
        "seen": [in_kolkata],
    }
    await deliver("issue.saved", **edit(url, **full))

    # ``Pushes`` gives no labels, count, closed or due.
    await deliver("issue.saved", url=url, title="", brief="b")
    kept = await get_saved(runtime, get_issue_model(), url)
    await deliver(
        "issue.saved", **edit(url, title=None, labels=[], count=0, closed=False, due=None)
    )
    emptied = await get_saved(runtime, get_issue_model(), url)

    assert kept["title"] == ""
    assert (kept["labels"], kept["count"], kept["closed"], kept["due"]) == (["a"], 3, True, FAR)
    assert [time.isoformat() for time in kept["seen"]] == [FAR.isoformat()]
    assert (emptied["title"], emptied["labels"], emptied["count"], emptied["closed"]) == (
        None,
        [],
        0,
        False,
    )
    assert emptied["due"] is None
    issue = await get_issue(runtime, url)
    assert await list_team_runs(runtime, SUM_UP, issue) == []
    assert (
        await list_row_lines(runtime, issue)
        == [f"sum_up_issue on row {issue.id}: empty needs title"] * 2
    )


async def test_a_filter_that_does_not_match_and_each_dropped_kind_save_nothing(runtime, box):
    answering_scripts(box)
    filed = {
        "kind": "bug",
        "brief": "b",
        "board": None,
        "is_fork": False,
        "author_is_bot": False,
        "author_can_write": True,
    }

    await deliver("issue.filed", url="https://issues/question", **filed | {"kind": "question"})
    for number, dropped in enumerate(
        ({"is_fork": True}, {"author_is_bot": True}, {"author_can_write": False})
    ):
        await deliver("issue.filed", url=f"https://issues/dropped-{number}", **filed | dropped)
    board = await add_row(runtime.engine, get_board_model(), board="filed")
    await deliver("issue.filed", url="https://issues/filed", **filed | {"board": "filed"})

    urls = ["https://issues/question", *(f"https://issues/dropped-{n}" for n in range(3))]
    assert [await get_issue(runtime, url) for url in urls] == [None] * 4
    assert (await get_saved(runtime, get_issue_model(), "https://issues/filed"))[
        "board"
    ] == board.id


async def test_a_key_or_a_value_that_does_not_fit_saves_nothing_and_gives_a_log_line(
    runtime, box, caplog
):
    caplog.set_level(logging.INFO, logger=steps.__name__)
    answering_scripts(box)
    long_url = "https://issues/long"
    link_url = "https://issues/no-board"
    filed = {"kind": "bug", "brief": "b", "is_fork": False, "author_is_bot": False}

    answers = [
        await deliver("issue.saved", url="", title="T", brief="b"),
        await deliver("issue.saved", url=5, title="T", brief="b"),
        await deliver("issue.saved", url=long_url, title="T" * 21, brief="b"),
        await deliver("issue.filed", url=link_url, board="nowhere", author_can_write=True, **filed),
    ]

    assert [answer.status_code for answer in answers] == [200] * 4
    assert (await get_issue(runtime, long_url), await get_issue(runtime, link_url)) == (None, None)
    # The other record of the event is still saved.
    assert await get_saved(runtime, get_entry_model(), long_url)
    logged = sorted(
        record.getMessage() for record in caplog.records if "saved no" in record.getMessage()
    )
    assert logged == [
        "The event issue.filed saved no Issue: 'board' gives the key 'nowhere', and it names "
        "no row of 'Board'. Give the key of one row.",
        "The event issue.saved saved no Entry: its key 'url' is empty.",
        "The event issue.saved saved no Entry: url: Input should be a valid string",
        "The event issue.saved saved no Issue: its key 'url' is empty.",
        "The event issue.saved saved no Issue: title: String should have at most 20 characters",
        "The event issue.saved saved no Issue: url: Input should be a valid string",
    ]


async def test_an_add_workflow_with_an_empty_need_gets_a_feed_line_and_the_row_stays(runtime, box):
    answering_scripts(box)
    url = "https://issues/no-title"

    await deliver("issue.saved", url=url, title=None, brief="b")

    issue = await get_issue(runtime, url)
    assert await list_team_runs(runtime, TRIAGE, issue) == []
    assert await list_row_lines(runtime, issue) == [
        f"triage_issue on row {issue.id}: empty needs title"
    ]
    [noted] = await list_team_runs(runtime, NOTE_ISSUE, issue)
    assert noted.state == RunState.FINISHED


async def test_a_subscriber_that_raises_rolls_the_save_and_its_runs_back(runtime, box):
    answering_scripts(box)
    url = "https://issues/rollback"

    with pytest.raises(RuntimeError):
        await deliver("issue.saved", fail="error", url=url, title="T", brief="b")
    await deliver("issue.saved", fail="refused", url=url, title="T", brief="b")
    rolled_back = await get_issue(runtime, url)
    await deliver("issue.saved", url=url, title="T", brief="b")

    assert rolled_back is None
    issue = await get_issue(runtime, url)
    [triaged] = await list_team_runs(runtime, TRIAGE, issue)
    assert triaged.state == RunState.FINISHED


async def test_a_time_that_an_event_writes_sets_the_timer(runtime, box):
    answering_scripts(box)
    url = "https://issues/due"

    await deliver("issue.saved", **edit(url, due=FAR.isoformat()))

    assert await has_timer(REMIND_ISSUE, (await get_issue(runtime, url)).id, FAR)


@pytest.fixture
async def sites(runtime, monkeypatch):
    """The workflow ``review_site`` on a record with no row yet, and the head of each
    repository, which a test moves. A head that is a number is the status of GitHub's
    error. Each read of a head at GitHub is in ``sites.reads``."""
    workflow = get_workflow("review_sites.review_site")
    async with get_session(runtime.engine) as session:
        await session.execute(delete(workflow.subject.__table__))
        await session.commit()
    heads = {}
    reads = []

    async def get_public_head_commit(repo):
        reads.append(repo)
        head = heads[repo]
        if isinstance(head, int):
            raise answer_head(repo, head)
        return head

    monkeypatch.setattr("druks.core.apis.github.get_public_head_commit", get_public_head_commit)
    return SimpleNamespace(workflow=workflow, heads=heads, reads=reads)


async def add_reviewed_site(runtime, sites, repo, head):
    sites.heads[repo] = head
    return await add_row(runtime.engine, sites.workflow.subject, repo=repo)


async def tick_and_finish(runtime, sites):
    """Fire a tick, and wait for the end of each run that it started."""
    result = await tick(sites.workflow.kind)
    for entry in result["started"]:
        await wait_for_the_end(runtime.engine, entry["run"])
    return result


def blocking(box) -> asyncio.Event:
    """Make each script of ``box`` wait for the event that this gives."""
    release = asyncio.Event()

    async def script(command, **kwargs):
        await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    return release


async def test_a_tick_starts_a_row_only_when_its_repository_has_a_new_commit(runtime, box, sites):
    box.script = AsyncMock(return_value=printing({}))
    site = await add_reviewed_site(runtime, sites, "acme/site", "a1b2c3")

    first = await tick_and_finish(runtime, sites)
    second = await tick_and_finish(runtime, sites)
    sites.heads["acme/site"] = "d4e5f6"
    third = await tick_and_finish(runtime, sites)

    assert [entry["id"] for entry in first["started"]] == [site.id]
    assert (second["started"], second["up_to_date"]) == (
        [],
        [{"id": site.id, "key": "acme/site", "commit": "a1b2c3"}],
    )
    assert ([entry["id"] for entry in third["started"]], third["up_to_date"]) == ([site.id], [])
    # The first tick finds no run, so it reads no head: the pins of two runs, two ticks.
    assert sites.reads == ["acme/site"] * 4


async def test_a_tick_passes_over_a_failed_run_and_counts_a_stopped_one(runtime, box, sites):
    site = await add_reviewed_site(runtime, sites, "acme/site", "a1b2c3")
    box.script = AsyncMock(return_value=printing({}))
    await tick_and_finish(runtime, sites)
    sites.heads["acme/site"] = "d4e5f6"
    box.script = AsyncMock(return_value=subprocess.CompletedProcess([], 1, stdout="", stderr=""))
    [failed] = (await tick_and_finish(runtime, sites))["started"]

    release = blocking(box)
    [again] = (await tick(sites.workflow.kind))["started"]
    # The run pinned before its box step.
    while not box.script.await_count:
        await asyncio.sleep(0.05)
    async with get_session(runtime.engine) as session:
        row = await session.get(sites.workflow.subject, site.id)
    await sites.workflow.cancel(row)
    stopped = await wait_for_the_end(runtime.engine, again["run"])
    after_stop = await tick(sites.workflow.kind)
    release.set()

    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, failed["run"])).state == RunState.FAILED
    assert stopped.state == RunState.CANCELLED
    assert (after_stop["started"], after_stop["up_to_date"]) == (
        [],
        [{"id": site.id, "key": "acme/site", "commit": "d4e5f6"}],
    )


async def test_a_tick_starts_no_second_run_behind_a_run_that_covers_the_head(runtime, box, sites):
    release = blocking(box)
    site = await add_reviewed_site(runtime, sites, "acme/site", "a1b2c3")
    going_id = await sites.workflow.start(subject=site)
    await wait_for_the_state(runtime.engine, going_id, RunState.RUNNING)
    while not box.script.await_count:
        await asyncio.sleep(0.05)

    pinned = await tick(sites.workflow.kind)
    await sites.workflow.start(subject=site)
    reads = len(sites.reads)
    behind_waiting = await tick(sites.workflow.kind)
    reads_behind_waiting = len(sites.reads) - reads
    await sites.workflow.cancel(site)
    sites.heads["acme/site"] = "d4e5f6"
    release.set()
    await wait_for_the_end(runtime.engine, going_id)
    moved = await tick_and_finish(runtime, sites)

    assert pinned["up_to_date"] == [{"id": site.id, "key": "acme/site", "commit": "a1b2c3"}]
    # The waiting run pins the newest commit when it runs, so the tick reads no head.
    assert behind_waiting["up_to_date"] == [{"id": site.id, "key": "acme/site", "commit": None}]
    assert reads_behind_waiting == 0
    assert [entry["id"] for entry in moved["started"]] == [site.id]


async def test_a_tick_starts_a_row_whose_repository_changed_since_its_run(runtime, box, sites):
    box.script = AsyncMock(return_value=printing({}))
    site = await add_reviewed_site(runtime, sites, "acme/site", "a1b2c3")
    sites.heads["acme/web"] = "a1b2c3"
    await tick_and_finish(runtime, sites)
    table = sites.workflow.subject.__table__
    async with get_session(runtime.engine) as session:
        await session.execute(update(table).where(table.c.id == site.id).values(repo="acme/web"))
        await session.commit()

    result = await tick_and_finish(runtime, sites)

    assert [entry["id"] for entry in result["started"]] == [site.id]


async def test_a_tick_names_a_row_whose_head_it_cannot_read_and_goes_on(runtime, box, sites):
    box.script = AsyncMock(return_value=printing({}))
    gone = await add_reviewed_site(runtime, sites, "acme/gone", "a1b2c3")
    limited = await add_reviewed_site(runtime, sites, "acme/limited", "a1b2c3")
    moved = await add_reviewed_site(runtime, sites, "acme/moved", "a1b2c3")
    await tick_and_finish(runtime, sites)
    sites.heads.update({"acme/gone": 404, "acme/limited": 403, "acme/moved": "d4e5f6"})

    result = await tick_and_finish(runtime, sites)

    assert [entry["id"] for entry in result["started"]] == [moved.id]
    assert result["not_checked"] == [
        {
            "id": gone.id,
            "key": "acme/gone",
            "reason": str(RepositoryNotFoundError("acme/gone", app="")),
        },
        {
            "id": limited.id,
            "key": "acme/limited",
            "reason": "Druks could not read the head commit of the repository 'acme/limited': "
            "GitHub answered with the status 403. Start the workflow again later.",
        },
    ]


async def test_a_tick_starts_no_run_on_a_row_removed_while_it_read_the_heads(
    runtime, box, sites, monkeypatch
):
    box.script = AsyncMock(return_value=printing({}))
    await add_reviewed_site(runtime, sites, "acme/site", "a1b2c3")
    await tick_and_finish(runtime, sites)
    sites.heads["acme/site"] = "d4e5f6"
    read = steps.read_head_commit

    async def read_and_remove(repo):
        async with get_session(runtime.engine) as session:
            await session.execute(delete(sites.workflow.subject.__table__))
            await session.commit()
        return await read(repo)

    monkeypatch.setattr(steps, "read_head_commit", read_and_remove)

    result = await tick(sites.workflow.kind)

    assert (result["started"], result["not_checked"]) == ([], [])


async def read_mail(runtime, box, name, username, scopes=("mail.read",)):
    """Start the workflow ``name`` of ``read_mail`` on a new Mailbox that holds the sign-in
    of ``username``, as that account. The workflow, the account, the id of the sign-in and
    the run."""
    workflow = get_workflow(f"read_mail.{name}")
    account, sign_in = await sign_in_to(runtime, "mailhost", username, scopes)
    mailbox = await add_row(runtime.engine, workflow.subject, account=sign_in)
    box.script = AsyncMock(return_value=printing({}))
    run_id = await workflow.start({}, subject=mailbox, account_id=account.id)
    return account, sign_in, run_id


async def get_sign_in_refs(engine, run_id):
    """The vault row and the host of each sign-in that a box of the run held."""
    async with get_session(engine) as session:
        refs = await session.execute(
            select(SecretRef.secret_id, SecretRef.host)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id, SecretRef.name == "mailhost")
        )
        return refs.all()


async def test_a_run_step_gives_its_box_the_sign_in_of_the_row_under_the_slug(runtime, box):
    _, sign_in, run_id = await read_mail(runtime, box, "fetch_mail", "ana-mail@example.com")

    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [secrets] = box.secrets
    entry = secrets["mailhost"]
    assert (entry.auth_variable, entry.host) == ("MAILHOST", "api.mailhost.example")
    assert "refresh-ana-mail@example.com" not in repr(secrets)
    assert await get_sign_in_refs(runtime.engine, run_id) == [(sign_in, "api.mailhost.example")]


async def test_an_instruction_step_gives_the_box_of_its_agent_the_sign_in_of_the_row(runtime, box):
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"summary": "quiet"}, agent="read_mail.sum_up")
    )
    # The agent runs on the subscription of the account of the run.
    async with session_scope(runtime.engine):
        await connect_provider(
            AnthropicProvider,
            {"claudeAiOauth": {"accessToken": "token"}},
            provider_email="bo-mail@example.com",
        )
    _, sign_in, run_id = await read_mail(runtime, box, "sum_up_mail", "bo-mail@example.com")

    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await get_sign_in_refs(runtime.engine, run_id) == [(sign_in, "api.mailhost.example")]


async def test_a_uses_step_gives_the_box_of_its_step_file_the_sign_in_of_the_row(runtime, box):
    _, sign_in, run_id = await read_mail(runtime, box, "label_mail", "cy-mail@example.com")

    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await get_sign_in_refs(runtime.engine, run_id) == [(sign_in, "api.mailhost.example")]


async def revoke(engine, sign_in):
    async with session_scope(engine) as session:
        await (await session.get(VaultSecret, sign_in)).revoke("user")


async def test_a_revoked_sign_in_fails_the_step_before_its_box_starts(runtime, box):
    workflow = get_workflow("read_mail.fetch_mail")
    account, sign_in = await sign_in_to(runtime, "mailhost", "di-mail@example.com", ["mail.read"])
    mailbox = await add_row(runtime.engine, workflow.subject, account=sign_in)
    await revoke(runtime.engine, sign_in)

    run_id = await workflow.start({}, subject=mailbox, account_id=account.id)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'fetch' of the workflow 'read_mail.fetch_mail' did not run. The sign-in to "
        "mailhost of this row is revoked. Connect it again in Settings, then start the "
        "workflow again.",
    )
    assert box.log == []


async def test_the_sign_in_of_another_account_fails_the_step_before_its_box_starts(runtime, box):
    workflow = get_workflow("read_mail.fetch_mail")
    _, sign_in = await sign_in_to(runtime, "mailhost", "ed-mail@example.com", ["mail.read"])
    mailbox = await add_row(runtime.engine, workflow.subject, account=sign_in)
    async with session_scope(runtime.engine) as session:
        other = await Account.get_or_create(session, "fay-mail@example.com")

    run_id = await workflow.start({}, subject=mailbox, account_id=other.id)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'fetch' of the workflow 'read_mail.fetch_mail' did not run. The sign-in to "
        "mailhost of this row belongs to another person. Only the person who signed in runs a "
        "workflow with their sign-in.",
    )
    assert box.log == []


async def test_a_sign_in_without_the_scopes_of_the_field_fails_the_step(runtime, box):
    _, _, run_id = await read_mail(runtime, box, "fetch_mail", "gus-mail@example.com", scopes=())

    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'fetch' of the workflow 'read_mail.fetch_mail' did not run. The sign-in to "
        "mailhost of this row does not grant mail.read. Connect it again in Settings, then "
        "start the workflow again.",
    )
    assert box.log == []


async def test_a_sign_in_revoked_while_the_run_waits_fails_the_next_step(runtime, box):
    workflow = get_workflow("read_mail.confirm_then_fetch")
    account, sign_in = await sign_in_to(runtime, "mailhost", "hal-mail@example.com", ["mail.read"])
    mailbox = await add_row(runtime.engine, workflow.subject, account=sign_in)
    run_id = await workflow.start({"questions": ["Go?"]}, subject=mailbox, account_id=account.id)
    await wait_for_the_ask(runtime.engine, run_id)

    await revoke(runtime.engine, sign_in)
    await answer_the_ask(runtime.engine, run_id, "continue", {"0": "yes"})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'fetch' of the workflow 'read_mail.confirm_then_fetch' did not run. The "
        "sign-in to mailhost of this row is revoked. Connect it again in Settings, then start "
        "the workflow again.",
    )
    assert box.log == []


WATCH = "mailhost-watch-inbox"
TRIAGE_MAIL = "triage_mail.triage"
BOUNCES = "resend-watch-bounces"


def watching(runtime, service, script):
    """The watcher on ``service`` runs the Python ``script``."""
    (runtime.scripts / f"{service}.py").write_text(textwrap.dedent(script))


def prints(answer) -> str:
    """A script that prints ``answer`` as JSON."""
    return f"print({json.dumps(json.dumps(answer))})\n"


@pytest.fixture
async def inboxes(runtime, box, monkeypatch):
    """No row of ``Mailbag`` and no position of a watcher. A sign-in to mailhost gets the
    token ``token-<its id>``, and each step of ``triage`` ends well."""

    async def get_oauth_client(cls):
        return OauthClient(provider=cls.slug)

    async def refresh(self, session, connection, requested):
        return f"token-{connection.id}", None

    monkeypatch.setattr(
        service_registry.get("mailhost"), "get_oauth_client", classmethod(get_oauth_client)
    )
    monkeypatch.setattr(OauthClient, "_refresh", refresh)
    triage = get_workflow(TRIAGE_MAIL)
    async with get_session(runtime.engine) as session:
        await session.execute(delete(triage.subject.__table__))
        await session.execute(delete(WatcherPosition.__table__))
        await session.commit()
    answering_scripts(box)
    return triage


async def tick_runs(runtime, kind) -> list[Run]:
    """Fire one tick of the watcher ``kind``, and give each run that it started, once it
    ended."""
    result = await tick(kind)
    return [await wait_for_the_end(runtime.engine, each["run"]) for each in result["started"]]


async def get_position(runtime, secret_id, name=WATCH) -> WatcherPosition | None:
    async with get_session(runtime.engine) as session:
        return await session.get(WatcherPosition, (name, secret_id))


async def add_position(runtime, secret_id, position, run_id="seed"):
    async with get_session(runtime.engine) as session:
        session.add(
            WatcherPosition(name=WATCH, secret_id=secret_id, position=position, run_id=run_id)
        )
        await session.commit()


async def test_a_tick_polls_each_sign_in_that_a_row_holds_as_its_owner_and_keeps_its_position(
    runtime, inboxes
):
    ana, ana_sign_in = await sign_in_to(runtime, "mailhost", "ana-watch@example.com")
    ben, ben_sign_in = await sign_in_to(runtime, "mailhost", "ben-watch@example.com")
    await add_row(runtime.engine, inboxes.subject, account=ana_sign_in)
    watching(
        runtime,
        "mailhost",
        """
        import json, os, sys
        given = json.load(sys.stdin)["position"]
        seen = {"given": given, "env": sorted(os.environ), "token": os.environ["MAILHOST"]}
        print(json.dumps({"position": seen, "events": []}))
        """,
    )

    [first] = await tick_runs(runtime, WATCH)

    assert (first.state, first.account_id) == (RunState.FINISHED, ana.id)
    # Only the person who signed in sees a run on the sign-in.
    assert (first.is_hidden_from(ana.id), first.is_hidden_from(ben.id)) == (False, True)
    subject = await watchers.WatchedSignIn.get_or_none(ana_sign_in)
    assert (subject.id, subject.owner_id) == (ana_sign_in, ana.id)
    saved = await get_position(runtime, ana_sign_in)
    # Python sets LC_CTYPE itself when it starts in the C locale.
    assert set(saved.position["env"]) - {"LC_CTYPE"} == {"MAILHOST", "PATH"}
    assert (saved.position["given"], saved.position["token"], saved.run_id) == (
        None,
        f"token-{ana_sign_in}",
        first.id,
    )

    await add_row(runtime.engine, inboxes.subject, account=ben_sign_in)
    runs = await tick_runs(runtime, WATCH)

    assert sorted(run.account_id for run in runs) == sorted([ana.id, ben.id])
    assert (await get_position(runtime, ana_sign_in)).position["given"] == saved.position
    assert (await get_position(runtime, ben_sign_in)).position["given"] is None


async def test_each_item_starts_the_workflow_on_the_row_of_its_sign_in_in_order(
    runtime, box, inboxes
):
    ana, ana_sign_in = await sign_in_to(runtime, "mailhost", "ana-items@example.com")
    ben, ben_sign_in = await sign_in_to(runtime, "mailhost", "ben-items@example.com")
    ana_row = await add_row(runtime.engine, inboxes.subject, account=ana_sign_in)
    ben_row = await add_row(runtime.engine, inboxes.subject, account=ben_sign_in)
    items = [
        {"sender": "a@example.com", "name": "first"},
        {"sender": "b@example.com", "name": "second"},
    ]
    watching(runtime, "mailhost", prints({"position": "42", "events": items}))

    await tick_runs(runtime, WATCH)

    for row, owner in ((ana_row, ana), (ben_row, ben)):
        runs = await list_team_runs(runtime, TRIAGE_MAIL, row)
        assert [(run.state, run.account_id) for run in runs] == [(RunState.FINISHED, owner.id)] * 2
    read = {ana_sign_in: [], ben_sign_in: []}
    for each in list_stdins(box, "triage"):
        read[each["record"]["account"]].append(
            (each["workflow"]["sender"], each["workflow"]["name"])
        )
    # Each row takes the items of its own sign-in, in their order.
    expected = [("a@example.com", "first"), ("b@example.com", "second")]
    assert read == {ana_sign_in: expected, ben_sign_in: expected}


async def test_a_python_subscriber_alone_makes_no_sign_in_polled(runtime, inboxes):
    await sign_in_to(runtime, "mailhost", "cy-subscriber@example.com")
    watching(runtime, "mailhost", prints({"position": 1, "events": [{"subject": "Hi"}]}))

    async def take(name, **published):
        pass

    signal("mailhost.mail_received").connect(take)
    try:
        runs = await tick_runs(runtime, WATCH)
    finally:
        signal("mailhost.mail_received").disconnect(take)

    assert runs == []


async def test_a_tick_starts_no_second_run_for_a_sign_in_whose_run_still_goes(runtime, inboxes):
    _, sign_in = await sign_in_to(runtime, "mailhost", "eve-slow@example.com")
    await add_row(runtime.engine, inboxes.subject, account=sign_in)
    gate = runtime.scripts / "gate"
    gate.touch()
    watching(
        runtime,
        "mailhost",
        f"""
        import pathlib, time
        while pathlib.Path({str(gate)!r}).exists():
            time.sleep(0.05)
        """
        + prints({"position": 1, "events": []}),
    )

    [first] = (await tick(WATCH))["started"]
    await wait_for_the_state(runtime.engine, first["run"], RunState.RUNNING)
    [second] = (await tick(WATCH))["started"]
    gate.unlink()

    assert second["run"] == first["run"]
    assert (await wait_for_the_end(runtime.engine, first["run"])).state == RunState.FINISHED


async def test_a_script_that_runs_too_long_is_stopped_and_the_run_fails(
    runtime, inboxes, monkeypatch
):
    monkeypatch.setattr(watchers, "TIME_LIMIT", 1)
    _, sign_in = await sign_in_to(runtime, "mailhost", "fay-hang@example.com")
    await add_row(runtime.engine, inboxes.subject, account=sign_in)
    watching(runtime, "mailhost", "import time\ntime.sleep(30)\n")

    [run] = await tick_runs(runtime, WATCH)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The watcher '{WATCH}' ran longer than 1 seconds, so Druks stopped it.",
    )
    assert not await get_position(runtime, sign_in)


@pytest.mark.parametrize(
    ("script", "failure"),
    [
        (
            "import sys\nsys.stderr.write('down')\nsys.exit(3)\n",
            f"The watcher '{WATCH}' exited with the code 3. The end of its stderr:\ndown",
        ),
        (
            "print('mail')\n",
            f"The watcher '{WATCH}' printed an answer that does not fit: Invalid JSON",
        ),
        (
            prints({"position": 2}),
            f"The watcher '{WATCH}' printed an answer that does not fit: events: Field required",
        ),
        (
            prints({"position": 2, "events": {"sender": "a"}}),
            f"The watcher '{WATCH}' printed an answer that does not fit: events: Input should "
            "be a valid array",
        ),
        (
            prints({"position": 2, "events": [{"sender": "a"}, {"from": "b"}]}),
            f"The watcher '{WATCH}' printed an answer that does not fit: events.1.from: Extra "
            "inputs are not permitted.",
        ),
        ("print('x' * 1048577)\n", f"The watcher '{WATCH}' printed more than 1048576 bytes."),
    ],
)
async def test_a_wrong_answer_fails_the_run_keeps_the_position_and_publishes_nothing(
    runtime, inboxes, script, failure
):
    _, sign_in = await sign_in_to(runtime, "mailhost", f"gil-{uuid4()}@example.com")
    row = await add_row(runtime.engine, inboxes.subject, account=sign_in)
    await add_position(runtime, sign_in, "old")
    watching(runtime, "mailhost", script)

    [run] = await tick_runs(runtime, WATCH)

    assert run.state == RunState.FAILED
    assert run.failure.startswith(failure)
    saved = await get_position(runtime, sign_in)
    assert (saved.position, saved.run_id) == ("old", "seed")
    assert await list_team_runs(runtime, TRIAGE_MAIL, row) == []


async def test_a_revoked_sign_in_fails_its_run_gets_no_tick_and_goes_on_from_its_position(
    runtime, inboxes
):
    ana, sign_in = await sign_in_to(runtime, "mailhost", "hal-revoked@example.com")
    await add_row(runtime.engine, inboxes.subject, account=sign_in)
    await add_position(runtime, sign_in, "kept")
    watching(
        runtime,
        "mailhost",
        """
        import json, sys
        print(json.dumps({"position": json.load(sys.stdin)["position"], "events": []}))
        """,
    )
    async with session_scope(runtime.engine) as session:
        row = await session.get(VaultSecret, sign_in)
        await row.revoke()
        subject = watchers.WatchedSignIn.from_row(service_registry.get("mailhost"), row)
    started = await get_workflow(WATCH).start(subject=subject, account_id=ana.id)

    run = await wait_for_the_end(runtime.engine, started)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The watcher '{WATCH}' did not run: OAuth refresh for 'mailhost' failed: the "
        "connection is revoked; sign in again to restore it. Connect it again.",
    )
    assert await tick_runs(runtime, WATCH) == []

    async with session_scope(runtime.engine) as session:
        row = await session.get(VaultSecret, sign_in)
        await row.reconnect(refresh_token="again", scopes=[], identity=row.identity)
    [again] = await tick_runs(runtime, WATCH)

    assert again.state == RunState.FINISHED
    assert (await get_position(runtime, sign_in)).position == "kept"


async def test_a_save_writes_only_over_the_position_that_its_run_read(runtime, inboxes):
    _, sign_in = await sign_in_to(runtime, "mailhost", "ivy-race@example.com")
    run = get_workflow(WATCH)()
    run._workflow_id = "run-a"
    save = vars(get_workflow(WATCH))["watcher.save"].__wrapped__

    await add_position(runtime, sign_in, "theirs", run_id="run-b")
    read = {"secret_id": sign_in, "position": "old", "run_id": "seed"}
    assert not await save(run, read, {"position": "new"})
    assert (await get_position(runtime, sign_in)).position == "theirs"

    async with get_session(runtime.engine) as session:
        await session.execute(delete(WatcherPosition.__table__))
        await session.commit()
    first = {"secret_id": sign_in, "position": None, "run_id": None}
    # The step runs again after it committed, as a recovery can. The run still holds the
    # position, so its body publishes.
    answer = {"position": "new"}
    assert [await save(run, first, answer), await save(run, first, answer)] == [True, True]
    assert (await get_position(runtime, sign_in)).run_id == "run-a"


async def test_a_watcher_that_fails_again_and_again_sends_one_notification_until_a_tick_passes(
    runtime, inboxes
):
    _, sign_in = await sign_in_to(runtime, "mailhost", "jo-down@example.com")
    await add_row(runtime.engine, inboxes.subject, account=sign_in)
    failing = "import sys\nsys.exit(1)\n"
    sent = []
    for script in (failing, failing, prints({"position": 1, "events": []}), failing):
        watching(runtime, "mailhost", script)
        [run] = await tick_runs(runtime, WATCH)
        sent.append(len(await list_failure_notifications(runtime.engine, run.id)))

    assert sent == [1, 0, 0, 1]


async def test_a_watcher_on_a_card_runs_once_as_the_default_account_and_saves_and_starts(
    runtime, box, resend_card
):
    answering_scripts(box)
    watching(
        runtime,
        "resend",
        """
        import json, os
        bounce = {"address": "a@example.com", "reason": "full"}
        print(json.dumps({"position": os.environ["RESEND_API_KEY"], "events": [bounce]}))
        """,
    )
    bounces = get_workflow("keep_bounces.note_bounce")
    before = await list_run_ids(runtime, bounces.kind)

    [run] = await tick_runs(runtime, BOUNCES)

    assert (run.state, run.account_id) == (
        RunState.FINISHED,
        await get_default_account_id(runtime.engine),
    )
    async with session_scope(runtime.engine) as session:
        card = await service_registry.get("resend").get()
        model = sys.modules["druks_manifest_keep_bounces.manifest"].Bounce
        table = model.__table__
        saved = (await session.execute(select(table.c.address, table.c.reason))).all()
    assert (await get_position(runtime, card.id, BOUNCES)).position == "re-key"
    assert saved == [("a@example.com", "full")]
    [noted] = await list_new_runs(runtime, bounces.kind, before)
    assert noted.state == RunState.FINISHED


async def test_a_watcher_whose_event_nothing_takes_is_not_declared_and_logs_one_line(
    runtime, caplog
):
    manifest = schemas.Watcher.model_validate(yaml.safe_load(IDLE_WATCHER_FILE))

    with caplog.at_level(logging.INFO, logger="druks.manifests.loader"):
        manifest_loader.declare_watcher(manifest)

    assert not get_workflow("resend-watch-idle")
    assert caplog.messages == [
        "Nothing takes the event resend.idled of the watcher resend-watch-idle, so Druks "
        "does not run it."
    ]


async def test_the_schedules_page_lists_a_watcher_with_no_app_and_an_override_pauses_it(
    runtime,
):
    async with session_scope(runtime.engine) as session:
        account = await session.scalar(select(Account).where(Account.is_default))
        answered = await list_current_schedules(session, HTTPResponse(), account)

    [listed] = [row for row in answered.rows if row.kind == WATCH]
    assert (listed.app, listed.cron) == ("", "0 0 1 1 *")
    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind=WATCH, field="schedule_enabled", value=False
        )
        await apply_schedules(session)
    assert (await DBOS.get_schedule_async(WATCH))["status"] == "PAUSED"
    async with session_scope(runtime.engine) as session:
        await SettingsOverride.set_workflow_setting(
            session, kind=WATCH, field="schedule_enabled", value=None
        )
        await apply_schedules(session)


async def check_step(name, sample=None, username="op@example.com", file="run-peers.yaml"):
    """What ``druks check manifest --step name`` gives for the installed file ``file``, as
    the command runs it after its check of the file."""
    path = get_settings().manifests_dir / file
    checked = check_manifests([path], installation=path.parent)
    return await steps.check_step({path: checked[path]}, name, sample or {}, username)


async def count_saved(engine, *models) -> list[int]:
    async with get_session(engine) as session:
        return [await session.scalar(select(func.count()).select_from(model)) for model in models]


async def test_check_step_runs_a_step_on_the_sample_and_saves_nothing(runtime, box):
    peers = runtime.workflow.subject
    box.script = AsyncMock(return_value=printing({"note": "fine"}))
    saved = await count_saved(runtime.engine, peers, Run, AgentCall, Event)

    tried = await check_step(
        "score_peer.look", {"record": {"repo": "getdruks/sample"}, "workflow": {"title": "Hi"}}
    )

    assert tried == {"answer": {"note": "fine"}}
    given = json.loads(box.script.await_args.kwargs["stdin"])
    assert given["record"] == {"repo": "getdruks/sample"}
    assert given["workflow"] | {"started_at": None} == {
        "title": "Hi",
        "stars": None,
        "depth": None,
        "subject": None,
        "started_at": None,
        "since": None,
    }
    # The time of the command, in the time zone of the person.
    assert given["workflow"]["started_at"].endswith("+05:30")
    assert await count_saved(runtime.engine, peers, Run, AgentCall, Event) == saved


async def test_check_step_fails_on_an_answer_that_fits_no_output_with_the_reason_of_a_run(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))

    with pytest.raises(FatalError) as failed:
        await check_step("score_peer.look", {"workflow": {"title": "Hi"}})

    assert str(failed.value).startswith(
        "The step 'look' of the workflow 'run_peers.score_peer' printed an answer that does "
        "not fit its outputs: note: Field required."
    )


async def test_check_step_prints_the_prompt_of_an_instruction_step_and_calls_no_agent(runtime, box):
    box.run_agent = AsyncMock()
    saved = await count_saved(runtime.engine, Run, AgentCall)

    tried = await check_step(
        "review_peer.first",
        {"record": {"repo": "getdruks/prompt"}, "workflow": {"title": "speed"}},
    )

    assert tried["prompt"] == "Review getdruks/prompt for speed."
    assert set(tried["outputs"]["properties"]) == {"questions", "stars", "report"}
    assert box.log == []
    assert await count_saved(runtime.engine, Run, AgentCall) == saved


async def test_check_step_says_that_needs_skipped_the_step(runtime, box):
    assert await check_step("rate_peer.rate") == {"skipped": ["stars"]}
    assert box.log == []


async def test_check_step_refuses_a_name_that_is_no_step_and_lists_the_steps(runtime):
    with pytest.raises(StepCheckError) as refused:
        await check_step("count-open-peers.tally", file="count-open-peers.yaml")

    assert str(refused.value) == (
        "'count-open-peers.tally' names no step of the files. Name one of these steps: "
        "count-open-peers.count."
    )


async def test_check_step_refuses_an_ask_step_and_an_unknown_person(runtime):
    with pytest.raises(StepCheckError, match="nobody answers it at a command line"):
        await check_step("ask_peer.clarify")
    with pytest.raises(StepCheckError, match="No person of the install has the username 'nobody'"):
        await check_step("rate_peer.rate", username="nobody")


async def test_check_step_refuses_a_step_that_calls_a_workflow_file(runtime):
    with pytest.raises(StepCheckError, match="a check starts no workflow"):
        await check_step("rate_team.rate", {"record": {"name": "sample"}}, file="follow-teams.yaml")


async def test_check_step_refuses_a_sample_with_names_that_the_step_cannot_read(runtime, box):
    with pytest.raises(StepCheckError) as refused:
        await check_step(
            "score_peer.score",
            {"record": {"repo": "x", "colour": "red"}, "workflow": {"note": "", "later": 1}},
        )

    assert str(refused.value).splitlines() == [
        "The record 'Peer' has no field colour. Name only fields of the record in the "
        "'record' of the sample.",
        "The workflow 'run_peers.score_peer' has no input and no output before the step "
        "'score' named later. Name only these in the 'workflow' of the sample.",
    ]
    with pytest.raises(StepCheckError, match="has no record, so the sample has no 'record'"):
        await check_step("check-any-peer.look", {"record": {}}, file="check-any-peer.yaml")
    assert box.log == []


async def test_check_step_fills_value_outputs_and_fails_on_a_value_that_does_not_fit(runtime, box):
    tried = await check_step("price_peer.total", {"workflow": {"amount": 3, "currency": "usd"}})

    assert tried["answer"]["price"] == "3 USD"
    assert tried["answer"]["stars"] == 3
    assert box.log == []
    with pytest.raises(FatalError, match="filled a value that does not fit its output"):
        await check_step("price_peer.total", {"workflow": {"amount": "lots", "currency": "usd"}})


async def test_check_step_fails_a_uses_step_that_misses_a_required_input(runtime, box):
    with pytest.raises(FatalError) as failed:
        await check_step("check-any-peer.look", file="check-any-peer.yaml")

    assert "did not get the inputs of the Step file 'check-a-peer': repo: Field required" in str(
        failed.value
    )
    assert box.log == []


async def test_check_step_refuses_the_sign_in_of_another_person_as_a_run_does(runtime, box):
    _, sign_in = await sign_in_to(runtime, "mailhost", "hal-mail@example.com", ["mail.read"])
    async with session_scope(runtime.engine) as session:
        await Account.get_or_create(session, "ida-mail@example.com")

    with pytest.raises(FatalError, match="belongs to another person"):
        await check_step(
            "fetch_mail.fetch",
            {"record": {"account": sign_in}},
            username="ida-mail@example.com",
            file="read-mail.yaml",
        )
    assert box.log == []


async def test_check_step_gives_a_box_the_card_secret_and_saves_no_run(runtime, box, resend_card):
    box.script = AsyncMock(return_value=printing({"stars": 3}))
    saved = await count_saved(runtime.engine, Run)

    tried = await check_step("check_peer.check", {"record": {"repo": "getdruks/card"}})

    assert tried == {"answer": {"stars": 3}}
    assert box.secrets[0]["resend_api_key"].auth_variable == "RESEND_API_KEY"
    assert await count_saved(runtime.engine, Run) == saved
    async with get_session(runtime.engine) as session:
        identity = await session.scalar(
            select(SandboxIdentity).order_by(SandboxIdentity.id.desc()).limit(1)
        )
    assert (identity.scoped_to, identity.run_id) == ("exec", None)
