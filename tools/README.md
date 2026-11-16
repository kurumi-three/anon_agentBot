# Tools

These tools are not imported by the application at startup. Run them from the
repository root with the project virtual environment.

## Included tools

- `build_portable.ps1` synchronizes locked build dependencies with uv and builds
  the Windows portable distribution from `packaging/personai.spec`.
- `bundle_runtime.py` is run by `build_portable.ps1` after PyInstaller. It unpacks
  the pinned official Python embeddable archive from `build/vendor/python-runtime/`
  into `dist/PersonAI/runtime/`, checking it against
  `personai/plugins/bundled_runtime.py`. It never downloads the archive.
- `diagnose_wake.py` checks speech wake-up configuration and local assets.
- `probe_game_state.py` inspects state detected by the game automation pipeline.
- `auto_play_galgame.py` runs the opt-in game automation loop.
- `study_ingest.py` converts PDF/Markdown materials into local `study/` notes;
  it shares `personai/learning/study_ingest.py` with drag-and-drop and the import tool.
- `setup_mineru.ps1` installs the optional PDF parser into a separate
  `venv-mineru/` environment. Without it, PDFs fall back to pypdf extraction.
- `check.py` runs the static checks before a commit: ruff defect rules,
  import-linter layer contracts and the largest import cycle ceiling. Each only
  blocks new problems; existing debt is listed in `pyproject.toml` and `check.py`.
  Run it with `uv run --locked --group lint tools/check.py`.
- `model_prices.py` regenerates `personai/metrics/model-prices.json`, the model
  list prices (from models.dev) the usage page starts from offline; `--check`
  validates it and is part of `check.py`.

For example:

```powershell
uv run --locked --extra speech tools/diagnose_wake.py
```

## Local verification scripts

`run_tests.py`, `smoke_*.py`, `benchmark_*.py`, standalone test files and reports
are local-only and ignored by Git. They are not included in a fresh clone.
The commands below require an existing local suite:

```powershell
uv run --locked --extra full tools/run_tests.py
uv run --locked --extra full tools/run_tests.py tests.test_conversation_bridge
```

The runner isolates each backend module in a separate process and temporary
data directory. Local smoke scripts check desktop/WebEngine, memory, backup
and speech behavior; benchmarks measure rendering, retrieval and wake-up
performance. Read each script's dependencies and data handling before running
it. The optional `smoke_decision.py` check can load or download model weights.

Record verification results in the PR and keep scripts and full reports local.
Missing suites must be reported as not run. See the
[development standards](../docs/development-standards.md#6-按影响范围验证).

For live CPU/memory/thread counts and GUI stalls, use the application's
`resource_monitor` and `ui_watchdog` logs.
