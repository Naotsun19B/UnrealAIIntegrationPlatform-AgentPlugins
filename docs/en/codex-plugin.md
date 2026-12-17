**[日本語](../ja/codex-plugin.md)** | [Back to README](../../README.md)

# Codex Plugin

Eight Codex skills (`$uaip:*`) that let Codex drive, observe, and test a UE Editor project through UAIP's HTTP API directly, with no MCP server configured. They are the Codex version of the [Claude Code Plugin](claude-code-plugin.md): both are composed from the same source and run the same Python scripts.

Codex can also reach UAIP through the [MCP Bridge](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/connections.md#mcp-bridge), which also works with the demo build. The two are alternatives; you do not need both.

---

## Requirements

- **Windows (Win64) only.**
- **Codex CLI with plugin support.** Verified with 0.178.0.
- **Python 3.10 or later**, available on `PATH` as `python`. Run `python --version` to confirm it: without a real Python install, `python` can open the Microsoft Store instead.
- **UAIP 1.2.0 or later**, with its HTTP API enabled. The demo build does not have the HTTP API.

---

## Install

```
codex plugin marketplace add Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins
codex plugin add uaip@uaip-tools
```

Then start a new Codex session in your UE project folder (the one that contains the `.uproject` file). The skills are listed as `$uaip:launch`, `$uaip:exec` and so on.

To stay on one version or try the one in development, see [Choosing a version](../../README.md#choosing-a-version).

## Update

```
codex plugin marketplace upgrade uaip-tools
codex plugin add uaip@uaip-tools
```

## Remove

```
codex plugin remove uaip@uaip-tools
codex plugin marketplace remove uaip-tools
```

---

## Skills

Describe what you want, or name a skill, for example `$uaip:launch scenario`.

| Skill | What it does |
|---|---|
| `$uaip:uaip` | Entry point: takes a request or a command name, finds the matching command, and routes to the skill below that handles it |
| `$uaip:launch` | Starts the editor with the HTTP API enabled, optionally on a specific port, with scenarios enabled, or with the crash/freeze watchdog |
| `$uaip:health` | Confirms that the editor answers and reports its version and load |
| `$uaip:diag` | Diagnoses an unreachable or crashed editor without sending any credential |
| `$uaip:exec` | Runs any single UAIP command: looks it up, reads its parameter schema, and executes it |
| `$uaip:capture` | Screenshots and state dumps |
| `$uaip:test` | Runs an Automation Test or Automation Spec and reports Pass / Fail / Error |
| `$uaip:scenario` | Submits an ordered batch of commands as one [scenario](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/scenario.md) |

Exit codes and the files written under `Saved/UAIP/` are the same as for the Claude Code version: see [Exit codes](claude-code-plugin.md#exit-codes).

---

## Approvals and the sandbox

- **Starting the editor needs your approval.** On Windows, Codex's sandbox can run programs as a separate Windows user, and the editor has to run as you. `$uaip:launch` therefore asks to run outside the sandbox. If you decline, or in a session that cannot ask (such as `codex exec`), start the editor yourself.
- **The other skills can run inside the sandbox** in a session that may write to the project folder. They talk to the editor on this PC, write requests to `Saved/UAIP/Requests/`, and save results to `Saved/UAIP/temp/`.
- **What a command may do is decided by the editor**, through its [Capability grants and SafetyPolicy](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/safety.md), not by Codex's sandbox. The editor runs outside the sandbox, so a command it allows can change files that Codex itself cannot.
- **Where credentials go.** Before sending its token, the plugin checks that the program on the port is this project's UAIP editor. See [Security → Instance proof](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-Document/blob/master/docs/en/security.md#instance-proof).

---

## License

[MIT](../../LICENSE).
