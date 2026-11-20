# Security Policy

## Security Model & Scope

PersonAI Assistant is a **local-first desktop AI agent** that can read files, execute tools, capture screen context (opt-in), and bridge messaging channels. Security boundaries are an explicit part of the architecture:

- **Credential Storage**: Cloud provider API keys are stored encrypted via Windows DPAPI (`provider-secrets.json`), never in plain text inside `model-providers.json`.
- **Local API & Web Console**: Bound to `127.0.0.1` by default, authenticated via a high-entropy Bearer token (and single-use 30s WebSocket tickets), with no permissive CORS middleware.
  - **Important**: Enabling `agentApi.allowLan = true` is a development switch for trusted LANs only. TLS/HTTPS/WSS and device pairing are not implemented yet — **do not expose the Agent API port to public Wi-Fi, the internet, or untrusted networks**.
- **Tool Permissions & Prompt Injection Defense**:
  - All tools declare capabilities and pass through the unified capability adapter (`personai/platform_adapter/`) and `PolicyEngine` (`ALLOW / ASK / DENY`).
  - Untrusted tool output is wrapped in `<untrusted>` isolation blocks; detected injection attempts escalate sensitive operations to explicit user confirmation.
  - Windows `AppContainer` + Job Object sandboxing is available for workspace shell commands and `sandboxed` python-stdio MCP plugins.
- **Third-Party Plugins**:
  - Official plugins (`plugins/qq`, `plugins/gal`) are verified against the shipped catalog digest before loading.
  - Third-party MCP plugins (`python-stdio` / `command-stdio`) are **not trusted by default** and require explicit user trust and per-call host confirmation. `command-stdio` plugins (such as `npx`) run outside the Python sandbox and may access the network.

## Supported Versions

Security fixes are applied to the latest development branch (`main`) and the most recent `0.3.x` release line.

| Version | Supported |
| --- | --- |
| `main` / `0.3.x` | Yes |
| `< 0.3.0` | No |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

1. Use GitHub's **Private Vulnerability Reporting** (Security Advisories) in this repository if enabled, or contact the repository maintainers directly.
2. Include as much of the following as possible:
   - Affected component (e.g., `personai/tools/`, `personai/agent/api.py`, `personai/security/`, `plugins/qq/`, `anon_harness/`).
   - Steps to reproduce or a minimal proof of concept.
   - Expected security boundary vs. actual behavior, and potential impact.
   - Please redact any personal API keys, local paths, or `.personai/` user data before sharing logs.

We aim to acknowledge reports within **5 business days** and coordinate a fix and disclosure timeline with the reporter.
