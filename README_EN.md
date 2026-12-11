<div align="center">

# PersonAI Assistant

**A Local-First Desktop AI Assistant & Agent Pet Platform**

Modular Monolith Core · Live2D Desktop Pet & Local Voice · Verifiable Tool Approvals & Sandboxing · Official Plugins & Domain Packs

[简体中文](README.md) | English

[![Version](https://img.shields.io/badge/version-0.3.0-2563eb.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.10--3.14-3776ab.svg)](pyproject.toml)
[![Frontend](https://img.shields.io/badge/UI-PySide6%20%2B%20React%2018-0ea5e9.svg)](ui/package.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20First-0078d4.svg)](#option-1-windows-portable-build-recommended)

[**⬇️ Download Windows Portable**](../../releases/latest) · [Quick Start](#quick-start) · [Key Features](#key-features) · [Architecture](#architecture-overview) · [Documentation](docs/index.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

</div>

<!-- Preview Showcase: drop real screenshots/GIFs into docs/public/ and uncomment below
<p align="center">
  <img src="docs/public/preview-workbench.png" alt="Pet Workspace and Tool Approval Cards" width="88%" />
</p>
<p align="center">
  <img src="docs/public/preview-pet.gif" alt="Live2D Desktop Companion" width="43%" />
  <img src="docs/public/preview-admin.png" alt="Web Admin Console and Provider Presets" width="43%" />
</p>
-->

---

PersonAI Assistant is a **local-first desktop AI assistant** that lives on your desktop as an interactive companion pet, built with **Python + PySide6 + React/TypeScript** (Windows-first, designed for cross-platform portability).

Its guiding philosophy is **"General Core + Controlled Extensions"**: the core focuses exclusively on model routing, context awareness, long-term memory, tool capabilities, and security boundaries. Integrations like QQ messaging and Galgame companionship ship as optional official plugin packages, third-party tools connect over MCP, and domain workflows (e.g., Unity development, writing, study) load as declarative Packs without hardcoding into core.

## Interfaces

| Surface | Stack | Highlights |
| --- | --- | --- |
| **Desktop Pet** | PySide6 + Optional Live2D (GPU) | Always-on-top tray companion, rich-text chat bubbles, lip-sync, local ASR wake word & TTS |
| **Pet Workspace** | `QWebEngineView` + React 18 | Task conversations, collapsible tool timelines, approval cards, artifact inspection & slash commands |
| **Web Admin Console** | In-process FastAPI + WebSocket | Bound to `127.0.0.1` by default for model routing, voice preview, official/MCP plugins, memory & backups |

## Key Features

- **Unified Pet Identity & Voice Interaction**
  - One persistent primary companion defined by layered Markdown persona files (`roles/`: `system / identity / soul / style`). Thinking, executing, awaiting approval, and delivering are task states rather than separate personas.
  - Optional GPU Live2D rendering (adaptive 30/60 FPS, zero-copy FBO readback, lip-sync). The floating pet opens at startup once its model loads. Without a model, you can use the workbench or choose “Open pet” from the tray to show the geometric placeholder.
  - Local voice input via `sherpa-onnx` (optional wake-word listening and auto-send on pause, plus OpenAI-compatible transcription fallback) and voice output via zero-config **Edge TTS** or local **GPT-SoVITS**.
- **Production-Oriented Agent Runtime**
  - **Provider-Agnostic with Ordered Fallback**: Connect any OpenAI-compatible `/v1` endpoint and configure an ordered fallback list for provider outages ([ADR 0018](docs/decisions/0018-model-fallback.md)).
  - **Context & Prompt Cache Efficiency**: Splits stable system instructions from dynamic turn context to maximize provider prefix cache hits ([Usage & Cache](docs/usage-and-cache.md)), paired with automatic context compaction checkpoints ([ADR 0027](docs/decisions/0027-context-compaction.md)), deferred tool definitions ([ADR 0015](docs/decisions/0015-deferred-tool-definitions.md)), and in-session turn resume.
  - **Human-in-the-Loop Execution**: Mid-turn clarifying questions (`ask_user`, [ADR 0023](docs/decisions/0023-ask-user.md)), workspace slash commands (`/help`, `/status`, user Markdown templates), deliverable verification, and SQLite structured turn event logs.
- **Security & Isolation by Default**
  - All tools and plugins access OS resources solely through the unified capability adapter (`personai/platform_adapter/`) under `PolicyEngine` (`ALLOW / ASK / DENY`).
  - Windows **AppContainer + Job Object** sandboxing for workspace shell commands and isolated `python-stdio` MCP plugins ([ADR 0008](docs/decisions/0008-windows-sandboxed-plugin-execution.md), [ADR 0021](docs/decisions/0021-sandboxed-workspace-shell.md)).
  - Built-in prompt-injection defense (`<untrusted>` isolation blocks + confirmation escalation, see [Prompt Injection Defense](docs/prompt-injection-defense.md)) and Windows DPAPI encryption for cloud API keys.
- **Context Awareness, Memory, Skills & Knowledge Boundaries**
  - Project file watching (`watchdog`), opt-in screen perception (periodic screenshots + vision model / local OCR), fullscreen Do-Not-Disturb, and per-app capture exclusion.
  - Long-term memory, reusable skills, reference notes, and optional study textbooks stay strictly separated with zero overlap:

| Layer | Purpose | Storage | Loading & Management |
| --- | --- | --- | --- |
| **Long-Term Memory** | Stable personal preferences, habits & past conversation recall | `.personai/memory/MEMORY.md`, `episodes.db` | Stable prefix injection + FTS5/vector recall; Admin **Long-Term Memory** & `save_memory` / `recall_memory` |
| **Standard Skills (`SKILL.md`)** | **How-to** — reusable workflows, SOPs & procedures (Claude Code / Codex / DSH compatible) | `.personai/skills/<id>/SKILL.md` | Lightweight one-line relevance index (CJK + ASCII) with on-demand `read_file`; unified across Admin **Skills** & `learn_skill` |
| **Local Knowledge** | **What** — user project notes, background conventions & daily GitHub repo study notes | `knowledge/**/*.md` (incl. `knowledge/learned/`) | Keyword-scored background excerpts (`knowledge_loader` / `search_knowledge`), reference-only |
| **Study Library (Optional Plugin)** | Structured textbooks, PDF ingestion & study progress | `study/<collection>/<subject>/` | Opt-in via official `study` plugin (BM25 search & PDF import) |

- **Layered Extension Model**
  - **Official Plugin Packages** (`plugins/qq/`, `plugins/gal/`, `plugins/bilibili/`, `plugins/study/`): Catalog-verified installable packages ([ADR 0014](docs/decisions/0014-official-plugin-packages.md)) with declarative Web admin pages ([ADR 0017](docs/decisions/0017-plugin-admin-pages.md)).
  - **Third-Party MCP Tool Plugins**: Supports `mcpServers` JSON, local folder/ZIP installation for trusted `python-stdio`, `command-stdio`, or remote HTTP/SSE MCP servers with host-managed trust policies ([Plugins Guide](docs/plugins.md)).
  - **Standard Skills (`SKILL.md`)**: Stored under `.personai/skills/`; importable via ZIP/folder, editable in Admin, or learned in-chat via `learn_skill` after fail-closed safety review and user confirmation.

---

## Quick Start

### Option 1: Windows Portable Build (Recommended)

Download the latest `PersonAI-*-windows-portable.zip` from [GitHub Releases](../../releases/latest) (or build it locally via [Windows Portable Build](#windows-portable-build)):

1. Extract to any writable folder (the bundled `portable.flag` keeps all runtime data in a sibling `.personai/` folder—uninstalling is as simple as deleting the folder).
2. Run `PersonAI.exe`. On first launch, the local Web admin console opens with **1-click presets for DeepSeek, SiliconFlow, Kimi, Qwen (DashScope), Zhipu GLM, OpenRouter, OpenAI, Anthropic, and local Ollama**—paste your API key (or pick Ollama), test connectivity, and start chatting.
3. In the Pet Workspace, drag & drop images/files directly into the composer, type `@` to reference workspace files, and monitor live context window usage with 1-click `/compact`.

> **Windows SmartScreen & Checksum Verification**:
> - Releases are currently unsigned open-source builds. Before bypassing Windows SmartScreen (**More info → Run anyway**), verify the ZIP against the release's `SHA256SUMS.txt` (`Get-FileHash PersonAI-*-windows-portable.zip -Algorithm SHA256`).

### Option 2: Headless Server Deployment (Docker Compose)

Run the Web workbench, admin console, and QQ plugin 24/7 on a 2 vCPU / 2 GB Linux VPS (~100–160 MB typical idle RAM):

```bash
git clone https://github.com/kurumi-three/anon_agentBot.git && cd anon_agentBot
docker compose up -d --build
# Binds to 127.0.0.1:8765 by default; access safely via SSH tunnel:
# ssh -L 8765:127.0.0.1:8765 <user>@<server-ip>
```

The access token is auto-generated at `./data/.personai/agent-api-token`. See [`docker-compose.yml`](docker-compose.yml) for mirror build args and optional env vars.

### Option 3: Run from Source (Developers)

Python dependencies are managed with [uv](https://docs.astral.sh/uv/getting-started/installation/) (`.python-version` pins Python 3.13; `uv.lock` locks all packages), and the frontend uses Node.js 22+:

```powershell
# 1. Sync Python dependencies (drop `--extra full` for core desktop + admin only)
uv sync --locked --extra full

# 2. Build the React pet workspace & admin console (outputs ui/dist)
npm --prefix ui ci
npm --prefix ui run build

# 3. Package official plugins (QQ / Gal) into build/official-plugins/
uv run --locked python tools/official_plugins.py --package build/official-plugins

# 4. Launch PersonAI (or run `uv run --locked personai`)
uv run --locked --extra full main.py
```

> **Notes**:
> - Official plugins (`qq`, `gal`) are never loaded directly from `plugins/` source at runtime. After packaging, install them from **Admin → Plugins → Official Plugins** and restart.
> - Frontend HMR: run `npm --prefix ui run dev` and set `PERSONAI_TASK_CANVAS_URL=http://127.0.0.1:5173`.
> - The Pet Workspace requires `PySide6.QtWebEngineWidgets` (included in standard `PySide6` wheels; install matching `PySide6-Addons` if missing).

#### Optional Extras

Combine extras via `uv sync --locked --extra <name>`. `full` bundles all standard desktop extras except `decision`:

| Extra | Capability |
| --- | --- |
| `qq` | OneBot v11 (NapCat / LLOneBot) QQ direct & group chat |
| `web` | Web search and article content extraction |
| `live2d` | GPU Live2D rendering (OpenGL + `live2d-py`) |
| `memory` | FAISS vector acceleration (plus `local-memory` for CPU embeddings) |
| `speech` | Local `sherpa-onnx` ASR and Edge TTS |
| `vision` | Screen capture and visual context awareness |
| `automation` | Desktop UI automation and local RapidOCR |
| `study` | PDF document ingestion via `pypdf` |
| `security` | OS keyring integration |
| `decision` | Optional Laya local model interface (CPU PyTorch, off by default) |

---

## Windows Portable Build

Portable builds use PyInstaller `onedir` mode (keeping QWebEngine resources intact under `_internal/`):

```powershell
uv sync --locked --group build

# Core portable build
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1

# Portable build with selected desktop features
powershell -ExecutionPolicy Bypass -File tools\build_portable.ps1 `
  -Features live2d,speech,vision,qq,web,memory
```

Available `-Features`: `api`, `qq`, `web`, `live2d`, `speech`, `vision`, `automation`, `memory`. Output is written to `dist/PersonAI/` and archived under `release/PersonAI-0.3.0-windows-portable.zip`.

GitHub Actions workflow [`.github/workflows/release.yml`](.github/workflows/release.yml) automates frontend compilation, pinned embeddable Python runtime verification (`personai/plugins/bundled_runtime.py`), portable packaging, SHA-256 checksums, and Draft Release creation on `v*` tags or manual dispatch.

---

## Architecture Overview

```text
Desktop Pet / Voice (desktop/) ─┐
Pet Workspace (QWebChannel) ────┼─→ channels/ (ConversationBridge / RouteManager)
QQ Plugin / Agent HTTP API ─────┘           │
                                            ▼
                             agent/ (HarnessRuntime → AgentHost → ChatApiRuntime)
                               ├── providers/         Protocol adapters & ordered model fallback
                               ├── prompts/           Stable system prefix + dynamic trailing context
                               ├── tools/ + security/ + platform_adapter/  Capabilities, approvals & sandbox
                               ├── memory/ + learning/ Long-term facts, FTS5/FAISS recall & BM25 study
                               └── metrics/           Token usage, cost & prompt cache metrics

Background Services (services/) → perception/ (code watcher, screen vision, OCR, privacy DND)
```

### Repository Layout

```text
main.py                  Application entry point
personai/                Core Python modular monolith (layer contracts enforced by import-linter)
  app.py / config.py     Composition root, lifecycle shutdown & path resolution
  agent/                 Session store, compaction, execution, approvals, evidence & evaluation
  channels/              Conversation bridge, route policies & transport adapters
  providers/             Model protocols, HTTP transport, fallback routing & local inference
  speech/                ASR, wake word, TTS engines & playback state machine
  perception/            Code watcher, screen perception, foreground window & OCR
  prompts/               Companion identity, persona/knowledge loaders & prompt protocols
  tools/ + security/ + platform_adapter/  Capability boundaries, policy engine & AppContainer sandbox
  plugins/               In-process service host, official plugin verifier, MCP & Pack loaders
  memory/ + learning/    Long-term memory, recall, embeddings, study ingest & growth records
  workspace/ + metrics/  Projects, tasks, desk notes, scheduler & usage analytics
  desktop/ + admin/      Qt desktop pet, Live2D, WebChannel & Web admin API/window
  services/ + backups/ + common/  Managed services, rollback-safe backup/restore & shared infra
ui/                      React 18 + TypeScript + Vite frontend (Pet Workspace & Admin Console)
plugins/                 Official plugin sources (`qq/`, `gal/`), loaded as `personai_official.*`
roles/                   Layered companion persona templates
packaging/               Windows PyInstaller spec
tools/                   Build, static gate (`check.py`), plugin packaging & diagnostic scripts
examples/                Third-party MCP plugin examples
docs/                    VitePress documentation site & 27 Architecture Decision Records (ADRs)
anon_harness/            [Standalone Experiment] Rust native C ABI dynamic plugin host & ratatui TUI
```

> **About `anon_harness/`**: This repository also hosts an independent Rust Cargo workspace (`anon_harness/`) exploring a C ABI dynamic-library plugin host and two-pane `ratatui` TUI. It does **not** share source code with `personai/` and does not affect the Python desktop assistant. Historical model-layer prototypes for the Rust experiment remain preserved in Git commit `fd9a3c7`. See [docs/harness.md](docs/harness.md).

---

## Static Checks, Docs & Contributing

- **Python Static Gate** (Ruff defect rules, `import-linter` architectural boundaries, import cycle ceiling, official catalog & capability access check):
  ```powershell
  uv run --locked --only-group lint tools/check.py
  ```
- **Public Python Core Unit Tests** (cross-platform, Qt-free, offline; run in `.github/workflows/ci.yml`):
  ```powershell
  uv run --locked python -m unittest discover -s tests/ci -v
  ```
- **Frontend Build & Vitest**: `npm --prefix ui run build && npm --prefix ui test`
- **Documentation Site (VitePress)**: `npm --prefix docs ci && npm --prefix docs run dev`
- **Rust Experiment Tests**: `cargo test --manifest-path anon_harness/Cargo.toml --workspace --locked`

> Note: Extended local Python regression suites (`tests/test_*.py`, `tools/run_tests.py`) remain local via `.gitignore`, while sanitized core tests under `tests/ci/` and all `ui/src/**/*.test.ts(x)` Vitest suites are tracked in Git and executed in CI. When reporting bugs, use **Admin → Advanced & System → Service Status → Export Redacted Diagnostics Bundle** to generate a secret-free ZIP (API keys, tokens, chat history, and memory DBs are automatically excluded/redacted). See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md) for details.

---

## License, Compliance & Acknowledgements

This project's source code is licensed under the [MIT License](LICENSE).

When redistributing binary packages that bundle third-party dependencies, please review and comply with upstream licenses:
- **PySide6** is dual-licensed under LGPLv3 / Qt Commercial; the optional speech dependency **edge-tts** is licensed under LGPLv3.
- **Live2D Cubism SDK / Models** are governed by Live2D Inc. terms and individual model authors' licenses. No proprietary third-party Live2D models are distributed in this repository.
- **Bundled Companion Placeholders** use [Kenney Shape Characters](personai/assets/companions/KENNEY_SHAPE_CHARACTERS_LICENSE.txt) (CC0 1.0).
- **External Channel Adapters**: Optional plugins (such as the OneBot v11 QQ adapter and Bilibili tools) are opt-in and ship no third-party client reverse-engineering or injection binaries. Use them strictly for personal, compliant workflows within each platform's terms of service.
- **Acknowledgements**: Built-in color theme preset palettes were inspired by [KroMiose/nekro-agent](https://github.com/KroMiose/nekro-agent).
