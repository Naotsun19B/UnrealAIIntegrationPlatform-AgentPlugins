# UAIP Claude Code Plugin

Eight Claude Code skills (`/uaip:*`) that let Claude Code drive, observe and test a UE Editor
project through the **Unreal AI Integration Platform (UAIP)** HTTP API. Every skill runs a
bundled Python script that finds the right command, reads its parameter schema, and executes it
against this project's editor — never a guess at parameter names, and never a shell command typed
by the model.

## Supported environment

- **Windows (Win64) only.**
- **Python 3.10 or later**, available on `PATH` as `python`. On Windows, if no real Python
  install is on `PATH`, running `python` can silently open the Microsoft Store's placeholder
  ("app execution alias") instead of running anything. If a skill's first command seems to do
  nothing, run `python --version` yourself — it should print `Python 3.10` or later, not open the
  Store. Install Python from [python.org](https://www.python.org/) (or another real
  distribution) and make sure it comes before the Store alias on `PATH`.
- **UAIP 1.2.0 or later**, running with its HTTP API enabled (not MCP-only mode, and not the demo
  build — see "This plugin vs. an MCP server" below).
- This release's own checks confirm every bundled script parses under Python 3.10's grammar, so a
  script written with newer-only syntax would be caught before it ships. They do **not** check
  standard-library differences between 3.10 and later versions — a function or argument that only
  exists in a newer release could still slip through a syntax-only check. Keep an actual Python
  3.10-or-later interpreter installed rather than relying on this check alone.

## Installing

Install from GitHub:

```
/plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
/plugin install uaip@uaip-tools
```

Then restart Claude Code. Or install from a release zip, as below, to pin a version and check its SHA-256.

1. Download the release zip together with its `.sha256` file from the
   [Releases](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/releases) page, and check it (see "Verifying the
   download" below).
2. Extract the zip somewhere **outside** any UE project folder, outside Claude Code's working
   directory, and outside anything listed in your `additionalDirectories` setting — a permanent
   folder only you can write to and do not plan to delete, for example
   `%USERPROFILE%\ClaudePlugins\`. This matters: the extracted `UAIPClaudeCodePlugin` folder is
   where Claude Code actually runs the pre-approved scripts from, so anyone who can write to it
   can change what those pre-approved commands do. Treat write access to this folder as
   equivalent to approval to run code.
3. In Claude Code, run `/plugin marketplace add <path to the extracted UAIPClaudeCodePlugin folder>`.
4. Run `/plugin install uaip@uaip-tools`.
5. Restart Claude Code. Eight `/uaip:*` skills should now be listed.

## Verifying the download

Each release publishes a `.sha256` file next to the zip, with two lines:

```
<sha-256 hex, lowercase>  UAIP-ClaudeCodePlugin-<version>.zip
commit <the commit the release was built from>
```

The same SHA-256 is also recorded in the
[Claude Code Plugin guide](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/blob/main/docs/en/claude-code-plugin.md#release-checksums), as a second,
independent source. Compare both before trusting the zip:

```powershell
Get-FileHash UAIP-ClaudeCodePlugin-<version>.zip -Algorithm SHA256
```

The printed hash must match the first line of the `.sha256` file (case-insensitively) and the
value in that guide.

## Updating, or rolling back to an older release

1. Delete the `plugins/uaip` folder inside the folder you extracted to. An update that only
   overwrites files in place can leave behind files an older version shipped that the new one
   removed. Leave `plugins/uaip-result-view` alone if it is there: it comes from a separate zip
   (see "The other plugin in this marketplace" below).
2. Extract the zip for the version you want — the newest release to update, an older release to
   roll back.
3. In Claude Code, run `/plugin marketplace update uaip-tools`, then `/plugin update uaip@uaip-tools`,
   then restart Claude Code. Updating the marketplace alone only re-reads the folder: the installed copy
   stays at the old version until `/plugin update` replaces it (this is also what rolls back).

If you started the editor with the watchdog option (see "Starting the editor" below), the watchdog
is a separate background process running against the old scripts. It exits on its own a few
minutes after the editor it was watching stops answering — no crash marker, nothing listening — so
an update just has to wait that out; you do not have to find and close it by hand. If you would
rather not wait, closing the editor first and then ending the watchdog process yourself has the
same effect.

## Migrating from an earlier release

Earlier, unreleased copies of this plugin installed under the name `uaip@local-plugins`. If you
have one:

1. In Claude Code, disable and remove the `uaip` plugin and the `local-plugins` marketplace entry.
2. Delete the copy it made on disk — normally under `~/.claude/local-marketplace/plugins/uaip`
   (`%USERPROFILE%\.claude\local-marketplace\plugins\uaip` on Windows).
3. Follow "Installing" above for this release. Leaving the old copy in place alongside this one
   causes the same skill names to be registered twice.

## Starting the editor

Ask for it in chat, or run the skill directly:

```
/uaip:launch
/uaip:launch --port 9000
/uaip:launch --enable-scenario
```

- `--port <N>`: start (or, if it is already running, attach to) the editor on a specific port
  instead of the default. Once the editor has started, the other skills recall that port
  automatically for as long as it stays up; you only name the port again if you want a different
  one.
- `--enable-scenario`: let the editor accept scenario submissions (see `/uaip:scenario` in the
  skill list below). An editor that is already running cannot be switched on remotely — close it
  and run `/uaip:launch --enable-scenario` again.

This plugin needs the editor's HTTP API mode. **MCP-only startups, including the demo build, are
not supported by this plugin** — see "This plugin vs. an MCP server for UAIP" below.

## Security boundary

- **What runs without asking you first**: each skill pre-approves only the one bundled script it
  calls, plus narrow permissions to read `Saved/UAIP/temp/` and write `Saved/UAIP/Requests/` in
  the current project. Because the script that sends commands is pre-approved, it can send *any*
  UAIP command name without a separate Claude Code prompt for each one. The boundary that actually
  decides what a command may do is the editor's own Capability grants and SafetyPolicy, not
  Claude Code's approval prompts. A command the editor does not allow comes back as
  `CapabilityNotAvailable` or `PolicyViolation`; the skills report this and ask whether you want
  to allow it, rather than changing the editor's configuration themselves.
- **Where credentials go**: before sending its authentication token anywhere, this plugin (and
  the MCP bridge described below, when it is configured with a credential) asks the program on
  the target port to prove it is this project's UAIP editor, using a per-launch secret that only
  the real editor can read. A program that cannot prove that — a different project's editor, an
  unrelated program that happens to use the same port, a port-forwarding relay, or an editor build
  older than 1.2.0 — never receives the token. The affected skill reports this as a connection
  failure with a message telling you what to check: pick another port, start the editor, or
  update it.
- **If your Claude Code settings prompt for approval anyway**: some environments turn off the
  default working-directory read access, or otherwise require every rule to be listed explicitly.
  Add one rule per script a skill calls, plus the two directory rules, for example (replace the
  path with where you extracted this plugin):

  ```
  Bash(python "<extracted-folder>/plugins/uaip/scripts/exec.py":*)
  Read(Saved/UAIP/temp/**)
  Edit(Saved/UAIP/Requests/**)
  ```

## Skills

| Skill | What it does |
|---|---|
| `/uaip:uaip` | Entry point: takes a natural-language request or a command name, finds the matching command, and routes to the skill below that handles it |
| `/uaip:launch` | Starts the editor with the HTTP API enabled, optionally on a specific port, with scenarios enabled, or with the crash/freeze watchdog |
| `/uaip:health` | Quick health check: confirms the editor answers and reports its version and load |
| `/uaip:diag` | Diagnoses an unreachable or crashed editor (reachability, TCP port, crash marker, crash log) without sending any credential |
| `/uaip:exec` | Runs any single UAIP command: looks it up, reads its parameter schema, executes it, and reports the result and artifacts |
| `/uaip:capture` | Screenshots and state dumps (active window, a graph editor tab, an editor tab, the output log, and similar) |
| `/uaip:test` | Runs an Automation Test or Automation Spec and reports Pass / Fail / Error |
| `/uaip:scenario` | Builds and submits an ordered batch of commands as one scenario, and reports every step's result |

## This plugin vs. an MCP server for UAIP

This plugin's skills call the bundled Python scripts directly over HTTP; they do not need any MCP
server configured in Claude Code. Use these skills when you want Claude Code to drive the editor
directly, with each script pre-approved individually.

Separately, UAIP also has a component that exposes the same underlying commands as MCP tools,
for AI clients that talk MCP instead of calling scripts directly. If your session also has an MCP
server configured for UAIP, its tools reach the same editor and can be used instead of these
skills for the same operations — the two are alternatives, not something you need to run
together. See that component's own documentation for how to set it up.

## The other plugin in this marketplace

The `uaip-tools` marketplace also lists `uaip-result-view`, a Mod that draws UAIP MCP tool calls in
the transcript as readable summaries. It ships in its own zip (`UAIP-ResultView-<version>.zip`),
which extracts into the same `UAIPClaudeCodePlugin` folder as this one; its README is under
`plugins/uaip-result-view/`. Without that zip, `uaip-result-view` still appears in the marketplace,
and installing it fails with "Source path does not exist". This plugin does not need it.

## Exit codes

Every skill that runs the command script (directly, or through a sub-skill) reports one of:

| Code | Meaning |
|---|---|
| 0 | Success, and every artifact was saved |
| 1 | The editor reported a failure (`Success: false`, or an error such as `CapabilityNotAvailable`, `PolicyViolation`, `InvalidParams`, `NotFound`, `CommandNotFound`, `TooManyRequests`) |
| 2 | Bad arguments or input (wrong argument combination, not a UE project folder, a request file outside `Saved/UAIP/Requests/`, invalid JSON, a command over 64 KiB or a scenario over 1 MiB). Nothing was sent |
| 3 | The program on the target port could not be reached, verified as this project's UAIP editor, or authenticated with. Nothing was carried out |
| 4 | Timed out. **The result is unknown** — the editor may still be working on it. Do not resend |
| 5 | The command (or every scenario step) succeeded, but one or more artifacts could not be fetched or saved |
| 6 | The response could not be interpreted. **The result is unknown** |

For a scenario submitted with `/uaip:scenario`, the same codes describe the whole submission
(whether every step succeeded, in place of a single command's success), and exit code 4 also
covers the editor stopping a scenario at its 30-minute limit.

## Files this plugin writes under `Saved/UAIP/`

- **`Requests/`** — where a skill writes a parameters or scenario file before handing it to the
  command script. The script deletes a request file once it has read it, unless the skill asked
  it to keep the file.
- **`temp/`** — saved copies of responses and artifacts (images, JSON, logs) that a skill has
  already shown you, kept so you can re-read them afterwards. **Safe to delete at any time** to
  reclaim space; nothing in this plugin depends on its contents surviving.
- **`raw/`** — used only when a text artifact contained an authentication token's value: the
  unmodified original goes here, while the copy under `temp/` has the value masked. **Safe to
  delete at any time**, same as `temp/`; it exists only so a token value does not sit in the copy
  the skills normally show you.
- **`EditorHttpAuthToken.txt`** and the per-port files under `InstanceSecrets/` — the editor's own
  credential and identity-verification files. This plugin does not write these and does not
  delete them; anything that can read them can act as this plugin does, so treat them like any
  other local secret.
- **`ClaudePluginLaunch.json`** — records the port and scenario setting from the last successful
  launch, purely so later commands can reuse them without you naming them again. It is never used
  to decide whether to trust a connection — that is always the per-command verification described
  under "Security boundary" above. Deleting it just resets the next launch to the default port.

## License

MIT — see [`LICENSE`](../../LICENSE).

Copyright (c) 2026 Naotsun.
