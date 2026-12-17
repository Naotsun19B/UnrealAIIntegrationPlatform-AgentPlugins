# UAIP plugin for Codex

Eight Codex skills (`$uaip:*`) that let Codex drive, observe, and test a UE Editor project directly
through the **Unreal AI Integration Platform (UAIP)** HTTP API. They are built from the same source
as the Claude Code plugin and run the same bundled Python scripts.

Requirements, installation, updates, and the security boundary are documented in the
[Codex Plugin guide](https://github.com/Naotsun19B/UnrealAIIntegrationPlatform-AgentPlugins/blob/main/docs/en/codex-plugin.md).

| Skill | What it does |
|---|---|
| `$uaip:uaip` | Entry point: finds the command for a request and routes to the skill that handles it |
| `$uaip:launch` | Starts the editor with the HTTP API enabled |
| `$uaip:health` | Confirms that the editor answers |
| `$uaip:diag` | Diagnoses an unreachable or crashed editor |
| `$uaip:exec` | Runs any single UAIP command |
| `$uaip:capture` | Takes screenshots and state dumps |
| `$uaip:test` | Runs an Automation Test or Automation Spec |
| `$uaip:scenario` | Submits several commands as one scenario |

## License

MIT. Copyright (c) 2026 Naotsun.
