**[日本語](../ja/changelog.md)** | [Back to README](../../README.md)

# Changelog

Each plugin uses its own version number, independent of the UAIP plugin and the MCP Bridge. Install and update directly from this repository. The zip archives on the [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page are past versions, up to Claude Code Plugin 1.1.0 and Result View 0.1.1.

Versions up to Claude Code Plugin 1.1.0 and Result View 0.1.1 were originally published in the [UAIP documentation repository](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document) and moved here in December 2026. The files are unchanged.

## Claude Code Plugin (`uaip`)

### 1.1.0 — 2026-11-26

**Changed**

- **`/uaip:scenario` now supports scenarios up to 1 MiB.** `exec.py` previously rejected scenarios over 64 KiB with exit code 2 before sending them. It now uses the editor's 1 MiB scenario cap, while the 64 KiB limit remains for single commands sent with `/uaip:exec`. UAIP plugins earlier than 1.3.0 still return HTTP 413 for scenarios over 64 KiB. See [Claude Code Plugin](claude-code-plugin.md).
- **The `uaip-tools` marketplace in the zip now also lists `uaip-result-view`.** That Mod ships in its own zip (`UAIP-ResultView-<version>.zip`); without it, `uaip-result-view` still appears in the marketplace and attempting to install it fails with "Source path does not exist". This plugin does not require it. When updating, delete only the `plugins/uaip` folder before extracting the new zip so that an installed `uaip-result-view` is preserved. See [Claude Code Plugin](claude-code-plugin.md).

### 1.0.0 — 2026-09-29

First public release, `1.0.0`. Eight `/uaip:*` skills (`uaip`, `launch`, `health`, `diag`, `exec`, `capture`, `test`, `scenario`) that let Claude Code drive, observe, and test a UE Editor project directly over UAIP's HTTP API — no MCP server configuration or separate MCP Bridge installation required. Each skill runs a single pre-approved, bundled Python script; the editor's own Capability grants and SafetyPolicy remain the security boundary for what a command may do, just as with every other transport. Before sending its authentication token, the plugin verifies that the target port belongs to this project's editor using the [instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/security.md#instance-proof) mechanism. Requires **UAIP 1.2.0 or later** with the HTTP API enabled (not MCP-only, not the demo build) and Python 3.10+. Distributed separately from both the UAIP plugin and the MCP Bridge as `UAIP-ClaudeCodePlugin-<version>.zip` on the Releases page (tag `ClaudeCodePlugin-v<X.Y.Z>`), under marketplace `uaip-tools` / plugin name `uaip`. See [Claude Code Plugin](claude-code-plugin.md) for installation, verification, exit codes, and comparison with the MCP Bridge.

## Result View (`uaip-result-view`)

### 0.1.1 — 2026-10-31

The Mod now also recognizes a UAIP MCP Bridge registered under the bare server name `uaip`, under a name using `_` instead of `-` (`uaip_MyProject`), and in any letter case (`UAIP-MyProject`). In 0.1.0, only names starting with lowercase `uaip-` were recognized, leaving calls to differently named bridges displayed as raw JSON. No other changes. See [Result View](uaip-result-view.md).

### 0.1.0 — 2026-10-16

First public release, `0.1.0`. A Claude Code Mod that renders UAIP MCP tool calls in the transcript as readable summaries — showing which command ran, success or the error code and message, artifacts, and scenario steps — instead of the first characters of the raw response JSON, with the main fields of `Result` tucked behind a Details toggle (expanded automatically on failure). Only the display changes; the result the model reads is unchanged. Intended for sessions that connect to UAIP through the MCP Bridge; it does not require the Claude Code Plugin. Distributed as `UAIP-ResultView-<version>.zip` on the Releases page (tag `ResultView-v<X.Y.Z>`), under the same `uaip-tools` marketplace as the Claude Code Plugin (plugin name `uaip-result-view`). Versioned `0.x` because the Claude Code Mod API it relies on is in early access. See [Result View](uaip-result-view.md).

The update steps for [Claude Code Plugin](claude-code-plugin.md) now delete only `plugins/uaip`, so that a Mod extracted into the same folder survives an update.

## Codex Plugin (`uaip`)

### 1.1.0 — 2026-12-17

First release for Codex: the eight `$uaip:*` skills, built from the same source as Claude Code Plugin 1.1.0 and running the same Python scripts. Its version starts at 1.1.0 to match. Requires **UAIP 1.2.0 or later** with the HTTP API enabled, and Python 3.10 or later. See [Codex Plugin](codex-plugin.md).

## Paseo Plugin (`uaip`)

### 0.1.0 — 2026-12-17

First release. Renders UAIP MCP tool calls in the Paseo timeline as summaries, with thumbnails of captured images. Only the display changes; the result the agent reads is unchanged. Requires **Paseo 0.18.1 or later** and UAIP 1.2.0 or later. See [Paseo Plugin](paseo-plugin.md).
