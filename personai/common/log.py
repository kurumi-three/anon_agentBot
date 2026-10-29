"""统一日志:控制台 + .personai/logs/personai.common.log(轮转)。

用法:
    from .log import get_logger
    log = get_logger("provider")
    log.warning("读配置失败,回退 env: %s", e)

桌面应用用户不看控制台,文件日志是打包后诊断问题的唯一线索;
控制台输出保留给开发期。首次 get_logger 时惰性初始化 handler。
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from personai.config import get_personai_dir

_ROOT_NAME = "personai"
_initialized = False


def _init_root() -> None:
    global _initialized
    root = logging.getLogger(_ROOT_NAME)
    if not _initialized:
        _initialized = True

        root.setLevel(logging.DEBUG)
        root.propagate = False
        fmt = logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] %(message)s", datefmt="%m-%d %H:%M:%S"
        )

        console = logging.StreamHandler()
        console.setLevel(logging.INFO)
        console.setFormatter(fmt)
        root.addHandler(console)

    # 文件 handler 允许被 close_file_handlers() 关掉后重建（Windows 上数据目录
    # 被删前必须先松开句柄，测试切 PERSONAI_DATA_DIR 就是这种情况）。
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return

    # 文件日志失败(只读盘、权限等)不应阻止应用启动,降级为仅控制台
    try:
        log_dir = get_personai_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "personai.common.log",
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(name)s] %(message)s", datefmt="%m-%d %H:%M:%S"
            )
        )
        root.addHandler(file_handler)
    except OSError as e:
        root.warning("文件日志初始化失败,仅输出到控制台: %s", e)


def close_file_handlers() -> None:
    """松开文件日志句柄（之后靠下一次 get_logger 按当前数据目录重建）。

    Windows 上打开的句柄会阻止删除/重命名目录，所以删数据目录（或测试
    切 PERSONAI_DATA_DIR）之前要先调它，否则会撞 WinError 32。

    注意：它只关不重开。重建发生在下一次 `get_logger()`，所以模块都已
    导入的进程里关掉后不会再写文件日志——留给测试收尾用，业务代码别调。
    """
    root = logging.getLogger(_ROOT_NAME)
    for handler in list(root.handlers):
        if isinstance(handler, RotatingFileHandler):
            root.removeHandler(handler)
            handler.close()


def get_logger(name: str = "") -> logging.Logger:
    """取带 personai 前缀的 logger;name 对应原 print 里的 [标签]。"""
    _init_root()
    return logging.getLogger(f"{_ROOT_NAME}.{name}" if name else _ROOT_NAME)
