"""Bounded, non-executing package inspection for PersonAI MCP plugins."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from urllib.parse import urlsplit
import zipfile
from pathlib import Path, PurePosixPath

MAX_FILES = 256
MAX_FILE_BYTES = 2_000_000
MAX_PACKAGE_BYTES = 10_000_000
MAX_CONFIG_FIELDS = 12
MAX_CONFIG_CHOICES = 20
MAX_SKILL_FILES = 4
MAX_SKILL_BYTES = 32_000
MAX_SKILL_KEYWORDS = 24
EVENT_TYPES = frozenset({"agent.runtime.started", "agent.runtime.finished"})
EVENT_CAPABILITY = "org.personai/events-v1"
ID_RE = re.compile(r"[a-z][a-z0-9-]{0,23}")
CONFIG_KEY_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,39}")
ENV_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
HEADER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
CONFIG_FIELD_TYPES = frozenset({"string", "secret", "boolean", "number", "select"})
_CONFIG_FIELD_KEYS = frozenset({"key", "label", "type", "default", "required", "hint", "choices", "env", "header"})
_SKILL_KEYS = frozenset({"keywords", "files"})
_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)", re.I)
RESERVED_ENV_NAMES = frozenset({
    "PATH", "PATHEXT", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONIOENCODING",
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMDATA", "HOMEDRIVE", "HOMEPATH",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "IFS", "ENV", "BASH_ENV",
})
_RESERVED_ENV_PREFIXES = ("PERSONAI_", "DYLD_", "PYTHON")
_RESERVED_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "connection", "mcp-session-id"})


def is_reserved_env_name(name: str) -> bool:
    upper = str(name or "").strip().upper()
    if not upper:
        return True
    if upper in RESERVED_ENV_NAMES:
        return True
    return any(upper.startswith(prefix) for prefix in _RESERVED_ENV_PREFIXES)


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


LOCAL_HTTP_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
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
    if scheme == "http" and host in LOCAL_HTTP_HOSTS:
        return url.strip()
    raise PluginError("远程 MCP 地址必须使用 HTTPS（仅本机开发地址允许 HTTP）。")


def _validate_keep_alive(runtime: dict) -> None:
    if "keepAlive" in runtime and type(runtime["keepAlive"]) is not bool:
        raise PluginError("keepAlive 必须是布尔值。")


def finite_config_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_config_schema(raw: object, *, runtime_kind: str) -> list[dict]:
    """Validate optional ``configSchema`` declarations in ``plugin.json`` (ADR 0029)."""
    if not isinstance(raw, list) or len(raw) > MAX_CONFIG_FIELDS:
        raise PluginError(f"configSchema 必须是至多 {MAX_CONFIG_FIELDS} 项的配置字段数组。")
    seen_keys: set[str] = set()
    seen_envs: set[str] = set()
    seen_headers: set[str] = set()
    fields: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            raise PluginError("configSchema 字段项必须是对象。")
        keys = set(item)
        if not {"key", "label", "type"}.issubset(keys) or not keys.issubset(_CONFIG_FIELD_KEYS):
            raise PluginError("configSchema 字段包含不支持的属性或缺少 key/label/type。")
        key = item["key"]
        if not isinstance(key, str) or not CONFIG_KEY_RE.fullmatch(key) or key in seen_keys:
            raise PluginError("configSchema 的 key 格式无效或存在重复。")
        seen_keys.add(key)
        label = item["label"]
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            raise PluginError(f"配置项「{key}」的 label 为空或过长。")
        field_type = item["type"]
        if not isinstance(field_type, str) or field_type not in CONFIG_FIELD_TYPES:
            raise PluginError(f"配置项「{key}」的类型不受支持。")
        if "required" in item and type(item["required"]) is not bool:
            raise PluginError(f"配置项「{key}」的 required 必须是布尔值。")
        if "hint" in item and (not isinstance(item["hint"], str) or len(item["hint"]) > 300):
            raise PluginError(f"配置项「{key}」的 hint 必须是至多 300 字符的字符串。")
        choice_ids: list[str] = []
        if field_type == "select":
            raw_choices = item.get("choices")
            if not isinstance(raw_choices, list) or not raw_choices or len(raw_choices) > MAX_CONFIG_CHOICES:
                raise PluginError(f"配置项「{key}」的 select 类型必须提供 1-{MAX_CONFIG_CHOICES} 个选项。")
            for choice in raw_choices:
                if isinstance(choice, str):
                    cid, clabel = choice, choice
                elif isinstance(choice, dict) and set(choice) == {"id", "label"}:
                    cid, clabel = choice["id"], choice["label"]
                else:
                    raise PluginError(f"配置项「{key}」的 choices 选项格式无效。")
                if (not isinstance(cid, str) or not cid.strip() or len(cid) > 80
                        or not isinstance(clabel, str) or not clabel.strip() or len(clabel) > 80
                        or cid in choice_ids):
                    raise PluginError(f"配置项「{key}」的 choices 选项无效或重复。")
                choice_ids.append(cid)
        elif "choices" in item:
            raise PluginError(f"配置项「{key}」只有 select 类型允许声明 choices。")
        if "default" in item:
            default = item["default"]
            if field_type == "secret":
                if default != "":
                    raise PluginError(f"敏感配置项「{key}」不允许在清单中设置非空默认值。")
            elif field_type == "string":
                if not isinstance(default, str) or len(default) > 2000:
                    raise PluginError(f"配置项「{key}」的默认字符串无效。")
            elif field_type == "boolean":
                if type(default) is not bool:
                    raise PluginError(f"配置项「{key}」的默认值必须是布尔值。")
            elif field_type == "number":
                if not finite_config_number(default):
                    raise PluginError(f"配置项「{key}」的默认值必须是有限数字。")
            elif field_type == "select":
                if not isinstance(default, str) or default not in choice_ids:
                    raise PluginError(f"配置项「{key}」的默认值必须位于 choices 中。")
        if "env" in item:
            if runtime_kind not in ("python-stdio", "command-stdio"):
                raise PluginError(f"配置项「{key}」的 env 绑定仅支持 stdio 插件。")
            env_name = item["env"]
            if not isinstance(env_name, str) or not ENV_NAME_RE.fullmatch(env_name):
                raise PluginError(f"配置项「{key}」的环境变量名无效。")
            if is_reserved_env_name(env_name):
                raise PluginError(f"配置项「{key}」不允许覆盖系统保留环境变量 {env_name}。")
            if env_name in seen_envs:
                raise PluginError(f"环境变量名 {env_name} 在 configSchema 中重复。")
            seen_envs.add(env_name)
        if "header" in item:
            if runtime_kind != "http":
                raise PluginError(f"配置项「{key}」的 header 绑定仅支持 http 插件。")
            header_name = item["header"]
            if (not isinstance(header_name, str) or not HEADER_NAME_RE.fullmatch(header_name)
                    or header_name.lower() in _RESERVED_HEADERS):
                raise PluginError(f"配置项「{key}」的 HTTP 请求头名称无效或为保留头。")
            lowered = header_name.lower()
            if lowered in seen_headers:
                raise PluginError(f"HTTP 请求头 {header_name} 在 configSchema 中重复。")
            seen_headers.add(lowered)
        fields.append(item)
    return fields


def _validate_skill_bytes(rel: str, content: bytes) -> None:
    if len(content) > MAX_SKILL_BYTES:
        raise PluginError(f"Skill 文档「{rel}」超过 {MAX_SKILL_BYTES} 字节限制。")
    try:
        content.decode("utf-8")
    except UnicodeError as exc:
        raise PluginError(f"Skill 文档「{rel}」必须是有效的 UTF-8 文本。") from exc


def validate_skills(raw: object, files: dict[str, bytes]) -> dict:
    """Validate optional ``skills`` declarations in ``plugin.json`` (ADR 0029 M3)."""
    if not isinstance(raw, dict) or not raw or not set(raw).issubset(_SKILL_KEYS):
        raise PluginError("skills 必须是包含 keywords 和/或 files 的非空对象。")
    if "keywords" in raw:
        keywords = raw["keywords"]
        if (not isinstance(keywords, list) or len(keywords) > MAX_SKILL_KEYWORDS
                or any(not isinstance(k, str) or not k.strip() or len(k) > 60 for k in keywords)):
            raise PluginError(f"skills.keywords 应为至多 {MAX_SKILL_KEYWORDS} 项非空关键词（每项至多 60 字符）。")
    if "files" in raw:
        raw_files = raw["files"]
        if not isinstance(raw_files, list) or not raw_files or len(raw_files) > MAX_SKILL_FILES:
            raise PluginError(f"skills.files 应为 1-{MAX_SKILL_FILES} 个相对 Markdown 路径。")
        seen: set[str] = set()
        for entry in raw_files:
            rel = safe_relative(entry)
            if not rel.lower().endswith(".md"):
                raise PluginError(f"Skill 文档「{rel}」必须为 .md 文件。")
            lowered = rel.casefold()
            if lowered in seen:
                raise PluginError(f"skills.files 存在重复路径：{rel}。")
            seen.add(lowered)
            if rel not in files:
                raise PluginError(f"清单声明的 Skill 文档不存在：{rel}。")
            _validate_skill_bytes(rel, files[rel])
    else:
        if "SKILL.md" not in files:
            raise PluginError("声明 skills 但未指定 files 时，包根目录需包含 SKILL.md。")
        _validate_skill_bytes("SKILL.md", files["SKILL.md"])
    return raw


def discover_skill_files(manifest: dict, files: dict[str, bytes]) -> list[str]:
    """Return validated relative skill markdown paths declared or discovered in package."""
    skills = manifest.get("skills")
    if isinstance(skills, dict):
        if isinstance(skills.get("files"), list):
            return [str(p) for p in skills["files"]]
        return ["SKILL.md"] if "SKILL.md" in files else []
    if "SKILL.md" in files:
        return ["SKILL.md"]
    return []


def skills_digest(manifest: dict, files: dict[str, bytes]) -> str:
    """Stable hash of declared skills metadata + skill markdown bytes ('' when none)."""
    paths = discover_skill_files(manifest, files)
    if not paths and "skills" not in manifest:
        return ""
    h = hashlib.sha256()
    h.update(json.dumps(manifest.get("skills"), ensure_ascii=False, sort_keys=True).encode("utf-8"))
    for rel in sorted(paths):
        h.update(b"\0" + rel.encode("utf-8") + b"\0" + files.get(rel, b""))
    return h.hexdigest()


def manifest_from(files: dict[str, bytes]) -> dict:
    try:
        raw = files["plugin.json"]
        if len(raw) > 16_000:
            raise ValueError("manifest too large")
        manifest = json.loads(raw.decode("utf-8"))
    except (KeyError, ValueError, UnicodeError) as exc:
        raise PluginError("根目录需要有效的 plugin.json 清单。") from exc
    required = {"schemaVersion", "id", "name", "version", "description", "runtime", "permissions"}
    optional = {"configSchema", "skills", "eventSubscriptions", "adminPage"}
    if not isinstance(manifest, dict) or not required.issubset(manifest) or not set(manifest).issubset(required | optional):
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
    if "adminPage" in manifest:
        page = manifest["adminPage"]
        if (not isinstance(page, dict) or set(page) != {"label"} or not isinstance(page["label"], str)
                or not 1 <= len(page["label"].strip()) <= 40 or page["label"] != page["label"].strip()
                or not page["label"].isprintable()):
            raise PluginError("adminPage 只接受一个 1 至 40 字的可见导航名称 label。")
    if "eventSubscriptions" in manifest:
        topics = manifest["eventSubscriptions"]
        if (kind != "http" or not isinstance(topics, list) or not topics
                or any(not isinstance(topic, str) or topic not in EVENT_TYPES for topic in topics)
                or len(set(topics)) != len(topics)):
            raise PluginError("事件订阅仅支持 HTTP 插件和不重复的任务开始、结束事件。")
    permissions = manifest["permissions"]
    if (not isinstance(permissions, list) or len(permissions) > 8
            or any(not isinstance(p, str) or not p.strip() or len(p) > 200 for p in permissions)):
        raise PluginError("permissions 应为至多 8 项权限用途说明。")
    if "configSchema" in manifest:
        validate_config_schema(manifest["configSchema"], runtime_kind=kind)
    if "skills" in manifest:
        validate_skills(manifest["skills"], files)
    elif "SKILL.md" in files:
        _validate_skill_bytes("SKILL.md", files["SKILL.md"])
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
