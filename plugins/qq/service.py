"""Optional outbound OneBot v11 WebSocket client; never runs on the Qt thread."""
from __future__ import annotations

import asyncio
import re
import threading
import time
from dataclasses import replace

from personai.common.log import get_logger
from .channel import (
    QQRouter, QQSettings, QQStore, format_forward_payload, load_qq_settings,
    parse_group_message, parse_private_message, qq_id, with_quoted_images,
    with_resolved_media,
)
from .onebot_v11 import OneBotV11Transport
from personai.channels.transports.protocol import ChannelTransport

_log = get_logger('services.qq_channel')
_LOG_HINTS = {
    'unreachable': '连不上 QQ 接入端，请确认 NapCat/LLOneBot 已启动且地址端口正确',
    'connection_lost': '与接入端的连接中断',
    'heartbeat_timeout': 'WebSocket 心跳超时，正在重连 QQ 接入端',
    'message_too_large': '接入端返回的数据超过单帧上限',
    'api_timeout': 'QQ 接入端接口响应超时，正在重新连接',
    'qq_offline': 'QQ 账号离线或正在重新登录，等待登录恢复后将自动重连',
    'adapter_unhealthy': 'QQ 接入端报告运行异常，请查看接入端日志',
    'napcat_network_zombie': 'NapCat 底层 QQ 连接假死（1006514 网络连接异常），重启 napcat 与 personai 容器即可恢复',
    'authentication': 'Access Token 不匹配',
    'bot_mismatch': '接入端登录的账号与机器人 QQ 号不一致',
}


class _QQOfflineError(RuntimeError):
    """NapCat/OneBot WS accepted a connection while QQ is not logged in yet."""


class _LiveSettings:
    """Thread-safe holder for hot-reloadable QQ allowlists and runtime switches."""

    def __init__(self, settings: QQSettings, *, loader=None, refresh: bool = False, router=None):
        self._lock = threading.RLock()
        self._current = settings
        self._loader = loader
        self._refresh = refresh
        self._router = router
        self._listeners: list = []
        self._last_check = 0.0

    @property
    def current(self) -> QQSettings:
        with self._lock:
            return self._current

    def attach(self, *listeners) -> None:
        with self._lock:
            self._listeners = [item for item in listeners if item is not None]
            current = self._current
        for listener in self._listeners:
            if hasattr(listener, 'update_settings'):
                listener.update_settings(current)

    def detach(self) -> None:
        with self._lock:
            self._listeners = []

    def sync(self, *, force: bool = False) -> QQSettings:
        if not self._refresh or self._loader is None:
            return self.current
        now = time.monotonic()
        with self._lock:
            if not force and now - self._last_check < 1.0:
                return self._current
            self._last_check = now
            current = self._current
        try:
            latest = self._loader(with_token=False)
        except Exception:  # noqa: BLE001
            return current
        if not latest.enabled or latest.bot_id != current.bot_id:
            return current
        merged = replace(latest, url=current.url, token=current.token)
        if merged == current:
            return current
        with self._lock:
            self._current = merged
            listeners = list(self._listeners)
        if self._router is not None and hasattr(self._router, 'update_settings'):
            self._router.update_settings(merged)
        for listener in listeners:
            if hasattr(listener, 'update_settings'):
                listener.update_settings(merged)
        _log.info(
            'QQ 运行时配置已同步：好友白名单 %d 位，群白名单 %d 个',
            len(merged.friend_ids),
            len(merged.group_ids),
        )
        return merged


def _private_drop_reason(event: dict, settings: QQSettings) -> tuple[str, str]:
    bot, peer = qq_id(event.get('self_id')), qq_id(event.get('user_id'))
    tail = peer[-4:] if len(peer) >= 4 else (peer or '0')
    if bot != settings.bot_id:
        return 'bot_id_mismatch', tail
    if not peer or peer == bot:
        return 'self_or_invalid_peer', tail
    if peer not in settings.allowed_peers:
        return 'not_in_allowlist', tail
    if 'time' in event:
        stamp = event['time']
        now = time.time()
        if not isinstance(stamp, (int, float)) or not now - 86400 <= stamp <= now + 300:
            return 'timestamp_out_of_window', tail
    message_id = str(event.get('message_id', ''))
    if not re.fullmatch(r'-?[0-9]{1,30}', message_id):
        return 'invalid_message_id', tail
    return 'invalid_body', tail


def _safe_int_sort(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _extract_unanswered_private_tail(
    raw_history: object,
    peer_id: str,
    settings: QQSettings,
    *,
    max_age_seconds: float = 7200.0,
    max_messages: int = 5,
) -> list:
    """Extract recent unanswered private messages from `peer_id` after the bot's last reply."""
    items = None
    if isinstance(raw_history, dict):
        items = raw_history.get('messages') or raw_history.get('message')
        if items is None and isinstance(raw_history.get('data'), dict):
            items = raw_history['data'].get('messages') or raw_history['data'].get('message')
    elif isinstance(raw_history, list):
        items = raw_history
    if not isinstance(items, list) or not items:
        return []
    indexed = [(idx, entry) for idx, entry in enumerate(items) if isinstance(entry, dict)]
    indexed.sort(key=lambda pair: (
        float(pair[1].get('time') or 0) if isinstance(pair[1].get('time'), (int, float)) else 0.0,
        _safe_int_sort(pair[1].get('message_seq')),
        pair[0],
    ))
    now = time.time()
    collected = []
    for _, entry in reversed(indexed):
        post_type = str(entry.get('post_type') or '').strip().lower()
        sent_type = str(entry.get('message_sent_type') or '').strip().lower()
        sender_obj = entry.get('sender') if isinstance(entry.get('sender'), dict) else {}
        sender_uid = qq_id(sender_obj.get('user_id') or entry.get('user_id'))
        if post_type == 'message_sent' or sent_type == 'self' or sender_uid == settings.bot_id:
            # Everything prior to the bot's own last reply is already answered.
            break
        if sender_uid != peer_id:
            continue
        stamp = entry.get('time')
        if isinstance(stamp, (int, float)):
            if stamp < now - max_age_seconds:
                break
            if stamp > now + 300:
                continue
        normalized = {
            **entry,
            'post_type': 'message',
            'message_type': 'private',
            'self_id': settings.bot_id,
            'user_id': peer_id,
        }
        msg = parse_private_message(normalized, settings)
        if msg is None or msg.unsupported:
            continue
        if msg.text.startswith('/'):
            continue
        if not msg.text and not msg.image_urls and not msg.pending_image_files and not msg.forward_ids:
            continue
        collected.append(msg)
        if len(collected) >= max(1, int(max_messages)):
            break
    collected.reverse()
    return collected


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
        self._health_error = ''
        self._connection_generation = 0
        self._proactive = None
        from .emoji_steal import EmojiStealer
        self._stealer = EmojiStealer()

    def status(self) -> dict:
        with self._lock:
            return {'state': self._state, 'error': self._health_error or self._error,
                    'running': bool(self._thread and self._thread.is_alive())}

    def _status(self, state: str, error: str = '', *, health_error: str | None = None) -> None:
        with self._lock:
            previous = (self._state, self._health_error or self._error)
            self._state, self._error = state, error
            if state != 'connected':
                self._health_error = ''
            elif health_error is not None:
                self._health_error = health_error
            visible_error = self._health_error or error
            if (state, visible_error) == ('connected', '') and previous != ('connected', ''):
                self._connection_generation += 1
        if (state, visible_error) != previous:
            # Only fixed categories; don't log socket headers, message text or IDs.
            hint = _LOG_HINTS.get(visible_error, '')
            _log.info('QQ 渠道：%s%s%s', state, ' / ' + visible_error if visible_error else '',
                      '（' + hint + '）' if hint else '')

    def _healthy_connection_id(self):
        with self._lock:
            if self._state == 'connected' and not (self._health_error or self._error):
                return self._connection_generation
            return None

    def _is_qq_offline(self) -> bool:
        with self._lock:
            return self._state == 'connected' and self._health_error == 'qq_offline'

    def _clear_offline_health(self, outgoing: asyncio.Event | None = None,
                              catchup_wake: asyncio.Event | None = None) -> None:
        woke = False
        with self._lock:
            if self._state == 'connected' and self._health_error == 'qq_offline':
                self._status('connected', self._error, health_error='')
                woke = True
        if woke:
            if outgoing is not None:
                outgoing.set()
            if catchup_wake is not None:
                catchup_wake.set()

    def _heartbeat(self, event: dict, settings: QQSettings, *, outgoing: asyncio.Event | None = None,
                   catchup_wake: asyncio.Event | None = None) -> None:
        meta = event.get('meta_event_type')
        event_bot = qq_id(event.get('self_id'))
        if meta == 'lifecycle':
            sub = str(event.get('sub_type') or '').strip().lower()
            if sub == 'disable' and (not event_bot or event_bot == settings.bot_id):
                with self._lock:
                    if self._state == 'connected':
                        self._status('connected', self._error, health_error='qq_offline')
            elif sub in ('connect', 'enable') and event_bot == settings.bot_id:
                self._clear_offline_health(outgoing, catchup_wake)
            return
        if meta != 'heartbeat':
            return
        status = event.get('status')
        if not isinstance(status, dict):
            return
        online, good = status.get('online'), status.get('good')
        if event_bot != settings.bot_id:
            # NapCat may emit self_id=0 in offline heartbeats when QQ logs out;
            # never let a different valid bot id alter or clear health state.
            if not event_bot and online is False:
                with self._lock:
                    if self._state == 'connected':
                        self._status('connected', self._error, health_error='qq_offline')
            return
        if online is False:
            error = 'qq_offline'
        elif good is False:
            error = 'adapter_unhealthy'
        elif online is True or good is True:
            error = ''
        else:
            return  # Unknown or malformed state cannot clear a previous failure.
        woke = False
        with self._lock:
            if self._state == 'connected':
                was_offline = self._health_error == 'qq_offline'
                self._status('connected', self._error, health_error=error)
                woke = was_offline and not error
        if woke:
            if outgoing is not None:
                outgoing.set()
            if catchup_wake is not None:
                catchup_wake.set()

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
            asyncio.run(self._main(settings, store, transport, refresh_settings=True))
        except Exception:
            self._status('failed', 'configuration_or_storage')
        finally:
            with self._lock:
                self._loop = None
                self._async_stop = None
            if self._stop.is_set():
                self._status('stopped')

    async def _main(self, settings, store, transport: ChannelTransport, *, refresh_settings: bool = False,
                    auto_profile_groups: bool | None = None,
                    auto_catchup_private: bool | None = None) -> None:
        loop = asyncio.get_running_loop()
        stop, outgoing = asyncio.Event(), asyncio.Event()
        if auto_profile_groups is None:
            auto_profile_groups = refresh_settings
        if auto_catchup_private is None:
            auto_catchup_private = refresh_settings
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
        settings_ref = _LiveSettings(settings, loader=self._settings_loader,
                                     refresh=refresh_settings, router=router)
        from .proactive import OwnerProactive
        cancelled = threading.Event()
        def complete_chat(*args, **kwargs):
            from personai.services.model_access import get_model_service
            return get_model_service().complete_chat(*args, **kwargs)
        self._proactive = OwnerProactive(router, complete_chat=complete_chat,
            settings_loader=self._settings_loader, connection_id=self._healthy_connection_id,
            cancelled=lambda: cancelled.is_set() or self._stop.is_set(), busy=self._owner_busy)
        proactive = asyncio.create_task(self._share_loop())
        runner = asyncio.create_task(
            self._reconnect(
                settings, store, router, outgoing, transport,
                settings_ref=settings_ref,
                auto_profile_groups=auto_profile_groups,
                auto_catchup_private=auto_catchup_private,
            )
        )
        stopper = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait([runner, stopper, proactive], return_when=asyncio.FIRST_COMPLETED)
            for worker in (runner, proactive):
                if worker in done:
                    await worker
        finally:
            cancelled.set()
            proactive.cancel()
            runner.cancel()
            stopper.cancel()
            await asyncio.gather(runner, stopper, proactive, return_exceptions=True)
            self._proactive = None
            # Wait for any short dispatch already running on a worker to leave its
            # critical section. No model inference runs in router.handle itself.
            await _worker_call(router.close)

    async def _share_loop(self):
        while True:
            await _worker_call(self._proactive.tick)
            await asyncio.sleep(30)

    @staticmethod
    def _owner_busy(now):
        from datetime import datetime
        from personai.agent import sessions
        active, _ = sessions.pet_execution_status()
        if active:
            return True
        stamp = sessions.latest_local_user_message_at()
        return bool(stamp and now - datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() < 40 * 60)

    async def _reconnect(self, settings, store, router, outgoing, transport: ChannelTransport,
                         *, settings_ref: _LiveSettings | None = None,
                         auto_profile_groups: bool = False,
                         auto_catchup_private: bool = False) -> None:
        delay = 1
        while True:
            if settings_ref is not None:
                settings = settings_ref.sync(force=True)
            self._status('connecting')
            connected_at = asyncio.get_running_loop().time()
            opened = False
            stage, failure, exception_type = 'connect', '', ''
            received_code, sent_code = None, None
            socket = None
            try:
                async with transport.connect(settings.url, settings.token) as socket:
                    opened = True
                    stage = 'login'
                    inbox = asyncio.Queue(maxsize=128)
                    channel = transport.create_connection(socket, inbox)
                    reader = asyncio.create_task(channel.read())
                    workers = [reader]
                    aux_tasks: list[asyncio.Task] = []
                    try:
                        login = await channel.call('get_login_info', {})
                        login_uid = qq_id(login.get('user_id'))
                        if not login_uid:
                            raise _QQOfflineError('qq_not_logged_in')
                        if login_uid != settings.bot_id:
                            self._status('failed', 'bot_mismatch')
                            return
                        if settings_ref is not None:
                            settings = settings_ref.sync(force=True)
                        from .group_members import GroupMemberDirectory, bind_directory
                        from .group_history import GroupHistorySource, bind_history
                        from .emoji_sync import FavoriteEmojiSource, bind_favorites
                        from .interaction_tools import QQInteractionClient, bind_interactions
                        captioner = getattr(router, 'group_captioner', None)
                        loop = asyncio.get_running_loop()
                        directory = GroupMemberDirectory(channel, settings, loop)
                        favorites = FavoriteEmojiSource(channel, settings, loop)
                        history = GroupHistorySource(
                            channel, settings, loop,
                            store=store,
                            caption_lookup=(captioner.caption_for_message if captioner is not None else None),
                        )
                        interactions = QQInteractionClient(channel, settings, store, loop)
                        profile_wake = asyncio.Event()
                        catchup_wake = asyncio.Event()
                        forced_profile_groups: set[str] = set()

                        class _RosterChangeWake:
                            def __init__(self, initial_groups: tuple[str, ...], initial_peers: tuple[str, ...],
                                         bound_loop, bound_profile_wake, bound_catchup_wake) -> None:
                                self._groups = set(initial_groups)
                                self._peers = set(initial_peers)
                                self._loop = bound_loop
                                self._profile_wake = bound_profile_wake
                                self._catchup_wake = bound_catchup_wake

                            def update_settings(self, updated: QQSettings) -> None:
                                next_groups = set(updated.group_ids)
                                next_peers = set(updated.allowed_peers)
                                added_groups = next_groups - self._groups
                                added_peers = next_peers - self._peers
                                self._groups = next_groups
                                self._peers = next_peers
                                if added_groups:
                                    try:
                                        self._loop.call_soon_threadsafe(self._profile_wake.set)
                                    except RuntimeError:
                                        pass
                                if added_peers:
                                    try:
                                        self._loop.call_soon_threadsafe(self._catchup_wake.set)
                                    except RuntimeError:
                                        pass

                        if settings_ref is not None:
                            settings_ref.attach(
                                directory, history, interactions,
                                _RosterChangeWake(
                                    settings.group_ids, settings.allowed_peers,
                                    loop, profile_wake, catchup_wake,
                                ),
                            )
                        try:
                            with bind_directory(directory), bind_favorites(favorites), bind_history(history), bind_interactions(interactions):
                                channel.enable_events()
                                stage = 'active'
                                self._status('connected')
                                outgoing.set()
                                workers.extend([
                                    asyncio.create_task(self._consume(
                                        inbox, router, store, settings, channel, history,
                                        outgoing=outgoing, settings_ref=settings_ref,
                                        profile_wake=profile_wake,
                                        forced_profile_groups=forced_profile_groups,
                                        catchup_wake=catchup_wake,
                                    )),
                                    asyncio.create_task(self._send(
                                        channel, store, settings, outgoing,
                                        router=router, settings_ref=settings_ref,
                                    )),
                                ])
                                if auto_profile_groups and router is not None and getattr(router, 'social_store', None) is not None:
                                    aux_tasks.append(asyncio.create_task(self._profile_groups_loop(
                                        channel, router, settings,
                                        settings_ref=settings_ref,
                                        wake=profile_wake,
                                        forced_groups=forced_profile_groups,
                                    )))
                                if auto_catchup_private and router is not None:
                                    aux_tasks.append(asyncio.create_task(self._catchup_private_loop(
                                        channel, router, store, settings,
                                        settings_ref=settings_ref,
                                        wake=catchup_wake,
                                    )))
                                done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                                # Read failures carry the WebSocket close codes.
                                for task in workers:
                                    if task in done:
                                        await task
                        finally:
                            if settings_ref is not None:
                                settings_ref.detach()
                    finally:
                        for task in aux_tasks:
                            task.cancel()
                        for task in workers:
                            task.cancel()
                        await asyncio.gather(*workers, *aux_tasks, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                response = getattr(exc, 'response', None)
                status = getattr(response, 'status_code', None)
                if status in {401, 403, 300, 301, 302, 303, 307, 308}:
                    self._status('failed', 'authentication' if status in {401, 403} else 'redirect_refused')
                    return
                exception_type = type(exc).__name__
                received = getattr(exc, 'rcvd', None)
                sent = getattr(exc, 'sent', None)
                received_code, sent_code = getattr(received, 'code', None), getattr(sent, 'code', None)
                if isinstance(exc, _QQOfflineError):
                    failure = 'qq_offline'
                elif sent_code == 1011 and getattr(sent, 'reason', '') == 'keepalive ping timeout':
                    failure = 'heartbeat_timeout'
                elif 1009 in (received_code, sent_code):
                    failure = 'message_too_large'
                elif opened and isinstance(exc, TimeoutError):
                    failure = 'api_timeout'
            # Stable links restart with a short delay; repeated/flapping failures
            # back off (5s cap on loopback unreachable/offline so relogin reconnects fast).
            elapsed = asyncio.get_running_loop().time() - connected_at
            if elapsed > 60:
                delay = 1
            # Never reaching the WebSocket usually means the OneBot endpoint is
            # not running or the address/port is wrong, not a dropped session.
            failure = failure or ('connection_lost' if opened else 'unreachable')
            received_code = received_code or getattr(socket, 'close_code', None)
            _log.warning(
                'QQ 连接结束 阶段=%s 原因=%s 异常=%s 接收关闭码=%s 发送关闭码=%s 持续=%.1fs 重试等待=%ss',
                stage, failure, exception_type or 'none', received_code, sent_code, elapsed, delay,
            )
            self._status('reconnecting', failure)
            await asyncio.sleep(delay)
            max_delay = 5 if failure in ('unreachable', 'qq_offline') else 30
            delay = min(max_delay, delay * 2)

    async def _catchup_private_once(
        self,
        channel,
        router,
        store,
        settings: QQSettings,
        *,
        max_age_seconds: float = 7200.0,
    ) -> int:
        from .onebot_v11 import OneBotV11Error

        total_dispatched = 0
        for peer_id in tuple(settings.allowed_peers)[:20]:
            try:
                raw = await channel.call_any(
                    'get_friend_msg_history',
                    {'user_id': int(peer_id), 'count': 10},
                    timeout=6,
                )
            except asyncio.CancelledError:
                raise
            except (OneBotV11Error, Exception):  # noqa: BLE001
                continue
            candidates = _extract_unanswered_private_tail(
                raw, peer_id, settings, max_age_seconds=max_age_seconds,
            )
            if not candidates:
                continue
            if await _worker_call(store.queued_count, settings.bot_id, peer_id) >= 200:
                continue
            dispatched = 0
            for message in candidates:
                if await _worker_call(store.has_inbox, message.key):
                    continue
                if await _worker_call(store.has_sent_receipt, settings.bot_id, peer_id, message.message_id):
                    continue
                try:
                    if message.pending_image_files or message.forward_ids:
                        message = await self._resolve_media(channel, message)
                    if message.reply_id and not message.image_urls:
                        message = await self._resolve_reply_images(channel, message)
                    await _worker_call(router.handle, message)
                    dispatched += 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    _log.warning('QQ 重连补拉分发失败：%s', type(exc).__name__)
            if dispatched:
                tail = peer_id[-4:] if len(peer_id) >= 4 else peer_id
                _log.info('QQ 重连补拉：私聊尾号=%s 已补处理 %d 条离线未回消息', tail, dispatched)
                total_dispatched += dispatched
            await asyncio.sleep(0.1)
        return total_dispatched

    async def _catchup_private_loop(self, channel, router, store, settings, *, settings_ref=None,
                                    wake: asyncio.Event | None = None,
                                    settle_seconds: float = 1.2) -> None:
        while True:
            await asyncio.sleep(settle_seconds)
            if wake is not None:
                wake.clear()
            current = settings_ref.sync() if settings_ref is not None else settings
            if not self._is_qq_offline():
                try:
                    await self._catchup_private_once(channel, router, store, current)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    _log.warning('QQ 离线私聊补拉跳过：%s', type(exc).__name__)
            if wake is None:
                return
            await wake.wait()

    async def _profile_groups_loop(self, channel, router, settings, *, settings_ref=None,
                                   wake: asyncio.Event | None = None,
                                   forced_groups: set[str] | None = None) -> None:
        from .group_profile import sync_group_profile

        await asyncio.sleep(0.2)
        while True:
            if wake is not None:
                wake.clear()
            current = settings_ref.sync() if settings_ref is not None else settings
            if not self._is_qq_offline():
                for gid in tuple(current.group_ids):
                    force = bool(forced_groups is not None and gid in forced_groups)
                    if force:
                        forced_groups.discard(gid)
                    try:
                        await sync_group_profile(
                            channel, router.social_store, current.bot_id, gid, force=force,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        _log.warning('群 %s 画像自动同步跳过：%s', gid, type(exc).__name__)
                    await asyncio.sleep(0.2)
            if wake is None:
                await asyncio.sleep(21600)
            else:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=21600)
                except TimeoutError:
                    pass

    async def _consume(self, inbox, router, store, settings, channel=None, history=None,
                       *, outgoing=None, settings_ref: _LiveSettings | None = None,
                       profile_wake: asyncio.Event | None = None,
                       forced_profile_groups: set[str] | None = None,
                       catchup_wake: asyncio.Event | None = None):
        drop_log_at: dict[tuple[str, str], float] = {}
        while True:
            event = await inbox.get()
            if settings_ref is not None:
                settings = settings_ref.sync()
            if history is not None:
                history.observe(event)
            post_type = event.get('post_type')
            if post_type == 'meta_event':
                self._heartbeat(event, settings, outgoing=outgoing, catchup_wake=catchup_wake)
                continue
            if post_type == 'notice':
                await self._consume_notice(
                    event, router, settings,
                    profile_wake=profile_wake, forced_profile_groups=forced_profile_groups,
                )
                continue
            if post_type == 'message' and qq_id(event.get('self_id')) == settings.bot_id:
                self._clear_offline_health(outgoing, catchup_wake)
            if post_type == 'message' and settings.emoji_enabled:
                from .emoji_steal import extract_sticker_candidates
                candidates = extract_sticker_candidates(event, settings)
                if candidates:
                    self._stealer.steal_async(candidates)
            message = parse_private_message(event, settings) or parse_group_message(event, settings)
            if message is None:
                if post_type == 'message' and event.get('message_type') == 'private':
                    reason, tail = _private_drop_reason(event, settings)
                    now_mono = time.monotonic()
                    key = (reason, tail)
                    if now_mono - drop_log_at.get(key, 0.0) >= 60.0:
                        drop_log_at[key] = now_mono
                        _log.info(
                            'QQ 私聊消息未进入对话：原因=%s 发送方尾号=%s（当前好友白名单 %d 位）',
                            reason, tail, len(settings.friend_ids),
                        )
                    continue
                # 群消息未被 @ 但带图/卡片/转发：补全图片链接并缓存或记入旁听上下文。
                unaddressed = parse_group_message(event, settings, address_required=False)
                if unaddressed is not None:
                    if channel is not None and unaddressed.pending_image_files:
                        unaddressed = await self._resolve_media(channel, unaddressed, resolve_forwards=False)
                    if await _worker_call(router.add_group_context, unaddressed):
                        continue
                    if settings.group_chime_enabled and (unaddressed.text or unaddressed.image_urls):
                        await _worker_call(router.observe_unaddressed_group, unaddressed)
                    if unaddressed.image_urls:
                        await _worker_call(router.cache_group_images, unaddressed)
                        await _worker_call(router.observe_group_image, unaddressed, history)
                continue
            # Avoid unbounded offline response accumulation. A stop remains usable.
            if (message.text != '/停止' and
                    await _worker_call(store.queued_count, settings.bot_id, message.peer_id) >= 200):
                self._status('connected', 'reply_backlog')
                continue
            try:
                if (channel is not None and not message.text.startswith('/')
                        and (message.pending_image_files or message.forward_ids)):
                    message = await self._resolve_media(channel, message)
                if message.reply_id and not message.image_urls and not message.text.startswith('/'):
                    message = await self._resolve_reply_images(channel, message)
                await _worker_call(router.handle, message)
            except Exception as exc:
                _log.warning('QQ 消息处理或存储异常：%s', type(exc).__name__, exc_info=True)
                self._status('connected', 'storage_error')

    async def _consume_notice(self, event, router, settings, *,
                              profile_wake: asyncio.Event | None = None,
                              forced_profile_groups: set[str] | None = None):
        from .notices import (
            parse_bot_group_join_notice,
            parse_group_ban_notice,
            parse_group_join_notice,
            parse_poke_notice,
            parse_recall_notice,
        )
        try:
            bot_joined = parse_bot_group_join_notice(event, settings)
            if bot_joined is not None:
                if forced_profile_groups is not None:
                    forced_profile_groups.add(bot_joined.group_id)
                if profile_wake is not None:
                    profile_wake.set()
                _log.info('机器人加入新白名单群 %s，已触发群名与群公告画像分析', bot_joined.group_id)
                return
            ban = parse_group_ban_notice(event, settings)
            if ban is not None:
                await _worker_call(router.handle_group_ban, ban)
                return
            poke = parse_poke_notice(event, settings)
            if poke is not None:
                await _worker_call(router.handle_poke, poke)
                return
            recall = parse_recall_notice(event, settings)
            if recall is not None:
                await _worker_call(router.handle_recall_notice, recall)
                return
            if settings.group_chime_enabled:
                joined = parse_group_join_notice(event, settings)
                if joined is not None:
                    await _worker_call(router.handle_group_join, joined)
                    return
        except Exception:  # noqa: BLE001
            _log.warning('QQ 通知事件处理异常', exc_info=True)

    @staticmethod
    async def _resolve_media(channel, message, *, resolve_forwards: bool = True):
        from .onebot_v11 import OneBotV11Error

        resolved_urls: list[str] = []
        for file_ref in message.pending_image_files:
            try:
                info = await channel.call('get_image', {'file': file_ref}, timeout=4)
                candidate = (info or {}).get('url') or (info or {}).get('https')
                if isinstance(candidate, str) and candidate.startswith(('http://', 'https://')):
                    resolved_urls.append(candidate)
            except Exception as exc:  # noqa: BLE001
                _log.warning('QQ 图片句柄补全失败：%s', type(exc).__name__)

        forward_blocks: list[str] = []
        if resolve_forwards:
            for fid in message.forward_ids:
                raw = None
                try:
                    raw = await channel.call_any('get_forward_msg', {'id': fid}, timeout=5)
                except OneBotV11Error as exc:
                    if exc.code == 'action_failed':
                        try:
                            raw = await channel.call_any('get_forward_msg', {'message_id': fid}, timeout=5)
                        except Exception:  # noqa: BLE001
                            raw = None
                except Exception as exc:  # noqa: BLE001
                    _log.warning('QQ 合并转发读取失败：%s', type(exc).__name__)
                block = format_forward_payload(raw)
                if block:
                    forward_blocks.append(block)

        return with_resolved_media(
            message,
            resolved_image_urls=tuple(resolved_urls),
            forward_blocks=forward_blocks,
        )

    @staticmethod
    async def _resolve_reply_images(channel, message):
        try:
            quoted = await channel.call('get_msg', {'message_id': int(message.reply_id)}, timeout=5)
        except Exception as exc:
            _log.warning('QQ 引用消息读取失败：%s', type(exc).__name__)
            return replace(message, image_error='未能读取你引用的消息，请将图片和问题一起重新发送。')
        return with_quoted_images(message, quoted)

    @staticmethod
    def _is_group_mute_error(exc: BaseException) -> bool:
        from .onebot_v11 import OneBotV11Error
        if not isinstance(exc, OneBotV11Error):
            return False
        text = f'{exc.code} {exc.detail}'.lower()
        if any(
            token in text
            for token in ('禁言', 'shut up', 'shutup', 'mute', 'banned', '没有发言权限', '全体禁言')
        ):
            return True
        # NapCat / NTQQ returns `EventChecker Failed: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg ...`
        # with retcode 1200 when a group send is silently blocked by group mute or kick.
        return exc.retcode == 1200 and 'sendmsg' in text and 'eventchecker failed' in text

    @staticmethod
    async def _probe_group_mute_seconds(channel, bot_id: str, group_id: str) -> tuple[float, str]:
        import time as _time
        try:
            info = await channel.call(
                'get_group_member_info',
                {'group_id': int(group_id), 'user_id': int(bot_id), 'no_cache': True},
                timeout=4,
            )
            shut_until = float((info or {}).get('shut_up_timestamp') or 0)
            remaining = shut_until - _time.time()
            if remaining > 30:
                return remaining, '群内禁言中（已向 NapCat 核实到期时间）'
        except Exception:  # noqa: BLE001
            pass
        return 1800.0, '群消息被 NTQQ 拦截（疑似禁言/全员禁言）'

    # Outbound group anti-spam gate (modeled after dsh-qfish replyBudgetPerMin + onebotGroupSendCd):
    _GROUP_REPLY_BUDGET_PER_MIN = 6
    _GROUP_MIN_SEND_GAP_S = 1.5

    async def _send(self, channel, store, settings, outgoing, *, router=None,
                    settings_ref: _LiveSettings | None = None):
        import time as _time
        from collections import defaultdict, deque
        group_send_times: dict[str, deque[float]] = defaultdict(deque)
        group_last_send: dict[str, float] = {}
        while True:
            outgoing.clear()
            if settings_ref is not None:
                settings = settings_ref.sync()
            if self._is_qq_offline():
                # While NapCat reports QQ offline, keep replies pending in the
                # durable outbox instead of burning them as uncertain.
                try:
                    await asyncio.wait_for(outgoing.wait(), timeout=1.0)
                except TimeoutError:
                    pass
                continue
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
            if settings_ref is not None:
                settings = settings_ref.sync()
            peer_id = str(row['peer'])
            allowed = (peer_id.split(':', 1)[1] in settings.group_ids if peer_id.startswith('group:')
                       else peer_id in settings.allowed_peers)
            if not allowed:
                if row.get('kind') == 'emoji':
                    await _worker_call(store.delivery, row['seq'], 'revoked', '当前会话已撤销 QQ 接入权限。')
                else:
                    await _worker_call(store.delivery, row['seq'], 'revoked')
                continue
            if peer_id.startswith('group:'):
                gid = peer_id.split(':', 1)[1]
                if router is not None and await _worker_call(router.is_group_muted, gid):
                    await _worker_call(store.delivery, row['seq'], 'revoked', '当前在该群被禁言，已取消发送。')
                    continue
                now_mono = _time.monotonic()
                window = group_send_times[gid]
                while window and now_mono - window[0] >= 60.0:
                    window.popleft()
                if len(window) >= self._GROUP_REPLY_BUDGET_PER_MIN:
                    await _worker_call(store.delivery, row['seq'], 'revoked', '本群 1 分钟内发言已达防刷屏上限，已自动跳过。')
                    _log.warning('群 %s 触发每分钟回复预算上限（%d 条/分），已拦截多余发言防刷屏',
                                 gid, self._GROUP_REPLY_BUDGET_PER_MIN)
                    continue
                gap_wait = (group_last_send.get(gid, 0.0) + self._GROUP_MIN_SEND_GAP_S) - now_mono
                if gap_wait > 0:
                    await asyncio.sleep(gap_wait)
            kind = row.get('kind', 'text')
            if kind == 'emoji':
                try:
                    from .emoji_delivery import prepare
                    current = await _worker_call(
                        lambda: self._settings_loader(with_token=False))
                    segments = await _worker_call(prepare, row, current)
                except (ValueError, OSError) as exc:
                    detail = str(exc) if isinstance(exc, ValueError) else '表情文件暂时无法读取。'
                    await _worker_call(store.delivery, row['seq'], 'revoked', detail)
                    continue
            elif kind == 'proactive':
                try:
                    permitted = self._proactive is not None and await _worker_call(self._proactive.allow_delivery, row)
                except Exception:
                    permitted = False
                if not permitted:
                    await _worker_call(store.delivery, row['seq'], 'revoked')
                    continue
                segments = [{'type': 'text', 'data': {'text': row['content']}}]
            elif kind == 'text':
                try:
                    import json as _json
                    meta = _json.loads(str(row.get('payload') or '{}'))
                    if isinstance(meta, dict) and int(meta.get('splitIndex') or 0) >= 1:
                        from .pacing import typing_delay_seconds
                        await asyncio.sleep(typing_delay_seconds(str(row.get('content') or '')))
                except (ValueError, TypeError):
                    pass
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
            except BaseException as exc:
                from .onebot_v11 import OneBotV11Error
                if peer_id.startswith('group:') and self._is_group_mute_error(exc):
                    gid = peer_id.split(':', 1)[1]
                    seconds, reason = await self._probe_group_mute_seconds(channel, settings.bot_id, gid)
                    if router is not None:
                        await _worker_call(router.set_group_muted, gid, seconds, reason)
                    else:
                        import time as _time
                        await _worker_call(store.set_group_mute, settings.bot_id, gid, _time.time() + seconds, reason)
                    await _worker_call(store.delivery, row['seq'], 'revoked', '当前在该群被禁言，已自动暂停发言。')
                    _log.warning('群 %s 发送被拒（%s），已自动静音约 %d 分钟且保持连接',
                                 gid, reason, max(1, int(seconds // 60)))
                    continue
                if isinstance(exc, OneBotV11Error) and exc.code == 'napcat_network_zombie':
                    _log.warning('QQ 发送失败：NapCat 底层 QQ 连接假死（1006514 网络连接异常），需重启 napcat 容器')
                    await _worker_call(
                        store.delivery, row['seq'], 'uncertain',
                        'NapCat 底层假死（1006514 网络连接异常），请重启 napcat 容器。',
                    )
                    self._status('connected', 'napcat_network_zombie')
                else:
                    if isinstance(exc, OneBotV11Error):
                        _log.warning(
                            'QQ 发送被接入端拒绝：code=%s retcode=%s detail=%s',
                            exc.code, exc.retcode, exc.detail or 'none',
                        )
                    if kind == 'emoji':
                        await _worker_call(store.delivery, row['seq'], 'uncertain', 'QQ 发送回执未确认，请先查看 QQ，避免重复发送。')
                    else:
                        await _worker_call(store.delivery, row['seq'], 'uncertain')
                    self._status('connected', 'delivery_unconfirmed')
                raise
            else:
                # Keep the QQ receipt id for every message: an owner's reply that
                # quotes an approval message is matched by it (decision 0012).
                if peer_id.startswith('group:'):
                    gid = peer_id.split(':', 1)[1]
                    sent_now = _time.monotonic()
                    group_send_times[gid].append(sent_now)
                    group_last_send[gid] = sent_now
                await _worker_call(store.delivery, row['seq'], 'sent', '', str(result['message_id']))
                if not peer_id.startswith('group:'):
                    from .group_history import current_history_source
                    src = current_history_source(settings.bot_id)
                    if src is not None:
                        sent_text = '[表情]' if kind == 'emoji' else str(row.get('content') or '')
                        src.record_private_sent(peer_id, sent_text, str(result['message_id']))
                if kind == 'proactive':
                    _log.info('QQ 主动分享已收到发送回执')
            await asyncio.sleep(0.5)
