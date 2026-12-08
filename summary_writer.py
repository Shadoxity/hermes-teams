"""Pipeline-facing Teams outbound delivery (meeting-summary writer).

Lives inside the Teams platform plugin so the meeting pipeline reuses one Teams
"""

from __future__ import annotations

import html
from typing import Any, Optional
from urllib.parse import quote

from gateway.config import PlatformConfig
from agent.i18n import t
from gateway.platforms._shared import get_scoped_secret as _get_scoped_secret

import httpx

from .graph_auth import GraphConfigError, GraphCredentials, MicrosoftGraphTokenProvider
from .graph_files import GraphFileClient


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


# (catalog key of the heading, payload attr); headings resolve through ``t()`` at render time.
_LIST_SECTIONS = (("platform.teams.summary.key_decisions", "key_decisions"),
                  ("platform.teams.summary.action_items", "action_items"),
                  ("platform.teams.summary.risks", "risks"))
# Profile-scoped fallbacks only: destinations and webhook URLs are sensitive too.
_ENV_KEYS = {"delivery_mode": "TEAMS_DELIVERY_MODE", "incoming_webhook_url": "TEAMS_INCOMING_WEBHOOK_URL",
             "access_token": "TEAMS_GRAPH_ACCESS_TOKEN", "team_id": "TEAMS_TEAM_ID", "channel_id": "TEAMS_CHANNEL_ID", "chat_id": "TEAMS_CHAT_ID"}
_RECORD_SECRET_KEYS = {"webhookurl", "incomingwebhookurl", "accesstoken", "clientsecret", "authorization"}


def _safe_delivery_record(record: dict[str, Any], webhook_url: str = "") -> dict[str, Any]:
    """Copy legacy delivery evidence without propagating webhook credentials."""
    hidden = {webhook_url} if webhook_url else set()

    def key_name(key):
        return str(key).replace("_", "").replace("-", "").lower()

    def collect(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key_name(key) in _RECORD_SECRET_KEYS and isinstance(item, str) and item:
                    hidden.add(item)
                else:
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items() if key_name(key) not in _RECORD_SECRET_KEYS}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(hidden, key=len, reverse=True):
                value = value.replace(secret, "[redacted]")
        return value

    collect(record)
    return clean(record)


def _delivery_error(service: str, exc: Exception) -> ValueError:
    # HTTP exceptions routinely include the complete signed request URL.
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    detail = f" (HTTP {status})" if isinstance(status, int) and 100 <= status <= 599 else ""
    return ValueError(f"Teams {service} delivery failed{detail}.")


class _StaticAccessTokenProvider:
    """Adapt an explicitly supplied token to the plugin's Graph client."""

    def __init__(self, access_token: str):
        self._access_token = str(access_token or "").strip()

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        if not self._access_token:
            raise ValueError("TEAMS_GRAPH_ACCESS_TOKEN is required for graph delivery mode.")
        return self._access_token


class TeamsSummaryWriter:
    """Deliver a meeting summary to Teams via incoming webhook or Graph."""

    def __init__(
        self, platform_config: PlatformConfig | None = None, *,
        graph_client: Any | None = None, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._platform_config, self._graph_client, self._transport = platform_config, graph_client, transport

    async def write_summary(self, payload: Any, config: dict[str, Any] | None, existing_record: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        merged = self._resolve_delivery_config(config)
        if existing_record and not _parse_bool(merged.get("force_resend"), default=False):
            return _safe_delivery_record(existing_record, str(merged.get("incoming_webhook_url") or ""))
        mode = str(merged.get("delivery_mode") or merged.get("mode") or "").strip().lower()
        if not mode and merged.get("incoming_webhook_url"):
            mode = "incoming_webhook"
        elif not mode and (merged.get("chat_id") or (merged.get("team_id") and merged.get("channel_id"))):
            mode = "graph"
        if mode == "incoming_webhook":
            return await self._write_summary_via_incoming_webhook(payload, merged)
        if mode == "graph":
            return await self._write_summary_via_graph(payload, merged)
        raise ValueError("Teams delivery_mode must be 'incoming_webhook' or 'graph'.")

    def _resolve_delivery_config(self, config: dict[str, Any] | None) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        platform_cfg = self._platform_config
        if platform_cfg is not None:
            merged.update(dict(platform_cfg.extra or {}))
            if platform_cfg.token and "access_token" not in merged:
                merged["access_token"] = platform_cfg.token
            if platform_cfg.home_channel:
                merged.setdefault("channel_id", platform_cfg.home_channel.chat_id)
        merged.update(dict(config or {}))
        for key, env in _ENV_KEYS.items():
            value = _get_scoped_secret(env, "")
            if value and not merged.get(key):
                merged[key] = value
        return merged

    async def _write_summary_via_incoming_webhook(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        webhook_url = str(config.get("incoming_webhook_url") or "").strip()
        if not webhook_url:
            raise ValueError("TEAMS_INCOMING_WEBHOOK_URL is required for incoming_webhook mode.")
        body = {"text": self._render_summary_markdown(payload)}
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
                response = await client.post(webhook_url, json=body)
                response.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise _delivery_error("incoming webhook", exc) from None
        return {"delivery_mode": "incoming_webhook", "status_code": response.status_code, "delivered": True}

    async def _write_summary_via_graph(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        chat_id = str(config.get("chat_id") or "").strip()
        if chat_id:
            path = f"/chats/{quote(chat_id, safe='')}/messages"
            target = {"target_type": "chat", "chat_id": chat_id}
        else:
            team_id = str(config.get("team_id") or "").strip()
            channel_id = str(config.get("channel_id") or "").strip()
            if not team_id or not channel_id:
                raise ValueError("Graph delivery mode requires chat_id, or both team_id and channel_id.")
            path = f"/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}/messages"
            target = {"target_type": "channel", "team_id": team_id, "channel_id": channel_id}
        body = {"body": {"contentType": "html", "content": self._render_summary_html(payload)}}
        try:
            if self._graph_client is not None:
                response = await self._graph_client.post_json(path, json_body=body)
            else:
                async with httpx.AsyncClient(timeout=20, trust_env=False, transport=self._transport) as http:
                    graph_client = self._build_graph_client(config, http)
                    response = await graph_client.post_json(path, json_body=body)
        except GraphConfigError:
            raise
        except Exception as exc:
            raise _delivery_error("Graph", exc) from None
        return {"delivery_mode": "graph", **target, "message_id": (response or {}).get("id"), "web_url": (response or {}).get("webUrl")}

    @staticmethod
    def _build_graph_client(config: dict[str, Any], client: httpx.AsyncClient) -> GraphFileClient:
        access_token = str(config.get("access_token") or "").strip()
        if access_token:
            provider = _StaticAccessTokenProvider(access_token)
        else:
            settings = {field_name: str(_get_scoped_secret(env_name, "") or "").strip()
                        for field_name, env_name in (("scope", "MSGRAPH_SCOPE"), ("authority_url", "MSGRAPH_AUTHORITY_URL"))}
            credentials = GraphCredentials(
                *(str(_get_scoped_secret(name, "") or "").strip()
                  for name in ("MSGRAPH_TENANT_ID", "MSGRAPH_CLIENT_ID", "MSGRAPH_CLIENT_SECRET")),
                **{name: value for name, value in settings.items() if value},
            )
            provider = MicrosoftGraphTokenProvider(credentials, client=client)
        return GraphFileClient(provider, graph_client=client)

    def _render_summary_markdown(self, payload: Any) -> str:
        summary = self._text(getattr(payload, "summary", None), t("platform.teams.summary.empty"))
        lines = [f"**{self._title(payload)}**", "", t("platform.teams.summary.summary_line", summary=summary)]
        for heading_key, attr in _LIST_SECTIONS:
            lines += ["", f"{t(heading_key)}:", *self._bullet_lines(getattr(payload, attr, None))]
        return "\n".join(lines)

    def _render_summary_html(self, payload: Any) -> str:
        summary = html.escape(self._text(getattr(payload, "summary", None), t("platform.teams.summary.empty")))
        blocks = [f"<h2>{html.escape(self._title(payload))}</h2>",
                  f"<h3>{html.escape(t('platform.teams.summary.heading'))}</h3>", f"<p>{summary}</p>"]
        for heading_key, attr in _LIST_SECTIONS:
            rendered = "".join(f"<li>{html.escape(str(item))}</li>" for item in (getattr(payload, attr, None) or []) if str(item).strip())
            blocks += [f"<h3>{html.escape(t(heading_key))}</h3>",
                       f"<ul>{rendered}</ul>" if rendered else f"<p>{html.escape(t('platform.teams.summary.none_item'))}</p>"]
        return "".join(blocks)

    @staticmethod
    def _title(payload: Any) -> str:
        if title := getattr(payload, "title", None):
            return str(title)
        meeting_ref = getattr(payload, "meeting_ref", None)
        meeting_id = (getattr(meeting_ref, "meeting_id", None) if meeting_ref else None)
        return t("platform.teams.summary.title", meeting_id=meeting_id or t("platform.teams.summary.title_fallback"))

    @staticmethod
    def _text(value: Any, default: str) -> str:
        return str(value or "").strip() or default

    @classmethod
    def _bullet_lines(cls, values: Any) -> list[str]:
        return [f"- {str(item).strip()}" for item in (values or []) if str(item).strip()] or ["- None"]
