# Installation and profile configuration

Install this external plugin for a selected Hermes profile without editing the Hermes checkout. Use [the agent guide](AGENT_INSTALL.md) for an end-to-end runbook and [NEW_BOT.md](NEW_BOT.md) for Microsoft setup.

## Preserve the working setup

For every affected Hermes profile, retain a dated copy of its current configuration, environment/secret configuration, service launch definition, enabled/disabled plugin list, and Hermes commit/version. Keep secret backups in the existing protected configuration location, outside this repository. Record the current bot identity, port, endpoint, and Teams app manifest without copying secret values into notes.

Do not overwrite bundled Hermes source files. Only one adapter may own each configured Teams endpoint. Profile configuration and credentials must stay independent when running more than one bot/profile.

## Install the external plugin

Use the selected Hermes runtime as the deployment user, with an explicit profile. Prefer the native installer so the repository's **root** becomes a real Git checkout under that profile's user-plugin directory:

```console
hermes --profile <profile-name> plugins install https://github.com/Shadoxity/hermes-teams.git --no-enable --no-deps
```

Replace `<profile-name>` with the selected profile. Public repositories can use anonymous HTTPS. For a private repository, establish deployment-approved read access first; the installer also accepts `git@github.com:Shadoxity/hermes-teams.git`. A repository-scoped read-only deploy key is suitable. Keep private keys and tokens outside the repository and Git remote URL, and verify access as the user that will perform updates. Do not transfer an administrator's credentials to the runtime.

Check the selected runtime's `hermes plugins install --help` and `hermes plugins update --help`; installer behavior varies between Hermes versions. `--no-enable` avoids requesting immediate activation during the initial installation. `--no-deps` stages the plugin without preparing its dependencies; it does not make dependencies optional. On managed-runtime versions it also leaves the plugin disabled and cannot replace an active plugin. Those versions may offer `--yes-deps` for already-authorized dependency preparation in a noninteractive install; use it only when listed in that runtime's help, and never combine it with `--no-deps`. The installer refuses an existing destination by default: preserve and inspect any previous installation before replacing it.

The installed directory contains the repository's runtime modules and bundled skills, including:

```text
<profile Hermes home>/plugins/hermes-teams/
    plugin.yaml
    __init__.py
    adapter.py
    cards.py
    files.py
    graph_files.py
    personal_files.py
    plugin_tools.py
    runtime.py
    skills/
    summary_writer.py
    transport.py
```

The `upstream/` directory contains reference snapshots, not the package to install. Record the deployed commit and verify that `origin` identifies the intended repository without embedded credentials. An unpinned install tracks the remote's default branch; verify its upstream is `origin/main` for this repository before using regular updates. Hermes records the source, revision, and pin state in the selected profile's `plugins/.install-metadata.json`.

For an immutable installation, add `--ref <full-40-character-commit-SHA>` to the install command. This records a pin: `hermes plugins update` will refuse to advance it. Move a pin deliberately using the install command with `--force --ref <new-full-40-character-commit-SHA>` after backing up and reviewing the new revision. Branch names and tags are not accepted by `--ref`.

A release-directory symlink can still be used for loading when supported by the host. However, Hermes's native updater rejects a plugin symlink whose resolved target is outside the profile's `plugins/` directory. Such deployments need their own reviewed release/symlink update procedure; they are not managed by the update command below. A manually copied archive without Git/install provenance also cannot use native Git updates.

Prepare dependencies through the **environment manager used by that profile's Hermes gateway**. The SDK requirement is `microsoft-teams-apps>=2.1.1,<3` (validated with 2.1.1), with compatible `aiohttp` and `httpx` dependencies from `pyproject.toml`. Managed-runtime versions admit plugin dependencies and configuration together; do not install into an obsolete in-checkout venv or modify a committed dependency generation by hand. Determine the live runtime and its selected dependency environment before testing. Python 3.11 or later is required.

Enable the custom plugin using Hermes's **`in_process` plugin execution mode**. The platform adapter and its gateway integration must run in the gateway process. Disable the bundled plugin by its manifest name **`teams-platform`** in that profile's plugin configuration. Its source directory is `platforms/teams`, which is not the canonical disable key. Keep the platform configuration key **`platforms.teams`** enabled; changing that key to `hermes-teams` would break existing routing and configuration.

Merge these entries into the selected profile's existing configuration, preserving unrelated enabled/disabled plugins and all existing Teams settings:

```yaml
plugins:
  enabled:
    - hermes-teams
  disabled:
    - teams-platform
  isolation: in_process

platforms:
  teams:
    enabled: true
    # Retain the profile's existing extra settings and scoped credentials.
```

These lists illustrate the required entries; they are not instructions to replace the profile's complete plugin lists. If an existing configuration contains `platforms/teams`, preserve that legacy entry if needed and add `teams-platform`; the manifest-name entry is required to disable the bundled plugin reliably.

The integration suite verifies the actual bundled manifest disable gate and selection of the external custom factory. Check the selected profile configuration before reloading its gateway.

## Bot identity and scoped settings

Keep these in the selected profile's secret configuration:

```text
TEAMS_CLIENT_ID=<bot app ID>
TEAMS_CLIENT_SECRET=<bot secret>
TEAMS_TENANT_ID=<tenant GUID>
```

The adapter also accepts `client_id`, `client_secret`, and `tenant_id` in `platforms.teams.extra`; retain the existing secret mechanism rather than placing real secrets into a checked-in YAML file. Preserve an existing profile's allowlist and mention requirements. For a fresh profile, configure `TEAMS_ALLOWED_USERS` with operator-approved sender AAD object IDs or complete supported Hermes pairing; an absent allowlist is not an allow-all setting. Personal file-consent clicks are checked through the adapter's configured card-action authorization gate in addition to their bound conversation and intended recipient.

Graph can use the same application identity, or a separate profile-scoped application:

```text
MSGRAPH_CLIENT_ID=<Graph app ID>
MSGRAPH_CLIENT_SECRET=<Graph app secret>
MSGRAPH_TENANT_ID=<Graph tenant GUID>
```

Supply all three `MSGRAPH_*` values together. A partial Graph identity fails explicitly; it is never mixed with the bot's credentials. If all three are absent, Graph uses that profile's Teams identity. The generated package grants RSC to the bot identity only. A different Graph caller needs its own reviewed Teams app association/install/consent and file grants; credentials alone are insufficient. Treat that as an advanced deployment, not the default installation recipe. Bot connector tokens and Graph tokens have different audiences and are not interchangeable.

## Microsoft permissions

Verify permissions for the actual configured identity. The plugin does not create administrator consent, site grants, or Teams app installations.

Choose and record one file-access model with the tenant administrator:

| File-access model | Configuration and scope |
| --- | --- |
| **Tenant-wide files** | Microsoft Graph application **`Sites.ReadWrite.All`** with tenant-admin consent. Allows document and list-item operations across the tenant's site collections, including sites unrelated to installed teams. [Setup steps](#configure-tenant-wide-file-access) |
| **Selected sites** | Application **`Sites.Selected`** with Entra admin consent and a `write` grant on each intended SharePoint site. Grant **`File.Read.Group`** to the app in each intended Teams team for channel-folder discovery. |

For every upload, Microsoft Graph `filesFolder` resolves the storage for the target Teams channel. `File.Read.Group` supplies team-scoped discovery, and the separate SharePoint site grant supplies file writes. See [selected-site setup](#configure-selected-site-access) and [Microsoft's `filesFolder` permissions](https://learn.microsoft.com/en-us/graph/api/channel-get-filesfolder?view=graph-rest-1.0).

`Sites.FullControl.All` is not required for file-data operations. Do not grant permission-administration roles to the runtime bot. [Microsoft permission definitions](https://learn.microsoft.com/en-us/graph/permissions-reference#sitesreadwriteall)

Channel-message access and bot delivery remain separate from that file-data choice:

| Operation | Permission approach to verify |
| --- | --- |
| Read the designated team's channel messages/replies | Resource-specific `ChannelMessage.Read.Group`, declared/consented for the Teams app in that team, where supported. Avoid a tenant-wide message-read grant as a default. |
| Read/write SharePoint files | Use the chosen broad-file or restricted model above; verify actual consent and a byte-hash round trip. |
| Resolve the channel's `filesFolder` | `File.Read.Group` application RSC for the installed team, or the consented `Sites.ReadWrite.All` application role in the tenant-wide model. |
| Post bot messages and cards | Use the existing Teams bot transport. Ordinary application-only Graph posting is not enabled by adding `Teamwork.Migrate.All`; that permission is for migration. |

For selected permissions, use a separate administrative identity to assign the site grants and test denial on an ungranted site. That denial expectation does not apply to the deliberately broad `Sites.ReadWrite.All` deployment. In both models, retain existing file access controls and avoid creating organization-wide or public sharing links.

Private/shared channel sites are separate from the parent team site. For selected access, grant each intended site explicitly. Install/add the Teams app in the relevant host team/channel and validate channel membership boundaries for either permission model. The plugin obtains the current file-folder location instead of assuming a `General` folder. The new package uses manifest 1.25 and `supportsChannelFeatures: "tier1"`; each channel type still requires live acceptance, and foreign-hosted shared-channel sites are outside the single configured tenant's grant.

References: [Teams file scopes](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4), [channel message permissions](https://learn.microsoft.com/en-us/graph/api/channel-list-messages?view=graph-rest-1.0), [selected SharePoint permissions](https://learn.microsoft.com/en-us/graph/permissions-selected-overview), [filesFolder permissions](https://learn.microsoft.com/en-us/graph/api/channel-get-filesfolder?view=graph-rest-1.0), [channel app/storage boundaries](https://learn.microsoft.com/en-us/microsoftteams/platform/build-apps-for-shared-private-channels).

## Channel discovery and explicit targets

After enabling the plugin in a test profile, mention the bot in the intended channel. An inbound activity containing `team.aadGroupId` and `channel.id` lets the plugin capture the correct mapping. It persists mappings under:

```text
<profile Hermes home>/plugin-data/hermes-teams/channels.json
```

This mapping is needed for scheduled/standalone channel uploads as well as explicit message-file downloads. A Bot Framework `19:...` team/conversation identifier is **not** the Microsoft Graph team GUID. If the inbound activity lacks `aadGroupId`, configure a verified mapping:

```yaml
platforms:
  teams:
    enabled: true
    extra:
      file_targets:
        "19:CHANNEL-ID@thread.tacv2":
          team_id: "00000000-0000-0000-0000-000000000000"
          channel_id: "19:CHANNEL-ID@thread.tacv2"
      reactions: true
      stream_edit_interval: 1.0
```

Replace every placeholder. `team_id` is the team's Entra/Microsoft 365 group GUID; `channel_id` is the Graph channel ID. The mapping key is the bot conversation ID without `;messageid=...`. Do not fabricate a GUID from a Teams thread ID. Preserve the full thread suffix on actual message destinations so replies stay in the original thread.

For standalone posts, retain the profile's correct `service_url` if it differs from the default connector region. Only allowed Microsoft Teams connector service URLs are accepted.

### Configure tenant-wide file access

1. Open the profile's Graph application in **Microsoft Entra admin center → App registrations**. Use the application identified by `MSGRAPH_CLIENT_ID` when a complete `MSGRAPH_*` identity is configured. Otherwise use the Teams bot application identified by `TEAMS_CLIENT_ID`.
2. Go to **API permissions → Add a permission → Microsoft Graph → Application permissions** and add `Sites.ReadWrite.All`. Select **Grant admin consent** for the tenant and confirm that the permission shows as granted. [Microsoft Graph permission reference](https://learn.microsoft.com/en-us/graph/permissions-reference#sitesreadwriteall)
3. Use a fresh Microsoft Graph app token and test `teams_files` in the intended channel. Confirm that the stored file is in that channel's **Files** folder and that the file card opens it. [Channel folder permissions](https://learn.microsoft.com/en-us/graph/api/channel-get-filesfolder?view=graph-rest-1.0)

This application permission covers folder discovery and file writes across the tenant's SharePoint site collections. It requires no individual SharePoint site grants, upload folder settings, or `File.Read.Group` Teams permission. The bot must still be installed where it posts. If the app also reads Teams messages to find inbound attachments, consent to `ChannelMessage.Read.Group` separately in the intended teams.

### Configure selected-site access

1. Use the existing bot identity for Graph. In Entra, grant admin consent for Microsoft Graph **application** permission `Sites.Selected` on that app registration. [Selected permissions](https://learn.microsoft.com/en-us/graph/permissions-selected-overview)
2. With a separate administrator identity that has `Sites.FullControl.All`, grant the Graph app's **application (client) ID** the `write` role on the target SharePoint site via `POST /sites/{site-id}/permissions`. A delegated administrator also needs membership of the target site. [Create a site permission](https://learn.microsoft.com/en-us/graph/api/site-post-permissions?view=graph-rest-1.0)
3. Build the Teams app update with `--file-read-rsc`, the existing IDs and branding, and a higher package version. Publish the updated ZIP, then update the app in the intended team and consent to `File.Read.Group`. Verify the permission in the team's `permissionGrants` for the Graph app ID. [Teams app manifest](NEW_BOT.md#build-the-teams-package) · [Verify Teams RSC grants](https://learn.microsoft.com/en-us/microsoftteams/platform/graph-api/rsc/declare-resource-specific-consent-requirements#verify-the-rsc-permissions-granted-to-your-app)
4. Get a fresh app token, verify `filesFolder` resolves the intended channel, then use `teams_files` to upload a test file and verify the stored bytes and file card. Check each required channel type in the target tenant.

## Enable edited streaming for Teams

The adapter implements message edits; Hermes still needs streaming enabled for the selected profile. Both inspected versions accept a Teams-only override, which preserves other platforms' existing streaming behavior:

```yaml
display:
  platforms:
    teams:
      streaming: true
```

Merge this into the selected profile's existing `display` mapping. The gateway's streaming settings control buffering and transport; retain `transport: auto` or use `edit`. `extra.stream_edit_interval` limits this adapter's edit frequency. Keep sender authorization and the chosen mention policy; a live full-response test is still required.

Leave Azure Bot's **Enable Streaming Endpoint** switch disabled. This adapter accepts ordinary HTTP activities and streams visible replies by editing messages; it does not implement Bot Framework WebSocket streaming extensions. Verify the Teams channel is enabled and its owner-approved publication terms show `acceptedTerms: true`.

## Size and consent controls

| `platforms.teams.extra` setting | Default | Notes |
| --- | --- | --- |
| `max_file_bytes` | Channel: 104857600; personal: 20971520 | A supplied value changes both paths. The personal single-upload path is capped at 52428800 bytes. |
| `personal_file_consent_ttl_seconds` | 900 | Maximum 1800; expired pending bytes are released even without another request. |
| `personal_pending_files` | 8 | Maximum 32; includes uploads in progress. |
| `personal_pending_bytes` | 41943040 | Maximum 83886080; includes uploads in progress. |

Personal consent needs an active, known personal conversation and intended recipient. It does not replace channel Graph permissions and is not available for standalone channel tooling. The recipient must accept before bytes are uploaded. Wrong-user, wrong-chat, wrong-card, repeated, declined, and expired interactions cannot authorize the transfer.

## Preview, test, and switch

Validate without posting:

```console
hermes teams-post --post-json examples/status.json --chat-id "19:example@thread.tacv2" --validate-only
```

For an intentional live post, use a real test-channel ID and replace example links, then omit `--validate-only`. Use `--reply-to <root-message-id>` or the established threaded conversation ID to target a thread. Check the returned success state/message ID and inspect the resulting Teams post.

Complete the integration checks, apply the selected profile configuration, and use its existing gateway service lifecycle. If multiple profiles share one service, verify every profile reconnects after reload. Where the existing user systemd unit supports a drain-aware reload:

```console
systemctl --user reload hermes-gateway.service
```

Verify the selected adapter, profile identity, actual endpoint, and every shared profile. Do not create a second listener for the same endpoint. For dedicated services, use their documented lifecycle. Reconnection alone is not incoming-message acceptance.

## Update from the repository

This guide configures explicit updates; it creates no scheduler and does not enable Hermes's optional automatic-update settings. Do not assume a core Hermes upgrade also advances this plugin. For an unpinned checkout tracking `origin/main`, first retain the current commit/configuration, inspect local changes, and review/test the proposed revision in isolation. Keep deployment settings outside the checkout. Then run the selected runtime's command as the deployment user:

```console
hermes --profile <profile-name> plugins update hermes-teams
```

For this repository, updates use recorded Git provenance and the checkout's remote/upstream, not a manifest homepage. Both inspected updater generations use `--ff-only`, scanning, source metadata, and dependency handling, but their publication rules differ:

- Earlier updaters pull into the installed checkout. Caution findings are warnings; a dangerous scan can disable the plugin. Dependency failures can also be warnings. Local edits may be reapplied or left in Git stash if they conflict.
- Transactional updaters prepare a copy and admit its code and managed dependencies together. They can block a **caution** scan without offering an update-time acceptance prompt, leaving the installed tree unchanged. Newly declared dependencies can require separate interactive consent. A no-change update may still encounter the scan gate.

If a transactional updater blocks reviewed caution findings, use its supported reinstall path **after reviewing the complete scan, checking the candidate revision, and retaining the rollback backup**. Confirm `--yes-deps` appears in install help, then run:

```console
hermes --profile <profile-name> plugins install <recorded-source-URL> --force --yes-deps --no-enable
```

Use the same recorded source URL; for a new HTTPS installation it is `https://github.com/Shadoxity/hermes-teams.git`. `--force` accepts caution findings and permits replacement; it does not override dangerous findings. Keep scanning enabled. `--yes-deps` supplies the authorized dependency answer on versions that support it; omit that flag on older versions and follow their dependency workflow. On an active transactional replacement, `--no-enable` preserves its existing selection while avoiding the install command's immediate activation request; it is not a command to disable the plugin. Preserve local changes separately and verify the resulting commit. Pinned installations still need an explicit new `--ref`.

Initial `--no-deps` does not suppress dependency checks on a later update. Inspect command results, scanner findings, dependency outcomes, and enabled state rather than treating a completed command alone as proof of compatibility.

Before activating the updated code, verify the installed commit and plugin enabled state, review dependency/scan results, and run the isolated compatibility suite from the plugin root:

```console
<Hermes-runtime-python> scripts/test_with_hermes.py --hermes-source <Hermes-source-path>
```

Only after those checks pass, apply the existing gateway's verified service lifecycle and confirm every shared profile reconnects. Activation behavior varies: some install/enable/dashboard paths notify a running gateway automatically, while others need a service reload. Do not use immediate-enable actions before preflight, and inspect the selected runtime rather than assuming every plugin command waits for a manual restart. Keep the previous revision and protected configuration backup available for rollback; verify the intended Teams workflow separately when live testing is authorized.

## Diagnose missing inbound messages

The adapter logs ingress receipt/completion, SDK dispatch, and mention-required drops using bounded metadata. These entries exclude message text, attachment URLs, authorization headers, and exception bodies. Keep operational metadata private.

Correlate one intentional test's timestamp with the endpoint's ingress records and Azure Bot's channel diagnostics. Receipt followed by HTTP 401 points to authentication; SDK dispatch followed by a mention-required drop points to the mention gate. No endpoint receipt leaves delivery, routing, and edge filtering to investigate. A successful outbound post or an unauthenticated probe does not prove an incoming Teams message reached the adapter.

Azure's channel **Issues** view and existing `ABSBotRequests` logs can help distinguish `ChannelToBot` from `BotToChannel` requests. Resource logs require diagnostic routing and are not collected retrospectively. [Microsoft troubleshooting](https://learn.microsoft.com/en-us/azure/bot-service/bot-service-troubleshoot-general-problems?view=azure-bot-service-4.0), [Bot Service monitoring](https://learn.microsoft.com/en-us/azure/bot-service/monitor-bot-service?view=azure-bot-service-4.0)

## Rollback

1. Identify the affected profile and its existing service owner. For a shared gateway, preserve the other profiles and use its existing service lifecycle.
2. Restore the affected profile's saved plugin/configuration settings and saved bot identity/endpoint mapping: disable `hermes-teams`, re-enable bundled `teams-platform`, and retain `platforms.teams`. If manually reconstructing the old configuration, remove both the canonical `teams-platform` and any legacy `platforms/teams` disable entry for the bundled adapter. Restore the saved release symlink when rolling back to a prior custom release instead.
3. Restore the saved runtime/environment if dependency changes were made during deployment.
4. Run `systemctl --user reload hermes-gateway.service` when this is the verified service owner. Verify all shared profiles reconnect and the selected profile uses the intended restored `teams` factory, then check ordinary messaging. For a dedicated service elsewhere, use its documented lifecycle.

Keep uploaded SharePoint files and existing channel messages; rollback does not delete content. Leave plugin mapping data available for investigation. Review any newly granted Microsoft permissions separately with the tenant administrator; restoring a plugin configuration does not revoke them.
