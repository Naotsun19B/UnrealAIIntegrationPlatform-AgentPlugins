# uaip-result-view

A Claude Code Mod that redraws the transcript rows of UAIP MCP tool calls (the `uaip_*` tools of the
UAIP MCP bridge).
By default those rows show only the first characters of the response JSON, so a person following the
session cannot tell which command ran or how it ended. This Mod draws a summary instead.
**Only the drawing changes: the result the model reads is left exactly as the bridge returned it.**

It is separate from the `uaip` plugin (the skills that drive UAIP over HTTP). This Mod only affects
calls made through the UAIP MCP bridge, and it does not need the `uaip` plugin.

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
| `uaip_run_scenario` | `✓ Completed (n/n steps)` / `✗ Failed (n/m steps)` | One line per step (`✓ name` / `✗ name — code: message`) and the artifact count |
| `uaip_get_editor_status` | `✓ Success · <State>` | `RecommendedAction` |
| Other bridge tools | Success or failure | Artifacts, if any |

- Details lists the fields of `Result` (or `Data`, for tools the bridge answers itself such as
  `uaip_get_editor_status`) as `Key: value`. Nested objects open one level (`Lock.Present: false`),
  arrays show only their length, and at most 16 lines are shown.
- The call line shows the command (or scenario) name and its arguments as `Key=Value`. The `Params`
  of `uaip_execute` are flattened into that list.
- When the result cannot be read, its first line of text is shown as is.

## Surfaces

| Surface | How it is drawn |
|---|---|
| VS Code / desktop | The call row (`ToolUse`) draws the result too, because these surfaces draw a result inside its call row and never use `ToolResult` |
| Terminal | The call row is one line; the result is drawn in the `ToolResult` row |

## Requirements

- Claude Code with Mod support. The Mod API is marked EARLY ACCESS and may change between Claude Code
  releases. If UAIP rows go back to raw JSON after a Claude Code update, start Claude Code with
  `claude --debug` and look for the `ui.render (ToolUse)` lines in the log: they say why the drawn
  tree was rejected.
- The UAIP MCP bridge, registered in Claude Code under the server name `uaip`, or a name that starts
  with `uaip-` or `uaip_` (in any letter case, such as `UAIP_MyProject`). The bridge's installer
  registers a name of that form. Calls to a server named any other way are drawn as usual.

## Installing

Install from GitHub:

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip-result-view@uaip-tools
```

Then restart Claude Code. Or install from a release zip, as below, to pin a version and check its SHA-256.

This Mod ships in its own zip, `UAIP-ResultView-<version>.zip`, but belongs to the same `uaip-tools`
marketplace as the `uaip` plugin. Both zips extract into the same `UAIPClaudeCodePlugin` folder and
carry the same marketplace file, so you can install either one or both.

1. Download the zip together with its `.sha256` file from the
   [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page and check it: the SHA-256 printed by
   `Get-FileHash UAIP-ResultView-<version>.zip -Algorithm SHA256` must match the first line of the
   `.sha256` file.
2. Extract it into a permanent folder only you can write to. If you already use the `uaip` plugin,
   extract into the folder you extracted that zip to.
3. If the `uaip-tools` marketplace is not registered yet, run
   `/plugin marketplace add <path to the extracted UAIPClaudeCodePlugin folder>`.
   Otherwise run `/plugin marketplace update uaip-tools`.
4. Run `/plugin install uaip-result-view@uaip-tools`, then restart Claude Code.

The marketplace lists both plugins whichever zip you extracted. Installing the one whose zip you did
not extract fails with "Source path does not exist"; nothing else is affected.

## Updating, or rolling back

1. Delete the `plugins/uaip-result-view` folder inside the extracted `UAIPClaudeCodePlugin` folder.
   Leave the rest of the folder alone: `plugins/uaip` belongs to the other zip.
2. Extract the zip for the version you want.
3. Run `/plugin marketplace update uaip-tools`, then `/plugin update uaip-result-view@uaip-tools`,
   then restart Claude Code.

## The shape of a result

The text of an MCP result from the bridge takes one of two shapes:

- Tools the bridge answers itself (`uaip_get_editor_status` and others): the text is the UAIP response JSON.
- Commands the editor answers (`uaip_execute`, `uaip_run_scenario` and others): the text is another MCP
  result, `{"content":[{"type":"text","text":"<response JSON>"}]}`.

The parser (`hooks/helpers/summary.ts`) opens a result of the second shape before reading it, up to
three levels deep.
