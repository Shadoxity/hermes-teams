"""Attachment regressions using the installed core, never a fake base module.

Run via scripts/test_with_hermes.py. Only HTTP transport is replaced: actual
core URL policy, redirect hooks, streaming limits and media cache execute.
The workbook is a synthetic OOXML fixture, not recovered customer content.
"""
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import zipfile

import httpx
import pytest

if not os.environ.get("HERMES_TEST_SOURCE"):
    pytest.skip("Requires the actual Hermes runtime", allow_module_level=True)

from test_adapter_integration import adapter, isolated_home_and_no_network, context
from gateway.platforms import base
from hermes_teams import plugin_tools
from hermes_teams.files import ChannelTarget

URL = "https://93.184.216.34/fixture.xlsx"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOWNLOAD_INFO = "application/vnd.microsoft.teams.file.download.info"


def workbook():
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        archive.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Fixture" sheetId="1" r:id="rId1"/></sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        archive.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>synthetic fixture</t></is></c></row></sheetData></worksheet>')
    return result.getvalue()


def attachment(**overrides):
    return SimpleNamespace(**{"content_type": DOWNLOAD_INFO, "content_url": None,
        "name": "fixture.xlsx", "content": {"downloadUrl": URL, "fileType": "xlsx"}, **overrides})


def personal_context(attachments, text=""):
    ctx = context(attachments=attachments, text=text, thread="test-personal-conversation")
    ctx.activity.conversation.conversation_type = "personal"
    ctx.activity.channel_data = {}
    return ctx


@pytest.fixture
def http_boundary(monkeypatch):
    """Keep the real SSRF-safe client factory and guards, replace its wire only."""
    calls = []
    responses = []

    async def respond(transport, request):
        calls.append(request)
        assert responses, "Unexpected HTTP request"
        return responses.pop(0)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    # Never use environment proxies; test the direct transport deterministically.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    return calls, responses


def test_attachment_real_public_core_contract():
    assert Path(base.__file__).resolve() == Path(os.environ["HERMES_TEST_SOURCE"]).resolve() / "gateway/platforms/base.py"
    assert callable(base.ssrf_redirect_guard)
    assert callable(base.read_httpx_body_with_limit)


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["fixture.xlsx", "fixture – 1.xlsx"])
async def test_attachment_real_download_and_workbook_cache(adapter, http_boundary, filename):
    calls, responses = http_boundary
    payload = workbook()
    responses.append(httpx.Response(200, content=payload, headers={"Content-Type": MIME}))
    ctx = personal_context([attachment(name=filename)])
    await adapter._on_message(ctx)
    event = adapter.handle_message.await_args.args[0]
    assert len(calls) == 1 and "authorization" not in calls[0].headers
    assert len(event.media_urls) == 1 and event.media_types == [MIME]
    path = Path(event.media_urls[0])
    assert path.read_bytes() == payload
    assert path.is_relative_to(Path(os.environ["HERMES_HOME"])) or path.is_relative_to(base.get_document_cache_dir())
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert "xl/worksheets/sheet1.xml" in archive.namelist()
    assert "attachment unavailable" not in event.text


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://127.0.0.1/file", "http://169.254.169.254/file", "file:///etc/passwd", "http://[::1]/file"])
async def test_attachment_real_initial_ssrf_rejection(adapter, http_boundary, url):
    calls, _ = http_boundary
    with pytest.raises(ValueError, match="unsafe attachment URL"):
        await adapter._fetch_attachment_bytes(url)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["http://127.0.0.1/file", "http://169.254.169.254/file", "http://[::1]/file"])
async def test_attachment_real_redirect_ssrf_rejection(adapter, http_boundary, target):
    calls, responses = http_boundary
    responses.append(httpx.Response(302, headers={"Location": target}))
    with pytest.raises(ValueError, match="Blocked redirect"):
        await adapter._fetch_attachment_bytes(URL)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_attachment_real_safe_redirect(adapter, http_boundary):
    calls, responses = http_boundary
    responses.extend([httpx.Response(302, headers={"Location": "/final.xlsx"}), httpx.Response(200, content=b"fixture")])
    assert await adapter._fetch_attachment_bytes(URL) == b"fixture"
    assert len(calls) == 2 and calls[-1].url.path == "/final.xlsx"


class Chunks(httpx.AsyncByteStream):
    def __init__(self):
        self.reads = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in (b"12345", b"67890", b"not-read"):
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("headers, reads", [({"Content-Length": "20"}, 0), ({}, 2), ({"Content-Length": "1"}, 2), ({"Content-Length": "invalid"}, 2)])
async def test_attachment_real_streaming_size_cap(adapter, http_boundary, monkeypatch, headers, reads):
    calls, responses = http_boundary
    monkeypatch.setattr(base, "get_inbound_media_max_bytes", lambda: 8)
    stream = Chunks()
    responses.append(httpx.Response(200, headers=headers, stream=stream))
    with pytest.raises(ValueError, match="too large"):
        await adapter._fetch_attachment_bytes(URL)
    assert len(calls) == 1 and stream.reads == reads and stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fetch", "cache", "unsupported", "missing-url"])
async def test_attachment_failure_does_not_dispatch_blank_dm(adapter, monkeypatch, caplog, failure):
    from hermes_teams import adapter as adapter_module
    value = attachment()
    # Exception detail must not appear in agent-facing text or logs.
    if failure == "fetch":
        adapter._fetch_attachment_bytes = AsyncMock(side_effect=RuntimeError("sensitive-remote-detail"))
    else:
        adapter._fetch_attachment_bytes = AsyncMock(return_value=workbook())
    if failure == "cache":
        monkeypatch.setattr(adapter_module, "cache_media_bytes_async", AsyncMock(side_effect=OSError("sensitive-remote-detail")))
    elif failure == "unsupported":
        monkeypatch.setattr(adapter_module, "cache_media_bytes_async", AsyncMock(return_value=None))
    elif failure == "missing-url":
        value.content = {}
    await adapter._on_message(personal_context([value]))
    event = adapter.handle_message.await_args.args[0]
    assert "Teams attachment unavailable" in event.text and event.media_urls == []
    assert "sensitive-remote-detail" not in event.text + caplog.text
    assert URL not in event.text + caplog.text
    adapter._graph_files.get_message_attachments.assert_not_awaited()


@pytest.mark.asyncio
async def test_attachment_failure_preserves_text_and_successful_sibling(adapter, monkeypatch):
    adapter._cache_attachment = AsyncMock(side_effect=[None, ("/synthetic/fixture.xlsx", MIME, "document")])
    await adapter._on_message(personal_context([attachment(), attachment()], text="Please review"))
    event = adapter.handle_message.await_args.args[0]
    assert event.text.startswith("Please review") and "Teams attachment unavailable" in event.text
    assert event.media_urls == ["/synthetic/fixture.xlsx"]


@pytest.mark.asyncio
async def test_attachment_nonfile_cards_and_body_are_not_failures(adapter):
    media, errors = await adapter._collect_teams_media(personal_context([
        attachment(content_type="application/vnd.microsoft.card.adaptive", content={}),
        attachment(content_type="text/html", content="body", name=""),
    ]).activity)
    assert media == errors == []


@pytest.mark.asyncio
@pytest.mark.parametrize("args, error", [
    ({"action": "download", "chat_id": "channel"}, "message_id"),
    ({"action": "download", "chat_id": "channel", "message_id": " "}, "message_id"),
    ({"action": "download", "chat_id": "channel", "message_id": 123}, "message_id"),
    ({"action": "upload", "chat_id": "channel"}, "path"),
    ({"action": "upload", "chat_id": "channel", "path": []}, "path"),
    ({"action": "other", "chat_id": "channel"}, "action"),
    ({"action": "download", "message_id": "99"}, "chat_id"),
    ({"action": "download", "chat_id": " ", "message_id": "99"}, "chat_id"),
    ({"action": "download", "chat_id": "channel", "message_id": "99", "include_thread": "false"}, "include_thread"),
    ({"action": "download", "chat_id": "channel", "message_id": "99", "root_id": 42}, "root_id"),
])
async def test_attachment_tool_validates_before_configuration(monkeypatch, args, error):
    factory = Mock(side_effect=AssertionError("Invalid input must not construct an adapter"))
    monkeypatch.setattr(plugin_tools, "standalone_adapter", factory)
    result = json.loads(await plugin_tools.files_tool(args))
    assert result["success"] is False and error in result["error"]
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_attachment_channel_download_rejects_known_personal_dm(adapter):
    ctx = personal_context([])
    chat_id = ctx.activity.conversation.id
    adapter._conv_refs[chat_id] = ctx.conversation_ref
    # A stale/misconfigured channel mapping must not override known DM scope.
    adapter._file_targets[chat_id] = ChannelTarget("test-team", "test-channel")
    with pytest.raises(ValueError, match="personal.*DM|personal.*chat"):
        await adapter.download_message_files(chat_id, "99")
    adapter._graph_files.get_message_attachments.assert_not_awaited()


@pytest.mark.asyncio
async def test_attachment_unknown_route_explains_channel_only_not_dm_history(adapter):
    with pytest.raises(ValueError, match="personal.*DM|personal.*chat"):
        await adapter.download_message_files("unknown-chat", "99")
    adapter._graph_files.get_message_attachments.assert_not_awaited()


def test_attachment_tool_schema_describes_action_requirements():
    ctx = Mock()
    plugin_tools.register_tools(ctx)
    tools = {call.kwargs["name"]: call.kwargs for call in ctx.register_tool.call_args_list}
    schema = tools["teams_files"]["schema"]
    props = schema["parameters"]["properties"]
    assert "Required for download" in props["message_id"]["description"]
    assert "Required for upload" in props["path"]["description"]
    assert "personal" in schema["description"] and "automatically" in schema["description"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["http-status", "body-limit", "unsafe-redirect"])
async def test_attachment_real_http_failure_reaches_dm_event(adapter, http_boundary, monkeypatch, failure):
    _, responses = http_boundary
    if failure == "http-status":
        responses.append(httpx.Response(403, content=b"remote-detail-must-stay-private"))
    elif failure == "body-limit":
        monkeypatch.setattr(base, "get_inbound_media_max_bytes", lambda: 8)
        responses.append(httpx.Response(200, stream=Chunks()))
    else:
        responses.append(httpx.Response(302, headers={"Location": "http://169.254.169.254/file"}))
    await adapter._on_message(personal_context([attachment()]))
    event = adapter.handle_message.await_args.args[0]
    assert "Teams attachment unavailable" in event.text and event.media_urls == []
    assert URL not in event.text and "remote-detail" not in event.text


@pytest.mark.asyncio
async def test_attachment_channel_hydration_empty_result_is_not_silent(adapter):
    value = attachment(content={"fileType": "xlsx"})
    ctx = context(attachments=[value], text="")
    await adapter._on_message(ctx)
    event = adapter.handle_message.await_args.args[0]
    assert "Teams attachment unavailable" in event.text and event.media_urls == []
    adapter._graph_files.get_message_attachments.assert_awaited_once()


@pytest.mark.asyncio
async def test_attachment_connector_auth_is_not_forwarded_across_origins(adapter, http_boundary, monkeypatch):
    import socket

    calls, responses = http_boundary
    # Deterministic public DNS, preserving the real URL-policy decision.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))])
    adapter._get_botframework_token = AsyncMock(return_value="synthetic-fixture-token")
    responses.extend([httpx.Response(302, headers={"Location": URL}), httpx.Response(200, content=b"fixture")])
    data = await adapter._fetch_attachment_bytes("https://smba.trafficmanager.net/v3/attachments/fixture")
    assert data == b"fixture" and len(calls) == 2
    adapter._get_botframework_token.assert_awaited_once()
    assert calls[0].headers["Authorization"] == "Bearer synthetic-fixture-token"
    assert "Authorization" not in calls[1].headers


@pytest.mark.asyncio
async def test_attachment_initial_ssrf_check_precedes_token_acquisition(adapter, http_boundary):
    calls, _ = http_boundary
    adapter._get_botframework_token = AsyncMock()
    with pytest.raises(ValueError, match="unsafe attachment URL"):
        await adapter._fetch_attachment_bytes("http://127.0.0.1/v3/attachments/fixture")
    adapter._get_botframework_token.assert_not_awaited()
    assert calls == []
