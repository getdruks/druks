import asyncio
import base64
import json
import logging
import mimetypes
import os
import pickle
import shutil
import subprocess
import sys
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial, wraps
from importlib import import_module
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, create_autospec
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
import pytest_asyncio
import yaml
from blinker import signal
from conftest import (
    PINNED,
    Answer,
    admin_account,
    connect_provider,
    connect_service,
    hide_row,
    install_service,
    make_agent_result,
    read_manifests,
    snapshot_apps,
    snapshot_webhooks,
)
from dbos import DBOS
from druks import ui
from druks.accounts.context import (
    current_account_id,
    current_conversation_id,
    current_schedule_id,
    current_schedule_item,
)
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents import routes as agent_routes
from druks.agents.models import Agent
from druks.api import runs as runs_api
from druks.api.exceptions import AgentApiError
from druks.api.server import _agent_api_error_handler, _row_refused_handler
from druks.apps import loader
from druks.catalog import Catalog
from druks.catalog.enums import ReleaseState
from druks.catalog.files import FileSet, SourceFile
from druks.catalog.models import ManifestText, Release, ReleaseFile
from druks.chat import routes as chat_routes
from druks.chat import service as chat
from druks.chat.channels.msteams.delivery import get_question
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.channels.slack.delivery import get_blocks
from druks.chat.enums import ConversationSource, MessageRole, MessageState
from druks.chat.exceptions import StartConfirmationRequired
from druks.chat.models import Conversation
from druks.core.utils.time import format_time
from druks.database import configure_session, get_session, session_scope
from druks.db import db_session
from druks.durable import AgentCall, FatalError, Run, RunState, engine, get_run_phase
from druks.durable.constants import (
    CONTINUED_FAILURE,
    DELIVER_SIGNAL_WORKFLOW,
    EARLIER_RUN_EVENT,
    FILE_CHANGED_FAILURE,
    REPLACED_FAILURE,
    TICK_WORKFLOW,
)
from druks.durable.dbos_state import latest_invocations, workflow_status
from druks.durable.engine import (
    configure_engine,
    enqueue_in_transaction,
    get_dbos_client,
    init_dbos,
    launch,
    shutdown,
    start_workflow,
    step_session,
    trigger_schedule,
)
from druks.durable.enums import AgentCallStatus
from druks.durable.exceptions import RunOverlapError
from druks.events.models import Event
from druks.exceptions import PermissionDenied
from druks.files import File
from druks.files.constants import MAX_UPLOAD_BYTES
from druks.files.models import FileRecord
from druks.harnesses.exceptions import HarnessSandboxError
from druks.harnesses.providers import AnthropicProvider
from druks.inbox import reads
from druks.inbox.schemas import FinishedUpdate
from druks.manifests import constants, definitions, pages, schemas, starts, steps, workflow_body
from druks.manifests.check import check_manifests
from druks.manifests.definitions import Definitions
from druks.manifests.exceptions import RowRefusedError, StepCheckError
from druks.manifests.models import WatcherPosition
from druks.manifests.pointer import converge
from druks.manifests.questions import Question
from druks.manifests.runs import RunSteps
from druks.manifests.starts import Start
from druks.mcp.gateway import routes as gate_routes
from druks.models import Base
from druks.notifications.buttons import decode_button
from druks.notifications.clicks import take_choice
from druks.notifications.constants import RUN_FINISHED_REASON
from druks.notifications.exceptions import AnswerNotAllowedError, InvalidChoiceError
from druks.notifications.models import Notification
from druks.notifications.services import get_rendered_ask, validate_in_app_answer
from druks.prompts.resolver import TemplateTime
from druks.redis import get_client
from druks.registry import (
    app_registry,
    get_definitions,
    get_workflow,
    instruction_registry,
    service_registry,
    set_definitions,
    workflow_registry,
)
from druks.sandbox.constants import SHARED_SANDBOX_ENDED_KEY, SHARED_SANDBOX_KEY
from druks.sandbox.datastructures import McpServer, SandboxSecret
from druks.sandbox.exceptions import HostGone, SandboxDownloadError
from druks.sandbox.host import Host
from druks.sandbox.layout import get_files_root, get_repo_root, get_work_root
from druks.sandbox.models import SandboxIdentity, SecretRef
from druks.sandbox.routes import router as secrets_router
from druks.schedules.models import Schedule
from druks.secrets.datastructures import Audience
from druks.secrets.enums import IdentityStatus
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.github.client import GitHubAppClient, GitHubClient
from druks.services.github.webhooks import GitHubEvents
from druks.services.oauth import OauthClient
from druks.services.postiz.client import PostizClient
from druks.services.routes import set_connection_apps
from druks.services.slack import Slack
from druks.services.slack.client import SlackClient
from druks.settings import Settings, Urls, configure_settings, get_settings
from druks.signals import publish
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.teams.models import Team
from druks.testing import asgi_client, init_db, worker_name
from druks.webhooks import Webhook, WebhookEvent
from druks.webhooks.router import router as webhooks_router
from druks.workflows import _UNATTENDED_INPUT_KEY, Workflow
from druks.workspaces import Workspace
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from githubkit_schemas.latest.models import AppPermissions
from slack_sdk.errors import SlackApiError
from sqlalchemy import NullPool, create_engine, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as insert_new
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from test_manifest_apps import blocks_of, read_row_form
from test_webhooks_github import _pull_request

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
  - name: summarize_project
    prompt: "Summarize {{ record.repo }}."
    outputs:
      - {name: summary, type: text}
  - name: review
    prompt: >-
      Review {{ record.repo }} for {{ workflow.title }}.{% if workflow.questions %}
      Asked: {{ workflow.questions | join(", ") }}{% endif %}
    outputs:
      - {name: questions, type: text, many: true}
      - name: stars
      - {name: report, type: markdown, label: Peer report, optional: true}
      - {name: asked, type: number, value: "{{ workflow.questions | length }}"}
  - name: write_mail
    prompt: "Write the message. Note: [{{ workflow.note }}]"
    outputs:
      - {name: message}
  - name: rewrite_mail
    prompt: "Warning: [{{ record.warning }}] Note: [{{ workflow.note }}]"
    outputs:
      - {name: title, optional: true}
      - {name: message}
      - {name: warning, optional: true}
records:
  - name: Project
    fields:
      - {name: repo, type: text, key: true}
      - {name: coordinator, type: agent, editable: true}
      - {name: reviewers, type: agent, many: true, editable: true}
  - name: Memo
    fields:
      - {name: title, type: text, key: true}
      - {name: message, type: text, label: Reply, editable: true}
      - {name: warning, type: text}
      - {name: score, type: number}
      - {name: approval, type: approval, of: [title, message]}
  - name: Peer
    fields:
      - name: repo
        type: text
        key: true
      - name: stars
        type: number
      - {name: rival, type: Peer}
  - name: Sighting
    fields:
      - {name: place, type: text}
      - {name: is_confirmed, type: boolean}
  - name: Desk
    fields:
      - {name: code, type: text, key: true}
      - {name: label, type: text}
      - {name: products, type: Product, many: true}
  - name: Lead
    fields:
      - {name: email, type: text, key: true}
      - {name: desk, type: Desk}
  - name: Product
    fields:
      - {name: repo, type: text, key: true}
      - {name: title, type: text}
      - {name: approval, type: approval, of: [repo]}
      - {name: peers, type: Peer, many: true}
      - {name: sightings, type: Sighting, many: true}
workflows:
  - name: summarize
    record: Project
    agent: "{{ record.coordinator }}"
    steps:
      - {name: summarize, instruction: summarize_project}
  - name: review_memo
    record: Memo
    inputs:
      - {name: questions, type: text, many: true, optional: true}
    steps:
      - {name: research, run: research}
      - name: draft
        instruction: write_mail
        announce: "Drafted {{ record.title }}: {{ workflow.message }}."
      - {name: proofread, run: proofread}
      - {name: compare, run: compare, needs: [note], announce: "Compared."}
      - {name: revise, run: revise, when: "{{ workflow.note is not none }}", announce: "Revised."}
      - {name: review, ask: [title, message, questions], approves: approval, requestChanges: draft}
      - {name: send, run: send, needs: [approval], announce: "Sent to the printer."}
  - name: clarify_memo
    record: Memo
    inputs:
      - {name: questions, type: text, many: true}
    steps:
      - {name: prepare, run: prepare}
      - {name: clarify, ask: [message, questions], requestChanges: prepare}
  - name: rewrite_memo
    record: Memo
    inputs:
      - {name: score, optional: true}
    outputs:
      - name: message
      - name: warning
    steps:
      - {name: draft, instruction: rewrite_mail}
      - name: rate
        when: "{{ workflow.note is none }}"
        run: rate
        outputs:
          - name: score
      - {name: review, ask: [message], requestChanges: draft}
      - {name: print_copies, run: print, announce: "{{ 100 / record.score }} copies."}
  - name: update_desk
    record: Desk
    steps:
      - name: update
        run: update
        outputs:
          - {name: label, optional: true}
          - {name: products, optional: true}
  - name: drop_products
    record: Desk
    inputs:
      - {name: repos, type: text, many: true}
    steps:
      - name: drop
        needs: [repos]
        when: "{{ record.label != 'Keep' }}"
        remove: products
        where: "{{ row.title == record.label and row.repo in workflow.repos }}"
  - name: read_product
    record: Product
    steps:
      - name: read
        run: read
        outputs:
          - name: sightings
  - name: visit_product
    record: Product
    steps:
      - name: look
        run: look
        outputs:
          - {name: sightings, optional: true}
          - {name: summary, type: text, optional: true}
      - name: judge
        when: "{{ workflow.note is none }}"
        run: judge
        outputs:
          - {name: verdict, type: text}
      - {name: review, ask: [repo, summary], requestChanges: look}
  - name: save_peers
    record: Product
    inputs:
      - {name: number, type: number, optional: true}
      - {name: score, type: number, optional: true}
    steps:
      - name: save
        outputs:
          - name: peers
            value:
              - repo: "{{ workflow.number }}"
                stars: "{{ workflow.score }}"
              - repo: new
                stars: 0
          - name: sightings
            value:
              - {place: Oslo, is_confirmed: false}
      - name: review
        when: "{{ workflow.score is none }}"
        ask: [peers]
  - name: check_peer
    record: Peer
    steps:
      - {name: check, uses: check-a-peer}
  - name: watch_peer
    record: Peer
    inputs:
      - {name: target, type: number}
    outputs:
      - name: message
    steps:
      - name: count
        when: "{{ not record.stars }}"
        run: count
        announce: "Counted {{ workflow.stars }}. Saved {{ record.stars | int }}."
        outputs:
          - name: stars
        repeat:
          until: "{{ workflow.stars >= workflow.target and record.stars == workflow.stars }}"
          every: 1
          times: 3
      - name: report_count
        outputs:
          - {name: message, value: "{{ workflow.stars }} stars"}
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
      - name: clarify
        ask: [brief, questions]
        message: "What do you need from {{ record.repo }}?"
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
    steps:
      - {name: greet, run: cat, announce: "Sent a greeting."}
  - name: route_lead
    record: Lead
    runs:
      onRecordAdd: true
    needs: [desk.label]
    inputs:
      - {name: desk, optional: true}
      - {name: backup, type: Desk, optional: true}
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
AGENT_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: scout-a-peer
agent: peer-scout
runs:
  onDemand: true
inputs:
  - {name: topic, type: text}
instructions:
  - name: suggest
    prompt: "Name a peer for {{ workflow.topic }}."
    outputs:
      - {name: peer, type: text}
steps:
  - {name: pick, instruction: suggest}
  - {name: describe, uses: describe-a-peer, services: [notes]}
"""
REVIEW_CHANGE_FILE = """
apiVersion: druks/v1
kind: Workflow
name: review-a-change
agent: "{{ workflow.reviewer }}"
inputs:
  - {name: reviewer, type: agent, optional: true}
runs:
  onDemand: true
  onEvent:
    github.pr_review_submitted: {}
    github.issue_labeled:
      inputs: {reviewer: "{{ event.label }}"}
instructions:
  - name: review_change
    prompt: "Review as {{ workflow.reviewer }}."
    outputs:
      - {name: review, type: text}
steps:
  - {name: judge, instruction: review_change}
"""
AGENT_STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: describe-a-peer
inputs:
  - {name: peer, type: text}
outputs:
  - {name: summary, type: text}
prompt: "Describe {{ workflow.peer }}."
"""
PUSH_REVIEW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: review-a-push
description: Check the latest push.
agent: peer-scout
runs:
  onSchedule: "0 0 1 1 *"
  onEvent:
    site.pushed:
      when: "{{ event.branch == 'review' }}"
inputs:
  - {name: repo, type: text, optional: true, default: sample}
outputs:
  - {name: report}
steps:
  - name: check
    when: "{{ workflow.repo == 'broken' }}"
    fail: "The check failed."
  - name: summarize
    outputs:
      - {name: report, value: "{{ workflow.repo }} passed."}
  - {name: warn, when: "{{ workflow.repo == 'late' }}", fail: "The check came late."}
"""
MAIL_APP_FILE = """
apiVersion: druks/v1
kind: App
name: read_mail
records:
  - name: Mailbox
    fields:
      - {name: account, type: mailhost, key: true}
workflows:
  - name: fetch_mail
    record: Mailbox
    steps:
      - {name: fetch, run: "true", access: [mailhost.read]}
"""
LEAD_DESK_APP_FILE = """
apiVersion: druks/v1
kind: App
name: lead_desk
instructions:
  - name: draft_reply
    prompt: Draft a reply to {{ record.company }} for {{ record.owner }}.
    outputs:
      - {name: reply, type: markdown}
records:
  - name: DeskLead
    fields:
      - {name: company, type: text, key: true}
      - {name: owner, type: user, editable: true}
      - {name: reply, type: markdown}
workflows:
  - name: answer_lead
    record: DeskLead
    runs:
      onRecordAdd: true
    inputs:
      - {name: owner, optional: true}
    steps:
      - {name: draft, instruction: draft_reply}
      - {name: review, ask: [reply]}
      - {name: send, run: "true", actor: owner, access: [mailhost.compose]}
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
  - {name: push, run: git push origin HEAD, access: [github.write]}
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
  - name: GithubAccount
    fields:
      - {name: account, type: github, key: true}
instructions:
  - name: write
    prompt: "Read the code in {{ workspace.repo_path }}."
    outputs:
      - {name: summary, type: text}
  - name: tell
    prompt: "Tell of the repositories."
    outputs:
      - {name: told, type: text}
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
  - name: approve
    record: Codebase
    runs: {onDemand: true}
    inputs:
      - {name: owner, type: user}
    steps:
      - {name: approve, run: gh pr review --approve, actor: owner, access: [github.write]}
      - {name: read, run: cat}
  - name: list_repos
    record: GithubAccount
    runs: {onDemand: true}
    steps:
      - {name: list, run: gh repo list, access: [github.read]}
  - name: tell_repos
    record: GithubAccount
    runs: {onDemand: true}
    steps:
      - {name: tell, instruction: tell, access: [github.read]}
      - {name: after, run: cat}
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
      skipUnchanged: true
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
secrets: [mailgun.api_key]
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
secrets: [mailgun.api_key]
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
          - {name: rivals, optional: true}
      - {name: tell, run: tell}
"""

# A book is in the list of a shelf and in the list of a room, and its two links name both.
# ``stock_shelf`` writes the floor that its start gives, reads the shelf, writes the shelf
# and its books, and removes a book.
SHELF_APP_FILE = """
apiVersion: druks/v1
kind: App
name: stock_shelves
records:
  - name: Room
    fields:
      - {name: code, type: text, key: true}
      - {name: books, type: Book, many: true}
  - name: Shelf
    fields:
      - {name: code, type: text, key: true}
      - {name: floor, type: number}
      - {name: label, type: text}
      - {name: books, type: Book, many: true}
  - name: Book
    fields:
      - {name: title, type: text, key: true}
      - {name: stage, type: text}
      - {name: shelf, type: Shelf}
      - {name: room, type: Room}
workflows:
  - name: stock_shelf
    record: Shelf
    inputs:
      - {name: floor, optional: true}
    steps:
      - name: stock
        run: stock
        outputs:
          - {name: label, optional: true}
          - {name: books, optional: true}
      - name: drop
        remove: books
        where: "{{ row.stage == 'old' }}"
  - name: count_shelf
    record: Shelf
    runs:
      onRecordChange: [Shelf.floor, Shelf.books]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: count_room
    record: Room
    runs:
      onRecordChange: [Room.books]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: read_book
    record: Book
    runs:
      onRecordChange: [Book.stage]
    steps:
      - {name: read, outputs: [{name: total, type: number, value: "1"}]}
"""

# A room lists its parcels and its shelves, and a shelf lists its parcels too. So the two
# answers of ``sort`` write one parcel, and ``weigh_parcel`` listens to what the first writes.
PARCEL_APP_FILE = """
apiVersion: druks/v1
kind: App
name: sort_parcels
records:
  - name: Room
    fields:
      - {name: code, type: text, key: true}
      - {name: parcels, type: Parcel, many: true}
      - {name: shelves, type: Shelf, many: true}
  - name: Shelf
    fields:
      - {name: code, type: text, key: true}
      - {name: parcels, type: Parcel, many: true}
  - name: Parcel
    fields:
      - {name: title, type: text, key: true}
      - {name: weight, type: number}
      - {name: color, type: text}
workflows:
  - name: sort_room
    record: Room
    steps:
      - name: sort
        run: sort
        outputs:
          - {name: parcels, optional: true}
          - {name: shelves, optional: true}
  - name: weigh_parcel
    record: Parcel
    runs:
      onRecordChange: [Parcel.weight]
    steps:
      - {name: weigh, outputs: [{name: total, type: number, value: "1"}]}
"""

# ``compare_team`` runs after ``score_team`` on the same Squad, and ``report_scans`` runs
# after the Workflow file ``scan-all-teams``, with no row. ``rate_team`` calls the Workflow
# file ``rate-a-team``.
HIDDEN_APP_FILE = """
apiVersion: druks/v1
kind: App
name: hide_scripts
records:
  - name: Place
    fields:
      - {name: name, type: text, key: true}
      - {name: summary, type: markdown}
      - {name: script, type: markdown, hidden: true}
      - {name: visits, type: PlaceVisit, many: true}
  - name: PlaceVisit
    fields:
      - {name: name, type: text, key: true}
      - {name: raw, type: text, hidden: true}
workflows:
  - name: read_place
    record: Place
    steps:
      - name: read
        run: read
        outputs:
          - {name: summary, type: markdown}
          - {name: script, type: markdown}
          - {name: visits}
"""

FINISH_APP_FILE = """
apiVersion: druks/v1
kind: App
name: follow_teams
records:
  - name: Squad
    fields:
      - {name: name, type: text, key: true}
      - {name: reviewers, type: text, many: true}
      - {name: findings, type: text, many: true}
      - {name: reviewed_at, type: time, many: true}
workflows:
  - name: score_team
    record: Squad
    outputs:
      - name: score
      - name: grade
    steps:
      - name: rate
        run: rate
        outputs:
          - {name: score, type: number}
          - {name: grade, type: text}
  - name: compare_team
    record: Squad
    runs:
      onWorkflowFinished: [score_team]
    inputs:
      - {name: score, type: number, optional: true}
      - {name: grade, type: number, optional: true}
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
  - name: review_team
    record: Squad
    inputs:
      - {name: confirm, type: boolean, optional: true}
    steps:
      - name: review
        uses: review-a-team
        forEach:
          reviewer: "{{ record.reviewers }}"
      - {name: report, run: report}
      - {name: approve, needs: [confirm], ask: [name], requestChanges: review}
  - name: confirm_team
    record: Squad
    steps:
      - {name: check, uses: check-a-team}
"""
CHECK_TEAM_FILE = """
apiVersion: druks/v1
kind: Workflow
name: check-a-team
inputs:
  - {name: name, type: text}
steps:
  - {name: confirm, uses: confirm-a-team}
"""
CONFIRM_TEAM_FILE = """
apiVersion: druks/v1
kind: Workflow
name: confirm-a-team
inputs:
  - {name: name, type: text}
steps:
  - {name: confirm, ask: [name]}
"""
REVIEW_TEAM_FILE = """
apiVersion: druks/v1
kind: Workflow
name: review-a-team
inputs:
  - {name: reviewer, type: text}
  - {name: name, type: text}
outputs:
  - {name: reviewer, type: text}
  - {name: findings, optional: true}
  - {name: reviewed_at, optional: true}
  - name: sources
steps:
  - name: assess
    run: assess
    outputs:
      - {name: reviewer, value: "{{ workflow.reviewer }}"}
      - {name: findings, type: text, optional: true}
      - {name: reviewed_at, type: time, optional: true}
      - {name: sources, type: text, many: true, value: "{{ [workflow.name, workflow.reviewer] }}"}
"""
# A workflow that shares its box, a called file with no key, and one with its own key.
SURVEY_FILE = """
apiVersion: druks/v1
kind: Workflow
name: survey-a-repo
agent: peer-scout
sandbox: shared
runs:
  onDemand: true
inputs:
  - {name: scouts, type: agent, many: true}
  - {name: repo, type: repository, optional: true}
  - {name: confirm, type: boolean, optional: true}
instructions:
  - name: sum_up
    prompt: "Sum up {{ workflow.finding }} in {{ workspace.repo_path }}."
    outputs:
      - {name: summary, type: text}
steps:
  - {name: study, uses: study-a-repo}
  - name: look
    uses: look-at-a-repo
    forEach:
      scout: "{{ workflow.scouts }}"
  - {name: sum_up, instruction: sum_up}
  - {name: again, instruction: sum_up}
  - {name: tell, run: tell}
  - {name: approve, needs: [confirm], ask: [summary]}
  - {name: close, needs: [confirm], instruction: sum_up}
"""
LOOK_FILE = """
apiVersion: druks/v1
kind: Workflow
name: look-at-a-repo
agent: "{{ workflow.scout }}"
inputs:
  - {name: scout, type: agent}
  - {name: repo, type: repository, optional: true}
outputs:
  - name: finding
instructions:
  - name: look
    prompt: "Look at {{ workspace.repo_path }}."
    outputs:
      - {name: finding, type: text}
steps:
  - {name: look, instruction: look}
"""
STUDY_FILE = """
apiVersion: druks/v1
kind: Workflow
name: study-a-repo
agent: peer-scout
sandbox: shared
inputs:
  - {name: repo, type: repository, optional: true}
instructions:
  - name: study
    prompt: "Study {{ workspace.repo_path }}."
    outputs:
      - {name: note, type: text}
steps:
  - {name: study, instruction: study}
"""
# The same calls from a workflow with no key.
SCAN_REPO_FILE = """
apiVersion: druks/v1
kind: Workflow
name: scan-a-repo
runs:
  onDemand: true
inputs:
  - {name: scouts, type: agent, many: true}
  - {name: repo, type: repository, optional: true}
steps:
  - name: look
    uses: look-at-a-repo
    forEach:
      scout: "{{ workflow.scouts }}"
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

# Each tick starts a run on each row of the record, so only the test of the tick adds an
# Inbox. The cron never fires during the tests: a test fires a tick with trigger_schedule.
SIGN_IN_SCHEDULE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: sort_inboxes
records:
  - name: Inbox
    fields:
      - {name: account, type: linear, key: true}
workflows:
  - name: sort_inbox
    record: Inbox
    runs:
      onSchedule: "0 0 1 1 *"
    steps:
      - {name: sort, run: "true"}
"""
SCHEDULE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: watch_contenders
instructions:
  - name: inspect
    prompt: "Check at {{ now }}."
    outputs:
      - {name: note, type: text}
      - {name: stamp, value: "{{ now }}"}
records:
  - name: Contender
    fields:
      - {name: repo, type: text, key: true}
      - {name: due, type: time, editable: true}
workflows:
  - name: remind_contender
    record: Contender
    runs:
      onSchedule: due
    steps:
      - {name: remind, run: remind}
  - name: choose
    record: Contender
    steps:
      - name: first
        when: "{{ record.repo == 'first' }}"
        outputs:
          - {name: due, value: "{{ now }}", type: time}
      - name: second
        when: "{{ record.repo == 'second' }}"
        run: announce
  - name: check_deadline
    record: Contender
    steps:
      - name: expired
        needs: [due]
        when: "{{ record.due < now }}"
        fail: "The time for {{ record.repo }} has passed. Set a later time."
  - name: plan
    record: Contender
    inputs:
      - {name: earliest, type: time}
    outputs:
      - name: planned
      - name: send_at
      - name: message
    steps:
      - name: set_time
        outputs:
          - {name: planned, type: time, value: "{{ now }}"}
          - name: send_at
            type: time
            value: "{{ [time(record.due), workflow.earliest, now + duration(minutes=2)] | max }}"
      - name: describe
        when: "{{ time(workflow.send_at) - duration(minutes=2) == workflow.planned }}"
        outputs:
          - {name: message, value: "Send on {{ workflow.send_at[:10] }}"}
  - name: inspect_contender
    record: Contender
    outputs:
      - name: stamp
    steps:
      - {name: inspect, instruction: inspect}
      - {name: confirm, ask: [note]}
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
workflows:
  - name: check_push
    agent: peer-scout
    inputs:
      - {name: repo, type: text}
    steps:
      - {name: check, uses: review-a-push}
  - name: report_check
    agent: peer-scout
    runs:
      onWorkflowFinished: [check_push]
    outputs:
      - {name: summary}
    steps:
      - name: summarize
        outputs:
          - {name: summary, value: "Check complete."}
  - name: publish_site
    record: Site
    runs:
      onEvent:
        github.pr_ready_for_review:
          actor: "{{ event.requested_reviewer_ids }}"
        site.pushed:
          when: "{{ event.to_default_branch }}"
        site.forked: {includeBots: true}
        site.tagged:
          subject: "{{ event.owner }}/{{ event.project }}"
          inputs:
            paths: "{{ event.files | default(['fallback.html']) | list }}"
    needs: [note]
    inputs:
      - {name: branch, optional: true}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: publish, run: publish}
  - name: note_push
    runs:
      onEvent:
        github.pr_ready_for_review: {}
        site.pushed:
          when: "{{ event.branch == 'main' }}"
        site.forked: {}
    inputs:
      - {name: repo, type: text}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: note, run: note}
  - name: review
    runs:
      onEvent:
        github.pr_review_requested:
          when: "{{ not event.draft }}"
          actor: "{{ event.requested_reviewer_id }}"
        github.pr_ready_for_review:
          actor: "{{ event.requested_reviewer_ids }}"
    inputs:
      - {name: repo, type: text}
      - {name: pr_number, type: number}
    steps:
      - {name: review, run: review}
  - name: read_link
    runs:
      onEvent:
        link.shared:
          inputs:
            link: >-
              {{ event.text | regex_search('https://' ~ (event.host | regex_escape) ~ '/[^ ]+') }}
    inputs:
      - {name: link, type: text}
      - {name: tag, type: text}
      - {name: pattern, type: text, optional: true}
    outputs:
      - name: file_id
    steps:
      - name: reject
        needs: [pattern]
        fail: "Rejected {{ workflow.link | regex_search(workflow.pattern) }}."
      - name: read_file
        when: >-
          {{ workflow.link
             | regex_search('[?&]tag=' ~ (workflow.tag | regex_escape) ~ '$') is not none }}
        outputs:
          - name: file_id
            value: "{{ workflow.link | regex_search('/d/([^/?]+)|[?&]id=([^&]+)') }}"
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
  - name: Issue
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text, maxLength: 20}
      - {name: due, type: time}
      - {name: seen, type: time, many: true}
      - {name: board, type: Board}
    saves:
      onEvent:
        issue.saved: {}
        issue.filed:
          when: "{{ event.kind == 'bug' }}"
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
      - {name: last_author, type: text}
      - {name: comments, type: Comment, many: true}
    saves:
      onEvent:
        issue.saved: {}
        issue.filed:
          includeBots: true
          when: "{{ event.kind == 'bug' }}"
        issue.commented:
          fields:
            last_author: "{{ event.author }}"
  - name: Comment
    fields:
      - {name: number, type: number, key: true}
      - {name: author, type: text}
      - {name: body, type: markdown}
    saves:
      in: Entry.comments
      onEvent:
        issue.commented:
          when: "{{ event.visible }}"
          fields:
            number: "{{ event.comment_id }}"
            body: "{{ event.text }}"
        comment.edited:
          lookup:
            Entry.url: "{{ event.issue_url }}"
          fields:
            number: "{{ event.comment_id }}"
            body: "{{ event.text }}"
  - name: IndexEntry
    fields:
      - {name: comment, type: Comment}
workflows:
  - name: drop_comments
    record: Entry
    inputs:
      - {name: numbers, type: number, many: true}
    steps:
      - name: drop
        remove: comments
        where: "{{ row.number in workflow.numbers }}"
  - name: read_comments
    record: Entry
    runs:
      onRecordChange: [Entry.comments]
    steps:
      - {name: read, run: read}
  - name: review_comment
    record: Comment
    runs:
      onRecordChange: [Comment]
    needs: [body]
    steps:
      - {name: review, run: review}
  - name: index_entry
    record: IndexEntry
    runs:
      onRecordChange: [Comment.body]
    steps:
      - {name: index, run: index}
"""
# A watcher imports its poll as from a package of the server. MODULE names this module,
# whose function poll stands in for the package.
MAIL_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: mailhost-watch-inbox
watches: mailhost
access: [mailhost.read]
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: mailhost.mail_received
  fields: [sender, subject, name]
run: from MODULE import poll
with:
  folder: Inbox
"""
TRIAGE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: triage_mail
workflows:
  - name: triage
    runs:
      onEvent:
        mailhost.mail_received: {}
    inputs:
      - {name: account, type: mailhost}
      - {name: sender, type: text, optional: true}
      - {name: name, type: text, optional: true}
    steps:
      - {name: triage, run: triage, access: [mailhost.read]}
"""
SORT_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: sort-new-mail
runs:
  onEvent:
    mailhost.mail_received:
      when: "{{ event.sender != 'bot' }}"
      inputs:
        author: "{{ event.sender }}"
inputs:
  - {name: account, type: mailhost}
  - {name: author, type: text}
steps:
  - {name: sort, run: sort, access: [mailhost.compose]}
"""
REVIEW_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: review-a-reply
runs:
  onDemand: true
inputs:
  - {name: reply, type: markdown}
steps:
  - {name: review, ask: [reply]}
  - {name: send, run: send}
"""
# The files of the tests of 'overlap'. A run works in the script ``gather`` and then waits
# at its question, so a test holds a run in each state. A tick gives no default of an input,
# so the question shows what the script printed. ``digest-the-week`` has no 'overlap',
# ``survey-the-week`` allows it and ``audit-the-week`` forbids it.
DIGEST_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: digest-the-week
runs:
  onSchedule: "0 0 1 1 *"
  onDemand: true
inputs:
  - {name: topic, type: text, optional: true, default: news}
steps:
  - name: gather
    run: gather
    outputs:
      - {name: summary, type: text}
  - {name: confirm, ask: [summary]}
"""
SURVEY_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: survey-the-week
runs:
  overlap: true
  onSchedule: "0 0 1 1 *"
steps:
  - name: gather
    run: gather
    outputs:
      - {name: summary, type: text}
  - {name: confirm, ask: [summary]}
"""
AUDIT_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: audit-the-week
runs:
  overlap: false
  onSchedule: "0 0 1 1 *"
  onDemand: true
  onEvent:
    site.pushed:
      when: "{{ event.branch == 'audit' }}"
inputs:
  - {name: topic, type: text, optional: true}
steps:
  - name: gather
    run: gather
    outputs:
      - {name: summary, type: text}
  - {name: confirm, ask: [summary]}
"""
AUDIT_CALLER_FILE = """
apiVersion: druks/v1
kind: Workflow
name: order-an-audit
runs:
  onDemand: true
steps:
  - {name: order, uses: audit-the-week}
"""
AUDITS_CALLER_FILE = """
apiVersion: druks/v1
kind: Workflow
name: order-audits
runs:
  onDemand: true
inputs:
  - {name: topics, type: text, many: true}
steps:
  - name: order
    uses: audit-the-week
    forEach:
      topic: "{{ workflow.topics }}"
"""
MEETING_APP_FILE = """
apiVersion: druks/v1
kind: App
name: meeting_notes
records:
  - name: Meeting
    fields:
      - {name: sender, type: text, key: true}
      - {name: host, type: user}
    saves:
      onEvent:
        mailhost.mail_received: {}
workflows:
  - name: send_minutes
    record: Meeting
    runs:
      onRecordAdd: true
    steps:
      - {name: send, run: send, actor: host, access: [mailhost.compose]}
"""
LIST_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: mailhost-list-new-mail
watches: mailhost
access: [mailhost.read]
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: mailhost.mail_listed
  key: mail_id
  title: topic
  fields: [mail_id, sender, topic]
call: mailhost.list_new_mail
with:
  folder: Billing
"""
# Druks declares a watcher only when something takes its event.
BILLS_APP_FILE = """
apiVersion: druks/v1
kind: App
name: file_bills
workflows:
  - name: file_mail
    runs:
      onEvent:
        mailhost.mail_listed: {}
    inputs:
      - {name: account, type: mailhost}
    steps:
      - {name: file, run: file}
"""
THREAD_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: thread-new-mail
runs:
  onEvent:
    mailhost.mail_listed:
      subject: "{{ event.sender }}"
inputs:
  - {name: account, type: mailhost}
steps:
  - {name: thread, run: thread, access: [mailhost.read]}
"""
# The example of the docs of a Service file and its watcher, with the cron of a test.
ORDERS_SERVICE_FILE = """
apiVersion: druks/v1
kind: Service
name: acme_orders
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    header: X-Api-Key
"""
ORDERS_WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: acme-new-orders
watches: acme_orders
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: acme_orders.order_created
  label: A new order arrives
  fields: [order_id, customer, url]
run: |
  async def poll(orders, position):
      # With no "after", this API gives the cursor of now and no orders.
      page = await orders.request("GET", "/orders", params={"after": position} if position else {})
      return page["cursor"], page["orders"]
"""
CONFIRM_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: confirm-new-orders
runs:
  onEvent:
    acme_orders.order_created: {}
inputs:
  - {name: order_id, type: text}
steps:
  - {name: confirm, run: confirm, secrets: [acme_orders.api_key]}
"""
# A step that calls the client of mailhost acts as the reader of the row.
LETTERS_APP_FILE = """
apiVersion: druks/v1
kind: App
name: read_letters
records:
  - name: Letter
    fields:
      - {name: mail_id, type: text, key: true}
      - {name: label_ids, type: number, many: true}
      - {name: reader, type: user}
      - {name: body, type: markdown}
workflows:
  - name: read_letter
    record: Letter
    inputs:
      - {name: folder, type: text, optional: true}
      - {name: archive, type: boolean, optional: true}
    steps:
      - name: read
        actor: reader
        call: mailhost.get_mail
        access: [mailhost.read]
        with:
          mail_id: "{{ record.mail_id }}"
          label_ids: "{{ record.label_ids }}"
          query: {folder: "{{ workflow.folder }}", limit: 5, labels: ["{{ record.mail_id }}", true]}
        outputs:
          - {name: body}
          - {name: original_body, type: markdown, from: body, optional: true}
          - {name: sender_email, type: text, from: sender.email, optional: true}
        repeat:
          until: "{{ workflow.body != 'Pending' }}"
          every: 1
          times: 3
      - {name: file, run: file}
      - name: archive_letter
        needs: [archive]
        actor: reader
        call: mailhost.archive_mail
        access: [mailhost.compose]
        with:
          mail_id: "{{ record.mail_id }}"
"""
READ_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: read-new-mail
runs:
  onEvent:
    mailhost.mail_received: {}
inputs:
  - {name: account, type: mailhost}
  - {name: sender, type: text, optional: true}
steps:
  - name: read
    call: mailhost.get_mail
    access: [mailhost.read]
    with:
      mail_id: "{{ workflow.sender }}"
"""
# The example of the docs of Postiz.
PUBLISH_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: publish-a-post
runs:
  onDemand: true
inputs:
  - {name: channel, type: text}
  - {name: text, type: text}
  - {name: date, type: text}
outputs:
  - {name: posts}
steps:
  - name: publish
    call: postiz.create_post
    with:
      post:
        type: schedule
        date: "{{ workflow.date }}"
        shortLink: false
        tags: []
        posts:
          - integration: {id: "{{ workflow.channel }}"}
            value: [{content: "{{ workflow.text }}", image: []}]
            settings: {__type: linkedin}
    outputs:
      - name: posts
        many: true
        fields:
          - {name: post_id, type: text}
          - {name: integration, type: text}
"""

# A workflow that answers a comment with the call CALL of the client of a Meta service.
REPLY_WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: NAME
runs:
  onDemand: true
inputs:
  - {name: account, type: text}
  - {name: comment_id, type: text}
  - {name: text, type: text}
outputs:
  - {name: message_id}
steps:
  - name: reply
    call: CALL
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: "{{ workflow.text }}"
    outputs:
      - {name: message_id, type: text}
"""


# ``cut`` needs both files, ``look`` needs none, and ``follow`` runs on each change.
CREATIVE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: post_creatives
instructions:
  - name: design
    prompt: Design {{ record.title }}.
    outputs:
      - {name: asset, type: file, optional: true}
records:
  - name: Studio
    fields:
      - {name: name, type: text, key: true}
      - {name: logo, type: file}
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
      - {name: asset, type: file, editable: true}
      - {name: studio, type: Studio}
      - {name: editor, type: user}
      - {name: due, type: time}
      - {name: variants, type: Variant, many: true}
  - name: Variant
    fields:
      - {name: size, type: text, key: true}
      - {name: asset, type: file}
  - name: Placement
    fields:
      - {name: title, type: text, key: true}
      - {name: body, type: markdown, editable: true}
      - {name: cover, type: file, editable: true}
      - {name: public, type: boolean}
      - {name: account, type: instagram}
      - {name: approval, type: approval, of: [body, cover, public, account]}
  - name: Copy
    fields:
      - {name: code, type: slug, key: true}
      - name: page
        type: facebook_pages
        label: Facebook Page
        preview: {text: [text], file: [file], cover: [cover]}
      - name: instagram_account
        type: instagram
        preview: {text: [caption, text], file: [file], cover: [cover]}
      - {name: text, type: markdown, editable: true}
      - {name: caption, type: markdown}
      - {name: planned_at, type: time, label: Goes out}
      - {name: file, type: file}
      - {name: cover, type: file}
      - name: approval
        type: approval
        of: [page, instagram_account, planned_at, text, caption, file, cover]
workflows:
  - name: approve_copy
    record: Copy
    steps:
      - name: approve
        ask: [page, instagram_account, planned_at, text, caption, file, cover]
        approves: approval
  - name: revise_copy
    record: Copy
    steps:
      - name: greet
        outputs:
          - {name: greeting, type: text, value: Hello}
      - name: draft
        outputs:
          - {name: text, value: "{{ workflow.greeting }} {{ workflow.note or 'all' }}"}
      - name: review
        ask: [page, instagram_account, planned_at, text, caption, file, cover]
        approves: approval
        requestChanges: draft
      - name: sign
        outputs:
          - {name: caption, value: "{{ workflow.greeting }}"}
  - name: review_post
    record: Placement
    steps:
      - {name: review, ask: [body, cover, public, account], approves: approval}
      - name: receipt
        needs: [approval]
        outputs:
          - {name: signed, value: "{{ record.approval.by }} {{ record.approval.at }}"}
      - {name: read_post, run: read_post}
  - name: publish_post
    record: Placement
    runs:
      onDemand: true
    needs: [approval]
    inputs:
      - {name: cover}
    steps:
      - {name: publish, run: publish}
  - name: check_post
    record: Placement
    runs:
      onRecordChange: [Placement.approval]
    steps:
      - {name: check_post, run: check_post}
  - name: clear_approval
    record: Placement
    steps:
      - name: clear
        run: clear
        outputs:
          - {name: approval}
  - name: render
    record: Creative
    steps:
      - name: cut
        run: cut
        needs: [asset, studio.logo]
        outputs:
          - {name: asset, optional: true}
          - {name: studio, optional: true}
          - {name: editor, optional: true}
          - {name: due, optional: true}
          - {name: variants, optional: true}
      - {name: look, run: look}
  - name: design_creative
    record: Creative
    steps:
      - {name: design, instruction: design}
      - {name: look, run: look}
  - name: approve
    record: Creative
    steps:
      - {name: approve, ask: [asset, studio.logo]}
  - name: follow
    record: Creative
    runs:
      onRecordChange: [Creative]
    steps:
      - {name: note, run: note}
  - name: check_upload
    record: Creative
    inputs:
      - {name: asset, optional: true}
      - {name: proof, type: file, optional: true}
    steps:
      - {name: check, ask: [asset, proof]}
  - name: file_proof
    runs:
      onWorkflowFinished: [check_upload]
    inputs:
      - {name: proof, type: file, optional: true}
    steps:
      - {name: keep, run: keep}
  - name: upload_creative
    record: Creative
    inputs:
      - {name: proof, type: file}
    steps:
      - name: upload
        call: media.upload
        with:
          file: "{{ record.asset }}"
          logo: "{{ record.studio.logo }}"
          proof: "{{ workflow.proof }}"
  - name: fetch_creative
    record: Creative
    steps:
      - name: fetch
        call: media.download
        outputs:
          - {name: asset}
      - {name: review, ask: [asset]}
  - name: send_creative
    record: Creative
    steps:
      - name: fetch
        call: media.download
        outputs:
          - {name: preview, type: file}
      - name: upload
        call: media.upload
        with:
          file: "{{ record.asset }}"
          logo: "{{ record.studio.logo }}"
          proof: "{{ workflow.preview }}"
"""


# A step that calls a client saves the list of its answer as rows.
CLIPS_APP_FILE = """
apiVersion: druks/v1
kind: App
name: keep_clips
records:
  - name: Reel
    fields:
      - {name: name, type: text, key: true}
      - {name: clips, type: Clip, many: true}
  - name: Clip
    fields:
      - {name: code, type: text, key: true}
      - {name: title, type: text}
workflows:
  - name: import_clips
    record: Reel
    steps:
      - name: import
        call: media.list_clips
        outputs:
          - {name: clips}
"""

# ``plan_trip`` has each kind of step that asks no person, and each of its steps reads what a
# step above it gave: an output of its own, of a Step file and of a called Workflow file.
TRIP_APP_FILE = """
apiVersion: druks/v1
kind: App
name: plan_trips
instructions:
  - name: suggest
    prompt: "Suggest a place for {{ workflow.summary }}."
    outputs:
      - {name: place}
      - {name: tip, type: text, optional: true}
records:
  - name: Trip
    fields:
      - {name: name, type: text, key: true}
      - {name: place, type: text, editable: true}
      - {name: cost, type: number}
      - {name: approval, type: approval, of: [place]}
workflows:
  - name: plan_trip
    record: Trip
    inputs:
      - {name: budget, type: number}
      - {name: stops, type: text, many: true}
    outputs:
      - name: seen
    steps:
      - name: prepare
        announce: "Prepared {{ workflow.title }}."
        outputs:
          - {name: title, type: text, value: "{{ record.name }} for {{ workflow.budget }}"}
      - {name: price, uses: price-a-trip}
      - {name: describe, uses: describe-a-trip}
      - {name: suggest, instruction: suggest}
      - {name: rate, uses: rate-a-place}
      - name: visit
        uses: visit-a-place
        forEach:
          stop: "{{ workflow.stops }}"
      - {name: warn, when: "{{ workflow.rating > 9 }}", run: warn}
      - {name: tell, needs: [tip, seen], run: tell}
  - name: approve_trip
    record: Trip
    inputs:
      - {name: budget, type: number}
    steps:
      - name: draft
        outputs:
          - {name: place, value: "{{ workflow.note or 'Oslo' }}"}
      - name: hint
        when: "{{ workflow.note is none }}"
        outputs:
          - {name: cost, value: "{{ workflow.budget }}"}
      - {name: review, ask: [place], approves: approval, requestChanges: draft}
      - {name: book, needs: [approval], fail: "No seat to {{ record.place }}."}
"""
# ``check_code`` has each checkpoint of a run that is not of a step.
CODE_APP_FILE = """
apiVersion: druks/v1
kind: App
name: check_codes
records:
  - name: Code
    fields:
      - {name: repo, type: repository, key: true}
workflows:
  - name: check_code
    record: Code
    agent: peer-scout
    runs:
      onSchedule: "0 0 1 1 *"
      skipUnchanged: true
    steps:
      - {name: check, run: check}
  - name: note_code
    record: Code
    runs:
      onWorkflowFinished: [check_code]
    steps:
      - {name: note, run: note}
"""
PRICE_TRIP_FILE = """
apiVersion: druks/v1
kind: Step
name: price-a-trip
inputs:
  - {name: title, type: text}
  - {name: days, type: number, default: 2}
outputs:
  - {name: cost, type: number}
  - {name: currency, type: text, value: EUR}
run: price
"""
DESCRIBE_TRIP_FILE = """
apiVersion: druks/v1
kind: Step
name: describe-a-trip
inputs:
  - {name: title, type: text}
  - {name: cost, type: number}
outputs:
  - {name: summary, type: text}
prompt: "Describe {{ workflow.title }} at {{ workflow.cost }}."
"""
RATE_PLACE_FILE = """
apiVersion: druks/v1
kind: Workflow
name: rate-a-place
inputs:
  - {name: place, type: text}
outputs:
  - {name: rating}
steps:
  - name: rate
    outputs:
      - {name: rating, type: number, value: "{{ workflow.place | length }}"}
"""
VISIT_PLACE_FILE = """
apiVersion: druks/v1
kind: Workflow
name: visit-a-place
inputs:
  - {name: stop, type: text}
  - {name: rating, type: number}
outputs:
  - {name: seen}
steps:
  - name: visit
    outputs:
      - {name: seen, type: text, value: "{{ workflow.stop }}: {{ workflow.rating }}"}
"""
# The workflows of this file start in each way that a workflow of a file can start. Each step
# only fills a value, so a run asks for no box. The events ``desk.saved`` and ``desk.heard``
# go only to this file.
DESK_APP_FILE = """
apiVersion: druks/v1
kind: App
name: run_desks
records:
  - name: Desk
    fields:
      - {name: code, type: text, key: true}
      - {name: note, type: text, editable: true}
      - {name: size, type: number}
      - {name: due, type: time, editable: true}
      - {name: parts, type: Part, many: true}
    saves:
      onEvent:
        desk.saved: {}
  - name: Part
    fields:
      - {name: number, type: number, key: true}
      - {name: desk, type: Desk}
workflows:
  - name: set_desk
    record: Desk
    runs: {onDemand: true, onRecordChange: [Desk]}
    needs: [note]
    inputs:
      - {name: note, optional: true}
      - {name: helper, type: user, optional: true}
    steps:
      - {name: set, outputs: [{name: size, type: number, value: "7"}]}
  - name: count_part
    record: Part
    runs: {onRecordChange: [Desk]}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: bill_part
    record: Part
    runs: {onRecordChange: [Desk]}
    needs: [desk.due]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: greet_desk
    record: Desk
    runs: {onRecordAdd: true}
    inputs:
      - {name: color, type: text, optional: true}
      - {name: extra, type: text, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: staff_desk
    record: Desk
    runs: {onRecordAdd: true}
    needs: [note]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: place_part
    record: Part
    runs: {onRecordAdd: true}
    inputs:
      - {name: desk, optional: true}
      - {name: helper, type: user, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: check_part
    record: Part
    runs: {onRecordAdd: true}
    needs: [desk.due]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: close_desk
    record: Desk
    inputs:
      - {name: size, optional: true}
    outputs:
      - {name: color}
    steps:
      - {name: paint, outputs: [{name: color, type: text, value: "red"}]}
  - name: rate_desk
    record: Desk
    runs: {onWorkflowFinished: [close_desk]}
    inputs:
      - {name: size, optional: true}
      - {name: color, type: text, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: price_desk
    record: Desk
    runs: {onWorkflowFinished: [close_desk]}
    needs: [due]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: sum_up_desks
    runs: {onWorkflowFinished: [close_desk]}
    inputs:
      - {name: color, type: number, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: sweep_desk
    record: Desk
    runs: {onSchedule: "0 0 1 1 *"}
    needs: [note]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: remind_desk
    record: Desk
    runs: {onSchedule: due}
    needs: [note]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: hear_desk
    record: Desk
    runs: {onEvent: {desk.heard: {}}}
    inputs:
      - {name: color, type: text, optional: true}
      - {name: note, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: assign_desk
    record: Desk
    runs:
      onEvent:
        desk.heard:
          subject: "{{ event.code }}"
          actor: "{{ event.people }}"
          inputs: {color: "{{ event.color | upper }}"}
    inputs:
      - {name: color, type: text, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: paint_desk
    record: Desk
    runs:
      onEvent:
        desk.heard:
          inputs: {color: "{{ event.color.name.first }}"}
    inputs:
      - {name: color, type: text, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: invoice_desk
    record: Desk
    runs: {onEvent: {desk.heard: {}}}
    needs: [due]
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: move_part
    record: Part
    runs: {onEvent: {desk.heard: {subject: "{{ event.part }}"}}}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: judge_desk
    runs: {onEvent: {desk.heard: {when: "{{ event.is_open }}"}}}
    inputs:
      - {name: code, type: text}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: log_desk
    runs: {onEvent: {desk.heard: {}}}
    inputs:
      - {name: color, type: number, optional: true}
    steps:
      - {name: count, outputs: [{name: total, type: number, value: "1"}]}
  - name: call_desk
    record: Desk
    steps:
      - {name: check, uses: check-a-size}
  - name: call_sizes
    record: Desk
    inputs:
      - {name: sizes, type: text, many: true}
    steps:
      - name: check
        uses: check-a-size
        forEach:
          size: "{{ workflow.sizes }}"
"""
CHECK_SIZE_FILE = """
apiVersion: druks/v1
kind: Workflow
name: check-a-size
inputs:
  - {name: size, type: number, optional: true}
needs: [size]
outputs:
  - {name: total}
steps:
  - {name: count, outputs: [{name: total, type: number, value: "1"}]}
"""
# The cron of a workflow with no record starts one run with no input.
COUNT_DESKS_FILE = """
apiVersion: druks/v1
kind: Workflow
name: count-all-desks
runs:
  onSchedule: "0 0 1 1 *"
inputs:
  - {name: limit, type: number, optional: true}
steps:
  - {name: count, outputs: [{name: total, type: number, value: "1"}]}
"""


class MediaClient:
    calls = ("upload", "download", "list_clips")
    error = httpx.HTTPError

    async def list_clips(self) -> dict:
        return {"clips": [{"code": "intro", "title": "Intro"}, {"code": "outro", "title": "Outro"}]}

    async def upload(self, file: File, logo: File, proof: File) -> None:
        self.uploads = []
        for item in (file, logo, proof):
            chunks = [chunk async for chunk in item.stream()]
            self.uploads.append((item.name, item.content_type, chunks))

    async def download(self) -> File:
        response = httpx.Response(200, content=b"video")
        return File(name="clip.mp4", content_type="video/mp4", content=response.aiter_bytes(2))


class MailClient:
    """The client of mailhost, with the token of a sign-in."""

    calls = ("list_new_mail", "get_mail", "archive_mail")

    def __init__(self, credential: str):
        self.credential = credential

    async def list_new_mail(self, position, folder, limit=50):
        return position, []

    async def get_mail(
        self, mail_id: str | None, query: dict | None = None, label_ids: list[int] | None = None
    ) -> dict | None:
        return {}

    async def archive_mail(self, mail_id: str) -> None:
        pass


async def poll(mailhost, position, folder):
    """The poll that the Watcher file mailhost-watch-inbox imports. It lists the new mail
    of ``folder`` with the client of the sign-in."""
    return await mailhost.list_new_mail(position, folder)


@pytest.fixture(scope="module", autouse=True)
async def runtime(tmp_path_factory):
    """A launched engine on a database of its own, with the files above."""
    original_settings = get_settings()
    saved = {
        registry: dict(registry._items)
        for registry in (
            app_registry,
            service_registry,
            workflow_registry,
            instruction_registry,
        )
    }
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
    (data_dir / "manifests" / "scout-a-peer.yaml").write_text(AGENT_WORKFLOW_FILE)
    (data_dir / "manifests" / "review-a-change.yaml").write_text(REVIEW_CHANGE_FILE)
    (data_dir / "manifests" / "review-a-push.yaml").write_text(PUSH_REVIEW_FILE)
    (data_dir / "manifests" / "describe-a-peer.yaml").write_text(AGENT_STEP_FILE)
    (data_dir / "manifests" / "check-a-peer.yaml").write_text(STEP_FILE)
    (data_dir / "manifests" / "sum-up-a-peer.yaml").write_text(PROMPT_STEP_FILE)
    (data_dir / "manifests" / "check-any-peer.yaml").write_text(USES_WORKFLOW_FILE)
    (data_dir / "manifests" / "read-a-repo.yaml").write_text(REPO_WORKFLOW_FILE)
    (data_dir / "manifests" / "sum-sites.yaml").write_text(SITE_APP_FILE)
    (data_dir / "manifests" / "review-sites.yaml").write_text(REPO_SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "read-mail.yaml").write_text(MAIL_APP_FILE)
    (data_dir / "manifests" / "lead-desk.yaml").write_text(LEAD_DESK_APP_FILE)
    (data_dir / "manifests" / "track-brands.yaml").write_text(CHANGE_APP_FILE)
    (data_dir / "manifests" / "stock-shelves.yaml").write_text(SHELF_APP_FILE)
    (data_dir / "manifests" / "sort-parcels.yaml").write_text(PARCEL_APP_FILE)
    (data_dir / "manifests" / "watch-contenders.yaml").write_text(SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "sort-inboxes.yaml").write_text(SIGN_IN_SCHEDULE_APP_FILE)
    (data_dir / "manifests" / "follow-teams.yaml").write_text(FINISH_APP_FILE)
    (data_dir / "manifests" / "hide-scripts.yaml").write_text(HIDDEN_APP_FILE)
    (data_dir / "manifests" / "rate-a-team.yaml").write_text(RATE_WORKFLOW_FILE)
    (data_dir / "manifests" / "survey-a-repo.yaml").write_text(SURVEY_FILE)
    (data_dir / "manifests" / "look-at-a-repo.yaml").write_text(LOOK_FILE)
    (data_dir / "manifests" / "study-a-repo.yaml").write_text(STUDY_FILE)
    (data_dir / "manifests" / "scan-a-repo.yaml").write_text(SCAN_REPO_FILE)
    (data_dir / "manifests" / "review-a-team.yaml").write_text(REVIEW_TEAM_FILE)
    (data_dir / "manifests" / "check-a-team.yaml").write_text(CHECK_TEAM_FILE)
    (data_dir / "manifests" / "confirm-a-team.yaml").write_text(CONFIRM_TEAM_FILE)
    (data_dir / "manifests" / "scan-all-teams.yaml").write_text(SCAN_WORKFLOW_FILE)
    (data_dir / "manifests" / "file-scan-report.yaml").write_text(FILE_REPORT_WORKFLOW_FILE)
    (data_dir / "manifests" / "hear-pushes.yaml").write_text(EVENT_APP_FILE)
    (data_dir / "manifests" / "save-issues.yaml").write_text(SAVE_APP_FILE)
    (data_dir / "manifests" / "log-issues.yaml").write_text(LOG_APP_FILE)
    (data_dir / "manifests" / "mailhost-watch-inbox.yaml").write_text(
        MAIL_WATCHER_FILE.replace("MODULE", __name__)
    )
    (data_dir / "manifests" / "triage-mail.yaml").write_text(TRIAGE_APP_FILE)
    (data_dir / "manifests" / "sort-new-mail.yaml").write_text(SORT_WORKFLOW_FILE)
    (data_dir / "manifests" / "review-a-reply.yaml").write_text(REVIEW_WORKFLOW_FILE)
    (data_dir / "manifests" / "digest-the-week.yaml").write_text(DIGEST_WORKFLOW_FILE)
    (data_dir / "manifests" / "survey-the-week.yaml").write_text(SURVEY_WORKFLOW_FILE)
    (data_dir / "manifests" / "audit-the-week.yaml").write_text(AUDIT_WORKFLOW_FILE)
    (data_dir / "manifests" / "order-an-audit.yaml").write_text(AUDIT_CALLER_FILE)
    (data_dir / "manifests" / "order-audits.yaml").write_text(AUDITS_CALLER_FILE)
    (data_dir / "manifests" / "meeting-notes.yaml").write_text(MEETING_APP_FILE)
    (data_dir / "manifests" / "mailhost-list-new-mail.yaml").write_text(LIST_WATCHER_FILE)
    (data_dir / "manifests" / "file-bills.yaml").write_text(BILLS_APP_FILE)
    (data_dir / "manifests" / "thread-new-mail.yaml").write_text(THREAD_WORKFLOW_FILE)
    (data_dir / "manifests" / "acme-orders.yaml").write_text(ORDERS_SERVICE_FILE)
    (data_dir / "manifests" / "acme-new-orders.yaml").write_text(ORDERS_WATCHER_FILE)
    (data_dir / "manifests" / "confirm-new-orders.yaml").write_text(CONFIRM_WORKFLOW_FILE)
    (data_dir / "manifests" / "read-letters.yaml").write_text(LETTERS_APP_FILE)
    (data_dir / "manifests" / "read-new-mail.yaml").write_text(READ_WORKFLOW_FILE)
    (data_dir / "manifests" / "publish-a-post.yaml").write_text(PUBLISH_WORKFLOW_FILE)
    (data_dir / "manifests" / "publish-a-post-once.yaml").write_text(
        PUBLISH_WORKFLOW_FILE.replace("publish-a-post", "publish-a-post-once").replace(
            "    call:", "    once: true\n    call:"
        )
    )
    (data_dir / "manifests" / "post-creatives.yaml").write_text(CREATIVE_APP_FILE)
    (data_dir / "manifests" / "keep-clips.yaml").write_text(CLIPS_APP_FILE)
    (data_dir / "manifests" / "plan-trips.yaml").write_text(TRIP_APP_FILE)
    (data_dir / "manifests" / "check-codes.yaml").write_text(CODE_APP_FILE)
    (data_dir / "manifests" / "price-a-trip.yaml").write_text(PRICE_TRIP_FILE)
    (data_dir / "manifests" / "describe-a-trip.yaml").write_text(DESCRIBE_TRIP_FILE)
    (data_dir / "manifests" / "rate-a-place.yaml").write_text(RATE_PLACE_FILE)
    (data_dir / "manifests" / "visit-a-place.yaml").write_text(VISIT_PLACE_FILE)
    (data_dir / "manifests" / "run-desks.yaml").write_text(DESK_APP_FILE)
    (data_dir / "manifests" / "check-a-size.yaml").write_text(CHECK_SIZE_FILE)
    (data_dir / "manifests" / "count-all-desks.yaml").write_text(COUNT_DESKS_FILE)
    for name, call in (
        (REPLY_IN_PRIVATE, "instagram.send_private_reply"),
        (REPLY_IN_PUBLIC, "instagram.reply_to_comment"),
        (FACEBOOK_REPLY_IN_PRIVATE, "facebook_pages.send_private_reply"),
        (FACEBOOK_REPLY_IN_PUBLIC, "facebook_pages.reply_to_comment"),
    ):
        (data_dir / "manifests" / f"{name}.yaml").write_text(
            REPLY_WORKFLOW_FILE.replace("NAME", name).replace("CALL", call)
        )
    shutil.copy(Path(__file__).parent / "vendor-review.yaml", data_dir / "manifests")
    shutil.copy(Path(__file__).parent / "mailgun.yaml", data_dir / "manifests")
    restore_webhooks = snapshot_webhooks()

    # The events of the files. Their fields take any value, so a test can send a value
    # that a field of a record does not fit.
    class SitePushed(WebhookEvent):
        name = "site.pushed"
        repo: object
        to_default_branch: object
        paths: object
        branch: object

    class SiteTagged(WebhookEvent):
        name = "site.tagged"
        owner: object
        project: object
        files: object
        paths: object

    class SiteForked(WebhookEvent):
        name = "site.forked"
        repo: object
        is_fork: object
        author_is_bot: object
        author_can_write: object

    class LinkShared(WebhookEvent):
        name = "link.shared"
        host: object
        text: object
        tag: object

    class IssueSaved(WebhookEvent):
        name = "issue.saved"
        url: object
        title: object
        brief: object
        due: object
        board: object
        seen: object

    class IssueFiled(WebhookEvent):
        name = "issue.filed"
        url: object
        kind: object
        board: object
        brief: object
        is_fork: object
        author_is_bot: object
        author_can_write: object

    class IssueCommented(WebhookEvent):
        name = "issue.commented"
        url: object
        comment_id: object
        text: object
        author: object
        visible: object

    class CommentEdited(WebhookEvent):
        name = "comment.edited"
        issue_url: object
        comment_id: object
        text: object
        author: object

    class DeskSaved(WebhookEvent):
        name = "desk.saved"
        code: object
        note: object
        color: object

    class DeskHeard(WebhookEvent):
        name = "desk.heard"
        code: object
        note: object
        color: object
        people: object
        part: object
        is_open: object

    class Pushes(Webhook):
        """Publishes the event ``event`` of the body with its ``facts``, as the GitHub user
        ``person``, and then raises the error ``fail`` of the body, if any. It publishes the
        facts as they are, so a delivery can lack a field, as the event of a Watcher file
        can."""

        provider = "github"
        category = "file-pushes"

        async def request_is_authentic(self):
            return True

        def get_delivery_key(self):
            return self.data["key"]

        def get_action(self):
            return "push"

        def get_actor_id(self):
            return self.data["person"]

        async def on_push(self):
            await publish(db_session(), self.data["event"], **self.data["facts"])
            if fail := self.data.get("fail"):
                raise {"error": RuntimeError("down"), "refused": PermissionDenied("refused")}[fail]
            return JSONResponse({"ok": True})

    media = MediaClient()

    class Media(Service):
        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

        @classmethod
        async def get_client(cls) -> MediaClient:
            return media

    class Mailhost(Service):
        """A service that people sign in to, and whose host takes their sign-in."""

        host = "api.mailhost.example"

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://login.mailhost.example/authorize",
                token_endpoint="https://login.mailhost.example/token",
                identity_endpoint="https://login.mailhost.example/me",
                identity_key="email",
                access={"read": ("mail.read",), "compose": ("mail.compose",)},
            )

        @classmethod
        async def get_client(cls, connection) -> MailClient:
            return MailClient(await connection.get_access_token())

    # Steps of the files call Postiz, Instagram and Facebook Pages, which no app of the suite
    # loads.
    service_registry.register(import_module("druks.services.postiz").Postiz)
    service_registry.register(import_module("druks.services.instagram").Instagram)
    service_registry.register(import_module("druks.services.facebook_pages").FacebookPages)
    configure_settings(
        Settings(  # pyright: ignore[reportCallIssue]
            database_url=URL, data_dir=data_dir, urls=Urls(mcp_url="https://druks.example/mcp")
        )
    )
    original_files, original_definitions = FileSet.given, get_definitions()
    FileSet.given = read_manifests(data_dir / "manifests")
    loader.load_installed_apps()
    workflow = get_workflow("run_peers.score_peer")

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

    class Hold(Workflow):
        """Works on a Peer until a test sets ``released``. A Peer has one run of it at a
        time, so a second start on the Peer gets the run that goes on."""

        app = ""
        kind = "hold-a-peer"
        subject = workflow.subject
        released = asyncio.Event()

        async def run_multistep(self) -> None:
            await Hold.released.wait()

    class Caller(Workflow):
        """Starts each start of ``independent`` and waits for none. Then it starts each
        start of ``called`` as a ``uses`` step does, and waits for each."""

        app = ""
        kind = "call-listed"

        async def run_multistep(self, called: list[dict], independent: list[dict]) -> None:
            await Start.start_listed(independent)
            for started in await Start.start_listed(called, is_called=True):
                await (await DBOS.retrieve_workflow_async(started.run_id)).get_result()

    class Publisher(Workflow):
        """Publishes the event ``name`` with the values ``facts`` in its body, as the run of a
        watcher does."""

        app = ""
        kind = "publish-an-event"

        async def run_multistep(self, name: str, facts: dict) -> None:
            async with step_session() as session:
                await publish(session, name, **facts)

    schema_engine = create_engine(URL)
    init_db(schema_engine)
    with Session(schema_engine) as session:
        # A run gives its times in the time zone of its account.
        session.add(Account(username="op@example.com", is_default=True, timezone="Asia/Kolkata"))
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
                for name in ("alpha", "beta")
            ],
        )
    init_dbos()
    await launch()
    try:
        yield SimpleNamespace(
            engine=engine,
            workflow=workflow,
            relay=Relay,
            hold=Hold,
            caller=Caller,
            publisher=Publisher,
            media=media,
        )
    finally:
        shutdown()
        await engine.dispose()
        configure_settings(original_settings)
        FileSet.given = original_files
        set_definitions(original_definitions)
        restore_webhooks()
        for registry, items in saved.items():
            registry._items.clear()
            registry._items.update(items)
        restore_apps()
        for name in set(Base.metadata.tables) - tables:
            Base.metadata.remove(Base.metadata.tables[name])
        for name in [name for name in sys.modules if name.startswith("druks_manifest_")]:
            del sys.modules[name]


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


@pytest_asyncio.fixture(loop_scope="module")
async def box(runtime, monkeypatch):
    """The fake boxes of a run. A test gives it what its scripts, as ``script``, and its
    agent answer. Each box that a run asks for is a new one, ``host-1`` and up. ``log``
    holds when each box started, ran an agent, gave Druks a file and was released.
    ``secrets`` holds the entries that each box started with. ``checkouts`` holds each git
    command of a clone, with its box. ``uploads`` holds each file that Druks put in a box,
    with its box and its path there, and a test gives in ``outputs`` the bytes of each
    file that a box holds, by its path. Each other path names no file of the box.

    A box that the agents of a workflow share is such a box too. ``agents`` holds the box,
    the work folder and the run of each agent call, and ``emptied`` holds each work folder
    that Druks emptied, with its box. A box that a test adds to ``lost`` is gone."""
    host = SimpleNamespace(
        log=[], secrets=[], checkouts=[], uploads=[], outputs={}, agents=[], emptied=[], lost=set()
    )

    def get_handle(host_id):
        record = SimpleNamespace(id=host_id, ssh_username="root")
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
            if command[-1].startswith("rm -rf "):
                host.emptied.append((each.id, each.work_root))
                return subprocess.CompletedProcess(command, 0, "", "")
            return await host.script(command, **kwargs)

        async def run_agent(*args, **kwargs):
            host.log.append(("agent", each.id))
            host.agents.append((each.id, each.work_root, DBOS.workflow_id))
            return await host.run_agent(*args, **kwargs)

        async def upload_file(*, local, remote, mode=0o600):
            host.uploads.append((each.id, remote, local.read_bytes()))

        async def download(*, remote, local, workspace_root="", max_bytes=0):
            host.log.append(("download", each.id))
            if remote not in host.outputs:
                raise SandboxDownloadError(f"druks-sandbox: reported file is missing: {remote}")
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(host.outputs[remote])

        each.exec = exec
        each.run_agent = run_agent
        each.upload_file = upload_file
        each.download = download
        return each

    def start(secrets):
        host.secrets.append(secrets)
        opened = sum(event == "start" for event, _ in host.log)
        host.log.append(("start", f"host-{opened + 1}"))
        return get_handle(f"host-{opened + 1}")

    @asynccontextmanager
    async def ephemeral(self, *, idempotency_key=None, secrets=None, **_kwargs):
        each = start(secrets)
        try:
            yield each
        finally:
            host.log.append(("release", each.id))

    async def provision(self, *, secrets=None, **_kwargs):
        return start(secrets)

    @asynccontextmanager
    async def attach(self, *, host_id):
        if host_id in host.lost:
            raise HostGone(f"sandbox host {host_id} no longer exists")
        yield get_handle(host_id)

    async def release(self, *, host_id):
        host.log.append(("release", host_id))

    @asynccontextmanager
    async def lease(self, *, host_id):
        yield

    monkeypatch.setattr("druks.sandbox.client.Client.ephemeral", ephemeral)
    monkeypatch.setattr("druks.sandbox.client.Client.provision", provision)
    monkeypatch.setattr("druks.sandbox.client.Client.attach", attach)
    monkeypatch.setattr("druks.sandbox.client.Client.release", release)
    monkeypatch.setattr("druks.sandbox.client.Client.lease", lease)
    yield host
    # A run that a test started and did not wait for would open its boxes in the next test.
    going = select(Run.id).where(Run.state.in_((RunState.SCHEDULED, RunState.RUNNING)))
    async with asyncio.timeout(15), get_session(runtime.engine) as session:
        while await session.scalar(going.limit(1)):
            await asyncio.sleep(0.1)


def printing(answer: dict) -> subprocess.CompletedProcess:
    """A command that prints ``answer`` as JSON and ends well."""
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(answer), stderr="")


def admin_api() -> FastAPI:
    """The routes of the installed apps, called as an admin."""
    api = FastAPI()
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    loader.load(api)
    api.dependency_overrides[current_account] = admin_account
    return api


async def list_shown_steps(run_id):
    """The steps that the page of the run ``run_id`` shows to an admin."""
    api = admin_api()
    api.include_router(runs_api.router)
    async with asgi_client(api) as client:
        return (await client.get(f"/api/runs/{run_id}")).json()["steps"]


async def read_texts(engine, workflow, run_id) -> dict[str, str]:
    """The text answers of the run ``run_id`` of ``workflow``, as its page shows them."""
    async with get_session(engine) as session:
        catalog = await Catalog.current(session)
        record = catalog.workflows[workflow.kind]
        steps = await RunSteps.read(session, record, await session.get(Run, run_id))
        return steps.list_texts()


async def add_row(engine, model, **values):
    table = model.__table__
    async with get_session(engine) as session:
        row_id = await session.scalar(insert(table).values(values).returning(table.c.id))
        await session.commit()
        return await session.get(model, row_id)


async def list_ended_runs(runtime, kind, row) -> list[Run]:
    """The runs of the workflow ``kind`` on ``row``, each once it ended."""
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, row.identity["app"], row.subject_type, str(row.id), kind=kind
        )
    return [await wait_for_the_end(runtime.engine, run.id) for run in runs]


async def list_feed_lines(runtime, event, row) -> list[str]:
    """What the feed of ``row`` says for each event ``event``, oldest first."""
    async with get_session(runtime.engine) as session:
        lines = await session.scalars(
            select(Event.payload["summary"].astext)
            .where(
                Event.type == event,
                Event.subject_type == row.subject_type,
                Event.subject_id == str(row.id),
            )
            .order_by(Event.id)
        )
        return lines.all()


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
        assert await session.scalar(select(table.c.stars).where(table.c.id == peer.id)) == 12
    assert await list_feed_lines(runtime, "fields.written", peer) == ["score: stars"]
    assert await get_result(runtime.engine, run_id) == {"note": "busy"}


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


async def test_a_script_step_shows_its_label_only_while_its_script_runs(runtime, box):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/phase")
    running, release = asyncio.Event(), asyncio.Event()
    answers = iter([{"note": "busy"}, {"stars": 12}])

    async def script(command, **kwargs):
        running.set()
        await release.wait()
        return printing(next(answers))

    box.script = AsyncMock(side_effect=script)

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    async with asyncio.timeout(15):
        await running.wait()
    phase = await get_run_phase(run_id)
    release.set()
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (phase, run.state, run.phase) == ("Look", RunState.FINISHED, None)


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

    plans = [
        {"code": "team", "summary": None, "tier": "team"},
        {"code": "enterprise", "summary": "Call us", "tier": "enterprise"},
    ]
    box.script = AsyncMock(return_value=printing({"plans": plans}))

    run = await wait_for_the_end(runtime.engine, await review.start(subject=buyer))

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
    assert await list_feed_lines(runtime, "fields.written", buyer) == [
        "read: plans (1 added, 1 updated)"
    ]


async def test_a_call_saves_the_list_of_its_answer_as_rows_by_key(runtime):
    workflow = get_workflow("keep_clips.import_clips")
    clip_class = sys.modules[workflow.__module__].Clip
    reel = await add_row(runtime.engine, workflow.subject, name="launch")

    for _ in range(2):
        run = await wait_for_the_end(runtime.engine, await workflow.start(subject=reel))
        assert (run.state, run.failure) == (RunState.FINISHED, None)

    assert await list_rows(runtime.engine, clip_class, "code", "title", _reel_id=reel.id) == [
        ("intro", "Intro"),
        ("outro", "Outro"),
    ]


async def test_a_list_of_maps_saves_rows_by_the_name_of_the_record_field(runtime):
    save = get_workflow("run_peers.save_peers")
    product = await add_row(runtime.engine, save.subject, repo="getdruks/scores")

    run_id = await save.start({"number": 12, "score": 4.5}, subject=product)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(
        runtime.engine, runtime.workflow.subject, "repo", "stars", _product_id=product.id
    ) == [("12", 4.5), ("new", 0)]


async def test_an_empty_template_in_a_map_keeps_the_field_of_a_known_row(runtime):
    save = get_workflow("run_peers.save_peers")
    product = await add_row(runtime.engine, save.subject, repo="getdruks/known")
    peers = runtime.workflow.subject
    await add_row(runtime.engine, peers, repo="17", stars=8, _product_id=product.id)

    run_id = await save.start({"number": 17}, subject=product)
    _, ask = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert ask["context"][0]["rows"][0]["cells"][1]["text"] == ""
    assert await list_rows(runtime.engine, peers, "repo", "stars", _product_id=product.id) == [
        ("17", 8),
        ("new", 0),
    ]


async def test_a_map_that_fills_no_key_fails_before_the_step_saves_rows(runtime):
    save = get_workflow("run_peers.save_peers")
    product = await add_row(runtime.engine, save.subject, repo="getdruks/no-key")
    peers = runtime.workflow.subject

    run = await wait_for_the_end(runtime.engine, await save.start(subject=product))

    assert run.state == RunState.FAILED
    assert "peers.0.repo: Field required" in run.failure
    assert await list_rows(runtime.engine, peers, "repo", _product_id=product.id) == []


async def test_a_script_that_gives_back_a_listed_approval_keeps_its_values(runtime, box):
    update_desk = get_workflow("run_peers.update_desk")
    product = get_workflow("run_peers.read_product").subject
    desk = await add_row(runtime.engine, update_desk.subject, code="approved")
    approval = {"by": "op@example.com", "at": datetime.now(UTC).isoformat()}
    stored_approval = approval | {"values": {"repo": "getdruks/druks"}}
    await add_row(
        runtime.engine,
        product,
        repo="getdruks/druks",
        title="Old",
        approval=stored_approval,
        _desk_id=desk.id,
    )

    async def change_title(command, **kwargs):
        [row] = json.loads(kwargs["stdin"])["record"]["products"]
        return printing({"products": [row | {"title": "New"}]})

    box.script = AsyncMock(side_effect=change_title)
    run = await wait_for_the_end(runtime.engine, await update_desk.start(subject=desk))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [read] = list_stdins(box, "update")
    assert read["record"]["products"][0]["approval"] == approval
    assert await list_rows(runtime.engine, product, "title", "approval", _desk_id=desk.id) == [
        ("New", stored_approval)
    ]


async def test_remove_matches_rows_of_its_own_list_against_the_record_and_the_run(runtime):
    drop = get_workflow("run_peers.drop_products")
    product = get_workflow("run_peers.read_product").subject
    desk = await add_row(runtime.engine, drop.subject, code="tools", label="Old")
    other = await add_row(runtime.engine, drop.subject, code="other")
    await add_row(runtime.engine, product, repo="first", title="Old", _desk_id=desk.id)
    await add_row(runtime.engine, product, repo="second", title="New", _desk_id=desk.id)
    await add_row(runtime.engine, product, repo="third", title="Old", _desk_id=desk.id)
    await add_row(runtime.engine, product, repo="fourth", title="Old", _desk_id=desk.id)
    await add_row(runtime.engine, product, repo="first", title="Old", _desk_id=other.id)

    run_id = await drop.start({"repos": ["first", "second", "third"]}, subject=desk)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, product, "repo", _desk_id=desk.id) == [
        ("second",),
        ("fourth",),
    ]
    assert await list_rows(runtime.engine, product, "repo", _desk_id=other.id) == [("first",)]
    assert await list_feed_lines(runtime, "fields.written", desk) == ["drop: products (2 removed)"]


async def test_a_listed_row_keeps_each_field_that_the_answer_leaves_out(runtime, box):
    review = get_workflow("vendor_review.review_buyer")
    plan_class = sys.modules[review.__module__].Plan
    buyer = await add_row(runtime.engine, review.subject, name="partial")
    team = await add_row(runtime.engine, plan_class, code="team", tier="free", _buyer_id=buyer.id)

    async def summarize_meanwhile(*_args, **_kwargs):
        # Another run writes the summary while the box of this step runs.
        table = plan_class.__table__
        async with get_session(runtime.engine) as session:
            await session.execute(
                update(table).where(table.c.id == team.id).values(summary="Written meanwhile")
            )
            await session.commit()
        return printing({"plans": [{"code": "team", "tier": "team"}, {"code": "solo"}]})

    box.script = AsyncMock(side_effect=summarize_meanwhile)

    run = await wait_for_the_end(runtime.engine, await review.start(subject=buyer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    columns = ("code", "summary", "tier")
    assert await list_rows(runtime.engine, plan_class, *columns, _buyer_id=buyer.id) == [
        ("team", "Written meanwhile", "team"),
        ("solo", None, None),
    ]


async def test_a_whole_listed_row_writes_only_the_fields_the_step_changed(runtime, box):
    review = get_workflow("vendor_review.review_buyer")
    plan = sys.modules[review.__module__].Plan
    buyer = await add_row(runtime.engine, review.subject, name="whole")
    for code, tier in (("first", "free"), ("second", "free"), ("third", "team")):
        await add_row(runtime.engine, plan, code=code, tier=tier, _buyer_id=buyer.id)

    async def change_plans(command, **kwargs):
        first, second, third = json.loads(kwargs["stdin"])["record"]["plans"]
        table = plan.__table__
        async with session_scope(runtime.engine) as session:
            await session.execute(
                update(table).where(table.c["_buyer_id"] == buyer.id).values(summary="New")
            )
        return printing({"plans": [third, second | {"tier": None}, first | {"tier": "team"}]})

    box.script = AsyncMock(side_effect=change_plans)
    run = await wait_for_the_end(runtime.engine, await review.start(subject=buyer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, plan, "code", "summary", "tier", _buyer_id=buyer.id) == [
        ("first", "New", "team"),
        ("second", "New", None),
        ("third", "New", "team"),
    ]
    assert await list_feed_lines(runtime, "fields.written", buyer) == ["read: plans (2 updated)"]


async def test_a_listed_row_that_leaves_out_its_key_fails_the_run(runtime, box):
    review = get_workflow("vendor_review.review_buyer")
    buyer = await add_row(runtime.engine, review.subject, name="keyless")
    box.script = AsyncMock(return_value=printing({"plans": [{"tier": "team"}]}))

    run = await wait_for_the_end(runtime.engine, await review.start(subject=buyer))

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'read' of the workflow 'vendor_review.review_buyer' printed an answer that "
        "does not fit its outputs: plans.0.code: Field required. Print one JSON object with "
        "the outputs of the step, and write each other line to stderr.",
    )


async def test_an_agent_changes_only_the_fields_that_writes_names(runtime, box):
    tier = get_workflow("vendor_review.tier_buyer")
    plan_class = sys.modules[tier.__module__].Plan
    buyer = await add_row(runtime.engine, tier.subject, name="tiered")
    for code, stored_tier in [("team", "free"), ("pro", "team")]:
        await add_row(
            runtime.engine,
            plan_class,
            code=code,
            summary="Kept",
            tier=stored_tier,
            _buyer_id=buyer.id,
        )
    plans = [
        {"code": "team", "tier": "team"},
        {"code": "pro", "tier": None},
        {"code": "solo", "tier": "free"},
    ]
    box.run_agent = answering({"plans": plans}, agent="vendor_review.tier_plans")

    run = await wait_for_the_end(runtime.engine, await tier.start(subject=buyer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    columns = ("code", "summary", "tier")
    assert await list_rows(runtime.engine, plan_class, *columns, _buyer_id=buyer.id) == [
        ("team", "Kept", "team"),
        ("pro", "Kept", None),
        ("solo", None, "free"),
    ]


async def test_an_answer_replaces_the_rows_of_a_listed_record_with_no_key(runtime, box):
    read = get_workflow("run_peers.read_product")
    sighting_class = sys.modules[read.__module__].Sighting
    product = await add_row(runtime.engine, read.subject, repo="getdruks/seen")
    for place in ("Pune", "Oslo"):
        await add_row(runtime.engine, sighting_class, place=place, _product_id=product.id)
    box.script = AsyncMock(return_value=printing({"sightings": [{"place": "Lima"}]}))

    run = await wait_for_the_end(runtime.engine, await read.start(subject=product))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, sighting_class, "place", _product_id=product.id) == [
        ("Lima",)
    ]
    assert await list_feed_lines(runtime, "fields.written", product) == [
        "read: sightings (2 removed, 1 added)"
    ]


async def test_a_run_that_reads_and_writes_rows_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, box
):
    """A replay finds the answer of a checkpoint by its place and its name, so a change of
    one of them breaks each run that goes on.

    The starts of a write name no start of ``count_room``: a step reports only the row
    that lists the books for it, and each of these books is in the list of a room too."""
    stock = get_workflow("stock_shelves.stock_shelf")
    records = sys.modules[stock.__module__]
    attic = await add_row(runtime.engine, records.Room, code="attic")
    shelf = await add_row(runtime.engine, records.Shelf, code="a1", label="Old")
    on_shelf = {"shelf": shelf.id, "_shelf_id": shelf.id}
    in_room = {"room": attic.id, "_room_id": attic.id}
    await add_row(runtime.engine, records.Book, title="Dune", stage="old", **on_shelf, **in_room)
    emma = await add_row(runtime.engine, records.Book, title="Emma", stage="new", **on_shelf)
    given = [
        {"title": "Emma", "stage": "read", "room": "attic"},
        {"title": "Ulysses", "stage": "new", "shelf": "a1", "room": "attic"},
    ]
    box.script = AsyncMock(return_value=printing({"label": "Top", "books": given}))

    run_id = await stock.start({"floor": 2}, subject=shelf)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    columns = ("id", "title", "stage", "shelf", "_shelf_id", "room", "_room_id")
    books = await list_rows(runtime.engine, records.Book, *columns)
    ulysses_id = books[-1][0]
    in_both = (shelf.id, shelf.id, attic.id, attic.id)
    assert books == [
        (emma.id, "Emma", "read", *in_both),
        (ulysses_id, "Ulysses", "new", *in_both),
    ]
    assert await list_rows(runtime.engine, records.Shelf, "floor", "label", id=shelf.id) == [
        (2, "Top")
    ]

    def starts(name, row_id, key):
        return {
            "workflow": f"stock_shelves.{name}",
            "release": get_definitions().release_id,
            "row": row_id,
            "key": key,
            "inputs": {},
            "account": None,
            "label": f"{name} on row {row_id}",
        }

    def is_started(name):
        kind = f"stock_shelves.{name}"
        return [f"{kind}.can_use_app", f"{kind}.join_waiting", kind]

    told = ["fields.written", "fields.written:propagate"]
    count_shelf = starts("count_shelf", shelf.id, "a1")
    recorded = await get_dbos_client().list_workflow_steps_async(run_id)
    assert [step["function_name"] for step in recorded] == [
        "run.running",
        "run.running:propagate",
        "stock_shelves.stock_shelf.run.values",
        *told,
        *is_started("count_shelf"),
        "stock_shelves.stock_shelf.step.stock",
        "stock_shelves.stock_shelf.step.stock.write",
        *told,
        *is_started("count_shelf"),
        *is_started("read_book"),
        *is_started("read_book"),
        "stock_shelves.stock_shelf.step.drop",
        "stock_shelves.stock_shelf.step.drop.write",
        *told,
        *is_started("count_shelf"),
        "run.finished",
        "run.finished:propagate",
    ]
    assert [
        step["output"]
        for step in recorded
        if step["function_name"].startswith("stock_shelves.stock_shelf.")
    ] == [
        {
            "values": {"floor": 2} | await get_times(runtime.engine, run_id),
            "written": ["floor"],
            "starts": [count_shelf],
        },
        {
            "record": {
                "code": "a1",
                "floor": 2,
                "label": "Old",
                "books": [
                    {"title": "Dune", "stage": "old", "shelf": shelf.id, "room": attic.id},
                    {"title": "Emma", "stage": "new", "shelf": shelf.id, "room": None},
                ],
            },
            "answers": [{"label": "Top", "books": given}],
        },
        {
            "answer": {"label": "Top", "books": given},
            "left_out": [],
            "written": ["label", "books (1 added, 1 updated)"],
            "starts": [
                count_shelf,
                starts("read_book", emma.id, "Emma"),
                starts("read_book", ulysses_id, "Ulysses"),
            ],
        },
        {"keys": ["Dune"]},
        {"answer": {}, "written": ["books (1 removed)"], "starts": [count_shelf]},
    ]


async def test_a_change_by_one_answer_starts_its_workflow_when_another_answer_writes_the_row_too(
    runtime, box
):
    sort = get_workflow("sort_parcels.sort_room")
    records = sys.modules[sort.__module__]
    room = await add_row(runtime.engine, records.Room, code="attic")
    shelf = await add_row(runtime.engine, records.Shelf, code="a1", _room_id=room.id)
    parcel = await add_row(
        runtime.engine, records.Parcel, title="Dune", _room_id=room.id, _shelf_id=shelf.id
    )
    answer = {
        "parcels": [{"title": "Dune", "weight": 2}],
        "shelves": [{"code": "a1", "parcels": [{"title": "Dune", "color": "red"}]}],
    }
    box.script = AsyncMock(return_value=printing(answer))

    run_id = await sort.start(subject=room)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, records.Parcel, "id", "weight", "color") == [
        (parcel.id, 2, "red")
    ]
    [weighed] = await list_ended_runs(runtime, "sort_parcels.weigh_parcel", parcel)
    assert weighed.state == RunState.FINISHED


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


async def test_a_step_with_an_empty_need_is_skipped_and_the_step_below_runs(runtime, box):
    box.script = AsyncMock(return_value=printing({}))

    peer, run = await start_pricing(runtime, "getdruks/skip", amount=5)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_feed_lines(runtime, "step.skipped", peer) == ["publish"]
    # The one box is the box of ``close``, and ``publish`` gave the run no answer.
    assert box.script.await_count == 1


async def test_the_page_of_a_run_shows_each_step_with_its_state_and_what_it_gave(runtime, box):
    box.script = AsyncMock(return_value=subprocess.CompletedProcess([], 1, "", "No paper."))

    _peer, run = await start_pricing(runtime, "getdruks/shown", amount=5, currency="eur")

    total, publish, close = await list_shown_steps(run.id)
    assert (total["name"], total["state"], total["error"]) == ("total", "finished", None)
    assert total["gave"] == {"price": "5 EUR", "stars": 5, "code": "5"}
    assert (publish["name"], publish["state"], publish["gave"]) == ("publish", "skipped", {})
    assert (close["name"], close["state"], close["gave"]) == ("close", "failed", {})
    assert close["error"] == run.failure


async def test_the_page_of_a_retry_shows_what_the_steps_it_kept_gave(runtime, box):
    box.script = AsyncMock(
        side_effect=[subprocess.CompletedProcess([], 1, "", "No paper."), printing({})]
    )
    _peer, run = await start_pricing(runtime, "getdruks/shown-again", amount=5, currency="eur")

    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run.id)).retry()
    assert (await wait_for_the_end(runtime.engine, retry_id)).state == RunState.FINISHED

    steps = await list_shown_steps(retry_id)
    assert [(step["name"], step["state"]) for step in steps] == [
        ("total", "finished"),
        ("publish", "skipped"),
        ("close", "finished"),
    ]
    assert steps[0]["gave"] == {"price": "5 EUR", "stars": 5, "code": "5"}


async def test_the_page_of_a_run_shows_no_value_of_a_hidden_field(runtime, box):
    visit = {"name": "First", "raw": "raw visit"}
    answer = {"summary": "A map.", "script": "read()", "visits": [visit]}
    box.script = AsyncMock(return_value=printing(answer))
    read = get_workflow("hide_scripts.read_place")
    place = await add_row(runtime.engine, read.subject, name="Atlas")

    run = await wait_for_the_end(runtime.engine, await read.start(subject=place))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [step] = await list_shown_steps(run.id)
    assert step["gave"] == {"summary": "A map.", "visits": [{"name": "First"}]}
    assert await read_texts(runtime.engine, read, run.id) == {"summary": "A map."}
    assert await list_rows(runtime.engine, read.subject, "script", id=place.id) == [("read()",)]


async def wait_for_phase(run_id, phase):
    async with asyncio.timeout(15):
        while await get_run_phase(run_id) != phase:
            await asyncio.sleep(0.05)


async def test_repeat_releases_the_box_and_writes_the_answer_before_the_wait(runtime, box):
    workflow = get_workflow("run_peers.watch_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/wait")
    box.script = AsyncMock(side_effect=[printing({"stars": 1}), printing({"stars": 2})])

    run_id = await workflow.start({"target": 2}, subject=peer)
    await wait_for_phase(run_id, "Waiting for try 2 of count")

    assert box.log == [("start", "host-1"), ("release", "host-1")]
    assert await list_feed_lines(runtime, "fields.written", peer) == ["count: stars"]
    assert await get_result(runtime.engine, run_id) == {"message": "2 stars"}
    assert list_stdins(box, "count")[1]["record"]["stars"] == 1
    assert await list_feed_lines(runtime, "step.announced", peer) == ["Counted 2. Saved 2."]


async def test_repeat_fails_after_the_last_try_and_names_the_condition(runtime, box):
    workflow = get_workflow("run_peers.watch_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/limit")
    box.script = AsyncMock(return_value=printing({"stars": 1}))

    run_id = await workflow.start({"target": 2}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'count' did not meet its condition after 3 tries. "
        "Check '{{ workflow.stars >= workflow.target and record.stars == workflow.stars }}'.",
    )
    assert box.script.await_count == 3
    assert await list_feed_lines(runtime, "step.announced", peer) == []


async def test_repeat_stops_at_a_script_error(runtime, box):
    workflow = get_workflow("run_peers.watch_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/error")
    box.script = AsyncMock(
        side_effect=[printing({"stars": 1}), subprocess.CompletedProcess([], 1, "", "No count.")]
    )

    run_id = await workflow.start({"target": 2}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.state == RunState.FAILED
    assert run.failure.endswith("The end of its stderr:\nNo count.")
    assert box.script.await_count == 2


async def test_a_replay_during_repeat_reuses_the_finished_tries_and_wait(runtime, box):
    workflow = get_workflow("run_peers.watch_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/replay")
    box.script = AsyncMock(side_effect=[printing({"stars": count}) for count in (1, 2, 3)])

    run_id = await workflow.start({"target": 3}, subject=peer)
    await wait_for_phase(run_id, "Waiting for try 3 of count")
    await replay(run_id)

    assert await get_result(runtime.engine, run_id) == {"message": "3 stars"}
    assert box.script.await_count == 3
    checkpoints = await get_dbos_client().list_workflow_steps_async(run_id)
    assert [step["function_name"] for step in checkpoints].count("DBOS.sleep") == 2


async def test_when_skips_the_false_step_and_runs_the_true_step(runtime, box):
    workflow = get_workflow("watch_contenders.choose")
    row = await add_row(runtime.engine, workflow.subject, repo="second")
    box.script = AsyncMock(return_value=printing({}))

    run = await wait_for_the_end(runtime.engine, await workflow.start(subject=row))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_feed_lines(runtime, "step.skipped", row) == ["first"]
    box.script.assert_awaited_once()
    given = json.loads(box.script.await_args.kwargs["stdin"])
    assert not given["record"]["due"] and "due" not in given["workflow"]


async def test_an_empty_need_skips_the_step_before_when_reads_the_missing_time(runtime):
    workflow = get_workflow("watch_contenders.check_deadline")
    row = await add_row(runtime.engine, workflow.subject, repo="no-deadline")

    run = await wait_for_the_end(runtime.engine, await workflow.start(subject=row))

    assert run.state == RunState.FINISHED
    assert await list_feed_lines(runtime, "step.skipped", row) == ["expired"]


async def test_a_time_field_after_now_skips_the_failure(runtime):
    workflow = get_workflow("watch_contenders.check_deadline")
    row = await add_row(
        runtime.engine, workflow.subject, repo="later", due=datetime.now(UTC) + timedelta(days=1)
    )

    run = await wait_for_the_end(runtime.engine, await workflow.start(subject=row))

    assert run.state == RunState.FINISHED
    assert await list_feed_lines(runtime, "step.skipped", row) == ["expired"]


async def test_fail_ends_the_run_with_the_text_of_its_template(runtime):
    workflow = get_workflow("watch_contenders.check_deadline")
    row = await add_row(
        runtime.engine, workflow.subject, repo="past", due=datetime.now(UTC) - timedelta(days=1)
    )

    run = await wait_for_the_end(runtime.engine, await workflow.start(subject=row))

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The time for past has passed. Set a later time.",
    )
    [line] = await list_activity(row, app="watch_contenders")
    assert (line["mark"], line["text"]) == ("failure", run.failure)


async def test_a_pattern_that_does_not_compile_fails_the_step_with_the_reason(runtime):
    workflow = get_workflow("hear_pushes.read_link")
    run_id = await workflow.start({"link": "/d/abc", "tag": "a", "pattern": "["}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.state == RunState.FAILED
    assert "cannot fill 'fail'" in run.failure
    assert "pattern '[' (unterminated character set" in run.failure


async def test_a_duration_moves_a_time_and_the_next_step_reads_it_as_a_time(runtime):
    workflow = get_workflow("watch_contenders.plan")
    due = datetime.now(UTC)
    row = await add_row(runtime.engine, workflow.subject, repo="plan", due=due)

    run_id = await workflow.start({"earliest": due.isoformat()}, subject=row)
    result = await get_result(runtime.engine, run_id)

    planned = datetime.fromisoformat(result["planned"])
    assert due <= planned <= datetime.now(UTC)
    assert datetime.fromisoformat(result["send_at"]) == planned + timedelta(minutes=2)
    assert result["message"] == f"Send on {result['send_at'][:10]}"


async def test_a_replay_keeps_the_time_of_the_prompt_in_the_answer(runtime, box):
    workflow = get_workflow("watch_contenders.inspect_contender")
    row = await add_row(runtime.engine, workflow.subject, repo="inspect")
    box.run_agent = AsyncMock(
        return_value=make_agent_result(
            {"note": "Check the plan."}, agent="watch_contenders.inspect"
        )
    )

    run_id = await workflow.start(subject=row)
    await wait_for_the_ask(runtime.engine, run_id)
    prompt = box.run_agent.await_args.kwargs["prompt"]
    await replay(run_id)
    await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {})

    result = await get_result(runtime.engine, run_id)
    assert prompt == f"Check at {result['stamp']}."
    assert datetime.fromisoformat(result["stamp"]).tzinfo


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
    feed = await list_feed_lines(runtime, "fields.written", peer)
    return row, feed, json.loads(box.script.await_args.kwargs["stdin"])["workflow"]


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


async def test_an_instruction_keeps_a_change_made_while_the_agent_worked(runtime, box):
    workflow = get_workflow("run_peers.review_peer")
    peer = await add_row(runtime.engine, workflow.subject, repo="getdruks/review", stars=9)

    async def review_peer(*args, **kwargs):
        table = workflow.subject.__table__
        async with session_scope(runtime.engine) as session:
            await session.execute(update(table).where(table.c.id == peer.id).values(stars=10))
        return make_agent_result(SECOND_ANSWER, agent="run_peers.review")

    box.run_agent = AsyncMock(side_effect=review_peer)
    answering_scripts(box)
    run_id = await workflow.start({"title": "Druks"}, subject=peer)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [close] = list_stdins(box, "cat")
    assert (close["record"]["stars"], close["workflow"]["stars"]) == (10, 9)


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
    assert not first.args[0].continued_session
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


async def test_a_run_that_stops_in_the_write_of_a_script_step_runs_its_script_once(
    runtime, box, monkeypatch
):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/script-write")
    box.script = AsyncMock(side_effect=[printing({"note": "busy"}), printing({"stars": 12})])
    peers = runtime.workflow.subject
    get_link_columns = peers.get_link_columns
    # The process stops in the write of the step that writes 'stars', after its script
    # printed.
    stopped = AsyncMock(side_effect=[asyncio.CancelledError()])
    monkeypatch.setattr(peers, "get_link_columns", stopped)

    run_id = await runtime.workflow.start({"title": "Druks"}, subject=peer)
    deadline = asyncio.get_event_loop().time() + 15
    while not stopped.await_count and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    monkeypatch.setattr(peers, "get_link_columns", get_link_columns)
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
    assert not box.run_agent.await_args_list[1].args[0].continued_session


@pytest.fixture
async def scout(runtime):
    """The saved agent that the Workflow file ``scout-a-peer`` names, for one test."""
    async with get_session(runtime.engine) as session:
        agent = Agent(
            name="Peer scout",
            slug="peer-scout",
            description="Scouts peers.",
            instructions="Name only public repositories.",
            skills=["beta"],
            # The names of MCP servers. A service with a sign-in adds facts to the prompt.
            services=["tracker", "notes"],
            harness="claude",
            model="anthropic/claude-opus-4-7",
            owner_id=await session.scalar(select(Account.id).where(Account.is_default)),
            is_private=False,
        )
        session.add(agent)
        await session.commit()
    yield agent
    async with get_session(runtime.engine) as session:
        await session.execute(delete(Agent).where(Agent.id == agent.id))
        await session.commit()


@pytest.fixture
async def reviewer(runtime, scout):
    agent = Agent(
        name="Code reviewer",
        slug="code-reviewer",
        description="Reviews changes.",
        instructions="Check the tests.",
        skills=[],
        harness=scout.harness,
        model=scout.model,
        owner_id=scout.owner_id,
        is_private=False,
    )
    async with session_scope(runtime.engine) as session:
        session.add(agent)
    yield agent
    async with session_scope(runtime.engine) as session:
        await session.delete(agent)


async def test_each_reviewer_gets_its_own_run_and_cost(runtime, box, scout, reviewer):
    workflow = get_workflow("review-a-change")
    agents = [scout, reviewer]
    box.run_agent = AsyncMock(
        side_effect=[
            make_agent_result(
                {"review": "Approved."}, agent="review-a-change.review_change", cost_usd=cost
            )
            for cost in (1.5, 2.0)
        ]
    )

    for agent in agents:
        run_id = await workflow.start({"reviewer": agent.slug}, subject=None)
        run = await wait_for_the_end(runtime.engine, run_id)
        assert (run.state, run.failure) == (RunState.FINISHED, None)

    assert [call.kwargs["prompt"] for call in box.run_agent.await_args_list] == [
        f"{agent.prompt}\n\nReview as {agent.slug}." for agent in agents
    ]
    async with get_session(runtime.engine) as session:
        activity = await Agent.list_activity(
            session, agents, workflows=[workflow], since=datetime.now(UTC) - timedelta(days=7)
        )
    for agent, cost in zip(agents, (1.5, 2.0), strict=True):
        assert activity[agent.id]["runs"] == 1
        assert activity[agent.id]["cost_usd"] == cost


async def test_each_project_runs_as_its_coordinator(runtime, box, scout, reviewer):
    workflow = get_workflow("run_peers.summarize")
    box.run_agent = AsyncMock(
        return_value=make_agent_result({"summary": "Ready."}, agent="run_peers.summarize_project")
    )

    for repo, agent in (("site", scout), ("docs", reviewer)):
        project = await add_row(runtime.engine, workflow.subject, repo=repo, coordinator=agent.slug)
        run_id = await workflow.start(subject=project)
        run = await wait_for_the_end(runtime.engine, run_id)
        assert (run.state, run.failure) == (RunState.FINISHED, None)
        assert box.run_agent.await_args.kwargs["prompt"] == f"{agent.prompt}\n\nSummarize {repo}."


async def test_an_unknown_reviewer_fails_before_a_box(runtime, box):
    workflow = get_workflow("review-a-change")
    run_id = await workflow.start({"reviewer": "unknown-reviewer"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.state == RunState.FAILED
    assert "input 'reviewer'" in run.failure
    assert "'unknown-reviewer'" in run.failure
    assert "{{" not in run.failure
    assert box.log == []


async def test_only_a_line_of_the_event_can_choose_the_reviewer(runtime, box, scout):
    kind = "review-a-change"
    before = await list_run_ids(runtime, kind)
    box.run_agent = AsyncMock(
        return_value=make_agent_result(
            {"review": "Approved."}, agent="review-a-change.review_change"
        )
    )

    await starts.start_on_event("github.pr_review_submitted", reviewer=scout.slug)
    [missing] = await list_new_runs(runtime, kind, before)
    assert missing.state == RunState.FAILED
    assert "input 'reviewer' is empty" in missing.failure
    assert box.log == []

    await starts.start_on_event("github.issue_labeled", label=scout.slug)
    [chosen] = await list_new_runs(runtime, kind, before | {missing.id})
    assert (chosen.state, chosen.failure) == (RunState.FINISHED, None)
    assert box.run_agent.await_args.kwargs["prompt"] == f"{scout.prompt}\n\nReview as {scout.slug}."


async def test_the_project_form_saves_only_public_reviewers(runtime, scout, reviewer):
    model = get_workflow("run_peers.summarize").subject
    project = await add_row(runtime.engine, model, repo="form")
    edit = f"/api/apps/run_peers/actions/records/project/{project.id}/edit"

    async with session_scope(runtime.engine), asgi_client(admin_api()) as client:
        page = (await client.get(f"/api/apps/run_peers/pages/project/{project.id}")).json()
        _, fields = read_row_form(page)
        assert fields["coordinator"]["field"] == "select"
        assert fields["reviewers"]["field"] == "multi_select"
        options = fields["reviewers"]["options"]
        assert [option["label"] for option in options] == [reviewer.name, scout.name]
        slugs = [option["value"] for option in options]
        saved = await client.patch(edit, json={"reviewers": slugs})
        assert saved.status_code == 200

        async with session_scope(runtime.engine) as session:
            row = await session.get(model, project.id)
            assert row.read_value("reviewers") == [reviewer.slug, scout.slug]
            await session.execute(
                update(Agent).where(Agent.id == reviewer.id).values(is_private=True)
            )

        refused = await client.patch(edit, json={"reviewers": [scout.slug, reviewer.slug]})
        assert refused.status_code == 422
        assert reviewer.slug in refused.json()["detail"]


async def test_each_agent_step_of_a_workflow_with_an_agent_runs_as_that_agent(runtime, box, scout):
    box.run_agent = AsyncMock(
        side_effect=[
            make_agent_result({"peer": "getdruks/druks"}, agent="scout-a-peer.suggest"),
            make_agent_result({"summary": "A peer."}, agent="describe-a-peer"),
        ]
    )

    run_id = await get_workflow("scout-a-peer").start({"topic": "agents"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    assert {step["function_name"]: step["output"] for step in steps}[
        "scout-a-peer.run.agent"
    ] == scout.id
    # The instruction of the file, then the prompt of the Step file.
    assert [call.kwargs["prompt"] for call in box.run_agent.await_args_list] == [
        f"{scout.prompt}\n\nName a peer for agents.",
        f"{scout.prompt}\n\nDescribe getdruks/druks.",
    ]
    assert [tuple(call.args[1].skills) for call in box.run_agent.await_args_list] == [
        ("beta",),
        ("beta",),
    ]


async def test_each_agent_step_gets_the_mcp_servers_of_the_services_that_it_keeps(
    runtime, box, scout, monkeypatch
):
    servers = {
        name: McpServer(name=name, url=f"https://{name}.example/mcp") for name in scout.services
    }

    async def resolve(session, *, subject, account_id, services):
        return tuple(servers[name] for name in services), []

    monkeypatch.setattr(Workspace, "get_all_mcp_servers", AsyncMock(side_effect=resolve))
    box.run_agent = AsyncMock(
        side_effect=[
            make_agent_result({"peer": "getdruks/druks"}, agent="scout-a-peer.suggest"),
            make_agent_result({"summary": "A peer."}, agent="describe-a-peer"),
        ]
    )

    run_id = await get_workflow("scout-a-peer").start({"topic": "agents"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # The step with no 'services', then the step with 'services: [notes]'.
    assert [
        [server.name for server in call.kwargs["mcp_servers"]]
        for call in box.run_agent.await_args_list
    ] == [["tracker", "notes", "browser"], ["notes", "browser"]]


async def test_a_workflow_whose_agent_is_private_fails_before_a_box(runtime, box, scout):
    async with get_session(runtime.engine) as session:
        await session.execute(update(Agent).where(Agent.id == scout.id).values(is_private=True))
        await session.commit()

    run_id = await get_workflow("scout-a-peer").start({"topic": "agents"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert run.state == RunState.FAILED
    assert run.failure.startswith(
        "The workflow 'scout-a-peer' names the agent 'peer-scout', and that agent is private."
    )
    assert box.log == []


async def test_a_uses_step_runs_the_script_of_its_step_file_on_its_inputs(
    runtime, box, mailgun_card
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
    assert secrets["mailgun_api_key"].auth_variable == "MAILGUN_API_KEY"
    table = check.subject.__table__
    async with get_session(runtime.engine) as session:
        assert await session.scalar(select(table.c.stars).where(table.c.id == peer.id)) == 3


async def test_a_uses_step_calls_the_prompt_of_its_step_file_and_a_later_step_reads_its_answer(
    runtime, box, mailgun_card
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
    assert box.secrets[0]["mailgun_api_key"].auth_variable == "MAILGUN_API_KEY"
    assert json.loads(box.script.await_args.kwargs["stdin"])["workflow"]["summary"] == "A peer."


@pytest_asyncio.fixture(loop_scope="module")
async def mailgun_card(runtime):
    """The card of the Service file mailgun with a pasted key, for one test."""
    async with session_scope(runtime.engine):
        await connect_service("mailgun", identity={}, secrets={"api_key": "re-key"})
    yield
    async with session_scope(runtime.engine) as session:
        await service_registry.get("mailgun").disconnect(session)


async def test_a_run_step_gets_the_secrets_that_it_lists_and_never_the_key(
    runtime, box, mailgun_card
):
    shortlist = get_workflow("vendor_review.shortlist")
    buyer = await add_row(runtime.engine, shortlist.subject, name="globex")
    box.script = AsyncMock(return_value=printing({"plans": []}))

    run = await wait_for_the_end(runtime.engine, await shortlist.start(subject=buyer))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [secrets] = box.secrets
    entry = secrets["mailgun_api_key"]
    assert (entry.auth_variable, entry.host) == ("MAILGUN_API_KEY", "api.mailgun.net")
    assert "re-key" not in repr(secrets)


async def test_a_step_whose_card_is_not_filled_fails_before_a_box_and_names_the_service(
    runtime, box
):
    shortlist = get_workflow("vendor_review.shortlist")
    buyer = await add_row(runtime.engine, shortlist.subject, name="initech")

    run = await wait_for_the_end(runtime.engine, await shortlist.start(subject=buyer))

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "mailgun is not connected. Connect it in Settings → Connections.",
    )
    assert box.log == []


@pytest.mark.parametrize("source", ["page", "step"])
async def test_a_remove_cancels_the_live_runs_of_the_row_and_of_its_listed_rows_then_deletes(
    runtime, box, monkeypatch, source
):
    async def wait(self, **inputs):
        await asyncio.Event().wait()

    read = get_workflow("run_peers.read_product")
    monkeypatch.setattr(read, "run_multistep", wait)
    monkeypatch.setattr(runtime.workflow, "run_multistep", wait)
    peers = runtime.workflow.subject
    drop = get_workflow("run_peers.drop_products")
    desk = await add_row(runtime.engine, drop.subject, code=source)
    product = await add_row(runtime.engine, read.subject, repo="getdruks/druks", _desk_id=desk.id)
    peer = await add_row(runtime.engine, peers, repo="getdruks/drukbox", _product_id=product.id)
    run_ids = [
        await read.start(subject=product),
        await runtime.workflow.start({"title": "Druks"}, subject=peer),
    ]

    if source == "step":
        run_id = await drop.start({"repos": ["getdruks/druks"]}, subject=desk)
        run = await wait_for_the_end(runtime.engine, run_id)
        assert (run.state, run.failure) == (RunState.FINISHED, None)
    else:
        async with asgi_client(admin_api()) as client:
            removed = await client.delete(
                f"/api/apps/run_peers/actions/records/product/{product.id}"
            )
        assert removed.status_code == 200

    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]
    assert [(run.state, run.failure) for run in runs] == [
        (RunState.CANCELLED, "The Product was removed.")
    ] * 2
    async with get_session(runtime.engine) as session:
        assert not await session.get(peers, peer.id)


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
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    loader.load(api)
    path = f"/api/apps/run_peers/actions/records/peer/{peer_id}/workflows/research_peer/start"

    async with asgi_client(api) as client:
        first = await client.post(path, headers={"Authorization": f"Bearer {token}"})
        deadline = asyncio.get_event_loop().time() + 15
        while not started and asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.1)
        second = await client.post(path, headers={"Authorization": f"Bearer {token}"})
        # An input that the call leaves empty is no input, so this start joins the run
        # that waits.
        joined = await client.post(
            path,
            json={"count": None, "repo": None},
            headers={"Authorization": f"Bearer {token}"},
        )
        overview = await client.get(
            f"/api/apps/run_peers/pages/peer/{peer_id}",
            headers={"Authorization": f"Bearer {token}"},
        )

    first_start = first.json()
    async with get_session(runtime.engine) as session:
        run = await session.get(Run, first_start["id"])
        waiting = await session.get(Run, second.json()["id"])
        await research.cancel(await session.get(research.subject, peer_id))
    assert (first.status_code, second.status_code) == (202, 202)
    assert first_start["message"] == "“Research peer” started for “getdruks/start”."
    assert waiting.state == RunState.SCHEDULED
    assert joined.json() == second.json()
    assert run.account_id == caller.id
    [history] = blocks_of(overview.json(), "subject_activity")
    assert [line["text"] for line in history["lines"]] == [
        "caller@example.com started “Research peer”.",
        "caller@example.com started “Research peer”.",
    ]
    # ``stars`` and ``repo`` are named like fields: the start requires neither, and the
    # field holds the value, not the default.
    assert started == [{"count": 3, "stars": None, "repo": None}]


async def add_lead(runtime, **lead):
    """Add a Lead with the add action, wait for the end of each run that the add
    started, and give the answer of the add."""
    async with asgi_client(admin_api()) as client:
        added = await client.post("/api/apps/run_peers/actions/records/lead/add", json=lead)
    for each in added.json().get("started", []):
        await wait_for_the_end(runtime.engine, each["run"])
    return added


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


async def test_a_start_by_a_listener_of_an_add_names_no_person(runtime, box):
    answering_scripts(box)
    greet = get_workflow("run_peers.greet_lead")
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "adder@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="add")
        await session.commit()
    api = FastAPI()
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    loader.load(api)

    async with asgi_client(api) as client:
        added = await client.post(
            "/api/apps/run_peers/actions/records/lead/add",
            json={"email": "listened@example.com", "note": "hello"},
            headers={"Authorization": f"Bearer {token}"},
        )
    [greeting] = added.json()["started"]
    await wait_for_the_end(runtime.engine, greeting["run"])
    async with get_session(runtime.engine) as session:
        lead = await session.get(greet.subject, added.json()["id"])

    assert [line["text"] for line in await list_activity(lead)] == ["Sent a greeting."]


async def test_a_start_of_a_workflow_file_runs_once_as_the_caller_with_no_record(runtime):
    async with get_session(runtime.engine) as session:
        caller = await Account.get_or_create(session, "files@example.com")
        _, token = await PersonalAccessToken.create(session, account_id=caller.id, name="file")
        await session.commit()
    api = FastAPI()
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    loader.load(api)
    path = "/api/workflows/count-open-peers/start"
    headers = {"Authorization": f"Bearer {token}"}

    async with asgi_client(api) as client:
        started = await client.post(path, headers=headers)
        refused = await client.post(path, json={"floor": ""}, headers=headers)

    result = started.json()
    await wait_for_the_end(runtime.engine, result["id"])
    async with get_session(runtime.engine) as session:
        runs = (
            await session.scalars(
                select(Run).where(Run.kind == "count-open-peers", Run.account_id == caller.id)
            )
        ).all()
    assert started.status_code == 202
    assert result["message"] == "“Count open peers” started."
    assert refused.status_code == 422
    assert [(run.id, run.account_id, run.subject_key) for run in runs] == [
        (result["id"], caller.id, None)
    ]


def get_pins(box) -> list[tuple[str, str]]:
    """Each box that cloned, with the commit that it moved the default branch to."""
    return [
        (host_id, command[-1])
        for host_id, command in box.checkouts
        if command[:4] == ["git", "-C", get_repo_root("root"), "reset"]
    ]


async def test_a_run_pins_the_head_of_its_repository_once_and_each_box_clones_it_there(
    runtime, box, monkeypatch
):
    reads = []

    async def get_public_head_commit(repo):
        reads.append(repo)
        # A push after the pin moves the head.
        return PINNED if len(reads) == 1 else "f" * 40

    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", get_public_head_commit
    )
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


@pytest_asyncio.fixture(loop_scope="module")
async def github_app(runtime, box, monkeypatch):
    """A GitHub App connected for one test, which covers each repository. ``id`` is the
    id of its vault row. ``permissions`` holds the repositories and the permissions of
    each App token for a box. ``requests`` holds each request for a token of a person,
    ``tokens`` each token that a box read, and ``hooks`` each command that set the git
    configuration of a box."""
    app = SimpleNamespace(permissions=[], requests=[], tokens=[], hooks=[])
    api = FastAPI()
    api.include_router(secrets_router)

    async def get_installation(self, owner_or_repo):
        return SimpleNamespace(
            id=7,
            app_slug="acme-druks",
            permissions=AppPermissions(contents="write", metadata="read", workflows="write"),
        )

    async def create_installation_token(
        self, installation_id, repositories=(), *, permissions=None
    ):
        if repositories:
            app.permissions.append((repositories, permissions))
            return f"ghs_box_{len(app.permissions)}", datetime.now(UTC) + timedelta(hours=1)
        return "ghs_run", datetime.now(UTC) + timedelta(hours=1)

    def handle(request):
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "ghu_person", "expires_in": 3600})
        app.requests.append(request)
        expiry = datetime.now(UTC) + timedelta(hours=1)
        return httpx.Response(200, json={"token": "ghu_scoped", "expires_at": expiry.isoformat()})

    async def script(command, **kwargs):
        if "git config --global" in command[-1]:
            app.hooks.append(command[-1])
            return printing({})
        entry = box.secrets[-1]["github"]
        async with asgi_client(api) as client:
            response = await client.get(entry.url, headers=entry.headers)
        response.raise_for_status()
        app.tokens.append(response.json()["value"])
        return printing({})

    box.script = script
    monkeypatch.setattr(
        "druks.services.oauth._http",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)),
    )

    async def get_head_commit(self, repo):
        return PINNED

    async def get_public_head_commit(repo):
        raise AssertionError("the App covers the repository")

    monkeypatch.setattr(GitHubAppClient, "get_installation", get_installation)
    monkeypatch.setattr(GitHubAppClient, "create_installation_token", create_installation_token)
    monkeypatch.setattr(GitHubClient, "get_head_commit", get_head_commit)
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", get_public_head_commit
    )
    async with session_scope(runtime.engine):
        card = await connect_service(
            "github",
            identity={"app_id": "1", "slug": "acme-druks", "client_id": "id", "bot_user_id": 8},
            secrets={"private_key": "pem", "client_secret": "secret"},
        )
    app.id = card.id
    yield app
    async with session_scope(runtime.engine) as session:
        await service_registry.get("github").disconnect(session)


async def test_read_and_write_steps_get_separate_boxes_and_installation_tokens(
    runtime, box, github_app
):
    run_id = await get_workflow("read-a-repo").start({"repo": "acme/site"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert get_pins(box) == [("host-1", PINNED), ("host-2", PINNED)]
    assert [secrets["github"].host for secrets in box.secrets] == ["github.com"] * 2
    async with get_session(runtime.engine) as session:
        read, write = await session.scalars(
            select(SecretRef)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id, SecretRef.name == "github")
            .order_by(SecretRef.identity_id)
        )
        assert read.key != write.key
        for ref, token in zip((read, write), github_app.tokens, strict=True):
            assert ref.resources == ["acme/site"]
            audience = Audience.resource("github", "installation", 7, ref.access, "site")
            assert (await VaultSecret.get_token(session, audience))[0] == token
    assert github_app.permissions == [
        (["site"], {"contents": "read", "metadata": "read"}),
        (["site"], None),
    ]


async def test_only_the_step_with_a_github_actor_gets_their_token_for_the_repository(
    runtime, box, github_app
):
    owner, sign_in = await sign_in_to(runtime, "github", "ann-review@example.com")
    async with session_scope(runtime.engine) as session:
        connection = await session.get(VaultSecret, sign_in)
        connection.apps = ["sum_sites"]
        connection.identity = {"login": "ann", "subject": "42"}
    workflow = get_workflow("sum_sites.approve")
    site = await add_row(runtime.engine, workflow.subject, repo="acme/cli")
    run_id = await workflow.start({"owner": owner.username}, subject=site)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    async with get_session(runtime.engine) as session:
        refs = await session.scalars(
            select(SecretRef.secret_id)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id, SecretRef.name == "github")
            .order_by(SecretRef.identity_id)
        )
        assert refs.all() == [sign_in, github_app.id]
    assert github_app.tokens == ["ghu_scoped", "ghs_box_1"]
    [hook] = github_app.hooks
    assert "acme-druks[bot]" in hook
    assert "Co-Authored-By: ann <42+ann@users.noreply.github.com>" in hook
    [request] = github_app.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.github.com/applications/id/token/scoped"
    assert request.headers["Authorization"] == "Basic aWQ6c2VjcmV0"
    assert json.loads(request.content) == {
        "access_token": "ghu_person",
        "target": "acme",
        "repositories": ["cli"],
        "permissions": {"contents": "write", "metadata": "read", "workflows": "write"},
    }


async def test_a_read_only_github_sign_in_without_a_repository_needs_one_owner(
    runtime, box, github_app, monkeypatch
):
    owner, sign_in = await sign_in_to(runtime, "github", "ben-list@example.com")
    workflow = get_workflow("sum_sites.list_repos")
    row = await add_row(runtime.engine, workflow.subject, account=sign_in)
    accounts = AsyncMock(side_effect=[(), ("acme", "tools"), ("acme",)])
    monkeypatch.setattr(GitHubAppClient, "list_installation_accounts", accounts)
    for names in ("no account", "acme, tools"):
        run_id = await workflow.start({}, subject=row, account_id=owner.id)
        run = await wait_for_the_end(runtime.engine, run_id)
        assert run.state == RunState.FAILED
        assert "one owner" in run.failure and names in run.failure
        assert not box.log

    run_id = await workflow.start({}, subject=row, account_id=owner.id)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert github_app.tokens == ["ghu_scoped"]
    [request] = github_app.requests
    assert json.loads(request.content) == {
        "access_token": "ghu_person",
        "target": "acme",
        "permissions": {"contents": "read", "metadata": "read"},
    }


async def test_a_push_stops_before_its_box_when_the_app_does_not_cover_the_repository(
    runtime, box, monkeypatch
):
    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", AsyncMock(return_value=PINNED)
    )
    box.script = AsyncMock(return_value=printing({}))
    run_id = await get_workflow("read-a-repo").start({"repo": "other/site"}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert run.state == RunState.FAILED
    assert "The GitHub App does not cover the repository 'other/site'" in run.failure
    assert box.log == [("start", "host-1"), ("release", "host-1")]
    assert "github" not in box.secrets[0]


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


async def answer_the_ask(engine, run_id, control, answers, *, note="", edits=None):
    """Answer the ask of the parked run as its account, as the resume route does."""
    async with get_session(engine) as session:
        run = await session.get(Run, run_id)
        reply = await validate_in_app_answer(
            session,
            run,
            account_id=run.account_id,
            control=control,
            answers=answers,
            edits=edits,
            note=note,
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
    assert ask["label"] == "What do you need from getdruks/ask?"
    assert ask["context"] == [{"block": "markdown", "text": "# Plans"}]
    assert ask["questions"] == [
        {"id": "0", "prompt": "Which plan?", "options": []},
        {"id": "1", "prompt": "Which tier?", "options": []},
    ]
    assert [control["id"] for control in ask["controls"]] == ["continue", "stop"]
    assert "note" not in ask["reply_fields"]
    async with get_session(runtime.engine) as session:
        message = await get_rendered_ask(session, await session.get(Run, run_id))
    assert message["body"].startswith("# What do you need from getdruks/ask?")
    # A channel with inputs, such as Slack, shows one text input for each question.
    assert [(field["field"], field["name"]) for field in message["fields"]] == [
        ("text_area", "question:0"),
        ("text_area", "question:1"),
    ]
    assert [action["id"] for action in message["actions"]] == ["continue", "stop"]
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def review_memo(runtime, box, title, **inputs):
    workflow = get_workflow("run_peers.review_memo")
    memo = await add_row(runtime.engine, workflow.subject, title=title)
    answering_scripts(box)
    box.run_agent = answering(
        {"message": "First"},
        {"message": "Second"},
        {"message": "Third"},
        agent="run_peers.write_mail",
    )
    run_id = await workflow.start(inputs, subject=memo)
    run, ask = await wait_for_the_ask(runtime.engine, run_id)
    return memo, run, ask


async def answer_gate(run, control, **fields):
    api = admin_api()
    api.include_router(gate_routes.router)
    token = current_account_id.set(run.account_id)
    try:
        async with asgi_client(api) as client:
            response = await client.post(
                f"/api/gates/{run.id}/answer",
                json={"parkedAt": run.input_requested_at.isoformat(), "control": control, **fields},
            )
    finally:
        current_account_id.reset(token)

    assert response.status_code == 200
    return response.json()


async def list_activity(row, *, app="run_peers"):
    async with session_scope(), asgi_client(admin_api()) as client:
        page = await client.get(f"/api/apps/{app}/pages/{row.subject_type}/{row.id}/activity")
    assert page.status_code == 200
    [activity] = blocks_of(page.json(), "subject_activity")

    return activity["lines"]


async def test_activity_shows_the_approval_and_announcements_without_skips_or_writes(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "Poster")
    await answer_the_ask(runtime.engine, run.id, "continue", {})
    await wait_for_the_end(runtime.engine, run.id)

    lines = await list_activity(memo)
    assert [(line["text"], line["mark"]) for line in lines] == [
        ("Sent to the printer.", "app"),
        ("op@example.com approved the Memo.", "person"),
        ("Approve this Memo?", "app"),
        ("Drafted Poster: First.", "app"),
    ]
    assert lines[0]["workflow"] == "Review memo"
    assert await list_feed_lines(runtime, "step.announced", memo) == [
        "Drafted Poster: First.",
        "Sent to the printer.",
    ]


async def test_an_event_that_uses_the_callers_account_adds_no_personal_start(runtime, box):
    workflow = get_workflow("run_peers.greet_lead")
    lead = await add_row(runtime.engine, workflow.subject, email="new@example.com")
    answering_scripts(box)
    async with get_session(runtime.engine) as session:
        caller = await Account.get_default(session)

    async def greet(sender):
        return await workflow.start({"note": "Hello"}, subject=lead)

    token = current_account_id.set(caller.id)
    try:
        with signal("lead.added").connected_to(greet):
            async with session_scope(runtime.engine) as session:
                await publish(session, "lead.added")
            await wait_for_signals()
    finally:
        current_account_id.reset(token)
    [work] = await list_ended_runs(runtime, workflow.kind, lead)
    assert work.account_id == caller.id
    assert [line["text"] for line in await list_activity(lead)] == ["Sent a greeting."]


async def test_only_the_records_own_questions_and_announcements_add_a_last_tab(runtime):
    async with session_scope(), asgi_client(admin_api()) as client:
        app = app_registry.get("run_peers")
        tabs = {page.name: [child.label for child in page.children] for page in app.pages()}
        assert tabs["product"] == ["Peers", "Sightings", "Activity"]
        assert tabs["desk"] == ["Products"]
        assert tabs["lead"] == ["Activity"]
        product = await add_row(
            runtime.engine, get_workflow("run_peers.read_product").subject, repo="tabs"
        )
        page = await client.get(f"/api/apps/run_peers/pages/product/{product.id}/activity")
        assert page.json()["tabCounts"] == {"product.peers": 0, "product.sightings": 0}


async def test_activity_follows_lists_in_both_directions_without_siblings(runtime):
    desks = get_workflow("run_peers.update_desk").subject
    products = get_workflow("run_peers.read_product").subject
    desk = await add_row(runtime.engine, desks, code="News")
    post = await add_row(runtime.engine, products, _desk_id=desk.id, repo="Launch")
    other = await add_row(runtime.engine, products, _desk_id=desk.id, repo="Preview")
    copy = await add_row(runtime.engine, runtime.workflow.subject, _product_id=post.id, repo="Copy")
    async with session_scope(runtime.engine) as session:
        for row, name in [
            (desk, "update_desk"),
            (post, "read_product"),
            (other, "read_product"),
            (copy, "score_peer"),
        ]:
            await Event.emit(
                session,
                app="run_peers",
                subject=row.identity,
                kind=f"run_peers.{name}",
                type="step.announced",
                facts={"summary": "Saved."},
            )

    lines = await list_activity(post)
    assert [line.get("row", {}).get("label") for line in lines] == ["Copy", None, "News"]
    assert lines[0]["row"]["subject"] == {
        "subjectApp": "run_peers",
        "subjectType": "peer",
        "subjectId": str(copy.id),
    }
    assert [line["row"]["label"] for line in (await list_activity(copy))[1:]] == ["Launch", "News"]


async def test_activity_hides_the_line_of_a_row_the_caller_cannot_see(runtime, monkeypatch):
    product = await add_row(
        runtime.engine, get_workflow("run_peers.read_product").subject, repo="private"
    )
    peers = runtime.workflow.subject
    private = await add_row(runtime.engine, peers, _product_id=product.id, repo="private")
    shared = await add_row(runtime.engine, peers, _product_id=product.id, repo="shared")
    async with session_scope(runtime.engine) as session:
        for row in (shared, private):
            await Event.emit(
                session,
                app="run_peers",
                subject=row.identity,
                kind=runtime.workflow.kind,
                type="step.announced",
                facts={"summary": row.key},
            )
    hide_row(monkeypatch, peers, private.id)

    assert [line["text"] for line in await list_activity(product)] == ["shared"]


async def test_a_failure_leaves_the_three_newest_lines_under_the_failure_card(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "Flyer")
    box.script = AsyncMock(return_value=subprocess.CompletedProcess([], 1, "", "No paper."))
    await answer_the_ask(runtime.engine, run.id, "continue", {})
    failed = await wait_for_the_end(runtime.engine, run.id)
    async with session_scope(runtime.engine), asgi_client(admin_api()) as client:
        page = await client.get(f"/api/apps/run_peers/pages/memo/{memo.id}")

    [gate] = blocks_of(page.json(), "gate_controls")
    assert gate["status"]["state"] == "failed"
    [history] = blocks_of(page.json(), "subject_activity")
    assert [line["text"] for line in history["lines"]] == [
        failed.failure,
        "op@example.com approved the Memo.",
        "Approve this Memo?",
        "Drafted Flyer: First.",
    ]


async def test_approve_gives_the_next_step_the_edited_draft_and_its_approval(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "edited", questions=["When?"])
    answer = await answer_gate(
        run, "continue", answers={"0": "Friday"}, edits={"message": "Second line.\n"}
    )

    assert answer["message"] == "**edited** approved."
    assert (await wait_for_the_end(runtime.engine, run.id)).state == RunState.FINISHED
    [sent] = list_stdins(box, "send")
    assert sent["record"]["approval"]["by"] == "op@example.com"
    assert sent["record"]["message"] == sent["workflow"]["message"] == "Second line."
    assert sent["workflow"]["answers"] == ["Friday"]
    [(approval,)] = await list_rows(runtime.engine, type(memo), "approval", id=memo.id)
    assert approval["values"] == {"title": "edited", "message": "Second line."}


async def get_reply(engine, run_id: str) -> dict:
    """The answer that resumed the run, as the event of the answer holds it."""
    async with get_session(engine) as session:
        return await session.scalar(
            select(Event.payload["result"]).where(
                Event.type == "workflow.running",
                Event.payload["run"].astext == run_id,
                Event.payload.has_key("result"),
            )
        )


async def change_row(engine, row, **values):
    table = type(row).__table__
    async with session_scope(engine) as session:
        await session.execute(update(table).where(table.c.id == row.id).values(**values))


async def test_approve_after_a_change_of_the_row_says_that_the_approval_is_not_valid(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "stale")
    await change_row(runtime.engine, memo, message="Changed")

    answer = await answer_gate(run, "continue")

    assert answer["message"] == (
        "The approval of **stale** is not valid: Reply changed while the question was open."
    )
    assert (await wait_for_the_end(runtime.engine, run.id)).state == RunState.FINISHED
    assert (await get_reply(runtime.engine, run.id))["changed_fields"] == {"message": "Reply"}
    assert (await list_activity(memo))[0]["text"] == (
        "op@example.com chose Approve. The approval is not valid: Reply changed while the "
        "question was open."
    )
    # The step saves the approval, which reads as empty, so the step that needs it is skipped.
    [(approval,)] = await list_rows(runtime.engine, type(memo), "approval", id=memo.id)
    assert approval["by"] == "op@example.com"
    assert not list_stdins(box, "send")


async def test_approve_in_a_message_says_that_the_approval_is_not_valid(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "stale message")
    await list_asked(runtime.engine, run.id, 1)
    await change_row(runtime.engine, memo, message="Changed")

    async with session_scope(runtime.engine) as session:
        notice = await session.scalar(
            select(Notification).where(
                Notification.run_id == run.id, Notification.reason == "gate.parked"
            )
        )
        _, outcome = await take_choice(
            session,
            notice.correlation_token,
            "continue",
            user="U1",
            account_id=run.account_id,
            values={"edit:message": "First"},
            person="Ana",
            escape=str,
        )

    assert outcome.startswith(
        "Ana chose Approve. The approval is not valid: Reply changed while the question was open."
    )
    await wait_for_the_end(runtime.engine, run.id)


async def test_approve_names_no_changed_field_when_the_person_changed_its_text(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "own text")
    await change_row(runtime.engine, memo, message="Changed")

    answer = await answer_gate(run, "continue", edits={"message": "Mine"})

    assert answer["message"] == "**own text** approved."
    await wait_for_the_end(runtime.engine, run.id)
    assert (await get_reply(runtime.engine, run.id))["changed_fields"] == {}
    [sent] = list_stdins(box, "send")
    assert sent["record"]["approval"]["by"] == "op@example.com"


async def test_reject_names_the_row_in_the_answer(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "Launch video")
    answer = await answer_gate(run, "stop")
    await wait_for_the_end(runtime.engine, run.id)

    assert answer["message"] == "**Launch video** rejected."
    assert (await list_activity(memo))[0]["text"] == "op@example.com rejected the Memo."


async def test_an_approval_with_no_account_names_a_person_in_the_activity(runtime, box):
    memo, run, _ = await review_memo(runtime, box, "Banner")
    async with get_session(runtime.engine) as session:
        parked = await session.get(Run, run.id)
        # The answer link of a notification names no account.
        await parked.resume(action="continue")
    await wait_for_the_end(runtime.engine, run.id)

    lines = await list_activity(memo)
    assert "A person approved the Memo." in [line["text"] for line in lines]


async def test_request_changes_names_the_row_in_the_answer(runtime, box):
    _, run, _ = await review_memo(runtime, box, "First cut")
    answer = await answer_gate(run, "request_changes", note="Shorten it.")
    await wait_for_the_ask(runtime.engine, run.id, after=run.input_requested_at)
    await answer_the_ask(runtime.engine, run.id, "stop", {})
    await wait_for_the_end(runtime.engine, run.id)

    assert answer["message"] == "Changes requested for **First cut**."


async def test_an_answer_without_approval_names_the_row_as_it_is_now(runtime, box):
    workflow = get_workflow("run_peers.clarify_memo")
    memo = await add_row(runtime.engine, workflow.subject, title="Draft")
    answering_scripts(box)
    run_id = await workflow.start({"questions": ["When?"]}, subject=memo)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    table = workflow.subject.__table__

    async with session_scope(runtime.engine) as session:
        await session.execute(update(table).where(table.c.id == memo.id).values(title="New date"))
    answer = await answer_gate(run, "continue", answers={"0": "Friday"})
    await wait_for_the_end(runtime.engine, run_id)

    assert answer["message"] == "Answer sent for **New date**."
    assert [line["text"] for line in await list_activity(memo)] == [
        "op@example.com answered.",
        "When?",
    ]


async def test_an_answer_without_a_row_names_the_workflow(runtime, box):
    answering_scripts(box)
    run_id = await get_workflow("review-a-reply").start({"reply": "Thanks"}, subject=None)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    answer = await answer_gate(run, "continue")
    await wait_for_the_end(runtime.engine, run_id)

    assert answer["message"] == "Answer sent for **Review a reply**."
    api = admin_api()
    api.include_router(runs_api.router)
    async with asgi_client(api) as client:
        detail = (await client.get(f"/api/runs/{run_id}")).json()
    assert detail["inputs"] == {"reply": "Thanks"}
    assert detail["canStart"]
    [rounds] = detail["answers"].values()
    assert rounds[0]["label"] == "Check the Reply"
    assert rounds[0]["action"] == "continue"


async def test_a_covered_text_without_editable_stays_read_only(runtime, box):
    _, run, ask = await review_memo(runtime, box, "read only")
    assert "preview" not in ask
    assert ask["context"] == [{"block": "text", "text": "read only"}]
    with pytest.raises(InvalidChoiceError, match="title"):
        await answer_the_ask(runtime.engine, run.id, "continue", {}, edits={"title": "New"})
    await answer_the_ask(runtime.engine, run.id, "stop", {})
    await wait_for_the_end(runtime.engine, run.id)


async def test_request_changes_repeats_only_the_steps_from_the_draft_to_the_review(runtime, box):
    memo, first, ask = await review_memo(runtime, box, "revise")
    assert ask["controls"] == [
        {"id": "continue", "label": "Approve", "note_required": False},
        {"id": "request_changes", "label": "Request changes", "note_required": True},
        {"id": "stop", "label": "Reject", "note_required": False},
    ]
    assert ask["approves"] == "approval"
    assert ask["editable_texts"] == [
        {
            "name": "message",
            "label": "Reply",
            "type": "text",
            "max_length": 2000,
            "value": "First",
        }
    ]
    with pytest.raises(InvalidChoiceError, match="saves no text"):
        await answer_the_ask(
            runtime.engine,
            first.id,
            "request_changes",
            {},
            note="Add the date.",
            edits={"message": "No"},
        )
    await answer_the_ask(runtime.engine, first.id, "request_changes", {}, note="Add the date.")
    _, revised = await wait_for_the_ask(runtime.engine, first.id, after=first.input_requested_at)

    assert revised["editable_texts"] == [
        {
            "name": "message",
            "label": "Reply",
            "type": "text",
            "max_length": 2000,
            "value": "Second",
        }
    ]
    assert await list_feed_lines(runtime, "fields.written", memo) == [
        "draft: message",
        "draft: message",
    ]
    assert [call.kwargs["prompt"] for call in box.run_agent.await_args_list] == [
        "Write the message. Note: []",
        "Write the message. Note: [Add the date.]",
    ]
    assert [call.args[0][2] for call in box.script.await_args_list] == [
        "research",
        "proofread",
        "proofread",
        "compare",
        "revise",
    ]
    assert await list_feed_lines(runtime, "changes.requested", memo) == [
        "review: changes requested by op@example.com: Add the date."
    ]
    await answer_the_ask(runtime.engine, first.id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, first.id)).state == RunState.FINISHED
    [sent] = list_stdins(box, "send")
    assert sent["workflow"]["message"] == "Second"


async def rewrite_memo(runtime, box, title):
    workflow = get_workflow("run_peers.rewrite_memo")
    memo = await add_row(runtime.engine, workflow.subject, title=title, score=2)
    answering_scripts(box, rate={"score": 4})
    box.run_agent = answering(
        {"title": title, "message": "First", "warning": "No date."},
        {"title": None, "message": "Second", "warning": None},
        agent="run_peers.rewrite_mail",
    )
    run_id = await workflow.start(subject=memo)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    return memo, run


async def test_a_new_draft_replaces_the_earlier_answer_in_full(runtime, box):
    memo, run = await rewrite_memo(runtime, box, "replaced")
    columns = ("title", "message", "warning", "score")
    assert await list_rows(runtime.engine, type(memo), *columns, id=memo.id) == [
        ("replaced", "First", "No date.", 4)
    ]
    await answer_the_ask(runtime.engine, run.id, "request_changes", {}, note="Add the date.")
    await wait_for_the_ask(runtime.engine, run.id, after=run.input_requested_at)

    # The second draft still reads the first one. It gives no title and no warning, and the
    # note skips the step that rates it. The title is the key of the row, so it stays there.
    assert [call.kwargs["prompt"] for call in box.run_agent.await_args_list] == [
        "Warning: [] Note: []",
        "Warning: [No date.] Note: [Add the date.]",
    ]
    assert await list_rows(runtime.engine, type(memo), *columns, id=memo.id) == [
        ("replaced", "Second", None, None)
    ]
    assert await list_feed_lines(runtime, "fields.written", memo) == [
        "draft: message, warning",
        "rate: score",
        "draft: message, warning",
        "rate: score",
    ]
    await answer_the_ask(runtime.engine, run.id, "continue", {})
    assert await get_result(runtime.engine, run.id) == {"message": "Second"}
    [printed] = list_stdins(box, "print")
    # The score is an input too, so the workflow has the value of the input again.
    assert [printed["workflow"][name] for name in columns] == [None, "Second", None, 2]


async def test_a_new_answer_takes_back_the_rows_and_the_texts_of_the_earlier_one(runtime, box):
    visit = get_workflow("run_peers.visit_product")
    sighting_class = sys.modules[visit.__module__].Sighting
    product = await add_row(runtime.engine, visit.subject, repo="getdruks/visited")
    seen = {"sightings": [{"place": "Oslo"}], "summary": "Seen in Oslo"}
    answering_scripts(box, look=seen, judge={"verdict": "Good"})
    run_id = await visit.start(subject=product)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    assert await list_rows(runtime.engine, sighting_class, "place", _product_id=product.id) == [
        ("Oslo",)
    ]
    assert await read_texts(runtime.engine, visit, run_id) == {
        "summary": "Seen in Oslo",
        "verdict": "Good",
    }

    answering_scripts(box, look={"sightings": None})
    await answer_the_ask(runtime.engine, run_id, "request_changes", {}, note="Look again.")
    await wait_for_the_ask(runtime.engine, run_id, after=run.input_requested_at)

    # The script gives a null list and no summary, and the note skips the verdict.
    assert await list_rows(runtime.engine, sighting_class, "place", _product_id=product.id) == []
    assert await read_texts(runtime.engine, visit, run_id) == {}
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def test_a_sentence_that_druks_cannot_fill_shows_the_label_of_the_step(runtime, box, caplog):
    memo, run = await rewrite_memo(runtime, box, "unrated")
    table = memo.__table__
    async with session_scope(runtime.engine) as session:
        await session.execute(update(table).where(table.c.id == memo.id).values(score=None))
    with caplog.at_level(logging.WARNING, logger=steps.__name__):
        await answer_the_ask(runtime.engine, run.id, "continue", {})
        ended = await wait_for_the_end(runtime.engine, run.id)

    assert (ended.state, ended.failure) == (RunState.FINISHED, None)
    assert await list_feed_lines(runtime, "step.announced", memo) == ["Print copies"]
    assert "The step 'print_copies'" in caplog.text


async def test_only_approve_saves_the_values_of_the_revised_draft(runtime, box):
    memo, first, _ = await review_memo(runtime, box, "approval")
    await answer_the_ask(runtime.engine, first.id, "request_changes", {}, note="Add the price.")
    await wait_for_the_ask(runtime.engine, first.id, after=first.input_requested_at)

    assert await list_rows(runtime.engine, type(memo), "approval", id=memo.id) == [(None,)]
    await answer_the_ask(runtime.engine, first.id, "continue", {})
    await wait_for_the_end(runtime.engine, first.id)

    [(approval,)] = await list_rows(runtime.engine, type(memo), "approval", id=memo.id)
    assert approval["values"] == {"title": "approval", "message": "Second"}


async def test_each_request_replaces_the_note(runtime, box):
    _, run, _ = await review_memo(runtime, box, "notes")
    for note in ("Add the date.", "Use the full name."):
        await answer_the_ask(runtime.engine, run.id, "request_changes", {}, note=note)
        run, _ = await wait_for_the_ask(runtime.engine, run.id, after=run.input_requested_at)

    await answer_the_ask(runtime.engine, run.id, "stop", {})
    await wait_for_the_end(runtime.engine, run.id)
    assert (
        box.run_agent.await_args.kwargs["prompt"] == "Write the message. Note: [Use the full name.]"
    )
    assert len(list_stdins(box, "proofread")) == 3


async def test_replay_reuses_the_request_and_the_second_draft(runtime, box):
    memo, first, _ = await review_memo(runtime, box, "recovery")
    await answer_the_ask(runtime.engine, first.id, "request_changes", {}, note="Add a link.")
    second, draft = await wait_for_the_ask(runtime.engine, first.id, after=first.input_requested_at)

    await replay(first.id)
    recovered, ask = await wait_for_the_ask(runtime.engine, first.id)
    assert recovered.input_requested_at == second.input_requested_at
    assert ask == draft
    await answer_the_ask(runtime.engine, first.id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, first.id)).state == RunState.FINISHED
    assert box.run_agent.await_count == 2
    assert len(await list_feed_lines(runtime, "changes.requested", memo)) == 1
    assert await list_feed_lines(runtime, "step.announced", memo) == [
        "Drafted recovery: First.",
        "Drafted recovery: Second.",
        "Compared.",
        "Revised.",
        "Sent to the printer.",
    ]
    people = [line for line in await list_activity(memo) if line["mark"] == "person"]
    assert [(line["text"], line["note"]) for line in people] == [
        ("op@example.com approved the Memo.", ""),
        ("op@example.com requested changes.", "Add a link."),
    ]
    [sent] = list_stdins(box, "send")
    assert sent["workflow"]["note"] == "Add a link."


async def test_an_answer_cannot_replace_the_note_on_a_question_without_approval(runtime, box):
    workflow = get_workflow("run_peers.clarify_memo")
    memo = await add_row(runtime.engine, workflow.subject, title="clarify", message="Read this")
    answering_scripts(box)
    run_id = await workflow.start({"questions": ["Which day?", "What time?"]}, subject=memo)
    _, ask = await wait_for_the_ask(runtime.engine, run_id)
    assert [control["id"] for control in ask["controls"]] == [
        "continue",
        "request_changes",
        "stop",
    ]
    assert not ask["approves"]
    assert ask["context"] == [{"block": "text", "text": "Read this"}]
    assert "editable_texts" not in ask
    with pytest.raises(InvalidChoiceError, match="needs a note"):
        await answer_the_ask(runtime.engine, run_id, "request_changes", {"0": "Friday"}, note=" ")
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


@pytest.mark.parametrize("channel", ["slack", "msteams"])
async def test_approve_in_a_message_needs_the_text_and_saves_it_with_the_last_answer(
    runtime, box, channel
):
    _, run, _ = await review_memo(runtime, box, f"edit {channel}", questions=["Day?", "Time?"])
    await list_asked(runtime.engine, run.id, 1)
    async with session_scope(runtime.engine) as session:
        notice = await session.scalar(
            select(Notification).where(
                Notification.run_id == run.id, Notification.reason == "gate.parked"
            )
        )
        # A channel with no inputs shows the text in the content of the message.
        assert "First" in notice.body
        [first], actions = await notice.get_inputs(session)
        assert first["name"] == "question:0"
        await notice.keep_answers({"question:0": "Friday"})
        fields, actions = await notice.get_inputs(session, question=actions[0]["id"])
        token = notice.correlation_token
        if channel == "slack":
            message = get_blocks(notice.body, fields=fields, actions=actions, token=token)
            question, text, note, buttons = message[-4:]
            assert [item["block_id"] for item in (question, text, note)] == [
                "question:1",
                "edit:message",
                "note",
            ]
            assert text["label"]["text"] == "Reply"
            assert text["element"]["multiline"]
            assert text["element"]["initial_value"] == "First"
            button_id = buttons["elements"][1]["action_id"]
            values = {"edit:message": ""}
        else:
            question, text, note, buttons = get_question("", fields, actions, token)[-4:]
            assert [question.id, text.id, note.id] == ["question:1", "edit:message", "note"]
            assert text.label.startswith("Reply")
            assert text.is_multiline
            assert text.value == "First"
            button_id = buttons.actions[1].verb
            values = {}
        token, control = decode_button(button_id)
        with pytest.raises(InvalidChoiceError, match="Reply"):
            await take_choice(
                session,
                token,
                control,
                user="U1",
                account_id=run.account_id,
                values=values,
                person="Ana",
                escape=str,
            )
        await take_choice(
            session,
            token,
            control,
            user="U1",
            account_id=run.account_id,
            values={"question:1": "Noon", "edit:message": "See you there."},
            person="Ana",
            escape=str,
        )

    await wait_for_the_end(runtime.engine, run.id)
    [sent] = list_stdins(box, "send")
    assert sent["record"]["message"] == "See you there."
    assert sent["workflow"]["answers"] == ["Friday", "Noon"]


@pytest.mark.parametrize("channel", ["slack", "msteams"])
async def test_a_request_in_a_message_needs_a_note_and_starts_the_next_draft(runtime, box, channel):
    _, first, _ = await review_memo(runtime, box, channel)
    await list_asked(runtime.engine, first.id, 1)
    async with session_scope(runtime.engine) as session:
        notice = await session.scalar(
            select(Notification).where(
                Notification.run_id == first.id, Notification.reason == "gate.parked"
            )
        )
        fields, actions = await notice.get_inputs(session)
        token = notice.correlation_token
        if channel == "slack":
            message = get_blocks(notice.body, fields=fields, actions=actions, token=token)
            note, buttons = message[-2:]
            assert (note["block_id"], note["label"]["text"]) == ("note", "Note")
            labels = [button["text"]["text"] for button in buttons["elements"]]
            button_id = buttons["elements"][1]["action_id"]
        else:
            note, buttons = get_question("", fields, actions, token)[-2:]
            assert note.id == "note"
            assert note.label.startswith("Note")
            labels = [button.title for button in buttons.actions]
            button_id = buttons.actions[1].verb
        assert labels == ["Approve", "Request changes", "Reject"]
        token, control = decode_button(button_id)
        with pytest.raises(InvalidChoiceError, match="needs a note"):
            await take_choice(
                session,
                token,
                control,
                user="U1",
                account_id=first.account_id,
                values={},
                person="Ana",
                escape=str,
            )
        await take_choice(
            session,
            token,
            control,
            user="U1",
            account_id=first.account_id,
            values={"note": "Shorten it."},
            person="Ana",
            escape=str,
        )

    _, ask = await wait_for_the_ask(runtime.engine, first.id, after=first.input_requested_at)
    assert ask["editable_texts"] == [
        {
            "name": "message",
            "label": "Reply",
            "type": "text",
            "max_length": 2000,
            "value": "Second",
        }
    ]
    assert box.run_agent.await_args.kwargs["prompt"] == "Write the message. Note: [Shorten it.]"
    await answer_the_ask(runtime.engine, first.id, "stop", {})
    await wait_for_the_end(runtime.engine, first.id)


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


async def test_stop_ends_the_run_as_finished_and_the_feed_names_the_person(runtime, box):
    peer, run_id = await ask_peer(runtime, box, "getdruks/stop", questions=["Which plan?"])
    await wait_for_the_ask(runtime.engine, run_id)

    await answer_the_ask(runtime.engine, run_id, "stop", {})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    box.script.assert_not_awaited()
    assert await list_feed_lines(runtime, "run.stopped", peer) == [
        "clarify: stopped by op@example.com"
    ]
    assert [line["text"] for line in await list_activity(peer)] == [
        "op@example.com stopped the work.",
        "What do you need from getdruks/stop?",
    ]


async def replay(run_id):
    """Run the body of the run again from its first step, as a recovery after a restart
    does."""
    await DBOS.cancel_workflow_async(run_id)
    await DBOS.resume_workflow_async(run_id)


async def start_before_releases_had_files(runtime, run_id, fingerprint):
    """Make the run ``run_id`` one of a Druks that kept no files: it names no release, and its
    attributes hold the fingerprint of the file that it started on."""
    async with session_scope(runtime.engine) as session:
        is_run = workflow_status.c.workflow_uuid == run_id
        stored = await session.scalar(
            text("SELECT inputs FROM dbos.workflow_input WHERE workflow_uuid = :id"), {"id": run_id}
        )
        inputs = pickle.loads(base64.b64decode(stored))
        inputs["args"][1].pop("__release__")
        await session.execute(
            text("UPDATE dbos.workflow_input SET inputs = :inputs WHERE workflow_uuid = :id"),
            {"inputs": base64.b64encode(pickle.dumps(inputs)).decode(), "id": run_id},
        )
        await session.execute(
            workflow_status.update()
            .where(is_run)
            .values(attributes=workflow_status.c.attributes.op("||")({"fingerprint": fingerprint}))
        )
        await session.execute(update(Run).where(Run.id == run_id).values(release_id=None))


async def test_a_run_from_before_releases_had_files_goes_on_only_when_its_file_is_the_same(
    runtime, box
):
    workflow = get_workflow("run_peers.ask_peer")
    same, changed = [
        (await ask_peer(runtime, box, f"getdruks/{name}", questions=["Which plan?"]))[1]
        for name in ("same", "changed")
    ]
    for run_id, fingerprint in ((same, workflow._fingerprint), (changed, "another file")):
        await wait_for_the_ask(runtime.engine, run_id)
        await start_before_releases_had_files(runtime, run_id, fingerprint)
        await replay(run_id)

    failed = await wait_for_the_end(runtime.engine, changed)
    assert failed.state == RunState.FAILED
    # The run failed before its first step, so a task records the reason.
    async with session_scope(runtime.engine) as session:
        [stopped] = [run for run in await Run.list_step_changed(session) if run.id == changed]
        await stopped.record_step_change()
    async with asyncio.timeout(15):
        while (await wait_for_the_end(runtime.engine, changed)).failure != FILE_CHANGED_FAILURE:
            await asyncio.sleep(0.1)

    await answer_the_ask(runtime.engine, same, "continue", {"0": "Team"})
    finished = await wait_for_the_end(runtime.engine, same)
    assert (finished.state, finished.failure) == (RunState.FINISHED, None)
    assert finished.release_id == get_definitions().release_id


def answering_scripts(box, **answers):
    """Give each script of a run step the answer named like the script, and an empty
    answer to each other script."""

    async def script(command, **kwargs):
        return printing(answers.get(command[2], {}))

    box.script = AsyncMock(side_effect=script)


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


async def test_an_edit_that_moves_a_rival_starts_the_listeners_of_both_brands_and_of_the_rival_once(
    runtime, box
):
    answering_scripts(box)
    old = await add_brand(runtime, "move-old", profile="Old")
    await add_brand(runtime, "move-new", profile="New")
    rival = await add_rival(runtime, "getdruks/move", old)

    async with asgi_client(admin_api()) as client:
        edited = await client.patch(
            f"/api/apps/track_brands/actions/records/rival/{rival.id}/edit",
            json={"brand": "move-new"},
        )

    started = []
    for entry in edited.json()["started"]:
        run = await wait_for_the_end(runtime.engine, entry["run"])
        started.append((entry["workflow"], run.subject_key))
    assert sorted(started) == [
        ("compare_rival", "getdruks/move"),
        ("sum_up_brand", "move-new"),
        ("sum_up_brand", "move-old"),
    ]


async def test_a_step_starts_a_run_only_on_the_listed_row_that_changed(runtime, box):
    brand = await add_brand(runtime, "profiles", profile="Profile")
    for repo in ("first", "second"):
        await add_rival(runtime, repo, _brand_id=brand.id, profile="Old")
    rivals = [{"repo": "first", "profile": "New"}, {"repo": "second", "profile": "Old"}]
    answering_scripts(box, sum={"rivals": rivals})
    before = await list_run_ids(runtime, "track_brands.compare_rival")

    writer = get_workflow("track_brands.sum_up_brand")
    await wait_for_the_end(runtime.engine, await writer.start(subject=brand))

    [started] = await list_new_runs(runtime, "track_brands.compare_rival", before)
    assert started.subject_key == "first"


async def test_a_step_that_gives_back_the_same_list_starts_no_second_run(runtime, box):
    brand = await add_brand(runtime, "repeat", profile="Profile")
    answering_scripts(box, sum={"rivals": [{"repo": "same", "profile": "Same"}]})
    before = await list_run_ids(runtime, "track_brands.compare_rival")
    writer = get_workflow("track_brands.sum_up_brand")

    await wait_for_the_end(runtime.engine, await writer.start(subject=brand))
    [started] = await list_new_runs(runtime, "track_brands.compare_rival", before)
    run = await wait_for_the_end(runtime.engine, await writer.start(subject=brand))

    assert run.state == RunState.FINISHED
    assert await list_run_ids(runtime, "track_brands.compare_rival") == before | {started.id}


async def test_a_step_starts_once_on_each_row_that_links_to_the_owner_and_each_changed_row(
    runtime, box
):
    brand = await add_brand(runtime, "linked", profile="Profile")
    await add_rival(runtime, "both", brand)
    await add_rival(runtime, "owner", brand)
    rivals = [{"repo": "both", "profile": "New"}, {"repo": "listed"}]
    answering_scripts(box, sum={"rivals": rivals})
    before = await list_run_ids(runtime, "track_brands.compare_rival")

    writer = get_workflow("track_brands.sum_up_brand")
    await wait_for_the_end(runtime.engine, await writer.start(subject=brand))

    started = await list_new_runs(runtime, "track_brands.compare_rival", before)
    assert sorted(run.subject_key for run in started) == ["both", "listed", "owner"]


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
    while not await list_ended_runs(runtime, "track_brands.compare_rival", rival):
        assert asyncio.get_event_loop().time() < deadline
        await asyncio.sleep(0.1)

    await replay(run_id)
    release.set()

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert len(await list_ended_runs(runtime, "track_brands.compare_rival", rival)) == 1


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
    while not await list_ended_runs(runtime, "track_brands.compare_rival", rival):
        assert asyncio.get_event_loop().time() < deadline
        await asyncio.sleep(0.1)
    async with asgi_client(admin_api()) as client:
        await client.delete(f"/api/apps/track_brands/actions/records/rival/{rival.id}")

    await replay(run_id)
    release.set()

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)


async def test_changes_while_a_run_goes_join_the_run_that_waits(runtime, box):
    release = asyncio.Event()

    async def script(command, **kwargs):
        await release.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    compare = get_workflow("track_brands.compare_rival")
    await add_brand(runtime, "line-owner")
    rival = await add_rival(runtime, "getdruks/line")
    async with asgi_client(admin_api()) as client:
        path = f"/api/apps/track_brands/actions/records/rival/{rival.id}/edit"
        [going] = (await client.patch(path, json={"profile": "First"})).json()["started"]
        await wait_for_the_state(runtime.engine, going["run"], RunState.RUNNING)
        [second] = (await client.patch(path, json={"profile": "Second"})).json()["started"]
        [third] = (await client.patch(path, json={"profile": "Third"})).json()["started"]
        started_id = await compare.start({"brand": "line-owner"}, subject=rival)
    release.set()

    assert third["run"] == second["run"] not in (going["run"], started_id)
    for run_id in (going["run"], second["run"], started_id):
        assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def tick(kind):
    """Fire one tick of the cron of ``kind`` now, and give the result of the tick once it
    ended."""
    tick_id = await trigger_schedule(kind)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    return await DBOS.get_event_async(tick_id, "rows", timeout_seconds=0)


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
    assert await list_feed_lines(runtime, "workflow.not_started", bo_row) == [
        f"sort_inbox on row {bo_row.id}: bo-inbox@example.com cannot use the app sort_inboxes. "
        "Ask an admin to add bo-inbox@example.com to a team that lists the app."
    ]


REMIND = "watch_contenders.remind_contender"


def get_time_ahead(hours=1):
    """A time ``hours`` from now, in whole seconds. It is far ahead, because a time that
    passes before Druks writes it sets no timer, and a write can take seconds in CI."""
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(microsecond=0)


async def run_the_timer(kind, row_id, time):
    """Run the timer that waits for ``time`` now."""
    timer_id = f"{constants.TIMER_WORKFLOW}:{kind}:{row_id}:{time.isoformat()}"
    timer = await DBOS.retrieve_workflow_async(timer_id)
    delay_until = (await timer.get_status()).delay_until_epoch_ms / 1000
    assert 0 <= delay_until - time.timestamp() < 60
    await DBOS.set_workflow_delay_async(timer_id, delay_seconds=0)
    await timer.get_result()


async def test_an_edit_to_a_new_time_starts_one_run_at_the_new_time_and_none_at_the_old_time(
    runtime, box
):
    box.script = AsyncMock(return_value=printing({}))
    contender = await add_row(
        runtime.engine, get_workflow(REMIND).subject, repo="getdruks/timed-move"
    )
    old, new = get_time_ahead(1), get_time_ahead(2)

    async with asgi_client(admin_api()) as client:
        path = f"/api/apps/watch_contenders/actions/records/contender/{contender.id}/edit"
        for due in (old, new):
            await client.patch(path, json={"due": due.isoformat()})

    await run_the_timer(REMIND, contender.id, old)
    assert not await list_ended_runs(runtime, REMIND, contender)
    await run_the_timer(REMIND, contender.id, new)
    assert len(await list_ended_runs(runtime, REMIND, contender)) == 1


async def test_a_start_of_druks_sets_one_timer_for_a_row_that_holds_a_time_ahead(
    runtime, box, caplog
):
    box.script = AsyncMock(return_value=printing({}))
    caplog.set_level(logging.INFO, logger=workflow_body.__name__)
    due = get_time_ahead()
    held = await add_row(
        runtime.engine, get_workflow(REMIND).subject, repo="getdruks/timed-start", due=due
    )
    app = app_registry.get("watch_contenders")

    await app.on_startup()
    await app.on_startup()

    await run_the_timer(REMIND, held.id, due)
    [run] = await list_ended_runs(runtime, REMIND, held)
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)
    assert (run.state, run.account_id) == (RunState.FINISHED, default.id)
    assert not await is_unattended(run.id)
    logged = [
        record.getMessage() for record in caplog.records if record.name == workflow_body.__name__
    ]
    assert any(line.startswith(f"{REMIND}: ") for line in logged)


def list_stdins(box, script):
    """What each call of the script ``script`` read on stdin."""
    return [
        json.loads(call.kwargs["stdin"])
        for call in box.script.await_args_list
        if call.args[0][2] == script
    ]


async def test_a_finished_workflow_file_starts_listeners_with_no_row_and_a_retry_keeps_the_depth(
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
    reports = await list_run_ids(runtime, "follow_teams.report_scans")
    filings = await list_run_ids(runtime, "file-scan-report")
    async with session_scope(runtime.engine) as session:
        scanner = await Account.get_or_create(session, "scanner@example.com")

    scan_id = await get_workflow("scan-all-teams").start(subject=None, account_id=scanner.id)

    await wait_for_the_end(runtime.engine, scan_id)
    [report] = await list_new_runs(runtime, "follow_teams.report_scans", reports)
    [filing] = await list_new_runs(runtime, "file-scan-report", filings)
    assert (report.state, filing.state) == (RunState.FINISHED, RunState.FAILED)
    assert [read["workflow"]["findings"] for read in list_stdins(box, "report")] == ["Two"]
    api = FastAPI()
    api.include_router(runs_api.router)
    api.dependency_overrides[current_account] = admin_account
    async with asgi_client(api) as client:
        shown = await client.get(f"/api/runs/{filing.id}")
        retried = await client.post(f"/api/runs/{filing.id}/retry")
    assert not shown.json()["subject"]
    retry = await wait_for_the_end(runtime.engine, retried.json()["run"])
    assert retry.state == RunState.FINISHED
    async with get_session(runtime.engine) as session:
        depths = await session.execute(
            select(
                workflow_status.c.workflow_uuid,
                workflow_status.c.attributes["depth"].as_integer(),
            ).where(workflow_status.c.workflow_uuid.in_([scan_id, filing.id, retry.id]))
        )
    assert dict(depths.all()) == {scan_id: None, filing.id: 1, retry.id: 1}
    assert (filing.started_by, retry.started_by) == ("workflow", None)
    run_ids = (scan_id, report.id, filing.id, retry.id)
    assert [await is_unattended(run_id) for run_id in run_ids] == [False] * 4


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
    rate = get_workflow("follow_teams.rate_team")
    team = await add_row(runtime.engine, rate.subject, name="call-failed")
    rated = await list_run_ids(runtime, "rate-a-team")

    run_id = await rate.start(subject=team)

    failed = await wait_for_the_end(runtime.engine, run_id)
    [called] = await list_new_runs(runtime, "rate-a-team", rated)
    assert (failed.state, called.state) == (RunState.FAILED, RunState.FAILED)
    assert failed.failure.startswith(
        "The step 'rate' of the workflow 'follow_teams.rate_team' did not finish, because "
        "the workflow 'rate-a-team' failed: "
    )
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)
    [again] = await list_new_runs(runtime, "rate-a-team", rated | {called.id})
    assert (retry.state, again.state) == (RunState.FINISHED, RunState.FINISHED)
    # The start names no account. Its called runs and its retry copy its mark.
    run_ids = (run_id, called.id, retry_id, again.id)
    assert [await is_unattended(each) for each in run_ids] == [True] * 4


async def save_file(runtime, *texts) -> str:
    """Save each of ``texts`` as a manifest file, and return the id of the release that this
    makes the current one of the process."""
    headers = [(text, yaml.safe_load(text)) for text in texts]
    files = [
        SourceFile(header["kind"], header["name"], f"{header['name']}.yaml", text)
        for text, header in headers
    ]
    release = get_definitions().files.put(files)
    set_definitions(Definitions.read(release))
    async with session_scope(runtime.engine) as session:
        release_id = (await Catalog.current(session)).release_id
        # The harness makes the release without its files, and Continue compares them.
        for file in release.files:
            manifest = insert_new(ManifestText).values(digest=file.digest, text=file.text)
            await session.execute(manifest.on_conflict_do_nothing())
            row = insert_new(ReleaseFile).values(
                release_id=release_id,
                kind=file.kind,
                name=file.name,
                file_name=file.file_name,
                origin=file.origin,
                digest=file.digest,
                changed_at=file.changed_at,
            )
            await session.execute(row.on_conflict_do_nothing())
        return release_id


async def test_a_retry_and_a_called_run_keep_a_release_that_is_not_current_any_more(
    runtime, box, scout, turns
):
    judged = []

    async def script(command, **kwargs):
        if command[2] in ("judge", "grade"):
            judged.append(command[2])
            # The first run of the Workflow file fails, and the next ones end well.
            return subprocess.CompletedProcess(
                [], len(judged) == 1, stdout='{"rating": 8}', stderr=""
            )
        return printing({})

    box.script = AsyncMock(side_effect=script)
    rate = get_workflow("follow_teams.rate_team")
    team = await add_row(runtime.engine, rate.subject, name="release-moved")
    rated = await list_run_ids(runtime, "rate-a-team")
    failed = await wait_for_the_end(runtime.engine, await rate.start(subject=team))
    [called] = await list_new_runs(runtime, "rate-a-team", rated)
    newest = await save_file(runtime, RATE_WORKFLOW_FILE.replace("run: judge", "run: grade"))

    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, failed.id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)
    [again] = await list_new_runs(runtime, "rate-a-team", rated | {called.id})
    rate = get_workflow("follow_teams.rate_team")
    started = await wait_for_the_end(runtime.engine, await rate.start(subject=team))
    ticked = await wait_for_the_end(runtime.engine, await trigger_schedule("review-a-push"))

    assert (failed.state, retry.state, started.state) == (
        RunState.FAILED,
        RunState.FINISHED,
        RunState.FINISHED,
    )
    first = failed.release_id
    assert first != newest
    assert [run.release_id for run in (failed, called, retry, again)] == [first] * 4
    assert [run.release_id for run in (started, ticked)] == [newest] * 2
    assert judged == ["judge", "judge", "grade"]


POST_FILE = """
apiVersion: druks/v1
kind: Workflow
name: draft-a-post
runs: {onDemand: true}
inputs:
  - {name: topic, type: text}
outputs:
  - {name: post}
steps:
  - name: draft
    run: draft
    outputs:
      - {name: post, type: text}
  - name: check
    run: check
"""
ASK_FILE = POST_FILE.replace(
    "  - name: check\n    run: check\n",
    "  - {name: confirm, ask: [post]}\n  - {name: send, run: send}\n",
)


def count_scripts(box) -> dict[str, int]:
    """How often each script ran."""
    return dict(Counter(call.args[0][2] for call in box.script.await_args_list))


def runs_api_of_an_admin() -> FastAPI:
    """The routes of the runs, called as an admin. A refusal has its code, as in the server."""
    api = FastAPI()
    api.include_router(runs_api.router)
    api.add_exception_handler(AgentApiError, _agent_api_error_handler)
    api.dependency_overrides[current_account] = admin_account
    return api


async def continue_run(run_id) -> httpx.Response:
    async with asgi_client(runs_api_of_an_admin()) as client:
        return await client.post(f"/api/runs/{run_id}/continue")


async def read_run(run_id) -> dict:
    async with asgi_client(runs_api_of_an_admin()) as client:
        return (await client.get(f"/api/runs/{run_id}")).json()


async def test_a_failed_run_continues_on_the_current_file_with_the_steps_that_it_finished(
    runtime, box
):
    async def script(command, **kwargs):
        if command[2] == "draft":
            return printing({"post": "A post"})
        return subprocess.CompletedProcess([], command[2] == "check", stdout="{}", stderr="")

    box.script = AsyncMock(side_effect=script)
    first = await save_file(runtime, POST_FILE)
    run_id = await get_workflow("draft-a-post").start({"topic": "Rain"}, subject=None)
    failed = await wait_for_the_end(runtime.engine, run_id)
    assert (failed.state, failed.release_id) == (RunState.FAILED, first)
    # The run has the current file, so a retry does all that Continue could.
    assert not (await read_run(run_id))["canContinue"]

    # The prompt or the script of a finished step can change: it does not run again.
    newest = await save_file(
        runtime,
        POST_FILE.replace("run: check", "run: check-again").replace("run: draft", "run: redraft"),
    )
    assert (await read_run(run_id))["canContinue"]
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)
    assert (retry.state, retry.release_id) == (RunState.FAILED, first)
    answer = await continue_run(retry_id)

    assert answer.status_code == 200, answer.text
    continued = await wait_for_the_end(runtime.engine, answer.json()["run"])
    assert (continued.state, continued.release_id) == (RunState.FINISHED, newest)
    assert count_scripts(box) == {"draft": 1, "check": 2, "check-again": 1}
    async with get_session(runtime.engine) as session:
        given = await session.scalar(select(Run.result).where(Run.id == continued.id))
        assert given == {"post": "A post"}
        assert (await session.get(Run, retry_id)).state == RunState.FAILED
    # The run that goes on shows each step, also those that the run before it did.
    shown = await list_shown_steps(continued.id)
    assert [step["name"] for step in shown] == ["draft", "check"]


async def test_a_waiting_run_ends_and_asks_again_on_the_current_file(runtime, box):
    answering_scripts(box, draft={"post": "A post"})
    first = await save_file(runtime, ASK_FILE)
    run_id = await get_workflow("draft-a-post").start({"topic": "Rain"}, subject=None)
    await wait_for_the_ask(runtime.engine, run_id)
    early = await continue_run(run_id)
    assert (early.status_code, early.json()["code"]) == (409, "RUN_HAS_CURRENT_FILE")
    newest = await save_file(
        runtime,
        ASK_FILE.replace("ask: [post]", "ask: [topic, post]").replace("run: send", "run: send-it"),
    )

    answer = await continue_run(run_id)

    assert answer.status_code == 200, answer.text
    stopped = await wait_for_the_end(runtime.engine, run_id)
    assert (stopped.state, stopped.failure, stopped.release_id) == (
        RunState.CANCELLED,
        CONTINUED_FAILURE,
        first,
    )
    _, ask = await wait_for_the_ask(runtime.engine, answer.json()["run"])
    assert "Rain" in json.dumps(ask) and "A post" in json.dumps(ask)
    await answer_the_ask(runtime.engine, answer.json()["run"], "continue", {})
    continued = await wait_for_the_end(runtime.engine, answer.json()["run"])
    assert (continued.state, continued.release_id) == (RunState.FINISHED, newest)
    assert count_scripts(box) == {"draft": 1, "send-it": 1}
    twice = await continue_run(run_id)
    assert (twice.status_code, twice.json()["code"]) == (409, "RUN_NOT_STOPPED")


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (
            "name: draft\n",
            "name: write\n",
            "the run finished the step 'draft' where the current file has the step 'write'",
        ),
        (
            "steps:\n",
            "steps:\n  - {name: look, run: look}\n",
            "the run finished the step 'draft' where the current file has the step 'look'",
        ),
        (
            "      - {name: post, type: text}",
            "      - {name: post, type: text}\n      - {name: title, type: text}",
            "what the step 'draft' gave does not fit its outputs in the current file: title",
        ),
        (
            "  - {name: topic, type: text}",
            "  - {name: topic, type: text}\n  - {name: tone, type: text, optional: true}",
            "the current file has the new input tone",
        ),
    ],
)
async def test_a_run_does_not_continue_on_a_file_that_does_not_fit_what_it_finished(
    runtime, box, old, new, reason
):
    answering_scripts(box, draft={"post": "A post"})
    await save_file(runtime, ASK_FILE)
    run_id = await get_workflow("draft-a-post").start({"topic": "Rain"}, subject=None)
    await wait_for_the_ask(runtime.engine, run_id)
    await save_file(runtime, ASK_FILE.replace(old, new))

    answer = await continue_run(run_id)

    assert (answer.status_code, answer.json()["code"]) == (409, "CANNOT_CONTINUE"), answer.text
    assert f"cannot continue on the current file: {reason}. Start the" in answer.json()["message"]
    # The run still waits on its own file, and it goes on there.
    assert await list_run_ids(runtime, "draft-a-post") >= {run_id}
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def test_a_run_whose_release_is_gone_continues_but_does_not_start_again(runtime, box):
    async def script(command, **kwargs):
        if command[2] == "draft":
            return printing({"post": "A post"})
        return subprocess.CompletedProcess([], command[2] == "check", stdout="{}", stderr="")

    box.script = AsyncMock(side_effect=script)
    first = await save_file(runtime, POST_FILE)
    run_id = await get_workflow("draft-a-post").start({"topic": "Rain"}, subject=None)
    await wait_for_the_end(runtime.engine, run_id)
    await save_file(runtime, POST_FILE.replace("run: check", "run: check-again"))
    async with session_scope(runtime.engine) as session:
        await session.execute(
            update(Release).where(Release.id == first).values(state=ReleaseState.REMOVED)
        )
    definitions._releases.pop(first)

    async with asgi_client(runs_api_of_an_admin()) as client:
        refused = await client.post(f"/api/runs/{run_id}/retry")
    assert (refused.status_code, refused.json()["code"]) == (409, "FILES_REMOVED")
    assert "Continue the run on the current file" in refused.json()["message"]
    answer = await continue_run(run_id)
    assert answer.status_code == 200, answer.text
    continued = await wait_for_the_end(runtime.engine, answer.json()["run"])
    assert continued.state == RunState.FINISHED


async def test_a_called_run_waits_on_the_file_of_its_caller_and_does_not_continue_alone(
    runtime, box
):
    answering_scripts(box)
    run_id, checking, confirming = await call_to_confirm(runtime, "called-continues")
    changed = CONFIRM_TEAM_FILE + "  - {name: note, run: note}\n"
    await save_file(runtime, changed)

    answer = await continue_run(confirming)

    assert (answer.status_code, answer.json()["code"]) == (409, "RUN_IS_CALLED"), answer.text
    await answer_the_ask(runtime.engine, confirming, "continue", {})
    for each in (confirming, checking, run_id):
        assert (await wait_for_the_end(runtime.engine, each)).state == RunState.FINISHED
    assert "note" not in count_scripts(box)


async def test_a_replay_of_a_tick_keeps_its_release_after_another_one_is_current(
    runtime, scout, turns, monkeypatch
):
    workflow = get_workflow("review-a-push")
    run_body = getattr(workflow, workflow._body_method)
    given = []
    is_replayed = asyncio.Event()

    async def wait_for_the_replay(self, **inputs):
        given.append(self._release_id)
        if len(given) == 1:
            await is_replayed.wait()
        return await run_body(self, **inputs)

    monkeypatch.setattr(workflow, workflow._body_method, wait_for_the_replay)
    tick_id = await trigger_schedule("review-a-push")
    async with asyncio.timeout(15):
        while not given:
            await asyncio.sleep(0.05)
    first = get_definitions().release_id
    newest = await save_file(runtime, RATE_WORKFLOW_FILE.replace("run: judge", "run: grade"))
    async with get_session(runtime.engine) as session:
        assert (await Catalog.current(session)).release_id == newest

    await replay(tick_id)
    run = await wait_for_the_end(runtime.engine, tick_id)
    is_replayed.set()

    assert given == [first, first]
    assert (run.state, run.release_id) == (RunState.FINISHED, first)


async def wait_for_the_calls(run_id, kind, count=1):
    """The id of each run of the workflow ``kind`` that the run ``run_id`` started, in the
    order of the starts, once it started ``count`` of them."""
    async with asyncio.timeout(15):
        while True:
            recorded = await DBOS.list_workflow_steps_async(run_id)
            called = [
                step["child_workflow_id"] for step in recorded if step["function_name"] == kind
            ]
            if len(called) == count:
                return called
            await asyncio.sleep(0.1)


async def stop_run(run_id, reason="Not now."):
    """Stop the run ``run_id`` as an admin does, with ``reason``."""
    api = FastAPI()
    api.include_router(runs_api.router)
    api.dependency_overrides[current_account] = admin_account
    async with asgi_client(api) as client:
        stopped = await client.post(f"/api/runs/{run_id}/cancel", json={"reason": reason})
    assert stopped.json()["result"] == "cancelled"


async def call_to_confirm(runtime, name):
    """Start ``confirm_team`` on a new Squad. Give the ids of its run, of the run that it
    called and of the run that this one called, once the last one waits for its answer."""
    confirm = get_workflow("follow_teams.confirm_team")
    team = await add_row(runtime.engine, confirm.subject, name=name)
    run_id = await confirm.start(subject=team)
    [checking] = await wait_for_the_calls(run_id, "check-a-team")
    [confirming] = await wait_for_the_calls(checking, "confirm-a-team")
    await wait_for_the_ask(runtime.engine, confirming)
    return run_id, checking, confirming


async def test_a_stop_of_a_caller_stops_each_run_below_it_and_a_retry_calls_them_again(
    runtime, box
):
    run_ids = await call_to_confirm(runtime, "stopped")

    await stop_run(run_ids[0], "Not now.")

    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]
    assert [(run.state, run.failure) for run in runs] == [(RunState.CANCELLED, "Not now.")] * 3
    # The question of the lowest run ended with it.
    assert (runs[2].input_gate, runs[2].input_request) == (None, None)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_ids[0])).retry()
    [checking] = await wait_for_the_calls(retry_id, "check-a-team")
    [confirming] = await wait_for_the_calls(checking, "confirm-a-team")
    assert not {checking, confirming} & set(run_ids)
    await wait_for_the_ask(runtime.engine, confirming)
    await answer_the_ask(runtime.engine, confirming, "continue", {})
    for run_id in (confirming, checking, retry_id):
        assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def test_a_stop_of_a_caller_leaves_a_run_that_it_started_with_no_wait(runtime, box):
    answering_scripts(box)
    review = get_workflow("review-a-reply")
    listed = Start(review, inputs={"reply": "Hello"}).as_dict()
    run_id = await runtime.caller.start(subject=None, called=[listed], independent=[listed])
    independent_id, called_id = await wait_for_the_calls(run_id, review.kind, count=2)
    for started_id in (independent_id, called_id):
        await wait_for_the_ask(runtime.engine, started_id)

    await stop_run(run_id)

    assert (await wait_for_the_end(runtime.engine, called_id)).state == RunState.CANCELLED
    await answer_the_ask(runtime.engine, independent_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, independent_id)).state == RunState.FINISHED


@pytest.mark.parametrize("first", ["person", "caller"])
async def test_a_stop_of_a_caller_leaves_the_run_of_a_row_that_another_start_shares(
    runtime, box, monkeypatch, first
):
    hold, review = runtime.hold, get_workflow("review-a-reply")
    monkeypatch.setattr(hold, "released", asyncio.Event())
    peer = await add_row(runtime.engine, hold.subject, repo=f"getdruks/shared-by-{first}")
    called = [
        {"workflow": hold.kind, "row": peer.id, "key": peer.key, "inputs": {}, "account": None},
        Start(review, inputs={"reply": "Hello"}).as_dict(),
    ]
    # The start of the caller gets the run that the person started, or the start of the
    # person gets the run that the caller started.
    if first == "person":
        person_start = await hold.start(subject=peer)
    run_id = await runtime.caller.start(subject=None, called=called, independent=[])
    [shared_id] = await wait_for_the_calls(run_id, hold.kind)
    [called_id] = await wait_for_the_calls(run_id, review.kind)
    if first == "caller":
        person_start = await hold.start(subject=peer)
    assert person_start == shared_id
    await wait_for_the_ask(runtime.engine, called_id)

    await stop_run(run_id)

    assert (await wait_for_the_end(runtime.engine, called_id)).state == RunState.CANCELLED
    hold.released.set()
    assert (await wait_for_the_end(runtime.engine, shared_id)).state == RunState.FINISHED


async def start_reviews(runtime, name, reviewers, **inputs):
    review = get_workflow("follow_teams.review_team")
    team = await add_row(runtime.engine, review.subject, name=name, reviewers=reviewers)
    return team, await review.start(subject=team, **inputs)


async def test_for_each_starts_all_runs_before_it_waits_and_keeps_the_order(runtime, box):
    together = asyncio.Barrier(3)
    runs = {}

    async def script(command, **kwargs):
        if command[2] == "assess":
            reviewer = json.loads(kwargs["stdin"])["workflow"]["reviewer"]
            runs[reviewer] = DBOS.workflow_id
            async with asyncio.timeout(10):
                await together.wait()
            if reviewer == "design":
                await wait_for_the_end(runtime.engine, runs["behavior"])
            if reviewer == "security":
                return printing({})
            return printing({"findings": reviewer.upper(), "reviewed_at": "2026-03-01T10:00:00Z"})
        return printing({})

    box.script = AsyncMock(side_effect=script)
    reviewers = ["design", "security", "behavior"]
    team, run_id = await start_reviews(runtime, "parallel", reviewers)

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    [report] = list_stdins(box, "report")
    assert report["workflow"]["findings"] == ["DESIGN", None, "BEHAVIOR"]
    # The step joins the lists of an output with 'many' into one list.
    assert report["workflow"]["sources"] == [
        source for name in reviewers for source in ("parallel", name)
    ]
    time = datetime(2026, 3, 1, 10, tzinfo=UTC)
    assert await list_rows(runtime.engine, type(team), "reviewed_at", id=team.id) == [
        ([time, None, time],)
    ]


@pytest.mark.parametrize("reviewers", [["design", "security"], []])
async def test_for_each_saves_a_many_field_and_can_return_its_input(runtime, box, reviewers):
    answering_scripts(box, assess={"findings": "OK"})
    reviews = await list_run_ids(runtime, "review-a-team")
    team, run_id = await start_reviews(runtime, f"saved-{len(reviewers)}", reviewers)

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert len(list_stdins(box, "assess")) == len(reviewers)
    [report] = list_stdins(box, "report")
    assert report["workflow"]["reviewer"] == reviewers
    # The page of the run shows each run that the step started, with its item.
    review, _report, _approve = await list_shown_steps(run_id)
    assert [(started["item"], started["state"]) for started in review["runs"]] == [
        (reviewer, "finished") for reviewer in reviewers
    ]
    started = {started["run"] for started in review["runs"]}
    assert started == await list_run_ids(runtime, "review-a-team") - reviews
    assert await list_rows(runtime.engine, type(team), "findings", id=team.id) == [
        (["OK"] * len(reviewers),)
    ]


async def test_for_each_over_a_many_field_that_nobody_filled_starts_no_workflow(runtime, box):
    answering_scripts(box)
    review = get_workflow("follow_teams.review_team")
    team = await add_row(runtime.engine, review.subject, name="unfilled")

    run = await wait_for_the_end(runtime.engine, await review.start(subject=team))

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert list_stdins(box, "assess") == []
    [report] = list_stdins(box, "report")
    assert report["workflow"]["reviewer"] == []


async def retry_reviews(runtime, box, run_id):
    """Retry the run ``run_id`` with reviews that pass, and give the reviewer of each
    review that ran again, sorted."""
    answering_scripts(box, assess={"findings": "retried"})
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)
    assert (retry.state, retry.failure) == (RunState.FINISHED, None)
    # The page of the retry shows the new run of each review that failed, not the old one.
    [review] = [step for step in await list_shown_steps(retry_id) if step["name"] == "review"]
    assert [(started["item"], started["state"]) for started in review["runs"]] == [
        (reviewer, "finished") for reviewer in ("design", "security", "behavior")
    ]
    return sorted(read["workflow"]["reviewer"] for read in list_stdins(box, "assess"))


async def test_for_each_waits_for_the_last_run_and_retries_only_the_second(runtime, box):
    release = asyncio.Event()

    async def script(command, **kwargs):
        reviewer = json.loads(kwargs["stdin"])["workflow"]["reviewer"]
        if reviewer == "security":
            return subprocess.CompletedProcess([], 1, stdout="", stderr="no access")
        if reviewer == "behavior":
            await release.wait()
        return printing({"findings": reviewer})

    box.script = AsyncMock(side_effect=script)
    _, run_id = await start_reviews(runtime, "one-failure", ["design", "security", "behavior"])
    try:
        async with asyncio.timeout(10):
            while not any(step["error"] for step in await DBOS.list_workflow_steps_async(run_id)):
                await asyncio.sleep(0.05)
        async with get_session(runtime.engine) as session:
            assert (await session.get(Run, run_id)).state == RunState.RUNNING
    finally:
        release.set()

    failed = await wait_for_the_end(runtime.engine, run_id)
    assert failed.state == RunState.FAILED
    assert "step 'review'" in failed.failure
    assert "workflow 'review-a-team'" in failed.failure
    assert "security" in failed.failure and "no access" in failed.failure
    assert not list_stdins(box, "report")
    assert await retry_reviews(runtime, box, run_id) == ["security"]
    [report] = list_stdins(box, "report")
    assert report["workflow"]["findings"] == ["design", "retried", "behavior"]


async def test_for_each_retries_both_failed_runs_and_keeps_the_finished_one(runtime, box):
    async def script(command, **kwargs):
        reviewer = json.loads(kwargs["stdin"])["workflow"]["reviewer"]
        if reviewer == "security":
            return printing({"findings": "kept"})
        return subprocess.CompletedProcess([], 1, stdout="", stderr="offline")

    box.script = AsyncMock(side_effect=script)
    _, run_id = await start_reviews(runtime, "two-failures", ["design", "security", "behavior"])

    failed = await wait_for_the_end(runtime.engine, run_id)
    assert failed.state == RunState.FAILED
    assert "design" in failed.failure and "behavior" in failed.failure
    assert await retry_reviews(runtime, box, run_id) == ["behavior", "design"]
    [report] = list_stdins(box, "report")
    assert report["workflow"]["findings"] == ["retried", "kept", "retried"]


async def test_a_stop_during_for_each_stops_the_runs_that_work(runtime, box):
    working = []

    async def script(command, **kwargs):
        reviewer = json.loads(kwargs["stdin"])["workflow"]["reviewer"]
        if reviewer == "security":
            return printing({"findings": "kept"})
        working.append(reviewer)
        await asyncio.Event().wait()

    box.script = AsyncMock(side_effect=script)
    _, run_id = await start_reviews(runtime, "stopped-reviews", ["design", "security", "behavior"])
    reviews = await wait_for_the_calls(run_id, "review-a-team", count=3)
    await wait_for_the_end(runtime.engine, reviews[1])
    async with asyncio.timeout(10):
        while len(working) < 2:
            await asyncio.sleep(0.05)
    # The first review still works, so the run has not ended one wait.
    recorded = await DBOS.list_workflow_steps_async(run_id)
    assert "DBOS.getResult" not in [step["function_name"] for step in recorded]

    await stop_run(run_id)

    runs = [await wait_for_the_end(runtime.engine, each) for each in (run_id, *reviews)]
    assert [run.state for run in runs] == [
        RunState.CANCELLED,
        RunState.CANCELLED,
        RunState.FINISHED,
        RunState.CANCELLED,
    ]


async def test_a_stop_of_a_retry_stops_the_runs_that_took_the_place_of_the_failed_runs(
    runtime, box
):
    async def script(command, **kwargs):
        await asyncio.Event().wait()

    box.script = AsyncMock(
        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="offline")
    )
    _, run_id = await start_reviews(runtime, "stopped-retry", ["design", "security"])
    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FAILED
    reviews = await wait_for_the_calls(run_id, "review-a-team", count=2)
    box.script = AsyncMock(side_effect=script)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()
    replacements = await wait_for_the_calls(retry_id, "review-a-team", count=2)
    assert not set(replacements) & set(reviews)

    # No worker has to take a run from the queue before the stop finds it.
    await stop_run(retry_id, "Stop again.")

    stopped = [await wait_for_the_end(runtime.engine, each) for each in replacements]
    assert [(run.state, run.failure) for run in stopped] == [
        (RunState.CANCELLED, "Stop again.")
    ] * 2


async def test_a_request_for_changes_starts_each_review_again_with_the_current_list(runtime, box):
    async def script(command, **kwargs):
        if command[2] == "assess":
            reviewer = json.loads(kwargs["stdin"])["workflow"]["reviewer"]
            return printing({"findings": f"second {reviewer}"})
        return printing({})

    answering_scripts(box, assess={"findings": "first"})
    team, run_id = await start_reviews(runtime, "revised", ["design", "security"], confirm=True)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    table = type(team).__table__
    async with session_scope(runtime.engine) as session:
        await session.execute(
            update(table).where(table.c.id == team.id).values(reviewers=["security", "behavior"])
        )

    box.script = AsyncMock(side_effect=script)
    await answer_the_ask(runtime.engine, run_id, "request_changes", {}, note="Check again.")
    await wait_for_the_ask(runtime.engine, run_id, after=run.input_requested_at)
    await answer_the_ask(runtime.engine, run_id, "continue", {})

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    assert len(list_stdins(box, "assess")) == 2
    [report] = list_stdins(box, "report")
    assert report["workflow"]["reviewer"] == ["security", "behavior"]
    assert report["workflow"]["findings"] == ["second security", "second behavior"]
    assert report["record"]["findings"] == ["second security", "second behavior"]


SURVEY_ANSWERS = {
    "Study": ("note", "study-a-repo.study"),
    "Look": ("finding", "look-at-a-repo.look"),
    "Sum": ("summary", "survey-a-repo.sum_up"),
}


def surveying(box, before=None) -> AsyncMock:
    """The agent of the survey files. Each call answers the id of its run. It first awaits
    ``before``, if any, with the first word of its task and with its box. It keeps a
    session file for each call, as a harness does."""

    async def run_agent(harness, manifest, *, artifact_dir, call_id, prompt, **_kwargs):
        host_id, _, run_id = box.agents[-1]
        (artifact_dir / call_id).mkdir(parents=True, exist_ok=True)
        (artifact_dir / call_id / harness.session_filename).write_text("")
        # The prompt of the agent comes before the task, and a retry adds a note after it.
        word = next(word for word in SURVEY_ANSWERS if f"\n\n{word} " in prompt)
        if before:
            await before(word, host_id)
        output, agent = SURVEY_ANSWERS[word]
        return make_agent_result({output: run_id}, agent=agent)

    box.script = AsyncMock(return_value=printing({}))
    box.run_agent = AsyncMock(side_effect=run_agent)
    return box.run_agent


async def start_survey(scouts, **inputs):
    return await get_workflow("survey-a-repo").start({"scouts": scouts, **inputs}, subject=None)


def list_events(box, event) -> list[str]:
    return [host_id for logged, host_id in box.log if logged == event]


async def test_the_agents_of_a_workflow_and_of_the_workflows_that_it_calls_share_one_box(
    runtime, box, scout, monkeypatch
):
    pins = []

    async def get_public_head_commit(repo):
        pins.append(f"{len(pins) + 1:040d}")
        return pins[-1]

    monkeypatch.setattr(
        "druks.services.github.client.get_public_head_commit", get_public_head_commit
    )
    together = asyncio.Barrier(3)
    ended = []
    kept = []

    async def before(word, host_id):
        if word == "Look":
            # The lock of the box is free while an agent works, or the three never meet.
            async with asyncio.timeout(10):
                await together.wait()
            if ended:
                # A called run that ends leaves the box to the two that work.
                await wait_for_the_end(runtime.engine, ended[0])
                kept.append(("release", host_id) not in box.log)
            else:
                ended.append(DBOS.workflow_id)

    agent = surveying(box, before)
    run_id = await start_survey(["peer-scout"] * 3, repo="acme/site")

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert kept == [True, True]
    [study] = await wait_for_the_calls(run_id, "study-a-repo")
    looks = await wait_for_the_calls(run_id, "look-at-a-repo", count=3)
    # Six agent calls in the box of the caller, and the script step in its own box.
    assert box.log == [
        ("start", "host-1"),
        *[("agent", "host-1")] * 6,
        ("start", "host-2"),
        ("release", "host-2"),
        ("release", "host-1"),
    ]
    assert [host_id for host_id, command in box.checkouts if command[0] == "sh"] == [
        "host-1",
        "host-2",
    ]
    assert box.script.await_args.kwargs["cwd"] == get_repo_root("root")
    # Each call has a browser key of its own, so the box that the calls share holds none.
    assert "mcp_browser_token" not in box.secrets[0]
    folders = [folder for _, folder, _ in box.agents]
    assert all(folder.startswith(f"{get_work_root('root')}/agents/") for folder in folders)
    runs = [run for _, _, run in box.agents]
    assert (runs[0], sorted(runs[1:4]), runs[4:]) == (study, sorted(looks), [run_id, run_id])
    # Each run has a folder of its own, and two calls of one instruction have one folder.
    assert (len(set(folders[:5])), folders[5]) == (5, folders[4])
    # Each call gets an empty folder and a checkout at the commit of its run.
    assert sorted(box.emptied) == sorted(("host-1", folder) for folder in folders)
    checkouts = [
        (command[6], command[7])
        for _, command in box.checkouts
        if command[:6] == ["git", "-C", get_repo_root("root"), "worktree", "add", "--detach"]
    ]
    assert [path for path, _ in checkouts] == [f"{folder}/repo" for _, folder in box.emptied]
    commits = [commit for _, commit in checkouts]
    assert (commits[0], sorted(commits[1:4]), commits[4:]) == (pins[1], pins[2:], [pins[0]] * 2)
    # The prompt of a call names the checkout of the call.
    prompts = [call.kwargs["prompt"].rpartition("\n\n")[2] for call in agent.await_args_list]
    assert prompts[:4] == [
        f"Study {folders[0]}/repo.",
        *[f"Look at {folder}/repo." for folder in folders[1:4]],
    ]
    assert prompts[4] == f"Sum up {looks} in {folders[4]}/repo."


async def test_a_workflow_releases_its_shared_box_before_an_ask_and_opens_a_new_one_after(
    runtime, box, scout
):
    surveying(box)
    run_id = await start_survey([], confirm=True)
    await wait_for_the_ask(runtime.engine, run_id)
    parked = list(box.log)
    await answer_the_ask(runtime.engine, run_id, "continue", {})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert parked == [
        ("start", "host-1"),
        *[("agent", "host-1")] * 3,
        ("start", "host-2"),
        ("release", "host-2"),
        ("release", "host-1"),
    ]
    assert box.log[len(parked) :] == [
        ("start", "host-3"),
        ("agent", "host-3"),
        ("release", "host-3"),
    ]


async def test_an_agent_with_other_skills_gets_its_own_box_and_the_shared_box_stays(
    runtime, box, scout, reviewer
):
    surveying(box)
    run_id = await start_survey(["code-reviewer", "peer-scout"])

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    reviewing, _ = await wait_for_the_calls(run_id, "look-at-a-repo", count=2)
    assert [host_id for host_id, _, run in box.agents if run == reviewing] == ["host-2"]
    assert [host_id for host_id, _, run in box.agents if run != reviewing] == ["host-1"] * 4
    # The box of the reviewer goes with its call, and the shared box stays.
    assert box.log.index(("release", "host-2")) < box.log.index(("start", "host-3"))
    assert box.log[-4:] == [
        ("agent", "host-1"),
        ("start", "host-3"),
        ("release", "host-3"),
        ("release", "host-1"),
    ]
    assert box.log.count(("release", "host-1")) == 1


async def test_the_agents_of_a_workflow_with_no_shared_sandbox_get_a_box_each(runtime, box, scout):
    surveying(box)
    run_id = await get_workflow("scan-a-repo").start({"scouts": ["peer-scout"] * 2}, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert sorted(box.log) == sorted(
        (event, host_id)
        for host_id in ("host-1", "host-2")
        for event in ("start", "agent", "release")
    )
    assert {folder for _, folder, _ in box.agents} == {get_work_root("root")}
    assert not box.emptied


async def test_two_agents_whose_shared_box_is_lost_start_again_in_one_new_box(
    runtime, box, scout, monkeypatch
):
    monkeypatch.setattr(HarnessSandboxError, "retry_delays", (0, 0))
    together = asyncio.Barrier(2)
    failed = []
    replaced = asyncio.Event()

    async def before(word, host_id):
        if word == "Look" and host_id == "host-1":
            async with asyncio.timeout(10):
                await together.wait()
            box.lost.add("host-1")
            if failed:
                # This failure comes after a new box took the place of the lost one.
                async with asyncio.timeout(10):
                    await replaced.wait()
            failed.append(DBOS.workflow_id)
            raise HostGone("sandbox host host-1 no longer exists")
        if word == "Look":
            replaced.set()

    surveying(box, before)
    run_id = await start_survey(["peer-scout"] * 2, repo="acme/site")

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    [study] = await wait_for_the_calls(run_id, "study-a-repo")
    assert list_events(box, "start") == ["host-1", "host-2", "host-3"]
    assert [host_id for host_id, command in box.checkouts if command[0] == "sh"] == [
        "host-1",
        "host-2",
        "host-3",
    ]
    assert [host_id for host_id, _, _ in box.agents] == ["host-1"] * 3 + ["host-2"] * 4
    runs = [run for _, _, run in box.agents]
    # The study finished in the lost box, and does not work again. Both looks do.
    assert (runs[0], runs[5:]) == (study, [run_id, run_id])
    assert sorted(runs[1:3]) == sorted(runs[3:5]) == sorted(failed)
    assert list_events(box, "release") == ["host-1", "host-3", "host-2"]


async def test_a_retry_of_a_caller_opens_one_new_shared_box_for_the_run_that_failed(
    runtime, box, scout
):
    failed = []

    async def before(word, host_id):
        if word == "Look" and not failed:
            failed.append(DBOS.workflow_id)
            raise RuntimeError("no access")

    agent = surveying(box, before)
    run_id = await start_survey(["peer-scout"] * 3)
    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FAILED
    looks = await wait_for_the_calls(run_id, "look-at-a-repo", count=3)
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run_id)).retry()

    retry = await wait_for_the_end(runtime.engine, retry_id)
    assert (retry.state, retry.failure) == (RunState.FINISHED, None)
    again = await wait_for_the_calls(retry_id, "look-at-a-repo", count=3)
    assert [new == old for new, old in zip(again, looks, strict=True)] == [
        old not in failed for old in looks
    ]
    # The run that starts before the new caller works in the box of that caller.
    assert box.log == [
        ("start", "host-1"),
        *[("agent", "host-1")] * 4,
        ("release", "host-1"),
        ("start", "host-2"),
        *[("agent", "host-2")] * 3,
        ("start", "host-3"),
        ("release", "host-3"),
        ("release", "host-2"),
    ]
    assert [run for _, _, run in box.agents[4:]] == [
        *(set(again) - set(looks)),
        retry_id,
        retry_id,
    ]
    assert not await get_client().exists(SHARED_SANDBOX_KEY.format(name=run_id))
    # Each look gave the id of its run, and the list keeps the order of the scouts.
    assert f"Sum up {again} in " in agent.await_args.kwargs["prompt"]


async def test_a_called_run_that_still_works_keeps_the_box_for_the_retry_of_its_caller(
    runtime, box, scout, monkeypatch
):
    go = asyncio.Event()
    retried = asyncio.Event()
    held = []

    async def before(word, host_id):
        if word == "Look":
            await go.wait()
            if DBOS.workflow_id in held:
                await retried.wait()

    async def fail(run_id, **kwargs):
        raise RuntimeError("down")

    surveying(box, before)
    run_id = await start_survey(["peer-scout"] * 2)
    try:
        looks = await wait_for_the_calls(run_id, "look-at-a-repo", count=2)
        async with asyncio.timeout(10):
            while len(box.agents) < 3:
                await asyncio.sleep(0.05)
        held.append(looks[1])
        # The caller fails at its wait for the second look, which still works.
        with monkeypatch.context() as patch:
            patch.setattr("druks.durable.engine.retrieve_workflow", fail)
            go.set()
            assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FAILED
        assert ("release", "host-1") not in box.log
        async with session_scope(runtime.engine) as session:
            retry_id = await (await session.get(Run, run_id)).retry()
        assert await wait_for_the_calls(retry_id, "look-at-a-repo", count=2) == looks
    finally:
        go.set()
        retried.set()

    retry = await wait_for_the_end(runtime.engine, retry_id)
    assert (retry.state, retry.failure) == (RunState.FINISHED, None)
    assert box.log == [
        ("start", "host-1"),
        *[("agent", "host-1")] * 5,
        ("start", "host-2"),
        ("release", "host-2"),
        ("release", "host-1"),
    ]
    assert [run for _, _, run in box.agents[3:]] == [retry_id, retry_id]


async def test_the_agent_of_a_called_run_that_a_person_retries_alone_releases_its_box(
    runtime, box, scout
):
    failed = []

    async def before(word, host_id):
        if word == "Look" and not failed:
            failed.append(DBOS.workflow_id)
            raise RuntimeError("no access")

    surveying(box, before)
    run_id = await start_survey(["peer-scout"])
    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FAILED
    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, failed[0])).retry()

    retry = await wait_for_the_end(runtime.engine, retry_id)
    assert (retry.state, retry.failure) == (RunState.FINISHED, None)
    host_id, _, run = box.agents[-1]
    assert run == retry_id
    # The caller ended and has no retry, so no later agent comes for the box.
    assert box.log[-3:] == [("start", host_id), ("agent", host_id), ("release", host_id)]
    assert not await get_client().exists(SHARED_SANDBOX_KEY.format(name=run_id))


async def test_a_stop_keeps_the_shared_box_until_its_last_stopped_agent_leaves(runtime, box, scout):
    together = asyncio.Barrier(2)
    kept = []

    async def before(word, host_id):
        if word == "Look":
            async with asyncio.timeout(10):
                await together.wait()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # The caller ended. The stopped agent still reads its transcript from
                # the box.
                ended_key = SHARED_SANDBOX_ENDED_KEY.format(name=run_id)
                async with asyncio.timeout(10):
                    while not await get_client().exists(ended_key):
                        await asyncio.sleep(0.05)
                await asyncio.sleep(0.2)
                kept.append(("release", host_id) not in box.log)
                raise

    surveying(box, before)
    run_id = await start_survey(["peer-scout"] * 2)
    looks = await wait_for_the_calls(run_id, "look-at-a-repo", count=2)
    async with asyncio.timeout(10):
        while together.n_waiting or len(box.agents) < 3:
            await asyncio.sleep(0.05)

    await stop_run(run_id)

    runs = [await wait_for_the_end(runtime.engine, each) for each in (run_id, *looks)]
    assert [run.state for run in runs] == [RunState.CANCELLED] * 3
    async with asyncio.timeout(10):
        while ("release", "host-1") not in box.log:
            await asyncio.sleep(0.05)
    assert kept == [True, True]
    assert not await get_client().exists(SHARED_SANDBOX_KEY.format(name=run_id))


async def test_a_value_that_does_not_fit_the_listener_starts_nothing_and_gives_one_feed_line(
    runtime, box
):
    answering_scripts(box, rate={"score": 7, "grade": "A"})
    score = get_workflow("follow_teams.score_team")
    team = await add_row(runtime.engine, score.subject, name="finish-grade")

    run = await wait_for_the_end(runtime.engine, await score.start(subject=team))

    assert run.state == RunState.FINISHED
    assert await list_feed_lines(runtime, "workflow.not_started", team) == [
        "compare_team: grade.int: Input should be a valid integer, unable to parse string as "
        "an integer; grade.float: Input should be a valid number, unable to parse string as "
        "a number"
    ]
    assert await list_ended_runs(runtime, "follow_teams.compare_team", team) == []


async def test_a_start_of_a_file_workflow_with_more_than_10_runs_above_it_starts_no_run(runtime):
    peer = await add_row(runtime.engine, runtime.workflow.subject, repo="getdruks/hop")

    run_id = await runtime.relay.start(subject=None, depth=10, peer_id=peer.id)

    # Each run of the relay gives the id of the run that it started.
    for _ in range(10):
        run_id = await (await DBOS.retrieve_workflow_async(run_id)).get_result()
    last = await wait_for_the_end(runtime.engine, run_id)
    assert last.state == RunState.FAILED
    assert "the limit is 10" in last.failure
    assert await list_ended_runs(runtime, runtime.workflow.kind, peer) == []


PUBLISH = "hear_pushes.publish_site"
NOTE = "hear_pushes.note_push"
REVIEW = "hear_pushes.review"


async def add_site(runtime, repo, **fields):
    return await add_row(runtime.engine, get_workflow(PUBLISH).subject, repo=repo, **fields)


async def wait_for_signals():
    """Wait until the worker ran the subscribers of each signal that a request published."""
    async with asyncio.timeout(30):
        while await get_dbos_client().list_workflows_async(
            name=DELIVER_SIGNAL_WORKFLOW, status=["ENQUEUED", "PENDING"]
        ):
            await asyncio.sleep(0.05)


async def deliver(event, *, person=None, fail=None, **facts):
    """Deliver the event ``event`` with ``facts`` to the webhook ``Pushes``, as the GitHub
    user ``person``, and wait for its subscribers. ``fail`` names the error that the webhook
    raises after it published the event."""
    api = FastAPI()
    api.include_router(webhooks_router)
    async with asgi_client(api) as client:
        response = await client.post(
            "/_external/github/file-pushes/",
            json={
                "event": event,
                "facts": facts,
                "person": person,
                "key": str(uuid4()),
                "fail": fail,
            },
        )
    await wait_for_signals()
    return response


def push(repo):
    return {"repo": repo, "to_default_branch": True, "paths": ["index.html"], "branch": "main"}


async def list_run_ids(runtime, kind):
    async with get_session(runtime.engine) as session:
        return set((await session.scalars(select(Run.id).where(Run.kind == kind))).all())


async def is_unattended(run_id):
    """Whether the input of the run holds the mark of a run that no person stands behind."""
    [status] = await get_dbos_client().list_workflows_async(workflow_ids=[run_id])
    _, input_ = status.input["args"]
    return _UNATTENDED_INPUT_KEY in input_


async def list_new_runs(runtime, kind, before):
    """The runs of the workflow ``kind`` whose ids are not in ``before``, oldest first,
    each once it ended."""
    async with get_session(runtime.engine) as session:
        run_ids = await session.scalars(
            select(Run.id).where(Run.kind == kind, Run.id.not_in(before)).order_by(Run.id)
        )
        run_ids = run_ids.all()
    return [await wait_for_the_end(runtime.engine, run_id) for run_id in run_ids]


@pytest.fixture
def turns(runtime, monkeypatch):
    """Answer each chat turn in place of the harness."""
    messages = []

    async def answer(workflow, *args, **kwargs):
        if workflow is not chat.deliver:
            return await start_workflow(workflow, *args, **kwargs)
        async with session_scope(runtime.engine) as session:
            conversation = await session.get(Conversation, args[0])
            message = await conversation.get_unanswered_message(session)
            messages.append((conversation.agent_id, message.body))
            message.state = MessageState.REPLIED
            reply = await conversation.create_message(
                session, "The review is ready.", role=MessageRole.ASSISTANT, reply_to=message
            )
            await session.commit()
            await chat.send_assistant_message(session, conversation, reply)

    monkeypatch.setattr(get_settings().urls, "endpoint", "https://druks.example")
    monkeypatch.setattr("druks.durable.engine.start_workflow", answer)
    return messages


@pytest_asyncio.fixture(loop_scope="module")
async def slack_posts(runtime, monkeypatch):
    async with session_scope(runtime.engine):
        await install_service(
            "slack",
            access_token="xoxb-1",
            identity={"client_id": "c1", "team_id": "T1", "bot_user_id": "U9"},
            secrets={"client_secret": "cs", "signing_secret": "ss"},
        )
    posts = []

    async def post(client, *, channel, text, thread_ts, **kwargs):
        posts.append((channel, text, thread_ts))
        return Answer(channel="D1" if channel == "U1" else channel, ts=f"{len(posts)}.0")

    monkeypatch.setattr(SlackClient, "chat_postMessage", post)
    yield posts
    async with session_scope(runtime.engine) as session:
        (await Account.get_default(session)).notification_channel_id = None
        await Slack.disconnect(session)


@pytest_asyncio.fixture(loop_scope="module")
async def linked_slack(runtime, scout, slack_posts):
    async with session_scope(runtime.engine) as session:
        teammate = await Account.get_or_create(session, "teammate@example.com")
        for account_id, user_id in ((scout.owner_id, "U1"), (teammate.id, "U2")):
            await VaultSecret.connect(
                session,
                Audience.service("slack"),
                account_id=account_id,
                refresh_token="",
                scopes=["users:read"],
                identity={"authority": "https://slack.com/T1", "subject": user_id},
            )
    return slack_posts


async def review_push(runtime, repo):
    before = await list_run_ids(runtime, "review-a-push")
    await deliver("site.pushed", repo=repo, branch="review", to_default_branch=False, paths=[])
    [run] = await list_new_runs(runtime, "review-a-push", before)
    return run


async def start_room_workflow(runtime, agent, kind, **inputs):
    async with session_scope(runtime.engine) as session:
        schedule = await Schedule.create(
            session,
            account=await session.get(Account, agent.owner_id),
            agent_id=agent.id,
            source="slack",
            room_id="C41",
            tool=kind,
            tool_names=[kind],
            arguments=inputs,
            cron="0 9 * * *",
        )
    token = current_schedule_id.set(schedule.id)
    try:
        return await get_workflow(kind).start(inputs, subject=None, account_id=schedule.account_id)
    finally:
        current_schedule_id.reset(token)


async def test_a_workflow_file_from_a_room_schedule_opens_with_its_card_in_the_room(
    runtime, scout, turns, linked_slack, box, monkeypatch
):
    answering_scripts(box)
    monkeypatch.setattr("druks.notifications.constants.STATUS_DELAY_SECONDS", 0.1)
    monkeypatch.setattr(SlackClient, "chat_update", AsyncMock(return_value=Answer(ok=True)))

    run_id = await start_room_workflow(runtime, scout, "review-a-reply", reply="Thanks")
    parked, _ = await wait_for_the_ask(runtime.engine, run_id)
    async with asyncio.timeout(15):
        while len([post for post in linked_slack if post[0] == "C41"]) < 3:
            await asyncio.sleep(0.05)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.state == RunState.FINISHED
    assert parked.conversation_id == run.conversation_id
    card, *replies = [post for post in linked_slack if post[0] == "C41"]
    assert not card[2] and run.get_link() in card[1]
    assert "Review a reply" in card[1]
    thread_ts = f"{linked_slack.index(card) + 1}.0"
    assert [post[2] for post in replies] == [thread_ts] * 3
    assert any("Steps" in post[1] for post in replies)
    assert any("Thanks" in post[1] for post in replies)
    assert replies[-1][1] == "The review is ready."
    assert turns[0][0] == scout.id


@pytest.mark.parametrize("notification_channel", [None, "C-notices"])
async def test_a_room_that_refuses_the_card_leaves_a_web_chat_and_tells_the_owner(
    runtime, reviewer, turns, linked_slack, monkeypatch, notification_channel
):
    post = SlackClient.chat_postMessage
    refused = []

    async def refuse_room(client, *, channel, **kwargs):
        if channel == "C41":
            refused.append(kwargs["text"])
            raise SlackApiError("not_in_channel", {"ok": False, "error": "not_in_channel"})
        return await post(client, channel=channel, **kwargs)

    monkeypatch.setattr(SlackClient, "chat_postMessage", refuse_room)
    async with session_scope(runtime.engine) as session:
        account = await session.get(Account, reviewer.owner_id)
        account.notification_channel_id = notification_channel

    run_id = await start_room_workflow(runtime, reviewer, "review-a-push", repo="docs")
    run = await wait_for_the_end(runtime.engine, run_id)

    assert run.state == RunState.FINISHED
    [card] = refused
    assert run.get_link() in card
    async with get_session(runtime.engine) as session:
        conversation = await session.get(Conversation, run.conversation_id)
        assert conversation.source == ConversationSource.WEB and not conversation.thread_id
        assert conversation.agent_id == reviewer.id
        [notice] = await session.scalars(
            select(Notification).where(
                Notification.run_id == run.id, Notification.account_id == reviewer.owner_id
            )
        )
        assert notice.reason == RUN_FINISHED_REASON
        async with asyncio.timeout(15):
            while not notice.delivered_at:
                await asyncio.sleep(0.05)
                await session.refresh(notice)
    assert turns[0][0] == reviewer.id
    [destination] = [
        (channel, thread) for channel, text, thread in linked_slack if conversation.id in text
    ]
    assert destination == (notification_channel or "U1", None)
    assert not any(
        run.get_link() in text or text == "The review is ready." for _, text, _ in linked_slack
    )


@pytest.mark.parametrize(("room", "channel"), [("C1", "C1"), (None, "D1")])
async def test_an_event_reports_in_a_slack_thread_and_its_agent_takes_the_reply(
    runtime, scout, turns, linked_slack, room, channel, monkeypatch
):
    async with session_scope(runtime.engine) as session:
        (await Account.get_default(session)).notification_channel_id = room
    run = await review_push(runtime, "docs")
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    # A notification of a run of another test can arrive in the same room.
    first = next(post for post in linked_slack if run.get_link() in post[1])
    # The fake of Slack numbers the posts of the bot from 1.0.
    thread_ts = f"{linked_slack.index(first) + 1}.0"
    assert first[0] == (room or "U1") and not first[2]
    assert "Review a push" in first[1]
    assert (channel, "The review is ready.", thread_ts) in linked_slack
    [(agent_id, report)] = turns
    assert agent_id == scout.id and '"report":"docs passed."' in report

    async with session_scope(runtime.engine) as session:
        reply = {
            "channel": channel,
            "channel_type": "channel" if room else "im",
            "thread_ts": thread_ts,
            # A time that the fake of Slack gives no post of the bot.
            "ts": "999.0",
            "text": "Why?",
            "user": "U1",
        }
        card = await Slack.get()
        if room:
            assert not await SlackChannel.route_message(session, card, reply | {"user": "U2"})
        person = await session.get(Account, run.account_id)
        assert run.conversation_id not in {
            chat.id for chat in await Conversation.list_for_account(session, person)
        }
        conversation = await SlackChannel.route_message(session, card, reply)
        assert conversation.id == run.conversation_id
        assert conversation in await Conversation.list_for_account(session, person)
        assert turns[1:] == [(scout.id, "Why?")]
        _, prompt, _ = await chat.get_agent(session, conversation)
        assert ("This is a thread in a room." in prompt) == bool(room)
        assert "ask them to tag you in the answer" not in prompt
        read = AsyncMock(return_value=[{"ts": thread_ts, "text": first[1], "user": "U9"}])
        monkeypatch.setattr(SlackClient, "list_replies", read)
        monkeypatch.setattr(SlackClient, "get_user_name", AsyncMock(return_value="Druks"))
        [root] = await SlackChannel.read_thread(session, conversation)
        assert root["is_from_you"]
        assert read.await_args.kwargs["channel"] == channel


async def test_without_a_slack_sign_in_the_agent_reports_on_the_web_and_updates_tell_the_person(
    runtime, scout, turns, slack_posts
):
    async with session_scope(runtime.engine) as session:
        (await Account.get_default(session)).notification_channel_id = "C1"
    run = await review_push(runtime, "docs")
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    async with session_scope(runtime.engine) as session:
        conversation = await session.get(Conversation, run.conversation_id)
        assert conversation.source == ConversationSource.WEB
        assert conversation.title == "Review a push"
        await session.refresh(conversation, ["messages"])
        first, report, answer = conversation.messages
        assert first.role == MessageRole.ASSISTANT and run.get_link() in first.body
        # The run has no key, so the message names its input.
        assert "- **Repo**: docs" in first.body
        [status] = await session.scalars(
            select(Notification).where(
                Notification.run_id == run.id, Notification.reason == "run.status"
            )
        )
        assert (await status.draw(run)).to_markdown() == (
            "Steps\n\n- Check: skipped\n- Summarize: finished\n- Warn: skipped\n\n> Finished."
        )
        # Slack has no thread: the first message has no Slack id.
        assert not first.source_id
        assert report.is_internal and '"report":"docs passed."' in report.body
        assert answer.body == "The review is ready."
        [notice] = await session.scalars(
            select(Notification).where(
                Notification.deep_link == f"https://druks.example/chat/{conversation.id}"
            )
        )
        assert (notice.reason, notice.account_id) == ("run.finished", scout.owner_id)
        finished = FinishedUpdate(
            id=notice.id,
            conversation=conversation.id,
            title="Review a push",
            at=notice.created_at,
        )
        assert finished in await reads.list_finished_updates(session, conversation.account)
        await chat_routes.mark_read(conversation.id, session, conversation.account)
        updates = await reads.list_finished_updates(session, conversation.account)
        assert finished not in updates
        conversation.account.notification_channel_id = None
        await chat_routes.create_message(conversation.id, session, "Why?", conversation.account)
        assert turns == [(scout.id, report.body), (scout.id, "Why?")]

    failed = await review_push(runtime, "broken")
    assert failed.state == RunState.FAILED
    assert failed.conversation_id and failed.conversation_id != conversation.id
    assert "The check failed." in turns[-1][1]
    async with get_session(runtime.engine) as session:
        _status, failure = await session.scalars(
            select(Notification)
            .where(Notification.run_id == failed.id)
            .order_by(Notification.reason.desc())
        )
        assert (failure.reason, failure.account_id) == ("run.failed", scout.owner_id)


async def test_a_new_agent_schedule_skips_the_chat_of_a_cron_run(
    runtime, scout, turns, monkeypatch
):
    async with session_scope(runtime.engine) as session:
        person = await Account.get_default(session)
        personal_chat = await Conversation.create(session, account_id=person.id, agent_id=scout.id)
    run = await wait_for_the_end(runtime.engine, await trigger_schedule("review-a-push"))
    assert run.conversation_id and run.conversation_id != personal_chat.id

    monkeypatch.setattr("druks.schedules.service.apply_schedule", AsyncMock())
    async with session_scope(runtime.engine) as session:
        made = await agent_routes.create_agent_schedule(
            scout.id,
            session,
            task="Check releases",
            for_each=[],
            cron="0 9 * * *",
            room=None,
            account=await Account.get_default(session),
        )
        schedule = await session.get(Schedule, made["id"])
        assert schedule.conversation_id == personal_chat.id


async def test_only_a_committed_start_with_its_own_outputs_opens_a_chat(
    runtime, scout, turns, linked_slack
):
    before = await list_run_ids(runtime, "review-a-push")
    with pytest.raises(RuntimeError, match="down"):
        await deliver(
            "site.pushed",
            fail="error",
            repo="docs",
            branch="review",
            to_default_branch=False,
            paths=[],
        )
    assert not linked_slack and not turns
    follow_up = "hear_pushes.report_check"
    previous_reports = await list_run_ids(runtime, follow_up)
    caller = get_workflow("hear_pushes.check_push")
    parent = await wait_for_the_end(runtime.engine, await caller.start(subject=None, repo="docs"))
    [called] = await list_new_runs(runtime, "review-a-push", before)
    assert parent.state == called.state == RunState.FINISHED
    assert not parent.conversation_id and not called.conversation_id
    [report] = await list_new_runs(runtime, follow_up, previous_reports)
    assert report.conversation_id
    # A notification of a run of another test can arrive in the same room.
    [first] = [post for post in linked_slack if report.get_link() in post[1]]
    assert not first[2]
    [(agent_id, message)] = turns
    assert agent_id == scout.id and "Check complete." in message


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


async def deliver_pull_request(monkeypatch, payload):
    """Deliver ``payload`` to the GitHub webhook, and give the facts of the event that it
    published."""
    monkeypatch.setattr(GitHubEvents, "request_is_authentic", AsyncMock(return_value=True))
    api = FastAPI()
    api.include_router(webhooks_router)
    published = AsyncMock()
    event = signal(f"github.pr_{payload['action']}")
    with event.connected_to(published):
        async with asgi_client(api) as client:
            response = await client.post(
                "/_external/github/events/",
                headers={"x-github-event": "pull_request", "x-github-delivery": str(uuid4())},
                json=payload,
            )
        await wait_for_signals()
    assert response.status_code == 200
    published.assert_awaited_once()
    return published.await_args.kwargs


async def test_a_review_request_starts_the_workflow_as_the_reviewer(runtime, box, monkeypatch):
    answering_scripts(box)
    reviewer = await link_github_user(runtime, "lee@example.com", "42")
    await link_github_user(runtime, "sam@example.com", "17")
    before = await list_run_ids(runtime, REVIEW)
    payload = _pull_request(action="review_requested")
    payload["sender"] = {"id": 17}
    payload["requested_reviewer"] = {"login": "lee", "id": 42}
    payload["pull_request"]["requested_reviewers"] = [
        {"login": "jo", "id": 23},
        payload["requested_reviewer"],
    ]

    facts = await deliver_pull_request(monkeypatch, payload)

    assert (facts["requested_reviewer"], facts["requested_reviewer_id"]) == ("lee", 42)
    [run] = await list_new_runs(runtime, REVIEW, before)
    assert (run.account_id, run.state, run.started_by) == (reviewer.id, RunState.FINISHED, None)


async def test_a_ready_pull_request_starts_one_run_per_reviewer_and_one_as_the_sender(
    runtime, box, monkeypatch
):
    answering_scripts(box)
    sender = await link_github_user(runtime, "sam@example.com", "17")
    lee = await link_github_user(runtime, "lee@example.com", "42")
    jo = await link_github_user(runtime, "jo@example.com", "23")
    reviews = await list_run_ids(runtime, REVIEW)
    notes = await list_run_ids(runtime, NOTE)
    payload = _pull_request(action="ready_for_review")
    payload["sender"] = {"id": 17}
    payload["pull_request"]["requested_reviewers"] = [
        {"login": "lee", "id": 42},
        {"login": "jo", "id": 23},
    ]

    facts = await deliver_pull_request(monkeypatch, payload)

    assert facts["requested_reviewers"] == ["lee", "jo"]
    assert facts["requested_reviewer_ids"] == [42, 23]
    runs = await list_new_runs(runtime, REVIEW, reviews)
    assert [run.account_id for run in runs] == [lee.id, jo.id]
    [note] = await list_new_runs(runtime, NOTE, notes)
    assert note.account_id == sender.id


async def test_two_reviewers_wait_on_the_same_row_in_separate_runs(runtime, box):
    answering_scripts(box)
    lee = await link_github_user(runtime, "lee@example.com", "42")
    jo = await link_github_user(runtime, "jo@example.com", "23")
    site = await add_site(runtime, "acme/reviews", note="ready")

    await deliver(
        "github.pr_ready_for_review",
        repo="acme/reviews",
        pr_number=12,
        requested_reviewer_ids=[42, 23],
    )

    runs = await list_ended_runs(runtime, PUBLISH, site)
    assert [run.account_id for run in reversed(runs)] == [lee.id, jo.id]
    first, second = list_stdins(box, "publish")
    assert second["workflow"]["since"] == first["workflow"]["started_at"]


async def test_a_request_for_a_team_starts_no_review(runtime, monkeypatch):
    before = await list_run_ids(runtime, REVIEW)
    payload = _pull_request(action="review_requested")
    payload["sender"] = {"id": 17}
    payload["requested_team"] = {"slug": "reviewers", "id": 42}

    facts = await deliver_pull_request(monkeypatch, payload)

    assert (facts["requested_reviewer"], facts["requested_reviewer_id"]) == (None, None)
    assert await list_run_ids(runtime, REVIEW) == before


async def test_an_unknown_reviewer_and_sender_do_not_stop_a_team_member(runtime, box, caplog):
    answering_scripts(box)
    caplog.set_level(logging.INFO, logger=starts.__name__)
    reviewer = await link_github_user(runtime, "lee@example.com", "42")
    before = await list_run_ids(runtime, REVIEW)
    async with session_scope(runtime.engine) as session:
        team = await Team.create(
            session, name="Reviewers", member_ids=[reviewer.id], apps=["hear_pushes"]
        )
    try:
        delivered = await deliver(
            "github.pr_ready_for_review",
            person="unknown",
            repo="acme/team",
            pr_number=12,
            requested_reviewer_ids=[99, 42],
        )

        assert delivered.status_code == 200
        [run] = await list_new_runs(runtime, REVIEW, before)
        assert run.account_id == reviewer.id
        assert "No account has a sign-in to GitHub with the id 99." in caplog.text
    finally:
        async with session_scope(runtime.engine) as session:
            await (await Team.get(session, id=team.id)).delete()


async def test_a_push_starts_the_workflow_on_the_row_of_its_key_and_one_with_no_row_as_the_person(
    runtime, box
):
    answering_scripts(box)
    ana = await link_github_user(runtime, "ana@example.com", "ana-gh")
    site = await add_site(runtime, "acme/push", branch="dev", note="ready")
    notes = await list_run_ids(runtime, NOTE)

    delivered = await deliver("site.pushed", person="ana-gh", **push("acme/push"))

    assert delivered.status_code == 200
    [published] = await list_ended_runs(runtime, PUBLISH, site)
    [noted] = await list_new_runs(runtime, NOTE, notes)
    assert [run.state for run in (published, noted)] == [RunState.FINISHED] * 2
    assert (published.account_id, noted.account_id) == (ana.id, ana.id)
    assert (published.started_by, noted.started_by) == ("webhook", "webhook")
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


async def test_a_push_that_names_no_person_marks_its_run_and_one_that_names_a_person_does_not(
    runtime, box
):
    answering_scripts(box)
    await link_github_user(runtime, "eve@example.com", "eve-gh")
    notes = await list_run_ids(runtime, NOTE)

    await deliver("site.pushed", **push("acme/marks"))
    [unnamed] = await list_new_runs(runtime, NOTE, notes)
    await deliver("site.pushed", person="eve-gh", **push("acme/marks"))
    [named] = await list_new_runs(runtime, NOTE, notes | {unnamed.id})

    assert [await is_unattended(run.id) for run in (unnamed, named)] == [True, False]


async def test_a_false_when_skips_only_the_workflow_that_names_it(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/conditions", note="ready")
    notes = await list_run_ids(runtime, NOTE)

    await deliver("site.pushed", **push("acme/conditions") | {"to_default_branch": False})
    [noted] = await list_new_runs(runtime, NOTE, notes)
    await deliver("site.pushed", **push("acme/conditions") | {"branch": "dev"})

    [published] = await list_ended_runs(runtime, PUBLISH, site)
    assert (noted.state, published.state) == (RunState.FINISHED, RunState.FINISHED)
    assert await list_new_runs(runtime, NOTE, notes | {noted.id}) == []


async def test_subject_starts_a_run_on_the_row_named_by_two_event_values(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/tags", note="ready")

    await deliver("site.tagged", owner="acme", project="tags", files=["index.html"])

    [published] = await list_ended_runs(runtime, PUBLISH, site)
    assert published.state == RunState.FINISHED
    [read] = list_stdins(box, "publish")
    assert read["workflow"]["paths"] == ["index.html"]


async def test_an_event_finds_a_link_and_the_step_reads_the_file_id_for_the_exact_tag(runtime):
    kind = "hear_pushes.read_link"
    before = await list_run_ids(runtime, kind)
    text = "https://filesXtest/d/wrong?tag=a+b https://files.test/d/abc?tag=a+b"

    await deliver("link.shared", host="files.test", text=text, tag="a+b")

    [run] = await list_new_runs(runtime, kind, before)
    assert await (await get_dbos_client().retrieve_workflow_async(run.id)).get_result() == {
        "file_id": "abc"
    }


async def test_a_missing_value_leaves_out_the_input_even_when_the_event_has_its_name(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/missing", note="ready")

    await deliver("site.tagged", owner="acme", project="missing", paths=["other.html"])

    [published] = await list_ended_runs(runtime, PUBLISH, site)
    assert published.state == RunState.FINISHED
    [read] = list_stdins(box, "publish")
    assert not read["workflow"].get("paths")


async def test_a_failed_input_template_gives_one_feed_line_on_the_row(runtime, box):
    site = await add_site(runtime, "acme/bad", note="ready")

    delivered = await deliver("site.tagged", owner="acme", project="bad", files=3)

    assert delivered.status_code == 200
    assert await list_ended_runs(runtime, PUBLISH, site) == []
    [line] = await list_feed_lines(runtime, "workflow.not_started", site)
    assert line.startswith(f"publish_site on row {site.id}: ") and "not iterable" in line


async def test_only_the_workflow_that_includes_bots_takes_their_events(runtime, box):
    answering_scripts(box)
    site = await add_site(runtime, "acme/drops", note="ready")
    notes = await list_run_ids(runtime, NOTE)
    facts = {"repo": "acme/drops", "is_fork": False, "author_can_write": True}

    for dropped in ({"is_fork": True}, {"author_can_write": False}):
        await deliver("site.forked", author_is_bot=False, **facts | dropped)
    assert await list_ended_runs(runtime, PUBLISH, site) == []

    await deliver("site.forked", author_is_bot=True, **facts)
    [published] = await list_ended_runs(runtime, PUBLISH, site)
    assert published.state == RunState.FINISHED
    assert await list_new_runs(runtime, NOTE, notes) == []

    await deliver("site.forked", author_is_bot=None, **facts)
    [noted] = await list_new_runs(runtime, NOTE, notes)
    assert noted.state == RunState.FINISHED
    assert len(await list_ended_runs(runtime, PUBLISH, site)) == 2


async def test_an_empty_need_a_value_that_does_not_fit_and_a_refused_account_are_lines(
    runtime, box, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=starts.__name__)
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
    not_fitting = await deliver("site.pushed", **push("acme/skips") | {"paths": "index.html"})

    async def exists_for_app(cls, session, app):
        return True

    monkeypatch.setattr(Team, "exists_for_app", classmethod(exists_for_app))
    refused = await deliver("site.pushed", person="cy-gh", **push("acme/skips"))

    assert [each.status_code for each in (needing, not_fitting, refused)] == [200] * 3
    assert noted.state == RunState.FINISHED
    assert await list_ended_runs(runtime, PUBLISH, site) == []
    lines = await list_feed_lines(runtime, "workflow.not_started", site)
    assert lines[0] == f"publish_site on row {site.id}: empty needs note"
    assert lines[1].startswith(f"publish_site on row {site.id}: paths")
    assert lines[2].startswith(
        f"publish_site on row {site.id}: A person with no account cannot use the app hear_pushes"
    )
    assert len(lines) == 3
    logged = [record.getMessage() for record in caplog.records if record.name == starts.__name__]
    assert [line.split(":")[0] for line in logged] == [
        "The event site.pushed did not start note_push"
    ] * 2


TRIAGE = "save_issues.triage_issue"
SUM_UP = "save_issues.sum_up_issue"
READ_COMMENTS = "log_issues.read_comments"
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


async def get_issue(runtime, url):
    table = get_issue_model().__table__
    async with get_session(runtime.engine) as session:
        return await session.scalar(select(get_issue_model()).where(table.c.url == url))


async def test_a_known_key_writes_the_values_that_differ_and_starts_the_change_workflows(
    runtime, box
):
    answering_scripts(box)
    di = await link_github_user(runtime, "di@example.com", "di-gh")
    url = "https://issues/known"
    facts = {"url": url, "brief": "b", "due": FAR.isoformat(), "seen": [FAR.isoformat()]}
    await deliver("issue.saved", **facts, title="A")
    issue = await get_issue(runtime, url)

    await deliver("issue.saved", person="di-gh", **facts, title="B")
    [summed] = await list_ended_runs(runtime, SUM_UP, issue)
    # The same times: with no offset, which is UTC, and in another time zone.
    in_kolkata = FAR.astimezone(ZoneInfo("Asia/Kolkata")).isoformat()
    same_times = {"due": "2100-01-01T00:00:00", "seen": [in_kolkata]}
    await deliver("issue.saved", **facts | same_times, title="B")

    assert (summed.state, summed.account_id) == (RunState.FINISHED, di.id)
    assert [run.id for run in await list_ended_runs(runtime, SUM_UP, issue)] == [summed.id]
    saved = await get_saved(runtime, get_issue_model(), url)
    assert (saved["title"], saved["due"], saved["seen"]) == ("B", FAR, [FAR])
    assert len(await list_ended_runs(runtime, TRIAGE, issue)) == 1


async def test_only_the_record_that_includes_bots_saves_their_events_when_they_match(runtime, box):
    answering_scripts(box)
    entry = sys.modules[get_workflow(READ_COMMENTS).__module__].Entry
    filed = {
        "kind": "bug",
        "brief": "b",
        "board": None,
        "is_fork": False,
        "author_is_bot": False,
        "author_can_write": True,
    }
    dropped = [{"kind": "question"}, {"is_fork": True}, {"author_can_write": False}]

    for number, facts in enumerate(dropped):
        url = f"https://issues/dropped-{number}"
        await deliver("issue.filed", url=url, **filed | facts)
        assert not await get_saved(runtime, entry, url)
        assert not await get_issue(runtime, url)

    url = "https://issues/bot"
    bot = {**filed, "url": url, "author_is_bot": True}
    await deliver("issue.filed", **bot | {"kind": "question"})
    assert not await get_saved(runtime, entry, url)
    await deliver("issue.filed", **bot)
    assert await get_saved(runtime, entry, url)
    assert not await get_issue(runtime, url)

    await deliver("issue.filed", url="https://issues/filed", **filed)
    assert await get_issue(runtime, "https://issues/filed")


async def test_an_event_maps_a_field_even_when_the_list_skips_the_event(runtime, box):
    answering_scripts(box)
    url = "https://issues/hidden"
    module = sys.modules[get_workflow(READ_COMMENTS).__module__]

    await deliver("issue.commented", url=url, comment_id=1, author="Ana", visible=False)

    entry = await get_saved(runtime, module.Entry, url)
    assert entry["last_author"] == "Ana"
    assert await list_rows(runtime.engine, module.Comment, "number", _entry_id=entry["id"]) == []


async def test_remove_changes_nothing_when_where_matches_no_row(runtime, box):
    answering_scripts(box)
    drop = get_workflow("log_issues.drop_comments")
    comment = get_workflow("log_issues.review_comment").subject
    entry = await add_row(runtime.engine, drop.subject, url="https://issues/keep")
    await add_row(runtime.engine, comment, number=1, _entry_id=entry.id)

    run_id = await drop.start({"numbers": [2]}, subject=entry)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_rows(runtime.engine, comment, "number", _entry_id=entry.id) == [(1,)]
    assert await list_feed_lines(runtime, "fields.written", entry) == []
    assert await list_feed_lines(runtime, "step.skipped", entry) == []
    assert await list_ended_runs(runtime, READ_COMMENTS, entry) == []


async def test_a_step_that_removes_a_row_starts_the_workflow_that_names_the_list(runtime, box):
    answering_scripts(box)
    drop = get_workflow("log_issues.drop_comments")
    comment = get_workflow("log_issues.review_comment").subject
    entry = await add_row(runtime.engine, drop.subject, url="https://issues/drop")
    await add_row(runtime.engine, comment, number=1, _entry_id=entry.id)

    run_id = await drop.start({"numbers": [1]}, subject=entry)
    await wait_for_the_end(runtime.engine, run_id)

    [started] = await list_ended_runs(runtime, READ_COMMENTS, entry)
    assert started.state == RunState.FINISHED
    [read] = list_stdins(box, "read")
    assert read["record"]["comments"] == []


async def test_an_event_adds_a_row_to_the_list_of_the_owner_it_just_added(runtime, box):
    answering_scripts(box)
    url = "https://issues/new"
    before = await list_run_ids(runtime, READ_COMMENTS)

    await deliver("issue.commented", url=url, comment_id=1, text="New", author="Ana", visible=True)

    [started] = await list_new_runs(runtime, READ_COMMENTS, before)
    assert started.state == RunState.FINISHED
    [read] = list_stdins(box, "read")
    assert read["record"]["url"] == url
    assert read["record"]["comments"] == [{"number": 1, "body": "New", "author": "Ana"}]


async def test_lookup_updates_only_the_values_the_delivery_gives_in_the_named_list(runtime, box):
    answering_scripts(box)
    module = sys.modules[get_workflow(READ_COMMENTS).__module__]
    other = await add_row(runtime.engine, module.Entry, url="https://issues/other")
    await add_row(runtime.engine, module.Comment, number=2, body="Other", _entry_id=other.id)
    url = "https://issues/edited"
    entry = await add_row(runtime.engine, module.Entry, url=url)
    await deliver("issue.commented", url=url, comment_id=2, text="Old", author="Ana", visible=True)
    await list_ended_runs(runtime, READ_COMMENTS, entry)
    edit = {"issue_url": url, "comment_id": 2, "text": "Edited"}

    await deliver("comment.edited", **edit)
    [first, second] = await list_ended_runs(runtime, READ_COMMENTS, entry)
    await deliver("comment.edited", **edit)

    assert {run.id for run in await list_ended_runs(runtime, READ_COMMENTS, entry)} == {
        first.id,
        second.id,
    }
    columns = ("number", "body", "author")
    assert await list_rows(runtime.engine, module.Comment, *columns, _entry_id=entry.id) == [
        (2, "Edited", "Ana")
    ]


async def test_an_event_starts_a_run_on_a_new_listed_row_and_checks_its_needs(runtime, box):
    answering_scripts(box)
    url = "https://issues/review"
    before = await list_run_ids(runtime, "log_issues.review_comment")

    await deliver("issue.commented", url=url, comment_id=4, author="Ana", visible=True)
    await deliver("issue.commented", url=url, comment_id=5, text="New", author="Bo", visible=True)

    [review] = await list_new_runs(runtime, "log_issues.review_comment", before)
    assert review.subject_key == "5"
    comment = get_workflow("log_issues.review_comment").subject
    async with get_session(runtime.engine) as session:
        row = await session.scalar(select(comment).where(comment.__table__.c.number == 4))
    assert await list_feed_lines(runtime, "workflow.not_started", row) == [
        f"review_comment on row {row.id}: empty needs body"
    ]


async def test_an_event_starts_a_run_on_a_linked_row_only_for_the_named_field_of_a_listed_row(
    runtime, box
):
    answering_scripts(box)
    module = sys.modules[get_workflow(READ_COMMENTS).__module__]
    url = "https://issues/index"
    entry = await add_row(runtime.engine, module.Entry, url=url)
    comment = await add_row(
        runtime.engine, module.Comment, number=6, body="Old", _entry_id=entry.id
    )
    index_entry = await add_row(runtime.engine, module.IndexEntry, comment=comment.id)

    await deliver("comment.edited", issue_url=url, comment_id=6, author="Ana", text="Old")
    assert len(await list_ended_runs(runtime, "log_issues.review_comment", comment)) == 1
    assert await list_ended_runs(runtime, "log_issues.index_entry", index_entry) == []
    await deliver("comment.edited", issue_url=url, comment_id=6, text="New")

    assert len(await list_ended_runs(runtime, "log_issues.index_entry", index_entry)) == 1


async def test_an_event_without_a_matching_owner_saves_no_row_and_logs_why(runtime, caplog):
    caplog.set_level(logging.INFO, logger=starts.__name__)
    module = sys.modules[get_workflow(READ_COMMENTS).__module__]

    response = await deliver("comment.edited", issue_url="missing", comment_id=3, text="Edit")

    assert response.status_code == 200
    assert await list_rows(runtime.engine, module.Comment, "body", number=3) == []
    [line] = [message for message in caplog.messages if "saved no Comment" in message]
    assert "comment.edited" in line and "missing" in line and "no row of 'Entry'" in line


async def test_a_key_or_a_value_that_does_not_fit_saves_nothing_and_gives_a_log_line(
    runtime, box, caplog
):
    caplog.set_level(logging.INFO, logger=starts.__name__)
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
    entry_model = sys.modules["druks_manifest_log_issues.manifest"].Entry
    assert await get_saved(runtime, entry_model, long_url)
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


async def test_a_subscriber_that_raises_rolls_the_save_and_its_runs_back(runtime, box):
    answering_scripts(box)
    url = "https://issues/rollback"

    with pytest.raises(RuntimeError):
        await deliver("issue.saved", fail="error", url=url, title="T", brief="b")
    await deliver("issue.saved", fail="refused", url=url, title="T", brief="b")
    rolled_back = await get_issue(runtime, url)
    await deliver("issue.saved", url=url, title="T", brief="b")

    assert not rolled_back
    issue = await get_issue(runtime, url)
    [triaged] = await list_ended_runs(runtime, TRIAGE, issue)
    assert triaged.state == RunState.FINISHED


async def test_a_tick_starts_a_row_only_when_its_repository_has_a_new_commit(
    runtime, box, monkeypatch
):
    box.script = AsyncMock(return_value=printing({}))
    workflow = get_workflow("review_sites.review_site")
    site = await add_row(runtime.engine, workflow.subject, repo="acme/site")
    get_head = AsyncMock(return_value="a1b2c3")
    monkeypatch.setattr("druks.services.github.client.get_public_head_commit", get_head)

    async def tick_and_finish():
        result = await tick(workflow.kind)
        for entry in result["started"]:
            await wait_for_the_end(runtime.engine, entry["run"])
        return result

    first = await tick_and_finish()
    second = await tick_and_finish()
    get_head.return_value = "d4e5f6"
    third = await tick_and_finish()

    assert [entry["id"] for entry in first["started"]] == [site.id]
    assert not await is_unattended(first["started"][0]["run"])
    assert (second["started"], second["up_to_date"]) == (
        [],
        [{"id": site.id, "key": "acme/site", "version": "a1b2c3"}],
    )
    assert ([entry["id"] for entry in third["started"]], third["up_to_date"]) == ([site.id], [])
    # The first tick finds no saved version, so it reads no head: the pins of two runs,
    # two ticks.
    assert [call.args for call in get_head.await_args_list] == [("acme/site",)] * 4


async def get_sign_in_refs(engine, run_id):
    """The vault row, the host and the scopes of each sign-in that a box of the run held."""
    async with get_session(engine) as session:
        refs = await session.execute(
            select(SecretRef.secret_id, SecretRef.host, SecretRef.resources)
            .join(SandboxIdentity)
            .where(SandboxIdentity.run_id == run_id, SecretRef.name == "mailhost")
        )
        return refs.all()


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


async def test_a_sign_in_without_the_scopes_of_the_step_fails_the_step(runtime, box):
    workflow = get_workflow("read_mail.fetch_mail")
    account, sign_in = await sign_in_to(runtime, "mailhost", "gus-mail@example.com")
    mailbox = await add_row(runtime.engine, workflow.subject, account=sign_in)

    run_id = await workflow.start({}, subject=mailbox, account_id=account.id)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'fetch' of the workflow 'read_mail.fetch_mail' did not run. The sign-in to "
        "mailhost of this row does not grant mailhost.read. Connect it again in Settings, "
        "then start the workflow again.",
    )
    assert box.log == []


async def answer_lead(runtime, box, company, owner=None):
    """Add a DeskLead of ``company`` with the owner ``owner`` by the add action, as the
    default account, with an agent that drafts the reply, and continue the review of the
    draft. The run, and when it asked for the review."""
    box.run_agent = answering({"reply": "# Hello"}, agent="lead_desk.draft_reply")
    box.script = AsyncMock(return_value=printing({}))
    lead = {"company": company} | ({"owner": owner} if owner else {})
    async with asgi_client(admin_api()) as client:
        added = await client.post("/api/apps/lead_desk/actions/records/desk_lead/add", json=lead)
    [started] = added.json()["started"]
    review, _ = await wait_for_the_ask(runtime.engine, started["run"])
    await answer_the_ask(runtime.engine, started["run"], "continue", {})
    return started["run"], review.input_requested_at


async def list_asked(engine, run_id, count):
    """The account that the run asked each of its questions, in their order, once it
    asked ``count`` questions."""
    deadline = asyncio.get_event_loop().time() + 15
    while asyncio.get_event_loop().time() < deadline:
        async with get_session(engine) as session:
            asked = await session.scalars(
                select(Notification.account_id)
                .where(Notification.run_id == run_id, Notification.reason == "gate.parked")
                .order_by(Notification.id)
            )
            asked = asked.all()
        if len(asked) >= count:
            return asked
        await asyncio.sleep(0.1)
    raise AssertionError(f"The run {run_id} did not ask {count} questions.")


async def test_a_run_waits_for_a_user_who_does_not_allow_the_app_and_goes_on_when_they_do(
    runtime, box
):
    owner, sign_in = await sign_in_to(runtime, "mailhost", "bo-desk@example.com", ["mail.compose"])
    run_id, reviewed_at = await answer_lead(runtime, box, "Bolt", "bo-desk@example.com")

    run, ask = await wait_for_the_ask(runtime.engine, run_id, after=reviewed_at)

    assert ask["context"][0]["text"] == (
        "The step 'send' of the workflow 'lead_desk.answer_lead' acts as you, and none of "
        "your sign-ins to Mailhost allows the app 'lead_desk'. Allow the app on one of them "
        "in Settings. The workflow goes on when you allow the app."
    )
    assert (ask["context"][1]["label"], ask["context"][1]["url"]) == (
        "Open your sign-ins in Settings",
        "/settings/connections?service=mailhost",
    )
    # The person who added the lead got the review, and the owner gets this question.
    assert await list_asked(runtime.engine, run_id, 2) == [run.account_id, owner.id]
    with pytest.raises(AnswerNotAllowedError, match="bo-desk@example.com"):
        await answer_the_ask(runtime.engine, run_id, "continue", {})
    box.script.assert_not_awaited()

    token = current_account_id.set(owner.id)
    try:
        async with session_scope(runtime.engine) as session:
            await set_connection_apps(session, sign_in, ["lead_desk"])
    finally:
        current_account_id.reset(token)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await get_sign_in_refs(runtime.engine, run_id) == [
        (sign_in, "api.mailhost.example", ["mail.compose"])
    ]
    assert await list_asked(runtime.engine, run_id, 2) == [run.account_id, owner.id]


async def test_a_user_who_allows_the_app_on_two_sign_ins_fails_the_step_with_both_named(
    runtime, box
):
    async with session_scope(runtime.engine) as session:
        owner = await Account.get_or_create(session, "di-desk@example.com")
        for login in ("di-home", "di-work"):
            sign_in = await VaultSecret.connect(
                session,
                Audience.service("mailhost"),
                account_id=owner.id,
                refresh_token=f"refresh-{login}",
                scopes=["mail.compose"],
                identity={"email": f"{login}@example.com", "login": login},
            )
            sign_in.apps = ["lead_desk"]

    run_id, _ = await answer_lead(runtime, box, "Dune", "di-desk@example.com")

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'send' of the workflow 'lead_desk.answer_lead' did not run. "
        "di-desk@example.com allows the app 'lead_desk' on more than one sign-in to Mailhost: "
        "di-home and di-work. Allow the app on one of them in Settings, then start the "
        "workflow again.",
    )
    box.script.assert_not_awaited()


WATCH = "mailhost-watch-inbox"
TRIAGE_MAIL = "triage_mail.triage"
# The refresh of the OAuth client, which the fixture ``inboxes`` replaces.
REFRESH = OauthClient._refresh


@pytest.fixture
async def inboxes(runtime, box, monkeypatch):
    """No position of a watcher, and no sign-in that lists an app. A sign-in to mailhost
    gets the token ``token-<its id>``, and each script ends well."""

    async def get_oauth_client(cls):
        return OauthClient(provider=cls.slug)

    async def refresh(self, session, connection, requested):
        return f"token-{connection.id}", None

    monkeypatch.setattr(
        service_registry.get("mailhost"), "get_oauth_client", classmethod(get_oauth_client)
    )
    monkeypatch.setattr(OauthClient, "_refresh", refresh)
    async with get_session(runtime.engine) as session:
        await session.execute(delete(WatcherPosition.__table__))
        await session.execute(update(VaultSecret).values(apps=[]))
        await session.commit()
    answering_scripts(box)


async def let_triage(runtime, username):
    """An account signed in to mailhost that lets ``triage_mail`` run on the sign-in, and
    the id of the sign-in."""
    account, sign_in = await sign_in_to(runtime, "mailhost", username, ["mail.read"])
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["triage_mail"]
    return account, sign_in


async def list_triage_runs(runtime, sign_in) -> list[Run]:
    """The runs of ``triage`` on the sign-in ``sign_in``, each once it ended."""
    async with get_session(runtime.engine) as session:
        runs = await Run.list_for_subject(
            session, "core", Connection.subject_type, sign_in, kind=TRIAGE_MAIL
        )
    return [await wait_for_the_end(runtime.engine, run.id) for run in runs]


async def tick_runs(runtime, kind) -> list[Run]:
    """Fire one tick of the watcher ``kind``, and give each run that it started, once it
    ended. A watcher writes no tick event, and DBOS records each start as a child of the
    tick."""
    tick_id = await trigger_schedule(kind)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    return [
        await wait_for_the_end(runtime.engine, step["child_workflow_id"])
        for step in await DBOS.list_workflow_steps_async(tick_id, load_output=False)
        if step["child_workflow_id"]
    ]


async def get_position(runtime, secret_id, name=WATCH) -> WatcherPosition | None:
    async with get_session(runtime.engine) as session:
        return await session.get(WatcherPosition, (name, secret_id))


async def add_position(runtime, secret_id, position, run_id="seed", name=WATCH):
    async with get_session(runtime.engine) as session:
        session.add(
            WatcherPosition(name=name, secret_id=secret_id, position=position, run_id=run_id)
        )
        await session.commit()


async def test_each_item_starts_the_workflow_on_its_sign_in_in_order_with_the_sign_in_in_its_box(
    runtime, box, inboxes, monkeypatch
):
    ana, ana_sign_in = await let_triage(runtime, "ana-items@example.com")
    ben, ben_sign_in = await let_triage(runtime, "ben-items@example.com")
    items = [
        {"sender": "a@example.com", "name": "first"},
        {"sender": "b@example.com", "name": "second"},
    ]
    answering_calls(monkeypatch, [("42", items)] * 2)

    await tick_runs(runtime, WATCH)

    for sign_in, owner in ((ana_sign_in, ana), (ben_sign_in, ben)):
        runs = await list_triage_runs(runtime, sign_in)
        assert [(run.state, run.account_id) for run in runs] == [(RunState.FINISHED, owner.id)] * 2
        # Only the person who signed in sees a run on the sign-in.
        async with get_session(runtime.engine) as session:
            catalog = await Catalog.current(session)
            seen_by_ana = await session.scalars(
                select(Run.is_visible_to(ana, catalog)).where(Run.id.in_([run.id for run in runs]))
            )
            assert seen_by_ana.all() == [owner is ana] * 2
        refs = await get_sign_in_refs(runtime.engine, runs[0].id)
        assert refs == [(sign_in, "api.mailhost.example", ["mail.read"])]
    read = {ana_sign_in: [], ben_sign_in: []}
    for each in list_stdins(box, "triage"):
        read[each["workflow"]["account"]].append(
            (each["workflow"]["sender"], each["workflow"]["name"])
        )
    # Each sign-in takes its own items, in their order.
    expected = [("a@example.com", "first"), ("b@example.com", "second")]
    assert read == {ana_sign_in: expected, ben_sign_in: expected}


async def test_a_workflow_file_runs_on_the_sign_in_of_each_person_who_lets_it(
    runtime, box, inboxes, monkeypatch
):
    scopes = ["mail.read", "mail.compose"]
    ana, sign_in = await sign_in_to(runtime, "mailhost", "ana-sorts@example.com", scopes)
    ben, _ = await sign_in_to(runtime, "mailhost", "ben-sorts-not@example.com", scopes)
    assert "sort-new-mail" in service_registry.get("mailhost").list_sign_in_apps()
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["sort-new-mail"]
    answering_calls(monkeypatch, [("1", [{"sender": "bot"}, {"sender": "12345"}])])
    before = await list_run_ids(runtime, "sort-new-mail")

    [polled] = await tick_runs(runtime, WATCH)

    assert polled.account_id == ana.id
    [run] = await list_new_runs(runtime, "sort-new-mail", before)
    assert (run.state, run.failure, run.account_id) == (RunState.FINISHED, None, ana.id)
    assert [await is_unattended(each.id) for each in (polled, run)] == [False, False]
    async with get_session(runtime.engine) as session:
        catalog = await Catalog.current(session)
        assert not await session.scalar(
            select(Run.is_visible_to(ben, catalog)).where(Run.id == run.id)
        )
    [read] = list_stdins(box, "sort")
    assert read["workflow"]["author"] == "12345"
    assert await get_sign_in_refs(runtime.engine, run.id) == [
        (sign_in, "api.mailhost.example", ["mail.compose"])
    ]


async def test_an_event_of_a_sign_in_that_does_not_list_the_app_starts_nothing(runtime, inboxes):
    _, sign_in = await sign_in_to(runtime, "mailhost", "dee-unlisted@example.com", ["mail.read"])

    async with session_scope(runtime.engine) as session:
        await publish(session, "mailhost.mail_received", sign_in=sign_in, sender="a@example.com")
    await wait_for_signals()

    assert await list_triage_runs(runtime, sign_in) == []
    # Nor does it save a row of an app that the sign-in does not list.
    assert not await get_host(runtime, "a@example.com")


SEND_MINUTES = "meeting_notes.send_minutes"


async def get_host(runtime, sender) -> str | None:
    """The account of the host of the Meeting of ``sender``, or None with no such row."""
    table = get_workflow(SEND_MINUTES).subject.__table__
    async with get_session(runtime.engine) as session:
        return await session.scalar(select(table.c.host).where(table.c.sender == sender))


async def test_an_ask_of_a_workflow_file_parks_for_the_account_of_the_run_alone_and_goes_on(
    runtime, box
):
    answering_scripts(box)
    run_id = await get_workflow("review-a-reply").start({"reply": "# Thanks"}, subject=None)
    await wait_for_the_ask(runtime.engine, run_id)
    async with session_scope(runtime.engine) as session:
        other = await Account.get_or_create(session, "cy-other@example.com")
    async with get_session(runtime.engine) as session:
        run = await session.get(Run, run_id)
        # A chat with no admin of a number lets each account answer, but not this question.
        chat = Conversation(
            account_id=run.account_id,
            source=ConversationSource.SLACK,
            user_id="U1",
            thread_id=f"C1:{run_id}",
        )
        session.add(chat)
        await session.flush()
        for conversation_id in (None, chat.id):
            run.conversation_id = conversation_id
            with pytest.raises(AnswerNotAllowedError, match=r"Only op@example\.com or an admin"):
                await validate_in_app_answer(
                    session,
                    run,
                    account_id=other.id,
                    control="continue",
                    answers={},
                    edits={},
                    note="",
                )

    await answer_the_ask(runtime.engine, run_id, "continue", {})

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert [each["workflow"]["reply"] for each in list_stdins(box, "send")] == ["# Thanks"]


async def test_an_event_of_a_sign_in_adds_a_row_with_its_person_whose_sign_in_a_step_acts_with(
    runtime, box, inboxes, monkeypatch
):
    ana, sign_in = await sign_in_to(
        runtime, "mailhost", "ana-meeting@example.com", ["mail.read", "mail.compose"]
    )
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["meeting_notes"]
    answering_calls(monkeypatch, [("1", [{"sender": "call-1"}])])
    before = await list_run_ids(runtime, SEND_MINUTES)

    # The watcher polls a sign-in that lists an app whose record saves its event.
    [polled] = await tick_runs(runtime, WATCH)

    assert polled.account_id == ana.id
    assert await get_host(runtime, "call-1") == ana.id
    [run] = await list_new_runs(runtime, SEND_MINUTES, before)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await get_sign_in_refs(runtime.engine, run.id) == [
        (sign_in, "api.mailhost.example", ["mail.compose"])
    ]


async def test_the_event_of_a_second_person_leaves_the_row_with_the_first_person(
    runtime, box, inboxes
):
    people = []
    for name in ("ana", "bo"):
        account, sign_in = await sign_in_to(
            runtime, "mailhost", f"{name}-host@example.com", ["mail.read", "mail.compose"]
        )
        async with session_scope(runtime.engine) as session:
            (await session.get(VaultSecret, sign_in)).apps = ["meeting_notes"]
        people.append((account.id, sign_in))
    [(ana, ana_sign_in), (_, bo_sign_in)] = people
    meetings = get_workflow(SEND_MINUTES).subject
    empty = await add_row(runtime.engine, meetings, sender="no-host")
    before = await list_run_ids(runtime, SEND_MINUTES)

    for sign_in in (ana_sign_in, bo_sign_in):
        for sender in ("first-host", "no-host"):
            async with session_scope(runtime.engine) as session:
                await publish(session, "mailhost.mail_received", sign_in=sign_in, sender=sender)
            await wait_for_signals()

    # Ana's event adds one row and fills the empty host of the other, and Bo's changes neither.
    assert await get_host(runtime, "first-host") == ana
    assert await list_rows(runtime.engine, meetings, "host", id=empty.id) == [(ana,)]
    assert len(await list_new_runs(runtime, SEND_MINUTES, before)) == 1


@pytest.mark.parametrize("refusal", ["revoked", "off_the_team"])
async def test_an_event_of_a_revoked_sign_in_or_of_a_person_off_the_team_saves_no_row(
    runtime, inboxes, monkeypatch, refusal
):
    _, sign_in = await sign_in_to(runtime, "mailhost", f"eve-{refusal}@example.com", ["mail.read"])
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["meeting_notes"]
    if refusal == "revoked":
        await revoke(runtime.engine, sign_in)
    else:
        monkeypatch.setattr(Account, "can_use_app", AsyncMock(return_value=False))

    async with session_scope(runtime.engine) as session:
        await publish(session, "mailhost.mail_received", sign_in=sign_in, sender=f"eve-{refusal}")
    await wait_for_signals()

    assert not await get_host(runtime, f"eve-{refusal}")


async def test_a_revoked_sign_in_ends_its_run_gets_no_tick_and_goes_on_from_its_position(
    runtime, inboxes
):
    ana, sign_in = await let_triage(runtime, "hal-revoked@example.com")
    await add_position(runtime, sign_in, "kept")
    async with session_scope(runtime.engine) as session:
        row = await session.get(VaultSecret, sign_in)
        await row.revoke()
        subject = Connection(service_registry.get("mailhost"), row)
    started = await get_workflow(WATCH).start(subject=subject, account_id=ana.id)

    run = await wait_for_the_end(runtime.engine, started)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await tick_runs(runtime, WATCH) == []

    async with session_scope(runtime.engine) as session:
        row = await session.get(VaultSecret, sign_in)
        await row.reconnect(refresh_token="again", scopes=["mail.read"], identity=row.identity)
    [again] = await tick_runs(runtime, WATCH)

    assert again.state == RunState.FINISHED
    assert (await get_position(runtime, sign_in)).position == "kept"


@pytest.fixture
def lost_grant(inboxes, monkeypatch):
    """mailhost gives a sign-in one access token. Then the person removes the access of
    Druks there: mailhost answers each call with 401, and refuses the refresh."""
    answers = [
        httpx.Response(200, json={"access_token": "refused", "expires_in": 3600}),
        httpx.Response(400, json={"error": "invalid_grant"}),
    ]

    async def post_token(http, endpoint, data, **options):
        return answers.pop(0)

    async def get_oauth_client(cls):
        return OauthClient(provider=cls.slug, post_token=post_token)

    async def get_client(cls, connection) -> MailClient:
        return MailClient(await connection.get_auth())

    async def call(self, *args, **values):
        transport = httpx.MockTransport(lambda request: httpx.Response(401))
        async with httpx.AsyncClient(auth=self.credential, transport=transport) as http:
            await http.get("https://api.mailhost.example/mail")

    mailhost = service_registry.get("mailhost")
    monkeypatch.setattr(mailhost, "get_oauth_client", classmethod(get_oauth_client))
    monkeypatch.setattr(mailhost, "get_client", classmethod(get_client))
    monkeypatch.setattr(OauthClient, "_refresh", REFRESH)
    monkeypatch.setattr(MailClient, "list_new_mail", call)
    monkeypatch.setattr(MailClient, "get_mail", wraps(MailClient.get_mail)(call))


async def test_a_watcher_stops_with_no_failure_when_the_provider_ended_the_sign_in(
    runtime, lost_grant
):
    ivy, sign_in = await let_triage(runtime, "ivy-lost@example.com")

    [run] = await tick_runs(runtime, WATCH)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    async with get_session(runtime.engine) as session:
        assert (await session.get(VaultSecret, sign_in)).revoked_reason == "invalid_grant"
        reasons = await session.scalars(
            select(Notification.reason).where(Notification.account_id == ivy.id)
        )
        assert reasons.all() == ["service.signed_out"]
    assert await tick_runs(runtime, WATCH) == []


async def test_a_call_of_a_step_says_that_the_provider_ended_the_sign_in(runtime, box, lost_grant):
    _, _, run = await read_letter(runtime, "jo-lost@example.com")

    assert run.failure.endswith(
        "called mailhost.get_mail. OAuth refresh for 'mailhost' failed: the provider revoked "
        "the grant; sign in again to restore the connection. Connect it again."
    )


LIST = "mailhost-list-new-mail"


def answering_calls(monkeypatch, answer) -> list[tuple]:
    """Make ``list_new_mail`` of ``MailClient`` answer as a mock with the side effect
    ``answer``: each item of a list in turn, a value or an error, or what a function
    gives for the credential of the client and the position. The watcher that calls it
    and the poll that the inbox watcher imports both reach it. Return the calls as they
    come, each with the credential, the position and the folder."""
    calls = []
    mock = AsyncMock(side_effect=answer)

    async def list_new_mail(self, position, folder, limit=50):
        calls.append((self.credential, position, folder))
        return await mock(self.credential, position)

    monkeypatch.setattr(MailClient, "list_new_mail", list_new_mail)
    return calls


@pytest.fixture
def published():
    """The fields of each event that the watcher that calls mailhost publishes."""
    events = []

    async def take(name, **fields):
        events.append(fields)

    signal("mailhost.mail_listed").connect(take)
    yield events
    signal("mailhost.mail_listed").disconnect(take)


async def sleep_past_the_limit(credential, position):
    await asyncio.sleep(30)


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (
            [None],
            "got an answer from mailhost.list_new_mail that does not fit: cannot unpack "
            "non-iterable NoneType object.",
        ),
        (sleep_past_the_limit, "ran longer than 1 seconds, so Druks stopped it."),
        (
            [SystemExit(1)],
            "raised SystemExit, which stops Druks. Raise an error to fail a poll.",
        ),
    ],
)
async def test_a_call_that_cannot_succeed_fails_the_run_at_once_and_publishes_nothing(
    runtime, inboxes, monkeypatch, published, answer, failure
):
    monkeypatch.setattr(constants, "TIME_LIMIT", 1)
    ana, sign_in = await sign_in_to(runtime, "mailhost", f"dee-{uuid4()}@example.com")
    await add_position(runtime, sign_in, "old", name=LIST)
    calls = answering_calls(monkeypatch, answer)

    async with session_scope(runtime.engine) as session:
        row = await session.get(VaultSecret, sign_in)
        subject = Connection(service_registry.get("mailhost"), row)
    started = await get_workflow(LIST).start(subject=subject, account_id=ana.id)
    run = await wait_for_the_end(runtime.engine, started)

    assert run.state == RunState.FAILED
    assert run.failure.startswith(f"The watcher '{LIST}' {failure}")
    assert calls == [(f"token-{sign_in}", "old", "Billing")]
    saved = await get_position(runtime, sign_in, LIST)
    assert (saved.position, saved.run_id) == ("old", "seed")
    assert published == []


async def list_two_mails(runtime, monkeypatch, username, app):
    """An account signed in to mailhost that lets ``app`` run on the sign-in, and the id
    of the sign-in. The watcher that calls mailhost finds two mails of one sender there."""
    account, sign_in = await sign_in_to(runtime, "mailhost", username, ["mail.read"])
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = [app]
    mails = [
        {"mail_id": "m1", "sender": "a@example.com", "topic": "First bill"},
        {"mail_id": "m2", "sender": "a@example.com", "topic": ""},
    ]
    answering_calls(monkeypatch, lambda credential, position: ("42", mails))
    return account, sign_in


async def test_each_item_of_a_sign_in_starts_a_run_about_the_item_that_waits_for_no_other_run(
    runtime, box, inboxes, monkeypatch
):
    ana, sign_in = await list_two_mails(runtime, monkeypatch, "ana-bills@example.com", "file_bills")
    ben, _ = await sign_in_to(runtime, "mailhost", "ben-bills@example.com")
    both_scripts = asyncio.Barrier(2)

    async def script(command, **kwargs):
        # No script ends before the scripts of both runs go.
        async with asyncio.timeout(10):
            await both_scripts.wait()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    before = await list_run_ids(runtime, "file_bills.file_mail")

    await tick_runs(runtime, LIST)

    runs = await list_new_runs(runtime, "file_bills.file_mail", before)
    # A mail with no title shows its key.
    assert {(run.state, run.subject_key, run.account_id) for run in runs} == {
        (RunState.FINISHED, "First bill", ana.id),
        (RunState.FINISHED, "m2", ana.id),
    }
    async with get_session(runtime.engine) as session:
        [first] = await Run.list_for_subject(
            session, "core", Connection.subject_type, f"{sign_in}/m1", kind="file_bills.file_mail"
        )
        assert first.subject_key == "First bill"
        for account in (ana, ben):
            # Only the person who signed in sees a run on an item, and its Activity.
            catalog = await Catalog.current(session)
            seen = await session.scalars(
                select(Run.is_visible_to(account, catalog)).where(
                    Run.id.in_([run.id for run in runs])
                )
            )
            assert seen.all() == [account is ana] * 2
            history = Event.get_history(
                apps=[catalog.apps["file_bills"]], account=account, catalog=catalog
            ).where(Event.subject_id == f"{sign_in}/m1")
            assert bool((await session.scalars(history)).all()) is (account is ana)


async def test_two_items_that_give_the_same_subject_go_in_order(runtime, box, inboxes, monkeypatch):
    _, sign_in = await list_two_mails(
        runtime, monkeypatch, "ana-threads@example.com", "thread-new-mail"
    )
    active = []
    most = []

    async def script(command, **kwargs):
        active.append(command)
        most.append(len(active))
        await asyncio.sleep(0.2)
        active.pop()
        return printing({})

    box.script = AsyncMock(side_effect=script)
    before = await list_run_ids(runtime, "thread-new-mail")

    await tick_runs(runtime, LIST)

    runs = await list_new_runs(runtime, "thread-new-mail", before)
    assert [run.state for run in runs] == [RunState.FINISHED] * 2
    async with get_session(runtime.engine) as session:
        on_sender = await Run.list_for_subject(
            session,
            "core",
            Connection.subject_type,
            f"{sign_in}/a@example.com",
            kind="thread-new-mail",
        )
    assert {run.id for run in on_sender} == {run.id for run in runs}
    assert most == [1, 1]


ORDERS = "acme-new-orders"
CONFIRM_ORDER = "confirm-new-orders"


@pytest_asyncio.fixture(loop_scope="module")
async def orders_api(runtime, monkeypatch):
    """The order API of Acme, with the key ``ord-key`` on the card of acme_orders and no
    position of its watcher. Each request takes the next of ``answers``."""
    async with session_scope(runtime.engine) as session:
        card = await connect_service("acme_orders", identity={}, secrets={"api_key": "ord-key"})
        await session.execute(delete(WatcherPosition).where(WatcherPosition.name == ORDERS))
    fake = SimpleNamespace(card=card, requests=[], answers=[])
    send = httpx.AsyncHTTPTransport.handle_async_request

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        if request.url.host != "orders.acme.example":
            return await send(self, request)
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    yield fake
    async with session_scope(runtime.engine) as session:
        await service_registry.get("acme_orders").disconnect(session)


async def test_a_watcher_of_a_service_file_polls_with_its_key_and_starts_the_workflow_of_the_event(
    runtime, box, orders_api
):
    answering_scripts(box)
    order = {"order_id": "o-7", "customer": "Globex", "url": "https://orders.acme.example/o-7"}
    orders_api.answers = [
        httpx.Response(200, json={"cursor": "c1", "orders": []}),
        httpx.Response(200, json={"cursor": "c2", "orders": [order]}),
    ]
    before = await list_run_ids(runtime, CONFIRM_ORDER)

    [first] = await tick_runs(runtime, ORDERS)
    [second] = await tick_runs(runtime, ORDERS)

    assert (first.state, second.state) == (RunState.FINISHED, RunState.FINISHED)
    sent = [(str(request.url), request.headers["X-Api-Key"]) for request in orders_api.requests]
    assert sent == [
        ("https://orders.acme.example/orders", "ord-key"),
        ("https://orders.acme.example/orders?after=c1", "ord-key"),
    ]
    assert (await get_position(runtime, orders_api.card.id, ORDERS)).position == "c2"
    [confirmed] = await list_new_runs(runtime, CONFIRM_ORDER, before)
    assert (confirmed.state, confirmed.started_by) == (RunState.FINISHED, "watcher")
    assert [await is_unattended(run.id) for run in (second, confirmed)] == [True, True]
    assert [each["workflow"]["order_id"] for each in list_stdins(box, "confirm")] == ["o-7"]


async def test_a_saved_watcher_polls_for_a_saved_workflow_with_no_restart(runtime, box, orders_api):
    answering_scripts(box)
    late, hear = "acme-late-orders", "hear-late-orders"
    before = get_definitions()
    assert not await get_dbos_client().get_schedule_async(late)
    await save_file(
        runtime,
        ORDERS_WATCHER_FILE.replace(ORDERS, late).replace("order_created", "order_late"),
        CONFIRM_WORKFLOW_FILE.replace(CONFIRM_ORDER, hear).replace("order_created", "order_late"),
    )
    # Two moves at once do what one does.
    await asyncio.gather(converge(), converge())
    schedule = await get_dbos_client().get_schedule_async(late)
    assert (schedule["workflow_name"], schedule["context"]) == (TICK_WORKFLOW, {"kind": late})
    order = {"order_id": "o-9", "customer": "Globex", "url": "https://orders.acme.example/o-9"}
    orders_api.answers = [
        httpx.Response(200, json={"cursor": "c1", "orders": []}),
        httpx.Response(200, json={"cursor": "c2", "orders": [order]}),
    ]

    for _ in range(2):
        [polled] = await tick_runs(runtime, late)
        assert polled.state == RunState.FINISHED

    [heard] = await list_new_runs(runtime, hear, set())
    assert (heard.state, heard.started_by) == (RunState.FINISHED, "watcher")
    assert [each["workflow"]["order_id"] for each in list_stdins(box, "confirm")] == ["o-9"]
    # The files go again, and a tick that fired before that polls nothing.
    set_definitions(before)
    tick_id = await trigger_schedule(late)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    assert len(orders_api.requests) == 2
    await converge()
    assert not await get_dbos_client().get_schedule_async(late)
    async with session_scope(runtime.engine) as session:
        await session.execute(delete(WatcherPosition).where(WatcherPosition.name == late))


async def test_a_refusal_of_the_api_fails_the_watcher_with_its_answer_and_never_shows_the_key(
    runtime, orders_api, caplog
):
    await add_position(runtime, orders_api.card.id, "c2", name=ORDERS)
    # The API quotes the key that it refuses, at each of the three tries.
    orders_api.answers = [
        httpx.Response(401, json={"error": "The key ord-key is revoked."}) for _ in range(3)
    ]
    caplog.set_level(logging.DEBUG)
    # The logger of DBOS does not pass its records on to the root logger.
    logging.getLogger("dbos").addHandler(caplog.handler)
    try:
        [run] = await tick_runs(runtime, ORDERS)
    finally:
        logging.getLogger("dbos").removeHandler(caplog.handler)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "acme_orders answered GET https://orders.acme.example/orders with HTTP 401: "
        '{"error":"The key <redacted> is revoked."}',
    )
    assert "The key <redacted> is revoked." in caplog.text
    assert "ord-key" not in caplog.text
    saved = await get_position(runtime, orders_api.card.id, ORDERS)
    assert (saved.position, saved.run_id) == ("c2", "seed")


async def check_step(name, sample=None, username="op@example.com", file="run-peers.yaml"):
    """What ``druks check manifest --step name`` gives for the installed file ``file``, as
    the command runs it after its check of the file."""
    path = get_settings().manifests_dir / file
    checked = check_manifests([path], installation=path.parent)
    return await steps.check_step({path: checked[path]}, name, sample or {}, username)


async def count_saved(engine, *models) -> list[int]:
    async with get_session(engine) as session:
        return [await session.scalar(select(func.count()).select_from(model)) for model in models]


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


async def test_a_direct_try_of_an_ask_step_gets_the_refusal_of_check_step(runtime):
    workflow = get_workflow("plan_trips.approve_trip")()

    with pytest.raises(StepCheckError) as of_workflow:
        await workflow.try_step("review", {})
    with pytest.raises(StepCheckError) as of_command:
        await check_step("approve_trip.review", file="plan-trips.yaml")

    assert str(of_workflow.value) == str(of_command.value)
    assert str(of_command.value) == (
        "The step 'approve_trip.review' asks a person, and nobody answers it at a command "
        "line. Name a step with 'run', 'instruction', 'uses' or 'call'."
    )


async def test_check_step_reads_the_note_of_a_request(runtime):
    tried = await check_step("review_memo.draft", {"workflow": {"note": "Shorten it."}})

    assert tried["prompt"] == "Write the message. Note: [Shorten it.]"


async def test_check_step_gives_a_box_the_card_secret_and_saves_no_run(runtime, box, mailgun_card):
    box.script = AsyncMock(return_value=printing({"stars": 3}))
    saved = await count_saved(runtime.engine, Run)

    tried = await check_step("check_peer.check", {"record": {"repo": "getdruks/card"}})

    assert tried == {"answer": {"stars": 3}}
    assert box.secrets[0]["mailgun_api_key"].auth_variable == "MAILGUN_API_KEY"
    assert await count_saved(runtime.engine, Run) == saved
    async with get_session(runtime.engine) as session:
        identity = await session.scalar(
            select(SandboxIdentity).order_by(SandboxIdentity.id.desc()).limit(1)
        )
    assert (identity.scoped_to, identity.run_id) == ("exec", None)


async def test_check_step_reads_a_sample_time_and_reports_a_false_condition(runtime):
    tried = await check_step(
        "check_deadline.expired",
        {"record": {"due": "2099-01-01T10:00:00+02:00"}},
        file="watch-contenders.yaml",
    )

    assert tried == {"skipped": "'when' is false"}


async def test_check_step_keeps_a_false_boolean_in_a_listed_row(runtime):
    tried = await check_step("save_peers.save", {"workflow": {"number": 17}})

    assert tried["answer"]["sightings"][0]["is_confirmed"] is False


async def test_check_step_says_why_when_failed_on_the_sample(runtime):
    with pytest.raises(FatalError, match="cannot read 'when' as a boolean: .*'Monday'"):
        await check_step(
            "check_deadline.expired",
            {"record": {"due": "Monday"}},
            file="watch-contenders.yaml",
        )


@pytest.mark.parametrize(
    ("repos", "reason"),
    [([], "one of its needs is empty: repos"), (["first"], "'when' is false")],
)
async def test_check_step_skips_remove_before_it_reads_where(runtime, repos, reason):
    sample = {"record": {"label": "Keep"}, "workflow": {"repos": repos}}

    assert await check_step("drop_products.drop", sample) == {"skipped": reason}


async def test_check_step_gives_the_rows_of_the_sample_that_match_where(runtime):
    kept = {"repo": "first", "title": "New"}
    removed = {"repo": "second", "title": "Old"}
    sample = {
        "record": {"label": "Old", "products": [kept, removed]},
        "workflow": {"repos": ["first", "second"]},
    }

    assert await check_step("drop_products.drop", sample) == {"answer": {"removed": [removed]}}


async def test_check_step_refuses_repeat_when_the_sample_cannot_give_a_boolean(runtime, box):
    box.script = AsyncMock(return_value=printing({"stars": 1}))

    with pytest.raises(FatalError, match="cannot read 'until' as a boolean"):
        await check_step("watch_peer.count", {"workflow": {"target": "many"}})


READ_LETTER = "read_letters.read_letter"


def answering_mail(monkeypatch, answer) -> list[tuple]:
    """Make ``get_mail`` of ``MailClient`` give ``answer``. Return the calls as they come,
    each with the credential of the client, the mail, the query and the labels."""
    calls = []

    @wraps(MailClient.get_mail)
    async def get_mail(self, mail_id, query=None, label_ids=None):
        calls.append((self.credential, mail_id, query, label_ids))
        return answer

    monkeypatch.setattr(MailClient, "get_mail", get_mail)
    return calls


async def read_letter(runtime, username, scopes=("mail.read",), label_ids=None, **inputs):
    """A Letter that ``username`` reads, with a sign-in of that person to mailhost that
    allows the app, and its run of ``read_letter`` once it ended. The mail of the Letter
    is the name of the person."""
    account, sign_in = await sign_in_to(runtime, "mailhost", username, scopes)
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["read_letters"]
    workflow = get_workflow(READ_LETTER)
    letter = await add_row(
        runtime.engine, workflow.subject, mail_id=username, reader=account.id, label_ids=label_ids
    )
    run = await wait_for_the_end(runtime.engine, await workflow.start(inputs, subject=letter))
    return letter, sign_in, run


async def test_repeat_goes_on_at_the_first_call_that_meets_the_condition(
    runtime, box, inboxes, monkeypatch
):
    get_mail = create_autospec(
        MailClient.get_mail, side_effect=[{"body": "Pending"}, {"body": "Ready"}]
    )
    monkeypatch.setattr(MailClient, "get_mail", get_mail)

    _, _, run = await read_letter(runtime, f"wait-{uuid4()}@example.com")

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert get_mail.await_count == 2
    [stdin] = list_stdins(box, "file")
    assert stdin["workflow"]["body"] == "Ready"


async def test_each_call_compares_with_the_value_that_try_read(runtime, inboxes, monkeypatch):
    table = get_workflow(READ_LETTER).subject.__table__

    @wraps(MailClient.get_mail)
    async def get_mail(self, mail_id, query=None, label_ids=None):
        async with session_scope(runtime.engine) as session:
            letter = table.c.mail_id == mail_id
            body = await session.scalar(select(table.c.body).where(letter))

            if body == "Pending":
                await session.execute(update(table).where(letter).values(body="Ready"))
        return {"body": body or "Pending"}

    monkeypatch.setattr(MailClient, "get_mail", get_mail)
    letter, _, run = await read_letter(runtime, f"pending-{uuid4()}@example.com")

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert await list_feed_lines(runtime, "fields.written", letter) == ["read: body"]


async def test_a_call_step_calls_as_its_actor_with_no_box_and_its_answer_goes_to_its_output(
    runtime, box, inboxes, monkeypatch
):
    calls = answering_mail(monkeypatch, {"body": "# Hi", "subject": "Hi"})

    username = f"ann-{uuid4()}@example.com"

    letter, sign_in, run = await read_letter(runtime, username, folder="Inbox")

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert calls == [
        (
            f"token-{sign_in}",
            username,
            {"folder": "Inbox", "limit": 5, "labels": [username, True]},
            [],
        )
    ]
    table = letter.__table__
    async with get_session(runtime.engine) as session:
        assert await session.scalar(select(table.c.body).where(table.c.id == letter.id)) == "# Hi"
    # The one box is the box of ``file``, which reads the answer of the call.
    assert [event for event, _ in box.log] == ["start", "release"]
    [stdin] = list_stdins(box, "file")
    assert stdin["workflow"]["body"] == "# Hi"


async def test_a_call_can_take_one_key_under_two_names(runtime, box, inboxes, monkeypatch):
    answering_mail(monkeypatch, {"body": "Hello", "original_body": "Draft"})

    await read_letter(runtime, "copy@example.com")

    [stdin] = list_stdins(box, "file")
    assert stdin["workflow"]["body"] == stdin["workflow"]["original_body"] == "Hello"


async def test_a_call_can_take_a_key_inside_an_object(runtime, box, inboxes, monkeypatch):
    answering_mail(monkeypatch, {"body": "Hello", "sender": {"email": "ana@example.com"}})

    await read_letter(runtime, "reader@example.com")

    [stdin] = list_stdins(box, "file")
    assert stdin["workflow"]["sender_email"] == "ana@example.com"


async def test_a_call_with_no_answer_runs_and_writes_nothing(runtime, inboxes, monkeypatch):
    answering_mail(monkeypatch, {"body": "Hello"})
    archived = []

    async def archive_mail(self, mail_id: str) -> None:
        archived.append(mail_id)

    monkeypatch.setattr(MailClient, "archive_mail", archive_mail)
    _, _, run = await read_letter(
        runtime, "archive@example.com", scopes=("mail.read", "mail.compose"), archive=True
    )

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert archived == ["archive@example.com"]


async def test_a_call_gets_a_list_from_a_many_field(runtime, inboxes, monkeypatch):
    calls = answering_mail(monkeypatch, {"body": "Hello"})

    await read_letter(runtime, "labels@example.com", label_ids=[7, 42])

    [(*_, label_ids)] = calls
    assert label_ids == [7, 42]


async def test_a_call_keeps_a_text_id_and_an_empty_list(runtime, inboxes, monkeypatch):
    calls = answering_mail(monkeypatch, {"body": "Hello"})

    await read_letter(runtime, "0042", folder="42")

    [(_, mail_id, query, label_ids)] = calls
    assert (mail_id, query["folder"], label_ids) == ("0042", "42", [])


async def test_a_wrong_item_type_fails_the_step_before_the_call(runtime, inboxes, monkeypatch):
    calls = answering_mail(monkeypatch, {"body": "Hello"})

    _, _, run = await read_letter(runtime, "invalid@example.com", label_ids=[1.5])

    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'read' of the workflow '{READ_LETTER}' gave [1.5] for 'label_ids'. "
        "mailhost.get_mail takes list[int] | None for this argument. Correct 'with'.",
    )
    assert calls == []


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (
            None,
            'called mailhost.get_mail with {{"mail_id":"{mail}","label_ids":[],'
            '"query":{{"folder":"Inbox",'
            '"limit":5,"labels":["{mail}",true]}}}}, and Mailhost has nothing for it, for '
            "example because a person deleted it.",
        ),
        (
            {"subject": "Hi"},
            "called mailhost.get_mail, and its answer does not fit the outputs of the step: "
            "body: Field required.",
        ),
    ],
)
async def test_a_call_answer_without_the_outputs_of_the_step_fails_the_run(
    runtime, box, inboxes, monkeypatch, answer, failure
):
    answering_mail(monkeypatch, answer)

    username = f"cy-{uuid4()}@example.com"

    _, _, run = await read_letter(runtime, username, folder="Inbox")

    assert run.state == RunState.FAILED
    failure = failure.format(mail=username)
    assert run.failure.startswith(f"The step 'read' of the workflow '{READ_LETTER}' {failure}")


async def test_a_call_step_fails_before_the_call_when_the_sign_in_lacks_its_access(
    runtime, box, inboxes, monkeypatch
):
    calls = answering_mail(monkeypatch, {"body": "# Hi"})
    username = f"di-{uuid4()}@example.com"

    _, _, run = await read_letter(runtime, username, scopes=(), folder="Inbox")

    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'read' of the workflow '{READ_LETTER}' did not run. The sign-in to "
        f"mailhost of {username} does not grant mailhost.read. Connect it again in "
        "Settings, then start the workflow again.",
    )
    assert calls == []


async def test_a_call_step_of_a_workflow_on_a_sign_in_calls_with_that_sign_in(
    runtime, box, inboxes, monkeypatch
):
    calls = answering_mail(monkeypatch, {"body": "# Hi"})
    _, sign_in = await sign_in_to(runtime, "mailhost", f"eve-{uuid4()}@example.com", ["mail.read"])
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["read-new-mail"]
    before = await list_run_ids(runtime, "read-new-mail")

    async with session_scope(runtime.engine) as session:
        await publish(session, "mailhost.mail_received", sign_in=sign_in, sender="m-7")
    await wait_for_signals()

    [run] = await list_new_runs(runtime, "read-new-mail", before)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert calls == [(f"token-{sign_in}", "m-7", None, None)]


PUBLISH_POST = "publish-a-post"
POSTED = {"channel": "li-1", "text": "Hello", "date": "2027-01-04T09:00:00Z"}
CREATED_POSTS = [
    {"postId": "cm4post1", "integration": "li-1"},
    {"postId": "cm4post2", "integration": "x-1"},
]


@pytest_asyncio.fixture(loop_scope="module")
async def postiz_api(runtime, monkeypatch):
    """The API of the Postiz of the card, with the key ``pz-key``. Each request takes the
    next of ``answers``."""
    async with session_scope(runtime.engine):
        await connect_service(
            "postiz",
            identity={"api_url": "https://postiz.example.com/api"},
            secrets={"api_key": "pz-key"},
        )
    fake = SimpleNamespace(requests=[], answers=[])
    send = httpx.AsyncHTTPTransport.handle_async_request

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        # Druks sends other requests of its own while a run goes, such as a read of the
        # usage of a provider.
        if request.url.host != "postiz.example.com":
            return await send(self, request)
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    yield fake
    async with session_scope(runtime.engine) as session:
        await service_registry.get("postiz").disconnect(session)


async def test_a_call_of_postiz_posts_with_the_key_of_the_card_and_gives_each_post(
    runtime, box, postiz_api
):
    postiz_api.answers = [httpx.Response(201, json=CREATED_POSTS)]

    run_id = await get_workflow(PUBLISH_POST).start(POSTED, subject=None)

    # A run with no record writes no event, so DBOS alone holds its result.
    assert await (await get_dbos_client().retrieve_workflow_async(run_id)).get_result() == {
        "posts": [
            {"post_id": "cm4post1", "integration": "li-1"},
            {"post_id": "cm4post2", "integration": "x-1"},
        ]
    }
    [request] = postiz_api.requests
    assert (str(request.url), request.headers["Authorization"]) == (
        "https://postiz.example.com/api/public/v1/posts",
        "pz-key",
    )


# The test replaces the call more than once, and a mock cannot give its signature to another.
CREATE_POST = PostizClient.create_post


async def replay_interrupted_post(runtime, monkeypatch, workflow):
    create_post = create_autospec(
        CREATE_POST, side_effect=[asyncio.CancelledError(), {"posts": []}]
    )
    monkeypatch.setattr(PostizClient, "create_post", create_post)
    run_id = await get_workflow(workflow).start(POSTED, subject=None)

    async with asyncio.timeout(15):
        while not create_post.await_count:
            await asyncio.sleep(0.05)
    await DBOS.resume_workflow_async(run_id)
    return await wait_for_the_end(runtime.engine, run_id), create_post


async def test_replay_repeats_only_the_call_without_once(runtime, postiz_api, monkeypatch):
    _, post_once = await replay_interrupted_post(runtime, monkeypatch, "publish-a-post-once")
    run, post = await replay_interrupted_post(runtime, monkeypatch, PUBLISH_POST)

    post_once.assert_awaited_once()
    assert post.await_count == 2
    assert run.state == RunState.FINISHED


async def test_once_fails_the_run_after_a_stop_in_the_call(runtime, postiz_api, monkeypatch):
    run, _ = await replay_interrupted_post(runtime, monkeypatch, "publish-a-post-once")

    assert run.state == RunState.FAILED
    assert run.failure == (
        "The step 'publish' of the workflow 'publish-a-post-once' called postiz.create_post, and "
        "Druks got no answer of Postiz that it could read. Postiz may have done what the "
        "step asked. Look in Postiz before you start the workflow again, because it repeats "
        "the call."
    )


async def test_retry_calls_again_after_a_stop_in_a_call_with_once(runtime, postiz_api, monkeypatch):
    run, create_post = await replay_interrupted_post(runtime, monkeypatch, "publish-a-post-once")
    create_post.reset_mock()

    async with session_scope(runtime.engine) as session:
        retry_id = await (await session.get(Run, run.id)).retry()
    retry = await wait_for_the_end(runtime.engine, retry_id)

    assert retry.state == RunState.FINISHED
    create_post.assert_awaited_once()


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (
            httpx.Response(400, json={"name": "linkedin", "message": "The post is too long"}),
            "Postiz refused it: Postiz answered POST "
            "https://postiz.example.com/api/public/v1/posts with HTTP 400: linkedin: The post "
            "is too long",
        ),
        # Postiz created the post, and its answer is no JSON.
        (
            httpx.Response(201, text="<html>Created</html>"),
            "Druks got no answer of Postiz that it could read: JSONDecodeError. Postiz may "
            "have done what the step asked. Look in Postiz before you start the workflow again, "
            "because it repeats the call.",
        ),
    ],
)
async def test_a_refusal_and_an_answer_that_druks_cannot_read_fail_the_run_with_their_reasons(
    runtime, box, postiz_api, answer, failure
):
    postiz_api.answers = [answer]

    run_id = await get_workflow(PUBLISH_POST).start(POSTED, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'publish' of the workflow '{PUBLISH_POST}' called postiz.create_post, and "
        f"{failure}",
    )


async def store_file(runtime, name, content=b"bytes"):
    """A file of the app ``post_creatives`` that a person uploaded."""
    async with session_scope(runtime.engine):
        return await File.create(
            name=name,
            content_type=mimetypes.guess_type(name)[0],
            content=content,
            app="post_creatives",
            uploaded_by=None,
        )


async def add_creative(runtime, title, asset="asset.png", logo="logo.png"):
    """Add a Creative that holds the stored file ``asset``, of a Studio that holds the stored
    file ``logo``. Give the row and both files."""
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    asset_file = await store_file(runtime, asset, b"asset")
    logo_file = await store_file(runtime, logo, b"logo")
    studio = await add_row(runtime.engine, module.Studio, name=title, logo=logo_file)
    creative = await add_row(
        runtime.engine, module.Creative, title=title, asset=asset_file, studio=studio.id
    )
    return creative, asset_file, logo_file


def read_stored(file) -> dict:
    """What a step reads of ``file``."""
    return {"id": file.id, "name": file.name, "size": file.size, "content_type": file.content_type}


async def read_asset(runtime, model, row_id):
    table = model.__table__
    async with get_session(runtime.engine) as session:
        return await session.scalar(select(table.c.asset).where(table.c.id == row_id))


async def count_files(runtime) -> int:
    async with get_session(runtime.engine) as session:
        return await session.scalar(
            select(func.count()).select_from(FileRecord).where(FileRecord.app == "post_creatives")
        )


async def render(runtime, creative):
    """Run ``render`` on ``creative`` to its end, and give its id."""
    run_id = await get_workflow("post_creatives.render").start(subject=creative)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    return run_id


async def test_a_call_reads_the_files_of_the_row_a_link_and_an_input(runtime):
    creative, _, _ = await add_creative(runtime, "upload", asset="movie.mp4")
    content = b"proof" * 100_000
    proof = await store_file(runtime, "proof.pdf", content)
    workflow = get_workflow("post_creatives.upload_creative")

    run_id = await workflow.start({"proof": proof.id}, subject=creative)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    asset, logo, (name, content_type, chunks) = runtime.media.uploads
    assert asset == ("movie.mp4", "video/mp4", [b"asset"])
    assert logo == ("logo.png", "image/png", [b"logo"])
    assert len(chunks) > 1
    assert (name, content_type, b"".join(chunks)) == ("proof.pdf", "application/pdf", content)


async def test_a_call_reads_a_file_from_an_earlier_output_with_no_field_on_the_record(runtime):
    creative, _, _ = await add_creative(runtime, "send")
    workflow = get_workflow("post_creatives.send_creative")

    run_id = await workflow.start(subject=creative)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    _, _, proof = runtime.media.uploads
    assert proof == ("clip.mp4", "video/mp4", [b"video"])


@pytest.mark.parametrize("app", ["post_creatives", "run_peers"])
async def test_a_sample_cannot_give_a_call_a_deleted_file_or_a_file_of_another_app(runtime, app):
    async with session_scope(runtime.engine):
        file = await File.create(
            name="proof.pdf",
            content_type="application/pdf",
            content=b"proof",
            app=app,
            uploaded_by=None,
        )

        if app == "post_creatives":
            await file.delete()
    given = read_stored(file)
    sample = {
        "record": {"asset": given, "studio": {"logo": given}},
        "workflow": {"proof": given},
    }

    with pytest.raises(FatalError, match="the app 'post_creatives' has no such file"):
        await check_step("upload_creative.upload", sample, file="post-creatives.yaml")


async def test_a_call_saves_its_file_on_the_row_of_the_app(runtime, box):
    answering_scripts(box)
    creative, _, _ = await add_creative(runtime, "download")
    workflow = get_workflow("post_creatives.fetch_creative")

    run_id = await workflow.start(subject=creative)
    await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    asset = await read_asset(runtime, workflow.subject, creative.id)
    async with session_scope(runtime.engine) as session:
        stored = await session.get(FileRecord, asset.id)
        assert stored.app == "post_creatives"
        assert (asset.name, asset.content_type, asset.size) == ("clip.mp4", "video/mp4", 5)
        assert await asset.read_bytes() == b"video"


async def test_a_replay_keeps_one_file_from_a_call(runtime, box):
    answering_scripts(box)
    creative, _, _ = await add_creative(runtime, "download-replay")
    files = await count_files(runtime)
    run_id = await get_workflow("post_creatives.fetch_creative").start(subject=creative)
    _, first = await wait_for_the_ask(runtime.engine, run_id)

    await replay(run_id)
    _, second = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert second["context"] == first["context"]
    assert await count_files(runtime) == files + 1


async def test_a_run_step_that_needs_a_file_gets_it_in_its_box_and_another_step_gets_none(
    runtime, box
):
    creative, asset, logo = await add_creative(runtime, "staged")
    answering_scripts(box)

    await render(runtime, creative)

    cut, look = box.script.await_args_list
    read = json.loads(cut.kwargs["stdin"])["record"]
    [(asset_box, asset_path, asset_bytes), (logo_box, logo_path, logo_bytes)] = box.uploads
    folder = asset_path.removeprefix(f"{get_files_root('root')}/").split("/")[0]
    assert read["asset"] == read_stored(asset) | {"path": asset_path}
    assert read["studio"]["logo"] == read_stored(logo) | {"path": logo_path}
    # The files of one script are in a folder of their own.
    assert asset_path == f"{get_files_root('root')}/{folder}/{asset.id}/asset.png"
    assert logo_path == f"{get_files_root('root')}/{folder}/{logo.id}/logo.png"
    assert (asset_box, asset_bytes, logo_box, logo_bytes) == ("host-1", b"asset", "host-1", b"logo")
    # A step that names no file in its needs reads what the file is, and its box gets none.
    assert json.loads(look.kwargs["stdin"])["record"]["asset"] == read_stored(asset)


async def test_a_path_that_a_script_prints_becomes_a_file_of_the_app_before_its_box_goes(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, _, _ = await add_creative(runtime, "printed")
    # A step stores a file larger than a person can upload in a browser.
    poster = b"p" * (MAX_UPLOAD_BYTES + 1)
    # A script names a file from the directory that it ran in, or by its whole path.
    work = get_work_root("root")
    box.outputs = {f"{work}/out/poster.mp4": poster, f"{work}/out/square.png": b"square"}
    answering_scripts(
        box,
        cut={
            "asset": "out/poster.mp4",
            "variants": [{"size": "square", "asset": f"{work}/out/square.png"}],
        },
    )

    await render(runtime, creative)
    # The new file starts follow, whose box opens before or after the box of the step 'look'.
    await list_ended_runs(runtime, "post_creatives.follow", creative)

    asset = await read_asset(runtime, module.Creative, creative.id)
    variants = module.Variant.__table__
    async with get_session(runtime.engine) as session:
        square = await session.scalar(select(variants.c.asset).where(variants.c.size == "square"))
        stored = await session.get(FileRecord, asset.id)
    assert (asset.name, asset.size, asset.content_type) == ("poster.mp4", len(poster), "video/mp4")
    assert (stored.app, stored.uploaded_by, stored.agent_call_id) == ("post_creatives", None, None)
    async with session_scope(runtime.engine):
        assert await asset.read_bytes() == poster
        assert await square.read_bytes() == b"square"
    # A later step reads the new file.
    assert [read["record"]["asset"] for read in list_stdins(box, "look")] == [read_stored(asset)]
    assert box.log[:4] == [
        ("start", "host-1"),
        ("download", "host-1"),
        ("download", "host-1"),
        ("release", "host-1"),
    ]
    assert sorted(box.log[4:]) == [
        ("release", "host-2"),
        ("release", "host-3"),
        ("start", "host-2"),
        ("start", "host-3"),
    ]


async def test_a_printed_path_that_names_no_file_of_the_box_fails_the_step_and_stores_none(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, asset, _ = await add_creative(runtime, "missing")
    files = await count_files(runtime)
    answering_scripts(box, cut={"asset": "out/missing.png"})

    run_id = await get_workflow("post_creatives.render").start(subject=creative)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (
        RunState.FAILED,
        "The step 'cut' of the workflow 'post_creatives.render' printed a file that Druks "
        f"cannot store: druks-sandbox: reported file is missing: {get_work_root('root')}"
        "/out/missing.png. Print the path of a file that the script wrote in its box.",
    )
    assert (await read_asset(runtime, module.Creative, creative.id)).id == asset.id
    assert await count_files(runtime) == files
    assert box.log == [("start", "host-1"), ("download", "host-1"), ("release", "host-1")]


async def test_a_script_that_returns_the_same_file_link_user_and_time_starts_no_run(runtime, box):
    creative, _, _ = await add_creative(runtime, "unchanged")
    table = creative.__table__
    async with session_scope(runtime.engine) as session:
        editor = await Account.get_or_create(session, "editor@example.com")
        await session.execute(
            update(table).where(table.c.id == creative.id).values(editor=editor.id, due=FAR)
        )

    async def cut(command, **kwargs):
        if command[2] != "cut":
            return printing({})
        read = json.loads(kwargs["stdin"])["record"]
        async with session_scope(runtime.engine) as session:
            await session.execute(
                update(table)
                .where(table.c.id == creative.id)
                .values(asset=None, studio=None, editor=None, due=None)
            )
        return printing(
            {
                "asset": read["asset"],
                "studio": read["studio"]["name"],
                "editor": read["editor"],
                "due": FAR.astimezone(ZoneInfo("Asia/Kolkata")).isoformat(),
            }
        )

    box.script = AsyncMock(side_effect=cut)
    await render(runtime, creative)

    [look] = list_stdins(box, "look")
    assert [look["record"][name] for name in ("asset", "studio", "editor", "due")] == [None] * 4
    assert await list_feed_lines(runtime, "fields.written", creative) == []
    assert await list_ended_runs(runtime, "post_creatives.follow", creative) == []


async def test_a_printed_echo_of_each_file_keeps_it_and_starts_no_run_and_null_empties_the_field(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, asset, _ = await add_creative(runtime, "echoed")
    square = await store_file(runtime, "square.png")
    await add_row(
        runtime.engine, module.Variant, size="echoed", asset=square, _creative_id=creative.id
    )
    files = await count_files(runtime)

    async def echo(command, **kwargs):
        if command[2] != "cut":
            return printing({})
        # The script prints the file as it read it, with its path in the box.
        read = json.loads(kwargs["stdin"])["record"]
        return printing(
            {"asset": read["asset"], "variants": [{"size": "echoed", "asset": read_stored(square)}]}
        )

    box.script = AsyncMock(side_effect=echo)
    await render(runtime, creative)
    kept = await read_asset(runtime, module.Creative, creative.id)
    answering_scripts(box, cut={"asset": None})
    await render(runtime, creative)

    assert kept.id == asset.id
    assert await count_files(runtime) == files
    assert await read_asset(runtime, module.Creative, creative.id) is None
    # Only the null changed the row.
    assert len(await list_ended_runs(runtime, "post_creatives.follow", creative)) == 1


async def test_a_new_file_starts_on_record_change_once_and_a_replay_stores_no_second_file(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, asset, _ = await add_creative(runtime, "replayed")
    box.outputs = {f"{get_work_root('root')}/out/new.png": b"new"}
    files = await count_files(runtime)
    release = asyncio.Event()

    async def script(command, **kwargs):
        if command[2] == "look":
            await release.wait()
        return printing({"asset": "out/new.png"} if command[2] == "cut" else {})

    box.script = AsyncMock(side_effect=script)
    run_id = await get_workflow("post_creatives.render").start(subject=creative)
    deadline = asyncio.get_event_loop().time() + 15
    while not await list_ended_runs(runtime, "post_creatives.follow", creative):
        assert asyncio.get_event_loop().time() < deadline
        await asyncio.sleep(0.1)

    await replay(run_id)
    release.set()

    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED
    new = await read_asset(runtime, module.Creative, creative.id)
    assert (new.id != asset.id, new.name) == (True, "new.png")
    assert await count_files(runtime) == files + 1
    assert box.log.count(("download", "host-1")) == 1
    assert len(await list_ended_runs(runtime, "post_creatives.follow", creative)) == 1


async def test_an_agent_answers_a_file_by_its_path_and_an_echo_keeps_it_with_no_file_in_its_box(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, asset, _ = await add_creative(runtime, "designed")
    box.outputs = {"out/design.png": b"design"}
    box.script = AsyncMock(return_value=printing({}))
    workflow = get_workflow("post_creatives.design_creative")
    # The first agent saves a new file, and the second gives back the file that it read.
    box.run_agent = answering(
        {"asset": "out/design.png"},
        {"asset": None},
        agent="post_creatives.design",
    )

    first = await workflow.start(subject=creative)
    assert (await wait_for_the_end(runtime.engine, first)).state == RunState.FINISHED
    designed = await read_asset(runtime, module.Creative, creative.id)
    box.run_agent = answering({"asset": read_stored(designed)}, agent="post_creatives.design")
    files = await count_files(runtime)
    second = await workflow.start(subject=creative)
    assert (await wait_for_the_end(runtime.engine, second)).state == RunState.FINISHED

    async with get_session(runtime.engine) as session:
        stored = await session.get(FileRecord, designed.id)
        [call] = (await session.scalars(select(AgentCall).where(AgentCall.run_id == first))).all()
    assert designed.id != asset.id
    assert (designed.name, stored.app, stored.agent_call_id) == (
        "design.png",
        "post_creatives",
        call.id,
    )
    assert (await read_asset(runtime, module.Creative, creative.id)).id == designed.id
    assert await count_files(runtime) == files
    # An agent reads what the file is. Druks puts no file of a row in its box.
    assert box.uploads == []
    assert len(await list_ended_runs(runtime, "post_creatives.follow", creative)) == 1


async def review_post(runtime, box, title):
    answering_scripts(box)
    review = get_workflow("post_creatives.review_post")
    post = await add_row(
        runtime.engine,
        review.subject,
        title=title,
        body="First",
        cover=await store_file(runtime, "cover.png"),
        public=False,
    )
    run_id = await review.start(subject=post)
    _, ask = await wait_for_the_ask(runtime.engine, run_id)
    return post, run_id, ask


async def test_continue_approves_the_values_of_the_ask_and_lets_the_workflow_start(runtime, box):
    post, run_id, ask = await review_post(runtime, box, "approved")
    assert ask["editable_texts"] == [
        {"name": "body", "label": "Body", "type": "markdown", "max_length": 64000, "value": "First"}
    ]
    assert [control["id"] for control in ask["controls"]] == ["continue", "stop"]
    assert ask["approves"] == "approval"
    assert "note" not in ask["reply_fields"]
    before = datetime.now(UTC)

    await answer_the_ask(runtime.engine, run_id, "continue", {}, edits={"body": "First"})
    await wait_for_the_end(runtime.engine, run_id)

    assert await list_feed_lines(runtime, "fields.written", post) == ["review: approval"]
    assert ask["context"][-1] == ui.Facts([ui.Fact("Public", "No")]).model_dump(by_alias=True)
    async with asgi_client(admin_api()) as client:
        published = await client.post(
            f"/api/apps/post_creatives/actions/records/placement/{post.id}/workflows/publish_post/start"
        )
    assert published.status_code == 202
    await wait_for_the_end(runtime.engine, published.json()["id"])
    [given] = list_stdins(box, "publish")
    approval = given["record"]["approval"]
    assert set(approval) == {"by", "at"}
    assert approval["by"] == "op@example.com"
    assert before <= datetime.fromisoformat(approval["at"]) <= datetime.now(UTC)
    [read] = list_stdins(box, "read_post")
    assert read["workflow"]["signed"] == f"op@example.com {approval['at']}"


@pytest.mark.parametrize(
    ("service", "account_field", "text_field", "label"),
    [
        ("facebook_pages", "page", "text", "Facebook Page"),
        ("instagram", "instagram_account", "caption", "Instagram account"),
    ],
)
async def test_an_approval_gives_the_shell_the_account_of_the_row_to_draw(
    runtime, service, account_field, text_field, label
):
    async with session_scope(runtime.engine):
        await install_service(
            service, access_token="token", identity={"accounts": {"201": "studio"}}
        )
    review = get_workflow("post_creatives.approve_copy")
    video = await store_file(runtime, "clip.mp4")
    cover = await store_file(runtime, "cover.jpg")
    text = "**First**\n\nSecond line.\n"
    when = datetime(2027, 1, 5, 9, tzinfo=UTC)
    row = await add_row(
        runtime.engine,
        review.subject,
        code=service,
        planned_at=when,
        file=video,
        cover=cover,
        **{account_field: "201", text_field: text},
    )
    run_id = await review.start(subject=row)
    _, ask = await wait_for_the_ask(runtime.engine, run_id)
    async with session_scope(runtime.engine) as session:
        await service_registry.get(service).disconnect(session)
        run = await session.get(Run, run_id)
        title = schemas.RowTitle(row.get_title(UTC))
        item = (await Question.read(session, run)).get_item(title, is_short=True)
        assert item.image.url == cover.url
        assert item.button == "Review" and not item.question
        message = await get_rendered_ask(session, run)
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)

    facts, *body, movie, picture = ask["context"]
    preview = ask["preview"]
    assert preview["accounts"] == [
        {
            "service": service,
            "account": "studio",
            "fields": {"text": text_field, "file": "file", "cover": "cover"},
        }
    ]
    assert set(preview["values"]) == {text_field, "file", "cover"}
    assert preview["values"][text_field] == text
    assert preview["values"]["file"] == {
        "id": video.id,
        "name": "clip.mp4",
        "contentType": "video/mp4",
        "size": 5,
        "url": video.url,
    }
    assert preview["values"]["cover"]["url"] == cover.url
    # The drawing shows the text and the files, so the context beside it keeps the rest.
    assert preview["context"] == [facts]
    assert movie["url"] == video.url
    assert picture["url"] == cover.url
    if text_field == "caption":
        assert body == [{"block": "markdown", "text": text}]
    else:
        assert ask["editable_texts"][0]["value"] == text
    assert f"- **{label}**: studio\n- **Goes out**: 2027-01-05 09:00 UTC" in message["body"]
    assert message["body"].count("**First**") == 1


async def test_a_question_that_draws_an_account_keeps_the_values_of_its_run(runtime):
    async with session_scope(runtime.engine):
        await install_service(
            "facebook_pages", access_token="token", identity={"accounts": {"201": "studio"}}
        )
    revise = get_workflow("post_creatives.revise_copy")
    row = await add_row(runtime.engine, revise.subject, code="revised", page="201")
    run_id = await revise.start(subject=row)
    run, first = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "request_changes", {}, note="Ana")
    _, second = await wait_for_the_ask(runtime.engine, run_id, after=run.input_requested_at)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    ended = await wait_for_the_end(runtime.engine, run_id)
    async with session_scope(runtime.engine) as session:
        signed = await session.get(revise.subject, row.id)
        await service_registry.get("facebook_pages").disconnect(session)

    texts = [ask["preview"]["values"]["text"] for ask in (first, second)]
    assert texts == ["Hello all", "Hello Ana"]
    assert (ended.state, ended.failure) == (RunState.FINISHED, None)
    assert signed.read_value("caption") == "Hello"


async def test_an_approval_shows_the_name_of_an_account_from_its_checkpoint(runtime, box):
    async with session_scope(runtime.engine):
        await install_service(
            "instagram", access_token="token", identity={"accounts": {"201": "studio"}}
        )
    answering_scripts(box)
    review = get_workflow("post_creatives.review_post")
    post = await add_row(runtime.engine, review.subject, title="named", body="First", account="201")
    run_id = await review.start(subject=post)

    _, ask = await wait_for_the_ask(runtime.engine, run_id)

    assert ui.Stack.from_context(ask["context"]).to_markdown() == "- **Account**: studio"
    # A replay reads the names from the checkpoint, so they stay when the install changes.
    steps = await get_dbos_client().list_workflow_steps_async(run_id)
    outputs = {step["function_name"]: step["output"] for step in steps}
    read = outputs["post_creatives.review_post.step.review.read"]
    assert read["accounts"] == {"instagram": {"201": "studio"}}
    async with session_scope(runtime.engine) as session:
        await service_registry.get("instagram").disconnect(session)
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def test_approve_refuses_an_empty_text_and_a_text_over_the_limit(runtime, box):
    _, run_id, _ = await review_post(runtime, box, "empty")
    api = admin_api()
    api.include_router(runs_api.router)
    [account_id] = await list_asked(runtime.engine, run_id, 1)
    token = current_account_id.set(account_id)
    try:
        async with asgi_client(api) as client:
            path = f"/api/runs/{run_id}/resume"
            refused = await client.post(path, json={"control": "continue", "edits": {"body": " "}})
            assert refused.status_code == 422
            assert "'Body' is empty" in refused.json()["detail"]
            too_long = {"control": "continue", "edits": {"body": "x" * 64001}}
            refused = await client.post(path, json=too_long)
            assert refused.status_code == 422
            assert "it takes 64000 at most" in refused.json()["detail"]
            answer = await client.post(
                path, json={"control": "continue", "edits": {"body": "**New**"}}
            )
    finally:
        current_account_id.reset(token)

    assert answer.status_code == 204
    await wait_for_the_end(runtime.engine, run_id)
    [read] = list_stdins(box, "read_post")
    assert read["record"]["body"] == "**New**"
    assert read["workflow"]["signed"].startswith("op@example.com ")


async def test_approve_names_the_editor_and_the_changed_fields_on_the_feed(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "feed")
    await answer_the_ask(runtime.engine, run_id, "continue", {}, edits={"body": "New"})
    await wait_for_the_end(runtime.engine, run_id)

    assert await list_feed_lines(runtime, "fields.written", post) == [
        "review: approval, body by op@example.com"
    ]


async def test_a_start_cannot_use_an_approval_for_another_cover(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "input")
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)
    cover = await store_file(runtime, "second.png")

    async with asgi_client(admin_api()) as client:
        refused = await client.post(
            f"/api/apps/post_creatives/actions/records/placement/{post.id}/workflows/publish_post/start",
            json={"cover": cover.id},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"] == "“Publish post” needs the Approval of the Placement."


async def test_another_cover_with_the_same_name_empties_the_approval_and_starts_its_listeners(
    runtime, box
):
    post, run_id, _ = await review_post(runtime, box, "new cover")
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)
    await list_ended_runs(runtime, "post_creatives.check_post", post)
    cover = await store_file(runtime, "cover.png")
    path = f"/api/apps/post_creatives/actions/records/placement/{post.id}"

    async with asgi_client(admin_api()) as client:
        edit = await client.patch(f"{path}/edit", json={"cover": cover.id})
        refused = await client.post(f"{path}/workflows/publish_post/start")

    [started] = edit.json()["started"]
    assert started["workflow"] == "check_post"
    await wait_for_the_end(runtime.engine, started["run"])
    assert not list_stdins(box, "check_post")[-1]["record"]["approval"]
    assert refused.status_code == 422
    assert refused.json()["detail"] == "“Publish post” needs the Approval of the Placement."


async def test_an_edit_while_the_run_waits_leaves_the_approval_empty(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "changed")
    async with asgi_client(admin_api()) as client:
        await client.patch(
            f"/api/apps/post_creatives/actions/records/placement/{post.id}/edit",
            json={"body": "Second"},
        )

    await answer_the_ask(runtime.engine, run_id, "continue", {}, edits={"body": "First"})
    await wait_for_the_end(runtime.engine, run_id)

    [read] = list_stdins(box, "read_post")
    assert read["record"]["body"] == "Second"
    assert not read["record"]["approval"]
    assert "signed" not in read["workflow"]
    assert not await list_ended_runs(runtime, "post_creatives.check_post", post)


async def test_approve_names_a_changed_value_that_the_question_cannot_edit(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "made public")
    await change_row(runtime.engine, post, public=True)

    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)

    # The cover is still the same file, so it is no changed value.
    assert (await get_reply(runtime.engine, run_id))["changed_fields"] == {"public": "Public"}


async def test_the_cell_and_the_list_show_only_the_person_and_time_while_the_values_match(
    runtime, box
):
    post, run_id, _ = await review_post(runtime, box, "visible")
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)
    [read] = list_stdins(box, "read_post")
    approval = read["record"]["approval"]
    app = app_registry.get("post_creatives")
    record = get_workflow("post_creatives.review_post").records["Placement"]

    async def cell():
        async with session_scope(runtime.engine):
            page = await pages.PageDeclarer(app).read_page(pages.RowOverview, record, post.id)
        return next(fact.value for fact in page.iter_parts(ui.Fact) if fact.label == "Approval")

    async with asgi_client(admin_api()) as client:
        path = "/api/apps/post_creatives/actions/records/placement"
        row = (await client.get(path, params={"key": post.key})).json()["rows"][0]
        assert row["fields"]["approval"] == approval
        approved_at = datetime.fromisoformat(approval["at"])
        name = approval["by"].partition("@")[0]
        time = format_time(approved_at, UTC, inline=True)
        assert await cell() == ui.TextValue(f"{name}, {time}")

        await client.patch(f"{path}/{post.id}/edit", json={"body": "Changed"})

        row = (await client.get(path, params={"key": post.key})).json()["rows"][0]
        assert not row["fields"]["approval"]
        fact = await cell()
        assert fact.text == "Not yet"
        assert fact.description == f"{name} approved an earlier version, {time}"


async def test_stop_writes_no_approval(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "stopped")

    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)

    assert await list_rows(runtime.engine, type(post), "body", "approval", id=post.id) == [
        ("First", None)
    ]


async def test_a_script_can_only_clear_an_approval(runtime, box):
    post, run_id, _ = await review_post(runtime, box, "clear")
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    await wait_for_the_end(runtime.engine, run_id)
    await list_ended_runs(runtime, "post_creatives.check_post", post)
    clear = get_workflow("post_creatives.clear_approval")
    answering_scripts(box, clear={"approval": {"by": "somebody"}})

    refused = await wait_for_the_end(runtime.engine, await clear.start(subject=post))

    assert refused.state == RunState.FAILED
    assert "approval" in refused.failure
    answering_scripts(box, clear={"approval": None})
    cleared = await wait_for_the_end(runtime.engine, await clear.start(subject=post))
    assert cleared.state == RunState.FINISHED
    assert await list_rows(runtime.engine, type(post), "approval", id=post.id) == [(None,)]


async def test_an_ask_plays_the_mp4_of_the_row_and_shows_the_image_of_its_linked_row(runtime, box):
    creative, asset, logo = await add_creative(runtime, "asked", asset="clip.mp4")
    run_id = await get_workflow("post_creatives.approve").start(subject=creative)

    _, ask = await wait_for_the_ask(runtime.engine, run_id)

    assert ask["context"] == [
        ui.Video(url=asset.url, title="clip.mp4").model_dump(by_alias=True),
        ui.Image(url=logo.url, alternative_text="logo.png").model_dump(by_alias=True),
    ]
    await answer_the_ask(runtime.engine, run_id, "stop", {})
    await wait_for_the_end(runtime.engine, run_id)


async def test_an_ask_shows_each_file_that_the_start_gives_and_a_listener_reads_it_as_the_file(
    runtime, box
):
    module = sys.modules["druks_manifest_post_creatives.manifest"]
    creative, _, _ = await add_creative(runtime, "uploaded")
    upload = await store_file(runtime, "upload.mp4")
    proof = await store_file(runtime, "proof.png")
    answering_scripts(box)
    filings = await list_run_ids(runtime, "post_creatives.file_proof")
    run_id = await get_workflow("post_creatives.check_upload").start(
        {"asset": upload.id, "proof": proof.id}, subject=creative
    )

    _, ask = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)
    [filing] = await list_new_runs(runtime, "post_creatives.file_proof", filings)

    # The input named like the field and the input of the type file show as the row shows them.
    assert ask["context"] == [
        ui.Video(url=upload.url, title="upload.mp4").model_dump(by_alias=True),
        ui.Image(url=proof.url, alternative_text="proof.png").model_dump(by_alias=True),
    ]
    assert (run.state, filing.state) == (RunState.FINISHED, RunState.FINISHED)
    assert (await read_asset(runtime, module.Creative, creative.id)).id == upload.id
    # The listener starts with the id of the file, and its run reads what the file is.
    assert [read["workflow"]["proof"] for read in list_stdins(box, "keep")] == [read_stored(proof)]


REPLY_IN_PRIVATE = "reply-in-private"
REPLY_IN_PUBLIC = "reply-in-public"
FACEBOOK_REPLY_IN_PRIVATE = "reply-on-facebook-in-private"
FACEBOOK_REPLY_IN_PUBLIC = "reply-on-facebook-in-public"
REPLIED = {"account": "ig-1", "comment_id": "17865799348089039", "text": "Thanks!"}
META_ACCOUNTS = {"instagram": "ig-1", "facebook_pages": "page-1"}


@pytest_asyncio.fixture(loop_scope="module")
async def meta_api(runtime, monkeypatch):
    """Meta, for the Instagram account ``ig-1`` and the Facebook Page ``page-1`` of the
    installs, whose grants hold the token of their Page. Each request takes the next of
    ``answers``."""
    async with session_scope(runtime.engine) as session:
        for slug, account in META_ACCOUNTS.items():
            await connect_service(
                slug,
                identity={"client_id": "meta-app", "accounts": {account: account}},
                secrets={"client_secret": "meta-secret"},
            )
            await VaultSecret.connect(
                session,
                Audience.service(slug),
                account_id=None,
                refresh_token="",
                scopes=[],
                secrets={"access_tokens": {account: "page-token"}},
            )
    fake = SimpleNamespace(requests=[], answers=[])
    send = httpx.AsyncHTTPTransport.handle_async_request

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        if request.url.host != "graph.facebook.com":
            return await send(self, request)
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    yield fake
    async with session_scope(runtime.engine) as session:
        for slug in META_ACCOUNTS:
            await service_registry.get(slug).disconnect(session)


@pytest.mark.parametrize(
    ("workflow", "account", "answer", "path", "message_id"),
    [
        (
            REPLY_IN_PRIVATE,
            "ig-1",
            {"recipient_id": "526401", "message_id": "aWdfZAG1"},
            "/ig-1/messages",
            "aWdfZAG1",
        ),
        (
            REPLY_IN_PUBLIC,
            "ig-1",
            {"id": "17873440459141029"},
            "/17865799348089039/replies",
            "17873440459141029",
        ),
        (
            FACEBOOK_REPLY_IN_PRIVATE,
            "page-1",
            {"recipient_id": "526401", "message_id": "m_Wd4Nq0aR"},
            "/page-1/messages",
            "m_Wd4Nq0aR",
        ),
        (
            FACEBOOK_REPLY_IN_PUBLIC,
            "page-1",
            {"id": "122101736312345678_1294852117843171"},
            "/17865799348089039/comments",
            "122101736312345678_1294852117843171",
        ),
    ],
)
async def test_a_call_of_meta_replies_as_the_page_and_gives_the_id_that_meta_gives(
    runtime, box, meta_api, workflow, account, answer, path, message_id
):
    meta_api.answers.append(httpx.Response(200, json=answer))

    run_id = await get_workflow(workflow).start({**REPLIED, "account": account}, subject=None)

    assert await (await get_dbos_client().retrieve_workflow_async(run_id)).get_result() == {
        "message_id": message_id
    }
    [reply] = meta_api.requests
    assert (str(reply.url), reply.headers["Authorization"]) == (
        f"https://graph.facebook.com/v27.0{path}",
        "Bearer page-token",
    )


async def test_a_reply_that_meta_refuses_fails_the_run_with_the_reason_of_meta(
    runtime, box, meta_api
):
    meta_api.answers.append(
        httpx.Response(
            400,
            json={
                "error": {
                    "message": "(#10) This message is sent outside of allowed window.",
                    "type": "OAuthException",
                    "code": 10,
                    "error_subcode": 2534022,
                }
            },
        )
    )

    run_id = await get_workflow(REPLY_IN_PRIVATE).start(REPLIED, subject=None)

    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'reply' of the workflow '{REPLY_IN_PRIVATE}' called "
        "instagram.send_private_reply, and Instagram refused it: Instagram answered POST "
        "https://graph.facebook.com/v27.0/ig-1/messages with HTTP 400: (#10) This message is "
        "sent outside of allowed window.",
    )


async def list_checkpoints(run_id, kind) -> list:
    """Each checkpoint of a run of the workflow ``kind`` in its order: a checkpoint of the
    workflow as its name and its answer, and a checkpoint of the platform as its name."""
    listed = []
    for recorded in await get_dbos_client().list_workflow_steps_async(run_id):
        name = recorded["function_name"]
        if name.startswith(f"{kind}."):
            listed.append((name.removeprefix(f"{kind}."), recorded["output"]))
        else:
            listed.append(name)
    return listed


WRITTEN = ["fields.written", "fields.written:propagate"]
SKIPPED = ["step.skipped", "step.skipped:propagate"]
STARTED = ["run.running", "run.running:propagate"]
FINISHED = ["run.finished", "run.finished:propagate"]
ASKED = [
    "ask._on_wait",
    "run.parked",
    "run.parked:propagate",
    "notifications.gate_park",
    "notifications.send",
    "DBOS.recv",
    "DBOS.sleep",
    *STARTED,
]


def saved(answer, *written, **more):
    """What the write of a step answers that gave ``answer`` and changed ``written``."""
    return {"answer": answer, "left_out": [], "written": [*written], "starts": []} | more


# A run that Druks started on another version reads each answer below from its checkpoint, by
# the place and the name. So a change of one of them breaks each run that goes on.
async def test_each_way_of_a_step_keeps_the_name_and_the_answer_of_each_checkpoint(runtime, box):
    plan = get_workflow("plan_trips.plan_trip")
    trip = await add_row(runtime.engine, plan.subject, name="Norway")
    answering_scripts(box, price={"cost": 40})
    box.run_agent = answering({"summary": "Fjords"}, {"place": "Bergen", "tip": None})

    run_id = await plan.start({"budget": 50, "stops": ["Pier", "Hill"]}, subject=trip)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    times = await get_times(runtime.engine, run_id)
    read = {"budget": 50, "stops": ["Pier", "Hill"]} | times
    title = {"title": "Norway for 50"}
    row = {"name": "Norway", "place": None, "cost": None, "approval": None}

    def calls(name, **inputs):
        return {
            "workflow": name,
            "release": get_definitions().release_id,
            "row": None,
            "key": None,
            "inputs": inputs,
            "account": None,
            "label": name,
        }

    visits = [calls("visit-a-place", rating=6, stop=stop) for stop in ("Pier", "Hill")]
    checkpoints = await list_checkpoints(run_id, plan.kind)
    assert checkpoints == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("step.prepare", {"record": row, "answers": [title]}),
        ("step.prepare.write", saved(title)),
        ("step.prepare.announce", "Prepared Norway for 50."),
        "step.announced",
        "step.announced:propagate",
        ("step.price", {"record": None, "answers": [{"currency": "EUR"}, {"cost": 40}]}),
        ("step.price.write", saved({"currency": "EUR", "cost": 40}, "cost")),
        *WRITTEN,
        (
            "step.describe.read",
            {"record": None, "workflow": {**times, **title, "cost": 40}, "now": ANY},
        ),
        ("step.describe", {"summary": "Fjords"}),
        ("step.describe.write", saved({"summary": "Fjords"})),
        (
            "step.suggest.read",
            {
                "record": row | {"cost": 40},
                "workflow": read | title | {"currency": "EUR", "cost": 40, "summary": "Fjords"},
                "now": ANY,
            },
        ),
        ("step.suggest", {"place": "Bergen", "tip": None}),
        ("step.suggest.write", saved({"place": "Bergen"}, "place")),
        *WRITTEN,
        ("step.rate.read", [calls("rate-a-place", place="Bergen")]),
        "rate-a-place.can_use_app",
        "rate-a-place",
        "DBOS.getResult",
        ("step.rate.write", saved({"rating": 6})),
        ("step.visit.read", visits),
        ("step.visit.for_each", {"caller": run_id, "starts": visits}),
        *["visit-a-place.can_use_app", "visit-a-place"] * 2,
        *["DBOS.getResult"] * 2,
        ("step.visit.write", saved({"seen": ["Pier: 6", "Hill: 6"]})),
        ("step.warn", None),
        *SKIPPED,
        ("step.tell", None),
        *SKIPPED,
        *FINISHED,
    ]
    # The prompt of an agent reads this time on a replay too, so DBOS keeps the time itself.
    [read_by_describe] = [each[1] for each in checkpoints if each[0] == "step.describe.read"]
    assert type(read_by_describe["now"]) is TemplateTime


async def test_an_ask_and_the_steps_after_a_request_keep_the_name_and_the_answer_of_each_checkpoint(
    runtime, box
):
    approve = get_workflow("plan_trips.approve_trip")
    trip = await add_row(runtime.engine, approve.subject, name="Sweden")

    run_id = await approve.start({"budget": 50}, subject=trip)
    run, _ = await wait_for_the_ask(runtime.engine, run_id)
    await answer_the_ask(runtime.engine, run_id, "request_changes", {}, note="Malmo")
    await wait_for_the_ask(runtime.engine, run_id, after=run.input_requested_at)
    await answer_the_ask(runtime.engine, run_id, "continue", {}, edits={"place": "Lund"})
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FAILED, "No seat to Lund.")
    read = {"budget": 50} | await get_times(runtime.engine, run_id)
    row = {"name": "Sweden", "place": None, "cost": None, "approval": None}
    oslo = {"place": "Oslo"}
    malmo = {"place": "Malmo"}
    assert await list_checkpoints(run_id, approve.kind) == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("step.draft", {"record": row, "answers": [oslo]}),
        ("step.draft.write", saved(oslo, "place")),
        *WRITTEN,
        ("step.hint", {"record": row | oslo, "answers": [{"cost": "50"}]}),
        ("step.hint.write", saved({"cost": "50"}, "cost")),
        *WRITTEN,
        (
            "step.review.read",
            {
                "record": row | oslo | {"cost": 50},
                "workflow": read | oslo | {"note": None, "cost": "50"},
                "now": ANY,
                "accounts": {},
            },
        ),
        *ASKED,
        "changes.requested",
        "changes.requested:propagate",
        ("step.draft", {"record": row | oslo | {"cost": 50}, "answers": [malmo]}),
        ("step.draft.write", saved(malmo, "place")),
        *WRITTEN,
        ("step.hint", None),
        ("step.hint.left_out", saved({}, "cost", left_out=["cost"])),
        *WRITTEN,
        *SKIPPED,
        (
            "step.review.read",
            {
                "record": row | malmo,
                "workflow": read | malmo | {"note": "Malmo", "cost": None},
                "now": ANY,
                "accounts": {},
            },
        ),
        *ASKED,
        ("step.review.write", saved({"place": "Lund"}, "approval", "place", by="op@example.com")),
        *WRITTEN,
        ("step.book", None),
        "run.failed",
        "run.failed:propagate",
        "notifications.run_failed",
        "notifications.send",
    ]


async def test_a_call_with_an_actor_and_repeat_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, box, inboxes, monkeypatch
):
    get_mail = create_autospec(
        MailClient.get_mail, side_effect=[{"body": "Pending"}, {"body": "Ready"}]
    )
    monkeypatch.setattr(MailClient, "get_mail", get_mail)
    reader = "pin-letter@example.com"

    _, sign_in, run = await read_letter(runtime, reader)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    read = {"folder": None, "archive": None} | await get_times(runtime.engine, run.id)
    row = {"mail_id": reader, "label_ids": [], "reader": reader, "body": None}
    pending = {"body": "Pending", "original_body": "Pending"}
    ready = {"body": "Ready", "original_body": "Ready"}
    assert await list_checkpoints(run.id, READ_LETTER) == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("step.read.actor", {"username": reader, "sign_ins": {"mailhost": sign_in}}),
        ("step.read", {"record": row, "answers": [pending]}),
        ("step.read.write", saved(pending, "body", is_ready=False)),
        *WRITTEN,
        # The phase of the wait, and the wait.
        "DBOS.setEvent",
        "DBOS.setEvent",
        "DBOS.sleep",
        ("step.read", {"record": row | {"body": "Pending"}, "answers": [ready]}),
        ("step.read.write", saved(ready, "body", is_ready=True)),
        *WRITTEN,
        ("step.file", {"record": row | {"body": "Ready"}, "answers": []}),
        ("step.file.write", saved({})),
        ("step.archive_letter.actor", None),
        *SKIPPED,
        *FINISHED,
    ]


async def test_a_call_with_once_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, postiz_api
):
    postiz_api.answers = [httpx.Response(201, json=CREATED_POSTS)]
    publish = get_workflow("publish-a-post-once")

    run_id = await publish.start(POSTED, subject=None)
    await (await get_dbos_client().retrieve_workflow_async(run_id)).get_result()

    posts = [
        {"post_id": "cm4post1", "integration": "li-1"},
        {"post_id": "cm4post2", "integration": "x-1"},
    ]
    read = POSTED | await get_times(runtime.engine, run_id)
    assert await list_checkpoints(run_id, publish.kind) == [
        "run.running",
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("step.publish", {"record": None, "answers": [{"posts": posts}]}),
        ("step.publish.write", saved({"posts": posts})),
        "run.finished",
    ]
    assert await DBOS.get_event_async(run_id, "step.publish.started", timeout_seconds=0) == "Postiz"


async def test_an_agent_with_a_github_sign_in_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, box, github_app, monkeypatch
):
    owner, sign_in = await sign_in_to(runtime, "github", "pin-tell@example.com")
    payload = {"claudeAiOauth": {"accessToken": "token"}}
    async with session_scope(runtime.engine):
        await connect_provider(AnthropicProvider, payload, provider_email=owner.username)
    tell = get_workflow("sum_sites.tell_repos")
    row = await add_row(runtime.engine, tell.subject, account=sign_in)
    accounts = AsyncMock(return_value=("acme",))
    monkeypatch.setattr(GitHubAppClient, "list_installation_accounts", accounts)
    box.run_agent = answering({"told": "One repository"}, agent="sum_sites.tell")
    answering_scripts(box)

    run_id = await tell.start({}, subject=row, account_id=owner.id)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    read = await get_times(runtime.engine, run_id)
    record = {"account": sign_in}
    told = {"told": "One repository"}
    assert await list_checkpoints(run_id, tell.kind) == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("step.tell.read", {"record": record, "workflow": read, "now": ANY}),
        # The body calls the agent, so the token that the agent gets has its own checkpoint.
        (
            "step.tell.github",
            SandboxSecret(
                name="github",
                secret_id=sign_in,
                resources=("acme",),
                host=service_registry.get("github").host,
                access="read",
            ),
        ),
        ("step.tell", told),
        ("step.tell.write", saved(told)),
        ("step.after", {"record": record, "answers": []}),
        ("step.after.write", saved({})),
        *FINISHED,
    ]


async def test_what_a_run_reads_and_lists_around_its_steps_keeps_its_order(
    runtime, box, scout, monkeypatch
):
    answering_scripts(box)
    check = get_workflow("check_codes.check_code")
    code = await add_row(runtime.engine, check.subject, repo="acme/pin")
    get_head = AsyncMock(return_value="a1b2c3")
    monkeypatch.setattr("druks.services.github.client.get_public_head_commit", get_head)

    run_id = await check.start({}, subject=code)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    read = await get_times(runtime.engine, run_id)
    start = {
        "workflow": "check_codes.note_code",
        "release": get_definitions().release_id,
        "row": code.id,
        "key": "acme/pin",
        "inputs": {},
        "account": None,
        "label": "note_code",
    }
    assert await list_checkpoints(run_id, check.kind) == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("run.agent", scout.id),
        "DBOS.setEvent",
        ("run.repository", {"repo": "acme/pin", "commit": "a1b2c3", "covered": False}),
        ("step.check", {"record": {"repo": "acme/pin"}, "answers": []}),
        ("step.check.write", saved({})),
        ("run.version", None),
        ("run.listeners", [start]),
        "check_codes.note_code.can_use_app",
        "check_codes.note_code.join_waiting",
        "check_codes.note_code",
        *FINISHED,
    ]
    [noted] = await list_ended_runs(runtime, "check_codes.note_code", code)
    assert noted.state == RunState.FINISHED


async def test_an_event_run_of_an_agent_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, scout, turns
):
    run = await review_push(runtime, "late")

    assert (run.state, run.failure) == (RunState.FAILED, "The check came late.")
    read = {"repo": "late"} | await get_times(runtime.engine, run.id)
    report = {"report": "late passed."}
    assert await list_checkpoints(run.id, "review-a-push") == [
        "run.running",
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("run.agent", scout.id),
        "DBOS.setEvent",
        "chat.start_workflow_conversation",
        "report",
        ("step.check", None),
        *SKIPPED,
        "report",
        ("step.summarize", {"record": None, "answers": [report]}),
        ("step.summarize.write", saved(report)),
        "report",
        ("step.warn", None),
        "run.failed",
        "chat.report_failure",
        "notifications.run_failed",
        "notifications.send",
    ]


async def test_a_tick_and_its_run_keep_the_name_and_the_answer_of_each_checkpoint(
    runtime, box, monkeypatch
):
    answering_scripts(box)
    workflow = get_workflow("review_sites.review_site")
    site = await add_row(runtime.engine, workflow.subject, repo="acme/pin")
    get_head = AsyncMock(return_value="a1b2c3")
    monkeypatch.setattr("druks.services.github.client.get_public_head_commit", get_head)
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)

    async def fire() -> list:
        tick_id = await trigger_schedule(workflow.kind)
        await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
        # Another test can leave a row in the table.
        [_, (name, listed), *rest] = await list_checkpoints(tick_id, workflow.kind)
        listed = {
            part: [row for row in rows if "acme/pin" in row.values()]
            for part, rows in listed.items()
        }
        return [(name, listed), *rest]

    first = await fire()
    [run] = await list_ended_runs(runtime, workflow.kind, site)
    second = await fire()

    start = {
        "workflow": workflow.kind,
        "release": get_definitions().release_id,
        "row": site.id,
        "key": "acme/pin",
        "inputs": {},
        "account": default.id,
        "label": f"review_site on row {site.id}",
        "name": "acme/pin",
    }
    unchanged = {"id": site.id, "key": "acme/pin", "version": "a1b2c3"}
    assert first[0] == ("schedule.tick", {"starts": [start], "empty_needs": [], "up_to_date": []})
    assert first[-4:] == [
        ("can_use_app", True),
        ("join_waiting", None),
        workflow.kind,
        "DBOS.setEvent",
    ]
    assert second[0] == (
        "schedule.tick",
        {"starts": [], "empty_needs": [], "up_to_date": [unchanged]},
    )
    assert second[-1] == "DBOS.setEvent"
    read = await get_times(runtime.engine, run.id)
    assert await list_checkpoints(run.id, workflow.kind) == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        ("run.repository", {"repo": "acme/pin", "commit": "a1b2c3", "covered": False}),
        ("step.read", {"record": {"repo": "acme/pin"}, "answers": []}),
        ("step.read.write", saved({})),
        ("run.version", None),
        *FINISHED,
    ]


async def test_a_timer_keeps_the_name_and_the_answer_of_each_checkpoint(runtime, box):
    answering_scripts(box)
    contender = await add_row(runtime.engine, get_workflow(REMIND).subject, repo="pin/timer")
    due = get_time_ahead(3)
    async with asgi_client(admin_api()) as client:
        path = f"/api/apps/watch_contenders/actions/records/contender/{contender.id}/edit"
        await client.patch(path, json={"due": due.isoformat()})
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)

    await run_the_timer(REMIND, contender.id, due)

    timer_id = f"druks.manifest_timer:{REMIND}:{contender.id}:{due.isoformat()}"
    start = {
        "workflow": REMIND,
        "release": get_definitions().release_id,
        "row": contender.id,
        "key": "pin/timer",
        "inputs": {},
        "account": default.id,
        "label": f"remind_contender on row {contender.id}",
    }
    assert await list_checkpoints(timer_id, REMIND) == [
        ("schedule.time", [start]),
        ("can_use_app", True),
        ("join_waiting", None),
        REMIND,
    ]
    timer = await DBOS.retrieve_workflow_async(timer_id)
    assert (await timer.get_status()).name == "druks.manifest_timer"
    [run] = await list_ended_runs(runtime, REMIND, contender)
    assert run.state == RunState.FINISHED


async def test_a_watcher_keeps_the_name_and_the_answer_of_each_checkpoint(
    runtime, box, inboxes, monkeypatch
):
    ana, sign_in = await list_two_mails(runtime, monkeypatch, "pin-bills@example.com", "file_bills")

    tick_id = await trigger_schedule(LIST)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()

    # An earlier test can leave a sign-in, which the tick polls too.
    [_, (name, polled), *_] = await list_checkpoints(tick_id, LIST)
    subject = {"app": "core", "type": "connection", "id": sign_in}
    assert name == "watcher.tick"
    assert {"subject": subject, "subject_key": sign_in, "account_id": ana.id} in polled
    async with get_session(runtime.engine) as session:
        [run] = await Run.list_for_subject(
            session, "core", Connection.subject_type, sign_in, kind=LIST
        )
    await wait_for_the_end(runtime.engine, run.id)

    def starts(mail_id, title):
        item = f"{sign_in}/{mail_id}"
        return {
            "workflow": "file_bills.file_mail",
            "release": get_definitions().release_id,
            "row": item,
            "key": title,
            "inputs": {"account": sign_in},
            "account": ana.id,
            "label": f"file_mail on row {item}",
        }

    recorded = await get_dbos_client().list_workflow_steps_async(run.id)
    rows = [
        step["output"] for step in recorded if step["function_name"] == "mailhost.mail_listed.rows"
    ]
    assert rows == [[starts("m1", "First bill")], [starts("m2", "m2")]]
    mails = [
        {"mail_id": "m1", "sender": "a@example.com", "topic": "First bill"},
        {"mail_id": "m2", "sender": "a@example.com", "topic": ""},
    ]
    published = [
        "mailhost.mail_listed.rows",
        "file_bills.file_mail.can_use_app",
        "file_bills.file_mail",
    ]
    assert await list_checkpoints(run.id, LIST) == [
        *STARTED,
        ("watcher.read", {"secret_id": sign_in, "position": None, "run_id": None}),
        ("watcher.run", {"position": "42", "events": mails}),
        ("watcher.save", True),
        *published * 2,
        *FINISHED,
    ]


async def test_only_the_steps_that_read_or_start_get_more_attempts(runtime):
    retries = {}
    for kind in ("plan_trips.plan_trip", "review_sites.review_site", REMIND, LIST):
        for each in vars(get_workflow(kind)).values():
            method = getattr(each, "__wrapped__", None)
            if getattr(method, "_durable_step", False) and method._step_retries:
                retries[each.__name__] = method._step_retries

    assert retries == {
        "run.repository": 4,
        "run.listeners": 4,
        "schedule.time": 4,
        "watcher.run": 2,
    }


@pytest.mark.parametrize(
    ("name", "unread"),
    [
        ("prepare", "cost, currency, later, place, rating, seen, summary, tip, title"),
        ("price", "cost, currency, later, place, rating, seen, summary, tip"),
        ("describe", "later, place, rating, seen, summary, tip"),
        ("suggest", "later, place, rating, seen, tip"),
        ("rate", "later, rating, seen"),
        ("visit", "later, seen"),
        ("warn", "later"),
        ("tell", "later"),
    ],
)
async def test_check_step_lets_a_step_read_only_what_the_steps_before_it_give(
    runtime, name, unread
):
    """``price`` and ``describe`` give the outputs of a Step file, and ``rate`` and ``visit``
    those of a called Workflow file."""
    inputs = ["budget", "stops"]
    outputs = ["title", "cost", "currency", "summary", "place", "tip", "rating", "seen", "later"]

    with pytest.raises(StepCheckError) as refused:
        await check_step(
            f"plan_trip.{name}",
            {"workflow": dict.fromkeys([*inputs, *outputs], "x")},
            file="plan-trips.yaml",
        )

    assert str(refused.value) == (
        "The workflow 'plan_trips.plan_trip' has no input and no output before the step "
        f"'{name}' named {unread}. Name only these in the 'workflow' of the sample."
    )


def list_logged(caplog) -> list[str]:
    """What the manifest files logged. DBOS logs too when a step of its own runs again."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("druks.manifests.")
    ]


async def read_arguments(run_id) -> tuple:
    """What DBOS holds of the start of a run: its subject and its inputs, with the marks of
    Druks."""
    [status] = await get_dbos_client().list_workflows_async(workflow_ids=[run_id])
    return status.input["args"]


async def read_names_and_answers(run_id) -> list:
    """Each checkpoint of a run in its order: one that gave an answer as its name and the
    answer, and each other one as its name."""
    listed = []
    for recorded in await get_dbos_client().list_workflow_steps_async(run_id):
        name, answer = recorded["function_name"], recorded["output"]
        listed.append((name, answer) if name.endswith(".rows") else name)
    return listed


def get_desk_start(name, row=None, /, **more):
    """The start of the workflow ``name`` of ``run_desks``, as a checkpoint holds it. Its
    keys have this order."""
    return {
        "workflow": f"run_desks.{name}",
        "release": get_definitions().release_id,
        "row": row.id if row else None,
        "key": row.key if row else None,
        "inputs": {},
        "account": None,
        "label": f"{name} on row {row.id}" if row else name,
    } | more


def show_order(starts):
    """``starts`` with the order of the keys of each, which a dict that is equal can lack."""
    return [list(start.items()) for start in starts]


async def add_desk(runtime, code, **fields):
    model = get_workflow("run_desks.set_desk").subject
    return await add_row(runtime.engine, model, code=code, **fields)


async def add_part(runtime, number, desk):
    """Add a Part that names ``desk`` and is in its list."""
    model = get_workflow("run_desks.count_part").subject
    return await add_row(runtime.engine, model, number=number, desk=desk.id, _desk_id=desk.id)


async def call_desks(account, method, path, body=None) -> httpx.Response:
    """Call an action of ``run_desks`` as ``account``."""
    token = current_account_id.set(account.id)
    try:
        async with asgi_client(admin_api()) as client:
            return await client.request(method, f"/api/apps/run_desks/actions/{path}", json=body)
    finally:
        current_account_id.reset(token)


async def add_person(runtime, username):
    async with session_scope(runtime.engine) as session:
        return await Account.get_or_create(session, username)


async def list_starts_of(runtime, kind, before) -> list:
    """The arguments of each new run of the workflow ``kind`` of ``run_desks``, in the order
    of the starts."""
    runs = await list_new_runs(runtime, f"run_desks.{kind}", before)
    return [await read_arguments(run.id) for run in runs]


async def publish_in_a_run(runtime, name, *, account=None, **facts):
    """Publish an event in the body of a run, and give the checkpoints of the run."""
    run_id = await runtime.publisher.start(
        subject=None, account_id=account and account.id, name=name, facts=facts
    )
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    return await read_names_and_answers(run_id)


NO_NUMBER = (
    "{0}int: Input should be a valid integer, unable to parse string as an integer; "
    "{0}float: Input should be a valid number, unable to parse string as a number"
)
ONE = {"total": 1}
COUNTED = [
    ("step.count", {"record": ANY, "answers": [ONE]}),
    ("step.count.write", saved(ONE)),
]
NOT_STARTED = ["workflow.not_started", "workflow.not_started:propagate"]


def started_in_a_body(name, *, is_joinable=True):
    """What the start of a run of ``run_desks`` records in the body that starts it."""
    kind = f"run_desks.{name}"
    return [f"{kind}.can_use_app", *([f"{kind}.join_waiting"] if is_joinable else []), kind]


async def test_a_start_of_a_person_and_what_its_input_and_its_step_start(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "start", note="Old")
    part = await add_part(runtime, 11, desk)
    before = await list_run_ids(runtime, "run_desks.count_part")

    answer = await call_desks(
        ana, "POST", f"records/desk/{desk.id}/workflows/set_desk/start", {"note": "New"}
    )

    assert (answer.status_code, answer.json()) == (
        202,
        {"id": ANY, "message": "“Set desk” started for “start”."},
    )
    run_id = answer.json()["id"]
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure, run.account_id) == (RunState.FINISHED, None, ana.id)
    marks = {"__account_id__": ana.id, "__release__": get_definitions().release_id}
    assert await read_arguments(run_id) == (desk.identity, {"note": "New", "helper": None} | marks)
    read = {"note": "New", "helper": None} | await get_times(runtime.engine, run_id)
    # A change lists what it refuses first, and never the workflow of the run that made it.
    changed = [
        get_desk_start("bill_part", part, reason="empty needs desk.due"),
        get_desk_start("count_part", part),
    ]
    size = {"size": 7}
    checkpoints = await list_checkpoints(run_id, "run_desks.set_desk")
    # The second start joins the run of the first one when that run still waits.
    counting = [each for each in checkpoints if each == "run_desks.count_part"]
    assert checkpoints == [
        *STARTED,
        ("run.values", {"values": read, "written": ["note"], "starts": changed}),
        *WRITTEN,
        *started_in_a_body("count_part"),
        *NOT_STARTED,
        ("step.set", {"record": ANY, "answers": [size]}),
        ("step.set.write", saved(size, "size", starts=changed)),
        *WRITTEN,
        *started_in_a_body("count_part")[:2],
        *counting[1:],
        *NOT_STARTED,
        *FINISHED,
    ]
    answers = dict(each for each in checkpoints if type(each) is tuple)
    for name in ("run.values", "step.set.write"):
        assert show_order(answers[name]["starts"]) == show_order(changed)
    # The feed of the run holds each line, and the run is on its own row.
    line = f"bill_part on row {part.id}: empty needs desk.due"
    assert await list_feed_lines(runtime, "workflow.not_started", desk) == [line, line]
    assert await list_feed_lines(runtime, "workflow.not_started", part) == []
    counted = await list_starts_of(runtime, "count_part", before)
    assert counted == [(part.identity, marks)] * len(counting)


async def test_the_end_of_a_run_lists_each_workflow_that_follows_it(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "end", size=7)
    before = await list_run_ids(runtime, "run_desks.rate_desk")
    close = get_workflow("run_desks.close_desk")

    run_id = await close.start({"size": 7}, subject=desk, account_id=ana.id)
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    wrong_number = NO_NUMBER.format("color.")
    red = {"inputs": {"color": "red"}}
    # The order is that of the names. An input that is a field of the record takes nothing.
    ended = [
        get_desk_start("price_desk", desk, label="price_desk", reason="empty needs due"),
        get_desk_start("rate_desk", desk, **red, label="rate_desk"),
        get_desk_start("sum_up_desks", **red, reason=wrong_number),
    ]
    checkpoints = await list_checkpoints(run_id, close.kind)
    assert checkpoints[-9:] == [
        ("run.listeners", ended),
        *started_in_a_body("rate_desk", is_joinable=False),
        *NOT_STARTED * 2,
        *FINISHED,
    ]
    assert show_order(checkpoints[-9][1]) == show_order(ended)
    assert await list_feed_lines(runtime, "workflow.not_started", desk) == [
        "price_desk: empty needs due",
        f"sum_up_desks: {wrong_number}",
    ]
    assert await list_starts_of(runtime, "rate_desk", before) == [
        (
            desk.identity,
            {
                "size": None,
                "color": "red",
                "__account_id__": ana.id,
                "__release__": get_definitions().release_id,
            },
        )
    ]


async def test_a_start_that_druks_refuses_to_a_person_is_a_422_and_starts_nothing(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "refused")
    before = await list_run_ids(runtime, "run_desks.set_desk")
    path = f"records/desk/{desk.id}/workflows/set_desk/start"

    empty = await call_desks(ana, "POST", path, {})
    nobody = await call_desks(
        ana, "POST", path, {"note": "New", "helper": "nobody-desks@example.com"}
    )

    [issue] = empty.json()["detail"]
    assert (empty.status_code, issue["msg"]) == (422, "“Set desk” needs the Note of the Desk.")
    assert issue["edit"]["arguments"] == {"row_id": str(desk.id), "edit": "1"}
    assert (nobody.status_code, nobody.json()["detail"]) == (
        422,
        "'helper' gives the username 'nobody-desks@example.com', and no user of Druks has it. Give "
        "the username of a user who can use the app.",
    )
    assert await list_run_ids(runtime, "run_desks.set_desk") == before


async def test_an_add_starts_its_workflows_and_then_what_the_change_of_its_owner_starts(
    runtime, box
):
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "owner", note="Ready")
    part = await add_part(runtime, 21, desk)

    answer = await call_desks(ana, "POST", "records/part/add", {"number": 22, "desk": "owner"})

    assert answer.status_code == 201
    added = answer.json()
    # The change of the desk starts no workflow on the new part.
    assert added == {
        "id": ANY,
        "key": "22",
        "message": "**22** added.",
        "started": [
            {"workflow": "place_part", "run": ANY},
            {"workflow": "set_desk", "run": ANY},
            {"workflow": "count_part", "run": ANY},
        ],
        "not_started": [
            {"workflow": "check_part", "row": added["id"], "needs": ["desk.due"]},
            {"workflow": "bill_part", "row": part.id, "needs": ["desk.due"]},
        ],
    }
    marks = {"__account_id__": ana.id, "__release__": get_definitions().release_id}
    new_part = {"app": "run_desks", "type": "part", "id": added["id"]}
    arguments = [
        (new_part, {"desk": "owner", "helper": None} | marks),
        (desk.identity, {"note": None, "helper": None} | marks),
        (part.identity, marks),
    ]
    for entry, expected in zip(added["started"], arguments, strict=True):
        run = await wait_for_the_end(runtime.engine, entry["run"])
        assert (run.state, run.kind) == (RunState.FINISHED, f"run_desks.{entry['workflow']}")
        assert await read_arguments(entry["run"]) == expected
    place_id = added["started"][0]["run"]
    read = {"desk": "owner", "helper": None} | await get_times(runtime.engine, place_id)
    assert await list_checkpoints(place_id, "run_desks.place_part") == [
        *STARTED,
        ("run.values", {"values": read, "written": [], "starts": []}),
        *COUNTED,
        *FINISHED,
    ]


async def test_an_add_with_a_value_that_no_start_takes_adds_nothing(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    before = await list_run_ids(runtime, "run_desks.place_part")

    refused = await call_desks(
        ana, "POST", "records/part/add", {"number": 31, "helper": "nobody-desks@example.com"}
    )

    assert (refused.status_code, refused.json()["detail"]) == (
        422,
        "'helper' gives the username 'nobody-desks@example.com', and no user of Druks has it. Give "
        "the username of a user who can use the app.",
    )
    assert await list_run_ids(runtime, "run_desks.place_part") == before
    listed = await call_desks(ana, "GET", "records/part?key=31")
    assert listed.json()["rows"] == []


async def test_an_edit_and_a_remove_start_what_the_change_starts_with_no_input(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "edited")
    part, removed_part = [await add_part(runtime, number, desk) for number in (41, 42)]

    edited = await call_desks(ana, "PATCH", f"records/desk/{desk.id}/edit", {"note": "Edited"})
    for entry in edited.json()["started"]:
        await wait_for_the_end(runtime.engine, entry["run"])
    removed = await call_desks(ana, "DELETE", f"records/part/{removed_part.id}")

    def lists(*parts):
        return {
            "started": [
                {"workflow": "set_desk", "run": ANY},
                *[{"workflow": "count_part", "run": ANY} for _ in parts],
            ],
            "not_started": [
                {"workflow": "bill_part", "row": each.id, "needs": ["desk.due"]} for each in parts
            ],
        }

    both = lists(part, removed_part)
    assert edited.json() == {"id": desk.id, "message": "**edited** saved.", **both}
    assert removed.json() == {"message": "**42** removed.", **lists(part)}
    marks = {"__account_id__": ana.id, "__release__": get_definitions().release_id}
    for answer in (edited, removed):
        set_id, count_id = [entry["run"] for entry in answer.json()["started"]][:2]
        assert await read_arguments(set_id) == (
            desk.identity,
            {"note": None, "helper": None} | marks,
        )
        assert await read_arguments(count_id) == (part.identity, marks)
    # The answer of the action names each refusal, and no feed of a row does.
    assert await list_feed_lines(runtime, "workflow.not_started", part) == []


async def test_an_event_that_saves_a_row_lists_what_the_row_starts(runtime, box):
    ana = await add_person(runtime, "ana-desks@example.com")
    before = await list_run_ids(runtime, "run_desks.greet_desk")
    model = get_workflow("run_desks.set_desk").subject

    async def get_desk(code):
        async with get_session(runtime.engine) as session:
            return await session.scalar(select(model).where(model.__table__.c.code == code))

    # ``extra`` is no field of the event, and the start on a new row takes it all the same.
    added = await publish_in_a_run(
        runtime, "desk.saved", account=ana, code="saved", color="blue", extra="yes"
    )
    desk = await get_desk("saved")
    part = await add_part(runtime, 51, desk)
    changed = await publish_in_a_run(
        runtime, "desk.saved", account=ana, code="saved", note="Ready", color=None
    )
    same = await publish_in_a_run(runtime, "desk.saved", account=ana, code="saved", note="Ready")
    not_fitting = await publish_in_a_run(
        runtime, "desk.saved", account=ana, code="saved-too", note="Ready", color=["blue"]
    )
    other = await get_desk("saved-too")

    def rows_of(published, rows):
        started, (name, listed), *after = published
        assert (started, name, after.pop()) == ("run.running", "desk.saved.rows", "run.finished")
        return [show_order(listed) == show_order(rows), *after]

    # A new row lists in the order of the file.
    assert rows_of(
        added,
        [
            get_desk_start("greet_desk", desk, inputs={"color": "blue", "extra": "yes"}),
            get_desk_start("staff_desk", desk, reason="empty needs note"),
        ],
    ) == [
        True,
        *started_in_a_body("greet_desk", is_joinable=False),
        "manifest.not_started",
    ]
    # A change lists what it refuses first.
    assert rows_of(
        changed,
        [
            get_desk_start("bill_part", part, reason="empty needs desk.due"),
            get_desk_start("set_desk", desk),
            get_desk_start("count_part", part),
        ],
    ) == [
        True,
        *started_in_a_body("set_desk"),
        *started_in_a_body("count_part"),
        "manifest.not_started",
    ]
    assert rows_of(same, []) == [True]
    wrong_text = "color: Input should be a valid string"
    assert rows_of(
        not_fitting,
        [
            get_desk_start("greet_desk", other, inputs={"color": ["blue"]}, reason=wrong_text),
            get_desk_start("staff_desk", other),
        ],
    ) == [True, *started_in_a_body("staff_desk"), "manifest.not_started"]
    # The feed of the row of the start holds each line.
    feeds = [
        await list_feed_lines(runtime, "workflow.not_started", row) for row in (desk, part, other)
    ]
    assert feeds[0][0] == f"staff_desk on row {desk.id}: empty needs note"
    assert feeds[1][0] == f"bill_part on row {part.id}: empty needs desk.due"
    assert feeds[2][0] == f"greet_desk on row {other.id}: {wrong_text}"
    assert await list_starts_of(runtime, "greet_desk", before) == [
        (
            desk.identity,
            {
                "color": "blue",
                "extra": "yes",
                "__account_id__": ana.id,
                "__release__": get_definitions().release_id,
            },
        )
    ]


async def test_an_event_lists_a_start_for_each_workflow_that_takes_it(runtime, box, caplog):
    caplog.set_level(logging.INFO, logger="druks.manifests")
    ana = await add_person(runtime, "ana-desks@example.com")
    desk = await add_desk(runtime, "heard")
    part = await add_part(runtime, 61, desk)

    published = await publish_in_a_run(
        runtime, "desk.heard", account=ana,
        code="heard", color="blue", note="Ready", people=[7, "8"], part=61, is_open=True,
    )  # fmt: skip

    wrong_number = NO_NUMBER.format("color.")
    blue = {"inputs": {"color": "BLUE"}}
    # The order is that of the names of the workflows.
    rows = [
        get_desk_start("assign_desk", desk, **blue, actor="7"),
        get_desk_start("assign_desk", desk, **blue, actor="8"),
        # The run reads an input that is a field from the row.
        get_desk_start("hear_desk", desk, inputs={"color": "blue"}),
        get_desk_start("invoice_desk", desk, reason="empty needs due"),
        get_desk_start("judge_desk", inputs={"code": "heard"}),
        get_desk_start("log_desk", inputs={"color": "blue"}, reason=wrong_number),
        get_desk_start("move_part", part),
        get_desk_start("paint_desk", desk, reason=ANY),
    ]
    assert published == [
        "run.running",
        ("desk.heard.rows", rows),
        # A start with an ``actor`` outside a delivery ends before its first checkpoint.
        *started_in_a_body("hear_desk", is_joinable=False),
        *started_in_a_body("judge_desk", is_joinable=False),
        *started_in_a_body("move_part"),
        "manifest.not_started",
        "run.finished",
    ]
    assert show_order(published[1][1]) == show_order(rows)
    lines = await list_feed_lines(runtime, "workflow.not_started", desk)
    on_desk = f"desk on row {desk.id}: "
    no_delivery = (
        "No webhook delivered the event, so no service gives the id {} of 'actor'. Remove "
        "'actor' from the event."
    )
    assert lines == [
        f"assign_{on_desk}{no_delivery.format(7)}",
        f"assign_{on_desk}{no_delivery.format(8)}",
        f"invoice_{on_desk}empty needs due",
        ANY,
    ]
    assert lines[3].startswith(f"paint_{on_desk}") and "has no attribute" in lines[3]
    assert "\n" not in lines[3]
    assert list_logged(caplog) == [f"The event desk.heard did not start log_desk: {wrong_number}"]


async def test_a_delivery_starts_as_its_person_or_as_each_actor(runtime, box, caplog):
    caplog.set_level(logging.INFO, logger="druks.manifests")
    bo = await link_github_user(runtime, "bo-desks@example.com", "7001")
    cy = await link_github_user(runtime, "cy-desks@example.com", "7002")
    desk = await add_desk(runtime, "delivered")
    before = {
        name: await list_run_ids(runtime, f"run_desks.{name}")
        for name in ("hear_desk", "assign_desk", "judge_desk")
    }

    delivered = await deliver(
        "desk.heard", person="7001", code="delivered", color="blue", people=[7002, 7999],
        is_open=True,
    )  # fmt: skip

    assert delivered.status_code == 200
    on_desk = {"app": "run_desks", "type": "desk", "id": desk.id}
    assert await list_starts_of(runtime, "hear_desk", before["hear_desk"]) == [
        (
            on_desk,
            {
                "color": "blue",
                "note": None,
                "__account_id__": bo.id,
                "__release__": get_definitions().release_id,
            },
        )
    ]
    assert await list_starts_of(runtime, "assign_desk", before["assign_desk"]) == [
        (
            on_desk,
            {"color": "BLUE", "__account_id__": cy.id, "__release__": get_definitions().release_id},
        )
    ]
    assert await list_starts_of(runtime, "judge_desk", before["judge_desk"]) == [
        (
            None,
            {
                "code": "delivered",
                "__account_id__": bo.id,
                "__release__": get_definitions().release_id,
            },
        )
    ]
    lines = await list_feed_lines(runtime, "workflow.not_started", desk)
    assert [line.partition(":")[0] for line in lines] == [
        f"{name} on row {desk.id}" for name in ("assign_desk", "invoice_desk", "paint_desk")
    ]
    assert lines[0].partition(": ")[2] == (
        "No account has a sign-in to GitHub with the id 7999. Ask that person to sign in to "
        "GitHub in Druks."
    )
    # Druks says what it cannot read while it takes the event, and what it refuses after.
    assert [line.partition(":")[0] for line in list_logged(caplog)] == [
        "The event desk.heard did not start move_part",
        "The event desk.heard did not start log_desk",
    ]


async def test_an_event_that_a_workflow_cannot_read_starts_nothing_and_is_one_line(
    runtime, box, caplog
):
    caplog.set_level(logging.INFO, logger="druks.manifests")
    await add_desk(runtime, "unread")

    wrong = await publish_in_a_run(
        runtime, "desk.heard", code="unread", color=None, people=[1.5], part="x", is_open="maybe"
    )
    named = list_logged(caplog)
    caplog.clear()
    # An ``actor`` that gives nobody, and a key that names no row, start nothing.
    nobody = await publish_in_a_run(
        runtime, "desk.heard", code="no desk", people=[], part=None, is_open=False
    )

    assert [start["workflow"] for start in wrong[1][1]] == [
        "run_desks.hear_desk",
        "run_desks.invoice_desk",
        "run_desks.log_desk",
        "run_desks.paint_desk",
    ]
    assert named == [
        "The event desk.heard did not start assign_desk: 'actor' did not give an id or a list "
        "of ids.",
        "The event desk.heard did not start judge_desk: 'when' did not give true or false.",
        f"The event desk.heard did not start move_part: {NO_NUMBER.format('')}",
    ]
    assert [start["workflow"] for start in nobody[1][1]] == ["run_desks.log_desk"]
    assert list_logged(caplog) == []


async def test_an_event_of_a_sign_in_starts_only_the_workflows_on_a_sign_in(
    runtime, box, inboxes, caplog
):
    caplog.set_level(logging.INFO, logger="druks.manifests")
    _, sign_in = await sign_in_to(runtime, "mailhost", "ana-desks@example.com", ["mail.read"])
    async with session_scope(runtime.engine) as session:
        (await session.get(VaultSecret, sign_in)).apps = ["file_bills"]
    await add_desk(runtime, "signed")

    heard = await publish_in_a_run(runtime, "desk.heard", code="signed", people=[], sign_in=sign_in)
    # The sign-in allows another app only, so its event saves no row.
    unsaved = await publish_in_a_run(runtime, "desk.saved", code="signed-too", sign_in=sign_in)
    no_key = await publish_in_a_run(
        runtime, "mailhost.mail_listed", sender="a@example.com", topic="Bill", sign_in=sign_in
    )
    no_sign_in = await publish_in_a_run(runtime, "mailhost.mail_listed", mail_id="m9")

    for published in (heard, unsaved, no_key, no_sign_in):
        assert published[1][1] == []
    kinds = [
        f"run_desks.{name}"
        for name in (
            "assign_desk",
            "hear_desk",
            "invoice_desk",
            "judge_desk",
            "log_desk",
            "move_part",
            "paint_desk",
        )
    ]
    assert list_logged(caplog) == [
        *[
            f"The event desk.heard carries a sign-in. Druks skipped {kind} because other people "
            "can see its runs."
            for kind in kinds
        ],
        "The event mailhost.mail_listed did not start file_mail: it gives no key of an item.",
    ]


async def test_a_tick_names_a_row_with_an_empty_need_and_a_start_that_druks_refused(
    runtime, box, monkeypatch
):
    sweep = get_workflow("run_desks.sweep_desk")
    empty, ready = await add_desk(runtime, "no note"), await add_desk(runtime, "note", note="Yes")
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)

    async def fire(kind, *rows):
        tick_id = await trigger_schedule(kind)
        await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
        [_, (name, listed), *rest] = await list_checkpoints(tick_id, kind)
        event = await DBOS.get_event_async(tick_id, "rows", timeout_seconds=0)
        ids = {row.id for row in rows}
        # Another test can leave a row in the table.
        listed, event = (
            {
                part: [each for each in entries if (each.get("id") or each.get("row")) in ids]
                for part, entries in lists.items()
            }
            for lists in (listed, event)
        )
        assert name == "schedule.tick"
        return tick_id, listed, event, rest

    _, listed, event, rest = await fire(sweep.kind, empty, ready)

    start = get_desk_start("sweep_desk", ready, account=default.id, name="note")
    not_started = [{"id": empty.id, "key": "no note", "needs": ["note"]}]
    assert listed == {"starts": [start], "empty_needs": not_started, "up_to_date": []}
    assert show_order(listed["starts"]) == show_order([start])
    assert event == {
        "started": [{"id": ready.id, "key": "note", "run": ANY}],
        "empty_needs": not_started,
        "up_to_date": [],
    }
    assert rest[-4:] == [("can_use_app", True), ("join_waiting", None), sweep.kind, "DBOS.setEvent"]
    assert await list_feed_lines(runtime, "workflow.not_started", empty) == []
    [run] = await list_ended_runs(runtime, sweep.kind, ready)
    assert run.account_id == default.id
    assert await read_arguments(run.id) == (
        ready.identity,
        {"__account_id__": default.id, "__release__": get_definitions().release_id},
    )

    # A row of a person shows no login, and a refused start of it is a line of its feed.
    sort = get_workflow("sort_inboxes.sort_inbox")
    answering_scripts(box)
    ana, ana_sign_in = await sign_in_to(runtime, "linear", "ana-tick@example.com")
    bo, bo_sign_in = await sign_in_to(runtime, "linear", "bo-tick@example.com")
    ana_row = await add_row(runtime.engine, sort.subject, account=ana_sign_in)
    bo_row = await add_row(runtime.engine, sort.subject, account=bo_sign_in)

    async def can_use_workflow(self, workflow):
        return self.id != bo.id

    monkeypatch.setattr(Account, "can_use_workflow", can_use_workflow)

    _, listed, event, rest = await fire(sort.kind, ana_row, bo_row)

    starts = [
        {
            "workflow": sort.kind,
            "release": get_definitions().release_id,
            "row": row.id,
            "key": row.key,
            "inputs": {},
            "account": owner.id,
            "label": f"sort_inbox on row {row.id}",
            "name": f"row {row.id}",
        }
        for row, owner in ((ana_row, ana), (bo_row, bo))
    ]
    assert show_order(listed["starts"]) == show_order(starts)
    assert event["started"] == [{"id": ana_row.id, "key": f"row {ana_row.id}", "run": ANY}]
    assert rest[-3:] == [("can_use_app", False), "manifest.not_started", "DBOS.setEvent"]


async def test_a_cron_with_no_record_runs_as_the_default_account_with_no_check(runtime, box):
    async with get_session(runtime.engine) as session:
        default = await Account.get_default(session)

    run_id = await trigger_schedule("count-all-desks")
    run = await wait_for_the_end(runtime.engine, run_id)

    assert (run.state, run.failure, run.account_id) == (RunState.FINISHED, None, default.id)
    read = {"limit": None} | await get_times(runtime.engine, run_id)
    assert await list_checkpoints(run_id, "count-all-desks") == [
        "manifest.tick.release",
        ("can_use_app", True),
        *STARTED[:1],
        ("run.values", {"values": read, "written": [], "starts": []}),
        *COUNTED,
        *FINISHED[:1],
    ]


async def test_a_timer_starts_as_the_person_of_its_write_and_holds_why_it_did_not_start(
    runtime, box
):
    remind = get_workflow("run_desks.remind_desk")
    ana = await add_person(runtime, "ana-desks@example.com")
    due = get_time_ahead(4)

    async def run_timer(desk):
        path = f"records/desk/{desk.id}/edit"
        await call_desks(ana, "PATCH", path, {"due": due.isoformat()})
        await run_the_timer(remind.kind, desk.id, due)
        timer_id = f"druks.manifest_timer:{remind.kind}:{desk.id}:{due.isoformat()}"
        return await list_checkpoints(timer_id, remind.kind)

    ready = await add_desk(runtime, "timed", note="Yes")
    empty = await add_desk(runtime, "timed-empty")

    start = get_desk_start("remind_desk", ready, account=ana.id)
    checkpoints = await run_timer(ready)
    assert checkpoints == [
        ("schedule.time", [start]),
        ("can_use_app", True),
        ("join_waiting", None),
        remind.kind,
    ]
    assert show_order(checkpoints[0][1]) == show_order([start])
    [run] = await list_ended_runs(runtime, remind.kind, ready)
    assert await read_arguments(run.id) == (
        ready.identity,
        {"__account_id__": ana.id, "__release__": get_definitions().release_id},
    )

    refused = get_desk_start("remind_desk", empty, account=ana.id, reason="empty needs note")
    checkpoints = await run_timer(empty)
    assert checkpoints == [("schedule.time", [refused]), "manifest.not_started"]
    assert show_order(checkpoints[0][1]) == show_order([refused])
    assert await list_ended_runs(runtime, remind.kind, empty) == []
    feed = await list_feed_lines(runtime, "workflow.not_started", empty)
    assert feed[-1] == f"remind_desk on row {empty.id}: empty needs note"


async def test_a_watcher_goes_on_after_a_refused_account_and_stops_at_each_other_error(
    runtime, box, inboxes, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger="druks.manifests")
    accounts = {}
    for name in ("one", "two"):
        account, sign_in = await sign_in_to(
            runtime, "mailhost", f"{name}-watch@example.com", ["mail.read"]
        )
        async with session_scope(runtime.engine) as session:
            (await session.get(VaultSecret, sign_in)).apps = ["file_bills"]
        accounts[sign_in] = account
    asked = []

    def refuse(error):
        async def start(cls, input_, **kwargs):
            # What a start leaves out has the default of ``_start``.
            asked.append((input_, {name: each for name, each in kwargs.items() if each}))
            raise error

        monkeypatch.setattr(get_workflow(LIST), "_start", classmethod(start))

    refuse(PermissionDenied("not you"))
    tick_id = await trigger_schedule(LIST)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()

    [_, (name, polled)] = await list_checkpoints(tick_id, LIST)
    assert name == "watcher.tick"
    assert asked == [({}, start) for start in polled]
    expected = [
        [
            ("subject", {"app": "core", "type": "connection", "id": sign_in}),
            ("subject_key", sign_in),
            ("account_id", account.id),
        ]
        for sign_in, account in accounts.items()
    ]
    assert [each for each in show_order(polled) if each in expected] == expected
    line = f"The tick of {LIST} did not start a run: not you"
    assert list_logged(caplog) == [line] * len(polled)

    asked.clear()
    refuse(FatalError("too many runs"))
    tick_id = await trigger_schedule(LIST)
    with pytest.raises(FatalError, match="too many runs"):
        await (await DBOS.retrieve_workflow_async(tick_id)).get_result()
    assert len(asked) == 1


async def test_a_uses_step_holds_the_start_that_it_checked_and_fails_with_its_reason(runtime, box):
    call = get_workflow("run_desks.call_desk")
    sized = await add_desk(runtime, "sized", size=3)
    bare = await add_desk(runtime, "bare")

    def checks(size, **more):
        return {
            "workflow": "check-a-size",
            "release": get_definitions().release_id,
            "row": None,
            "key": None,
            "inputs": {"size": size},
            "account": None,
            "label": "check-a-size",
        } | more

    run_id = await call.start({}, subject=sized)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (RunState.FINISHED, None)
    checkpoints = await list_checkpoints(run_id, call.kind)
    assert checkpoints[3:] == [
        ("step.check.read", [checks(3)]),
        "check-a-size.can_use_app",
        "check-a-size",
        "DBOS.getResult",
        ("step.check.write", saved(ONE)),
        *FINISHED,
    ]
    assert show_order(checkpoints[3][1]) == show_order([checks(3)])
    [called_id] = await wait_for_the_calls(run_id, "check-a-size")
    assert await read_arguments(called_id) == (
        None,
        {
            "size": 3,
            "__account_id__": run.account_id,
            "__called__": True,
            "__unattended__": True,
            "__release__": get_definitions().release_id,
        },
    )

    run_id = await call.start({}, subject=bare)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'check' of the workflow '{call.kind}' did not start the workflow "
        "'check-a-size': empty needs size",
    )
    checkpoints = await list_checkpoints(run_id, call.kind)
    refused = checks(None, reason="empty needs size")
    assert checkpoints[3] == ("step.check.read", [refused])
    assert show_order(checkpoints[3][1]) == show_order([refused])
    assert "check-a-size" not in checkpoints


async def test_a_for_each_step_checks_each_start_in_its_pass_and_names_each_item(runtime, box):
    call = get_workflow("run_desks.call_sizes")
    desk = await add_desk(runtime, "sizes")

    run_id = await call.start({"sizes": ["3", "x", ""]}, subject=desk)
    run = await wait_for_the_end(runtime.engine, run_id)

    def checks(size, **more):
        return {
            "workflow": "check-a-size",
            "release": get_definitions().release_id,
            "row": None,
            "key": None,
            "inputs": {"size": size},
            "account": None,
            "label": "check-a-size",
        } | more

    wrong = NO_NUMBER.format("size.")
    checkpoints = await list_checkpoints(run_id, call.kind)
    listed = [checks("3"), checks("x"), checks("")]
    passed = [checks("3"), checks("x", reason=wrong), checks("", reason=wrong)]
    assert checkpoints[3:] == [
        ("step.check.read", listed),
        ("step.check.for_each", {"caller": run_id, "starts": passed}),
        "check-a-size.can_use_app",
        "check-a-size",
        "DBOS.getResult",
        "run.failed",
        "run.failed:propagate",
        "notifications.run_failed",
        "notifications.send",
    ]
    assert list(checkpoints[4][1]) == ["caller", "starts"]
    assert show_order(checkpoints[3][1]) == show_order(listed)
    assert show_order(checkpoints[4][1]["starts"]) == show_order(passed)
    failure = (
        f"The step 'check' of the workflow '{call.kind}' did not start the workflow "
        f"'check-a-size': {wrong}"
    )
    assert run.failure == f"size 'x': {failure}\nsize '': {failure}"


@pytest.mark.parametrize("error", [PermissionDenied, FatalError])
async def test_a_refusal_with_no_text_is_a_refusal_in_a_run_and_after_an_event(
    runtime, box, monkeypatch, error
):
    count = get_workflow("run_desks.count_part")
    desk = await add_desk(runtime, f"wordless {error.__name__}")
    part = await add_part(runtime, 71 if error is FatalError else 72, desk)

    async def refuse(cls, input_, **kwargs):
        raise error("")

    monkeypatch.setattr(count, "_start", classmethod(refuse))

    run_id = await get_workflow("run_desks.set_desk").start({"note": "New"}, subject=desk)
    run = await wait_for_the_end(runtime.engine, run_id)
    published = await publish_in_a_run(runtime, "desk.saved", code=desk.key, note="Newer")

    assert (run.state, run.failure) == (RunState.FINISHED, None)
    assert published[-2:] == ["manifest.not_started", "run.finished"]
    line = f"count_part on row {part.id}: "
    # The run told of both of its changes on its own row, and the event on the row of the start.
    assert (await list_feed_lines(runtime, "workflow.not_started", desk)).count(line) == 2
    assert line in await list_feed_lines(runtime, "workflow.not_started", part)


DIGEST = "digest-the-week"
SURVEY = "survey-the-week"
AUDIT = "audit-the-week"
ORDER = "order-an-audit"
ORDER_EACH = "order-audits"
# The event that starts the workflow AUDIT.
AUDIT_PUSH = {"repo": "acme/audit", "branch": "audit", "to_default_branch": False, "paths": []}
# DBOS runs a due time of a schedule once, so each tick of the scheduler takes its own.
due_years = count(2001)


@pytest_asyncio.fixture(loop_scope="module")
async def gather(runtime, box):
    """The script ``gather`` of the files of 'overlap'. A run works in it while the event
    that the fixture gives is clear. The event is set at first. After the test, the fixture
    stops each run of these files that goes on, so the next test meets no earlier run."""
    released = asyncio.Event()
    released.set()

    async def script(command, **kwargs):
        await released.wait()
        return printing({"summary": "Ready"})

    box.script = AsyncMock(side_effect=script)
    yield released
    released.set()
    async with session_scope(runtime.engine) as session:
        kinds = [DIGEST, SURVEY, AUDIT, ORDER, ORDER_EACH, REVIEW_WEEK]
        for run in await Run.list_active(session, kinds):
            await run.cancel(failure="The test ended.")


async def fire_due_tick(kind) -> str:
    """Fire the tick of the cron of ``kind`` for a due time that no tick took, as the
    scheduler does. Give the id of the tick."""
    year = next(due_years)
    [tick] = await asyncio.to_thread(
        DBOS.backfill_schedule,
        kind,
        datetime(year - 1, 12, 31, tzinfo=UTC),
        datetime(year, 1, 2, tzinfo=UTC),
    )
    return tick.get_workflow_id()


async def list_step_names(run_id) -> list[str]:
    """The name of each checkpoint of the run ``run_id``, in the order of the body."""
    recorded = await DBOS.list_workflow_steps_async(run_id, load_output=False)
    return [step["function_name"] for step in recorded]


async def test_a_replay_of_a_caller_keeps_the_decision_that_its_start_recorded(
    runtime, gather, monkeypatch
):
    audit = get_workflow(AUDIT)
    replace_parked = AsyncMock(wraps=audit._replace_parked)
    monkeypatch.setattr(audit, "_replace_parked", replace_parked)
    gather.clear()
    run_id = await get_workflow(ORDER).start(subject=None)
    [called_id] = await wait_for_the_calls(run_id, AUDIT)
    await wait_for_the_state(runtime.engine, called_id, RunState.RUNNING)

    # The called run works, so a second look at the rule would refuse the start.
    await replay(run_id)
    gather.set()
    await wait_for_the_ask(runtime.engine, called_id)
    # The called run waits at its question, so a second look would cancel it.
    await replay(run_id)
    await answer_the_ask(runtime.engine, called_id, "continue", {})

    called = await wait_for_the_end(runtime.engine, called_id)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert [(each.state, each.failure) for each in (called, run)] == [(RunState.FINISHED, None)] * 2
    assert replace_parked.await_count == 1


async def test_a_tick_cancels_the_run_that_waits_and_its_replay_cancels_no_newer_run(
    runtime, gather
):
    earlier_id = await fire_due_tick(DIGEST)
    await wait_for_the_ask(runtime.engine, earlier_id)

    tick_id = await fire_due_tick(DIGEST)

    await wait_for_the_ask(runtime.engine, tick_id)
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert (earlier.state, earlier.failure, earlier.input_gate, earlier.input_request) == (
        RunState.CANCELLED,
        "A newer run replaced this run.",
        None,
        None,
    )
    # A start by a person can overlap, so its run waits beside the run of the tick.
    newer_id = await get_workflow(DIGEST).start(subject=None)
    await wait_for_the_ask(runtime.engine, newer_id)
    await replay(tick_id)
    await wait_for_the_ask(runtime.engine, tick_id)
    await answer_the_ask(runtime.engine, tick_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, tick_id)).state == RunState.FINISHED
    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, newer_id)).state == RunState.PARKED


async def test_a_start_that_needs_a_confirmation_leaves_the_question_and_the_next_start_cancels_it(
    runtime, gather
):
    audit = get_workflow(AUDIT)
    earlier_id = await audit.start(subject=None)
    parked, _ = await wait_for_the_ask(runtime.engine, earlier_id)
    async with session_scope(runtime.engine) as session:
        person = await Account.get_default(session)
        conversation = await Conversation.create(session, account_id=person.id)

    # The agent of a chat starts nothing before its person confirms.
    token = current_conversation_id.set(conversation.id)
    try:
        with pytest.raises(StartConfirmationRequired):
            await audit.start(subject=None)
    finally:
        current_conversation_id.reset(token)

    waiting, _ = await wait_for_the_ask(runtime.engine, earlier_id)
    assert waiting.input_requested_at == parked.input_requested_at
    # No start holds the answer of the question.
    assert not await get_client().exists(waiting.answer_claim)
    newer_id = await audit.start(subject=None)
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert newer_id != earlier_id
    assert (earlier.state, earlier.failure) == (RunState.CANCELLED, REPLACED_FAILURE)


async def take_the_answer(runtime, monkeypatch, run_id):
    """Answer the question of the run ``run_id`` and hold the answer on its way: the round
    took it, and the run still waits. Give the call that delivers it to the run."""
    sends = []

    async def hold(*args, **kwargs):
        sends.append((args, kwargs))

    with monkeypatch.context() as on_its_way:
        on_its_way.setattr(DBOS, "send_async", hold)
        await answer_the_ask(runtime.engine, run_id, "continue", {})
    [(args, kwargs)] = sends
    return partial(DBOS.send_async, *args, **kwargs)


async def test_a_start_is_refused_once_the_run_that_waits_took_its_answer(
    runtime, gather, monkeypatch
):
    audit = get_workflow(AUDIT)
    earlier_id = await audit.start(subject=None)
    await wait_for_the_ask(runtime.engine, earlier_id)
    run_ids = await list_run_ids(runtime, AUDIT)
    deliver_answer = await take_the_answer(runtime, monkeypatch, earlier_id)

    with pytest.raises(RunOverlapError) as refusal:
        await audit.start(subject=None)

    assert refusal.value.run_id == earlier_id
    assert await list_run_ids(runtime, AUDIT) == run_ids
    await deliver_answer()
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert (earlier.state, earlier.failure) == (RunState.FINISHED, None)


async def queue_run(runtime, kind, account_id) -> str:
    """Put a run of ``kind`` for the account in a queue that no worker reads, so the run
    stays queued. Give its id."""
    run_id = str(uuid4())
    options = {"workflow_name": kind, "queue_name": "no-worker", "workflow_id": run_id}
    async with session_scope(runtime.engine) as session:
        await enqueue_in_transaction(session, options, None, {})
        await Run.create_row(
            session, workflow_id=run_id, kind=kind, account_id=account_id, input={}
        )
    return run_id


async def list_workflow_ids(kind) -> set[str]:
    """The id of each run of ``kind`` that DBOS holds, in a queue or out of it."""
    return {each.workflow_id for each in await DBOS.list_workflows_async(name=kind)}


@pytest.mark.parametrize("state", [RunState.SCHEDULED, RunState.RUNNING])
async def test_a_start_is_refused_while_a_run_of_its_workflow_of_any_account_is_queued_or_works(
    runtime, gather, monkeypatch, state
):
    monkeypatch.setattr(get_settings().urls, "endpoint", "https://druks.example")
    gather.clear()
    async with session_scope(runtime.engine) as session:
        auditor = await Account.get_or_create(session, "auditor@example.com")
    # A run of another workflow that works holds back no start.
    survey_id = await get_workflow(SURVEY).start(subject=None)
    await wait_for_the_state(runtime.engine, survey_id, RunState.RUNNING)
    if state == RunState.SCHEDULED:
        earlier_id = await queue_run(runtime, AUDIT, auditor.id)
    else:
        earlier_id = await get_workflow(AUDIT).start(subject=None, account_id=auditor.id)
    await wait_for_the_state(runtime.engine, earlier_id, state)
    held = (await list_run_ids(runtime, AUDIT), await list_workflow_ids(AUDIT))
    path = f"/api/workflows/{AUDIT}/start"

    async with asgi_client(admin_api()) as client:
        refused = await client.post(path)
        left = (await list_run_ids(runtime, AUDIT), await list_workflow_ids(AUDIT))
        await stop_run(earlier_id)
        started = await client.post(path)

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "An earlier run of the workflow has not finished: "
        f"https://druks.example/runs/{earlier_id}. Wait for that run, or stop it. Then start "
        "the workflow again."
    )
    assert left == held
    assert started.status_code == 202
    assert started.json()["id"] not in held[0]


async def test_two_starts_by_the_route_at_the_same_time_start_one_run(runtime, gather):
    gather.clear()
    run_ids = await list_run_ids(runtime, AUDIT)
    path = f"/api/workflows/{AUDIT}/start"

    async with asgi_client(admin_api()) as client:
        answers = await asyncio.gather(client.post(path), client.post(path))

    assert sorted(answer.status_code for answer in answers) == [202, 422]
    [started] = [answer.json()["id"] for answer in answers if answer.status_code == 202]
    assert await list_run_ids(runtime, AUDIT) - run_ids == {started}


async def wait_for_the_skip(tick_ids) -> tuple[str, str]:
    """The tick of ``tick_ids`` that started nothing, and the earlier run that its event
    names."""
    async with asyncio.timeout(15):
        while True:
            for tick_id in tick_ids:
                earlier_id = await DBOS.get_event_async(
                    tick_id, EARLIER_RUN_EVENT, timeout_seconds=0
                )
                if earlier_id:
                    return tick_id, earlier_id
            await asyncio.sleep(0.1)


async def test_two_ticks_at_the_same_time_start_one_run(runtime, gather):
    gather.clear()
    run_ids = await list_run_ids(runtime, DIGEST)

    tick_ids = await asyncio.gather(fire_due_tick(DIGEST), fire_due_tick(DIGEST))

    skipped_id, earlier_id = await wait_for_the_skip(tick_ids)
    [started_id] = set(tick_ids) - {skipped_id}
    assert earlier_id == started_id
    assert await list_run_ids(runtime, DIGEST) - run_ids == {started_id}


async def test_a_refused_tick_gives_back_the_question_that_it_took(runtime, gather, monkeypatch):
    digest = get_workflow(DIGEST)
    answered_id = await digest.start(subject=None)
    await wait_for_the_ask(runtime.engine, answered_id)
    waiting_id = await digest.start(subject=None)
    await wait_for_the_ask(runtime.engine, waiting_id)
    deliver_answer = await take_the_answer(runtime, monkeypatch, answered_id)

    tick_id = await fire_due_tick(DIGEST)

    _, earlier_id = await wait_for_the_skip([tick_id])
    assert earlier_id == answered_id
    # The tick took the answer of the other question before it met the run that goes on.
    await answer_the_ask(runtime.engine, waiting_id, "continue", {})
    await deliver_answer()
    runs = [await wait_for_the_end(runtime.engine, run_id) for run_id in (answered_id, waiting_id)]
    assert [(run.state, run.failure) for run in runs] == [(RunState.FINISHED, None)] * 2


async def test_two_callers_at_the_same_time_start_one_called_run(runtime, gather):
    gather.clear()
    run_ids = await list_run_ids(runtime, AUDIT)
    order = get_workflow(ORDER)

    caller_ids = await asyncio.gather(order.start(subject=None), order.start(subject=None))

    # The refused caller ends at once. The other one waits for the run that it called.
    waits = [asyncio.create_task(wait_for_the_end(runtime.engine, each)) for each in caller_ids]
    ended, going = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    for wait in going:
        wait.cancel()
    refused = ended.pop().result()
    [waiting_id] = set(caller_ids) - {refused.id}
    [called_id] = await wait_for_the_calls(waiting_id, AUDIT)
    assert (refused.state, refused.failure) == (
        RunState.FAILED,
        f"The step 'order' of the workflow '{ORDER}' did not start the workflow '{AUDIT}': An "
        f"earlier run of the workflow has not finished: {called_id}. Wait for that run, or stop "
        "it. Then start the workflow again.",
    )
    assert await list_run_ids(runtime, AUDIT) - run_ids == {called_id}


async def test_a_delivery_is_refused_while_the_run_of_an_earlier_one_works(runtime, gather):
    gather.clear()
    held = await list_run_ids(runtime, AUDIT)

    await deliver("site.pushed", **AUDIT_PUSH)
    [earlier_id] = await list_run_ids(runtime, AUDIT) - held
    await wait_for_the_state(runtime.engine, earlier_id, RunState.RUNNING)
    await deliver("site.pushed", **AUDIT_PUSH)

    assert await list_run_ids(runtime, AUDIT) == held | {earlier_id}


async def test_a_delivery_replaces_the_run_that_waits_only_when_it_commits(runtime, gather):
    earlier_id = await get_workflow(AUDIT).start(subject=None)
    parked, _ = await wait_for_the_ask(runtime.engine, earlier_id)
    held = await list_run_ids(runtime, AUDIT)

    with pytest.raises(RuntimeError, match="down"):
        await deliver("site.pushed", fail="error", **AUDIT_PUSH)
    await wait_for_signals()
    waiting, _ = await wait_for_the_ask(runtime.engine, earlier_id)
    assert waiting.input_requested_at == parked.input_requested_at
    assert await list_run_ids(runtime, AUDIT) == held

    await deliver("site.pushed", **AUDIT_PUSH)
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert (earlier.state, earlier.failure, earlier.input_gate) == (
        RunState.CANCELLED,
        REPLACED_FAILURE,
        None,
    )
    [newer_id] = await list_run_ids(runtime, AUDIT) - held
    await wait_for_the_ask(runtime.engine, newer_id)


async def test_two_deliveries_at_the_same_time_start_one_run(runtime, gather):
    gather.clear()
    run_ids = await list_run_ids(runtime, AUDIT)

    await asyncio.gather(deliver("site.pushed", **AUDIT_PUSH), deliver("site.pushed", **AUDIT_PUSH))

    assert len(await list_run_ids(runtime, AUDIT) - run_ids) == 1


async def test_a_tick_that_meets_a_run_that_works_starts_nothing_and_says_why(runtime, gather):
    gather.clear()
    earlier_id = await get_workflow(DIGEST).start(subject=None)
    await wait_for_the_state(runtime.engine, earlier_id, RunState.RUNNING)

    tick_id = await fire_due_tick(DIGEST)
    await (await DBOS.retrieve_workflow_async(tick_id)).get_result()

    async with get_session(runtime.engine) as session:
        history = await session.execute(latest_invocations([DIGEST], limit=1))
        run = await session.get(Run, tick_id)
        notices = await session.scalars(select(Notification).where(Notification.run_id == tick_id))
        assert [(row.run, row.status, row.earlier_run) for row in history] == [
            (
                tick_id,
                "SUCCESS",
                earlier_id,
            )
        ]
        assert not run
        assert not notices.all()
    # The tick ran no step of a run, so it told nobody.
    assert await list_step_names(tick_id) == [
        f"{TICK_WORKFLOW}.release",
        "DBOS.setEvent",
    ]


@pytest.mark.parametrize("state", [RunState.SCHEDULED, RunState.RUNNING])
async def test_a_caller_fails_while_a_run_of_the_workflow_that_it_uses_is_queued_or_works(
    runtime, gather, state
):
    gather.clear()
    async with get_session(runtime.engine) as session:
        account = await Account.get_default(session)
    if state == RunState.SCHEDULED:
        earlier_id = await queue_run(runtime, AUDIT, account.id)
    else:
        earlier_id = await get_workflow(AUDIT).start(subject=None)
    await wait_for_the_state(runtime.engine, earlier_id, state)
    run_ids = await list_run_ids(runtime, AUDIT)

    run = await wait_for_the_end(runtime.engine, await get_workflow(ORDER).start(subject=None))

    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"The step 'order' of the workflow '{ORDER}' did not start the workflow '{AUDIT}': An "
        f"earlier run of the workflow has not finished: {earlier_id}. Wait for that run, or "
        "stop it. Then start the workflow again.",
    )
    assert await wait_for_the_calls(run.id, AUDIT, count=0) == []
    assert await list_run_ids(runtime, AUDIT) == run_ids


async def test_a_caller_cancels_the_run_that_waits_and_starts_its_own(runtime, gather):
    earlier_id = await get_workflow(AUDIT).start(subject=None)
    await wait_for_the_ask(runtime.engine, earlier_id)

    run_id = await get_workflow(ORDER).start(subject=None)

    [called_id] = await wait_for_the_calls(run_id, AUDIT)
    await wait_for_the_ask(runtime.engine, called_id)
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert called_id != earlier_id
    assert (earlier.state, earlier.failure) == (RunState.CANCELLED, REPLACED_FAILURE)
    await answer_the_ask(runtime.engine, called_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, run_id)).state == RunState.FINISHED


async def test_for_each_starts_the_first_run_and_fails_for_each_other_item(runtime, box, gather):
    gather.clear()
    run_ids = await list_run_ids(runtime, AUDIT)

    run_id = await get_workflow(ORDER_EACH).start({"topics": ["tax", "pay", "rent"]}, subject=None)

    [called_id] = await wait_for_the_calls(run_id, AUDIT)
    await wait_for_the_state(runtime.engine, called_id, RunState.RUNNING)
    # The caller waits for the run that it started before it fails.
    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, run_id)).state == RunState.RUNNING
    gather.set()
    await wait_for_the_ask(runtime.engine, called_id)
    await answer_the_ask(runtime.engine, called_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, run_id)
    refusal = (
        f"The step 'order' of the workflow '{ORDER_EACH}' did not start the workflow '{AUDIT}': "
        f"An earlier run of the workflow has not finished: {called_id}. Wait for that run, or "
        "stop it. Then start the workflow again."
    )
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"topic 'pay': {refusal}\ntopic 'rent': {refusal}",
    )
    assert await list_run_ids(runtime, AUDIT) - run_ids == {called_id}
    assert [read["workflow"]["topic"] for read in list_stdins(box, "gather")] == ["tax"]


async def test_a_replay_of_a_caller_keeps_the_refusal_that_its_start_recorded(runtime, box, gather):
    gather.clear()
    run_id = await get_workflow(ORDER_EACH).start({"topics": ["tax", "pay"]}, subject=None)
    [called_id] = await wait_for_the_calls(run_id, AUDIT)
    await wait_for_the_state(runtime.engine, called_id, RunState.RUNNING)
    gather.set()
    await wait_for_the_ask(runtime.engine, called_id)

    # The called run waits at its question, so a second look would cancel it and start 'pay'.
    await replay(run_id)
    await answer_the_ask(runtime.engine, called_id, "continue", {})

    called = await wait_for_the_end(runtime.engine, called_id)
    run = await wait_for_the_end(runtime.engine, run_id)
    assert (called.state, called.failure) == (RunState.FINISHED, None)
    assert (run.state, run.failure) == (
        RunState.FAILED,
        f"topic 'pay': The step 'order' of the workflow '{ORDER_EACH}' did not start the "
        f"workflow '{AUDIT}': An earlier run of the workflow has not finished: {called_id}. "
        "Wait for that run, or stop it. Then start the workflow again.",
    )
    assert await wait_for_the_calls(run_id, AUDIT) == [called_id]


async def retry_run(run_id) -> httpx.Response:
    async with asgi_client(runs_api_of_an_admin()) as client:
        return await client.post(f"/api/runs/{run_id}/retry")


async def test_the_retry_of_a_tick_that_failed_at_its_start_runs_beside_a_run_that_works(
    runtime, gather, monkeypatch
):
    def fail(*args, **kwargs):
        raise RuntimeError("down")

    with monkeypatch.context() as broken:
        broken.setattr("druks.workflows._bind_instance", fail)
        failed = await wait_for_the_end(runtime.engine, await fire_due_tick(DIGEST))
    # The run recorded no step of its body, so a retry starts at the first step of the tick.
    assert await list_step_names(failed.id) == [
        f"{TICK_WORKFLOW}.release",
        f"{DIGEST}.can_use_app",
    ]
    gather.clear()
    going_id = await get_workflow(DIGEST).start(subject=None)
    await wait_for_the_state(runtime.engine, going_id, RunState.RUNNING)

    retried = await retry_run(failed.id)

    retry_id = retried.json()["run"]
    await wait_for_the_state(runtime.engine, retry_id, RunState.RUNNING)
    gather.set()
    await wait_for_the_ask(runtime.engine, retry_id)
    await answer_the_ask(runtime.engine, retry_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, retry_id)).state == RunState.FINISHED
    assert (failed.state, retried.status_code) == (RunState.FAILED, 200)


@pytest.mark.parametrize(
    ("kind", "fire"),
    [
        (DIGEST, fire_due_tick),
        (DIGEST, trigger_schedule),
        (SURVEY, fire_due_tick),
        (AUDIT, fire_due_tick),
    ],
    ids=["no-overlap", "run-now", "overlap-true", "overlap-false"],
)
async def test_the_retry_of_a_tick_that_failed_in_its_work_replays_the_steps_before_it(
    runtime, box, gather, kind, fire
):
    working = box.script
    box.script = AsyncMock(
        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="down")
    )
    failed = await wait_for_the_end(runtime.engine, await fire(kind))
    box.script = working

    retried = await retry_run(failed.id)

    retry_id = retried.json()["run"]
    await wait_for_the_ask(runtime.engine, retry_id)
    await answer_the_ask(runtime.engine, retry_id, "continue", {})
    run = await wait_for_the_end(runtime.engine, retry_id)
    assert (failed.state, run.state, run.failure) == (RunState.FAILED, RunState.FINISHED, None)


@pytest.mark.parametrize("kind", [AUDIT, ORDER])
async def test_a_retry_is_refused_while_a_run_waits_for_a_workflow_that_must_not_overlap(
    runtime, box, gather, kind
):
    working = box.script
    box.script = AsyncMock(
        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="down")
    )
    failed = await wait_for_the_end(runtime.engine, await get_workflow(kind).start(subject=None))
    # The script works again for the runs that start after the failed one.
    box.script = working
    called = await wait_for_the_calls(failed.id, AUDIT, count=int(kind == ORDER))
    waiting_id = await get_workflow(AUDIT).start(subject=None)
    await wait_for_the_ask(runtime.engine, waiting_id)
    run_ids = await list_run_ids(runtime, AUDIT) | await list_run_ids(runtime, ORDER)

    refused = await retry_run(failed.id)

    assert (refused.status_code, refused.json()["code"]) == (409, "WORKFLOW_BUSY")
    assert waiting_id in refused.json()["message"]
    async with get_session(runtime.engine) as session:
        forks = await session.scalars(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.forked_from.in_([failed.id, *called])
            )
        )
        assert not forks.all()
    assert await list_run_ids(runtime, AUDIT) | await list_run_ids(runtime, ORDER) == run_ids
    # The retry cancelled no question.
    await answer_the_ask(runtime.engine, waiting_id, "continue", {})
    assert (await wait_for_the_end(runtime.engine, waiting_id)).state == RunState.FINISHED


# A workflow that only the tests of a continued run change.
REVIEW_WEEK = "review-the-week"
WEEKLY_REVIEW_FILE = DIGEST_WORKFLOW_FILE.replace(DIGEST, REVIEW_WEEK)


def set_overlap(overlap: str) -> str:
    return WEEKLY_REVIEW_FILE.replace("runs:\n", f"runs:\n  overlap: {overlap}\n")


async def test_a_tick_that_waits_goes_on_after_its_file_changed_its_overlap(runtime, gather):
    await save_file(runtime, WEEKLY_REVIEW_FILE)
    await engine.set_schedule(
        REVIEW_WEEK,
        workflow_name=TICK_WORKFLOW,
        cron="0 0 1 1 *",
        timezone="UTC",
        context={"kind": REVIEW_WEEK},
    )
    run_id = await fire_due_tick(REVIEW_WEEK)
    await engine.delete_schedule(REVIEW_WEEK)
    await wait_for_the_ask(runtime.engine, run_id)
    await save_file(runtime, set_overlap("true"))

    answer = await continue_run(run_id)

    assert answer.status_code == 200, answer.text
    continued_id = answer.json()["run"]
    await wait_for_the_ask(runtime.engine, continued_id)
    await answer_the_ask(runtime.engine, continued_id, "continue", {})
    continued = await wait_for_the_end(runtime.engine, continued_id)
    assert (continued.state, continued.failure) == (RunState.FINISHED, None)


async def test_a_run_goes_on_beside_itself_and_not_beside_another_run(runtime, box, gather):
    await save_file(runtime, set_overlap("false"))
    review = get_workflow(REVIEW_WEEK)
    working = box.script
    box.script = AsyncMock(
        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="down")
    )
    failed = await wait_for_the_end(runtime.engine, await review.start(subject=None))
    box.script = working
    waiting_id = await review.start(subject=None)
    await wait_for_the_ask(runtime.engine, waiting_id)

    refused = await continue_run(failed.id)

    assert (refused.status_code, refused.json()["code"]) == (409, "WORKFLOW_BUSY")
    assert waiting_id in refused.json()["message"]
    await save_file(runtime, set_overlap("false").replace("news", "views"))
    answer = await continue_run(waiting_id)
    assert answer.status_code == 200, answer.text
    await wait_for_the_ask(runtime.engine, answer.json()["run"])
    await answer_the_ask(runtime.engine, answer.json()["run"], "continue", {})
    continued = await wait_for_the_end(runtime.engine, answer.json()["run"])
    assert (continued.state, continued.failure) == (RunState.FINISHED, None)


async def start_by_the_route(kind, body=None, *, schedule_id=None, schedule_item=None):
    """Start the workflow file ``kind`` by its route as an admin, with ``body``. With
    ``schedule_id``, the start is a call of that schedule of a chat, for ``schedule_item``
    when the schedule has a list."""
    tokens = current_schedule_id.set(schedule_id), current_schedule_item.set(schedule_item)
    try:
        async with asgi_client(admin_api()) as client:
            return await client.post(f"/api/workflows/{kind}/start", json=body)
    finally:
        current_schedule_id.reset(tokens[0])
        current_schedule_item.reset(tokens[1])


async def test_a_call_of_a_schedule_replaces_the_run_that_waits_and_its_run_reads_the_default(
    runtime, box, gather
):
    earlier_id = await get_workflow(DIGEST).start(subject=None)
    await wait_for_the_ask(runtime.engine, earlier_id)

    started = await start_by_the_route(DIGEST, schedule_id="schedule-1")

    assert started.status_code == 202
    await wait_for_the_ask(runtime.engine, started.json()["id"])
    earlier = await wait_for_the_end(runtime.engine, earlier_id)
    assert (earlier.state, earlier.failure) == (RunState.CANCELLED, REPLACED_FAILURE)
    # The default of the file is no input of the schedule, and the run still reads it.
    assert list_stdins(box, "gather")[-1]["workflow"]["topic"] == "news"


@pytest.mark.parametrize(
    ("kind", "schedule_id", "schedule_item", "is_cancelled"),
    [
        (DIGEST, "schedule-1", None, True),
        # Each item of the list of a schedule gets its run.
        (DIGEST, "schedule-1", {"topic": "tax"}, False),
        (DIGEST, None, None, False),
        (AUDIT, None, None, True),
    ],
    ids=["schedule", "item", "person", "overlap-false"],
)
async def test_a_start_by_the_route_cancels_the_run_that_waits_only_when_it_must_not_overlap(
    runtime, gather, kind, schedule_id, schedule_item, is_cancelled
):
    earlier_id = await get_workflow(kind).start(subject=None)
    await wait_for_the_ask(runtime.engine, earlier_id)

    # A schedule gives its arguments with each call, and they do not change the rule.
    started = await start_by_the_route(
        kind, {"topic": "tax"}, schedule_id=schedule_id, schedule_item=schedule_item
    )

    assert started.status_code == 202
    await wait_for_the_ask(runtime.engine, started.json()["id"])
    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, earlier_id)).is_replaced == is_cancelled


@pytest.mark.parametrize(
    ("kind", "fire", "is_cancelled"),
    [
        (DIGEST, trigger_schedule, False),
        (SURVEY, fire_due_tick, False),
        (AUDIT, trigger_schedule, True),
    ],
    ids=["run-now", "overlap-true", "run-now-overlap-false"],
)
async def test_a_tick_cancels_the_run_that_waits_only_when_it_must_not_overlap(
    runtime, gather, kind, fire, is_cancelled
):
    earlier_id = await get_workflow(kind).start(subject=None)
    await wait_for_the_ask(runtime.engine, earlier_id)

    tick_id = await fire(kind)

    await wait_for_the_ask(runtime.engine, tick_id)
    async with get_session(runtime.engine) as session:
        assert (await session.get(Run, earlier_id)).is_replaced == is_cancelled
