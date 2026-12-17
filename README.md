![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[日本語](docs/ja/overview.md)**

# UAIP Agent Plugins

Plugins for AI agent apps that work with the [Unreal AI Integration Platform (UAIP)](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document) plugin for Unreal Engine.

| Plugin | For | What it does | Status |
|---|---|---|---|
| [`uaip`](plugins/uaip/README.md) | Claude Code | `/uaip:*` skills to launch, operate, capture, and test the Unreal Editor through the UAIP HTTP API | Released |
| [`uaip` for Codex](codex/uaip/README.md) | Codex | The same skills exposed as `$uaip:*` | Available from this repository |
| [`uaip-result-view`](plugins/uaip-result-view/README.md) | Claude Code | Displays UAIP MCP tool calls in the transcript as readable summaries | Released |
| [UAIP result view for Paseo](paseo/README.md) | [Paseo](https://paseo.sh) | Displays the same summaries in Paseo, with thumbnails of captured images | Available from this repository |

The plugins are independent. Install only the ones you need.

## Requirements

All plugins run on Windows (Win64) and require UAIP to be installed in your Unreal Engine project.

| Plugin | Requirements |
|---|---|
| `uaip` (Claude Code or Codex) | UAIP 1.2.0 or later with the HTTP API enabled (not available in the demo build), and Python 3.10 or later |
| `uaip-result-view` | A Claude Code version with Mod support, and a UAIP MCP Bridge registered as `uaip` or with a name starting with `uaip-` or `uaip_` |
| UAIP result view for Paseo | Paseo 0.18.1 or later, UAIP 1.2.0 or later, and a UAIP MCP Bridge registered under the same naming convention as above |

## Guides

| Guide | Covers |
|---|---|
| [Claude Code Plugin](docs/en/claude-code-plugin.md) | Verifying, installing, and using `uaip` in Claude Code |
| [Codex Plugin](docs/en/codex-plugin.md) | Installing and using `uaip` in Codex |
| [Result View](docs/en/uaip-result-view.md) | Installing and using `uaip-result-view` |
| [Paseo Plugin](docs/en/paseo-plugin.md) | Installing and using the Paseo plugin |
| [Changelog](docs/en/changelog.md) | Release notes for each version |
| [Development](docs/en/development.md) | Developing and modifying the plugins in this repository |

## Install from this repository

Claude Code:

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip@uaip-tools
/plugin install uaip-result-view@uaip-tools
```

Codex:

```
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
codex plugin add uaip@uaip-tools
```

Paseo:

```
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip
```

## Choosing a version

| What you want | What to specify |
|---|---|
| The stable version (recommended) | Nothing. You get the `main` branch, which is updated only when a new version is published |
| A pinned version | The release tag for that version: `ClaudeCodePlugin-v<version>`, `CodexPlugin-v<version>`, `ResultView-v<version>`, or `PaseoPlugin-v<version>` |
| The development version | The `next` branch (may be incomplete or unstable) |

```
# Claude Code
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins#ClaudeCodePlugin-v1.1.0

# Codex
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins --ref CodexPlugin-v1.1.0

# Paseo
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip --ref PaseoPlugin-v0.1.0
```

Because a tag snapshots the entire repository, any plugin installed from a tag stays pinned to that version and is not affected by updates.

To switch to another tag or branch in Claude Code or Codex, remove the marketplace first (`/plugin marketplace remove uaip-tools` or `codex plugin marketplace remove uaip-tools`), then add it again and reinstall the plugins. In Paseo, run `paseo plugin update uaip --ref <tag or branch>`.

Note that the tags `ClaudeCodePlugin-v1.0.0` and `ResultView-v0.1.0` point to the files of the subsequent version. To install those two versions, use the zip archives on the [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page, which are kept for past versions of the Claude Code plugins. New versions are not distributed as zip archives.

## License

[MIT](LICENSE). This license covers this repository only. The UAIP plugin for Unreal Engine is a separate product with its own license.
