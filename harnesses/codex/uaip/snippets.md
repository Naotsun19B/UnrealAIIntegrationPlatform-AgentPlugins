Text that only the Codex version of the `uaip` skills uses. Each `## name` section replaces `{{name}}` in `src/uaip/skills/`.

## shell-note

The command blocks below are for PowerShell. In them, `<plugin-dir>` is the folder two levels above the folder that holds this `SKILL.md`: replace it with that absolute path.

## run-exactly

Run each command below as shown, one at a time, and keep the `; exit $LASTEXITCODE` at the end: without it, PowerShell reports every failure as exit code 1.

## scripts-approval

once a bundled script runs, any command name reaches the editor.

## exec-approval

once `exec.py` runs, any command name reaches the editor.

## with-read-tool

## with-image-tool

with your image viewing tool

## with-write-tool

## run-forms

{{run-exactly}}

Without parameters:

```uaip-command
exec.py "<CommandName>"
```

**With parameters**, do not put the JSON on the command line: PowerShell removes its quotes. Write the JSON object to `Saved/UAIP/Requests/<name>.json` in the project folder, then pass that file:

```uaip-command
exec.py "<CommandName>" --params-file Saved/UAIP/Requests/<name>.json
```

## request-files

When you run a command yourself and it takes parameters, write them to `Saved/UAIP/Requests/<name>.json` in the project folder and pass `--params-file Saved/UAIP/Requests/<name>.json`. Do not put JSON on the command line: PowerShell removes its quotes. `exec.py` reads only from that folder and deletes the file after reading it.

## default-wait

Give the shell tool at least 180 seconds. If it returns while the command is still running, keep reading that same command until it exits; do not start it again.

## exec-long-wait

- **The shell tool's own limit.** Give the shell tool `--timeout` plus 60 seconds. If it returns while the command is still running, keep reading that same command until it exits; do not start it again.

## test-long-wait

- **The shell tool's own limit.** Give the shell tool `--timeout` plus 60 seconds. If it returns while the command is still running, keep reading that same command until it exits. Do not start another run while one is going.

## launch-wait

so give the shell tool at least 300 seconds. If it returns while the command is still running, keep reading that same command until it exits; do not start it again.

**Run this command outside the sandbox.** The sandbox runs programs as a separate Windows user, and the editor must run as the user who is signed in. Ask the user to approve running it outside the sandbox. If that is not possible in this session, do not launch the editor from inside the sandbox: ask the user to start it themselves.

## scenario-background

A scenario can run for up to 30 minutes. Give the shell tool the longest time it allows. If it returns while the command is still running, **keep reading that same command until it exits**; do not stop it and do not submit the scenario again.
