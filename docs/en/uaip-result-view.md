**[日本語](../ja/uaip-result-view.md)** | [Back to README](../../README.md)

# Result View — Claude Code Mod (`uaip-result-view`)

A Claude Code Mod that renders the transcript rows of UAIP MCP tool calls as readable summaries.
By default, Claude Code shows only the first few characters of the response JSON for each call, making
it hard for anyone following the session to tell which command ran or how it ended. This Mod displays
a structured summary instead.
**Only the display changes: the result the model reads is left exactly as the bridge returned it.**

It is intended for sessions that connect to UAIP through the [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/connections.md#mcp-bridge) in Claude
Code. It does not require, and is not part of, the [Claude Code Plugin](claude-code-plugin.md)
(the `/uaip:*` skills that use the HTTP API); the two simply share a marketplace.

---

## What it shows

```
UAIP ▸ Execute  UAIP.Editor.Observation.CaptureActiveWindowImage
  ✓ Success
    📎 Image  MCP-…/Captures/CaptureActiveWindowImage-….png
    ▸ Details          ← opens the main fields of Result (already open when the call failed)
```

| Tool | Headline | Lines always shown below it |
|---|---|---|
| `uaip_execute` | `✓ Success`, or `✗ <ErrorCode>: <ErrorMessage>` in red | Artifacts (type and path) |
| `uaip_run_scenario` | `✓ Completed (n/n steps)` / `✗ Failed (n/m steps)` | One line per step and the artifact count |
| `uaip_get_editor_status` | `✓ Success · <State>` | `RecommendedAction` |
| Other bridge tools | Success or failure | Artifacts, if any |

- **Details** lists the fields of `Result` (or `Data`, for tools the bridge answers itself) as
  `Key: value`. Nested objects open one level, arrays show only their length, and at most 16
  lines are shown.
- The call line shows the command (or scenario) name and its arguments as `Key=Value`.
- When a result cannot be read, its first line of text is shown as is.

In the VS Code extension and the desktop app, the summary is rendered in the call's own row. In the
terminal, the call row is a single line and the summary is rendered in the result row below it.

---

## Requirements

- **Claude Code with Mod support.** The Mod API is marked **EARLY ACCESS** by Claude Code and may
  change between Claude Code releases; this is why the Mod is versioned `0.x`. If UAIP rows revert
  to raw JSON after a Claude Code update, start Claude Code with `claude --debug` and look for
  `ui.render (ToolUse)` lines in the log to see why rendering was rejected.
- **The UAIP MCP Bridge**, registered in Claude Code by its installer. The Mod recognizes a server
  named `uaip`, or any name starting with `uaip-` or `uaip_` in any letter case (such as
  `UAIP_MyProject`); calls to servers named otherwise are rendered normally. See
  [Claude Code](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/clients/claude-code.md) for the bridge setup.

---

## Installing

### From GitHub

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip-result-view@uaip-tools
```

Then restart Claude Code. To update, run `/plugin marketplace update uaip-tools` and
`/plugin update uaip-result-view@uaip-tools`, then restart Claude Code. New versions are
published exclusively through GitHub. To pin a specific version or try the development branch, see [Choosing a version](../../README.md#choosing-a-version).

If `uaip-tools` is already registered from an extracted zip archive, run
`/plugin marketplace remove uaip-tools` first. That also uninstalls any plugins installed from it, so
reinstall each plugin you use afterward.

### A past version, from a zip

The zip archives on the [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page
are past versions, up to 0.1.1. New versions are not distributed as zip archives.

The Mod ships in its own zip but belongs to the same `uaip-tools` marketplace as the
[Claude Code Plugin](claude-code-plugin.md). Both zips extract into the same
`UAIPClaudeCodePlugin` folder and carry the same marketplace file, so you can install either one
or both.

1. Download `UAIP-ResultView-<X.Y.Z>.zip` together with its `.sha256` file from the
   [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) (tag `ResultView-v<X.Y.Z>`), and check it — see
   [Verifying the download](#verifying-the-download) below.
2. Extract it into a permanent folder only you can write to, outside any UE project folder and
   outside Claude Code's working directory. If you already use the Claude Code Plugin, extract it
   into the folder you extracted that zip to.
3. If the `uaip-tools` marketplace is not registered yet, run
   `/plugin marketplace add <path to the extracted UAIPClaudeCodePlugin folder>`.
   Otherwise run `/plugin marketplace update uaip-tools`.
4. Run `/plugin install uaip-result-view@uaip-tools`, then restart Claude Code.

The marketplace file in each zip lists both plugins, whichever zip you extracted. Installing the one whose zip you
did not extract fails with "Source path does not exist"; nothing else is affected.

---

## Verifying the download

Each release with a zip has a `.sha256` file next to the zip, with two lines:

```
<sha-256 hex, lowercase>  UAIP-ResultView-<version>.zip
commit <the commit the release was built from>
```

The same SHA-256 is also recorded on this page (see [Release checksums](#release-checksums)
below), as a second, independent source. Compare both before trusting the zip:

```powershell
Get-FileHash UAIP-ResultView-<version>.zip -Algorithm SHA256
```

---

## Updating, or rolling back

If you installed from GitHub, update as described in [From GitHub](#from-github) above. To move from a
zip to a new version, run `/plugin marketplace remove uaip-tools` and install from GitHub. The steps
below replace one past zip with another.

1. Delete the `plugins/uaip-result-view` folder inside the extracted `UAIPClaudeCodePlugin`
   folder. Leave the rest of the folder alone: `plugins/uaip` belongs to the Claude Code Plugin.
2. Extract the zip for the version you want.
3. Run `/plugin marketplace update uaip-tools`, then `/plugin update uaip-result-view@uaip-tools`,
   then restart Claude Code.

---

## Release checksums

| Version | SHA-256 (`UAIP-ResultView-<version>.zip`) |
|---|---|
| 0.1.1 | `959d04947832f386ff486d971218e90908c4aa08de0f7032e9949eb138cb0d3b` |
| 0.1.0 | `8c30b0a40bc525e62bdbabdaf28ac629718fb9622c432ec0b59a9a6ea74cc39b` |

---

## License

MIT. The license text ships inside the release archive as `LICENSE`.
