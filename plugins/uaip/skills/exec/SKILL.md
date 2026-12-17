---
description: |
  Execute any UAIP command against this project's editor over HTTP and display the result and artifacts.
  Finds the command, reads its parameter schema, then runs it.
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
  - Edit(Saved/UAIP/Requests/**)
argument-hint: "[CommandName] [parameters (JSON or natural language)]"
---

Run one UAIP command through `exec.py` and report what came back.

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

**Security boundary**: this skill runs `exec.py` without a permission prompt, so any command name reaches the editor. What a command is allowed to do is decided by the editor itself, through its Capability grants and SafetyPolicy. A refusal comes back as `CapabilityNotAvailable` or `PolicyViolation`; never change the editor's settings to get around one.

## Step 1: Resolve the command

From `$ARGUMENTS`, take the fully qualified command name (e.g. `UAIP.Editor.Observation.DumpEditorState`) and the parameters (a JSON object, or natural language to turn into one).

### Commands you may run directly

The commands in this table are checked against the editor's implementation. Run them directly, without the lookup below.

| Command | Example parameters |
|---|---|
| `UAIP.Core.HealthCheck` | `{}` |
| `UAIP.Core.GetSystemInfo` | `{}` |
| `UAIP.Core.QueryCapabilities` | `{"IncludeUnavailable": true}` |
| `UAIP.Core.ListCommands` | `{"KeywordFilter": "capture", "Limit": 20, "IncludeDescription": true}` |
| `UAIP.Core.DescribeCommand` | `{"Name": "UAIP.Editor.Assets.OpenAsset"}` |
| `UAIP.Editor.Assets.OpenAsset` | `{"AssetPath": "/Game/Blueprints/BP_MyActor"}` |
| `UAIP.Editor.Observation.DumpEditorState` | `{}` |
| `UAIP.Editor.Observation.DumpOutputLog` | `{"MaxLines": 200, "FilterText": "Error"}` |
| `UAIP.Editor.Execution.RunAutomationTest` | `{"TestName": "UAIP.Core."}` |
| `UAIP.Editor.Workspace.SaveAllPackages` | `{"IncludeMaps": false}` |
| `UAIP.Editor.Workspace.ShutdownEditor` | `{"SaveAll": true}` |
| `UAIP.Editor.Workspace.RestartEditor` | `{"SaveAll": false}` |

`DumpOutputLog` is refused (`PolicyViolation`) unless the editor's SafetyPolicy sets `bAllowLogDump`, which is off by default. The same holds for `DumpMessageLog` and the log readers `UAIP.Editor.Engine.Log.GetLogEntries` / `Toolset.Editor.Toolset.Logs.GetLogEntries`. If one is refused, tell the user that `AllowLogDump=True` is needed under `[UAIP.SafetyPolicy]` in `Config/DefaultUAIP.ini`; do not change it yourself.

For captures and dumps see `/uaip:capture`, for tests `/uaip:test`, and for multi-step flows `/uaip:scenario`.

### Any other command: find it, then read its schema

Do not guess parameter names. For a command that is not in the table above:

1. **Find it.** If you do not know the exact name, search with a keyword and a limit, and read `Result.Commands[].Name` (and `Description`, `Available`) in the output:

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.ListCommands" '{"KeywordFilter": "material", "Limit": 20, "IncludeDescription": true}'
   ```

   `KeywordFilter` matches the name or the description, case-insensitively. `ProviderPrefix` (e.g. `"UAIP.Editor.Observation"`) narrows to one area. If `Result.Truncated` is true, narrow the search rather than raising `Limit`.

2. **Read its parameter schema:**

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.DescribeCommand" '{"Name": "UAIP.Editor.Assets.OpenAsset"}'
   ```

   `Result.ParameterSchema` lists every accepted key with its type, which keys are required, and a description. Build the parameters exactly from it:
   - Write key names exactly as the schema spells them (PascalCase). The editor happens to match key names without regard to case, but do not rely on that
   - Types are checked strictly: a `string` field needs a JSON string even for a number (`"100"`, not `100`); an `integer` field needs a whole number
   - Unlisted keys are rejected when the schema says so (`AdditionalProperties: false`)
   - `Result.RequiredCapabilities` names the Capabilities the command needs; `Result.Available: false` means the editor will refuse it

   **If `Result.ParameterSchema` is `null`, stop.** The command does not publish its parameters, so they cannot be built without guessing. Report the command name and that no parameter specification is available; do not try parameter names.

## Step 2: Execute

Without parameters, or with simple ones:

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "<CommandName>"
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "<CommandName>" '<parameters JSON>'
```

**Parameters with quotes, apostrophes, backslashes, line breaks or long text** (asset names, Python code, messages): do not put them on the command line. Write the JSON object with the Write tool to `Saved/UAIP/Requests/<name>.json` in the project folder, then pass that file:

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "<CommandName>" --params-file Saved/UAIP/Requests/<name>.json
```

- The file must be inside `Saved/UAIP/Requests/` of this project; any other path is refused (exit code 2) and left untouched
- `exec.py` deletes the file once it has read it, so secrets and code do not pile up. Add `--keep-request` only if the file must stay
- The whole request is limited to 64 KiB

**Port**: do not add `--port` normally. `exec.py` uses the port recorded by `/uaip:launch`, then 8765, and verifies each time that the program on that port is this project's UAIP editor before sending the token. Add `--port N` only when the user names a different port.

**Waiting**:

- **Default.** `exec.py` waits up to 130 seconds for a command (the editor itself gives up after 120 seconds). Give the Bash tool a `timeout` of 180000 ms.
- **A longer run.** Pass `--timeout N` (an integer from 1 to 1800) for a command that is known to run long (a big Automation Test, a large save, a slow load) — not something to add speculatively. This raises the editor's own wait for this one command; `exec.py` itself then waits `N` plus 10 seconds. A scenario has its own 1800-second wall-clock limit instead and does not accept `--timeout`.
- **The Bash tool's own limit.** Give the Bash tool a `timeout` of `--timeout` plus 60 seconds, in milliseconds. Its ceiling is 600000 ms (10 minutes); for a run that can take close to that or more, start the command with the Bash tool's `run_in_background` instead and read its output when notified that it finished.

## Step 3: Read the output

| Line | Meaning |
|---|---|
| `Editor: port N (...), verified as this project's UAIP editor.` | The port that was used |
| `HTTP Status: N` followed by JSON | The response. `Result` holds the command's own summary; many commands put their main output in artifacts instead |
| `Full response saved: <path>` | The complete response. Read it with the Read tool when the display was truncated or you need exact values |
| `NOTE: it contained the token value, which is masked in that copy. The unmodified original is <path>` | The saved copy had the token value masked. Do not open or quote the original; tell the user where it is if they need it |
| `Artifacts (N):` then `  [<type>] <file name>` and `  PATH: <path>` | A saved artifact. For a `.png`, open the `PATH:` with the Read tool to see it. `.json` / `.txt` / `.log` show a short `body:` preview; read the file for the full content |
| `ERROR: ...` / `WARNING: ...` | What went wrong, and what not to do |

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | Success, and every artifact was saved | Report the result |
| 1 | The editor reported a failure (`Success: false`, or an `ErrorCode`) | See the ErrorCode table below |
| 2 | Bad arguments or input: wrong argument combination, not a UE project folder, request file outside `Saved/UAIP/Requests/`, invalid JSON, request over 64 KiB. Nothing was sent | Fix the input and run again |
| 3 | This project's editor could not be reached, verified or authenticated with. Nothing was carried out | Follow the `ERROR:` line: usually `/uaip:launch`; if it says another program holds the port, check the port; if it says the editor is in MCP-only mode, the user closes it and runs `/uaip:launch` |
| 4 | Timed out. **The result is unknown**: the editor may still be carrying the command out | **Do not resend.** Tell the user, and check the editor's state (e.g. `UAIP.Editor.Observation.DumpEditorState`) before anything else |
| 5 | The command succeeded, but some artifacts could not be fetched or saved (listed in the `ERROR:` line) | Report what is missing. Do not re-run a command that changes editor state just to get the artifacts; for a read-only command, re-run with parameters that narrow the output |
| 6 | The response could not be interpreted (too large, cut off, or not a UAIP answer). **The result is unknown** | If the command changes editor state, **do not resend**; check the state first. Otherwise narrow the output and try again |

## ErrorCode guidance

| ErrorCode / situation | What to do |
|---|---|
| `CapabilityNotAvailable` / `PolicyViolation` | Tell the user which Capability or policy blocked the command (from `ErrorMessage`, or `RequiredCapabilities` from DescribeCommand) and ask whether they want to allow it. Do not change the editor's configuration yourself |
| `NotFound` | The ID or path does not name something that exists, or is the wrong kind (asset path, tab ID, actor label). Check what exists with `UAIP.Editor.Observation.DumpEditorState` or a similar dump, and re-read the parameter description with DescribeCommand |
| `InvalidParams` | Re-read the schema with `UAIP.Core.DescribeCommand` and fix key names, types and ranges. Do not guess keys |
| `CommandNotFound` | The name is wrong. Search again with `UAIP.Core.ListCommands` |
| `TooManyRequests` | The editor runs one command at a time and refuses others while a scenario runs. The command was not carried out; wait for the other one to finish, then send it again |
| `exec.py` reports that an output limit was exceeded | Use parameters that narrow the output (`Limit`, `MaxLines`, `FilterText` and the like) |
| Cannot connect (exit code 3) | Start the editor with `/uaip:launch` |

## Report

- The command, the exit code and `Success` / `ErrorCode`
- The relevant part of `Result`; artifacts (show images, summarise JSON and text)
- On failure: `ErrorCode` and `ErrorMessage` in full, and the guidance above

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
