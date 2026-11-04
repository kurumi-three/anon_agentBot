"""Serve only the built admin entry and assets, never application data."""
from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from personai.config import get_app_root

_HEADERS = {
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}

# Only the desktop workspace (a local file page) can embed this entry.
_EMBED_HEADERS = {**_HEADERS, 'Content-Security-Policy':
    _HEADERS['Content-Security-Policy'].replace("frame-ancestors 'none'", 'frame-ancestors file:')}


def register_admin_static(app, *, ui_dir=None):
    root = Path(ui_dir) if ui_dir is not None else get_app_root() / 'ui' / 'dist'

    @app.get('/', include_in_schema=False)
    @app.get('/admin', include_in_schema=False)
    def redirect_admin():
        return RedirectResponse('/admin/')

    def serve_admin(headers):
        entry = root / 'admin.html'
        if not entry.is_file():
            return HTMLResponse('<h1>管理后台尚未构建</h1><p>请在 ui 目录执行 npm run build，然后刷新。</p>',
                                status_code=503, headers=headers)
        return FileResponse(entry, headers=headers)

    @app.get('/admin/', include_in_schema=False)
    def admin_page():
        return serve_admin(_HEADERS)

    # No trailing slash: ./assets still resolves to /admin/assets.
    @app.get('/admin/embed', include_in_schema=False)
    def embedded_admin_page():
        return serve_admin(_EMBED_HEADERS)

    app.mount('/admin/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='admin-assets')
