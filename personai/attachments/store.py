"""Content-addressed image storage with admission validation.

Design notes (deliberately aligned with deepseek-harness ``packages/attachment``):

* **Bytes and log are separate.**  The session log stores an opaque reference
  (``sha256:<hex>``) plus intrinsic metadata.  Model-visible blocks carry that
  reference; base64 is materialised only at request-assembly time, per route.
* **Validate before publish.**  The declared media type is checked against the
  decoded bytes, not trusted.  Only raster formats are accepted.
* **Normalise once, deterministically.**  Oversized rasters are downscaled to a
  bounded long edge and re-encoded, so every route starts from the same bytes.
* **Immutable.**  Objects are never rewritten in place; the digest *is* the
  identity, so two identical uploads collapse onto one object.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

MEDIA_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")

# Admission limits.  Kept deliberately tighter than the harness reference
# because every byte here also crosses a Qt WebChannel JSON string.
LIMITS = {
    "maxImageBytes": 20 * 1024 * 1024,
    "maxImagesPerMessage": 8,
    "maxMessageBytes": 32 * 1024 * 1024,
    "maxSide": 8192,
    "maxPixels": 64_000_000,
    "normalizedLongEdge": 2048,
    "normalizedMaxBytes": 4 * 1024 * 1024,
}

_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_PIL_FORMATS = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
    "image/gif": "GIF",
}
_DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
_DATA_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", re.DOTALL)

_lock = threading.Lock()


class AttachmentError(RuntimeError):
    """A stable, user-presentable attachment failure.

    ``code`` is stable so callers and UI can branch on it without matching
    translated prose.
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True)
class AttachmentRef:
    """Durable reference to one stored image."""

    attachment_id: str
    media_type: str
    bytes: int
    width: int
    height: int
    name: str = ""
    original_width: Optional[int] = None
    original_height: Optional[int] = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "attachmentId": self.attachment_id,
            "mediaType": self.media_type,
            "bytes": self.bytes,
            "width": self.width,
            "height": self.height,
        }
        if self.name:
            payload["name"] = self.name
        if self.original_width and self.original_height:
            payload["originalWidth"] = self.original_width
            payload["originalHeight"] = self.original_height
        return payload

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> "AttachmentRef":
        return cls(
            attachment_id=str(payload.get("attachmentId") or ""),
            media_type=str(payload.get("mediaType") or ""),
            bytes=int(payload.get("bytes") or 0),
            width=int(payload.get("width") or 0),
            height=int(payload.get("height") or 0),
            name=str(payload.get("name") or ""),
            original_width=int(payload["originalWidth"]) if payload.get("originalWidth") else None,
            original_height=int(payload["originalHeight"]) if payload.get("originalHeight") else None,
        )


def refs_to_json(refs: Iterable[AttachmentRef]) -> list[dict[str, Any]]:
    return [ref.to_json() for ref in refs]


def refs_from_json(payload: Any) -> list[AttachmentRef]:
    if not isinstance(payload, list):
        return []
    result = []
    for item in payload:
        if isinstance(item, dict) and item.get("attachmentId"):
            result.append(AttachmentRef.from_json(item))
    return result


# ---------------------------------------------------------------- storage root

def attachment_dir() -> Path:
    """Return (and create) the attachment store root."""
    from personai.config import get_personai_dir

    root = get_personai_dir() / "attachments" / "v1"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _object_path(attachment_id: str, media_type: str) -> Path:
    match = _DIGEST_RE.match(attachment_id)
    if not match:
        raise AttachmentError("invalid_reference", "附件引用无效。")
    digest = match[1]
    extension = _EXTENSIONS.get(media_type)
    if extension is None:
        raise AttachmentError("unsupported_media_type", "不支持的图片格式。")
    return attachment_dir() / digest[:2] / f"{digest}{extension}"


def exists(ref: AttachmentRef) -> bool:
    try:
        return _object_path(ref.attachment_id, ref.media_type).is_file()
    except AttachmentError:
        return False


def read_only_path(ref: AttachmentRef) -> str:
    """Host path of the stored object, for the model to reference in prose."""
    try:
        return str(_object_path(ref.attachment_id, ref.media_type))
    except AttachmentError:
        return ""


# ------------------------------------------------------------------- admission

def _decode_payload(data: bytes, declared: str, name: str) -> tuple[bytes, str]:
    """Return verified (bytes, media_type), rejecting anything non-raster."""
    if not data:
        raise AttachmentError("empty_image", "图片内容为空。")
    if len(data) > LIMITS["maxImageBytes"]:
        limit = LIMITS["maxImageBytes"] // (1024 * 1024)
        raise AttachmentError("image_too_large", f"单张图片超过 {limit} MB。")
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - Pillow ships with the app
        raise AttachmentError("decoder_unavailable", "图片解码器不可用。") from exc
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as probe:
            detected = str(probe.format or "").upper()
    except Exception as exc:
        raise AttachmentError("undecodable_image", "无法解码这张图片。") from exc
    actual = {
        "PNG": "image/png",
        "JPEG": "image/jpeg",
        "MPO": "image/jpeg",
        "WEBP": "image/webp",
        "GIF": "image/gif",
    }.get(detected)
    if actual is None:
        raise AttachmentError(
            "unsupported_media_type",
            "只支持 PNG / JPEG / WebP / GIF 图片。",
        )
    if declared and declared in MEDIA_TYPES and declared != actual:
        # The bytes win: a mislabelled upload is stored under its real type.
        return data, actual
    return data, actual


def _normalize(data: bytes, media_type: str) -> tuple[bytes, int, int, Optional[tuple[int, int]]]:
    """Downscale and re-encode so every route starts from bounded bytes."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as opened:
            frames = int(getattr(opened, "n_frames", 1) or 1)
            image = ImageOps.exif_transpose(opened)
            image.load()
            width, height = image.size
            if width <= 0 or height <= 0:
                raise AttachmentError("invalid_dimensions", "图片尺寸无效。")
            if max(width, height) > LIMITS["maxSide"] or width * height > LIMITS["maxPixels"]:
                raise AttachmentError(
                    "image_dimensions_too_large",
                    f"图片尺寸过大（{width}×{height}），请缩小后再发送。",
                )
            if frames > 1:
                # Animated rasters are kept verbatim: re-encoding would silently
                # drop frames, which changes what the user sent.
                return data, width, height, None
            long_edge = max(width, height)
            target = LIMITS["normalizedLongEdge"]
            original = None
            if long_edge > target:
                scale = target / float(long_edge)
                new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
                image = image.resize(new_size, Image.LANCZOS)
                original = (width, height)
                width, height = new_size
            if image.mode not in ("RGB", "RGBA", "L"):
                image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            encoded = _encode_within_budget(image, media_type)
            return encoded, width, height, original
    except AttachmentError:
        raise
    except Exception as exc:
        raise AttachmentError("undecodable_image", "无法处理这张图片。") from exc


def _encode_within_budget(image: Any, media_type: str) -> bytes:
    """Encode, stepping quality down until the object fits the byte budget."""
    budget = LIMITS["normalizedMaxBytes"]
    pillow_format = _PIL_FORMATS[media_type]
    if pillow_format == "GIF":
        buffer = io.BytesIO()
        image.save(buffer, format="GIF")
        return buffer.getvalue()
    qualities = (88, 80, 72, 64, 56, 48) if pillow_format in ("JPEG", "WEBP") else (None,)
    best = b""
    for quality in qualities:
        buffer = io.BytesIO()
        options: dict[str, Any] = {"format": pillow_format}
        if quality is not None:
            options["quality"] = quality
            options["optimize"] = True
        if pillow_format == "JPEG" and image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        if pillow_format == "WEBP":
            options["method"] = 4
        image.save(buffer, **options)
        best = buffer.getvalue()
        if len(best) <= budget:
            return best
    if len(best) > budget:
        raise AttachmentError("image_too_large_after_encoding", "图片压缩后仍然过大。")
    return best


def admit(
    data: bytes,
    *,
    declared_media_type: str = "",
    name: str = "",
) -> AttachmentRef:
    """Validate, normalise and durably commit one image."""
    if not isinstance(data, (bytes, bytearray)):
        raise AttachmentError("invalid_payload", "图片内容无效。")
    raw, media_type = _decode_payload(bytes(data), declared_media_type, name)
    encoded, width, height, original = _normalize(raw, media_type)
    digest = hashlib.sha256(encoded).hexdigest()
    attachment_id = f"sha256:{digest}"
    destination = _object_path(attachment_id, media_type)
    if not destination.is_file():
        _publish(destination, encoded)
    return AttachmentRef(
        attachment_id=attachment_id,
        media_type=media_type,
        bytes=len(encoded),
        width=width,
        height=height,
        name=str(name or "")[:200],
        original_width=original[0] if original else None,
        original_height=original[1] if original else None,
    )


def _publish(destination: Path, payload: bytes) -> None:
    """Atomically materialise one immutable object."""
    with _lock:
        if destination.is_file():
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=str(destination.parent), suffix=".part")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


# ------------------------------------------------------------------- read back

def load(ref: AttachmentRef) -> bytes:
    path = _object_path(ref.attachment_id, ref.media_type)
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise AttachmentError("attachment_missing", "这张图片已不在本地。") from exc


def load_verified(ref: AttachmentRef) -> bytes:
    """Read bytes and confirm they still hash to the reference."""
    payload = load(ref)
    digest = hashlib.sha256(payload).hexdigest()
    if f"sha256:{digest}" != ref.attachment_id:
        raise AttachmentError("attachment_corrupt", "这张图片的本地副本已损坏。")
    return payload


# ------------------------------------------------------- request-side projection

def data_url(ref: AttachmentRef) -> str:
    """Materialise the base64 data URL used on an image-capable route."""
    payload = load_verified(ref)
    return f"data:{ref.media_type};base64,{base64.b64encode(payload).decode('ascii')}"


def image_part(ref: AttachmentRef) -> dict[str, Any]:
    """OpenAI-style content part consumed by ``provider_protocols``."""
    return {"type": "image_url", "image_url": {"url": data_url(ref), "detail": "auto"}}


def offload_placeholder(ref: AttachmentRef, *, reason: str = "history") -> str:
    """Text that replaces image bytes on a route that cannot see images.

    This is the equivalent of the harness ``offloaded`` block: a later text-only
    turn must never receive image bytes, but the model still needs to know the
    image existed and where the bytes are.  ``reason`` distinguishes "this turn
    simply runs on the text model" from "no vision model is configured at all",
    because only the second one is a setup problem the user can fix.
    """
    label = f"「{ref.name}」" if ref.name else ""
    location = read_only_path(ref)
    suffix = f"，本地路径：{location}" if location else ""
    size = f"{ref.width}×{ref.height}px，{ref.media_type}，{max(1, ref.bytes // 1024)} KB"
    if reason == "no_vision_model":
        return (
            f"[用户发送了图片{label}（{size}），但当前没有配置视觉模型，"
            f"这一轮看不到图片内容。请不要说“没有图像识别工具”或“无法读取图片”，"
            f"而应直接告诉用户：需要在设置里指定一个支持图片的视觉模型{suffix}]"
        )
    return (
        f"[图片{label}（{size}）。这一轮使用的模型看不到图片内容，"
        f"历史里只保留这条说明；如需引用图片里的信息请让用户重新发送{suffix}]"
    )


def decode_data_url(url: str) -> tuple[bytes, str]:
    """Split a ``data:image/...;base64,...`` URL into bytes and media type."""
    match = _DATA_URL_RE.match(str(url or "").strip())
    if not match:
        raise AttachmentError("invalid_data_url", "图片编码格式无效。")
    media_type = match[1].lower()
    try:
        payload = base64.b64decode(match[2], validate=True)
    except Exception as exc:
        raise AttachmentError("invalid_data_url", "图片编码格式无效。") from exc
    return payload, media_type


def message_image(session_id: str, message_id: str, attachment_id: str, *, thumbnail: bool = True) -> dict:
    """Load a durable message image; callers cannot supply a path or MIME type."""
    from personai.agent import sessions
    import io

    message = sessions.get_message(message_id)
    if not message or message["session_id"] != session_id:
        return {"ok": False, "error": "没有找到这条消息的图片"}
    raw = next((r for r in message.get("attachments", []) if r.get("attachmentId") == attachment_id), None)
    if raw is None:
        return {"ok": False, "error": "图片不属于这条消息"}
    try:
        ref = AttachmentRef.from_json(raw)
        if not thumbnail:
            return {"ok": True, "dataUrl": data_url(ref)}
        from PIL import Image
        with Image.open(io.BytesIO(load_verified(ref))) as source:
            source.thumbnail((320, 240))
            preview = source.convert("RGBA")
            output = io.BytesIO()
            preview.save(output, format="PNG")
        return {"ok": True, "dataUrl": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")}
    except (AttachmentError, OSError, ValueError):
        return {"ok": False, "error": "图片已丢失、损坏或无法读取"}
