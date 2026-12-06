"""OneBot v11 positive-WebSocket client transport."""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Callable

from personai.channels.transports.protocol import ChannelTransport


class OneBotV11Error(RuntimeError):
    def __init__(self, code: str, *, retcode: int | None = None, detail: str = ''):
        super().__init__(code)
        self.code = code
        self.retcode = retcode
        self.detail = str(detail or '')[:160]


def local_connector():
    from websockets.asyncio.client import connect
    import websockets

    if int(websockets.__version__.split('.')[0]) < 15:
        raise ImportError('websockets >= 15 required')

    class LocalConnect(connect):
        def process_redirect(self, exc):
            return exc

    return LocalConnect


class OneBotV11Transport(ChannelTransport):
    def __init__(self, *, connector_factory: Callable[..., Any] | None = None):
        self._connector_factory = connector_factory
        self._logger = logging.Logger('personai.qq.transport', level=logging.CRITICAL + 1)

    def prepare(self) -> None:
        if self._connector_factory is None:
            self._connector_factory = local_connector()

    def connect(self, url: str, token: str):
        if self._connector_factory is None:
            self.prepare()
        return self._connector_factory(
            url,
            additional_headers={'Authorization': 'Bearer ' + token},
            proxy=None,
            open_timeout=8,
            close_timeout=2,
            ping_interval=20,
            ping_timeout=20,
            # Member-list responses can exceed a normal event's 64 KiB. Keep
            # a finite frame limit while allowing ordinary large group rosters.
            max_size=2 * 1024 * 1024,
            max_queue=16,
            logger=self._logger,
        )

    def create_connection(
        self, socket: Any, inbox: asyncio.Queue[dict[str, Any]],
    ) -> OneBotV11Connection:
        return OneBotV11Connection(socket, inbox)


class OneBotV11Connection:
    def __init__(self, socket: Any, inbox: asyncio.Queue[dict[str, Any]]):
        self.socket, self.inbox = socket, inbox
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events_enabled = False

    def enable_events(self) -> None:
        self._events_enabled = True

    async def call(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> dict[str, Any]:
        data = await self._call_data(action, params, timeout=timeout)
        return data if isinstance(data, dict) else {}

    async def call_list(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> list:
        data = await self._call_data(action, params, timeout=timeout)
        if not isinstance(data, list):
            raise OneBotV11Error('invalid_list_response')
        return data

    async def call_any(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> Any:
        return await self._call_data(action, params, timeout=timeout)

    async def _call_data(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> Any:
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[echo] = future
        try:
            await self.socket.send(json.dumps(
                {'action': action, 'params': params, 'echo': echo}, ensure_ascii=False,
            ))
            response = await asyncio.wait_for(future, timeout)
            if response.get('status') != 'ok' or response.get('retcode') != 0:
                raw_ret = response.get('retcode')
                retcode = int(raw_ret) if isinstance(raw_ret, int) else None
                raw_detail = str(response.get('wording') or response.get('message') or '').strip()
                if '1006514' in raw_detail or '网络连接异常' in raw_detail:
                    raise OneBotV11Error('napcat_network_zombie', retcode=retcode, detail='1006514 网络连接异常')
                # Keep only short diagnostic codes/text without echoing arbitrary chat URLs or secrets.
                safe_detail = raw_detail.splitlines()[0][:120] if raw_detail else ''
                raise OneBotV11Error('action_failed', retcode=retcode, detail=safe_detail)
            return response.get('data')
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
                if self._events_enabled:
                    try:
                        self.inbox.put_nowait(event)
                    except asyncio.QueueFull:
                        pass
        finally:
            self._events_enabled = False
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(OneBotV11Error('disconnected'))
