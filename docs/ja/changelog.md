**[English](../en/changelog.md)** | [概要に戻る](overview.md)

# 変更履歴

プラグインごとに独立した版の番号を使い、UAIP プラグインや MCP Bridge の版とは連動しません。導入と更新はこのリポジトリから直接行います。[Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) の zip は過去の版（Claude Code Plugin 1.1.0 と Result View 0.1.1 まで）です。

Claude Code Plugin 1.1.0 と Result View 0.1.1 までの版は、[UAIP のドキュメントのリポジトリ](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/overview.md)で公開し、2026 年 12 月にここへ移しました。ファイルの内容は変えていません。

## Claude Code Plugin（`uaip`）

### 1.1.0 — 2026-11-26

**変更**

- **`/uaip:scenario` が 1 MiB までのシナリオを送るようになりました。** `exec.py` は、64 KiB を超えるシナリオを送る前に終了コード 2 で拒否していました。今後はエディタのシナリオの上限である 1 MiB で判定します。`/uaip:exec` で送る単発のコマンドは 64 KiB のままです。1.3.0 より前の UAIP プラグインは、64 KiB を超えるシナリオに引き続き 413 を返します。[Claude Code Plugin](claude-code-plugin.md) を参照してください。
- **zip に含まれるマーケットプレイス `uaip-tools` に `uaip-result-view` も載るようになりました。** この Mod は別の zip（`UAIP-ResultView-<version>.zip`）で配布しています。その zip が無くても `uaip-result-view` はマーケットプレイスに表示され、インストールすると「Source path does not exist」で失敗します。本プラグインはこの Mod を必要としません。更新するときは、新しい zip を展開する前に `plugins/uaip` フォルダーだけを削除し、インストール済みの `uaip-result-view` を残してください。[Claude Code Plugin](claude-code-plugin.md) を参照してください。

### 1.0.0 — 2026-09-29

初回公開リリース、`1.0.0`。Claude Code から UAIP の HTTP API に直接アクセスして UE Editor プロジェクトを操作・観測・テストできる8つの `/uaip:*` スキル（`uaip`・`launch`・`health`・`diag`・`exec`・`capture`・`test`・`scenario`）— MCP サーバーの設定も、別途の MCP Bridge インストールも不要です。各スキルは事前承認済みの同梱 Python スクリプトを1本実行し、コマンドが実際に何をできるかの境界は他のトランスポートと同じく、エディタ自身の Capability 付与と SafetyPolicy です。認証トークンを送る前に、[instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/security.md#instance-proof) 機構で対象ポートが本当にこのプロジェクトのエディタかを確認します。**UAIP 1.2.0 以降**が HTTP API を有効にして動作していること（MCP 専用・デモ版は不可）と Python 3.10+ が必要です。プラグイン本体・MCP Bridge のいずれとも別配布で、Releases から `UAIP-ClaudeCodePlugin-<version>.zip`（タグ `ClaudeCodePlugin-v<X.Y.Z>`）、マーケットプレイス `uaip-tools` / プラグイン名 `uaip` として配布します。インストール手順・検証方法・終了コード・MCP Bridge との使い分けは [Claude Code Plugin](claude-code-plugin.md) を参照してください。

## Result View（`uaip-result-view`）

### 0.1.1 — 2026-10-31

サーバー名 `uaip` だけで登録した UAIP の MCP Bridge、`-` の代わりに `_` で続く名前（`uaip_MyProject`）、大文字を含む名前（`UAIP-MyProject`）も認識するようにしました。0.1.0 は小文字の `uaip-` で始まる名前だけを認識していたため、それ以外の名前で登録したブリッジへの呼び出しは生の JSON のまま表示されていました。ほかに変更はありません。詳細は [Result View](uaip-result-view.md) を参照してください。

### 0.1.0 — 2026-10-16

初の公開版 `0.1.0`。UAIP の MCP ツール呼び出しを、生の応答 JSON の先頭ではなく要約（呼んだコマンド、成否またはエラーコードとメッセージ、Artifacts、シナリオのステップ）でトランスクリプトに描く Claude Code の Mod です。`Result` の主要フィールドは Details ボタンで開きます（失敗時は最初から開いています）。変わるのは描画だけで、モデルが読む結果は変わりません。MCP Bridge 経由で UAIP を使うセッション向けで、Claude Code Plugin は不要です。Releases（タグ `ResultView-v<X.Y.Z>`）から `UAIP-ResultView-<version>.zip` として配布し、Claude Code Plugin と同じ marketplace `uaip-tools` に属します（プラグイン名 `uaip-result-view`）。使っている Claude Code の Mod API が EARLY ACCESS のため、版は `0.x` です。詳細は [Result View](uaip-result-view.md) を参照してください。

[Claude Code Plugin](claude-code-plugin.md) の更新手順は、`plugins/uaip` だけを削除する形に変わりました。同じフォルダに展開した Mod が更新で消えないようにするためです。

## Codex Plugin（`uaip`）

### 1.1.0 — 2026-12-17

Codex 向けの初の公開版です。8 つの `$uaip:*` スキルを、Claude Code Plugin 1.1.0 と同じ原本から作り、同じ Python スクリプトを実行します。版の番号はそれにそろえて 1.1.0 から始めます。HTTP API を有効にした **UAIP 1.2.0 以降**と Python 3.10 以降が必要です。詳細は [Codex Plugin](codex-plugin.md) を参照してください。

## Paseo Plugin（`uaip`）

### 0.1.0 — 2026-12-17

初の公開版です。UAIP の MCP ツール呼び出しを、Paseo のタイムラインに要約と撮影画像のサムネイルで描きます。変わるのは描画だけで、エージェントが読む結果は変わりません。**Paseo 0.18.1 以上**と UAIP 1.2.0 以降が必要です。詳細は [Paseo Plugin](paseo-plugin.md) を参照してください。
