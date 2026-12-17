**[English](../en/development.md)** | [概要に戻る](overview.md)

# 開発

## `uaip` プラグインの合成

`uaip` の Claude Code 版と Codex 版は、1 つの原本から作ります。編集するのは原本だけで、合成した結果のフォルダは直接編集しません。

| パス | 内容 |
|---|---|
| `src/uaip/skills/`・`src/uaip/scripts/` | 両方で共通の部分 |
| `harnesses/claude/uaip/`・`harnesses/codex/uaip/` | 違う部分（マニフェスト・README・`snippets.md`） |
| `plugins/uaip/`・`codex/uaip/` | 合成した結果。どちらのアプリもリポジトリからインストールできるよう、コミットする |

```
python tools/build.py           # 合成する
python tools/build.py --check   # 合成した結果が古ければ失敗する
python -m pytest tests          # pytest が必要
```

`plugins/uaip-result-view/hooks/helpers/summary.ts` から `paseo/shared/vendored/summary.ts` への複製も同時に行います。編集するのは前者です。

## 原本の書き方

| `src/uaip/skills/*.md` での書き方 | 置き換わる内容 |
|---|---|
| `{{name}}` | そのアプリの `snippets.md` の `## name` の節。snippet の中でも同じ書き方を使える |
| `{{call:exec}}` | スキルから別のスキルを呼ぶときの書き方 |
| `{{arguments}}` | スキルに渡された利用者の文 |
| `/uaip:exec` | 人がスキルを指定するときの書き方。スクリプトの中でも置き換わる |
| `uaip-command` と付けたコードブロック | 1 行に 1 コマンドを `<script>.py <引数>` の形で書く |

frontmatter は Claude Code 用に書きます。Codex 版には `description` だけを残し、`name` を足します。

Codex 版では、`uaip-command` の JSON の引数をリクエストファイルに置き換えます。Windows PowerShell 5.1 がコマンド行の JSON から引用符を落とすためです。また、各コマンドの最後に `exit $LASTEXITCODE` を付けます。付けないと、PowerShell がどの失敗も終了コード 1 にしてしまうためです。

2 つの `plugin.json` のバージョンはそろえます。

## Paseo

`paseo/` で `npm ci`・`npm run typecheck`・`npm test` を実行します。

## ブランチと版の公開

| ブランチ | 内容 |
|---|---|
| `main` | 安定版。指定なしで導入した人に届くので、版を公開するときだけ変えます |
| `next` | 開発中の版。変更はここにコミットします |

版を公開する手順:

1. `next` で、変えたプラグインの版の番号を上げます。Claude Code と Codex は `plugin.json`、Paseo は `paseo/package.json` です。番号を上げないと、導入済みの人に更新が届きません。
2. `docs/en/changelog.md` と `docs/ja/changelog.md` に変更点を書きます。
3. `python tools/build.py` を実行し、テストを通して `next` を push し、CI の成功を確かめます。
4. `main` を `next` まで早送り（fast-forward）して push します。
5. 版が変わったプラグインごとに、そのコミットへタグ（`ClaudeCodePlugin-v<版>`・`CodexPlugin-v<版>`・`ResultView-v<版>`・`PaseoPlugin-v<版>`）を付け、Release に変更点を書きます。zip は作りません。

公開したタグは動かしません。利用者が版の固定に使うためです。
