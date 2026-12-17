![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](../../LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[English](../../README.md)**

# UAIP Agent Plugins

Unreal Engine 用プラグイン [Unreal AI Integration Platform（UAIP）](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/overview.md) と組み合わせて使う、AI エージェントアプリ向けのプラグイン集です。

| プラグイン | 対象 | できること | 状態 |
|---|---|---|---|
| [`uaip`](../../plugins/uaip/README.md) | Claude Code | UAIP の HTTP API を通して Unreal Editor の起動・操作・キャプチャ・テストを行う `/uaip:*` スキル | 公開済み |
| [Codex 版の `uaip`](../../codex/uaip/README.md) | Codex | 同じスキルを `$uaip:*` として使える | このリポジトリから導入可 |
| [`uaip-result-view`](../../plugins/uaip-result-view/README.md) | Claude Code | UAIP の MCP ツールの呼び出しを、会話の中で読みやすい要約として表示 | 公開済み |
| [UAIP result view for Paseo](../../paseo/README.md) | [Paseo](https://paseo.sh) | 同じ要約を Paseo に表示。キャプチャした画像のサムネイル付き | このリポジトリから導入可 |

それぞれ独立しているので、必要なものだけを入れてください。各プラグインの README は英語です。

## 必要な環境

どれも Windows（Win64）用で、Unreal Engine のプロジェクトに UAIP が入っている必要があります。

| プラグイン | 必要なもの |
|---|---|
| `uaip`（どちらのアプリでも） | HTTP API を有効にした UAIP 1.2.0 以降（デモ版には HTTP API がありません）、Python 3.10 以降 |
| `uaip-result-view` | Mod に対応した Claude Code と、`uaip`、または `uaip-` か `uaip_` で始まる名前で登録した UAIP の MCP Bridge |
| UAIP result view for Paseo | Paseo 0.18.1 以降、UAIP 1.2.0 以降と、上と同じ名前で登録した UAIP の MCP Bridge |

## ガイド

| ガイド | 内容 |
|---|---|
| [Claude Code Plugin](claude-code-plugin.md) | Claude Code 用の `uaip` の検証・インストール・使い方 |
| [Codex Plugin](codex-plugin.md) | Codex 用の `uaip` のインストール・使い方 |
| [Result View](uaip-result-view.md) | `uaip-result-view` のインストール・使い方 |
| [Paseo Plugin](paseo-plugin.md) | Paseo のプラグインのインストール・使い方 |
| [変更履歴](changelog.md) | 版ごとの変更点 |
| [開発](development.md) | このリポジトリのプラグインを変更する方法 |

## このリポジトリからのインストール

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

## 版を選ぶ

| 入れたいもの | 指定 |
|---|---|
| 安定版（推奨） | 指定なし。`main` ブランチが入ります。`main` が変わるのは、版を公開したときだけです |
| 特定の版に固定 | その版のタグ。`ClaudeCodePlugin-v<版>`・`CodexPlugin-v<版>`・`ResultView-v<版>`・`PaseoPlugin-v<版>` |
| 開発中の版 | `next` ブランチ。未完成の部分や不具合を含むことがあります |

```
# Claude Code
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins#ClaudeCodePlugin-v1.1.0

# Codex
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins --ref CodexPlugin-v1.1.0

# Paseo
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip --ref PaseoPlugin-v0.1.0
```

タグはリポジトリ全体を指します。タグから入れたプラグインはどれもその時点の版のままで、更新の操作をしても変わりません。

Claude Code と Codex で別のタグやブランチに切り替えるときは、先にマーケットプレイスの登録を外し（`/plugin marketplace remove uaip-tools` か `codex plugin marketplace remove uaip-tools`）、登録し直してからプラグインを入れ直します。Paseo では `paseo plugin update uaip --ref <タグかブランチ>` を実行します。

タグ `ClaudeCodePlugin-v1.0.0` と `ResultView-v0.1.0` の中身は、それぞれ次の版のものです。この 2 つの版は [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) の zip から入れてください。zip は Claude Code 用プラグインの過去の版のために残しているもので、新しい版の zip はありません。

## ライセンス

[MIT](../../LICENSE) です。対象はこのリポジトリの内容だけです。Unreal Engine 用の UAIP プラグイン本体は別の製品で、ライセンスも別です。
