# UAIP result view for Paseo

A Paseo plugin that redraws the timeline rows of UAIP MCP tool calls (the `uaip_*` tools of the UAIP
MCP bridge). By default Paseo shows those rows as the tool name and the raw response JSON, so a person
following the session on the desktop or phone app cannot tell which command ran, how it ended, or what
the editor captured. This plugin draws a one-line summary instead, and shows the images the command
saved as thumbnails you can tap to enlarge.
**Only the drawing changes: the result the agent reads is left exactly as the bridge returned it.**

It is the Paseo counterpart of the `uaip-result-view` Claude Code Mod (`plugins/uaip-result-view`).
Paseo does not run Mods, so the two are separate and do not need each other.

The full guide, with the list of verified environments, is the
[Paseo plugin](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/blob/main/docs/en/paseo-plugin.md) page.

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

1. Download `UAIP-Paseo-<version>.zip` and its `.sha256` file from the GitHub Releases page of the
   documentation repository, and check the SHA-256 (`Get-FileHash <zip> -Algorithm SHA256` must match
   the first line of the `.sha256` file).
2. Extract it into a permanent folder only you can write to. The zip's top-level folder is
   `UAIPPaseoPlugin/`.
3. Run `paseo plugin install <path to the extracted UAIPPaseoPlugin folder> --id uaip`.

## Updating, or rolling back

1. Delete **everything inside** the folder you installed from, so no file of the old version is left
   behind.
2. Extract the zip for the version you want into it.
3. Run `paseo plugin reload uaip`.

## Removing

Run `paseo plugin remove uaip`.

## When an image cannot be found

The plugin finds an image by the session id in the result and reads `Saved/UAIP/<SessionId>/` under the
project that contains the agent's working folder. In these cases the row shows a one-line reason in
place of the thumbnail (the summary itself is still drawn):

| Situation | Why |
|---|---|
| The project sets `AllowedArtifactDirectory` | The artifacts are saved outside `Saved/UAIP` |
| The agent runs in a git worktree | The editor wrote the files in the main checkout's `Saved/UAIP`, not in the worktree. It is not found if the editor was never started there |
| The agent's working folder is more than 8 levels below the project, or above it | The project root (the folder with the `.uproject`) is searched upward from the working folder, up to 8 levels. The home folder and drive roots are never searched |
| `Saved`, `Saved/UAIP`, the session folder or a type folder is a symbolic link or junction | Links are refused |
| The agent was deleted | Its working folder is no longer known |
| The row has no session id (a tool the bridge answered itself) | There is nothing to look up |

Only the folders `Captures`, `Dumps`, `Logs`, `Reports`, `Bundles` and `Traces` of a session are
searched, and only files named the way UAIP names them.

## Trust and what is kept

- The plugin serves images to every app paired with your Paseo daemon, for any agent whose id the app
  knows. It assumes the daemon belongs to one person and runs with that person's permissions. This is
  looser than UAIP's own per-session limits.
- Only a downscaled PNG is returned: never the original file, and not the metadata chunks inside it. The
  plugin takes no paths from the app; it only follows ids.
- **A thumbnail of an image you deleted can still be shown for a while.** Downscaled images are cached
  in the plugin (up to 32 MiB) and the cache does not notice that the file is gone. It stays until it is
  evicted or the daemon restarts, even if you deleted the image because something that should not have
  been visible was in it. To drop it at once, run `paseo plugin reload uaip`, or restart the Paseo
  daemon.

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
