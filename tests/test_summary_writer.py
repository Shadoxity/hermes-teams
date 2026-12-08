"""Summary delivery preserves profile boundaries and never returns webhook secrets."""
from contextvars import ContextVar
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest


WEBHOOK = "https://example.test/incoming/PRIVATE-WEBHOOK?sig=PRIVATE-SIGNATURE"
PAYLOAD = SimpleNamespace(title="Meeting", summary="Decisions", key_decisions=[], action_items=[], risks=[])


@pytest.fixture
def summary_module(monkeypatch):
    """Load without the Hermes runtime; never replace the real module permanently."""
    scope = ContextVar("summary_test_scope", default={})
    config = ModuleType("gateway.config")
    config.PlatformConfig = SimpleNamespace
    i18n = ModuleType("agent.i18n")
    i18n.t = lambda key, **values: key + (" " + str(values) if values else "")
    shared = ModuleType("gateway.platforms._shared")
    shared.get_scoped_secret = lambda key, default=None: scope.get().get(key, default)
    for name, module in (("gateway.config", config), ("agent.i18n", i18n), ("gateway.platforms._shared", shared)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setitem(sys.modules, "tools.microsoft_graph_auth", None)
    monkeypatch.setitem(sys.modules, "tools.microsoft_graph_client", None)
    spec = importlib.util.spec_from_file_location(
        "hermes_teams.summary_writer_under_test", Path(__file__).parents[1] / "summary_writer.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    module.test_scope = scope
    return module


@pytest.mark.parametrize("key,env", [
    ("delivery_mode", "TEAMS_DELIVERY_MODE"), ("incoming_webhook_url", "TEAMS_INCOMING_WEBHOOK_URL"),
    ("access_token", "TEAMS_GRAPH_ACCESS_TOKEN"), ("team_id", "TEAMS_TEAM_ID"),
    ("channel_id", "TEAMS_CHANNEL_ID"), ("chat_id", "TEAMS_CHAT_ID"),
])
def test_all_delivery_settings_follow_active_profile_not_process(summary_module, monkeypatch, key, env):
    monkeypatch.setenv(env, "another-profile-value")
    writer = summary_module.TeamsSummaryWriter()
    assert key not in writer._resolve_delivery_config({})
    summary_module.test_scope.set({env: "active-profile-value"})
    assert writer._resolve_delivery_config({})[key] == "active-profile-value"


def test_explicit_and_platform_configuration_keep_precedence(summary_module):
    summary_module.test_scope.set({"TEAMS_CHAT_ID": "scope-chat", "TEAMS_GRAPH_ACCESS_TOKEN": "scope-token"})
    config = SimpleNamespace(extra={"chat_id": "platform-chat"}, token="platform-token",
                             home_channel=SimpleNamespace(chat_id="home-channel"))
    result = summary_module.TeamsSummaryWriter(config)._resolve_delivery_config({"chat_id": "explicit-chat"})
    assert result["chat_id"] == "explicit-chat"
    assert result["access_token"] == "platform-token"
    assert result["channel_id"] == "home-channel"


@pytest.mark.asyncio
async def test_concurrent_profiles_post_only_to_their_own_webhook(summary_module, monkeypatch):
    import asyncio
    monkeypatch.setenv("TEAMS_INCOMING_WEBHOOK_URL", "https://wrong.example.test/secret")
    targets = []

    async def handler(request):
        targets.append(str(request.url))
        await asyncio.sleep(0)
        return httpx.Response(200)

    writer = summary_module.TeamsSummaryWriter(transport=httpx.MockTransport(handler))

    async def deliver(url):
        token = summary_module.test_scope.set({"TEAMS_INCOMING_WEBHOOK_URL": url})
        try:
            return await writer.write_summary(PAYLOAD, {})
        finally:
            summary_module.test_scope.reset(token)

    results = await asyncio.gather(deliver(WEBHOOK), deliver("https://second.example.test/other-secret"))
    assert set(targets) == {WEBHOOK, "https://second.example.test/other-secret"}
    assert results == [{"delivery_mode": "incoming_webhook", "status_code": 200, "delivered": True}] * 2
    assert "secret" not in json.dumps(results).lower()


@pytest.mark.asyncio
async def test_legacy_record_redacts_nested_secrets_without_mutating_or_resending(summary_module):
    legacy = {"delivery_mode": "incoming_webhook", "webhook_url": WEBHOOK, "delivered": True,
              "status_code": 200, "error": "Old error for " + WEBHOOK,
              "nested": [{"incomingWebhookUrl": WEBHOOK, "access_token": "TOKEN", "note": "Old TOKEN"}]}
    original = json.dumps(legacy, sort_keys=True)
    writer = summary_module.TeamsSummaryWriter()
    writer._write_summary_via_incoming_webhook = AsyncMock()
    result = await writer.write_summary(PAYLOAD, {}, legacy)
    assert result["delivered"] and result["status_code"] == 200
    assert "PRIVATE" not in json.dumps(result) and "TOKEN" not in json.dumps(result)
    assert result["nested"] == [{"note": "Old [redacted]"}]
    assert json.dumps(legacy, sort_keys=True) == original
    writer._write_summary_via_incoming_webhook.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_record_error_redacts_current_scoped_webhook(summary_module):
    summary_module.test_scope.set({"TEAMS_INCOMING_WEBHOOK_URL": WEBHOOK})
    result = await summary_module.TeamsSummaryWriter().write_summary(PAYLOAD, {}, {"error": "POST " + WEBHOOK})
    assert result == {"error": "POST [redacted]"}


@pytest.mark.asyncio
async def test_force_resend_returns_fresh_safe_evidence(summary_module):
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(202))
    result = await summary_module.TeamsSummaryWriter(transport=transport).write_summary(
        PAYLOAD, {"incoming_webhook_url": WEBHOOK, "force_resend": True}, {"webhook_url": WEBHOOK, "status_code": 200})
    assert len(calls) == 1 and result == {"delivery_mode": "incoming_webhook", "status_code": 202, "delivered": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 403, 500])
async def test_webhook_http_errors_never_include_request_url_or_response_body(summary_module, status):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, text="PRIVATE response body"))
    writer = summary_module.TeamsSummaryWriter(transport=transport)
    with pytest.raises(ValueError) as error:
        await writer.write_summary(PAYLOAD, {"incoming_webhook_url": WEBHOOK})
    assert str(error.value) == f"Teams incoming webhook delivery failed (HTTP {status})."
    assert "PRIVATE" not in str(error.value) and error.value.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.InvalidURL])
async def test_webhook_transport_errors_are_redacted(summary_module, error_type):
    def handler(request):
        raise error_type("Cannot connect to " + WEBHOOK)

    writer = summary_module.TeamsSummaryWriter(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match=r"^Teams incoming webhook delivery failed\.$"):
        await writer.write_summary(PAYLOAD, {"incoming_webhook_url": WEBHOOK})


@pytest.mark.asyncio
async def test_graph_delivery_uses_scoped_credentials_without_hermes_helpers(summary_module, monkeypatch):
    scoped = {
        "MSGRAPH_TENANT_ID": "scoped-tenant",
        "MSGRAPH_CLIENT_ID": "scoped-client",
        "MSGRAPH_CLIENT_SECRET": "scoped-secret",
        "MSGRAPH_SCOPE": "https://graph.microsoft.com/.default",
        "MSGRAPH_AUTHORITY_URL": "https://login.windows.net",
    }
    for key in scoped:
        monkeypatch.setenv(key, "wrong-global-" + key)
    summary_module.test_scope.set(scoped)
    calls = []

    def respond(request):
        calls.append(request)
        assert request.method == "POST"
        if request.url.host == "login.windows.net":
            assert request.url.path == "/scoped-tenant/oauth2/v2.0/token"
            assert parse_qs(request.content.decode("utf-8")) == {
                "client_id": ["scoped-client"],
                "client_secret": ["scoped-secret"],
                "scope": ["https://graph.microsoft.com/.default"],
                "grant_type": ["client_credentials"],
            }
            return httpx.Response(200, json={"access_token": "scoped-token", "expires_in": 3600})
        assert request.url.host == "graph.microsoft.com"
        assert request.url.raw_path == b"/v1.0/teams/team/channels/channel%3Awith%40id/messages"
        assert request.headers["Authorization"] == "Bearer scoped-token"
        body = json.loads(request.content)["body"]
        assert body["contentType"] == "html"
        assert "&lt;script&gt;" in body["content"] and "A&amp;B" in body["content"]
        return httpx.Response(201, json={"id": "message", "webUrl": "https://teams.microsoft.com/message"})

    writer = summary_module.TeamsSummaryWriter(transport=httpx.MockTransport(respond))
    result = await writer.write_summary(SimpleNamespace(title="<script>", summary="A&B"),
                                        {"team_id": "team", "channel_id": "channel:with@id"})
    assert len(calls) == 2
    assert result["message_id"] == "message" and result["target_type"] == "channel"
    assert result["web_url"] == "https://teams.microsoft.com/message"


@pytest.mark.asyncio
async def test_missing_scoped_graph_secret_does_not_mix_in_global_secret(summary_module, monkeypatch):
    monkeypatch.setenv("MSGRAPH_CLIENT_SECRET", "OTHER-PROFILE-SECRET")
    summary_module.test_scope.set({"MSGRAPH_TENANT_ID": "tenant", "MSGRAPH_CLIENT_ID": "app"})

    def unexpected_request(request):
        pytest.fail(f"Missing profile credentials reached {request.url.host}")

    writer = summary_module.TeamsSummaryWriter(transport=httpx.MockTransport(unexpected_request))
    with pytest.raises(ValueError, match="Missing Microsoft Graph configuration"):
        await writer.write_summary(PAYLOAD, {"chat_id": "chat"})


@pytest.mark.asyncio
async def test_explicit_access_token_interface_still_works(summary_module):
    def respond(request):
        assert str(request.url) == "https://graph.microsoft.com/v1.0/chats/chat/messages"
        assert request.headers["Authorization"] == "Bearer explicit-token"
        return httpx.Response(201, json={"id": "message"})

    writer = summary_module.TeamsSummaryWriter(transport=httpx.MockTransport(respond))
    result = await writer.write_summary(PAYLOAD, {"chat_id": "chat", "access_token": " explicit-token "})
    assert result["message_id"] == "message" and result["target_type"] == "chat"


@pytest.mark.asyncio
async def test_graph_error_does_not_propagate_token_or_signed_url(summary_module):
    error = RuntimeError("Request failed at " + WEBHOOK + " Authorization: Bearer PRIVATE")
    error.status_code = 403
    graph = SimpleNamespace(post_json=AsyncMock(side_effect=error))
    with pytest.raises(ValueError, match=r"^Teams Graph delivery failed \(HTTP 403\)\.$"):
        await summary_module.TeamsSummaryWriter(graph_client=graph).write_summary(PAYLOAD, {"chat_id": "chat"})
