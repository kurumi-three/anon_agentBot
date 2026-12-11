"""Serve the built Web Workbench (`/app/`) and Admin (`/admin/`) entries."""
from pathlib import Path

from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from personai.config import get_app_root, get_personai_dir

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


# Transparent desktop companion surface (`/pet/`): permits WebGL/WASM Live2D Cubism Core,
# WebSocket event stream, local audio playback for lip-sync, and same-origin model assets.
_PET_HEADERS = {
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' data: blob:; "
        "connect-src 'self' ws: wss: blob: data:; "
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

    @app.get('/pet', include_in_schema=False)
    def redirect_pet():
        return RedirectResponse('/pet/')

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

    @app.get('/pet/', include_in_schema=False)
    def pet_page():
        return serve_entry('pet.html', '悬浮桌宠前端', _PET_HEADERS)

    @app.get('/pet/vendor/live2dcubismcore.min.js', include_in_schema=False)
    def pet_cubism_core():
        app_root = get_app_root()
        candidates = (
            root / 'vendor' / 'live2dcubismcore.min.js',
            app_root / 'build' / 'vendor' / 'live2dcubismcore.min.js',
            get_personai_dir() / 'vendor' / 'live2dcubismcore.min.js',
        )
        for path in candidates:
            if path.is_file():
                return FileResponse(
                    path,
                    media_type='application/javascript; charset=utf-8',
                    headers={'Cache-Control': 'public, max-age=86400'},
                )
        return HTMLResponse(
            '/* live2dcubismcore.min.js not installed; run tools/fetch_live2d_cubism_core.py */\n',
            status_code=404,
            media_type='application/javascript; charset=utf-8',
        )

    @app.get('/pet/placeholder.png', include_in_schema=False)
    def pet_placeholder():
        placeholder = get_app_root() / 'personai' / 'assets' / 'companions' / 'kenney_shape_blue.png'
        if placeholder.is_file():
            return FileResponse(placeholder, media_type='image/png', headers={'Cache-Control': 'public, max-age=86400'})
        return HTMLResponse('', status_code=404)

    app.mount('/app/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='app-assets')
    app.mount('/admin/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='admin-assets')
    app.mount('/pet/assets', StaticFiles(directory=root / 'assets', check_dir=False), name='pet-assets')
