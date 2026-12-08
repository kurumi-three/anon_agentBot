# Changelog

All notable changes to PersonAI Assistant will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Agent Runtime & Context Management**:
  - Automatic context compaction checkpoints for desktop conversations while keeping original SQLite history intact (ADR 0027).
  - Request budget observation following context window headroom accounting (ADR 0016).
  - SQLite-backed structured per-turn agent event logs correlated with tool evidence (ADR 0025).
  - `ask_user` interactive questioning tool to clarify requirements mid-turn without mixing with approval prompts (ADR 0023).
  - Workspace slash commands (`/help`, `/status`, and user Markdown templates) in the pet workspace (ADR 0024).
  - Ordered fallback model routing for default chat models on provider failure (ADR 0018).
  - Deferred tool definition loading for low-frequency tools to save context budget (ADR 0015).
- **Security & Capability Boundaries**:
  - Unified system capability interface (`personai/platform_adapter/`) for all tool and plugin system access (ADR 0022).
  - Workspace file `write` / `edit` tools with read-before-edit, unique-match, and atomic replacement guards (ADR 0019).
  - Sandboxed workspace shell execution via Windows AppContainer + Job Object (ADR 0021).
  - `BeforeToolCall` hook for trusted service plugins supporting veto, argument rewriting, and escalated confirmation (ADR 0026).
  - Optional unrestricted `run_shell` tool (off by default, Windows) and owner QQ full-access profile (ADR 0009, 0010, 0012).
- **Plugins & Admin UI**:
  - Extracted QQ and Gal into first-party optional official plugin packages with catalog verification, install/update/uninstall, and upgrade auto-migration (ADR 0013, 0014).
  - Declarative plugin admin pages, status cards, and settings fields rendered by the core Web console (ADR 0017).
  - Upgraded MCP plugin manager: one-click standard `mcpServers` JSON import (`personai/plugins/mcp_import.py` & Admin UI), reusable `keepAlive` stdio session pool (`PersistentMCPSession`), remote Streamable HTTP & Legacy SSE MCP client (`personai/plugins/http_client.py`), MCP 2024-11-05/2025-03-26/2025-06-18 negotiation, and resource/media placeholder result handling.
- **Open-Source Readiness & CI**:
  - Added `LICENSE` (MIT), `CHANGELOG.md`, `SECURITY.md`, GitHub Issue templates, bilingual README (`README.md` / `README_EN.md`), and a Windows portable Release Draft GitHub Actions workflow.
  - Added unified JSON configuration schema versioning & forward-safe migrations (`personai/common/json_schema.py`) to protect newer `schemaVersion` fields from being wiped by older builds.
  - Added tracked, sanitized public unit test suites (`tests/ci/` and `ui/src/**/*.test.ts(x)`) and full-stack GitHub Actions CI (`.github/workflows/ci.yml`: cross-platform Python tests, frontend build & Vitest, Rust workspace tests, VitePress docs build).

### Changed
- Removed 7 redundant feature toggle switches in favor of permission profiles and explicit confirmations (ADR 0020).
- Extracted chat panel voice state machine into Qt-free `personai/desktop/voice_flow.py` and refactored `AgentHost` runtime turn & startup recovery modules.
- Reduced the largest Python import cycle from 79 modules down to 15, enforced by `tools/check.py` and `import-linter`.

### Removed
- Removed legacy `harness-backup/` directory from the repository tree (historical model-layer reference remains preserved in Git commit `fd9a3c7`).
- Removed unused multi-agent host handoff paths (`handoff_agent`, `send_agent`, `share_resource`, `list_active_peers`) while preserving read-only access to historical handoff records.
- Removed the built-in subject/misconception/assessment learning tracker from core (`personai/learning/{store,assessments,assessment_schema,assessment_tools,context,tools,workflow}.py`, `personai/admin/learning*.py`, `ui/src/admin/Learning*.tsx`), keeping shared study indexing/ingestion, growth tracking, and GitHub study utilities intact; moved declarative Knowledge Packs (`packs`) out of Memory into the Plugins/Extensions navigation group.

## [0.3.0] - 2026-10-17

### Added
- **Desktop Pet & Live2D**: PySide6 desktop pet with optional GPU Live2D rendering (adaptive 30/60 FPS, zero-copy FBO readback buffer, lip-sync), tray persistence, rich-text chat bubbles, and auto-sizing chat panel.
- **Pet Workspace & Web Admin Console**: React 18 / TypeScript / Vite frontend (`ui/`) providing the QWebChannel-backed task workspace and local FastAPI + WebSocket Web management console.
- **Voice Input & Output**: Local `sherpa-onnx` Chinese ASR, optional wake-word listening, OpenAI-compatible transcription fallback, Edge TTS, and local GPT-SoVITS inference support.
- **Context Perception & Privacy**: Code file watcher (`watchdog`), optional screen perception (screenshot + vision model / local OCR), fullscreen Do-Not-Disturb, and app exclusion rules.
- **Long-Term Memory & Study Knowledge**: Candidate-confirmed long-term facts, conversation summary & SQLite/FTS5/FAISS recall, optional local embedding service, BM25 study material indexing (`study/`), and declarative domain Packs.
- **Security & Backup**: Windows DPAPI secret storage, prompt-injection isolation (`<untrusted>` blocks & confirmation escalation), backup export/upload preflight with rollback-safe restore on next startup.
- **Windows Portable Packaging**: PyInstaller `onedir` portable bundle script (`tools/build_portable.ps1`) with bundled frontend and pinned embeddable Python runtime support for sandboxed plugins.
- **Independent Rust Experiment (`anon_harness/`)**: Separate Cargo workspace implementing a C ABI native dynamic library plugin host, service/event registries, and a two-pane `ratatui` TUI shell.
