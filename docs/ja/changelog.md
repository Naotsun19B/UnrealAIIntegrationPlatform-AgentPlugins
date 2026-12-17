**[English](../en/changelog.md)** | [概要に戻る](overview.md)

# 変更履歴

各プラグインは独立したバージョン番号を使用しており、UAIP プラグイン本体や MCP Bridge のバージョンとは連動しません。インストールと更新はこのリポジトリから直接行います。[Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) ページの zip ファイルは過去のバージョン（Claude Code Plugin 1.1.0 および Result View 0.1.1 まで）です。

Claude Code Plugin 1.1.0 および Result View 0.1.1 までのバージョンは、[UAIP ドキュメントリポジトリ](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/overview.md)で公開していたものを、2026 年 12 月にここへ移行しました。ファイルの内容は変更していません。

## Claude Code Plugin（`uaip`）

### 1.1.0 — 2026-11-26

**変更**

- **`/uaip:scenario` が最大 1 MiB までのシナリオを送信できるようになりました。** 従来の `exec.py` は 64 KiB を超えるシナリオを送信前に終了コード 2 で拒否していましたが、エディタ側のシナリオ上限である 1 MiB で判定するようになりました。`/uaip:exec` で送信する単発コマンドの上限は 64 KiB のままです。1.3.0 より前の UAIP プラグインでは、64 KiB を超えるシナリオに対して引き続き HTTP 413 が返されます。詳細は [Claude Code Plugin](claude-code-plugin.md) を参照してください。
- **zip に含まれるマーケットプレイス `uaip-tools` に `uaip-result-view` も記載されるようになりました。** この Mod は別の zip（`UAIP-ResultView-<version>.zip`）で配布しています。その zip を展開していなくても `uaip-result-view` はマーケットプレイスに表示され、インストールを試みると「Source path does not exist」で失敗します。本プラグインはこの Mod を必要としません。更新する際は、新しい zip を展開する前に `plugins/uaip` フォルダだけを削除し、インストール済みの `uaip-result-view` を残してください。詳細は [Claude Code Plugin](claude-code-plugin.md) を参照してください。

### 1.0.0 — 2026-09-29

初回公開リリース（`1.0.0`）です。Claude Code から UAIP の HTTP API に直接アクセスし、UE Editor プロジェクトを操作・観測・テストできる 8 つの `/uaip:*` スキル（`uaip`・`launch`・`health`・`diag`・`exec`・`capture`・`test`・`scenario`）を提供します。MCP サーバーの設定や別途の MCP Bridge インストールは不要です。各スキルは事前承認済みの同梱 Python スクリプトを 1 本実行し、コマンドが実際に実行できる範囲は他のトランスポートと同様、エディタ自身の Capability 付与と SafetyPolicy によって制御されます。認証トークンを送信する前に、[instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/security.md#instance-proof) 機構で対象ポートが本当にこのプロジェクトのエディタであることを検証します。HTTP API を有効にした **UAIP 1.2.0 以降**（MCP 専用モード・デモ版は不可）と Python 3.10 以降が必要です。UAIP プラグイン本体・MCP Bridge のいずれとも別配布で、Releases から `UAIP-ClaudeCodePlugin-<version>.zip`（タグ `ClaudeCodePlugin-v<X.Y.Z>`）、マーケットプレイス `uaip-tools` / プラグイン名 `uaip` として提供します。インストール手順・検証方法・終了コード・MCP Bridge との使い分けは [Claude Code Plugin](claude-code-plugin.md) を参照してください。

## Result View（`uaip-result-view`）

### 0.1.1 — 2026-10-31

サーバー名 `uaip` 単体で登録された UAIP MCP Bridge、`-` の代わりに `_` を含む名前（`uaip_MyProject`）、大文字を含む名前（`UAIP-MyProject`）も認識するようになりました。0.1.0 では小文字の `uaip-` で始まる名前のみを認識していたため、それ以外の名前で登録されたブリッジへの呼び出しは生の JSON のまま表示されていました。その他の変更はありません。詳細は [Result View](uaip-result-view.md) を参照してください。

### 0.1.0 — 2026-10-16

初回公開リリース（`0.1.0`）です。UAIP の MCP ツール呼び出しを、生の応答 JSON の先頭ではなく要約（実行したコマンド、成否またはエラーコードとメッセージ、Artifact、シナリオの各ステップ）としてトランスクリプトに表示する Claude Code 用 Mod です。`Result` の主要フィールドは Details ボタンから展開できます（失敗時は最初から展開されます）。変わるのは表示のみで、モデルが受け取る結果は変わりません。MCP Bridge 経由で UAIP を利用するセッション向けであり、Claude Code Plugin は不要です。Releases（タグ `ResultView-v<X.Y.Z>`）から `UAIP-ResultView-<version>.zip` として配布し、Claude Code Plugin と同じマーケットプレイス `uaip-tools` に属します（プラグイン名 `uaip-result-view`）。利用している Claude Code の Mod API が EARLY ACCESS であるため、バージョンは `0.x` としています。詳細は [Result View](uaip-result-view.md) を参照してください。

あわせて、[Claude Code Plugin](claude-code-plugin.md) の更新手順を `plugins/uaip` フォルダのみ削除する形に変更しました。同じフォルダに展開した Mod が更新時に消えないようにするためです。

## Codex Plugin（`uaip`）

### 1.1.0 — 2026-12-17

Codex 向けの初回公開リリースです。8 つの `$uaip:*` スキルを Claude Code Plugin 1.1.0 と共通のソースから生成し、同じ Python スクリプトを実行します。バージョン番号はそれに揃えて 1.1.0 から開始しています。HTTP API を有効にした **UAIP 1.2.0 以降**と Python 3.10 以降が必要です。詳細は [Codex Plugin](codex-plugin.md) を参照してください。

## Paseo Plugin（`uaip`）

### 0.1.0 — 2026-12-17

初回公開リリースです。UAIP の MCP ツール呼び出しを Paseo のタイムライン上に要約として表示し、キャプチャした画像のサムネイルを表示します。変わるのは表示のみで、エージェントが受け取る結果は変わりません。**Paseo 0.18.1 以降**と UAIP 1.2.0 以降が必要です。詳細は [Paseo Plugin](paseo-plugin.md) を参照してください。
