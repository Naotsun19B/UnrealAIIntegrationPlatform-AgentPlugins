**[English](../en/paseo-plugin.md)** | [概要に戻る](overview.md)

# Paseo Plugin（`uaip`）

UAIP の MCP ツール呼び出しをタイムライン上で読みやすく表示する [Paseo](https://paseo.sh) 用プラグインです。Paseo の
既定の表示では、呼び出しごとにツール名と生の JSON しか表示されず、エディタがキャプチャした画像は PC のフォルダを直接開かないと確認できません。
このプラグインは、どのコマンドが実行されどう終わったかを要約として表示し、キャプチャした画像をその場にサムネイル表示します（PC・スマートフォンの両方に対応）。
**変わるのは表示のみで、エージェントが受け取る結果はブリッジが返したままです。**

Paseo 上で動作する Claude Code エージェントが、[MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/connections.md#mcp-bridge) 経由で UAIP を利用するセッション向けです。
Claude Code 用 Mod [Result View](uaip-result-view.md) の Paseo 版であり、要約のルールを共有しています。
両者は別パッケージのため、セッションを閲覧するアプリに合わせて必要な方をインストールしてください。

---

## 前提

- **Paseo 0.18.1 以降**。これより古いバージョンでは、インストール時に Paseo 側で拒否されます。
- Unreal プロジェクトに **UAIP 1.2.0 以降**が導入されていること。それより古い UAIP では応答にセッション情報が含まれないため、画像を探せません（要約表示は動作します）。
- エージェントの作業フォルダが UE プロジェクト（またはその配下）であること。詳細は [画像を探せない場合](#画像を探せない場合) を参照してください。

動作確認済みの環境: Paseo デスクトップアプリおよび Android（iOS は未確認です）。

---

## インストール

このリポジトリから直接インストールします。別途ファイルをダウンロードする必要はなく、Paseo を停止する必要もありません。

```
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip
```

末尾の `:paseo` は、リポジトリ内のプラグインフォルダを指します。ID `uaip` のプラグインを別の場所からインストール済みの場合は、先に `paseo plugin remove uaip` で削除してください。Paseo プラグインはサンドボックスなしで利用者の権限で動作するため、インストール前に配布元を確認してください。

以降、UAIP の呼び出し行が要約として表示されます。

`paseo` コマンドが見つからない場合は、デスクトップアプリ同梱の `%LOCALAPPDATA%\Programs\Paseo\resources\bin\paseo.cmd` を使用してください。

バージョンを固定する方法や開発中バージョンを試す方法は、[版を選ぶ](overview.md#版を選ぶ) を参照してください。

## 更新

```
paseo plugin update uaip
```

Paseo が新しいバージョンを表示し、適用前に確認を求めます。

## 削除

```
paseo plugin remove uaip
```

---

## 表示

完了または失敗した呼び出し行が要約表示に切り替わります。見出し（`✓ Success`、または赤字の `✗ <ErrorCode>: <ErrorMessage>`）、Artifact の `📎` 行、結果の主要項目を展開する `▸ Details` が表示されます。画像はサムネイルとして表示されます（1 行あたり最大 4 枚、残りは `+N` で表示）。サムネイルをタップすると Paseo 標準のモーダルで拡大表示が開きます（下からのシート表示か中央ダイアログかはホストアプリ側で決まり、プラグインからは指定できません）。拡大表示の画像は長辺最大 2048 px の縮小コピーです。原寸の画像を確認する場合は、PC で直接ファイルを開いてください。実行中・中断した行や、形式を認識できない行は Paseo 標準のまま表示されます。

Codex エージェントの行は対象外のため、標準表示のままとなります。

---

## 画像を探せない場合

要約と Details は常に閲覧できます。サムネイルの代わりに 1 行の理由が表示されます。

| 状況 | 表示 |
|---|---|
| UAIP の保存期限管理（Artifact cleanup）により削除された | `Image not found. It may have been removed by artifact cleanup, or saved where this plugin does not look.` |
| `AllowedArtifactDirectory` でプロジェクトの `Saved/UAIP` の保存先を変更している | 上記メッセージ、または `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.`（このバージョンは変更後の保存先を検索できません） |
| エージェントが **git worktree** で動作している | エディタは画像をメインのチェックアウト側に保存するため、worktree からは見つかりません。プロジェクト本体を作業フォルダにしたエージェントを使用してください |
| 作業フォルダが**プロジェクトより上の階層**、またはプロジェクトから 9 階層以上下にある | `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.` |
| `Saved`・UAIP フォルダ・セッションや種別のフォルダ・画像ファイルが**シンボリックリンク等**である | `The artifact folder or file is a link; it is not followed.` リンク先は参照しません。PC で直接開いてください |
| エージェントが削除された | その行の画像は読み込めず、`[Retry]` を押しても解決しません |
| 応答に `SessionId` が含まれていない（ブリッジ自身が応答したツール、または古い UAIP） | `This response does not name a UAIP session, so its images cannot be looked up.` UAIP 1.2.0 以降を使用してください |

その他の 1 行メッセージ（同じ ID のファイルが複数存在する・画像として保存されていない・サイズ超過・未対応形式・ファイル破損・Artifact 数超過）は再試行しても解決しないため、ボタンは表示されません。一時的な失敗（通信不安定・ファイル使用中・PC 高負荷など）の場合は `[Retry]` が表示されます。いずれの場合も要約の `📎` 行にファイルパスが記載されているため、PC で直接ファイルを開けます。

---

## 消した画像がしばらく出続けることがある

このプラグインは生成した縮小コピーをメモリにキャッシュしており、ファイルの削除を監視しません。Artifact を削除した後も、アプリを開き直し、かつ Paseo デーモンのキャッシュから消える（デーモンを再起動するか、新しい画像で押し出される）までは、サムネイルが表示され続ける場合があります。

映ってはいけない内容が含まれていたなど、直ちに非表示にしたい場合は、`paseo plugin reload uaip` を実行するか Paseo デーモンを再起動したうえで、アプリを開き直してください。

---

## 信頼の前提

Paseo デーモンにペアリングされた端末からは、現在表示しているエージェントに限らず、そのデーモン上のどのエージェントの画像も `agentId` 指定で閲覧できます。UAIP の画像にはエディタ画面に映っていた内容がそのまま含まれる可能性があるため、信頼できる端末のみをペアリングしてください。

---

## Result View（Mod）との関係

[Result View](uaip-result-view.md) は同じ役割を Claude Code 内（VS Code 拡張・デスクトップアプリ・ターミナル）で担います。要約ルールを共有しているためどちらのアプリでも同じ形式で閲覧できますが、別パッケージでありバージョンも独立しています。片方をインストールしても、もう片方はインストールされません。

---

## ライセンス

MIT。本文は [LICENSE](../../paseo/LICENSE) にあります。
