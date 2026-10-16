"""Deterministic, idempotent application shutdown."""

from __future__ import annotations

from collections.abc import Callable

from personai.common.log import get_logger

_log = get_logger("lifecycle")


class ApplicationLifecycle:
    """Run registered stoppers once, in registration order."""

    def __init__(self) -> None:
        self._stoppers: list[tuple[str, Callable[[], object]]] = []
        self._did_shutdown = False

    def add(self, name: str, stopper: Callable[[], object]) -> None:
        if self._did_shutdown:
            raise RuntimeError("Cannot register services after shutdown.")
        self._stoppers.append((str(name), stopper))

    def shutdown(self) -> None:
        if self._did_shutdown:
            return
        self._did_shutdown = True
        for name, stopper in self._stoppers:
            try:
                stopper()
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "停止 %s 失败（继续关闭）: %s",
                    name,
                    type(exc).__name__,
                )

    @property
    def did_shutdown(self) -> bool:
        return self._did_shutdown
