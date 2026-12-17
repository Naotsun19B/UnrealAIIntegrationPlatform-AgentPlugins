---
description: |
  Design and run a UAIP scenario (an ordered batch of commands such as LoadMap, PIE, Capture, Assert)
  against this project's editor, then report each step's result and the artifacts.
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
  - Edit(Saved/UAIP/Requests/**)
argument-hint: "[scenario intent or scenario JSON]"
---

A scenario submits an ordered list of UAIP commands as one request. The editor runs the steps in order (for up to 30 minutes) and returns every step's result together.

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Prerequisite: scenarios must be enabled when the editor starts

The editor accepts scenarios only if it was started with scenario submission enabled. Start it with the launch skill and ask for scenarios: `/uaip:launch scenario`.

- An editor that is already running without it cannot be switched on: the user closes it, then runs `/uaip:launch scenario`
- Submitting to an editor without it fails with a top-level `ErrorCode: PolicyViolation` and no step results (exit code 1). Tell the user to close the editor and start it again with scenarios enabled

## Step 1: Check the editor

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Core.HealthCheck"
```

- Exit code 0 → go to Step 2
- Exit code 3 → follow the `ERROR:` line (usually: start the editor with `/uaip:launch scenario`)

Do not add `--port` unless the user names a different port; `exec.py` uses the port recorded by `/uaip:launch`, then 8765.

## Step 2: Build the scenario JSON

If `$ARGUMENTS` already holds a complete scenario, use it. Otherwise build one from the intent.

### Shape

- Top level: `ScenarioName` (string, `[A-Za-z0-9_]`, required), `Steps` (array, required, not empty), `Variables` (object, optional)
- Each step: `{ "StepName", "CommandName", "Params"?, "AbortOnFailure"?, "RetryCount"?, "TimeoutSeconds"? }`
  - `StepName`: string, `[A-Za-z0-9_]` only, unique within `Steps`
  - `CommandName`: a fully qualified UAIP command name
  - `Params`: the command's parameters, exactly as for a single command. For a command you have not used before, read its schema with `UAIP.Core.DescribeCommand` first (see `/uaip:exec`); if its `ParameterSchema` is `null`, do not guess its parameters
  - `AbortOnFailure`: boolean (default `true`). When a step with `true` fails, the remaining steps are skipped
  - `RetryCount`: number (default `0`, capped by the editor; `PolicyViolation` is never retried)
  - `TimeoutSeconds`: number, per step, up to 600. The whole scenario is still capped at 1800 seconds
- The whole request is limited to 1 MiB (1,048,576 bytes of UTF-8), the same cap the editor applies to every scenario. A single command sent with `/uaip:exec` stays limited to 64 KiB

### Who may run each step

Scenarios have no separate allowlist. Each step is authorised exactly like a single command: by the editor's Capability grants and SafetyPolicy.

- An unknown `CommandName` → that step fails with `CommandNotFound`
- A missing Capability → `CapabilityNotAvailable`
- Denied by the SafetyPolicy → `PolicyViolation`

### Template references

A later step's `Params` strings can use earlier results:

- `${StepName.Success}`: boolean
- `${StepName.Data.<pointer>}`: a value from that step's response, type preserved. In the pointer, `.` and `/` both separate segments; start the pointer with `/` to read it as a literal JSON Pointer instead (the only way to address a key that contains `.`). `${StepName.Data}` addresses the whole object
- `${StepName.Artifacts.<artifactId>}` / `${StepName.Artifacts[<index>]}`
- `${Variables.<key>}`: a value from the top-level `Variables`

If a string is **exactly** one `${...}` expression, the resolved value replaces the whole string and keeps its type. Otherwise the pieces are joined as a string. Resolution is single-pass: a resolved value that looks like a template is not evaluated again.

Because the type is kept, a variable spliced into a `string` parameter must itself be a string: write `"TargetHp": "100"`, not `100`, when it feeds `ExpectedValue`.

### Example

The commands and parameters in this example are checked against the editor's implementation:

```json
{
  "ScenarioName": "HealthSmokeTest",
  "Variables": { "TargetHp": "100" },
  "Steps": [
    { "StepName": "Start", "CommandName": "UAIP.Runtime.PIE.StartPIE" },
    { "StepName": "Load", "CommandName": "UAIP.Runtime.PIE.LoadMap", "Params": { "MapPath": "/Game/Maps/TestMap" } },
    { "StepName": "Wait", "CommandName": "UAIP.Runtime.Assertion.WaitSeconds", "Params": { "Seconds": 2 } },
    { "StepName": "Cap", "CommandName": "UAIP.Editor.Observation.CaptureActiveWindowImage" },
    {
      "StepName": "Check",
      "CommandName": "UAIP.Runtime.Assertion.AssertActorProperty",
      "Params": { "ActorIdentifier": "PlayerCharacter", "PropertyName": "Health", "ExpectedValue": "${Variables.TargetHp}" }
    },
    { "StepName": "Stop", "CommandName": "UAIP.Runtime.PIE.StopPIE" }
  ]
}
```

`MapPath` is a package path of an existing map, without the `.MapName` suffix. `LoadMap` loads the map into the running play session, so it comes after `StartPIE`. `Seconds` is at most 60.

Every command in this example works on a default configuration. Before adding another command, check `Result.Available` and `Result.RequiredCapabilities` in its `UAIP.Core.DescribeCommand` output: a command that needs a Capability the editor does not grant by default (for example `UAIP.Runtime.Observation.CheckpointCapture`, which needs `RuntimeCapture`) fails the whole scenario at that step.

## Step 3: Write the scenario to a request file

Write the JSON with the Write tool to `Saved/UAIP/Requests/<name>.json` in the project folder (for example `Saved/UAIP/Requests/health-smoke-test.json`). `exec.py` accepts scenario files only from that folder, and deletes the file once it has read it (add `--keep-request` to keep it).

## Step 4: Submit it in the background

A scenario can run for up to 30 minutes, and the Bash tool stops a foreground command after at most 10 minutes. **Always run the submission with the Bash tool's `run_in_background` option**, then wait for the completion notification before reading the output. Do not poll it, and do not run it in the foreground.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" --scenario-file Saved/UAIP/Requests/health-smoke-test.json
```

While it runs:

- Do not send other UAIP commands. The editor refuses them with `TooManyRequests` until the scenario finishes
- Work that does not touch the editor is fine
- If a submission was run in the foreground and cut off, treat the result as unknown: **do not submit it again**; check the editor's state first

If a UAIP MCP server is configured in this session, its `uaip_run_scenario` MCP tool runs the same scenario object and is an alternative to this step.

## Step 5: Read the result

`exec.py` prints a summary, then the response:

```
Scenario: Status "<status>", AllStepsSucceeded <bool>, <N> step result(s) for <M> submitted step(s):
  [OK] Step 1: "<StepName>"
  [FAILED] Step 2: "<StepName>" ErrorCode: "<code>" ErrorMessage: "<message>"
```

- `Status` is `Completed`, `Failed` or `TimedOut`. `TimedOut` means the editor stopped the scenario at its 1800-second limit
- Fewer step results than submitted steps: a failed step with `AbortOnFailure: true` skipped the rest. That includes a final cleanup step such as `StopPIE`, so check with `UAIP.Editor.Observation.DumpEditorState` whether PIE is still running, and stop it with `UAIP.Runtime.PIE.StopPIE` if so
- `Artifacts (N):` lists every artifact of the scenario, each with a `  PATH: <path>` line. Open images with the Read tool
- `Full response saved: <path>` holds the complete response; read it for step details the summary leaves out

Report:

```
Scenario: <ScenarioName>: Status=<status>, AllStepsSucceeded=<bool>, <N> artifacts
[Each failed step with its ErrorCode and ErrorMessage]
```

## Exit codes

| Code | Meaning | What to do |
|---|---|---|
| 0 | Every step succeeded and every artifact was saved | Report the result |
| 1 | A step failed, or the editor refused the scenario (`ErrorCode`) | Report the failed steps; see the ErrorCode table below |
| 2 | Bad input: file outside `Saved/UAIP/Requests/`, invalid JSON, over 1 MiB, not a UE project folder. Nothing was sent | Fix the file and submit again |
| 3 | This project's editor could not be reached, verified or authenticated with. Nothing was carried out | Follow the `ERROR:` line (usually `/uaip:launch scenario`) |
| 4 | Timed out (`Status: TimedOut`, or the answer did not arrive). **The result is unknown**: steps may still be running in the editor | **Do not resubmit.** Tell the user and check the editor's state first |
| 5 | Every step succeeded, but some artifacts could not be saved | Report which are missing; do not resubmit just to get them |
| 6 | The response could not be interpreted. **The result is unknown** | **Do not resubmit.** Check the editor's state first |

## ErrorCode guidance

| ErrorCode / situation | What to do |
|---|---|
| `CapabilityNotAvailable` / `PolicyViolation` | Tell the user which Capability or policy blocked the step (from `ErrorMessage`) and ask whether they want to allow it. Do not change the editor's configuration yourself. A top-level `PolicyViolation` with no step results means scenarios are not enabled: see the prerequisite above |
| `NotFound` | An ID or path in a step does not exist or is the wrong kind (asset path, tab ID, actor label). Check with `UAIP.Editor.Observation.DumpEditorState` or a similar dump |
| `InvalidParams` | Re-read that step's command schema with `UAIP.Core.DescribeCommand` and fix key names, types and ranges |
| `CommandNotFound` | The step's `CommandName` is wrong. Search with `UAIP.Core.ListCommands` |
| `TooManyRequests` | The editor was busy with another command or scenario and did not start this one. Wait for it to finish, then submit again |
| `exec.py` reports that an output limit was exceeded | Use parameters that narrow the output (`Limit`, `MaxLines` and the like) |
| Cannot connect (exit code 3) | Start the editor with `/uaip:launch scenario` |

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
