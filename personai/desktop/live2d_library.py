"""Local Live2D model library under <data>/live2d-models. No Qt, network or models.

Imports accept one model per ZIP archive. Entries are validated before any file
is written, extracted into a private staging directory with real byte counting,
checked against the model's own FileReferences, then renamed into place.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from personai.common.companion_control import get_companion_capabilities
from personai.common.log import get_logger
from personai.config import get_personai_dir, is_companion_live2d_enabled, load_app_config
from personai.desktop.live2d_profile import MOTION_INTENTS, OVERRIDE_FILE, build_profile, profile_template

_log = get_logger("live2d_library")

MODELS_DIR = "live2d-models"
MODEL_SUFFIX = ".model3.json"
# Cubism 2 models are still widely shared; they cannot be loaded, but rejecting
# them as "not a ZIP / not a model" leaves the user with no idea what to do.
LEGACY_SUFFIX = ".model.json"
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_EXTRACTED_BYTES = 1024 * 1024 * 1024
MAX_FILES = 2000
MAX_MODEL_JSON_BYTES = 1024 * 1024
_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)", re.I)
_IGNORED = ("__MACOSX/",)
_IGNORED_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
_REQUIRED = ("Moc", "Textures")


class Live2DImportError(ValueError):
    """User-facing import failure; nothing is installed."""


def models_root(root: Path | None = None) -> Path:
    return Path(root or get_personai_dir()) / MODELS_DIR


def _references(model: dict) -> list[tuple[str, str]]:
    """(kind, relative path) for every file a model3.json points to."""
    refs = model.get("FileReferences")
    if not isinstance(refs, dict):
        return []
    result = []
    for key in ("Moc", "Physics", "Pose", "DisplayInfo", "UserData"):
        if isinstance(refs.get(key), str) and refs[key]:
            result.append((key, refs[key]))
    for texture in refs.get("Textures") or []:
        if isinstance(texture, str) and texture:
            result.append(("Textures", texture))
    for expression in refs.get("Expressions") or []:
        if isinstance(expression, dict) and isinstance(expression.get("File"), str):
            result.append(("Expressions", expression["File"]))
    motions = refs.get("Motions")
    if isinstance(motions, dict):
        for entries in motions.values():
            for motion in entries if isinstance(entries, list) else []:
                if not isinstance(motion, dict):
                    continue
                for key in ("File", "Sound"):
                    if isinstance(motion.get(key), str) and motion[key]:
                        result.append(("Motions", motion[key]))
    return result


def _result(status: str, message: str, missing: list[str] | None = None, caps: dict | None = None) -> dict:
    return {"status": status, "message": message, "missing": list(missing or []), "caps": caps or {}}


def _model_stem(name: str) -> str:
    for suffix in (MODEL_SUFFIX, LEGACY_SUFFIX):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return name


def _read_model(model_path: Path) -> dict | None:
    """Parsed model3.json, or None when unreadable/not a model."""
    try:
        if model_path.stat().st_size > MAX_MODEL_JSON_BYTES:
            raise ValueError("too large")
        model = json.loads(model_path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return model if isinstance(model, dict) and isinstance(model.get("FileReferences"), dict) else None


def _capabilities(model_path: Path, model: dict) -> dict:
    """What the pet can do with this model, shown right after an import."""
    return build_profile(model_path, model=model).capabilities()


def inspect_model(path: str | Path | None, *, model: dict | None = None) -> dict:
    """Light file/JSON check matching what the pet can load at startup."""
    if not path:
        return _result("default", "未设置，使用默认外观。")
    model_path = Path(path)
    if model_path.name.lower().endswith(LEGACY_SUFFIX):
        return _result("error", "这是 Cubism 2 模型，当前只支持 Cubism 3 及以上（.model3.json）。"
                               "可用 Live2D 官方 Cubism Editor 升级模型后再导入。")
    if not model_path.name.lower().endswith(MODEL_SUFFIX):
        return _result("error", "请选择以 .model3.json 结尾的 Live2D 模型配置文件。")
    if not model_path.is_file():
        return _result("error", "模型文件不存在，启动时会回退到默认外观。")
    if model is None:
        model = _read_model(model_path)
    if model is None:
        return _result("error", "模型配置无法读取、不是有效的 JSON，或缺少 FileReferences。")
    base = model_path.parent
    references = _references(model)
    missing = sorted({ref for _kind, ref in references if not (base / ref).is_file()})
    required_missing = [ref for kind, ref in references if kind in _REQUIRED and ref in missing]
    caps = _capabilities(model_path, model)
    if not any(kind == "Moc" for kind, _ in references) or not any(kind == "Textures" for kind, _ in references):
        return _result("error", "模型配置没有声明 Moc 或纹理文件，无法加载。", missing, caps)
    if required_missing:
        return _result("error", "缺少模型或纹理文件：" + "、".join(required_missing[:5]), missing, caps)
    if missing:
        return _result("warning", f"可以加载，但有 {len(missing)} 个动作、表情或附属文件缺失，相关效果不可用。",
                       missing, caps)
    return _result("ok", "模型文件完整，切换后立即生效。", caps=caps)


_ICON_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_MAX_ICON_BYTES = 512 * 1024
_icon_cache: dict[str, tuple[int, int, str]] = {}


def _discover_icon_data_url(model_path: str | Path | None) -> str | None:
    """Return a cached data URL for the model's preview icon if present in its folder."""
    if not model_path:
        return None
    p = Path(model_path)
    if not p.is_file():
        return None
    folder = p.parent
    try:
        folder_resolved = folder.resolve()
    except OSError:
        return None

    candidates: list[Path] = []
    # 1. Check .vtube.json FileReferences.Icon first
    stem = _model_stem(p.name)
    for vts_file in (folder / f"{stem}.vtube.json", *sorted(folder.glob("*.vtube.json"))[:2]):
        if vts_file.is_file():
            try:
                vts_data = json.loads(vts_file.read_text("utf-8"))
                icon_rel = (vts_data.get("FileReferences") or {}).get("Icon")
                if isinstance(icon_rel, str) and icon_rel.strip():
                    candidates.append(folder / icon_rel.strip())
            except Exception:  # noqa: BLE001
                pass
            break

    # 2. Common icon / preview filenames shipped in Booth / Bilibili model archives
    for name in ("icon.png", "icon.jpg", "icon.jpeg", "icon.webp", "preview.png", "preview.jpg", "thumb.png"):
        candidates.append(folder / name)

    for cand in candidates:
        try:
            if not cand.is_file() or cand.is_symlink():
                continue
            resolved = cand.resolve()
            if not resolved.is_relative_to(folder_resolved):
                continue
            mime = _ICON_MIME.get(resolved.suffix.lower())
            if not mime:
                continue
            st = resolved.stat()
            size = st.st_size
            if size <= 0 or size > _MAX_ICON_BYTES:
                continue
            cache_key = str(resolved)
            cached = _icon_cache.get(cache_key)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == size:
                return cached[2]
            encoded = base64.b64encode(resolved.read_bytes()).decode("ascii")
            data_url = f"data:{mime};base64,{encoded}"
            if len(_icon_cache) > 64:
                _icon_cache.clear()
            _icon_cache[cache_key] = (st.st_mtime_ns, size, data_url)
            return data_url
        except OSError:
            continue
    return None


def _model_files(directory: Path) -> list[Path]:
    """Every model file in a library folder, including unsupported legacy ones.

    Legacy models are listed (and reported as unsupported) instead of hidden, so
    the library page can explain why a folder the user just imported is empty.
    """
    for depth in ("*", "*/*", "*/*/*"):
        found = sorted(directory.glob(depth + "*" + MODEL_SUFFIX))
        found += sorted(directory.glob(depth + "*" + LEGACY_SUFFIX))
        if found:
            return sorted(found)
    return []


def _same_path(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def snapshot(root: Path | None = None) -> dict:
    """Current pet model plus every model found in the library directory."""
    library = models_root(root)
    raw = load_app_config().get("companionLive2D")
    current = raw.strip() if isinstance(raw, str) else ""
    items = []
    if library.is_dir():
        for directory in sorted(p for p in library.iterdir() if p.is_dir() and not p.name.startswith(".")):
            for model in _model_files(directory):
                items.append({
                    "id": model.relative_to(library).as_posix(),
                    "name": directory.name if model.parent == directory else directory.name + " / " + model.parent.name,
                    "path": str(model),
                    "current": bool(current) and _same_path(model, current),
                    "iconUrl": _discover_icon_data_url(model),
                    **inspect_model(model),
                })
    return {
        "current": {
            "path": current,
            "iconUrl": _discover_icon_data_url(current) if current else None,
            **inspect_model(current),
        },
        "items": items,
        "modelsDir": str(library),
        "maxArchiveBytes": MAX_ARCHIVE_BYTES,
        "live2dEnabled": is_companion_live2d_enabled(),
        "companion": get_companion_capabilities(),
    }


def _set_current(value: str, *, enable_render: bool | None = None) -> None:
    from personai.common import event_bus, settings_store
    with settings_store._settings_lock:
        config = load_app_config()
        config["companionLive2D"] = value
        if enable_render is not None:
            config["companionLive2DEnabled"] = bool(enable_render)
        settings_store.save_app_config(config)
    event_bus.publish("admin.settings_changed", {"section": "appearance"}, source="admin")


def set_render_enabled(enabled: bool, root: Path | None = None) -> dict:
    """Enable or disable Live2D rendering without clearing the selected model path."""
    from personai.common import event_bus, settings_store
    with settings_store._settings_lock:
        config = load_app_config()
        config["companionLive2DEnabled"] = bool(enabled)
        settings_store.save_app_config(config)
    event_bus.publish("admin.settings_changed", {"section": "appearance"}, source="admin")
    return snapshot(root)


def select(model_id: str, root: Path | None = None) -> dict:
    library = models_root(root)
    item = next((entry for entry in snapshot(root)["items"] if entry["id"] == model_id), None)
    if item is None:
        raise ValueError("模型不在形象库中，请刷新后重试。")
    path = Path(item["path"])
    if not path.resolve().is_relative_to(library.resolve()):
        raise ValueError("模型路径无效。")
    if item["status"] == "error":
        raise ValueError(item["message"])
    _set_current(str(path), enable_render=True)
    return snapshot(root)


def clear(root: Path | None = None) -> dict:
    _set_current("")
    return snapshot(root)


def _remove_target(library: Path, model_path: Path) -> Path:
    """Resolve the safest directory (or file) inside *library* to delete for *model_path*.

    Normally each imported model owns its top-level folder under ``live2d-models/``.
    If multiple models were manually placed under one shared folder, narrow deletion
    to this model's own subfolder (or only its model file when sharing the exact same
    directory) so sibling models are preserved.
    """
    library_resolved = library.resolve()
    resolved = model_path.resolve()
    if not resolved.is_relative_to(library_resolved):
        raise ValueError("模型路径无效。")
    rel = resolved.relative_to(library_resolved)
    if len(rel.parts) < 2:
        raise ValueError("模型路径无效。")
    top_dir = library / rel.parts[0]
    if top_dir.is_symlink() or top_dir.resolve() != library_resolved / rel.parts[0]:
        raise ValueError("模型路径无效。")
    siblings = _model_files(top_dir)
    if len(siblings) <= 1:
        return top_dir
    under_parent = [p for p in siblings if p.resolve().is_relative_to(resolved.parent)]
    if resolved.parent != top_dir.resolve() and len(under_parent) <= 1:
        return model_path.parent
    return model_path


def remove(model_id: str, root: Path | None = None) -> dict:
    """Delete a model from the local library; reset to default if it was active."""
    library = models_root(root)
    snap = snapshot(root)
    item = next((entry for entry in snap["items"] if entry["id"] == model_id), None)
    if item is None:
        raise ValueError("模型不在形象库中，请刷新后重试。")
    model_path = Path(item["path"])
    library_resolved = library.resolve()
    target = _remove_target(library, model_path)
    target_resolved = target.resolve()
    if target_resolved == library_resolved or not target_resolved.is_relative_to(library_resolved):
        raise ValueError("模型路径无效。")

    raw_current = load_app_config().get("companionLive2D")
    current_path = raw_current.strip() if isinstance(raw_current, str) else ""
    was_current = False
    if current_path:
        try:
            cur_resolved = Path(current_path).resolve()
            was_current = (
                cur_resolved == model_path.resolve()
                or (target.is_dir() and cur_resolved.is_relative_to(target_resolved))
            )
        except OSError:
            was_current = bool(item.get("current"))

    if target.is_dir():
        # Rename first so Windows fails atomically when any file inside is locked
        # instead of leaving a partially deleted model directory behind.
        trash = library / (".delete-" + uuid.uuid4().hex)
        try:
            target.rename(trash)
        except OSError as exc:
            _log.warning("Live2D 模型删除失败（文件可能被占用）：%s (%s)", target.name, exc)
            raise ValueError(
                "模型文件正被占用，无法删除。请先恢复默认外观并重启桌宠后再试。"
                if was_current
                else "模型文件正被占用，请关闭占用该目录的程序后再试。"
            ) from None
        try:
            shutil.rmtree(trash)
        except OSError as exc:
            _log.warning("清理已删除的 Live2D 临时目录失败：%s (%s)", trash.name, exc)
    else:
        try:
            target.unlink()
        except OSError as exc:
            _log.warning("Live2D 模型文件删除失败：%s (%s)", target.name, exc)
            raise ValueError("模型文件正被占用，无法删除，请稍后重试。") from None

    if was_current:
        _set_current("")

    _log.info("Live2D 模型已删除：%s（cleared_current=%s）", item["name"], was_current)
    return {**snapshot(root), "deleted": item, "clearedCurrent": was_current}


def _entry_name(info: zipfile.ZipInfo) -> str:
    """Decode names written without the UTF-8 flag (common for Chinese Windows tools)."""
    name = info.filename
    if not info.flag_bits & 0x800:
        raw = name.encode("cp437")
        for encoding in ("utf-8", "gbk"):
            try:
                name = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
    return name.replace("\\", "/")


def _safe_relative(name: str) -> str:
    parts = name.split("/")
    if (len(name) > 240 or name.startswith("/") or any(p in {"", ".", ".."} for p in parts)
            or any(any(c in p for c in ':<>"|?*') or p.endswith((" ", "."))
                   or any(ord(c) < 32 for c in p) or _RESERVED.match(p) for p in parts)):
        raise Live2DImportError("压缩包包含不安全的文件路径：" + name[:80])
    return name


def _plan(archive: zipfile.ZipFile) -> tuple[str, list[tuple[zipfile.ZipInfo, str]]]:
    """Return (model3 path relative to model root, [(entry, relative target)])."""
    entries = []
    for info in archive.infolist():
        name = _entry_name(info)
        if info.is_dir() or name.endswith("/"):
            continue
        if name.startswith(_IGNORED) or PurePosixPath(name).name.lower() in _IGNORED_NAMES:
            continue
        if info.flag_bits & 0x1:
            raise Live2DImportError("不支持加密的压缩包。")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise Live2DImportError("压缩包不能包含符号链接。")
        entries.append((info, _safe_relative(name)))
    models = [name for _info, name in entries if name.lower().endswith(MODEL_SUFFIX)]
    legacy = [name for _info, name in entries if name.lower().endswith(LEGACY_SUFFIX)]
    if not models and legacy:
        raise Live2DImportError("这个压缩包是 Cubism 2 模型（.model.json），当前只支持 Cubism 3 及以上。"
                                "可用 Live2D 官方 Cubism Editor 升级模型后再导入。")
    if not models:
        raise Live2DImportError("压缩包里没有找到 .model3.json，请确认这是 Cubism 3 及以上的 Live2D 模型。")
    if len(models) > 1:
        raise Live2DImportError("压缩包里有多个模型（" + "、".join(models[:4]) + "），请每次只导入一个。")
    model = PurePosixPath(models[0])
    prefix = "" if str(model.parent) == "." else str(model.parent) + "/"
    selected = [(info, name[len(prefix):]) for info, name in entries if name.startswith(prefix)]
    if len(selected) > MAX_FILES:
        raise Live2DImportError(f"模型文件超过 {MAX_FILES} 个。")
    if sum(info.file_size for info, _ in selected) > MAX_EXTRACTED_BYTES:
        raise Live2DImportError("模型解压后超过 1 GB。")
    seen = set()
    for _info, name in selected:
        key = name.casefold()
        if key in seen:
            raise Live2DImportError("压缩包里有仅大小写不同的重名文件：" + name[:80])
        seen.add(key)
    return model.name, selected


def _extract(archive: zipfile.ZipFile, selected, target: Path, should_stop) -> None:
    total = 0
    for info, name in selected:
        if should_stop():
            raise Live2DImportError("导入已取消。")
        destination = target.joinpath(*name.split("/"))
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info) as source, destination.open("xb") as output:
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_EXTRACTED_BYTES:
                    raise Live2DImportError("模型解压后超过 1 GB。")
                output.write(chunk)


def _folder_name(model_name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", _model_stem(model_name)).strip(" .")[:60]
    return "model" if not cleaned or _RESERVED.match(cleaned) else cleaned


def _write_profile_template(directory: Path, model_path: Path, model: dict) -> str | None:
    """Write an editable profile, but only when auto-detection actually failed.

    Writing one unconditionally would freeze today's guesses into a file that then
    overrides every future improvement to the matcher. So the file appears exactly
    when the user has information the pet does not: group names it cannot read.
    """
    target = directory / OVERRIDE_FILE
    if target.exists():
        return None
    profile = build_profile(model_path, model=model)
    if not [i for i in MOTION_INTENTS if i not in profile.motion_map]:
        return None
    try:
        target.write_text(json.dumps(profile_template(profile), ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    except OSError:  # noqa: BLE001 - a read-only folder must not fail the import
        return None
    return target.name


def import_archive(source: Path, *, activate: bool = False, root: Path | None = None,
                   should_stop=lambda: False) -> dict:
    """Install one model from a ZIP file; optionally make it the pet's model."""
    library = models_root(root)
    library.mkdir(parents=True, exist_ok=True)
    staging = library / (".import-" + uuid.uuid4().hex)
    try:
        try:
            with zipfile.ZipFile(source) as archive:
                model_name, selected = _plan(archive)
                staging.mkdir()
                _extract(archive, selected, staging, should_stop)
        except zipfile.BadZipFile:
            raise Live2DImportError("文件不是有效的 ZIP 压缩包。") from None
        except (zipfile.LargeZipFile, NotImplementedError, RuntimeError):
            raise Live2DImportError("压缩包使用了不支持的格式或压缩方式。") from None
        try:
            references = _references(json.loads((staging / model_name).read_text("utf-8")))
        except (OSError, ValueError):
            references = []
        for _kind, reference in references:
            try:
                _safe_relative(reference)
            except Live2DImportError:
                raise Live2DImportError("模型引用了模型目录之外或不安全的文件路径：" + reference[:80]) from None
        result = inspect_model(staging / model_name)
        if result["status"] == "error":
            raise Live2DImportError(result["message"])
        base = _folder_name(model_name)
        for index in range(1, 100):
            target = library / (base if index == 1 else f"{base} ({index})")
            if not target.exists():
                break
        else:
            raise Live2DImportError("同名模型过多，请先整理形象库目录。")
        if should_stop():
            raise Live2DImportError("导入已取消。")
        staging.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    model_path = target / model_name
    _log.info("Live2D 模型已导入：%s（%d 个文件）", target.name, len(selected))
    written = None
    model_json = _read_model(model_path)
    if model_json is not None:
        written = _write_profile_template(target, model_path, model_json)
        if written:
            _log.info("已写入可编辑的模型档案：%s", target / written)
    if activate:
        _set_current(str(model_path))
    model_id = model_path.relative_to(library).as_posix()
    current = snapshot(root)
    imported = next(item for item in current["items"] if item["id"] == model_id)
    return {**current, "imported": imported, "activated": activate, "profile": written}
