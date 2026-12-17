Text that only the Claude Code version of the `uaip` skills uses. Each `## name` section replaces `{{name}}` in `src/uaip/skills/`.

## shell-note

The command blocks below are for the Bash tool (Git Bash on Windows).

## run-exactly

Run each command below exactly as shown, as a single command. Do not chain anything onto it (such as `; echo $?` or `&&`): the Bash tool already reports a non-zero exit code, and anything added falls outside this skill's pre-approval and makes Claude Code ask the user for permission.

## scripts-approval

the bundled scripts run without a permission prompt, so any command name reaches the editor.

## exec-approval

this skill runs `exec.py` without a permission prompt, so any command name reaches the editor.

## with-read-tool

with the Read tool

## with-image-tool

with the Read tool

## with-write-tool

with the Write tool

## run-forms

Without parameters, or with simple ones:

{{run-exactly}}

```uaip-command
exec.py "<CommandName>"
exec.py "<CommandName>" '<parameters JSON>'
```

**Parameters with quotes, apostrophes, backslashes, line breaks or long text** (asset names, Python code, messages): do not put them on the command line. Write the JSON object {{with-write-tool}} to `Saved/UAIP/Requests/<name>.json` in the project folder, then pass that file:

```uaip-command
exec.py "<CommandName>" --params-file Saved/UAIP/Requests/<name>.json
```

## request-files

When you run a command yourself and its parameters contain quotes, line breaks or long text, write them {{with-write-tool}} to `Saved/UAIP/Requests/<name>.json` in the project folder and pass `--params-file Saved/UAIP/Requests/<name>.json` instead of a JSON argument. `exec.py` reads only from that folder and deletes the file after reading it.

## default-wait

Give the Bash tool a `timeout` of 180000 ms.

## exec-long-wait

- **The Bash tool's own limit.** Give the Bash tool a `timeout` of `--timeout` plus 60 seconds, in milliseconds. Its ceiling is 600000 ms (10 minutes); for a run that can take close to that or more, start the command with the Bash tool's `run_in_background` instead and read its output when notified that it finished.

## test-long-wait

- **The Bash tool's own limit.** Give the Bash tool a `timeout` of `--timeout` plus 60 seconds, in milliseconds. Its ceiling is 600000 ms (10 minutes), so for a run that can take close to 10 minutes or more, start the command with the Bash tool's `run_in_background` instead and read its output when you are notified that it finished. Do not start another run while one is going.

## launch-wait

which is longer than the Bash tool's default limit. Give the Bash tool a `timeout` of 300000 ms.

## scenario-background

A scenario can run for up to 30 minutes, and the Bash tool stops a foreground command after at most 10 minutes. **Always run the submission with the Bash tool's `run_in_background` option**, then wait for the completion notification before reading the output. Do not poll it, and do not run it in the foreground.
