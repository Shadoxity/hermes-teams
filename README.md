# Hermes Teams

An external Microsoft Teams plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent): channel file transfers, structured Adaptive Cards, reactions, and replies that update as the agent works. No Hermes source patches are required.

The plugin is **`hermes-teams`**, the platform remains **`teams`**, and its tools belong to **`hermes_teams`**. It replaces the bundled `teams-platform` plugin for the selected profile.

## Install

**Installing with an AI agent? Start with [the agent installation guide](docs/AGENT_INSTALL.md).** It covers discovery, the external plugin, Azure/Entra setup, Teams packaging and consent, verification, and rollback. Supply your own tenant, application, channel, and publisher settings.

For manual setup, follow [Hermes installation](docs/INSTALL.md) and [Teams/Azure registration](docs/NEW_BOT.md). Use a pinned release or commit, the selected Hermes runtime, and a test channel before enabling normal traffic. The SDK requirement is `microsoft-teams-apps>=2.1.1,<3` (validated with 2.1.1); Python 3.11 or later is required.

## Features

| Capability | Behavior |
| --- | --- |
| Channel downloads | Download actual SharePoint file bytes from incoming attachments or a specified earlier message/thread. |
| Channel uploads | Upload to the channel's actual files folder and post a document card with an authenticated file link. |
| Formatted posts | Distinct report, status, and document layouts with headings, facts, sections, and HTTPS buttons. |
| Inline summaries | An optional Teams preview widget shows a compact summary and a link to the full item in one message. |
| Edited streaming | Update the original reply as output arrives, preserving its thread. |
| Reactions | Processing reactions and connector reaction operations, with an opt-out. |
| Personal files | Offer a file-consent card and transfer bytes after the intended recipient accepts. |
| Scheduled channel files | Use a saved channel mapping for standalone uploads and document posts. |

See [card examples and formatting](docs/CARDS.md), [implementation boundaries](docs/IMPLEMENTATION.md), and [validation](docs/VALIDATION.md). Automated tests and successful individual live operations do not establish every complete agent workflow or client presentation.

## Card skill for agents

The bundled [Teams cards skill](skills/teams-cards/SKILL.md) teaches agents when to use each layout, how to write concise content, and how to deliver files without duplicate notifications. Its supporting references contain [layout recipes](skills/teams-cards/references/layout-recipes.md) and the [tool contract and recovery steps](skills/teams-cards/references/tool-reference.md).

Enabling this plugin registers `hermes-teams:teams-cards` with Hermes. Agents can load it using `skill_view(name="hermes-teams:teams-cards")`; incoming Teams messages include a reminder to consult it when composing cards. Ask, for example: “Use the Teams cards skill to draft a weekly report from these findings.” A draft request does not publish a message. See the [installation guide](docs/AGENT_INSTALL.md#card-skill-discovery) for verification and optional automatic indexing outside Teams.

## Tools

`teams_post` accepts a `chat_id`, a structured `post`, and optional `reply_to`. Choose the Adaptive Card layouts `report`, `status`, and `document`, or use `summary_widget` for a compact inline preview when enabled for the profile. The widget requires a title and summary and can include one full-item link. [Adaptive Card examples](docs/CARDS.md#input-and-examples) · [Widget configuration](docs/CARDS.md#inline-summary-widget)

```json
{
  "chat_id": "19:CHANNEL-ID@thread.tacv2",
  "post": {
    "template": "status",
    "title": "Report ready",
    "status": "Complete",
    "summary": "The requested report is ready to review.",
    "actions": [{"label": "Open report", "url": "https://example.com/report"}]
  }
}
```

`teams_files` supports:

| Action | Fields |
| --- | --- |
| `download` | `chat_id`, `message_id`; optional `root_id` for a reply and `include_thread` for root/reply files. |
| `upload` | `chat_id`, local `path`, and optional `filename`, `caption`, `root_id`, and `summary_widget`. |

`teams_files` can deliver a generated report with an inline summary in one message. Supply `summary_widget` with a title, summary, and optional facts in the upload call. The plugin adds the actual SharePoint link after upload. [Upload example](skills/teams-cards/references/tool-reference.md#teams_files)

`message_id` is required for every download, including `include_thread=true`;
`path` is required only for uploads. Missing/invalid action fields return a safe
validation error before constructing an adapter or contacting Teams.
Downloads through this tool read **channel** messages, not personal DM or
group-chat history. Incoming personal DM files use the attachment's pre-authorized
download URL automatically; they do not require the channel Graph lookup. If a
download/cache operation fails, the inbound event includes a safe attachment
unavailable notice instead of an unexplained blank message. Resend the file if
needed; renaming it or granting extra Graph permissions will not repair a local
plugin/core API mismatch.

An upload can succeed while its accompanying post fails. Inspect the returned result/file link before retrying. A local file path alone is not proof of delivery. Preserve `;messageid=<root-id>` when replying in an existing channel thread.

To validate a card without contacting Teams, use the enabled plugin's CLI:

```console
hermes teams-post --post-json examples/report.json --chat-id "19:CHANNEL-ID@thread.tacv2" --validate-only
```

This emits validated card JSON, not a Teams-rendered preview. Use real approved destinations and links before omitting `--validate-only`.

## Boundaries

- Channel files require Microsoft Graph permissions as well as a Teams bot installation. Ordinary bot messaging credentials do not grant SharePoint access.
- The plugin retains existing file access controls; it does not create public or organization-wide sharing links.
- Channel files default to a 100 MiB limit. Personal file consent defaults to 20 MiB and has separate bounded pending-byte, offer-count, and expiry limits.
- Cards use Adaptive Card 1.4, literal text and `Action.OpenUrl`; they have a 28 KiB envelope budget. Arbitrary actions/card JSON are not accepted by the post tool.
- Group-chat file uploads are not supported by the channel file tool. Private/shared channels require their own installation/storage verification.
- Opaque sharing URLs without a resolvable file path may be rejected. An unavailable attachment is reported as unavailable.
- Unmentioned channel chatter is not passively captured. Sender authorization precedes credentialed file retrieval.

## 0.1.1 (unreleased): native approval card security and transport

- Exact-request authorization: approval cards bind a server-side preview to the request ID, session, originating conversation, and offered choices. Clicks use the shared actor authorization and exact-request resolver; stale, tampered, or unauthorized clicks fail closed. Full-command presentation and Deny-only safety remain intact.
- SDK transport: cached-conversation card/attachment delivery uses public `App.send(conversation_id, activity, service_url=...)` instead of the removed `App.activity_sender`. Keep the exact conversation ID, including `;messageid=<root-id>` for channel threads; a root activity ID alone is not a conversation ID. Preserve the cached regional service URL and returned activity ID tracking. No-reference delivery continues to use the SDK's default endpoint.
- Compatibility regression tests use a strict spec from the installed `App` and execute the real SDK 2.1.1 send/routing code with only connector boundaries mocked. Offline tests do not prove Teams rendering, human approval, or child continuation; verify those separately after a reviewed deployment. No approval policy or actor authorization is relaxed by this transport repair.

## Development

```console
python -m pip install pytest pytest-asyncio httpx PyYAML
python -m pytest tests -q
```

Hermes integration tests use the real core interfaces and installed SDK. Run the isolated helper using the selected Hermes runtime:

```console
python scripts/test_with_hermes.py --hermes-source /path/to/hermes-agent
```

`tests/test_attachment_runtime.py` exercises the real public core helpers
`ssrf_redirect_guard` and `read_httpx_body_with_limit`, the SSRF-safe HTTP client,
and the media cache. Only the HTTP transport boundary is replaced. It uses a
synthetic XLSX fixture and checks unsafe initial/redirect URLs, streaming size
limits (including missing/lying Content-Length), safe failure propagation,
channel hydration and action validation. These offline tests do not recover an
original workbook or prove live Teams delivery after deployment.

For managed installations, read `packages.venv.environment` from the active installation's `facts.json` and use its `bin/python`; do not assume an older generation is active. Keep additional test dependencies in a scratch directory and pass `--test-deps /absolute/scratch/test-deps` (Hermes core needs `ruamel.yaml`, not just PyYAML). Use `-o asyncio_default_fixture_loop_scope=function` when required by the installed pytest-asyncio. Never install test packages into the production environment.

Keep deployment credentials, configuration, logs, generated Teams packages, and branded assets outside this repository. Follow [AGENTS.md](AGENTS.md) for development boundaries.

## Provenance

Derived from the NousResearch Hermes Teams adapter and pinned upstream proposals, with plugin-local file handling, rich posts, safety checks, and tests. See [porting provenance](docs/PORTING.md), [NOTICE](NOTICE), and [MIT license](LICENSE). Reference snapshots are not executable plugin source.
