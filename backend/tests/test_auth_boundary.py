import pytest
from conftest import IDENTITY_HEADER, header_client
from druks.accounts.dependencies import (
    current_account,
    current_admin_account,
    current_session_account,
)
from druks.accounts.models import Account
from druks.agents.routes import require_agent_editor
from druks.api.server import app
from druks.chat.channels.calls.routes import require_number_access
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.dependencies import current_conversation
from druks.chat.models import Conversation
from druks.mcp.server import _TOOL_TAGS
from druks.registry import iter_apps
from druks.teams.dependencies import (
    require_artifact_access,
    require_call_access,
    require_file_access,
    require_run_access,
)
from fastapi.routing import APIRoute, _IncludedRouter

# Every /api path that can skip the identity gate. Each addition is deliberate.
EXEMPT_API_PATHS = {
    "/api/secrets/{identity_id}/{name}",  # a box's identity bearer, nothing else
    "/api/{path:path}",  # the JSON-404 catch-all
}

# Capability management admits only the session identity, never a PAT.
SESSION_ONLY_API_ROUTES = {
    ("GET", "/api/agents/previews/{agent_id}"),
    ("POST", "/api/agents/previews"),
    ("POST", "/api/agents/previews/{agent_id}"),
    ("DELETE", "/api/agents/previews/{agent_id}"),
    ("PATCH", "/api/browsers/profiles/{profile_id}"),
    ("DELETE", "/api/browsers/profiles/{profile_id}"),
    ("POST", "/api/browsers/profiles"),
    ("DELETE", "/api/browsers/recordings/{recording_id}"),
    ("POST", "/api/browsers/profiles/{profile_id}/login-window"),
    ("POST", "/api/browsers/profiles/{profile_id}/login-window/cancel"),
    ("POST", "/api/browsers/profiles/{profile_id}/login-window/save"),
    ("DELETE", "/api/browsers/profiles/{profile_id}/permissions/{permission_id}"),
    ("POST", "/api/apps/chat/conversations"),
    ("GET", "/api/apps/chat/conversations/{conversation_id}"),
    ("GET", "/api/apps/chat/conversations/{conversation_id}/active-runs"),
    ("GET", "/api/apps/chat/conversations/{conversation_id}/statuses"),
    ("PATCH", "/api/apps/chat/conversations/{conversation_id}"),
    ("POST", "/api/apps/chat/conversations/{conversation_id}/messages"),
    ("POST", "/api/apps/chat/conversations/{conversation_id}/messages/{message_id}/retry"),
    ("POST", "/api/apps/chat/conversations/{conversation_id}/cancel"),
    ("POST", "/api/apps/chat/conversations/{conversation_id}/read"),
    ("GET", "/api/apps/chat/onboarding/model/sign-ins/anthropic"),
    ("POST", "/api/apps/chat/onboarding/model/sign-ins/anthropic/code"),
    ("POST", "/api/apps/chat/onboarding/model/sign-ins/anthropic/token"),
    ("POST", "/api/apps/chat/onboarding/model/sign-ins/openai"),
    ("POST", "/api/apps/chat/onboarding/model/message"),
    ("POST", "/api/apps/chat/messages/{message_id}/browser-card"),
    ("DELETE", "/api/apps/chat/onboarding/model/sign-ins/{provider_id}"),
    ("GET", "/api/agents"),
    ("POST", "/api/agents"),
    ("POST", "/api/agents/draft"),
    ("POST", "/api/agents/improve-instructions"),
    ("GET", "/api/agents/{agent_id}"),
    ("PATCH", "/api/agents/{agent_id}"),
    ("DELETE", "/api/agents/{agent_id}"),
    ("GET", "/api/agents/{agent_id}/conversations"),
    ("GET", "/api/agents/{agent_id}/lessons"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/accept"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/decline"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/edit"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/retire"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/move"),
    ("POST", "/api/agents/{agent_id}/lessons/{lesson_id}/roll-back"),
    ("GET", "/api/schedules/rooms"),
    ("POST", "/api/agents/{agent_id}/schedules"),
    ("GET", "/api/schedules/{schedule_id}/runs"),
    ("GET", "/api/agents/{agent_id}/waiting"),
    ("PATCH", "/api/schedules/{schedule_id}"),
    ("GET", "/api/agents/{agent_id}/schedules"),
    ("GET", "/api/agents/billing"),
    ("GET", "/api/agents/services"),
    ("GET", "/api/agents/{agent_id}/usage"),
    ("GET", "/api/apps/chat/services/waha/sessions"),
    ("GET", "/api/apps/chat/services/twilio/numbers"),
    ("GET", "/api/apps/chat/services/twilio/numbers/{number_id}/calls"),
    ("GET", "/api/apps/chat/services/twilio/numbers/{number_id}/calls/{call_id}"),
    ("GET", "/api/apps/chat/services/twilio/numbers/unlinked"),
    ("GET", "/api/apps/chat/services/mcp/connections"),
    ("POST", "/api/apps/chat/connections/{connection_id}/pairing"),
    ("DELETE", "/api/apps/chat/connections/{connection_id}/pairing"),
    ("GET", "/api/apps/chat/services/slack/link/{token}"),
    ("GET", "/api/apps/chat/services/msteams/link/{token}"),
    ("GET", "/api/auth/personal-tokens"),
    ("POST", "/api/auth/personal-tokens"),
    ("DELETE", "/api/auth/personal-tokens/{pat_id}"),
    ("GET", "/api/providers"),
    ("POST", "/api/providers/{provider_id}/connection/start"),
    ("POST", "/api/providers/{provider_id}/connection/complete"),
    ("POST", "/api/providers/{provider_id}/connection/check"),
    ("GET", "/api/providers/catalogs"),
    ("GET", "/api/providers/directory"),
    ("GET", "/api/providers/subscriptions"),
    ("GET", "/api/providers/keys"),
    ("POST", "/api/providers/{provider_id}/sign-in/token"),
    ("DELETE", "/api/providers/{provider_id}/connection"),
    ("GET", "/api/services/{slug}/logo"),
    ("GET", "/api/oauth/{slug}/connect"),
    ("GET", "/api/oauth/callback"),
    ("GET", "/api/oauth/callback/"),
    ("GET", "/api/mcp-servers/oauth/callback"),
    ("GET", "/api/oauth/connections"),
    ("PUT", "/api/oauth/connections/{connection_id}/apps"),
    ("DELETE", "/api/oauth/connections/{connection_id}"),
}

# Shared settings and connections admit an admin from the browser only.
ADMIN_API_ROUTES = {
    ("GET", "/api/agents/guest-apps"),
    ("GET", "/api/agents/rooms"),
    ("GET", "/api/teams"),
    ("POST", "/api/teams"),
    ("PUT", "/api/teams/{team_id}"),
    ("DELETE", "/api/teams/{team_id}"),
    ("GET", "/api/workflows/map"),
    ("GET", "/api/workflows/watchers"),
    ("GET", "/api/workflows/events"),
    ("GET", "/api/workflows/files/{file_name}"),
    ("POST", "/api/workflows/files"),
    ("POST", "/api/workflows/files/check"),
    ("PUT", "/api/workflows/files/{file_name}"),
    ("DELETE", "/api/workflows/files/{file_name}"),
    ("GET", "/api/workflows/watchers/{name}"),
    ("PATCH", "/api/auth/accounts/{account_id}"),
    ("POST", "/api/apps/chat/services/twilio/numbers"),
    ("DELETE", "/api/apps/chat/services/twilio/numbers/{number_id}"),
    ("POST", "/api/apps/chat/services/mcp/connections"),
    ("DELETE", "/api/apps/chat/services/mcp/connections/{connection_id}"),
    ("GET", "/api/apps/chat/services/mcp/costs"),
    ("GET", "/api/apps/chat/services/slack/automations"),
    ("POST", "/api/apps/chat/services/slack/automations/{automation_id}/accept"),
    ("DELETE", "/api/apps/chat/services/slack/automations/{automation_id}"),
    ("POST", "/api/apps/chat/services/waha/sessions"),
    ("DELETE", "/api/apps/chat/services/waha/sessions/{session_id}"),
    ("GET", "/api/apps/chat/services/waha/sessions/{session_id}/qr"),
    ("POST", "/api/apps/chat/services/waha/sessions/{session_id}/relink"),
    ("PATCH", "/api/apps/chat/services/waha/sessions/{session_id}"),
    ("POST", "/api/apps/chat/connections/{connection_id}/one-time-code"),
    ("POST", "/api/apps/chat/onboarding/model/keys"),
    ("PUT", "/api/apps/chat/onboarding/tools/{message_id}/settings"),
    ("GET", "/api/apps/core/services/{slug}/manifest/callback"),
    ("GET", "/api/apps/core/services/microsoft_teams/package"),
    ("DELETE", "/api/mcp-servers/{name}"),
    ("DELETE", "/api/mcp-servers/{name}/client"),
    ("DELETE", "/api/mcp-servers/{name}/grant"),
    ("DELETE", "/api/mcp-servers/{name}/headers"),
    ("DELETE", "/api/mcp-servers/{name}/scopes"),
    ("POST", "/api/mcp-servers/{name}/connect"),
    ("PUT", "/api/mcp-servers/{name}/client"),
    ("PUT", "/api/mcp-servers/{name}/headers"),
    ("PUT", "/api/mcp-servers/{name}/scopes"),
    ("PATCH", "/api/mcp-servers/{name}"),
    ("POST", "/api/mcp-servers"),
    ("POST", "/api/mcp-servers/directory"),
    ("DELETE", "/api/providers/{provider_id}/key"),
    ("POST", "/api/providers/{provider_id}/key"),
    ("DELETE", "/api/services/{slug}"),
    ("POST", "/api/services/{slug}"),
    ("GET", "/api/oauth/{slug}/install"),
    ("DELETE", "/api/apps/skills/{collection_id}"),
    ("PATCH", "/api/apps/skills/{collection_id}/skills/{name}"),
    ("POST", "/api/apps/skills/{collection_id}/sync"),
    ("POST", "/api/apps/skills/{collection_id}/upload"),
    ("POST", "/api/apps/skills"),
    ("POST", "/api/apps/skills/upload"),
    ("PATCH", "/api/settings"),
    ("PATCH", "/api/settings/apps"),
    ("GET", "/api/apps/usage/installation"),
}

# These writes also admit a personal token.
TOKEN_WRITE_API_ROUTES = {
    ("POST", "/api/browser/action"),
    ("POST", "/api/browser/evaluate"),
    ("POST", "/api/browser/navigate"),
    ("POST", "/api/browser/sign-in"),
    ("POST", "/api/dashboard/schedules/{kind}/run"),
    ("POST", "/api/gates/{run}/answer"),
    ("DELETE", "/api/mcp-servers/{name}/grant/me"),
    ("DELETE", "/api/mcp-servers/{name}/headers/me"),
    ("POST", "/api/mcp-servers/{name}/connect/me"),
    ("PUT", "/api/mcp-servers/{name}/headers/me"),
    ("POST", "/api/notifications/{notification_id}/read"),
    ("POST", "/api/rig/provision"),
    ("POST", "/api/runs/{run}/cancel"),
    ("POST", "/api/runs/{run}/continue"),
    ("POST", "/api/runs/{run}/resume"),
    ("POST", "/api/runs/{run}/retry"),
    ("POST", "/api/schedules"),
    ("PUT", "/api/schedules/{schedule_id}"),
    ("DELETE", "/api/schedules/{schedule_id}"),
    ("PATCH", "/api/settings/personal"),
}

# The gates that check who can see what the path of a route names.
ACCESS_GATES = {
    current_admin_account,
    require_agent_editor,
    require_artifact_access,
    require_call_access,
    require_file_access,
    require_number_access,
    require_run_access,
}

# Each read whose path names one thing and whose body checks the caller, with the rule that
# it calls. A new read gets a gate, or its rule goes here.
READS_WITH_THEIR_OWN_CHECK = {
    "/api/agents/previews/{agent_id}",  # Agent.get_preview
    "/api/agents/{agent_id}",  # Agent.get_for_account
    "/api/agents/{agent_id}/conversations",  # Agent.get_for_account
    "/api/agents/{agent_id}/lessons",  # Agent.get_for_account
    "/api/agents/{agent_id}/schedules",  # Agent.get_for_account
    "/api/agents/{agent_id}/waiting",  # Agent.get_for_account
    "/api/browsers/recordings/{recording_id}",  # BrowserRecording.get_for_account
    "/api/apps/chat/conversations/{conversation_id}",  # Conversation.get_for_account
    "/api/apps/chat/conversations/{conversation_id}/active-runs",  # Conversation.get_for_account
    "/api/apps/chat/conversations/{conversation_id}/statuses",  # Conversation.get_for_account
    "/api/apps/chat/pages/browser/{message_id}",  # Conversation.get_for_account
    "/api/apps/chat/pages/tools/{message_id}",  # Conversation.get_for_account
    "/api/apps/chat/services/msteams/link/{token}",  # the account that wrote the message
    "/api/apps/chat/services/slack/link/{token}",  # the account that wrote the message
    "/api/apps/chat/thread/files/{file_id}",  # the thread of the caller's own conversation
    "/api/apps/core/services/{slug}/manifest",  # the same page for everyone
    "/api/events/{seq}/destinations",  # Event.get_history
    "/api/mcp-servers/{name}/connections",  # the same list for everyone
    "/api/mcp-servers/{name}/scopes",  # the same list for everyone
    "/api/notifications/{notification_id}",  # its account, or Conversation.get_for_account
    "/api/services/{slug}/logo",  # One logo for the installation.
    "/api/oauth/{slug}/connect",  # the caller's own sign-in
    # can_read_calls, list_usable_tools and Agent.get_for_account
    "/api/schedules/{schedule_id}/runs",
    "/api/workflows/{name}",  # WorkflowReads.read_folder and Run.is_visible_to
    # WorkflowReads.names_with_page, or else read_folder, and Run.is_visible_to
    "/api/workflows/{name}/runs",
}

# Session-gated routes that also sit behind the identity gate of their router. The
# session dependency of the route is the stricter of the two.
DUAL_GATED_API_PATHS = {
    "/api/schedules/rooms",
    "/api/schedules/{schedule_id}/runs",
    "/api/schedules/{schedule_id}",
    "/api/apps/chat/conversations",
    "/api/apps/chat/conversations/{conversation_id}",
    "/api/apps/chat/conversations/{conversation_id}/active-runs",
    "/api/apps/chat/conversations/{conversation_id}/statuses",
    "/api/apps/chat/conversations/{conversation_id}/messages",
    "/api/apps/chat/conversations/{conversation_id}/messages/{message_id}/retry",
    "/api/apps/chat/conversations/{conversation_id}/cancel",
    "/api/apps/chat/conversations/{conversation_id}/read",
    "/api/apps/chat/onboarding/model/sign-ins/anthropic",
    "/api/apps/chat/onboarding/model/sign-ins/anthropic/code",
    "/api/apps/chat/onboarding/model/sign-ins/anthropic/token",
    "/api/apps/chat/onboarding/model/sign-ins/openai",
    "/api/apps/chat/onboarding/model/message",
    "/api/apps/chat/messages/{message_id}/browser-card",
    "/api/apps/chat/onboarding/model/sign-ins/{provider_id}",
    "/api/apps/chat/services/waha/sessions",
    "/api/apps/chat/services/twilio/numbers",
    "/api/apps/chat/services/twilio/numbers/{number_id}/calls",
    "/api/apps/chat/services/twilio/numbers/{number_id}/calls/{call_id}",
    "/api/apps/chat/services/twilio/numbers/unlinked",
    "/api/apps/chat/services/mcp/connections",
    "/api/apps/chat/connections/{connection_id}/pairing",
    "/api/apps/chat/services/slack/link/{token}",
    "/api/apps/chat/services/msteams/link/{token}",
    "/api/services/{slug}/logo",
    "/api/oauth/{slug}/connect",
    "/api/oauth/callback",
    "/api/oauth/callback/",
    "/api/mcp-servers/oauth/callback",
    "/api/oauth/connections",
    "/api/oauth/connections/{connection_id}",
    "/api/oauth/connections/{connection_id}/apps",
}


def _walk(routes):
    # FastAPI 0.139 defers include_router into _IncludedRouter nodes. Only
    # effective_candidates() shows the include-time dependencies, such as the gate.
    for route in routes:
        if isinstance(route, _IncludedRouter):
            yield from _walk(route.effective_candidates())
        elif isinstance(route, APIRoute) or isinstance(
            getattr(route, "original_route", None), APIRoute
        ):
            yield route
        elif hasattr(route, "routes"):
            yield from _walk(route.routes)


@pytest.fixture
def api_routes():
    return list(_walk(app.router.routes))


def _gated_by(route, gate) -> bool:
    return any(
        dependency.call is gate or any(nested.call is gate for nested in dependency.dependencies)
        for dependency in route.dependant.dependencies
    )


def _calls(dependant):
    yield dependant.call
    for dependency in dependant.dependencies:
        yield from _calls(dependency)


def _is_session_only(route) -> bool:
    return any((method, route.path) in SESSION_ONLY_API_ROUTES for method in route.methods)


def _route_keys(route) -> set[tuple[str, str]]:
    return {(method, route.path) for method in route.methods if method not in {"HEAD", "OPTIONS"}}


def test_every_internal_api_route_sits_behind_the_identity_gate(api_routes):
    unguarded = [
        route.path
        for route in api_routes
        if route.path.startswith("/api/")
        and route.path not in EXEMPT_API_PATHS
        and not _is_session_only(route)
        and not any(key in ADMIN_API_ROUTES for key in _route_keys(route))
        and not _gated_by(route, current_account)
    ]
    assert unguarded == []
    # The sweep covers the stream families only if they exist. The test pins them.
    paths = {route.path for route in api_routes}
    assert "/api/events/stream" in paths
    assert "/api/transcripts/{call}/stream" in paths


def test_the_exemptions_are_exactly_the_enumerated_ones(api_routes):
    # The other direction. Nothing exempt or outside /api carries the gate.
    for route in api_routes:
        if route.path in EXEMPT_API_PATHS or not route.path.startswith("/api/"):
            assert not _gated_by(route, current_account), route.path
    paths = {route.path for route in api_routes}
    assert "/_external/{hook_path:path}" in paths
    assert "/_external/files/{file_id}" in paths


def test_every_agent_tool_route_checks_the_conversation_header(api_routes):
    tools = [route for route in api_routes if _TOOL_TAGS & set(route.tags)]
    assert tools
    for route in tools:
        assert current_conversation in _calls(route.dependant), route.path


async def test_a_conversation_of_another_account_is_refused(druks_db, tmp_path):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    conversation = await Conversation.create(druks_db, account_id=other.id, body="Hi")
    headers = {IDENTITY_HEADER: owner.username, CONVERSATION_HEADER: conversation.id}

    with header_client(tmp_path) as client:
        refusals = [
            client.get(path, headers=headers).json()
            for path in ("/api/inbox/needs-you", "/api/apps/field_notes/notes")
        ]

    refusal = {"error": "HTTP_404", "detail": "Conversation not found."}
    assert refusals == [refusal] * 2


def test_capability_management_is_session_only(api_routes):
    listed = [route for route in api_routes if _is_session_only(route)]
    assert {
        (method, route.path)
        for route in listed
        for method in route.methods
        if (method, route.path) in SESSION_ONLY_API_ROUTES
    } == SESSION_ONLY_API_ROUTES
    for route in listed:
        assert _gated_by(route, current_session_account), route.path
        if route.path not in DUAL_GATED_API_PATHS:
            assert not _gated_by(route, current_account), route.path
    # And nothing else carries the session-only gate.
    for route in api_routes:
        if not _is_session_only(route) and not any(
            key in ADMIN_API_ROUTES for key in _route_keys(route)
        ):
            assert not _gated_by(route, current_session_account), route.path


def test_admin_routes_use_only_the_admin_gate(api_routes):
    listed = [
        route for route in api_routes if any(key in ADMIN_API_ROUTES for key in _route_keys(route))
    ]
    assert {key for route in listed for key in _route_keys(route) if key in ADMIN_API_ROUTES} == (
        ADMIN_API_ROUTES
    )
    for route in listed:
        assert _gated_by(route, current_admin_account), route.path
        assert not {"agent", "bot"} & set(route.tags), route.path
    for route in api_routes:
        if not any(key in ADMIN_API_ROUTES for key in _route_keys(route)):
            assert not _gated_by(route, current_admin_account), route.path


def test_only_an_app_has_routes_under_its_path(api_routes):
    names = {registered_app.name for registered_app in iter_apps()}
    owners = {
        route.path: route.path.removeprefix("/api/apps/").partition("/")[0]
        for route in api_routes
        if route.path.startswith("/api/apps/")
    }

    assert set(owners.values()) == names
    for route in api_routes:
        # The loader tags every route of an app with its name.
        if route.path in owners:
            assert owners[route.path] in route.tags, route.path


def test_every_platform_read_by_id_has_an_access_check(api_routes):
    app_prefixes = tuple(
        f"/api/apps/{registered_app.name}/"
        for registered_app in iter_apps()
        if not registered_app.builtin
    )
    ungated = {
        route.path
        for route in api_routes
        if "GET" in route.methods
        and "{" in route.path
        and route.path.startswith("/api/")
        and not route.path.startswith(app_prefixes)
        and not ACCESS_GATES.intersection(_calls(route.dependant))
    }

    assert ungated - EXEMPT_API_PATHS == READS_WITH_THEIR_OWN_CHECK


def test_every_platform_write_has_one_access_class(api_routes):
    known_groups = (ADMIN_API_ROUTES, SESSION_ONLY_API_ROUTES, TOKEN_WRITE_API_ROUTES)
    assert not any(
        left & right
        for index, left in enumerate(known_groups)
        for right in known_groups[index + 1 :]
    )
    known_route_keys = {key for route in api_routes for key in _route_keys(route)}
    assert set().union(*known_groups) <= known_route_keys

    app_prefixes = tuple(f"/api/apps/{registered_app.name}/" for registered_app in iter_apps())
    for route in api_routes:
        if not route.path.startswith("/api/") or route.path.startswith(app_prefixes):
            continue
        for key in _route_keys(route):
            if key[0] == "GET":
                continue
            groups = [group for group in known_groups if key in group]
            if route.path in EXEMPT_API_PATHS:
                groups.append(EXEMPT_API_PATHS)
            assert len(groups) == 1, key
