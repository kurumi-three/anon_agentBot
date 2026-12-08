"""Contracts between conversation channels and their network transports."""
from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol


class ChannelConnection(Protocol):
    async def call(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> dict[str, Any]: ...

    async def call_list(self, action: str, params: dict[str, Any], *, timeout: float = 10) -> list: ...

    async def read(self) -> None: ...

    def enable_events(self) -> None: ...


class ChannelTransport(Protocol):
    def prepare(self) -> None: ...

    def connect(self, url: str, token: str) -> AbstractAsyncContextManager[Any]: ...

    def create_connection(
        self, socket: Any, inbox: asyncio.Queue[dict[str, Any]],
    ) -> ChannelConnection: ...
