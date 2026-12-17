---
description: Run a UAIP Automation Test or Automation Spec in this project's editor and report Pass / Fail / Error results
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
argument-hint: "[test name or part of it (e.g. UAIP.Core., UAIP.EditorControl.CommandProvider.RegistersCommands)]"
---

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Step 1: Determine the command

Decide the command and the test name from `$ARGUMENTS`:

- A spec defined with `DEFINE_SPEC` (one exact spec path) → `UAIP.Editor.Execution.RunAutomationSpec`
- A test defined with `IMPLEMENT_SIMPLE_AUTOMATION_TEST`, or a group of tests → `UAIP.Editor.Execution.RunAutomationTest`
- When unclear, use `UAIP.Editor.Execution.RunAutomationTest`

Both commands take the same parameters. These two commands are checked against the editor's implementation and may be run directly; `UAIP.Core.DescribeCommand` returns the same specification if you need it.

| Key | Type | Meaning |
|---|---|---|
| `TestName` | string, required | Part of the test's full path. Matched as a case-insensitive substring; there are **no wildcards** (`*` is taken literally). `UAIP.Core.` selects every test whose path contains that text |
| `TimeoutSec` | number, optional | Time limit in seconds, 1 to 600 (default 60). Over HTTP the editor stops waiting for the answer after 120 seconds unless `exec.py` is given a larger `--timeout` (see Step 2) |
| `RunAllMatching` | boolean, optional | `RunAutomationTest` only: run every match (default `true`) or only the first |
| `MaxMatchingTests` | number, optional | `RunAutomationTest` only: run at most this many matches (1 or more) |

`RunAutomationSpec` always runs a single match, so give it the exact spec path. Use `TestName` for it too; there is no `SpecName` key (the editor rejects it with `InvalidParams`).

## Step 2: Execute

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Execution.RunAutomationTest" '{"TestName": "UAIP.Core.", "MaxMatchingTests": 50}'
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Execution.RunAutomationSpec" '{"TestName": "<exact spec path>"}'
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Execution.RunAutomationTest" '{"TestName": "UAIP.Core.", "TimeoutSec": 300}' --timeout 330
```

How long to wait:

- **Default.** Without `--timeout`, the editor answers a command within 120 seconds. A run that takes longer comes back as exit code 4 (see below) while the tests keep running. Give the Bash tool a `timeout` of 180000 ms. Keep a run short by narrowing `TestName` or setting `MaxMatchingTests`.
- **A longer run.** Set `TimeoutSec`, and pass `--timeout` with a number of seconds **larger than `TimeoutSec`** (about 30 more), up to 1800. `--timeout` is how long the editor waits before answering; when it is not larger than `TimeoutSec`, the editor can give up on the answer before the tests stop. `exec.py` itself waits `--timeout` plus 10 seconds.
- **The Bash tool's own limit.** Give the Bash tool a `timeout` of `--timeout` plus 60 seconds, in milliseconds. Its ceiling is 600000 ms (10 minutes), so for a run that can take close to 10 minutes or more, start the command with the Bash tool's `run_in_background` instead and read its output when you are notified that it finished. Do not start another run while one is going.

Do not add `--port` unless the user names a different port; `exec.py` uses the port recorded by `/uaip:launch`, then 8765.

## Step 3: Read the results

The command itself succeeds even when tests fail: the results are in its artifacts, not in `Success`. `exec.py` prints `  PATH: <path>` for each artifact.

- The **report** artifact (`.json`) has `Summary` (`Pass`, `Fail`, `Skip`, `Cancelled`, `TotalTimeSec`, `Matched`, `Selected`) and `Tests[]` (`Name`, `Result`, `TimeSec`, and `FailMessages` for failures, `SkipMessages` for skip lines, `WarningMessages` for warnings; each list is present only when it has entries). `Result` is one of `Pass`, `Fail`, `Skipped`, `Error`, `Cancelled`. A test that finished without errors but emitted a skip line is `Skipped`, not `Pass`, and is counted in `Summary.Skip`. Warnings do not fail a test and are not in `FailMessages`. Read the file with the Read tool when the inline preview is cut short
- The **log** artifact (`.txt`) has the same results as text lines
- No test matched: the report has one `Error` entry with `No test found matching name`. Check the test name
- `A test run is already in progress.`: another run is still going. Wait for it; do not start another

## Report

```
Test   : <name>
Result : Pass / Skipped / Fail / Error
Time   : <TimeSec>s

[Only on Skipped]
Skip   : <SkipMessages>

[Only on Fail / Error]
Error  : <FailMessages>
Log    : <relevant log lines>

[When present, on any result]
Warn   : <WarningMessages>
```

When several tests ran, start with the counts from `Summary` (and `Matched` vs `Selected` if the run was capped).

## When the command itself fails

| Exit code | What to do |
|---|---|
| 1 with `CapabilityNotAvailable` / `PolicyViolation` | Tell the user which Capability or policy blocked it and ask whether to allow it. Do not change the editor's settings yourself |
| 1 with `InvalidParams` | Fix the parameters using the table above (or `UAIP.Core.DescribeCommand`) |
| 3 | The editor is not reachable or could not be verified. Follow the `ERROR:` line (usually `/uaip:launch`) |
| 4 | The editor stopped waiting; **the tests may still be running**. Do not resend. Report it, and check again later. If the run simply needs longer, the next run can pass a larger `--timeout` (see Step 2) |
| 5 / 6 | The report or log could not be saved or read. Report it; do not start the run again while it may still be going |

## Editor stall / crash policy (IMPORTANT)

If the editor stops answering during a test run, or you suspect it crashed:

- **Never use `taskkill`, `Stop-Process` or any other process-kill command.** Other Unreal projects on the same machine run the same `UnrealEditor.exe`, so a kill can close unrelated editors, and `tasklist` cannot tell the projects apart.
- For a normal shutdown or restart, use `UAIP.Editor.Workspace.ShutdownEditor` / `UAIP.Editor.Workspace.RestartEditor` (through `/uaip:exec`).
- If the editor cannot be reached at all, **tell the user and ask them to close the editor window themselves.** A crash is most often caused by a code change just made (especially `DEFINE_SPEC` `Describe` / `It` shapes, global static initialisers, or anything touching `FAutomationTestFramework` from an unexpected thread). Ask for the latest log so the cause can be found; `/uaip:diag` shows the crash marker and crash diagnostics.

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
