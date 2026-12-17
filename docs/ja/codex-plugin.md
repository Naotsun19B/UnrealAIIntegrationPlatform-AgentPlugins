**[English](../en/codex-plugin.md)** | [概要に戻る](overview.md)

# Codex Plugin

Codex から UAIP の HTTP API に直接アクセスし、UE Editor プロジェクトを操作・観測・テストする 8 つの Codex スキル（`$uaip:*`）です。MCP サーバーの設定は要りません。[Claude Code Plugin](claude-code-plugin.md) の Codex 版で、どちらも同じ原本から作られ、同じ Python スクリプトを実行します。

Codex からは [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/connections.md#mcp-bridge) 経由でも UAIP を使えます（デモ版でも使えます）。どちらか一方があれば足ります。

---

## 必要な環境

- **Windows（Win64）のみ**
- **プラグインに対応した Codex CLI**。0.178.0 で確認しています
- **Python 3.10 以降**。`python` として `PATH` から実行できること。`python --version` で確かめてください（Python が入っていないと、`python` で Microsoft Store が開くことがあります）
- **HTTP API を有効にした UAIP 1.2.0 以降**。デモ版には HTTP API がありません

---

## インストール

```
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
codex plugin add uaip@uaip-tools
```

その後、UE プロジェクトのフォルダ（`.uproject` があるフォルダ）で新しい Codex のセッションを始めます。`$uaip:launch`・`$uaip:exec` などのスキルが使えるようになります。

版を固定する方法と、開発中の版を試す方法は、[版を選ぶ](overview.md#版を選ぶ) にあります。

## 更新

```
codex plugin marketplace upgrade uaip-tools
codex plugin add uaip@uaip-tools
```

## 削除

```
codex plugin remove uaip@uaip-tools
codex plugin marketplace remove uaip-tools
```

---

## スキル

やりたいことをそのまま書くか、`$uaip:launch scenario` のようにスキルを指定します。

| スキル | できること |
|---|---|
| `$uaip:uaip` | 入口。依頼の内容かコマンド名から対応するコマンドを探し、担当のスキルへ渡す |
| `$uaip:launch` | HTTP API を有効にしてエディタを起動する。ポートの指定、シナリオの有効化、クラッシュ・フリーズの監視も選べる |
| `$uaip:health` | エディタの応答を確かめ、バージョンと混み具合を報告する |
| `$uaip:diag` | つながらない、またはクラッシュしたエディタを、認証情報を送らずに診断する |
| `$uaip:exec` | UAIP コマンドを 1 つ実行する。コマンドを探し、パラメータのスキーマを読んでから実行する |
| `$uaip:capture` | スクリーンショットと状態のダンプを取る |
| `$uaip:test` | Automation Test・Automation Spec を実行し、Pass / Fail / Error を報告する |
| `$uaip:scenario` | 複数のコマンドを 1 つの[シナリオ](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/scenario.md)として実行する |

終了コードと `Saved/UAIP/` に書くファイルは、Claude Code 版と同じです。[Claude Code Plugin](claude-code-plugin.md) を参照してください。

---

## 承認とサンドボックス

- **エディタの起動には承認が必要です。** Windows の Codex のサンドボックスは、プログラムを別の Windows ユーザーで実行することがありますが、エディタは自分のユーザーで動かす必要があります。そのため `$uaip:launch` はサンドボックスの外での実行を求めます。承認しない場合や、承認を求められないセッション（`codex exec` など）では、エディタを自分で起動してください
- **ほかのスキルは、プロジェクトのフォルダに書き込めるセッションなら、サンドボックスの中で動きます。** この PC 上のエディタと通信し、依頼を `Saved/UAIP/Requests/` に、結果を `Saved/UAIP/temp/` に書きます
- **コマンドに何を許すかは、Codex のサンドボックスではなくエディタが決めます**（[Capability と SafetyPolicy](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/safety.md)）。エディタはサンドボックスの外で動くので、エディタが許可したコマンドは、Codex 自身が書き込めないファイルも変更できます
- **認証情報の送り先**: トークンを送る前に、ポートの相手がこのプロジェクトの UAIP エディタであることを確かめます。仕組みは[セキュリティ](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/security.md)を参照してください

---

## ライセンス

[MIT](../../LICENSE) です。
