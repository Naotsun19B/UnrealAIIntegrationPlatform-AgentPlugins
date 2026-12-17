---
name: launch
description: |
  Launch the UE Editor with the UAIP HTTP API enabled and wait until it answers.
  Optionally on a non-default port, with scenario submission enabled, or with the crash/freeze watchdog.
---

Start this project's editor in HTTP API mode so the other `$uaip:*` skills can talk to it.

The command blocks below are for PowerShell. In them, `<plugin-dir>` is the folder two levels above the folder that holds this `SKILL.md`: replace it with that absolute path. Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Step 1: Build the command line from the user's request

Start from:

Run each command below as shown, one at a time, and keep the `; exit $LASTEXITCODE` at the end: without it, PowerShell reports every failure as exit code 1.

```powershell
python "<plugin-dir>/scripts/launch_editor.py"; exit $LASTEXITCODE
```

and add options only when the user asked for them:

| The user asked for | Add |
|---|---|
| A specific port (e.g. "port 9000", `--port 9000`) | `--port 9000` |
| Scenarios ("scenario", "enable scenarios", `--enable-scenario`), or you are about to run `$uaip:scenario` | `--enable-scenario` |
| The crash/freeze watchdog ("watchdog", `--watchdog`), or long unattended automation | `--watchdog` |

Examples:

```powershell
python "<plugin-dir>/scripts/launch_editor.py" --enable-scenario; exit $LASTEXITCODE
```

```powershell
python "<plugin-dir>/scripts/launch_editor.py" --port 9000 --enable-scenario --watchdog; exit $LASTEXITCODE
```

Never add `--allow-drive-scan` yourself (see "Engine resolution failure" below).

## Step 2: Run it

The script can wait up to 150 seconds for the editor to answer, so give the shell tool at least 300 seconds. If it returns while the command is still running, keep reading that same command until it exits; do not start it again.

**Run this command outside the sandbox.** The sandbox runs programs as a separate Windows user, and the editor must run as the user who is signed in. Ask the user to approve running it outside the sandbox. If that is not possible in this session, do not launch the editor from inside the sandbox: ask the user to start it themselves.

What the script does:

1. Finds the single `*.uproject` in the current folder (none, or two or more, stops with exit code 2 and lists what it found) and resolves the engine installation (Windows registry, then Program Files)
2. Decides the port: an explicit `--port`, else the port recorded by the last successful launch of this project, else 8765
3. Checks whether this project's UAIP editor already answers on that port. The check proves the editor's identity with a per-launch secret; no credential is sent
4. If `--port` was not given and the decided port is not 8765 (a stale record from an earlier run naming a port nothing is listening on), also checks 8765 for this project's own editor - HTTP API mode or MCP-only. If found, does not launch a second one
5. Otherwise launches `UnrealEditor.exe` in the background with the HTTP API enabled (plus the port and scenario options you added), printing the full command as a `Command:` line
6. Waits until the editor answers the identity check, then records the port and whether scenarios were enabled
7. With `--watchdog`: starts `uaip_watchdog.py` as a detached process once the editor is ready

After a successful launch, the other skills use the recorded port automatically. Do not pass the port to them again unless the user names a different one.

## Report

| Output / exit code | Meaning | What to tell the user |
|---|---|---|
| `HTTP server is ready. (Ns elapsed)`, exit 0 | Launched and verified | The elapsed time and the port |
| `INFO: The UAIP HTTP server is already answering on port N.`, exit 0 | This project's editor is already running in HTTP API mode | It was already up; nothing was started |
| The line above followed by `WARNING: --enable-scenario was requested, but ...` | The running editor may not accept scenarios | To enable scenarios, the user closes the editor, then runs this skill again with scenarios |
| `ERROR: ... running in MCP-only mode ...`, exit 2 | This project's editor runs in MCP-only mode (the MCP bridge, or the demo build) | Close that editor, then run `$uaip:launch` again. The demo build does not support this plugin |
| `INFO: Port N is free, but this project's UAIP HTTP server is already answering on the default port 8765.`, exit 0 | The decided port (from a stale launch record) was free, but this project's editor is already running in HTTP API mode on 8765 | It was already up on 8765; nothing was started. Drop `--port` (or use 8765) on later calls so the recorded port stops pointing at an empty one |
| The line above followed by `WARNING: --enable-scenario was requested, but ...` | Same as the plain `WARNING` row above, for the editor found on 8765 | Same guidance: close it and run this skill again with scenarios to enable them |
| `ERROR: Port N is free, but this project's editor is already running on the default port 8765 in MCP-only mode ...`, exit 2 | This project's editor is already running on 8765 in MCP-only mode; a stale launch record just named a different, empty port | Close that editor, then run `$uaip:launch` again |
| `ERROR: Port N accepts TCP connections but did not verify ...`, exit 2 | Another program, or an editor still starting up, holds the port | Pick another port, or wait and retry. Nothing was started |
| Other `ERROR:` line, exit 2 | Argument or project problem (port out of range, `.uproject` not unique, engine not found) | The message as printed |
| `ERROR: Editor process exited prematurely` / `TIMEOUT: ...`, exit 1 | The editor did not come up | The message; suggest `$uaip:diag` |

## Engine resolution failure (IMPORTANT)

If the engine installation cannot be resolved (not in the registry or under Program Files), the script lists every location it searched and exits with status 2. It does **not** search the fixed drives unless `--allow-drive-scan` is given.

**Do not add `--allow-drive-scan` and re-run on your own.** The option exists for a person who knows where the engine is installed to type themselves. Report the searched locations and stop; let the user decide.

## Watchdog (`--watchdog`)

The watchdog polls the editor's port on a fixed interval and writes its findings to `Saved/UAIP/WatchDog.log`. It concludes a crash only from "port not listening" together with "crash marker still on disk"; a stretch of unanswered polls alone is logged, not treated as a crash, because a long game-thread operation looks the same from outside. The log is its only output. Use `$uaip:diag` to check reachability and the crash marker.

If the port stays unanswered with no crash marker for `--idle-exit-threshold` consecutive polls (60 by default, about 300 seconds at the default 5-second poll interval), the watchdog concludes the editor closed normally and exits on its own (logged as `Watchdog finished: the editor closed normally ...`), freeing the singleton lock for the next `$uaip:launch --watchdog`. You do not need to find and stop it by hand.

## Editor shutdown policy (IMPORTANT)

Stop the editor with UAIP commands only (through `$uaip:exec`):

- Normal shutdown: `UAIP.Editor.Workspace.ShutdownEditor` with `{"SaveAll": true}` or `{"SaveAll": false}`
- Restart: `UAIP.Editor.Workspace.RestartEditor` with the same parameter

**Never use `taskkill`, `Stop-Process`, `kill -9` or any other process-kill command.** Other Unreal projects on the same machine run the same `UnrealEditor.exe`, so a kill can close unrelated editors, and `tasklist` cannot tell the projects apart.

If the HTTP API has stalled or the editor crashed, do not kill anything. Tell the user and ask them to close the editor window themselves. A crash right after a code change is most likely caused by that change; ask for the latest log so the cause can be fixed.

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
