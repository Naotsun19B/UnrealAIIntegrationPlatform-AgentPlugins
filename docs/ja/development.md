**[English](../en/development.md)** | [概要に戻る](overview.md)

# 開発

## `uaip` プラグインの合成

`uaip` の Claude Code 版と Codex 版は、共通のソースから生成します。編集するのはソースファイルのみとし、生成先のフォルダは直接編集しないでください。

| パス | 内容 |
|---|---|
| `src/uaip/skills/`、`src/uaip/scripts/` | 両バージョンで共通のファイル |
| `harnesses/claude/uaip/`、`harnesses/codex/uaip/` | アプリ固有のファイル（マニフェスト・README・`snippets.md`） |
| `plugins/uaip/`、`codex/uaip/` | 生成された出力。どちらのアプリもリポジトリから直接インストールできるようコミットする |

```
python tools/build.py           # 生成する
python tools/build.py --check   # 生成物が古ければ失敗する
python -m pytest tests          # pytest が必要
```

ビルド時には `plugins/uaip-result-view/hooks/helpers/summary.ts` から `paseo/shared/vendored/summary.ts` へのコピーも同時に行います。編集する場合は前者を変更してください。

## 原本の書き方

| `src/uaip/skills/*.md` での記法 | 展開後の内容 |
|---|---|
| `{{name}}` | 対象アプリの `snippets.md` 内の `## name` セクション（スニペット内でも同じ記法を使用可能） |
| `{{call:exec}}` | スキルから別のスキルを呼び出す記法 |
| `{{arguments}}` | スキルに渡されたユーザー入力 |
| `/uaip:exec` | ユーザーがスキルを指定するときの記法（スクリプト内でも置換される） |
| `uaip-command` 指定のコードブロック | 1 行 1 コマンドを `<script>.py <引数>` の形式で記述する |

frontmatter は Claude Code 用に記述します。Codex 版の生成時には `description` のみを残し、`name` を追加します。

Codex 版では、`uaip-command` ブロック内の JSON 引数をリクエストファイルに置き換えます。これは、Windows PowerShell 5.1 がコマンドライン上の JSON 引数から二重引用符を取り除いてしまうためです。また、各コマンドの末尾に `exit $LASTEXITCODE` を付与します（付与しないと、PowerShell がすべての失敗終了コードを 1 に変換してしまうためです）。

2 つの `plugin.json` のバージョン番号は常に一致させてください。

## Paseo

`paseo/` ディレクトリで `npm ci`、`npm run typecheck`、`npm test` を実行します。

## ブランチと版の公開

| ブランチ | 役割 |
|---|---|
| `main` | 安定版ブランチ。ブランチ指定なしでインストールしたユーザーに配信されるため、新バージョンの公開時のみ更新します |
| `next` | 開発ブランチ。通常の変更はここにコミットします |

新バージョンを公開する手順は以下のとおりです。

1. `next` ブランチで、変更したプラグインのバージョン番号を上げます（Claude Code・Codex は `plugin.json`、Paseo は `paseo/package.json`）。バージョンを上げないと、既存環境に更新が適用されません。
2. `docs/en/changelog.md` と `docs/ja/changelog.md` に変更内容を記載します。
3. `python tools/build.py` を実行してテストを通し、`next` を push して CI の成功を確認します。
4. `main` を `next` に早送り（fast-forward）して push します。
5. バージョンを更新したプラグインごとに、そのコミットへタグ（`ClaudeCodePlugin-v<version>`、`CodexPlugin-v<version>`、`ResultView-v<version>`、`PaseoPlugin-v<version>`）を付け、GitHub Release に変更内容を記載します。zip ファイルは作成しません。

公開済みのタグは移動しないでください。ユーザーがバージョンの固定に使用するためです。
