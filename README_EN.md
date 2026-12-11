<div align="center">

# PersonAI Assistant

**A Local-First Desktop AI Assistant & Agent Pet Platform**

Modular Monolith Core · Live2D Desktop Pet & Local Voice · Verifiable Tool Approvals & Sandboxing · Official Plugins, MCP & Standard Skills

[简体中文](README.md) | English

[![Version](https://img.shields.io/badge/version-0.3.0-2563eb.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.10--3.14-3776ab.svg)](pyproject.toml)
[![Frontend](https://img.shields.io/badge/UI-React%2018%20%C2%B7%20PySide6%20%2F%20Electron-0ea5e9.svg)](ui/package.json)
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
  <img src="docs/public/preview-admin.png" alt="Full-Window Settings and Plugin Cards" width="43%" />
</p>
-->

---

PersonAI Assistant is a **local-first desktop AI assistant** that lives on your desktop as an interactive companion pet. Built on a **Python modular-monolith backend + multi-entry React 18 / TypeScript frontend**, it supports both the **native PySide6 desktop app**, an **Electron thin shell (WebGL Live2D)**, and **headless Linux Docker deployment** (Windows-first, portable across platforms).

Its guiding philosophy is **"General Core + Controlled Extensions"**: the core focuses exclusively on model routing, context awareness, long-term memory, tool capabilities, and security boundaries. Integrations like QQ messaging, Galgame companionship, Bilibili interaction, and the study textbook library ship as opt-in official plugin packages; third-party tools connect over MCP; reusable workflows load as standard `SKILL.md` skills without hardcoding into core.

## Interfaces

| Surface | Stack | Highlights |
| --- | --- | --- |
| **Desktop Pet** | PySide6 (OpenGL Live2D) / Electron Thin Shell (same-origin WebGL `/pet/`) | Always-on-top transparency, pixel-accurate click-through & multi-DPI position/scale memory, Galgame nameplate quick-chat dock, global gaze / physics tilt / petting & drag-drop files, compact single-open right-click popover, local ASR wake word & lip-sync |
| **Pet Workspace** | Flat solid React 18 workbench (`/app/`) | Left nav (`Workbench / Companion Life / Automations / All History`) + space-grouped session tree, 48px breadcrumb topbar, centered chat stage, unified composer dock (inline model switcher, circular context ring, `@file` picker & `/compact`), review cards & collapsible tool timelines |
| **Full-Window Settings & Plugin Hub** | In-app full-window view + standalone Web console (`/admin/`) | Opens edge-to-edge (`← Back to Workbench`) without covering chat, bound to `127.0.0.1` by default; in-place expandable `PluginCard` config (folded long hints, sticky bottom Save bar, floating Saved toast & header Uninstall) plus `Plugin Config / Plugin List` views |

## Key Features

- **Unified Pet Identity, Rich Interactions & Local Voice**
  - One persistent primary companion defined by layered Markdown persona files (`roles/`: `system / identity / soul / style`). Thinking, executing, awaiting approval, and delivering are task states rather than separate personas.
  - **Dual Desktop Hosts for Live2D**: Supports both PySide6 OpenGL Live2D and the [Electron thin shell](desktop-electron/README.md) rendering same-origin WebGL `/pet/` directly from the model library (zero-stall offscreen alpha-mask hit testing without `mousemove` GPU readback, plus persistent position & scale across mixed 100%/150% DPI monitors).
  - **Thoughtful Companion Details**: Double-click half/full-body framing, global gaze tracking, physics tilt, petting & long-press pinch interactions, drag-and-drop files onto the pet, adaptive bubble fade, fullscreen Do-Not-Disturb, and single-open accordion right-click cards.
  - **Local Voice Loop**: Local `sherpa-onnx` ASR (optional wake-word listening and auto-send on pause, plus OpenAI-compatible transcription fallback) paired with zero-config **Edge TTS** or local **GPT-SoVITS**, with live audio amplitude driving mouth lip-sync.
- **Production-Oriented Agent Runtime**
  - **Provider-Agnostic with Ordered Fallback & Review Delegation**: Connect any OpenAI-compatible `/v1` endpoint with an ordered fallback list for outages ([ADR 0018](docs/decisions/0018-model-fallback.md)) and read-only subagent review routing (`review_model`).
  - **Context & Prompt Cache Efficiency**: Splits stable system instructions from dynamic turn context to maximize provider prefix cache hits ([Usage & Cache](docs/usage-and-cache.md)), paired with automatic context compaction checkpoints ([ADR 0027](docs/decisions/0027-context-compaction.md)), tool context budgeting & deferred tool definitions ([ADR 0015](docs/decisions/0015-deferred-tool-definitions.md), [ADR 0028](docs/decisions/0028-tool-context-budget.md)), and in-session turn resume.
  - **Human-in-the-Loop & Automations**: Mid-turn clarifying questions (`ask_user`, [ADR 0023](docs/decisions/0023-ask-user.md)), structured review cards, workspace slash commands (`/help`, `/status`, `/compact`, user Markdown templates), scheduled automations, companion life reflections, and SQLite structured turn event logs.
- **Security & Isolation by Default**
  - All tools and plugins access OS resources solely through the unified capability adapter (`personai/platform_adapter/`) under `PolicyEngine` (`ALLOW / ASK / DENY`).
  - Windows **AppContainer + Job Object** sandboxing for workspace shell commands and isolated `python-stdio` MCP plugins ([ADR 0008](docs/decisions/0008-windows-sandboxed-plugin-execution.md), [ADR 0021](docs/decisions/0021-sandboxed-workspace-shell.md)); POSIX process-group isolation and `tini` signal handling in containers.
  - Built-in prompt-injection defense (`<untrusted>` isolation blocks + confirmation escalation, see [Prompt Injection Defense](docs/prompt-injection-defense.md)) and Windows DPAPI encryption for cloud API keys.
- **Context Awareness, Memory, Skills & Knowledge Boundaries**
  - Project file watching (`watchdog`), opt-in screen perception (periodic screenshots + vision model / local OCR), fullscreen Do-Not-Disturb, and per-app capture exclusion.
  - Long-term memory, reusable skills, reference notes, and optional study textbooks stay strictly separated with zero overlap:

| Layer | Purpose | Storage | Loading & Management |
| --- | --- | --- | --- |
| **Long-Term Memory** | Stable personal preferences, habits & past conversation recall | `.personai/memory/MEMORY.md`, `episodes.db` | Stable prefix injection + FTS5/vector recall; Settings **Long-Term Memory** & `save_memory` / `recall_memory` |
| **Standard Skills (`SKILL.md`)** | **How-to** — reusable workflows, SOPs & procedures (Claude Code / Codex / DSH compatible) | `.personai/skills/<id>/SKILL.md` | Lightweight one-line relevance index (CJK + ASCII) with on-demand `read_file`; unified across Settings **Skills** & `learn_skill` |
| **Local Knowledge** | **What** — user project notes, background conventions & daily GitHub repo study notes | `knowledge/**/*.md` (incl. `knowledge/learned/`) | Keyword-scored background excerpts (`knowledge_loader` / `search_knowledge`), reference-only |
| **Study Library (Optional Plugin)** | Structured textbooks, PDF ingestion & study progress | `study/<collection>/<subject>/` | Opt-in via official `study` plugin (BM25 search & PDF import) |

- **Layered Extension Model**
  - **Official Plugin Packages** (`plugins/qq/`, `plugins/gal/`, `plugins/bilibili/`, `plugins/study/`): Catalog-verified installable packages ([ADR 0014](docs/decisions/0014-official-plugin-packages.md)) with declarative admin pages and inline card panels ([ADR 0017](docs/decisions/0017-plugin-admin-pages.md)).
  - **Third-Party MCP Tool Plugins**: Supports `mcpServers` JSON, local folder/ZIP installation for trusted `python-stdio`, `command-stdio`, or remote HTTP/SSE MCP servers with host-managed trust policies ([Plugins Guide](docs/plugins.md)).
  - **Standard Skills (`SKILL.md`)**: Stored under `.personai/skills/`; importable via ZIP/folder, editable in Settings, or learned in-chat via `learn_skill` after fail-closed safety review and user confirmation.

---

## Quick Start

### Option 1: Windows Portable Build (Recommended)

Download the latest `PersonAI-*-windows-portable.zip` from [GitHub Releases](../../releases/latest) (or build it locally via [Windows Portable Build](#windows-portable-build)):

1. Extract to any writable folder (the bundled `portable.flag` keeps all runtime data in a sibling `.personai/` folder—uninstalling is as simple as deleting the folder).
2. Run `PersonAI.exe`. On first launch, Settings guides you through **1-click presets for DeepSeek, SiliconFlow, Kimi, Qwen (DashScope), Zhipu GLM, OpenRouter, OpenAI, Anthropic, and local Ollama**—paste your API key (or pick Ollama), test connectivity, and start chatting.
3. In the Pet Workspace, drag & drop images/files directly into the composer, type `@` to reference workspace files, monitor live context window usage via the circular ring with 1-click `/compact`, and check for new GitHub Releases optionally from Settings.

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

### Option 3: Run from Source (PySide6 Desktop / Headless Web)

Python dependencies are managed with [uv](https://docs.astral.sh/uv/getting-started/installation/) (`.python-version` pins Python 3.13; `uv.lock` locks all packages), and the frontend uses Node.js 22+:

```powershell
# 1. Sync Python dependencies (drop `--extra full` for core desktop + admin only)
uv sync --locked --extra full

# 2. Build the multi-entry React frontend (outputs ui/dist: /app/, /admin/, /pet/)
npm --prefix ui ci
npm --prefix ui run build

# 3. Package all official plugins (qq / gal / bilibili / study) into build/official-plugins/
uv run --locked python tools/official_plugins.py --package build/official-plugins

# 4. Launch PySide6 desktop app (or run headless: `uv run --locked main.py web`)
uv run --locked --extra full main.py
```

> **Notes**:
> - Official plugins (`qq`, `gal`, `bilibili`, `study`) are verified against the catalog ([ADR 0014](docs/decisions/0014-official-plugin-packages.md)) and never loaded directly from `plugins/` source. After packaging, install them from **Settings → Plugins** and restart.
> - Frontend HMR: run `npm --prefix ui run dev` and set `PERSONAI_TASK_CANVAS_URL=http://127.0.0.1:5173`.
> - The PySide6 Pet Workspace requires `PySide6.QtWebEngineWidgets` (included in standard `PySide6` wheels; install matching `PySide6-Addons` if missing).

### Option 4: Electron Thin Shell (WebGL Live2D Desktop Pet)

For smooth WebGL Live2D rendering with pixel-level desktop click-through, launch the lightweight `desktop-electron/` shell (manages the headless `main.py web` backend and reuses `ui/dist` directly; see [desktop-electron/README.md](desktop-electron/README.md)):

```powershell
# 1. Fetch offline Live2D Cubism Core into build/vendor/ (kept out of Git)
uv run --locked python tools/fetch_live2d_cubism_core.py

# 2. Build multi-entry React frontend (/app/, /admin/, /pet/)
npm --prefix ui run build

# 3. Install and launch the Electron shell
npm --prefix desktop-electron install
npm --prefix desktop-electron start
```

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

GitHub Actions workflow [`.github/workflows/release.yml`](.github/workflows/release.yml) automates frontend compilation, pinned embeddable Python runtime verification (`personai/plugins/bundled_runtime.py`), portable packaging, headless server tarball generation, SHA-256 checksums, and Draft Release creation on `v*` tags or manual dispatch.

---

## Architecture Overview

```text
PySide6 Pet / Voice (desktop/) ─────────┐
Electron Shell (/app/ /admin/ /pet/) ───┼─→ channels/ (ConversationBridge / RouteManager)
QQ Plugin / Headless Web / Agent API ───┘              │
                                                       ▼
                                     agent/ (HarnessRuntime → AgentHost → ChatApiRuntime)
                                       ├── providers/         Protocol adapters, fallback & review model
                                       ├── prompts/           Stable system prefix + dynamic trailing context
                                       ├── tools/ + security/ + platform_adapter/  Capabilities, approvals & sandbox
                                       ├── memory/ + learning/ Long-term facts, FTS5/FAISS recall & BM25 study
                                       └── metrics/           Token usage, cost & prompt cache metrics

Background Services (services/) → perception/ (code watcher, screen vision, OCR, privacy DND)
```

### Repository Layout

```text
main.py                  Application entry point (desktop and `main.py web` headless mode)
personai/                Core Python modular monolith (layer contracts + import cycle ceiling ≤ 9)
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
  workspace/ + metrics/  Projects, tasks, automations, companion life & usage analytics
  desktop/ + admin/      Qt desktop pet, Live2D, WebChannel & Web admin API
  services/ + backups/ + common/  Managed services, rollback-safe backup/restore & shared infra
ui/                      React 18 + TypeScript + Vite multi-entry UI (/app/, /admin/, /pet/)
desktop-electron/        Lightweight Electron desktop shell (manages `main.py web` + WebGL Live2D pet)
plugins/                 Official plugin sources (`qq/`, `gal/`, `bilibili/`, `study/`), loaded as `personai_official.*`
roles/                   Layered companion persona templates
packaging/               Windows PyInstaller spec
tools/                   Build, static gate (`check.py`), plugin packaging & diagnostic scripts
examples/                Third-party MCP plugin examples
docs/                    VitePress documentation site & 31 Architecture Decision Records (ADRs 0001–0031)
anon_harness/            [Standalone Experiment] Rust native C ABI dynamic plugin host & ratatui TUI
```

> **About `anon_harness/`**: This repository also hosts an independent Rust Cargo workspace (`anon_harness/`) exploring a C ABI dynamic-library plugin host and two-pane `ratatui` TUI. It does **not** share source code with `personai/` and does not affect the Python desktop assistant. Historical model-layer prototypes for the Rust experiment remain preserved in Git commit `fd9a3c7`. See [docs/harness.md](docs/harness.md).

---

## Static Checks, Docs & Contributing

- **Python Static Gate** (Ruff defect rules, `import-linter` architectural boundaries, import cycle ceiling ≤ 9 per [ADR 0031](docs/decisions/0031-import-cycle-batch-three.md), official catalog & capability access check):
  ```powershell
  uv run --locked --only-group lint tools/check.py
  ```
- **Public Python Core Unit Tests** (cross-platform, Qt-free, offline; run in `.github/workflows/ci.yml`):
  ```powershell
  uv run --locked python -m unittest discover -s tests/ci -v
  ```
- **Frontend Build & Vitest**: `npm --prefix ui run build && npm --prefix ui test`
- **Electron Thin Shell Tests**: `npm --prefix desktop-electron test`
- **Documentation Site (VitePress)**: `npm --prefix docs ci && npm --prefix docs run dev`
- **Rust Experiment Tests**: `cargo test --manifest-path anon_harness/Cargo.toml --workspace --locked`

> Note: Extended local Python regression suites (`tests/test_*.py`, `tools/run_tests.py`) remain local via `.gitignore`, while sanitized core tests under `tests/ci/` and all `ui/src/**/*.test.ts(x)` Vitest suites are tracked in Git and executed in CI. When reporting bugs, use **Settings → Advanced & System → Service Status → Export Redacted Diagnostics Bundle** to generate a secret-free ZIP (API keys, tokens, chat history, and memory DBs are automatically excluded/redacted). See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md) for details.

---

## License, Compliance & Acknowledgements

This project's source code is licensed under the [MIT License](LICENSE).

When redistributing binary packages that bundle third-party dependencies, please review and comply with upstream licenses:
- **PySide6** is dual-licensed under LGPLv3 / Qt Commercial; **Electron** is MIT-licensed; the optional speech dependency **edge-tts** is licensed under LGPLv3.
- **Live2D Cubism SDK / Models** are governed by Live2D Inc. terms and individual model authors' licenses. No proprietary third-party Live2D models are distributed in this repository.
- **Bundled Companion Placeholders** use [Kenney Shape Characters](personai/assets/companions/KENNEY_SHAPE_CHARACTERS_LICENSE.txt) (CC0 1.0).
- **External Channel Adapters**: Optional plugins (such as the OneBot v11 QQ adapter and Bilibili tools) are opt-in and ship no third-party client reverse-engineering or injection binaries. Use them strictly for personal, compliant workflows within each platform's terms of service.
- **Acknowledgements**: Built-in color theme preset palettes were inspired by [KroMiose/nekro-agent](https://github.com/KroMiose/nekro-agent).
