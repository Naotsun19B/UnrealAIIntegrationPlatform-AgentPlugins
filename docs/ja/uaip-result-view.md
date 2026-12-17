**[English](../en/uaip-result-view.md)** | [概要に戻る](overview.md)

# Result View — Claude Code の Mod（`uaip-result-view`）

UAIP の MCP ツール呼び出しをトランスクリプト上で読みやすく表示する Claude Code 用 Mod です。Claude Code の
既定の表示では、呼び出しごとに応答 JSON の先頭数文字しか表示されないため、セッションを追っている人にはどのコマンドが
実行され、どう終わったかが分かりにくくなります。この Mod は、その行を分かりやすい要約として表示します。
**変わるのは表示のみで、モデルが受け取る結果はブリッジが返したままです。**

Claude Code から [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/connections.md#mcp-bridge) 経由で UAIP を利用するセッション向けです。
[Claude Code Plugin](claude-code-plugin.md)（HTTP API を使用する `/uaip:*` スキル群）は不要で、その一部でもありません。
両者が共有しているのはマーケットプレイスのみです。

---

## 表示

```
UAIP ▸ Execute  UAIP.Editor.Observation.CaptureActiveWindowImage
  ✓ Success
    📎 Image  MCP-…/Captures/CaptureActiveWindowImage-….png
    ▸ Details          ← 押すと Result の主要フィールドを開く（失敗時は最初から開いている）
```

| ツール | 見出し | その下に常に出る行 |
|---|---|---|
| `uaip_execute` | `✓ Success`、または赤字の `✗ <ErrorCode>: <ErrorMessage>` | Artifacts（種類とパス） |
| `uaip_run_scenario` | `✓ Completed (n/n steps)` / `✗ Failed (n/m steps)` | ステップごとの行と Artifact の件数 |
| `uaip_get_editor_status` | `✓ Success · <State>` | `RecommendedAction` |
| その他のブリッジツール | 成否 | Artifacts があれば |

- **Details** には、`Result`（ブリッジ自身が応答するツールでは `Data`）の各フィールドが `Key: value` 形式で表示されます。
  ネストされたオブジェクトは 1 階層だけ展開され、配列は要素数のみが表示されます（最大 16 行）。
- 呼び出し行には、コマンド名（またはシナリオ名）と引数が `Key=Value` 形式で表示されます。
- 結果を解析できなかった場合は、テキストの 1 行目がそのまま表示されます。

VS Code 拡張とデスクトップアプリでは、要約は呼び出し行の中に表示されます。ターミナルでは、呼び出し行は
1 行で表示され、要約はその下の結果行に表示されます。

---

## 動作環境

- **Mod に対応した Claude Code**。Mod API は Claude Code 側で **EARLY ACCESS** 扱いとなっており、Claude Code の
  リリースごとに仕様が変わる可能性があります。この Mod のバージョンを `0.x` としているのはそのためです。Claude Code の更新後に UAIP の行が
  生の JSON 表示に戻った場合は、`claude --debug` で起動し、ログ内の `ui.render (ToolUse)` の行を確認してください。描画が
  拒否された理由が記録されています。
- **UAIP MCP Bridge**（インストーラーで Claude Code に登録済みのもの）。この Mod が認識するサーバー名は、`uaip`
  単体、または `uaip-` / `uaip_` で始まる名前です（大文字・小文字は区別しません。例: `UAIP_MyProject`）。
  それ以外の名前のサーバーへの呼び出しは通常どおり表示されます。ブリッジのセットアップ手順は
  [Claude Code](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/clients/claude-code.md) を参照してください。

---

## インストール

### GitHub から

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip-result-view@uaip-tools
```

実行後に Claude Code を再起動してください。更新するときは `/plugin marketplace update uaip-tools` と
`/plugin update uaip-result-view@uaip-tools` を実行し、Claude Code を再起動します。新しいバージョンは
この方法のみで配布します。バージョンを固定する方法や開発中バージョンを試す方法は、[版を選ぶ](overview.md#版を選ぶ) を参照してください。

展開した zip から `uaip-tools` を登録済みの場合は、先に `/plugin marketplace remove uaip-tools` を実行して
ください。そこからインストールしたプラグインも一緒に削除されるため、利用するプラグインを再インストールしてください。

### 過去の版を zip から

[Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) の zip ファイルは
0.1.1 までの過去のバージョンです。新しいバージョンの zip ファイルは提供しません。

この Mod の zip は Claude Code Plugin とは別ですが、[Claude Code Plugin](claude-code-plugin.md) と同じ `uaip-tools`
マーケットプレイスに属します。2 つの zip は同じ `UAIPClaudeCodePlugin` フォルダに展開され、同じマーケットプレイス定義
ファイルを含むため、どちらか一方だけでも両方でもインストールできます。

1. [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases)（タグ `ResultView-v<X.Y.Z>`）から
   `UAIP-ResultView-<X.Y.Z>.zip` と `.sha256` ファイルをダウンロードし、検証します（下記
   [ダウンロードの検証](#ダウンロードの検証) 参照）。
2. 自分だけが書き込める恒久的なフォルダに展開します。UE プロジェクトフォルダや Claude Code の作業
   ディレクトリの外にしてください。すでに Claude Code Plugin を利用している場合は、その zip を展開したフォルダと同じ場所に
   展開します。
3. `uaip-tools` マーケットプレイスをまだ登録していない場合は
   `/plugin marketplace add <展開した UAIPClaudeCodePlugin フォルダのパス>` を実行します。
   登録済みの場合は `/plugin marketplace update uaip-tools` を実行します。
4. `/plugin install uaip-result-view@uaip-tools` を実行し、Claude Code を再起動します。

どちらの zip を展開しても、マーケットプレイスには両方のプラグインが表示されます。展開していない方の zip の
プラグインをインストールしようとすると「Source path does not exist」で失敗しますが、それ以外の動作には影響しません。

---

## ダウンロードの検証

zip のある各リリースは、zip の隣に `.sha256` ファイルを公開します。中身は 2 行です。

```
<sha-256 の 16 進、小文字>  UAIP-ResultView-<version>.zip
commit <リリースのビルド元のコミット>
```

同じ SHA-256 を、独立した第二の情報源としてこのページにも記録します（下記
[リリースのチェックサム](#リリースのチェックサム) 参照）。zip を信頼する前に両方と照合してください。

```powershell
Get-FileHash UAIP-ResultView-<version>.zip -Algorithm SHA256
```

---

## アップデート・ロールバック

GitHub からインストールした場合の更新手順は、上記 [GitHub から](#github-から) を参照してください。zip からインストールした環境を新しいバージョンへ更新するには、`/plugin marketplace remove uaip-tools` を実行してから GitHub から再インストールします。以下は、zip からインストールした環境を別の過去バージョンの zip に入れ替える手順です。

1. 展開した `UAIPClaudeCodePlugin` フォルダの中の `plugins/uaip-result-view` フォルダを削除します。
   他のフォルダは削除しないでください（`plugins/uaip` は Claude Code Plugin のフォルダです）。
2. 目的のバージョンの zip を展開します。
3. `/plugin marketplace update uaip-tools` を実行し、続けて `/plugin update uaip-result-view@uaip-tools` を
   実行してから、Claude Code を再起動します。

---

## リリースのチェックサム

| バージョン | SHA-256（`UAIP-ResultView-<version>.zip`） |
|---|---|
| 0.1.1 | `959d04947832f386ff486d971218e90908c4aa08de0f7032e9949eb138cb0d3b` |
| 0.1.0 | `8c30b0a40bc525e62bdbabdaf28ac629718fb9622c432ec0b59a9a6ea74cc39b` |

---

## ライセンス

MIT。ライセンス全文はリリースアーカイブ内に `LICENSE` として同梱されています。
