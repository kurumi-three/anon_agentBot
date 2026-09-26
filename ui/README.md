# PersonAI Task Canvas

React/TypeScript task canvas for the desktop pet workspace.

PySide loads this UI in `TaskCanvasWindow` through `QWebEngineView`.

Development:

```powershell
cd E:\personAi_Assistant_py\ui
npm install
npm run dev
```

Then start PersonAI with:

```powershell
$env:PERSONAI_TASK_CANVAS_URL='http://127.0.0.1:5173'
E:\personAi_Assistant_py\venv\Scripts\python.exe main.py
```

Production build:

```powershell
npm run build
```

When `ui/dist/index.html` exists, PySide loads it automatically. Otherwise it falls back to the embedded prototype.

Validation:

```powershell
npm run typecheck
npm test
```

`build` checks both the application and `vite.config.ts`, then lets Vite write
the production files to `dist/`. TypeScript only checks types; it does not emit
duplicate `vite.config.js`, declaration files, or build-info files next to the
source. Keep `dist/` when using the desktop app without a development server.

Old VRM preview checks, concept pages, and their screenshots have been removed.
Use the current development preview or `tools/smoke_task_canvas.py` from the
repository root to check the workspace.
