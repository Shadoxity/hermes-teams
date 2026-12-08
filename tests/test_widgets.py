"""Offline contracts for Teams summary widgets and their delivery."""

import argparse
import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hermes_teams import plugin_tools
from hermes_teams.files import ChannelTarget, TeamsFilesMixin
from hermes_teams.widgets import build_widget_activity


ORIGIN = "https://widgets.example.com"
LINK = "https://contoso.sharepoint.com/sites/Reports/Shared%20Documents/update.pdf"
POST = {"template": "summary_widget", "title": "Project update", "summary": "Delivery is on track."}
ACTION = {"label": "Full report", "url": LINK}
CHANNEL = "19:example-channel@thread.tacv2"
TEAM = "11111111-2222-3333-4444-555555555555"


def read_widget(activity):
    assert activity["type"] == "message"
    assert activity["textFormat"] == "extendedmarkdown"
    fallback, encoded = activity["text"].split("```html-widget\n")
    assert encoded.endswith("\n```")
    return fallback, json.loads(encoded.removesuffix("\n```"))


def test_widget_escapes_content_and_keeps_a_durable_link_outside_the_fence():
    activity = build_widget_activity({
        **POST,
        "summary": "Ready <script>alert(1)</script> & on track\n```html-widget\n",
        "facts": [{"label": "Owner", "value": 'Sam <img src=x onerror="alert(1)">'}],
        "actions": [ACTION],
    }, origin=ORIGIN)

    fallback, widget = read_widget(activity)
    assert f"[Full report]({LINK})" in fallback
    assert widget["type"] == "widget/mcp-ui"
    assert widget["name"] == POST["title"] and widget["domain"] == ORIGIN
    assert widget["securityPolicy"] == {
        "connectDomains": [], "resourceDomains": [], "frameDomains": [], "baseUriDomains": [],
    }
    content = widget["html"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in content
    assert content.count("<script>") == 1 and "ui/initialize" in content
    assert "<script>alert(1)" not in content and "<img" not in content and LINK not in content
    assert "Owner" in content and "Sam" in content


@pytest.mark.parametrize("origin", [
    "", "http://widgets.example.com", "https://127.0.0.1", "https://localhost",
    "https://user:secret@widgets.example.com", ORIGIN + "/path", ORIGIN + "?token=secret",
    ORIGIN + "#section",
])
def test_widget_rejects_an_invalid_origin(origin):
    with pytest.raises(ValueError) as error:
        build_widget_activity(POST, origin=origin)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("invalid", [
    {"html": "<h1>Raw markup</h1>"},
    {"summary": "   "},
    {"title": "x" * 121},
    {"summary": "x" * 601},
    {"facts": [{"label": "Fact", "value": "Value"}] * 5},
    {"facts": [{"label": "x" * 51, "value": "Value"}]},
    {"facts": [{"label": "Fact", "value": "x" * 121}]},
    {"actions": [ACTION, ACTION]},
    {"actions": [{**ACTION, "url": "javascript:alert(1)"}]},
    {"actions": [{**ACTION, "url": LINK + "?sig=PRIVATE"}]},
])
def test_widget_rejects_unstructured_content_oversize_fields_and_unsafe_links(invalid):
    with pytest.raises(ValueError) as error:
        build_widget_activity({**POST, **invalid}, origin=ORIGIN)
    assert "PRIVATE" not in str(error.value)


def test_widget_size_is_bounded_for_multibyte_content():
    activity = build_widget_activity({
        **POST,
        "title": "📌" * 120,
        "summary": "é" * 600,
        "facts": [{"label": "🏷" * 50, "value": "🔎" * 120}] * 4,
        "actions": [ACTION],
    }, origin=ORIGIN)

    assert len(json.dumps(activity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 12 * 1024
    _, widget = read_widget(activity)
    assert "🔎" * 120 in widget["html"]


def test_widget_rejects_an_oversize_payload_after_fence_escaping():
    post = {
        **POST,
        "title": "`" * 120,
        "summary": "`" * 600,
        "facts": [{"label": "`" * 50, "value": "`" * 120}] * 4,
        "actions": [ACTION],
    }
    with pytest.raises(ValueError, match="12 KiB"):
        build_widget_activity(post, origin=ORIGIN)


@pytest.fixture
def adapter(monkeypatch):
    base = ModuleType("gateway.platforms.base")

    def send_result(*, success, message_id=None, error=None):
        return SimpleNamespace(success=success, message_id=message_id, error=error)

    base.SendResult = send_result
    monkeypatch.setitem(sys.modules, "gateway.platforms.base", base)
    instance = TeamsFilesMixin()
    instance._extra = {"widget_origin": ORIGIN}
    instance._conv_refs = {}
    instance._file_targets = {CHANNEL: ChannelTarget(TEAM, CHANNEL)}
    instance._graph_files = None
    instance._post_activity = AsyncMock(return_value={"id": "posted-widget"})
    monkeypatch.setattr(plugin_tools, "standalone_adapter", lambda: instance)
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_id,reply_to", [
    (CHANNEL, None), (CHANNEL, "42"), (CHANNEL + ";messageid=42", None),
])
async def test_teams_post_sends_one_widget_activity_to_the_intended_route(adapter, chat_id, reply_to):
    result = json.loads(await plugin_tools.post_tool({
        "chat_id": chat_id, "reply_to": reply_to, "post": {**POST, "actions": [ACTION]},
    }))

    assert result == {"success": True, "message_id": "posted-widget", "error": None}
    adapter._post_activity.assert_awaited_once()
    routed_chat, activity = adapter._post_activity.await_args.args
    assert routed_chat == chat_id and adapter._post_activity.await_args.kwargs == {"reply_to": reply_to}
    fallback, widget = read_widget(activity)
    assert LINK in fallback and widget["name"] == POST["title"]


@pytest.mark.asyncio
async def test_missing_profile_widget_origin_prevents_delivery(adapter):
    adapter._extra.clear()
    result = json.loads(await plugin_tools.post_tool({"chat_id": CHANNEL, "post": POST}))
    assert result["success"] is False and "widget_origin" in result["error"]
    adapter._post_activity.assert_not_awaited()


def test_validate_only_renders_widgets_using_the_active_profile(monkeypatch, tmp_path, capsys):
    config = ModuleType("hermes_cli.config")
    config.load_config_readonly = lambda: {"platforms": {"teams": {"extra": {"widget_origin": ORIGIN}}}}
    monkeypatch.setitem(sys.modules, "hermes_cli.config", config)

    def unexpected_adapter():
        pytest.fail("Validation must not create an adapter")

    monkeypatch.setattr(plugin_tools, "standalone_adapter", unexpected_adapter)
    post = tmp_path / "widget.json"
    post.write_text(json.dumps({**POST, "actions": [ACTION]}), encoding="utf-8")
    parser = argparse.ArgumentParser()
    plugin_tools._setup_cli(parser)
    args = parser.parse_args(["--chat-id", CHANNEL, "--post-json", str(post), "--validate-only"])
    plugin_tools._run_cli(args)

    activity = json.loads(capsys.readouterr().out)
    fallback, widget = read_widget(activity)
    assert LINK in fallback and widget["domain"] == ORIGIN


@pytest.fixture
def upload(adapter):
    upload = AsyncMock(return_value={"id": "uploaded-item", "name": "update (1).pdf", "webUrl": LINK})
    adapter._file_client = lambda: SimpleNamespace(upload_channel_file=upload)
    return upload


@pytest.mark.asyncio
async def test_teams_files_upload_posts_a_single_widget_with_the_uploaded_file_link(adapter, upload, tmp_path):
    widget_post = {"title": POST["title"], "summary": POST["summary"]}
    chat_id = CHANNEL + ";messageid=42"
    path = tmp_path / "draft.pdf"
    path.write_bytes(b"example contents")
    result = json.loads(await plugin_tools.files_tool({
        "action": "upload", "chat_id": chat_id, "path": str(path), "filename": "update.pdf",
        "summary_widget": widget_post,
    }))

    assert result == {"success": True, "message_id": "posted-widget", "error": None}
    upload.assert_awaited_once_with(TEAM, CHANNEL, str(path), filename="update.pdf")
    adapter._post_activity.assert_awaited_once()
    routed_chat, activity = adapter._post_activity.await_args.args
    assert routed_chat == chat_id and not activity.get("attachments")
    fallback, widget = read_widget(activity)
    assert LINK in fallback and widget["name"] == POST["title"]


@pytest.mark.asyncio
async def test_invalid_file_summary_widget_never_starts_the_upload(adapter, upload, tmp_path):
    result = json.loads(await plugin_tools.files_tool({
        "action": "upload", "chat_id": CHANNEL, "path": str(tmp_path / "draft.pdf"),
        "summary_widget": {"title": POST["title"], "summary": POST["summary"], "actions": [ACTION]},
    }))

    assert result["success"] is False and "summary_widget" in result["error"]
    upload.assert_not_awaited()
    adapter._post_activity.assert_not_awaited()
