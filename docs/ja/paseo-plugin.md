**[English](../en/paseo-plugin.md)** | [概要に戻る](overview.md)

# Paseo Plugin（`uaip`）

UAIP の MCP ツール呼び出しの行を、タイムライン上で描き替える [Paseo](https://paseo.sh) のプラグインです。Paseo の
既定の表示は、呼び出しごとにツール名と生の JSON で、エディタが撮った画像は PC のフォルダを開かないと見られません。
このプラグインは、どのコマンドを呼びどう終わったかを要約で描き、撮った画像をその場にサムネイルで出します。PC でもスマホでも同じです。
**変わるのは描画だけで、エージェントが読む結果はブリッジが返したままです。**

Paseo で動かす Claude Code のエージェントが、[MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/ja/connections.md#mcp-bridge) 経由で UAIP を使うセッション向けです。
Claude Code 向けの Mod [Result View](uaip-result-view.md) の Paseo 版で、要約の規則を共有しています。
2 つは別のパッケージなので、セッションを見るアプリに合うほうを導入してください。

---

## 前提

- **Paseo 0.18.1 以上**。それより古い版には、Paseo が導入の時点で断ります
- Unreal プロジェクトの UAIP 1.2.0 以降。それより古い UAIP は、応答に画像のセッションの情報を載せないので、その行の画像は探せません（要約は使えます）
- エージェントの作業フォルダが UE プロジェクト（またはその中）であること。[画像を探せない場合](#画像を探せない場合)を参照

確認済みの環境: Paseo のデスクトップアプリと Android。iOS は未確認です。

---

## インストール

このリポジトリから導入します。ほかにダウンロードするものはなく、Paseo を止める必要もありません。

```
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip
```

末尾の `:paseo` は、リポジトリの中のプラグインのフォルダです。id `uaip` のプラグインを別の場所から導入済みなら、先に `paseo plugin remove uaip` で外してください。Paseo のプラグインは、サンドボックスなしで利用者の権限で動きます。導入の前に配布元を確かめてください。

以後、UAIP の行が要約で出ます。

`paseo` が見つからないときは、デスクトップアプリに同梱の `%LOCALAPPDATA%\Programs\Paseo\resources\bin\paseo.cmd` を使います。

版を固定する方法と、開発中の版を試す方法は、[版を選ぶ](overview.md#版を選ぶ) にあります。

## 更新

```
paseo plugin update uaip
```

Paseo が新しい版を表示し、適用の前に確認します。

## 削除

```
paseo plugin remove uaip
```

---

## 表示

完了または失敗した呼び出しの行が要約に変わります。見出し（`✓ Success`、または赤字の `✗ <ErrorCode>: <ErrorMessage>`）、成果物の `📎` の行、結果の主な項目を開く `▸ Details` が出ます。画像はサムネイルで出ます（1 行に最大 4 枚。残りは `+N` の件数）。サムネイルを押すと、Paseo の標準のモーダルで拡大表示が開きます。下からのシートか中央のダイアログかはホストが決め、プラグインからは指定できません。拡大表示の画像は長辺 2048px までの縮小版です。原寸は PC でファイルを開いてください。実行中・中断した行と、形を認識できない行は、Paseo 標準の行のままです。

Codex のエージェントの行は対象外で、標準のまま出ます。

---

## 画像を探せない場合

要約と Details は常に読めます。サムネイルの位置には 1 行の理由が出ます。

| 状況 | 表示 |
|---|---|
| UAIP の保存期限の整理で成果物が削除された | `Image not found. It may have been removed by artifact cleanup, or saved where this plugin does not look.` |
| `AllowedArtifactDirectory` でプロジェクトの `Saved/UAIP` の場所を変えている | 上の表示、または `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.`。この版は変えた場所を探せません |
| エージェントが **git worktree** で動いている | エディタは画像を本体のチェックアウト側に書くので、worktree からは見つかりません。プロジェクトのフォルダを作業フォルダにしたエージェントなら見られます |
| 作業フォルダが**プロジェクトより上の階層**、またはプロジェクトより 9 段以上下 | `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.` |
| `Saved`・UAIP の保存先・セッションや種類のフォルダ・画像のファイルが**リンク** | `The artifact folder or file is a link; it is not followed.` リンクの先は読みません。画像は PC で直接開いてください |
| エージェントを削除した | その行の画像は出ず、`[Retry]` でも出ません |
| 応答に `SessionId` が無い（ブリッジ自身が答えたツール、古い UAIP） | `This response does not name a UAIP session, so its images cannot be looked up.` UAIP 1.2.0 以降にしてください |

そのほかの 1 行の理由（同じ id のファイルが複数ある・画像として保存されていない・大きすぎる・対応していない形式・ファイルが壊れている・成果物が多すぎる）は、再試行しても変わらないのでボタンは出ません。一時的な失敗（回線が不安定・ファイルが使用中・PC が重い）には `[Retry]` が出ます。どの場合も、要約の `📎` の行にパスが出ているので、PC でファイルを直接開けます。

---

## 消した画像がしばらく出続けることがある

プラグインは作った縮小版をメモリに覚えていて、ファイルの削除は見ません。artifact を消した後も、アプリを開き直し、かつ Paseo のデーモンが覚えていなくなる（再起動するか、新しい画像に押し出される）までは、サムネイルが出続けることがあります。

映ってはいけないものが映ったなど、すぐ見えなくしたいときは、`paseo plugin reload uaip` を実行するか、Paseo のデーモンを再起動したうえで、アプリを開き直してください。

---

## 信頼の前提

Paseo のデーモンにペアリングした端末からは、見ているエージェントに限らず、そのデーモン上のどのエージェントの画像も agentId で読めます。UAIP の画像には、エディタの画面に映ったものがそのまま含まれえます。信頼できる端末だけをペアリングしてください。

---

## Result View（Mod）との関係

[Result View](uaip-result-view.md) は同じ役割を Claude Code の中（VS Code 拡張・デスクトップアプリ・ターミナル）で担います。要約の規則を共有しているので、どちらでも行は同じ読み方になります。ただし別のパッケージで、版も別です。片方を導入しても、もう片方は入りません。

---

## ライセンス

MIT。本文は [LICENSE](../../paseo/LICENSE) にあります。
