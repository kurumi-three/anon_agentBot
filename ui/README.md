# PersonAI Task Canvas

React/TypeScript task canvas for the desktop pet workspace.

PySide loads this UI in `TaskCanvasWindow` through `QWebEngineView`.

Development:

```powershell
cd ui
npm ci
npm run dev
```

Then start PersonAI from the repository root in another terminal:

```powershell
$env:PERSONAI_TASK_CANVAS_URL='http://127.0.0.1:5173'
uv run --locked --extra full main.py
```

Production build:

```powershell
npm run build
```

When `ui/dist/index.html` exists, PySide loads it automatically. Otherwise it falls back to the embedded prototype.

Validation uses `npm run build`, which includes type checking. Standalone
`*.test.ts` and `*.test.tsx` files are local-only and excluded from Git.
Run `npm test` only in a checkout that already has the local suite; a fresh
clone does not include it. Record missing tests as not run, not as passed.

`build` checks both the application and `vite.config.ts`, then lets Vite write
the production files to `dist/`. TypeScript only checks types; it does not emit
duplicate `vite.config.js`, declaration files, or build-info files next to the
source. Keep `dist/` when using the desktop app without a development server.

Old VRM preview checks, concept pages, and their screenshots have been removed.
Use the current development preview to check the workspace. Developers with
the local verification scripts can also run `tools/smoke_task_canvas.py` from
the repository root; that script is not included in a fresh clone.
