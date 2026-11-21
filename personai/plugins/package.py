"""Bounded, non-executing package inspection for PersonAI MCP plugins."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from urllib.parse import urlsplit
import zipfile
from pathlib import Path, PurePosixPath

MAX_FILES = 256
MAX_FILE_BYTES = 2_000_000
MAX_PACKAGE_BYTES = 10_000_000
ID_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")
_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)", re.I)


class PluginError(RuntimeError):
    pass


def safe_relative(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 180:
        raise PluginError("插件文件路径为空或过长。")
    path = PurePosixPath(value)
    parts = value.split("/")
    if (path.is_absolute() or any(p in {"", ".", ".."} for p in parts)
            or any(any(c in p for c in '\\:<>"|?*') or p.endswith((" ", "."))
                   or any(ord(c) < 32 for c in p) or _RESERVED.match(p) for p in parts)):
        raise PluginError("插件包含不安全的相对路径。")
    return value


def reject_link(path: Path) -> None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise PluginError("插件目录不支持符号链接、联接或重解析点。")


_LOCAL_HTTP_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HTTP_TRANSPORTS = frozenset({"streamable-http", "sse"})


def validate_http_url(url: str) -> str:
    """Validate a remote MCP URL: HTTPS, or explicit loopback HTTP for local dev."""
    if not isinstance(url, str) or not url.strip() or len(url) > 2000:
        raise PluginError("远程 MCP 地址为空或过长。")
    if any(ord(ch) < 32 or ch in "\r\n" for ch in url):
        raise PluginError("远程 MCP 地址包含非法控制字符。")
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host or parsed.username or parsed.password:
        raise PluginError("远程 MCP 地址无效或包含内嵌凭据。")
    if scheme == "https":
        return url.strip()
    if scheme == "http" and host in _LOCAL_HTTP_HOSTS:
        return url.strip()
    raise PluginError("远程 MCP 地址必须使用 HTTPS（仅本机开发地址允许 HTTP）。")


def _validate_keep_alive(runtime: dict) -> None:
    if "keepAlive" in runtime and type(runtime["keepAlive"]) is not bool:
        raise PluginError("keepAlive 必须是布尔值。")


def manifest_from(files: dict[str, bytes]) -> dict:
    try:
        raw = files["plugin.json"]
        if len(raw) > 16_000:
            raise ValueError("manifest too large")
        manifest = json.loads(raw.decode("utf-8"))
    except (KeyError, ValueError, UnicodeError) as exc:
        raise PluginError("根目录需要有效的 plugin.json 清单。") from exc
    required = {"schemaVersion", "id", "name", "version", "description", "runtime", "permissions"}
    if not isinstance(manifest, dict) or set(manifest) != required:
        raise PluginError("插件清单字段不符合版本 1 规范。")
    if type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != 1:
        raise PluginError("不支持的插件清单版本。")
    if not isinstance(manifest["id"], str) or not ID_RE.fullmatch(manifest["id"]):
        raise PluginError("插件 ID 只能使用小写字母、数字和连字符，最多 24 字符。")
    for field, limit in (("name", 80), ("version", 40), ("description", 1000)):
        value = manifest[field]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise PluginError(f"插件 {field} 为空或过长。")
    runtime = manifest["runtime"]
    if not isinstance(runtime, dict):
        raise PluginError("runtime 必须是对象。")
    kind = runtime.get("kind")
    if kind == "python-stdio":
        keys = set(runtime)
        if not {"kind", "entry"}.issubset(keys) or not keys.issubset({"kind", "entry", "keepAlive"}):
            raise PluginError("python-stdio 运行时只接受 kind、entry 和可选 keepAlive 字段。")
        _validate_keep_alive(runtime)
        entry = safe_relative(runtime["entry"])
        if not entry.endswith(".py") or entry not in files:
            raise PluginError("清单指定的 Python 入口不存在。")
    elif kind == "command-stdio":
        # 外部命令型 MCP（npx/uvx/自带 exe）。包里不放可执行文件，
        # 只声明命令与参数；运行时由用户选择信任。
        keys = set(runtime)
        if (not {"kind", "command", "args", "env"}.issubset(keys)
                or not keys.issubset({"kind", "command", "args", "env", "keepAlive"})):
            raise PluginError("command-stdio 运行时需要 kind/command/args/env 及可选 keepAlive 字段。")
        _validate_keep_alive(runtime)
        command = runtime["command"]
        if (not isinstance(command, str) or not command.strip()
                or len(command) > 200 or any(c in command for c in "\\/:*?\"<>|")):
            raise PluginError("command 必须是 1-200 字符的可执行文件名，不含路径分隔符。")
        args = runtime["args"]
        # 单项 4000：容纳 npx 包名带版本、内联小脚本；总清单仍限 16KB。
        if (not isinstance(args, list) or len(args) > 32
                or any(not isinstance(a, str) or len(a) > 4000 for a in args)):
            raise PluginError("args 应为至多 32 项、每项至多 4000 字符的参数。")
        env = runtime["env"]
        if (not isinstance(env, dict) or len(env) > 8
                or any(not isinstance(k, str) or not k or len(k) > 64
                       or not isinstance(v, str) or len(v) > 500 for k, v in env.items())):
            raise PluginError("env 应为至多 8 项的字符串环境变量表。")
    elif kind == "http":
        keys = set(runtime)
        if not {"kind", "url"}.issubset(keys) or not keys.issubset({"kind", "url", "headers", "transport"}):
            raise PluginError("http 运行时需要 kind/url，以及可选 headers/transport 字段。")
        validate_http_url(runtime["url"])
        transport = runtime.get("transport", "streamable-http")
        if not isinstance(transport, str) or transport not in _HTTP_TRANSPORTS:
            raise PluginError("http 运行时的 transport 仅支持 streamable-http 或 sse。")
        headers = runtime.get("headers", {})
        if (not isinstance(headers, dict) or len(headers) > 8
                or any(not isinstance(k, str) or not k.strip() or len(k) > 64
                       or any(ch in k for ch in "\r\n:")
                       or not isinstance(v, str) or len(v) > 2000
                       or any(ch in v for ch in "\r\n")
                       for k, v in headers.items())):
            raise PluginError("headers 应为至多 8 项有效 HTTP 请求头。")
    else:
        raise PluginError("仅支持 python-stdio、command-stdio 或 http MCP 插件。")
    permissions = manifest["permissions"]
    if (not isinstance(permissions, list) or len(permissions) > 8
            or any(not isinstance(p, str) or not p.strip() or len(p) > 200 for p in permissions)):
        raise PluginError("permissions 应为至多 8 项权限用途说明。")
    return manifest


def inspect_package(source: Path) -> tuple[dict, dict[str, bytes], str]:
    """Read a folder or root-manifest ZIP; no imports, setup scripts or pip."""
    source = Path(source).absolute()
    reject_link(source)
    files: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0

    def add(name: str, size: int, read) -> None:
        nonlocal total
        safe_relative(name)
        key = name.casefold()
        if key in seen or len(files) >= MAX_FILES:
            raise PluginError("插件包含重名文件或文件数量超过限制。")
        if size < 0 or size > MAX_FILE_BYTES or total + size > MAX_PACKAGE_BYTES:
            raise PluginError("插件包过大（单文件 2 MB，总计 10 MB）。")
        data = read()
        if len(data) != size:
            raise PluginError("读取时插件文件发生变化。")
        total += size
        seen.add(key)
        files[name] = data

    if source.is_dir():
        entries = 0
        for root, dirs, names in os.walk(source, followlinks=False):
            entries += len(dirs) + len(names)
            if entries > MAX_FILES * 2:
                raise PluginError("插件目录条目过多。")
            for name in dirs + names:
                path = Path(root) / name
                reject_link(path)
                safe_relative(path.relative_to(source).as_posix())
            for name in names:
                path = Path(root) / name
                if not path.is_file():
                    raise PluginError("插件只允许普通文件。")
                size = path.stat().st_size
                def read_file(p=path):
                    with p.open("rb") as handle:
                        return handle.read(MAX_FILE_BYTES + 1)
                add(path.relative_to(source).as_posix(), size, read_file)
    elif source.is_file() and source.suffix.lower() == ".zip":
        if source.stat().st_size > MAX_PACKAGE_BYTES:
            raise PluginError("ZIP 文件过大。")
        try:
            with zipfile.ZipFile(source) as archive:
                infos = archive.infolist()
                if len(infos) > MAX_FILES * 2:
                    raise PluginError("ZIP 条目过多。")
                for info in infos:
                    name = safe_relative(info.filename.rstrip("/") if info.is_dir() else info.filename)
                    mode = info.external_attr >> 16
                    if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                        raise PluginError("ZIP 不允许链接或特殊文件。")
                    if info.flag_bits & 1:
                        raise PluginError("不支持加密 ZIP。")
                    if not info.is_dir():
                        def read_zip(item=info):
                            with archive.open(item) as handle:
                                return handle.read(MAX_FILE_BYTES + 1)
                        add(name, info.file_size, read_zip)
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            if isinstance(exc, PluginError):
                raise
            raise PluginError("无法读取插件 ZIP。") from exc
    else:
        raise PluginError("请选择插件文件夹或 ZIP 文件。")
    # Prevent file-vs-directory collisions (including Windows case folding).
    for name in files:
        if any(str(p).casefold() in seen for p in PurePosixPath(name).parents if str(p) != "."):
            raise PluginError("插件文件与目录重名。")
    manifest = manifest_from(files)
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(files[name]).digest())
    return manifest, files, digest.hexdigest()
