**[日本語](../ja/development.md)** | [Back to README](../../README.md)

# Development

## How the `uaip` plugins are composed

The Claude Code and Codex versions of `uaip` are built from a single shared source. Always edit the source files rather than the generated output folders.

| Path | Contents |
|---|---|
| `src/uaip/skills/`, `src/uaip/scripts/` | Shared files used by both versions |
| `harnesses/claude/uaip/`, `harnesses/codex/uaip/` | App-specific files: manifest, README, and `snippets.md` |
| `plugins/uaip/`, `codex/uaip/` | Generated output (committed so both apps can install directly from this repository) |

```
python tools/build.py           # build generated files
python tools/build.py --check   # fail if any generated file is out of date
python -m pytest tests          # requires pytest
```

The build also copies `plugins/uaip-result-view/hooks/helpers/summary.ts` to `paseo/shared/vendored/summary.ts`. Always edit the source file under `plugins/uaip-result-view/`.

## Source syntax

| In `src/uaip/skills/*.md` | Expands to |
|---|---|
| `{{name}}` | The `## name` section of the app's `snippets.md` (snippets may also use this syntax) |
| `{{call:exec}}` | How one skill invokes another |
| `{{arguments}}` | The arguments passed by the user to the skill |
| `/uaip:exec` | How the user invokes the skill (also replaced inside scripts) |
| A fenced block marked `uaip-command` | One command per line, written as `<script>.py <arguments>` |

Frontmatter is authored for Claude Code. For Codex, the build keeps only `description` and adds `name`.

For Codex, any JSON argument in a `uaip-command` block is converted into a request file, because Windows PowerShell 5.1 strips double quotes from JSON arguments on the command line. Each command also ends with `exit $LASTEXITCODE`, because PowerShell otherwise collapses all non-zero exit codes into 1.

Keep the version numbers in both `plugin.json` files synchronized.

## Paseo

Run `npm ci`, `npm run typecheck`, and `npm test` inside `paseo/`.

## Branches and publishing a version

| Branch | Purpose |
|---|---|
| `main` | Stable release branch. Users get this branch by default, so it is updated only when a version is published |
| `next` | Development branch. Commit ongoing changes here |

To publish a new version:

1. On `next`, bump the version of each changed plugin: `plugin.json` for Claude Code and Codex, and `paseo/package.json` for Paseo. Without a version bump, existing installations will not update.
2. Document the changes in `docs/en/changelog.md` and `docs/ja/changelog.md`.
3. Run `python tools/build.py`, verify that all tests pass, push `next`, and confirm that CI succeeds.
4. Fast-forward `main` to `next` and push it.
5. Tag that commit for each plugin whose version changed (`ClaudeCodePlugin-v<version>`, `CodexPlugin-v<version>`, `ResultView-v<version>`, `PaseoPlugin-v<version>`), and publish a GitHub Release with the release notes. No zip archive is built.

Never move a published tag, as users pin their installations to it.
