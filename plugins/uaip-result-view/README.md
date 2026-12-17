# uaip-result-view

A Claude Code Mod that renders the transcript rows of UAIP MCP tool calls (the `uaip_*` tools of the
UAIP MCP Bridge) as readable summaries.
By default, those rows show only the first few characters of the response JSON, making it hard for
anyone following the session to tell which command ran or how it ended. This Mod displays a
structured summary instead.
**Only the display changes: the result the model reads is left exactly as the bridge returned it.**

It is separate from the `uaip` plugin (the skills that drive UAIP over HTTP). This Mod only affects
calls made through the UAIP MCP Bridge, and it does not require the `uaip` plugin.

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
  releases. If UAIP rows revert to raw JSON after a Claude Code update, start Claude Code with
  `claude --debug` and look for `ui.render (ToolUse)` lines in the log to see why rendering was
  rejected.
- The UAIP MCP Bridge, registered in Claude Code under the server name `uaip`, or a name starting
  with `uaip-` or `uaip_` (in any letter case, such as `UAIP_MyProject`). The bridge's installer
  registers a name of that form. Calls to servers named otherwise are rendered normally.

## Installing

Install from GitHub:

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip-result-view@uaip-tools
```

Then restart Claude Code.

## Updating

Run `/plugin marketplace update uaip-tools`, then `/plugin update uaip-result-view@uaip-tools`, then
restart Claude Code. New versions are published only through the GitHub repository. To install a past
version from its zip, see the [UAIP Result View guide](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/blob/main/docs/en/uaip-result-view.md#installing).

## The shape of a result

The text of an MCP result from the bridge takes one of two shapes:

- Tools the bridge answers itself (`uaip_get_editor_status` and others): the text is the UAIP response JSON.
- Commands the editor answers (`uaip_execute`, `uaip_run_scenario` and others): the text is another MCP
  result, `{"content":[{"type":"text","text":"<response JSON>"}]}`.

The parser (`hooks/helpers/summary.ts`) opens a result of the second shape before reading it, up to
three levels deep.
