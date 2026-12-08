"""Managed loopback-only embedding worker; checkpoints are never downloaded on startup."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from personai.common.log import get_logger
from personai.config import get_personai_dir
from personai.memory.local_embeddings import API_MODEL, DIMENSIONS, MAX_CHARS, MAX_TEXTS, model_ready

_log = get_logger('local_embedding_service')


@dataclass(frozen=True)
class LocalEmbeddingConfig:
    port: int
    token: str = field(repr=False)
    provider_id: str = field(default="", compare=False)

    @property
    def origin(self) -> str:
        return f'http://127.0.0.1:{self.port}'


def configuration(*, require_selected=True, provider_id="") -> LocalEmbeddingConfig | None:
    from personai.common.settings_store import load_provider_settings
    from personai.memory.embeddings import load_settings
    memory = load_settings()
    if require_selected and not (memory['enabled'] and memory['embeddingEnabled']
                                and memory['model'] == API_MODEL):
        return None
    providers = load_provider_settings().providers
    candidates = [p for p in providers if p.get('model') == API_MODEL]
    selected_id = provider_id or memory['providerId']
    provider = next((p for p in candidates if p.get('id') == selected_id), None)
    if provider is None and not (require_selected or provider_id):
        provider = next(iter(candidates), None)
    if not provider or not provider.get('enabled', True):
        return None
    try:
        url = urlsplit(str(provider.get('baseUrl') or ''))
        token = str(provider.get('apiKey') or '')
        if (url.scheme != 'http' or url.hostname != '127.0.0.1' or url.path.rstrip('/') != '/v1'
                or url.username or url.password or url.query or url.fragment
                or not url.port or len(token) < 24 or provider.get('model') != API_MODEL):
            return None
        return LocalEmbeddingConfig(url.port, token, str(provider['id']))
    except ValueError:
        return None


def ensure_local_provider() -> str:
    """Ensure the internal loopback BGE-small provider record exists and return its ID."""
    import socket
    from personai.common import settings_store as store

    with store._settings_lock:
        settings = store.load_provider_settings()
        candidates = [p for p in settings.providers if p.get('model') == API_MODEL]
        provider = next(iter(candidates), None)
        if provider is not None:
            try:
                url = urlsplit(str(provider.get('baseUrl') or ''))
                token = str(provider.get('apiKey') or '')
                valid = (
                    url.scheme == 'http'
                    and url.hostname == '127.0.0.1'
                    and url.path.rstrip('/') == '/v1'
                    and bool(url.port)
                    and len(token) >= 24
                )
            except ValueError:
                valid = False
            if valid:
                if not provider.get('enabled', True):
                    provider['enabled'] = True
                    store.save_provider_settings(settings)
                return str(provider['id'])

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            port = int(sock.getsockname()[1])
        token = secrets.token_urlsafe(32)
        if provider is None:
            provider = {'id': store.new_provider_id()}
            settings.providers.append(provider)
        provider.update(
            name='本地向量 BGE-small（仅记忆）',
            baseUrl=f'http://127.0.0.1:{port}/v1',
            apiKey=token,
            apiKeyStored=True,
            model=API_MODEL,
            enabled=True,
            protocol='openai',
        )
        store.save_provider_settings(settings)
        return str(provider['id'])


def create_app(encoder, config: LocalEmbeddingConfig, *, parent_pid=0):
    """The worker has no tools, chat history, arbitrary model loading or file routes."""
    from fastapi import FastAPI, HTTPException, Request
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    slots = asyncio.Semaphore(2)

    @app.middleware('http')
    async def authorize(request, call_next):
        from fastapi.responses import JSONResponse
        supplied = request.headers.get('authorization', '')
        if not secrets.compare_digest(supplied, 'Bearer ' + config.token):
            return JSONResponse({'error': 'unauthorized'}, status_code=401)
        return await call_next(request)

    @app.get('/health')
    async def health():
        return {'ready': True, 'model': API_MODEL, 'dimensions': DIMENSIONS, 'parentPid': parent_pid}

    @app.get('/v1/models')
    async def models():
        return {'object': 'list', 'data': [{'id': API_MODEL, 'object': 'model', 'owned_by': 'local'}]}

    @app.post('/shutdown')
    async def shutdown():
        stop = getattr(app.state, 'shutdown', None)
        if stop:
            stop()
        return {'stopping': True}

    # Resolve Request explicitly because this module keeps FastAPI an optional import.
    async def embeddings(request):
        payload = bytearray()
        async for piece in request.stream():
            payload.extend(piece)
            if len(payload) > 600_000:
                raise HTTPException(413, 'embedding_input_too_large')
        try:
            body = json.loads(payload)
        except (ValueError, UnicodeError):
            raise HTTPException(400, 'invalid_json') from None
        if not isinstance(body, dict) or body.get('model') != API_MODEL:
            raise HTTPException(400, 'unsupported_embedding_model')
        texts = body.get('input')
        if isinstance(texts, str):
            texts = [texts]
        if (not isinstance(texts, list) or not 1 <= len(texts) <= MAX_TEXTS
                or any(not isinstance(t, str) or not t.strip() or len(t) > MAX_CHARS for t in texts)
                or body.get('encoding_format', 'float') != 'float'):
            raise HTTPException(400, 'invalid_embedding_input')
        cancel = threading.Event()
        async def watch_disconnect():
            while not cancel.is_set():
                if await request.is_disconnected():
                    cancel.set()
                    return
                await asyncio.sleep(.1)
        watcher = None
        acquired = False
        try:
            await asyncio.wait_for(slots.acquire(), timeout=1.0)
            acquired = True
            watcher = asyncio.create_task(watch_disconnect())
            query = body.get('input_type') == 'query' or (len(texts) == 1 and len(texts[0]) <= 2000)
            vectors, count = await asyncio.to_thread(encoder.embed, texts, should_stop=cancel.is_set, query=query)
        except TimeoutError:
            raise HTTPException(503, 'local_embedding_busy_or_cancelled') from None
        except Exception as exc:
            _log.warning('本地向量推理失败 (%s)', type(exc).__name__)
            raise HTTPException(503, 'local_embedding_unavailable') from None
        finally:
            cancel.set()
            if watcher:
                watcher.cancel()
            if acquired:
                slots.release()
        return {'object': 'list', 'model': API_MODEL,
                'data': [{'object': 'embedding', 'index': i, 'embedding': v} for i, v in enumerate(vectors)],
                'usage': {'prompt_tokens': count, 'total_tokens': count}}
    embeddings.__annotations__['request'] = Request
    app.post('/v1/embeddings')(embeddings)
    return app


class LocalEmbeddingService:
    def __init__(self):
        self._lock = threading.RLock()
        self._process = None
        self._config = None
        self._generation = 0

    def start(self, *, parent_pid: int | None = None, require_selected=True) -> bool:
        """Start quickly; the child warms the CPU model before opening its socket."""
        with self._lock:
            config = configuration(require_selected=require_selected)
            if config is None and require_selected:
                from personai.memory.embeddings import load_settings, save_settings
                memory = load_settings()
                if memory['enabled'] and memory['embeddingEnabled'] and memory['model'] == API_MODEL:
                    pid = ensure_local_provider()
                    if memory['providerId'] != pid:
                        save_settings(provider_id=pid)
                    config = configuration(require_selected=require_selected)
            if config is None:
                return False
            if self._process is not None and self._process.poll() is None:
                return True
            if not model_ready():
                _log.warning('本地向量模型尚未安装；继续使用关键词检索')
                return False
            import httpx
            import psutil
            parent = psutil.Process(parent_pid or os.getpid())
            try:
                with httpx.Client(trust_env=False, timeout=.5) as client:
                    response = client.get(config.origin + '/health', headers={'Authorization': 'Bearer ' + config.token})
                    body = response.json() if response.is_success else {}
                if body.get('model') == API_MODEL and body.get('ready') and body.get('parentPid') == parent.pid:
                    self._config = config
                    return True
            except (httpx.HTTPError, ValueError):
                pass
            if getattr(sys, 'frozen', False):
                _log.warning('此打包版本未包含本地向量工作进程入口')
                return False
            root = get_personai_dir().resolve()
            env = {**os.environ, 'PERSONAI_DATA_DIR': str(root), 'HF_HUB_OFFLINE': '1',
                   'TRANSFORMERS_OFFLINE': '1', 'TOKENIZERS_PARALLELISM': 'false'}
            logs = root / 'logs'
            logs.mkdir(parents=True, exist_ok=True)
            args = [sys.executable, '-m', 'personai.services.local_embedding_service',
                    '--parent-pid', str(parent.pid), '--parent-start', str(parent.create_time()),
                    '--provider-id', config.provider_id]
            with (logs / 'local-embeddings.log').open('ab') as output:
                self._process = subprocess.Popen(args, cwd=Path(__file__).resolve().parents[2], env=env,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            self._config = config
            return True

    def start_background(self) -> None:
        with self._lock:
            generation = self._generation
        def work():
            with self._lock:
                if generation == self._generation:
                    try:
                        self.start()
                    except Exception as exc:
                        _log.warning('本地向量服务启动失败 (%s)', type(exc).__name__)
        threading.Thread(target=work, name='embedding-start', daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            process, config = self._process, self._config
            self._process = self._config = None
            if config:
                try:
                    import httpx
                    with httpx.Client(trust_env=False, timeout=.5) as client:
                        client.post(config.origin + '/shutdown', headers={'Authorization': 'Bearer ' + config.token})
                except Exception:
                    pass
            if process is not None and process.poll() is None:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)

    def restart(self) -> bool:
        self.stop()
        return self.start()


_service = LocalEmbeddingService()


def get_local_embedding_service() -> LocalEmbeddingService:
    return _service


def serve(parent_pid: int, parent_start: float, provider_id: str) -> None:
    import psutil
    import uvicorn
    from personai.memory.local_embeddings import LocalEmbeddingEncoder
    def parent_alive():
        try:
            return abs(psutil.Process(parent_pid).create_time() - parent_start) < .001
        except psutil.Error:
            return False
    if not parent_alive():
        return
    config = configuration(require_selected=False, provider_id=provider_id)
    if config is None:
        raise RuntimeError('local_embedding_configuration_missing')
    encoder = LocalEmbeddingEncoder()
    # Warm up once before reporting healthy; subsequent requests stay within recall's deadline.
    encoder.embed(['本地中文向量服务已准备好'])
    if not parent_alive():
        return
    app = create_app(encoder, config, parent_pid=parent_pid)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=config.port, access_log=False,
                                        log_level='warning', timeout_graceful_shutdown=2))
    app.state.shutdown = lambda: setattr(server, 'should_exit', True)
    finished = threading.Event()
    def monitor_parent():
        while not finished.wait(.5):
            if not parent_alive():
                server.should_exit = True
                return
    threading.Thread(target=monitor_parent, name='embedding-parent', daemon=True).start()
    try:
        server.run()
    finally:
        finished.set()


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--parent-pid', type=int, required=True)
    parser.add_argument('--parent-start', type=float, required=True)
    parser.add_argument('--provider-id', required=True)
    options = parser.parse_args()
    serve(options.parent_pid, options.parent_start, options.provider_id)
