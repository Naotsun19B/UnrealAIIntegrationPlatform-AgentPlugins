**[日本語](../ja/development.md)** | [Back to README](../../README.md)

# Development

## How the `uaip` plugins are composed

The Claude Code and Codex versions of `uaip` come from one source. Edit the source, never the composed folders.

| Path | Contents |
|---|---|
| `src/uaip/skills/`, `src/uaip/scripts/` | What both versions share |
| `harnesses/claude/uaip/`, `harnesses/codex/uaip/` | What differs: the manifest, the README, and `snippets.md` |
| `plugins/uaip/`, `codex/uaip/` | Composed. Committed, so that both apps can install from the repository |

```
python tools/build.py           # compose
python tools/build.py --check   # fail if a composed file is out of date
python -m unittest discover -s tests
```

The build also copies `plugins/uaip-result-view/hooks/helpers/summary.ts` to `paseo/shared/vendored/summary.ts`. Edit the former.

## Source syntax

| In `src/uaip/skills/*.md` | Becomes |
|---|---|
| `{{name}}` | The `## name` section of the app's `snippets.md`. A snippet can use this syntax too |
| `{{call:exec}}` | The way one skill calls another |
| `{{arguments}}` | The text the user gave to the skill |
| `/uaip:exec` | The way a person names the skill. Also replaced in the scripts |
| A fenced block marked `uaip-command` | One command per line, written as `<script>.py <arguments>` |

The frontmatter is written for Claude Code. The Codex version keeps only `description` and adds `name`.

For Codex, a JSON argument in a `uaip-command` block becomes a request file, because Windows PowerShell 5.1 strips the quotes from JSON on a command line. Each command also ends with `exit $LASTEXITCODE`, because PowerShell otherwise turns every failure into exit code 1.

Keep the version in both `plugin.json` files the same.

## Paseo

Run `npm ci`, `npm run typecheck` and `npm test` in `paseo/`.
