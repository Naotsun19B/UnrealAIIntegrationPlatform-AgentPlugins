---
description: Run a health check against this project's UAIP editor over HTTP and report its status
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
argument-hint: "[port N]"
---

{{shell-note}} Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Steps

{{run-exactly}}

```uaip-command
exec.py "UAIP.Core.HealthCheck"
```

Do not add `--port` normally: `exec.py` uses the port recorded by `/uaip:launch`, then 8765. Add `--port N` only when the user names a different port:

```uaip-command
exec.py "UAIP.Core.HealthCheck" --port 9000
```

Before it sends anything, `exec.py` verifies that the program on the port is this project's UAIP editor. Only then does it read the token file itself and attach the token to the request internally. The token value never appears on a command line or in this skill's output.

## Report

| Exit code | Report |
|---|---|
| 0 | Connected. From the response's `Result`, show `Status`, `UAIPVersion`, `EngineVersion`, `BuildConfig` and `QueueCongestion`, plus the port from the `Editor: port N ...` line |
| 3 | Not connected, or the program on the port could not be verified as this project's editor. Show the `ERROR:` line. If it says the editor is in MCP-only mode, the user closes it and runs `/uaip:launch`; otherwise suggest `/uaip:launch` |
| 2 | The current folder is not a UE project folder (no `.uproject`, or more than one). Show the `ERROR:` line |
| 4, 6 | The editor did not answer in time or answered something unreadable. Show the `ERROR:` line; suggest `/uaip:diag` |

## Security note

`Saved/UAIP/EditorHttpAuthToken.txt` is a plaintext local secret: any local process that can read it can send UAIP commands to the running editor. Treat it like any other credential file. Never print its contents, and never put it on a command line (a value on a command line is visible to other local processes).

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
