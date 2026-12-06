"""Serve the built Web Workbench (`/app/`) and Admin (`/admin/`) entries."""
from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from personai.config import get_app_root

_HEADERS = {
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}

# Only the desktop workspace (a local file page) can embed `/admin/embed`.
_EMBED_HEADERS = {**_HEADERS, 'Content-Security-Policy':
    _HEADERS['Content-Security-Policy'].replace("frame-ancestors 'none'", 'frame-ancestors file:')}

# Only the same-origin browser workbench (`/app/`) can embed `/admin/web-embed`.
_WEB_EMBED_HEADERS = {**_HEADERS, 'Content-Security-Policy':
    _HEADERS['Content-Security-Policy'].replace("frame-ancestors 'none'", "frame-ancestors 'self'")}

# Unified Web Workbench (`/app/`): allows WebSocket event stream, pasted/history data URLs,
# same-origin embedded settings dialog, and sandboxed inline HTML widgets (`srcDoc`).
_APP_HEADERS = {
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https: http:; "
        "connect-src 'self' ws: wss:; "
        "frame-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "form-action 'self'"
    ),
}


def register_admin_static(app, *, ui_dir=None):
    root = Path(ui_dir) if ui_dir is not None else get_app_root() / 'ui' / 'dist'

    @app.get('/', include_in_schema=False)
    def redirect_root():
        target = '/app/' if (root / 'index.html').is_file() else '/admin/'
        return RedirectResponse(target)

    @app.get('/app', include_in_schema=False)
    def redirect_app():
        return RedirectResponse('/app/')

    @app.get('/admin', include_in_schema=False)
    def redirect_admin():
        return RedirectResponse('/admin/')

    def serve_entry(filename: str, title: str, headers: dict[str, str]):
        no_cache_headers = {**headers, 'Cache-Control': 'no-cache'}
        entry = root / filename
        if not entry.is_file():
            return HTMLResponse(f'<h1>{title}尚未构建</h1><p>请在 ui 目录执行 npm run build，然后刷新。</p>',
                                status_code=503, headers=no_cache_headers)
        return FileResponse(entry, headers=no_cache_headers)

    @app.get('/app/', include_in_schema=False)
    def workbench_page():
        return serve_entry('index.html', '工作台前端', _APP_HEADERS)

    @app.get('/admin/', include_in_schema=False)
    def admin_page():
        return serve_entry('admin.html', '管理后台', _HEADERS)

    # No trailing slash: ./assets still resolves to /admin/assets.
    @app.get('/admin/embed', include_in_schema=False)
    def embedded_admin_page():
        return serve_entry('admin.html', '管理后台', _EMBED_HEADERS)

    @app.get('/admin/web-embed', include_in_schema=False)
    def web_embedded_admin_page():
        return serve_entry('admin.html', '管理后台', _WEB_EMBED_HEADERS)

    app.mount('/app/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='app-assets')
    app.mount('/admin/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='admin-assets')
