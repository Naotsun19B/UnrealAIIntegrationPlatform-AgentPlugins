**[日本語](../ja/paseo-plugin.md)** | [Back to README](../../README.md)

# Paseo Plugin (`uaip`)

A [Paseo](https://paseo.sh) plugin that renders the timeline rows of UAIP MCP tool calls as readable summaries. By default, Paseo displays the tool name and raw JSON for each call, and images captured by the editor can only be viewed by opening a folder on the PC. This plugin renders a summary of which command ran and how it ended, and displays captured images inline as thumbnails on both desktop and mobile.
**Only the display changes: the result the agent reads is left exactly as the bridge returned it.**

It is intended for Claude Code agents running in Paseo that connect to UAIP through the [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/connections.md#mcp-bridge). It is the Paseo counterpart of the [Result View](uaip-result-view.md) Mod for Claude Code and shares the same summary rules. The two are separate packages; install whichever matches the app you use to monitor the session.

---

## Requirements

- **Paseo 0.18.1 or later.** Paseo rejects installation on older versions.
- **UAIP 1.2.0 or later** in the Unreal project. Older UAIP versions do not include the session ID in image responses, so images for those rows cannot be resolved (the summary still works).
- The agent's working folder must be the Unreal project root (or a subfolder inside it). See [When an image cannot be found](#when-an-image-cannot-be-found).

Verified environments: the Paseo desktop app and Android. iOS has not been verified.

---

## Install

Install directly from this repository. No separate download is required, and Paseo does not need to be stopped:

```
paseo plugin install git:Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins:paseo --id uaip
```

The trailing `:paseo` specifies the plugin subfolder within the repository. If a plugin with the ID `uaip` is already installed from another source, remove it first with `paseo plugin remove uaip`. Paseo plugins run with your user permissions and without a sandbox, so review the source before installing.

From then on, UAIP rows are rendered as summaries.

If `paseo` is not on your `PATH`, the desktop app bundles it at `%LOCALAPPDATA%\Programs\Paseo\resources\bin\paseo.cmd`.

To pin a specific version or try the development branch, see [Choosing a version](../../README.md#choosing-a-version).

## Update

```
paseo plugin update uaip
```

Paseo displays the new version and asks for confirmation before applying it.

## Remove

```
paseo plugin remove uaip
```

---

## What it shows

Once a call completes or fails, its row becomes a summary: `✓ Success` (or a red `✗ <ErrorCode>: <ErrorMessage>`), `📎` lines for its artifacts, and a `▸ Details` section that expands the main fields of the result. Images appear as thumbnails (up to 4 per row; remaining images are shown as `+N`). Tapping a thumbnail opens an enlarged view in Paseo's standard modal; whether it appears as a bottom sheet or a centered dialog is controlled by the host app and cannot be chosen by the plugin. The enlarged image is a downscaled copy of at most 2048 px on the long side; open the file on the PC for the full-resolution original. Rows that are still running or were interrupted, as well as rows whose format the plugin does not recognize, keep Paseo's standard display.

Codex agents are not supported; their rows remain standard.

---

## When an image cannot be found

The summary and Details remain readable. In place of the thumbnail, the plugin displays a one-line message:

| Situation | What you see |
|---|---|
| The artifact was removed by UAIP's artifact cleanup | `Image not found. It may have been removed by artifact cleanup, or saved where this plugin does not look.` |
| The project's `Saved/UAIP` location was customized with `AllowedArtifactDirectory` | The message above, or `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.` This version cannot search custom locations. |
| The agent runs in a **git worktree** | The editor writes images to the main checkout rather than the worktree, so the plugin cannot find them. Use an agent whose working folder is the main project folder. |
| The agent's working folder is **above the project**, or nine or more levels below it | `No Unreal project with a Saved/UAIP folder was found above the agent's working folder.` |
| `Saved`, the UAIP folder, a session or type folder, or the image file is a **link** | `The artifact folder or file is a link; it is not followed.` The plugin never follows links. Open the image on the PC. |
| The agent was deleted | The row's images fail to load, and `[Retry]` does not resolve it. |
| The response has no `SessionId` (a tool answered directly by the bridge, or an older UAIP) | `This response does not name a UAIP session, so its images cannot be looked up.` Upgrade to UAIP 1.2.0 or later. |

Other one-line errors (multiple files matching the same ID, file not stored as an image, file too large, unsupported format, damaged file, or too many artifacts) are permanent, so no retry button is shown. Temporary failures (a weak connection, a file in use, or a busy PC) show `[Retry]`. In all cases, the `📎` line in the summary includes the file path so you can open it directly on the PC.

---

## A removed image can still be shown for a while

The plugin caches the downscaled copies it creates in memory and does not watch for file deletions. After you delete an artifact, its thumbnail may continue to appear until you reopen the app and the Paseo daemon evicts it from memory (by restarting or caching newer images).

If an image must disappear immediately — for example, because it captured sensitive content — run `paseo plugin reload uaip` or restart the Paseo daemon, and then reopen the app.

---

## Trust

Any device paired with your Paseo daemon can read the images of any agent on that daemon by agent ID, not just the agents it is currently viewing. UAIP images may contain anything that was visible on the editor's screen. Pair only devices you trust.

---

## Relationship to the Result View Mod

[Result View](uaip-result-view.md) performs the same role inside Claude Code (VS Code extension, desktop app, and terminal). Both share the same summary rules so rows appear consistently in either app, but they are separate packages with independent versions. Installing one does not install the other.

---

## License

MIT. See [LICENSE](../../paseo/LICENSE).
