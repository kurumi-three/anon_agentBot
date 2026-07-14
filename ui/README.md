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
