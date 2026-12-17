**[English](../en/codex-plugin.md)** | [概要に戻る](overview.md)

# Codex Plugin

Codex から UAIP の HTTP API に直接アクセスし、UE Editor プロジェクトを操作・観測・テストできる 8 つの Codex スキル（`$uaip:*`）です。MCP サーバーの設定は不要です。[Claude Code Plugin](claude-code-plugin.md) の Codex 版であり、どちらも共通のソースから生成され、同じ Python スクリプトを実行します。

Codex からは [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/connections.md#mcp-bridge) 経由でも UAIP を利用できます（デモ版でも利用可能です）。両者は代替手段であるため、どちらか一方を導入すれば十分です。

---

## 必要な環境

- **Windows（Win64）のみ**
- **プラグインに対応した Codex CLI**（0.178.0 で動作確認済み）
- **Python 3.10 以降**（`PATH` 上で `python` として実行できること）。`python --version` で確認してください（実体の Python がインストールされていない場合、`python` を実行すると Microsoft Store が開くことがあります）
- **HTTP API を有効にした UAIP 1.2.0 以降**（デモ版には HTTP API がありません）

---

## インストール

```
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
codex plugin add uaip@uaip-tools
```

その後、UE プロジェクトのフォルダ（`.uproject` ファイルがあるフォルダ）で新しい Codex セッションを開始します。`$uaip:launch` や `$uaip:exec` などのスキルが利用できるようになります。

バージョンを固定する方法や開発中バージョンを試す方法は、[版を選ぶ](overview.md#版を選ぶ) を参照してください。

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
| `$uaip:uaip` | 入口: 自然言語の依頼またはコマンド名から対応するコマンドを探し、該当スキルへ振り分ける |
| `$uaip:launch` | HTTP API を有効にしてエディタを起動する（ポート指定・シナリオ有効化・クラッシュ/フリーズ監視の指定も可） |
| `$uaip:health` | エディタの応答を確認し、バージョンと負荷を報告する |
| `$uaip:diag` | 到達不能またはクラッシュしたエディタを、認証情報を一切送信せずに診断する |
| `$uaip:exec` | 任意の UAIP コマンドを 1 つ実行する（コマンド検索・パラメータスキーマ確認後に実行） |
| `$uaip:capture` | スクリーンショットと状態ダンプを取得する |
| `$uaip:test` | Automation Test または Automation Spec を実行し、Pass / Fail / Error を報告する |
| `$uaip:scenario` | 複数のコマンドを 1 つの[シナリオ](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/scenario.md)としてまとめて実行する |

終了コードと `Saved/UAIP/` 配下に書き込まれるファイルは Claude Code 版と同じです。[終了コード](claude-code-plugin.md#終了コード) を参照してください。

---

## 承認とサンドボックス

- **エディタの起動には承認が必要です。** Windows 環境の Codex サンドボックスは、プログラムを別の Windows ユーザーとして実行することがありますが、エディタは利用者自身のアカウントで起動する必要があります。そのため、`$uaip:launch` はサンドボックス外での実行承認を求めます。承認しない場合や、承認を求められないセッション（`codex exec` など）では、エディタを手動で起動してください。
- **その他のスキルは、プロジェクトフォルダへの書き込みが許可されたセッションであればサンドボックス内で動作します。** この PC 上のエディタと通信し、リクエストを `Saved/UAIP/Requests/` に、結果を `Saved/UAIP/temp/` に保存します。
- **コマンドの実行可否は、Codex のサンドボックスではなくエディタ側で制御されます**（[Capability 付与と SafetyPolicy](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/safety.md)）。エディタはサンドボックス外で動作するため、エディタが許可したコマンドは Codex 自身が書き込めないファイルも変更できます。
- **認証情報の送り先**: トークンを送信する前に、対象ポートのプログラムがこのプロジェクトの UAIP エディタであることを検証します。仕組みの詳細は [セキュリティ → Instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/security.md#instance-proof) を参照してください。

---

## ライセンス

[MIT](../../LICENSE) です。
