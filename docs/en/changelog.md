**[日本語](../ja/changelog.md)** | [Back to README](../../README.md)

# Changelog

Each plugin has its own version number, independent of the UAIP plugin and the MCP Bridge. Install and update directly from this repository. The zips on the [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page are past versions, up to Claude Code Plugin 1.1.0 and Result View 0.1.1.

Versions up to Claude Code Plugin 1.1.0 and Result View 0.1.1 were first published in the [UAIP documentation repository](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document) and moved here in December 2026. The files are unchanged.

## Claude Code Plugin (`uaip`)

### 1.1.0 — 2026-11-26

**Changed**

- **`/uaip:scenario` now sends a scenario up to 1 MiB.** `exec.py` used to refuse a scenario over 64 KiB with exit code 2 before sending it. It now applies the editor's scenario cap, 1 MiB, and the 64 KiB limit stays for a single command sent with `/uaip:exec`. A UAIP plugin earlier than 1.3.0 still answers 413 to a scenario over 64 KiB. See [Claude Code Plugin](claude-code-plugin.md).
- **The marketplace `uaip-tools` in the zip also lists `uaip-result-view`.** That Mod ships in its own zip (`UAIP-ResultView-<version>.zip`); without it, `uaip-result-view` still appears in the marketplace and installing it fails with "Source path does not exist". This plugin does not need it. To update, delete only the `plugins/uaip` folder before extracting the new zip, so that an installed `uaip-result-view` stays. See [Claude Code Plugin](claude-code-plugin.md).

### 1.0.0 — 2026-09-29

First public release, `1.0.0`. Eight `/uaip:*` skills (`uaip`, `launch`, `health`, `diag`, `exec`, `capture`, `test`, `scenario`) that let Claude Code drive, observe, and test a UE Editor project over UAIP's HTTP API directly — no MCP server configured, no separate MCP Bridge install. Each skill runs one pre-approved, bundled Python script; the editor's own Capability grants and SafetyPolicy remain the boundary for what a command may actually do, the same as every other transport. Before sending its authentication token, it verifies the target port is genuinely this project's editor using the new [instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/security.md#instance-proof) mechanism. Requires **UAIP 1.2.0 or later** with the HTTP API enabled (not MCP-only, not the demo build) and Python 3.10+. Distributed separately from both the plugin and the MCP Bridge, as `UAIP-ClaudeCodePlugin-<version>.zip` from the Releases page (tag `ClaudeCodePlugin-v<X.Y.Z>`), under marketplace `uaip-tools` / plugin name `uaip`. See [Claude Code Plugin](claude-code-plugin.md) for installation, verification, exit codes, and how it compares to the MCP Bridge.

## Result View (`uaip-result-view`)

### 0.1.1 — 2026-10-31

The Mod now also recognises a UAIP MCP Bridge registered under the server name `uaip` alone, under a name that continues with `_` instead of `-` (`uaip_MyProject`), and under any letter case (`UAIP-MyProject`). In 0.1.0 only a name starting with lowercase `uaip-` was recognised, so calls to a bridge registered any other way were left as raw JSON. Nothing else changes. See [Result View](uaip-result-view.md).

### 0.1.0 — 2026-10-16

First public release, `0.1.0`. A Claude Code Mod that draws UAIP MCP tool calls in the transcript as a summary — which command ran, success or the error code and message, artifacts, scenario steps — instead of the first characters of the raw response JSON, with the main fields of `Result` behind a Details button (already open when the call failed). Only the drawing changes; the result the model reads is unchanged. For sessions that reach UAIP through the MCP Bridge; it does not need the Claude Code Plugin. Distributed as `UAIP-ResultView-<version>.zip` from the Releases page (tag `ResultView-v<X.Y.Z>`), under the same marketplace `uaip-tools` as the Claude Code Plugin (plugin name `uaip-result-view`). Versioned `0.x` because the Claude Code Mod API it uses is early access. See [Result View](uaip-result-view.md).

The [Claude Code Plugin](claude-code-plugin.md)'s update steps now delete only `plugins/uaip`, so that the Mod extracted into the same folder survives an update.

## Codex Plugin (`uaip`)

### 1.1.0 — 2026-12-17

First release for Codex: the eight `$uaip:*` skills, composed from the same source as Claude Code Plugin 1.1.0 and running the same Python scripts. The number starts at 1.1.0 to match it. Needs **UAIP 1.2.0 or later** with the HTTP API enabled, and Python 3.10 or later. See [Codex Plugin](codex-plugin.md).

## Paseo Plugin (`uaip`)

### 0.1.0 — 2026-12-17

First release. Draws UAIP's MCP tool calls in the Paseo timeline as a summary, with thumbnails of the captured images. Only the drawing changes; the result the agent reads does not. Needs **Paseo 0.18.1 or later** and UAIP 1.2.0 or later. See [Paseo Plugin](paseo-plugin.md).
