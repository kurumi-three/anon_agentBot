# Tools

These scripts are optional developer tools. They are not imported by the
application at startup.

## Runtime diagnostics

- `diagnose_wake.py` checks the speech wake-up configuration and local assets.
- `smoke_mic_levels.py` inspects microphone input levels.
- `smoke_speech_local.py` verifies local speech recognition without starting
  the full application.
- `smoke_voice.py` exercises the configured voice/TTS path.

## Desktop workspace

- `smoke_task_canvas.py` checks the desktop task-canvas bridge.
- `smoke_memory_index.py` checks memory settings, embedding jobs, summary status
  and semantic recall in the real admin window with a local fake model service.
- `benchmark_memory_index.py` measures FAISS/HNSW versus exact retrieval using
  synthetic vectors in a temporary database. Requires requirements-memory.txt.
- `smoke_backup_restore.py` checks real WebEngine ZIP upload, confirmation,
  cancellation and startup restore using disposable data and a local API.

## Reserved local model

- `smoke_decision.py` compares the local model with voice-confirmation rules.

This manual check can load or download model weights. Desktop startup, chat
and Harness tasks do not call the reserved model or request local tool advice.

For live CPU/memory/thread counts and GUI stalls, use the application's
`resource_monitor` and `ui_watchdog` logs. The standalone thread-listing script
was removed because it only inspected its own process, not a running pet.

## Automation

- `probe_game_state.py` inspects the state detected by the game automation
  pipeline.
- `auto_play_galgame.py` runs the opt-in game automation loop.

## Study materials

- `study_ingest.py` converts PDF/Markdown study materials into `study/` notes
  (the desktop pet can also do this via drag-and-drop or the
  `import_study_material` tool; all three share `personai/study_ingest.py`).
- `setup_mineru.ps1` installs MinerU into a separate `venv-mineru/`
  (Python 3.11) so PDFs with formulas are parsed properly. Optional; without it
  PDFs fall back to pypdf text extraction.

## Packaging

- `build_portable.ps1` builds the Windows portable distribution.

Use these scripts from the repository root with the project virtual
environment, for example:

```powershell
.\\venv\\Scripts\\python.exe tools\\diagnose_wake.py
```
