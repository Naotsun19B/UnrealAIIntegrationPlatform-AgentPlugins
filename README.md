![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[日本語](docs/ja/overview.md)**

# UAIP Agent Plugins

Plugins for AI agent apps that work with the [Unreal AI Integration Platform (UAIP)](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document) plugin for Unreal Engine.

| Plugin | For | What it does | Status |
|---|---|---|---|
| [`uaip`](plugins/uaip/README.md) | Claude Code | `/uaip:*` skills that launch, operate, capture and test the Unreal Editor through the UAIP HTTP API | Released |
| [`uaip-result-view`](plugins/uaip-result-view/README.md) | Claude Code | Draws UAIP MCP tool calls in the transcript as readable summaries | Released |
| [UAIP result view for Paseo](paseo/README.md) | [Paseo](https://paseo.sh) | Draws the same summaries in Paseo, with thumbnails of captured images | Not released yet |

The plugins are independent. Install only the ones you need.

## Requirements

All of them run on Windows (Win64) and need UAIP installed in your Unreal Engine project.

| Plugin | Needs |
|---|---|
| `uaip` | UAIP 1.2.0 or later with its HTTP API enabled (the demo build does not have it), and Python 3.10 or later |
| `uaip-result-view` | A Claude Code version that supports Mods, and a UAIP MCP bridge registered as `uaip`, or under a name that starts with `uaip-` or `uaip_` |
| UAIP result view for Paseo | Paseo 0.18.1 or later, UAIP 1.2.0 or later, and a UAIP MCP bridge registered under the same names as above |

## Install

The released zips are on the [Releases page of the plugin documentation](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/releases). Each guide covers verifying, installing and updating:

- [Claude Code Plugin](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/claude-code-plugin.md)
- [UAIP result view](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/uaip-result-view.md)

The source in this repository can be newer than the released zips.

## Repository layout

| Path | Contents |
|---|---|
| `.claude-plugin/marketplace.json` | The `uaip-tools` marketplace, which lists the two Claude Code plugins |
| `plugins/uaip/` | The `/uaip:*` skills and their Python scripts |
| `plugins/uaip-result-view/` | The Claude Code Mod |
| `paseo/` | The Paseo plugin |

`paseo/shared/vendored/summary.ts` is a byte-for-byte copy of `plugins/uaip-result-view/hooks/helpers/summary.ts`. Edit the latter and copy it over. The Paseo tests fail if the two differ.

To check the Paseo plugin, run `npm ci`, `npm run typecheck` and `npm test` in `paseo/`.

## License

[MIT](LICENSE). The license covers this repository only. The UAIP plugin for Unreal Engine is a separate product with its own license.
