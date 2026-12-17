---
description: Run a UAIP diagnostic report (HTTP reachability, TCP port, crash marker, crash diagnostics) and display the result
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/diag.py":*)
argument-hint: "[port N]"
---

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder.

## Steps

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/diag.py"
```

The project root defaults to the current folder. The port defaults to the one `/uaip:launch` last recorded for this project, falling back to 8765 when there is no record. To check a different port (for example, an editor started outside `/uaip:launch`), pass it explicitly:

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/diag.py" --port 9000
```

The diagnostic never reads a token file and never sends a credential, so it can observe an editor whose authentication is the problem.

## Report

The script prints one status report:

- **HTTP Server**: whether the UAIP endpoint answers (`OK` / `UNREACHABLE`), the detected transport mode (`http` / `mcp` / `undetermined`) and the authentication state
- **TCP Port**: whether the port accepts a TCP connection (`LISTENING` / `NOT LISTENING` / `UNKNOWN`)
- **Crash Marker**: whether `Saved/UAIP/.crashmarker` (written by the UE crash hook) is present, read together with the TCP port state
- **Crash Diagnostics**: the latest `CrashDiagnostics.txt` under `Saved/Crashes/`

Exit code: `0` when the endpoint is reachable, `1` when it is not, `2` on an argument error.

## Options

- `--port <port>`: UAIP HTTP port (default: the port `/uaip:launch` last recorded, then `8765`)
- `--host <host>`: UAIP HTTP host (default: `localhost`). **Must be a loopback address** (`localhost` / `127.0.0.1` / `::1`); anything else is refused. This is a local diagnostic only
- `--project-root <path>`: the UE project root (default: the current folder). Only needed when running from another folder
- `--mode {auto,http,mcp}`: pin the endpoint probe to a known transport instead of detecting it (default: `auto`)

## When to use

- After a suspected editor crash or freeze during automated operations
- To check the crash marker and crash diagnostics after a crash
- Before restarting the editor, to understand why the previous run failed

## Follow-up actions

- Exit code `1` (**HTTP Server** is `UNREACHABLE`): the editor may have crashed, frozen or not been started. Use `/uaip:launch`
- **HTTP Server** is `OK` with mode `mcp`: the editor runs in MCP-only mode. The `/uaip:*` skills need HTTP API mode: close the editor, then `/uaip:launch`
- Exit code `2` (argument error, e.g. a non-loopback `--host`): fix the argument and run again
- **Crash Marker** is `PRESENT` and the port is not listening: the UE crash hook fired. Check **Crash Diagnostics**
- **Crash Diagnostics** shows a path: read that `CrashDiagnostics.txt` for the relevant file locations

Never kill the editor process to recover (`taskkill`, `Stop-Process` and the like can close other projects' editors). Ask the user to close the editor window.

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
