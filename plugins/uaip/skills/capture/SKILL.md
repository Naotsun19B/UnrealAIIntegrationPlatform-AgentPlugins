---
description: Run a UAIP capture or dump command against this project's editor and display the resulting image or JSON
allowed-tools:
  - Bash(python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py":*)
  - Read(Saved/UAIP/temp/**)
argument-hint: "[capture target (e.g. active window, graph viewport, OutputLog, editor state)]"
---

The command blocks below are for the Bash tool (Git Bash on Windows). Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Step 1: Select the command

Pick the command and parameters from `$ARGUMENTS`. The commands in this table are checked against the editor's implementation and may be run directly:

| Intent | Command | Example parameters |
|---|---|---|
| Screenshot of the active window | `UAIP.Editor.Observation.CaptureActiveWindowImage` | `{}` |
| Screenshot of a graph editor (Blueprint, Material, ...) | `UAIP.Editor.Observation.CaptureGraphViewportImage` | `{"TabId": "BP_MyActor"}` |
| Screenshot of an editor tab | `UAIP.Editor.Observation.CaptureEditorTabImage` | `{"TabId": "OutputLog"}` |
| Dump editor state (open assets, active tab, PIE state) | `UAIP.Editor.Observation.DumpEditorState` | `{}` |
| Dump selection state | `UAIP.Editor.Observation.DumpSelectionState` | `{}` |
| List open asset editors | `UAIP.Editor.Observation.DumpOpenTabs` | `{}` |
| Dump the Output Log | `UAIP.Editor.Observation.DumpOutputLog` | `{"MaxLines": 200}` |
| Dump the Message Log | `UAIP.Editor.Observation.DumpMessageLog` | `{}` |
| Dump the Slate widget tree | `UAIP.Editor.Observation.DumpSlateTree` | `{"MaxNodes": 2000}` |

For anything else, use `/uaip:exec`, which finds the command and reads its parameter schema first.

### The two kinds of `TabId`

The two screenshot commands both take a `TabId`, but they mean different things. Neither accepts a string containing `/`, so a full asset path such as `/Game/Blueprints/BP_MyActor` is rejected with `InvalidParams`.

- **`CaptureGraphViewportImage`**: `TabId` names the open asset whose graph editor to capture, by its asset name: the text after the last `/` of its path (`BP_MyActor`, or `BP_MyActor.BP_MyActor`). The editor matches it against the assets currently open in an asset editor, so:
  1. Make sure the asset is open. If it is not, open it first with `UAIP.Editor.Assets.OpenAsset` and `{"AssetPath": "/Game/Blueprints/BP_MyActor"}` (through `/uaip:exec`)
  2. To see what is open, run `DumpOpenTabs` and take the name from each `Tabs[].AssetPath` in its JSON artifact
  3. Use a name specific enough that no other open asset's name contains it; the first match wins
  4. `NotFound` means no open asset editor with a graph matched the name
- **`CaptureEditorTabImage`**: `TabId` is a Slate tab identifier such as `OutputLog` or `LevelEditorViewport`, not an asset path. The active tab's identifier is `ActiveTabId` in the `DumpEditorState` artifact. Only a tab that is currently open can be captured; `OutputLog`, for instance, fails unless the Output Log is open. A tab that is not open fails with `ExecutionFailed`.

If the result does not match what is described here, read the command's own description with `UAIP.Core.DescribeCommand` (see `/uaip:exec`).

## Step 2: Execute

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Observation.CaptureActiveWindowImage"
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Observation.CaptureGraphViewportImage" '{"TabId": "BP_MyActor"}'
python "${CLAUDE_PLUGIN_ROOT}/scripts/exec.py" "UAIP.Editor.Observation.DumpOutputLog" '{"MaxLines": 200}'
```

Do not add `--port` unless the user names a different port; `exec.py` uses the port recorded by `/uaip:launch`, then 8765.

## Step 3: Display the result

`exec.py` saves each artifact and prints `  [<type>] <file name>` followed by `  PATH: <path>`:

- `.png` image: open the `PATH:` with the Read tool to see it
- `.json` / `.txt` / `.log`: a short `body:` preview is printed inline. Read the file at `PATH:` when you need more than the preview
- `Full response saved: <path>` holds the whole response

If a line says `NOTE: it contained the token value, which is masked in that copy`, the saved copy is safe to read; do not open or quote the unmodified original it names.

## When it fails

| Exit code / ErrorCode | What to do |
|---|---|
| 3 | The editor is not reachable or could not be verified. Follow the `ERROR:` line (usually `/uaip:launch`) |
| `InvalidParams` | Check the `TabId` rules above, or re-read the schema with `UAIP.Core.DescribeCommand` |
| `NotFound` / `ExecutionFailed` | The asset or tab is not open or does not exist. Check with `DumpOpenTabs` / `DumpEditorState` |
| `PolicyViolation` on `DumpOutputLog` / `DumpMessageLog` | The editor's SafetyPolicy does not allow log dumps. Tell the user; do not change the editor's settings yourself |
| 4 / 6 | The result is unknown. Do not resend; report it |
| 5 | The capture ran but an artifact could not be saved. Report which one is missing |

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
