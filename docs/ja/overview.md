![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](../../LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[English](../../README.md)**

# UAIP Agent Plugins

Unreal Engine 用プラグイン [Unreal AI Integration Platform（UAIP）](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/overview.md) と組み合わせて使う、AI エージェントアプリ向けのプラグイン集です。

| プラグイン | 対象 | できること | 状態 |
|---|---|---|---|
| [`uaip`](../../plugins/uaip/README.md) | Claude Code | UAIP の HTTP API を通して Unreal Editor の起動・操作・キャプチャ・テストを行う `/uaip:*` スキル | 公開済み |
| [`uaip-result-view`](../../plugins/uaip-result-view/README.md) | Claude Code | UAIP の MCP ツールの呼び出しを、会話の中で読みやすい要約として表示 | 公開済み |
| [UAIP result view for Paseo](../../paseo/README.md) | [Paseo](https://paseo.sh) | 同じ要約を Paseo に表示。キャプチャした画像のサムネイル付き | 未公開 |

それぞれ独立しているので、必要なものだけを入れてください。各プラグインの README は英語です。

## 必要な環境

どれも Windows（Win64）用で、Unreal Engine のプロジェクトに UAIP が入っている必要があります。

| プラグイン | 必要なもの |
|---|---|
| `uaip` | HTTP API を有効にした UAIP 1.2.0 以降（デモ版には HTTP API がありません）、Python 3.10 以降 |
| `uaip-result-view` | Mod に対応した Claude Code と、`uaip`、または `uaip-` か `uaip_` で始まる名前で登録した UAIP の MCP Bridge |
| UAIP result view for Paseo | Paseo 0.18.1 以降、UAIP 1.2.0 以降と、上と同じ名前で登録した UAIP の MCP Bridge |

## インストール

公開済みの zip は [プラグインのドキュメントの Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/releases) にあります。確認・インストール・更新の手順は、次のガイドを参照してください。

- [Claude Code Plugin](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/claude-code-plugin.md)
- [UAIP result view](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/uaip-result-view.md)

このリポジトリのソースは、公開済みの zip より新しいことがあります。

## リポジトリの構成

| パス | 内容 |
|---|---|
| `.claude-plugin/marketplace.json` | 2 つの Claude Code プラグインを載せた `uaip-tools` マーケットプレイス |
| `plugins/uaip/` | `/uaip:*` スキルと Python スクリプト |
| `plugins/uaip-result-view/` | Claude Code の Mod |
| `paseo/` | Paseo のプラグイン |

`paseo/shared/vendored/summary.ts` は `plugins/uaip-result-view/hooks/helpers/summary.ts` とバイト単位で同じ複製です。後者を編集してから複製してください。2 つが違うと Paseo のテストが失敗します。

Paseo のプラグインを確かめるには、`paseo/` で `npm ci`・`npm run typecheck`・`npm test` を実行します。

## ライセンス

[MIT](../../LICENSE) です。対象はこのリポジトリの内容だけです。Unreal Engine 用の UAIP プラグイン本体は別の製品で、ライセンスも別です。
