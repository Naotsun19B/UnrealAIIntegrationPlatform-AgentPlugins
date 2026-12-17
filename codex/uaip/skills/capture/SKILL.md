---
name: capture
description: Run a UAIP capture or dump command against this project's editor and display the resulting image or JSON
---

The command blocks below are for PowerShell. In them, `<plugin-dir>` is the folder two levels above the folder that holds this `SKILL.md`: replace it with that absolute path. Run them from the UE project folder: the folder that contains exactly one `.uproject` file.

## Step 1: Select the command

Pick the command and parameters from the user's request. The commands in this table are checked against the editor's implementation and may be run directly:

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

For anything else, use `$uaip:exec`, which finds the command and reads its parameter schema first.

### The two kinds of `TabId`

The two screenshot commands both take a `TabId`, but they mean different things. Neither accepts a string containing `/`, so a full asset path such as `/Game/Blueprints/BP_MyActor` is rejected with `InvalidParams`.

- **`CaptureGraphViewportImage`**: `TabId` names the open asset whose graph editor to capture, by its asset name: the text after the last `/` of its path (`BP_MyActor`, or `BP_MyActor.BP_MyActor`). The editor matches it against the assets currently open in an asset editor, so:
  1. Make sure the asset is open. If it is not, open it first with `UAIP.Editor.Assets.OpenAsset` and `{"AssetPath": "/Game/Blueprints/BP_MyActor"}` (through `$uaip:exec`)
  2. To see what is open, run `DumpOpenTabs` and take the name from each `Tabs[].AssetPath` in its JSON artifact
  3. Use a name specific enough that no other open asset's name contains it; the first match wins
  4. `NotFound` means no open asset editor with a graph matched the name
- **`CaptureEditorTabImage`**: `TabId` is a Slate tab identifier such as `OutputLog` or `LevelEditorViewport`, not an asset path. The active tab's identifier is `ActiveTabId` in the `DumpEditorState` artifact. Only a tab that is currently open can be captured; `OutputLog`, for instance, fails unless the Output Log is open. A tab that is not open fails with `ExecutionFailed`.

If the result does not match what is described here, read the command's own description with `UAIP.Core.DescribeCommand` (see `$uaip:exec`).

## Step 2: Execute

Run each command below as shown, one at a time, and keep the `; exit $LASTEXITCODE` at the end: without it, PowerShell reports every failure as exit code 1.

```powershell
python "<plugin-dir>/scripts/exec.py" "UAIP.Editor.Observation.CaptureActiveWindowImage"; exit $LASTEXITCODE
```

Write this to `Saved/UAIP/Requests/capture-graph-viewport-image.json`:

```json
{"TabId": "BP_MyActor"}
```

Then run:

```powershell
python "<plugin-dir>/scripts/exec.py" "UAIP.Editor.Observation.CaptureGraphViewportImage" --params-file Saved/UAIP/Requests/capture-graph-viewport-image.json; exit $LASTEXITCODE
```

Write this to `Saved/UAIP/Requests/dump-output-log.json`:

```json
{"MaxLines": 200}
```

Then run:

```powershell
python "<plugin-dir>/scripts/exec.py" "UAIP.Editor.Observation.DumpOutputLog" --params-file Saved/UAIP/Requests/dump-output-log.json; exit $LASTEXITCODE
```

Do not add `--port` unless the user names a different port; `exec.py` uses the port recorded by `$uaip:launch`, then 8765.

## Step 3: Display the result

`exec.py` saves each artifact and prints `  [<type>] <file name>` followed by `  PATH: <path>`:

- `.png` image: open the `PATH:` with your image viewing tool to see it
- `.json` / `.txt` / `.log`: a short `body:` preview is printed inline. Read the file at `PATH:` when you need more than the preview
- `Full response saved: <path>` holds the whole response

If a line says `NOTE: it contained the token value, which is masked in that copy`, the saved copy is safe to read; do not open or quote the unmodified original it names.

## When it fails

| Exit code / ErrorCode | What to do |
|---|---|
| 3 | The editor is not reachable or could not be verified. Follow the `ERROR:` line (usually `$uaip:launch`) |
| `InvalidParams` | Check the `TabId` rules above, or re-read the schema with `UAIP.Core.DescribeCommand` |
| `NotFound` / `ExecutionFailed` | The asset or tab is not open or does not exist. Check with `DumpOpenTabs` / `DumpEditorState` |
| `PolicyViolation` on `DumpOutputLog` / `DumpMessageLog` | The editor's SafetyPolicy does not allow log dumps. Tell the user; do not change the editor's settings yourself |
| 4 / 6 | The result is unknown. Do not resend; report it |
| 5 | The capture ran but an artifact could not be saved. Report which one is missing |

<!-- Copyright 2026 Naotsun. Licensed under the MIT License. -->
