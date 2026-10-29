"""Image attachments: bytes live outside the session log, the log keeps a reference.

Mirrors the split the deepseek-harness attachment seam makes: the session log and
model-visible blocks carry only an immutable content-addressed reference, never
base64, temp paths or provider URLs.  Bytes are validated before they are
published, so a refused image never leaves a partial object behind.
"""
from personai.attachments.store import (
    AttachmentError,
    AttachmentRef,
    LIMITS,
    MEDIA_TYPES,
    admit,
    attachment_dir,
    exists,
    load,
    load_verified,
    offload_placeholder,
    read_only_path,
    refs_from_json,
    refs_to_json,
)

__all__ = [
    "AttachmentError",
    "AttachmentRef",
    "LIMITS",
    "MEDIA_TYPES",
    "admit",
    "attachment_dir",
    "exists",
    "load",
    "load_verified",
    "offload_placeholder",
    "read_only_path",
    "refs_from_json",
    "refs_to_json",
]
