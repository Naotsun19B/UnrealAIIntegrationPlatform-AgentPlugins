---
description: |
  Entry point for controlling this project's UE Editor through the UAIP HTTP API. Accepts natural language
  or a UAIP command name, finds the right command and routes to the matching sub-skill.
  Triggers: "/uaip", "via UAIP", "in the editor", "run in UE"
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
  - Edit(Saved/UAIP/Requests/**)
  - Skill(uaip:launch)
  - Skill(uaip:health)
  - Skill(uaip:diag)
  - Skill(uaip:exec)
  - Skill(uaip:capture)
  - Skill(uaip:test)
  - Skill(uaip:scenario)
argument-hint: "[what to do (e.g. UAIP.Core.HealthCheck, take a screenshot, show the log)]"
---

Control this project's UE Editor through the UAIP HTTP API. All requests go through the bundled `exec.py`, which verifies that the program on the port is this project's UAIP editor before it attaches the token.

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

**Security boundary**: the bundled scripts run without a permission prompt, so any command name reaches the editor. What a command is allowed to do is decided by the editor itself, through its Capability grants and SafetyPolicy. A refusal comes back as `CapabilityNotAvailable` or `PolicyViolation`; never change the editor's settings to get around one.

## Step 1: Check that the editor answers

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.HealthCheck"
```

- Exit code 0 → go to Step 2
- Exit code 3 → call `Skill(uaip:launch)` (with the argument `scenario` if the request needs a scenario, or `port N` if the user named a port), then run the check once more
  - If the `ERROR:` line says the editor is in MCP-only mode, or that another program holds the port, launching will not help: report the message and stop
- Exit code 2 → the current folder is not a UE project folder. Report the `ERROR:` line and stop

Do not add `--port` unless the user names a different port; `exec.py` uses the port recorded by `/uaip:launch`, then 8765.

## Step 2: Resolve the command name

### 2-A: The name is given

If `$ARGUMENTS` contains a fully qualified UAIP command name (e.g. `UAIP.Core.HealthCheck`, `UAIP.Editor.Observation.DumpEditorState`), go to Step 3.

### 2-B: Natural language only

Search the implemented commands with a keyword and a limit. Never fetch the whole list unfiltered:

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.ListCommands" '{"KeywordFilter": "screenshot", "Limit": 20, "IncludeDescription": true}'
```

`KeywordFilter` matches the name or the description, case-insensitively; try a second keyword if the first finds nothing. Candidates are in `Result.Commands[]` (`Name`, `Description`, `Available`).

- **Match found**: take its `Name` and go to Step 3
- **No match**: tell the user that no command is implemented for the request, and suggest up to 3 commands with a similar purpose if any exist

### How parameters are decided

Every route below follows the same three steps: find the command (`UAIP.Core.ListCommands`), read its parameter schema (`UAIP.Core.DescribeCommand` with `{"Name": "<CommandName>"}`), then run it with `exec.py`.

- Commands listed in a sub-skill's example table are checked against the editor's implementation and may be run directly
- Any other command must go through DescribeCommand first. **If its `ParameterSchema` is `null`, stop and report** that the command publishes no parameter specification; do not guess parameter names

## Step 3: Route to a sub-skill

| Request | Delegate to |
|---|---|
| Start the editor (or switch it to a port, or enable scenarios) | `Skill(uaip:launch)` |
| Health check only (`UAIP.Core.HealthCheck`) | `Skill(uaip:health)` |
| Crash, freeze or "is it running?" diagnosis | `Skill(uaip:diag)` |
| Tests (`UAIP.Editor.Execution.RunAutomationTest` / `UAIP.Editor.Execution.RunAutomationSpec`) | `Skill(uaip:test)` with `$ARGUMENTS` |
| A multi-step flow run as one scenario | `Skill(uaip:scenario)` with `$ARGUMENTS` |
| Captures and dumps (`UAIP.Editor.Observation.Capture*` / `UAIP.Editor.Observation.Dump*`) | `Skill(uaip:capture)` with `$ARGUMENTS` |
| Everything else, including shutting down or restarting the editor (`UAIP.Editor.Workspace.ShutdownEditor` / `UAIP.Editor.Workspace.RestartEditor` with `SaveAll`) | `Skill(uaip:exec)` with `"<CommandName> <parameters JSON>"` |

Never stop the editor with a process-kill command (`taskkill`, `Stop-Process`); other projects' editors run the same executable.

## Request files

When you run a command yourself and its parameters contain quotes, line breaks or long text, write them with the Write tool to `Saved/UAIP/Requests/<name>.json` in the project folder and pass `--params-file Saved/UAIP/Requests/<name>.json` instead of a JSON argument. `exec.py` reads only from that folder and deletes the file after reading it.

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | Success, and every artifact was saved | Continue |
| 1 | The editor reported a failure (`Success: false`, or an `ErrorCode`) | See the ErrorCode table below |
| 2 | Bad arguments or input. Nothing was sent | Fix the input |
| 3 | This project's editor could not be reached, verified or authenticated with. Nothing was carried out | Follow the `ERROR:` line; usually `Skill(uaip:launch)` |
| 4 | Timed out. **The result is unknown**; the editor may still be working on it | **Do not resend.** Tell the user and check the editor's state first |
| 5 | Succeeded, but some artifacts could not be saved | Report what is missing; do not re-run a state-changing command to get them |
| 6 | The response could not be interpreted. **The result is unknown** | If the command changes editor state, **do not resend**; check the state first |

## ErrorCode guidance

| ErrorCode / situation | What to do |
|---|---|
| `CapabilityNotAvailable` / `PolicyViolation` | Tell the user which Capability or policy blocked the command (from `ErrorMessage`, or `RequiredCapabilities` from DescribeCommand) and ask whether they want to allow it. Do not change the editor's configuration yourself |
| `NotFound` | The ID or path does not name something that exists, or is the wrong kind (asset path, tab ID, actor label). Check what exists with `UAIP.Editor.Observation.DumpEditorState` or a similar dump |
| `InvalidParams` | Re-read the schema with `UAIP.Core.DescribeCommand` and fix key names, types and ranges. Do not guess keys |
| `CommandNotFound` | The name is wrong. Search again with `UAIP.Core.ListCommands` |
| `TooManyRequests` | The editor runs one command at a time and refuses others while a scenario runs. The command was not carried out; wait, then send it again |
| `exec.py` reports that an output limit was exceeded | Use parameters that narrow the output (`Limit`, `MaxLines`, `FilterText` and the like) |
| Cannot connect (exit code 3) | Start the editor with `/uaip:launch` |

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
