![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[日本語](docs/ja/overview.md)**

# UAIP Agent Plugins

Plugins for AI agent apps that work with the [Unreal AI Integration Platform (UAIP)](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document) plugin for Unreal Engine.

| Plugin | For | What it does | Status |
|---|---|---|---|
| [`uaip`](plugins/uaip/README.md) | Claude Code | `/uaip:*` skills that launch, operate, capture and test the Unreal Editor through the UAIP HTTP API | Released |
| [`uaip` for Codex](codex/uaip/README.md) | Codex | The same skills as `$uaip:*` | Available from this repository |
| [`uaip-result-view`](plugins/uaip-result-view/README.md) | Claude Code | Draws UAIP MCP tool calls in the transcript as readable summaries | Released |
| [UAIP result view for Paseo](paseo/README.md) | [Paseo](https://paseo.sh) | Draws the same summaries in Paseo, with thumbnails of captured images | Available from this repository |

The plugins are independent. Install only the ones you need.

## Requirements

All of them run on Windows (Win64) and need UAIP installed in your Unreal Engine project.

| Plugin | Needs |
|---|---|
| `uaip`, for either app | UAIP 1.2.0 or later with its HTTP API enabled (the demo build does not have it), and Python 3.10 or later |
| `uaip-result-view` | A Claude Code version that supports Mods, and a UAIP MCP bridge registered as `uaip`, or under a name that starts with `uaip-` or `uaip_` |
| UAIP result view for Paseo | Paseo 0.18.1 or later, UAIP 1.2.0 or later, and a UAIP MCP bridge registered under the same names as above |

## Guides

| Guide | Covers |
|---|---|
| [Claude Code Plugin](docs/en/claude-code-plugin.md) | Verifying, installing and using `uaip` in Claude Code |
| [Codex Plugin](docs/en/codex-plugin.md) | Installing and using `uaip` in Codex |
| [Result View](docs/en/uaip-result-view.md) | Installing and using `uaip-result-view` |
| [Paseo Plugin](docs/en/paseo-plugin.md) | Installing and using the Paseo plugin |
| [Changelog](docs/en/changelog.md) | What changed in each version |
| [Development](docs/en/development.md) | Changing the plugins in this repository |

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

Zips with checksums for each version of the Claude Code plugins are on the [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page. The source in this repository can be newer than those zips.

## License

[MIT](LICENSE). The license covers this repository only. The UAIP plugin for Unreal Engine is a separate product with its own license.
