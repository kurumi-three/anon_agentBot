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

## Automation

- `probe_game_state.py` inspects the state detected by the game automation
  pipeline.
- `auto_play_galgame.py` runs the opt-in game automation loop.

## Packaging

- `build_portable.ps1` builds the Windows portable distribution.

Use these scripts from the repository root with the project virtual
environment, for example:

```powershell
.\\venv\\Scripts\\python.exe tools\\diagnose_wake.py
```
