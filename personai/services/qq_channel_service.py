"""Optional outbound OneBot v11 WebSocket client; never runs on the Qt thread."""
from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

from personai.common.log import get_logger
from personai.channels.qq_channel import (
    QQRouter, QQSettings, QQStore, load_qq_settings, parse_group_message,
    parse_private_message, qq_id, with_quoted_images,
)
from personai.channels.transports.onebot_v11 import OneBotV11Transport
from personai.channels.transports.protocol import ChannelTransport

_log = get_logger('services.qq_channel')
_LOG_HINTS = {
    'unreachable': '连不上 QQ 接入端，请确认 NapCat/LLOneBot 已启动且地址端口正确',
    'connection_lost': '与接入端的连接中断',
    'authentication': 'Access Token 不匹配',
    'bot_mismatch': '接入端登录的账号与机器人 QQ 号不一致',
}


async def _worker_call(function, *args):
    """Cancellation cannot stop a running thread; settle it before closing."""
    work = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        try:
            await work
        except Exception:
            _log.warning('QQ 后台操作在停止期间失败', exc_info=True)
        raise


class QQChannelService:
    def __init__(self, *, settings_loader=load_qq_settings, store_factory=QQStore, host=None,
                 transport_factory=OneBotV11Transport, stop_timeout: float = 2.0):
        self._settings_loader, self._store_factory, self._host = settings_loader, store_factory, host
        self._transport_factory = transport_factory
        self._lock = threading.RLock()
        self._control_lock = threading.RLock()
        self._stop_timeout = max(0.0, float(stop_timeout))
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
            hint = _LOG_HINTS.get(error, '')
            _log.info('QQ 渠道：%s%s%s', state, ' / ' + error if error else '', '（' + hint + '）' if hint else '')

    def start(self) -> bool:
        with self._control_lock, self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='qq-channel', daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        """False means cleanup is still pending; a replacement must not start."""
        with self._control_lock:
            self._stop.set()
            with self._lock:
                loop, stop, thread = self._loop, self._async_stop, self._thread
            if loop and stop:
                try:
                    loop.call_soon_threadsafe(stop.set)
                except RuntimeError:
                    pass
            if thread and thread is not threading.current_thread():
                thread.join(timeout=self._stop_timeout)
            if thread and thread.is_alive():
                self._status('stopping', 'stop_timeout')
                return False
            self._status('stopped')
            return True

    def restart(self) -> bool:
        with self._control_lock:
            return self.start() if self.stop() else False

    def _run(self) -> None:
        try:
            # Disabled users don't import WebSocket dependencies or open databases.
            settings = self._settings_loader(with_token=False)
            if not settings.enabled:
                self._status('disabled')
                return
            settings = self._settings_loader()
            settings.validate()
            transport = self._transport_factory()
            try:
                transport.prepare()
            except ImportError:
                self._status('failed', 'missing_dependency')
                return
            if self._stop.is_set():
                return
            store = self._store_factory()
            store.recover()
            asyncio.run(self._main(settings, store, transport))
        except Exception:
            self._status('failed', 'configuration_or_storage')
        finally:
            with self._lock:
                self._loop = None
                self._async_stop = None
            if self._stop.is_set():
                self._status('stopped')

    async def _main(self, settings, store, transport: ChannelTransport) -> None:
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
        def bridge_factory(peer: str):
            if peer.startswith('group:'):
                group_id = peer.split(':', 1)[1]
                workspace_id = f'qq:group:{settings.bot_id}:{group_id}'
            else:
                workspace_id = f'qq:{settings.bot_id}:{peer}'
            return ConversationBridge(channel='qq', workspace_id=workspace_id,
                harness=HarnessRuntime(controller=HarnessController(host=self._host)))

        router = QQRouter(settings, store, bridge=bridge_factory, wake=wake)
        runner = asyncio.create_task(self._reconnect(settings, store, router, outgoing, transport))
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
            await _worker_call(router.close)

    async def _reconnect(self, settings, store, router, outgoing, transport: ChannelTransport) -> None:
        delay = 1
        while True:
            self._status('connecting')
            connected_at = asyncio.get_running_loop().time()
            opened = False
            try:
                async with transport.connect(settings.url, settings.token) as socket:
                    opened = True
                    inbox = asyncio.Queue(maxsize=32)
                    channel = transport.create_connection(socket, inbox)
                    reader = asyncio.create_task(channel.read())
                    workers = [reader]
                    try:
                        login = await channel.call('get_login_info', {})
                        if qq_id(login.get('user_id')) != settings.bot_id:
                            self._status('failed', 'bot_mismatch')
                            return
                        from personai.services.qq_group_members import GroupMemberDirectory, bind_directory
                        from personai.services.qq_emoji_sync import FavoriteEmojiSource, bind_favorites
                        directory = GroupMemberDirectory(channel, settings, asyncio.get_running_loop())
                        favorites = FavoriteEmojiSource(channel, settings, asyncio.get_running_loop())
                        with bind_directory(directory), bind_favorites(favorites):
                            channel.enable_events()
                            self._status('connected')
                            outgoing.set()
                            workers.extend([
                                asyncio.create_task(self._consume(inbox, router, store, settings, channel)),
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
            # Never reaching the WebSocket usually means the OneBot endpoint is
            # not running or the address/port is wrong, not a dropped session.
            self._status('reconnecting', 'connection_lost' if opened else 'unreachable')
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    async def _consume(self, inbox, router, store, settings, channel=None):
        while True:
            event = await inbox.get()
            message = parse_private_message(event, settings) or parse_group_message(event, settings)
            if message is None:
                # 群消息未被 @ 但带图：缓存图片供下一条被 @ 的消息附带。
                # 发图→打字 @ 是最自然的用户行为，不能整条丢掉。
                unaddressed = parse_group_message(event, settings, address_required=False)
                if unaddressed is not None and unaddressed.image_urls:
                    await _worker_call(router.cache_group_images, unaddressed)
                continue
            # Avoid unbounded offline response accumulation. A stop remains usable.
            if (message.text != '/停止' and
                    await _worker_call(store.queued_count, settings.bot_id, message.peer_id) >= 200):
                self._status('connected', 'reply_backlog')
                continue
            try:
                if message.reply_id and not message.image_urls and not message.text.startswith('/'):
                    message = await self._resolve_reply_images(channel, message)
                await _worker_call(router.handle, message)
            except Exception:
                self._status('connected', 'storage_error')

    @staticmethod
    async def _resolve_reply_images(channel, message):
        try:
            quoted = await channel.call('get_msg', {'message_id': int(message.reply_id)}, timeout=5)
        except Exception as exc:
            _log.warning('QQ 引用消息读取失败：%s', type(exc).__name__)
            return replace(message, image_error='未能读取你引用的消息，请将图片和问题一起重新发送。')
        return with_quoted_images(message, quoted)

    async def _send(self, channel, store, settings, outgoing):
        while True:
            outgoing.clear()
            # 按队列顺序取任意发送方的待发消息：好友白名单后 outbox 里有
            # 多人的回复，必须按各自 peer 发出（row['peer']），不能只发主人。
            row = await _worker_call(store.pending, settings.bot_id)
            if row is None:
                # A run started before transport restart still writes its final
                # reply here, but its old callback can no longer wake this loop.
                try:
                    await asyncio.wait_for(outgoing.wait(), timeout=2)
                except TimeoutError:
                    pass
                continue
            peer_id = str(row['peer'])
            allowed = (peer_id.split(':', 1)[1] in settings.group_ids if peer_id.startswith('group:')
                       else peer_id in settings.allowed_peers)
            if not allowed:
                if row.get('kind') == 'emoji':
                    await _worker_call(store.delivery, row['seq'], 'revoked', '当前会话已撤销 QQ 接入权限。')
                else:
                    await _worker_call(store.delivery, row['seq'], 'revoked')
                continue
            kind = row.get('kind', 'text')
            if kind == 'emoji':
                try:
                    from personai.channels.qq_emoji_delivery import prepare
                    current = await _worker_call(
                        lambda: self._settings_loader(with_token=False))
                    segments = await _worker_call(prepare, row, current)
                except (ValueError, OSError) as exc:
                    detail = str(exc) if isinstance(exc, ValueError) else '表情文件暂时无法读取。'
                    await _worker_call(store.delivery, row['seq'], 'revoked', detail)
                    continue
            elif kind == 'text':
                segments = [{'type': 'text', 'data': {'text': row['content']}}]
            else:
                await _worker_call(store.delivery, row['seq'], 'revoked')
                continue
            await _worker_call(store.delivery, row['seq'], 'sending')
            try:
                # Message segments prevent model-generated CQ markup from being
                # interpreted as images, mentions, files, or additional actions.
                if peer_id.startswith('group:'):
                    if row.get('reply_to'):
                        segments.insert(0, {'type': 'reply', 'data': {'id': str(row['reply_to'])}})
                    params = {'group_id': int(peer_id.split(':', 1)[1]), 'message': segments}
                    action = 'send_group_msg'
                else:
                    params = {'user_id': int(peer_id),
                              'message': segments}
                    action = 'send_private_msg'
                result = await channel.call(action, params)
                if 'message_id' not in result:
                    raise RuntimeError('missing_receipt')
            except BaseException:
                if kind == 'emoji':
                    await _worker_call(store.delivery, row['seq'], 'uncertain', 'QQ 发送回执未确认，请先查看 QQ，避免重复发送。')
                else:
                    await _worker_call(store.delivery, row['seq'], 'uncertain')
                self._status('connected', 'delivery_unconfirmed')
                raise
            else:
                # Keep the QQ receipt id for every message: an owner's reply that
                # quotes an approval message is matched by it (decision 0012).
                await _worker_call(store.delivery, row['seq'], 'sent', '', str(result['message_id']))
            await asyncio.sleep(0.5)
