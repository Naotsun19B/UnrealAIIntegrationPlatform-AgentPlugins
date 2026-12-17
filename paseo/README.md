# UAIP result view for Paseo

A Paseo plugin that renders the timeline rows of UAIP MCP tool calls (the `uaip_*` tools of the UAIP
MCP Bridge) as readable summaries. By default, Paseo displays those rows as the tool name and raw
response JSON, making it hard for anyone following the session on the desktop or phone app to tell
which command ran, how it ended, or what the editor captured. This plugin displays a concise summary
instead, and shows images saved by the command as thumbnails you can tap to enlarge.
**Only the display changes: the result the agent reads is left exactly as the bridge returned it.**

It is the Paseo counterpart of the `uaip-result-view` Claude Code Mod (`plugins/uaip-result-view`).
Paseo does not run Mods, so the two are separate and do not require each other.

For the full guide, including the list of verified environments, see the
[Paseo Plugin](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/blob/main/docs/en/paseo-plugin.md) page.

## What it shows

- A call that finished or failed becomes a summary row: the command (or scenario) name, how it ended
  (`✓ Success`, `✗ <ErrorCode>: <ErrorMessage>`), and the artifacts it saved. A Details section lists
  the main fields of the result.
- Image artifacts (captures) appear in the row as thumbnails. Tapping one opens an enlarged view; the
  form of that view (sheet or dialog) is up to the Paseo app.
- Calls that are still running or were canceled, and tools that are not UAIP, keep Paseo's standard row.
- Past rows keep their images after the editor is closed, until UAIP's retention removes the files.

## Requirements

- Paseo 0.18.1 or later.
- The UAIP version stated as "UAIP <X.Y.Z> or later" on the public install page (it is
  `uaipMinVersion` in `package.json`). With an older UAIP, images are reported as not found; nothing
  else breaks.
- The UAIP MCP bridge, registered in the agent under a server name that starts with `uaip`. The tool
  names look like `mcp__<server>__uaip_execute`.

## Installing

Run `paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip`.

## Updating

Run `paseo plugin update uaip`.

## Removing

Run `paseo plugin remove uaip`.

## When an image cannot be found

The plugin locates an image using the session ID in the result and reads `Saved/UAIP/<SessionId>/`
under the project containing the agent's working folder. In the following cases, the row shows a
one-line reason in place of the thumbnail (the summary itself is still displayed):

| Situation | Why |
|---|---|
| The project sets `AllowedArtifactDirectory` | Artifacts are saved outside `Saved/UAIP` |
| The agent runs in a git worktree | The editor wrote the files to the main checkout's `Saved/UAIP` rather than the worktree; images are not found if the editor was never started there |
| The agent's working folder is more than 8 levels below the project, or above it | The project root (the folder with the `.uproject`) is searched upward from the working folder, up to 8 levels. The home folder and drive roots are never searched |
| `Saved`, `Saved/UAIP`, the session folder, or a type folder is a symbolic link or junction | Links are not followed |
| The agent was deleted | Its working folder is no longer known |
| The row has no session ID (a tool answered directly by the bridge) | There is nothing to look up |

Only the `Captures`, `Dumps`, `Logs`, `Reports`, `Bundles`, and `Traces` folders of a session are
searched, and only files matching UAIP's naming convention are returned.

## Trust and what is kept

- The plugin serves images to every app paired with your Paseo daemon, for any agent whose ID the app
  knows. It assumes the daemon belongs to one person and runs with that person's permissions. This is
  looser than UAIP's own per-session limits.
- Only a downscaled PNG is returned: never the original file, and without its metadata chunks. The
  plugin takes no file paths from the app; it only resolves IDs.
- **A thumbnail of a deleted image may remain visible for a while.** Downscaled images are cached in
  memory by the plugin (up to 32 MiB), and the cache does not watch for file deletions. A cached
  thumbnail remains until it is evicted or the daemon restarts, even if you deleted the image because
  it contained sensitive content. To clear it immediately, run `paseo plugin reload uaip` or restart
  the Paseo daemon.

## Layout

| Path | Role |
|---|---|
| `paseo-plugin.json` | The Paseo plugin manifest (`id: uaip`) |
| `assets/icon.png` | The plugin icon shown in Paseo. A byte-for-byte copy of the UE plugin's `Resources/Icon128.png`; replace both together |
| `index.client.tsx` / `client/` | Timeline row conversion and drawing (runs in the app) |
| `index.server.ts` / `server/` | The RPC that lists a session's artifacts and returns downscaled PNGs (runs in the daemon) |
| `shared/` | The RPC contract and the status messages |
| `shared/vendored/summary.ts` | A byte-for-byte copy of the Mod's `hooks/helpers/summary.ts`, the source of truth for how a result is summarized. Edit the Mod's file and run `python tools/build.py` in the repository root. It lives under `shared/` because both the client and the RPC contract use it, and Paseo refuses to build a plugin whose shared code imports from `client/` |
| `tests/` | vitest tests (not shipped) |

## For developers

From this folder, run `npm ci`, then `npm run typecheck` and `npm test`. To try a change in your own
Paseo, run `paseo plugin install <path to this folder> --id uaip` once, then `paseo plugin reload uaip`
after each change.
