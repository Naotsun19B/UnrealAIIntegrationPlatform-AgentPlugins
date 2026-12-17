![Platform](https://img.shields.io/badge/Platform-Windows%20x64-blue)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](../../LICENSE)
![UAIP](https://img.shields.io/badge/UAIP-1.2.0%2B-0e1128)

**[English](../../README.md)**

# UAIP Agent Plugins

Unreal Engine 用プラグイン [Unreal AI Integration Platform（UAIP）](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/overview.md) と組み合わせて使う、AI エージェントアプリ向けのプラグイン集です。

| プラグイン | 対象 | できること | 状態 |
|---|---|---|---|
| [`uaip`](../../plugins/uaip/README.md) | Claude Code | UAIP の HTTP API を通じて Unreal Editor の起動・操作・キャプチャ・テストを行う `/uaip:*` スキル | 公開済み |
| [Codex 版 `uaip`](../../codex/uaip/README.md) | Codex | 同じスキルを `$uaip:*` として利用可能 | このリポジトリからインストール可 |
| [`uaip-result-view`](../../plugins/uaip-result-view/README.md) | Claude Code | UAIP の MCP ツール呼び出しを、会話の中で読みやすい要約として表示 | 公開済み |
| [UAIP result view for Paseo](../../paseo/README.md) | [Paseo](https://paseo.sh) | 同じ要約を Paseo に表示（キャプチャした画像のサムネイル付き） | このリポジトリからインストール可 |

各プラグインは独立しているため、必要なものだけをインストールしてください。各プラグインの README は英語で記述されています。

## 必要な環境

いずれのプラグインも Windows（Win64）専用で、Unreal Engine プロジェクトに UAIP が導入されている必要があります。

| プラグイン | 必要な環境 |
|---|---|
| `uaip`（Claude Code / Codex 共通） | HTTP API を有効にした UAIP 1.2.0 以降（デモ版では HTTP API を利用できません）、Python 3.10 以降 |
| `uaip-result-view` | Mod に対応した Claude Code、`uaip` または `uaip-` / `uaip_` で始まる名前で登録された UAIP MCP Bridge |
| UAIP result view for Paseo | Paseo 0.18.1 以降、UAIP 1.2.0 以降、上記と同じ命名規則で登録された UAIP MCP Bridge |

## ガイド

| ガイド | 内容 |
|---|---|
| [Claude Code Plugin](claude-code-plugin.md) | Claude Code 用 `uaip` の検証・インストール・使い方 |
| [Codex Plugin](codex-plugin.md) | Codex 用 `uaip` のインストール・使い方 |
| [Result View](uaip-result-view.md) | `uaip-result-view` のインストール・使い方 |
| [Paseo Plugin](paseo-plugin.md) | Paseo プラグインのインストール・使い方 |
| [変更履歴](changelog.md) | バージョンごとの変更点 |
| [開発](development.md) | このリポジトリのプラグインを開発・変更する方法 |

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

| 目的 | 指定方法 |
|---|---|
| 安定版（推奨） | 指定なし。`main` ブランチがインストールされます。`main` は新バージョンの公開時のみ更新されます |
| 特定バージョンに固定 | 対象バージョンのタグ（`ClaudeCodePlugin-v<version>` / `CodexPlugin-v<version>` / `ResultView-v<version>` / `PaseoPlugin-v<version>`） |
| 開発中のバージョン | `next` ブランチ。未完成の機能や不具合を含む場合があります |

```
# Claude Code
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins#ClaudeCodePlugin-v1.1.0

# Codex
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins --ref CodexPlugin-v1.1.0

# Paseo
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip --ref PaseoPlugin-v0.1.0
```

タグはリポジトリ全体のスナップショットを指します。タグを指定してインストールしたプラグインはその時点のバージョンに固定され、更新操作を行っても変わりません。

Claude Code や Codex で別のタグまたはブランチに切り替える場合は、先にマーケットプレイスの登録を削除し（`/plugin marketplace remove uaip-tools` または `codex plugin marketplace remove uaip-tools`）、再登録してからプラグインを再インストールしてください。Paseo の場合は `paseo plugin update uaip --ref <タグまたはブランチ>` を実行します。

なお、タグ `ClaudeCodePlugin-v1.0.0` と `ResultView-v0.1.0` の中身は、それぞれ次のバージョンのファイルになっています。これら 2 つのバージョンを利用する場合は、[Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) ページの zip ファイルからインストールしてください。zip ファイルは Claude Code 用プラグインの過去バージョンのために残しており、新バージョンでは提供しません。

## ライセンス

[MIT](../../LICENSE) です。対象はこのリポジトリの内容のみです。Unreal Engine 用の UAIP プラグイン本体は別製品であり、独自のライセンスが適用されます。
