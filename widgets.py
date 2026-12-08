"""Render self-contained Teams HTML summaries from bounded, plain-text input."""

from __future__ import annotations

import json
from collections.abc import Mapping
from html import escape
from urllib.parse import quote, urlsplit

from .cards import _items, _mapping, _markdown, _text, _url


MAX_WIDGET_MESSAGE_BYTES = 12 * 1024
_WIDGET_FIELDS = {"template", "title", "summary", "facts", "actions"}

_DOCUMENT_START = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Summary</title>
  <style>
    :root {
      color-scheme: light dark;
      --surface: #f6f8fc;
      --fact: #e9eff8;
      --ink: #172b45;
      --muted: #405978;
      --accent: #2160ae;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --surface: #162339;
        --fact: #23334b;
        --ink: #f1f5fc;
        --muted: #b5c5df;
        --accent: #81b1fa;
      }
    }
    html, body { margin: 0; }
    main {
      box-sizing: border-box;
      display: flow-root;
      border-inline-start: 4px solid var(--accent);
      border-radius: 8px;
      padding: 14px;
      color: var(--ink);
      background: var(--surface);
      font: 1rem/1.45 system-ui, sans-serif;
      overflow-wrap: anywhere;
    }
    h1 { margin: 0 0 6px; font-size: 1.15rem; line-height: 1.3; }
    p, dd { margin: 0; white-space: pre-wrap; }
    dl {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr));
      gap: 6px;
      margin: 10px 0 0;
    }
    dl > div { padding: 6px 8px; border-radius: 5px; background: var(--fact); }
    dt { color: var(--muted); font-size: .875rem; }
    dd { font-weight: 600; }
  </style>
</head>
<body>
<main id="widget-root">
"""

# The Teams host owns sizing. This script never receives post data or starts I/O.
# https://learn.microsoft.com/en-us/microsoftteams/platform/html-widgets/send-html-widgets#step-3-connect-the-widget-to-teams
_DOCUMENT_END = """</main>
<script>
(() => {
  const host = window.parent;
  if (host === window) return;

  const send = (message) => host.postMessage({ jsonrpc: "2.0", ...message }, "*");
  const requestId = 1;
  const root = document.getElementById("widget-root");
  function clearHandshake() {
    clearTimeout(timeout);
    window.removeEventListener("message", onHandshake);
  }
  function onHandshake(event) {
    if (event.source !== host) return;
    let response = event.data;
    if (typeof response === "string") {
      try { response = JSON.parse(response); } catch { return; }
    }
    if (response?.jsonrpc !== "2.0" || response.id !== requestId) return;
    if (response.error || !Object.hasOwn(response, "result")) {
      clearHandshake();
      return;
    }
    clearHandshake();
    send({ method: "ui/notifications/initialized", params: {} });

    let lastHeight;
    function reportHeight() {
      const height = root.getBoundingClientRect().height;
      if (height === lastHeight && window.innerHeight >= height) return;
      lastHeight = height;
      send({ method: "ui/notifications/size-changed", params: { height } });
    }
    if (typeof ResizeObserver === "function") {
      new ResizeObserver(reportHeight).observe(root);
    }
    reportHeight();
  }

  const timeout = setTimeout(clearHandshake, 15000);
  window.addEventListener("message", onHandshake);
  send({
    id: requestId,
    method: "ui/initialize",
    params: {
      protocolVersion: "2026-01-26",
      appInfo: { name: "Hermes Teams Summary", version: "1.0.0" },
      appCapabilities: {},
    },
  });
})();
</script>
</body>
</html>"""


def _public_origin(value: str) -> str:
    if not value:
        raise ValueError("Set platforms.teams.extra.widget_origin to the bot's public HTTPS origin.")
    field = "Teams widget origin (widget_origin)"
    origin = _url(value, field)
    parts = urlsplit(origin)
    if parts.path not in ("", "/") or "?" in origin or "#" in origin:
        raise ValueError(f"{field} must be a public HTTPS origin without a path, query, or fragment")

    host = parts.hostname.encode("idna").decode("ascii").lower()
    return f"https://[{host}]" if ":" in host else f"https://{host}"


def _markdown_link(item: object) -> str:
    action = _mapping(item, "actions[0]", {"label", "url"})
    label = _text(action.get("label", ""), "actions[0].label", 64, required=True, multiline=False)
    url = _url(action.get("url", ""), "actions[0].url")
    # Encode punctuation with a second meaning in a Markdown destination while
    # preserving existing URL escapes and query delimiters.
    destination = quote(url, safe=":/?#[]@!$&'*+,;=%~-._").replace("&", "&amp;")
    return f"[{_markdown(label.replace('&', '&amp;'))}]({destination})"


def build_widget_activity(post: Mapping, *, origin: str) -> dict:
    """Build one extended Markdown activity with a static HTML summary widget."""
    post = _mapping(post, "post", _WIDGET_FIELDS)
    if post.get("template") != "summary_widget":
        raise ValueError("widget template must be summary_widget")
    title = _text(post.get("title", ""), "title", 120, required=True, multiline=False)
    summary = _text(post.get("summary", ""), "summary", 600, required=True)
    facts = []
    for index, value in enumerate(_items(post.get("facts", []), "facts", 4)):
        field = f"facts[{index}]"
        fact = _mapping(value, field, {"label", "value"})
        label = _text(fact.get("label", ""), f"{field}.label", 50, required=True, multiline=False)
        detail = _text(fact.get("value", ""), f"{field}.value", 120, required=True)
        facts.append(f"<div><dt>{escape(label)}</dt><dd>{escape(detail)}</dd></div>")
    actions = _items(post.get("actions", []), "actions", 1)
    fallback = _markdown_link(actions[0]) + "\n\n" if actions else ""

    content = f"<h1>{escape(title)}</h1>\n<p>{escape(summary)}</p>\n"
    if facts:
        content += "<dl>" + "".join(facts) + "</dl>\n"
    widget = {
        "type": "widget/mcp-ui",
        "name": title,
        "domain": _public_origin(origin),
        "html": _DOCUMENT_START + content + _DOCUMENT_END,
        "securityPolicy": {
            "connectDomains": [],
            "resourceDomains": [],
            "frameDomains": [],
            "baseUriDomains": [],
        },
    }
    # Make the JSON one fenced line regardless of the caller's text. Encoding
    # backticks also keeps caller-supplied fence markers out of the message.
    payload = json.dumps(widget, ensure_ascii=False, separators=(",", ":")).replace("`", "\\u0060")
    activity = {"type": "message", "textFormat": "extendedmarkdown", "text": f"{fallback}```html-widget\n{payload}\n```"}
    message = json.dumps(activity, ensure_ascii=False, separators=(",", ":"))
    if len(message.encode("utf-8")) > MAX_WIDGET_MESSAGE_BYTES:
        raise ValueError("Summary widget exceeds the 12 KiB message limit. Shorten the summary or facts.")
    return activity
