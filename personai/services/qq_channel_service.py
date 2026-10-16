"""Optional outbound OneBot v11 WebSocket client; never runs on the Qt thread."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid

from personai.common.log import get_logger
from personai.channels.qq_channel import QQRouter, QQSettings, QQStore, load_qq_settings, parse_private_message, qq_id

_log = get_logger('services.qq_channel')


class OneBotError(RuntimeError):
    pass


def local_connector():
    from websockets.asyncio.client import connect
    import websockets
    if int(websockets.__version__.split('.')[0]) < 15:
        raise ImportError('websockets >= 15 required')
    class LocalConnect(connect):
        def process_redirect(self, exc):
            # The configured local gateway may not redirect us to another host.
            return exc
    return LocalConnect


class OneBotConnection:
    def __init__(self, socket, settings: QQSettings, inbox: asyncio.Queue):
        self.socket, self.settings, self.inbox = socket, settings, inbox
        self.pending: dict[str, asyncio.Future] = {}
        self.verified = False

    async def call(self, action: str, params: dict, *, timeout: float = 10) -> dict:
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[echo] = future
        try:
            await self.socket.send(json.dumps({'action': action, 'params': params, 'echo': echo}, ensure_ascii=False))
            response = await asyncio.wait_for(future, timeout)
            if response.get('status') != 'ok' or response.get('retcode') != 0:
                raise OneBotError('action_failed')
            data = response.get('data')
            return data if isinstance(data, dict) else {}
        finally:
            self.pending.pop(echo, None)
            if not future.done():
                future.cancel()

    async def read(self) -> None:
        try:
            async for raw in self.socket:
                try:
                    event = json.loads(raw)
                except (TypeError, ValueError, UnicodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                echo = event.get('echo')
                if isinstance(echo, str) and echo in self.pending:
                    future = self.pending[echo]
                    if not future.done():
                        future.set_result(event)
                    continue
                if self.verified:
                    message = parse_private_message(event, self.settings)
                    if message is not None:
                        try:
                            self.inbox.put_nowait(message)
                        except asyncio.QueueFull:
                            # Bounded backpressure: no growing list, no model call.
                            pass
        finally:
            self.verified = False
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(OneBotError('disconnected'))


class QQChannelService:
    def __init__(self, *, settings_loader=load_qq_settings, store_factory=QQStore, host=None):
        self._settings_loader, self._store_factory, self._host = settings_loader, store_factory, host
        self._lock = threading.RLock()
        self._thread = None
        self._loop = None
        self._async_stop = None
        self._stop = threading.Event()
        self._state, self._error = 'disabled', ''

    def status(self) -> dict:
        with self._lock:
            return {'state': self._state, 'error': self._error,
                    'running': bool(self._thread and self._thread.is_alive())}

    def _status(self, state: str, error: str = '') -> None:
        with self._lock:
            changed = (state, error) != (self._state, self._error)
            self._state, self._error = state, error
        if changed:
            # Only fixed categories; don't log socket headers, message text or IDs.
            _log.info('QQ 渠道：%s%s', state, ' / ' + error if error else '')

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='qq-channel', daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            loop, stop, thread = self._loop, self._async_stop, self._thread
        if loop and stop:
            try:
                loop.call_soon_threadsafe(stop.set)
            except RuntimeError:
                pass
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

    def restart(self) -> bool:
        self.stop()
        return self.start()

    def _run(self) -> None:
        try:
            # Disabled users don't import WebSocket dependencies or open databases.
            settings = self._settings_loader(with_token=False)
            if not settings.enabled:
                self._status('disabled')
                return
            settings = self._settings_loader()
            settings.validate()
            try:
                connect = local_connector()
            except ImportError:
                self._status('failed', 'missing_dependency')
                return
            if self._stop.is_set():
                return
            store = self._store_factory()
            store.recover()
            asyncio.run(self._main(settings, store, connect))
        except Exception:
            self._status('failed', 'configuration_or_storage')
        finally:
            with self._lock:
                self._loop = None
                self._async_stop = None
            if self._stop.is_set():
                self._status('stopped')

    async def _main(self, settings, store, connect) -> None:
        loop = asyncio.get_running_loop()
        stop, outgoing = asyncio.Event(), asyncio.Event()
        with self._lock:
            self._loop, self._async_stop = loop, stop
        if self._stop.is_set():
            stop.set()
        def wake():
            try:
                loop.call_soon_threadsafe(outgoing.set)
            except RuntimeError:
                pass  # Final reply stays in durable outbox until next enable.
        from personai.agent.harness import HarnessController, HarnessRuntime
        from personai.channels.conversation_bridge import ConversationBridge
        bridge = ConversationBridge(channel='qq',
            workspace_id=f'qq:{settings.bot_id}:{settings.owner_id}',
            harness=HarnessRuntime(controller=HarnessController(host=self._host)))
        router = QQRouter(settings, store, bridge=bridge, wake=wake)
        runner = asyncio.create_task(self._reconnect(settings, store, router, outgoing, connect))
        stopper = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait([runner, stopper], return_when=asyncio.FIRST_COMPLETED)
            if runner in done:
                await runner
        finally:
            runner.cancel()
            stopper.cancel()
            await asyncio.gather(runner, stopper, return_exceptions=True)
            # Wait for any short dispatch already running on a worker to leave its
            # critical section. No model inference runs in router.handle itself.
            await asyncio.to_thread(router.close)

    async def _reconnect(self, settings, store, router, outgoing, connect) -> None:
        delay = 1
        # Separate logger prevents DEBUG websocket traces from recording tokens/text.
        transport_log = logging.Logger('personai.qq.transport', level=logging.CRITICAL + 1)
        while True:
            self._status('connecting')
            connected_at = asyncio.get_running_loop().time()
            try:
                async with connect(settings.url, additional_headers={'Authorization': 'Bearer ' + settings.token},
                        proxy=None, open_timeout=8, close_timeout=2, ping_interval=20, ping_timeout=20,
                        max_size=64 * 1024, max_queue=16, logger=transport_log) as socket:
                    inbox = asyncio.Queue(maxsize=32)
                    channel = OneBotConnection(socket, settings, inbox)
                    reader = asyncio.create_task(channel.read())
                    workers = [reader]
                    try:
                        login = await channel.call('get_login_info', {})
                        if qq_id(login.get('user_id')) != settings.bot_id:
                            self._status('failed', 'bot_mismatch')
                            return
                        channel.verified = True
                        self._status('connected')
                        outgoing.set()
                        workers.extend([
                            asyncio.create_task(self._consume(inbox, router, store, settings)),
                            asyncio.create_task(self._send(channel, store, settings, outgoing)),
                        ])
                        done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            await task
                    finally:
                        for task in workers:
                            task.cancel()
                        await asyncio.gather(*workers, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                response = getattr(exc, 'response', None)
                status = getattr(response, 'status_code', None)
                if status in {401, 403, 300, 301, 302, 303, 307, 308}:
                    self._status('failed', 'authentication' if status in {401, 403} else 'redirect_refused')
                    return
            # Stable links restart with a short delay; repeated/flapping failures
            # back off to 30 seconds and remain interruptible by settings/shutdown.
            if asyncio.get_running_loop().time() - connected_at > 60:
                delay = 1
            self._status('reconnecting', 'connection_lost')
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    async def _consume(self, inbox, router, store, settings):
        while True:
            message = await inbox.get()
            # Avoid unbounded offline response accumulation. A stop remains usable.
            if (message.text != '/停止' and
                    await asyncio.to_thread(store.queued_count, settings.bot_id, settings.owner_id) >= 200):
                self._status('connected', 'reply_backlog')
                continue
            try:
                await asyncio.to_thread(router.handle, message)
            except Exception:
                self._status('connected', 'storage_error')

    async def _send(self, channel, store, settings, outgoing):
        while True:
            outgoing.clear()
            row = await asyncio.to_thread(store.pending, settings.bot_id, settings.owner_id)
            if row is None:
                # A run started before transport restart still writes its final
                # reply here, but its old callback can no longer wake this loop.
                try:
                    await asyncio.wait_for(outgoing.wait(), timeout=2)
                except TimeoutError:
                    pass
                continue
            await asyncio.to_thread(store.delivery, row['seq'], 'sending')
            try:
                # Message segments prevent model-generated CQ markup from being
                # interpreted as images, mentions, files, or additional actions.
                result = await channel.call('send_private_msg', {'user_id': int(settings.owner_id),
                    'message': [{'type': 'text', 'data': {'text': row['content']}}]})
                if 'message_id' not in result:
                    raise OneBotError('missing_receipt')
            except BaseException:
                await asyncio.to_thread(store.delivery, row['seq'], 'uncertain')
                self._status('connected', 'delivery_unconfirmed')
                raise
            else:
                await asyncio.to_thread(store.delivery, row['seq'], 'sent')
            await asyncio.sleep(0.5)


_service = None
_service_lock = threading.Lock()


def get_qq_channel_service() -> QQChannelService:
    global _service
    with _service_lock:
        if _service is None:
            _service = QQChannelService()
        return _service
