"""Windows DPAPI-backed storage for Provider API keys."""

from __future__ import annotations

import base64
import ctypes
import os
from pathlib import Path
from typing import Callable

from .config import atomic_write_json, get_personai_dir, load_json_guarded

_ENTROPY = b"PersonAI provider credentials v1"
_UI_FORBIDDEN = 0x1


class SecretStoreError(OSError):
    """Secure storage is unavailable or a secret cannot be decrypted."""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _input_blob(data: bytes) -> tuple[_DataBlob, object]:
    buffer = ctypes.create_string_buffer(data)
    blob = _DataBlob(
        len(data),
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    return blob, buffer


def _windows_crypt(protect: bool, payload: bytes) -> bytes:
    if os.name != "nt":
        raise SecretStoreError("Windows DPAPI is unavailable on this platform.")

    from ctypes import wintypes

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    input_blob, input_buffer = _input_blob(payload)
    entropy_blob, entropy_buffer = _input_blob(_ENTROPY)
    output_blob = _DataBlob()
    _ = input_buffer, entropy_buffer

    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        args = (
            ctypes.byref(input_blob),
            "PersonAI Provider API Key",
            ctypes.byref(entropy_blob),
            None,
            None,
            _UI_FORBIDDEN,
            ctypes.byref(output_blob),
        )
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        args = (
            ctypes.byref(input_blob),
            None,
            ctypes.byref(entropy_blob),
            None,
            None,
            _UI_FORBIDDEN,
            ctypes.byref(output_blob),
        )
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    if not function(*args):
        raise SecretStoreError(str(ctypes.WinError(ctypes.get_last_error())))
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree(output_blob.pbData)


def protect_secret(value: str) -> str:
    encrypted = _windows_crypt(True, value.encode("utf-8"))
    return base64.b64encode(encrypted).decode("ascii")


def unprotect_secret(value: str) -> str:
    try:
        encrypted = base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeError) as exc:
        raise SecretStoreError("Invalid encrypted secret payload.") from exc
    plain = _windows_crypt(False, encrypted)
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretStoreError("Decrypted secret is not valid UTF-8.") from exc


class ProviderSecretStore:
    """Persist encrypted keys without exposing plaintext in Provider JSON."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        available: bool | None = None,
        protector: Callable[[str], str] | None = None,
        unprotector: Callable[[str], str] | None = None,
    ) -> None:
        self.path = path or (get_personai_dir() / "provider-secrets.json")
        self.available = os.name == "nt" if available is None else available
        self._protect = protector or protect_secret
        self._unprotect = unprotector or unprotect_secret

    def _encrypted(self) -> dict[str, str]:
        raw = load_json_guarded(self.path, {})
        providers = raw.get("providers") if isinstance(raw, dict) else None
        if not isinstance(providers, dict):
            return {}
        return {
            str(provider_id): str(payload)
            for provider_id, payload in providers.items()
            if provider_id and isinstance(payload, str) and payload
        }

    def load_all(self) -> tuple[dict[str, str], set[str]]:
        encrypted = self._encrypted()
        if not encrypted:
            return {}, set()
        if not self.available:
            return {}, set(encrypted)
        plain: dict[str, str] = {}
        for provider_id, payload in encrypted.items():
            try:
                plain[provider_id] = self._unprotect(payload)
            except Exception as exc:  # noqa: BLE001
                raise SecretStoreError(
                    f"Cannot decrypt Provider key: {provider_id}"
                ) from exc
        return plain, set(encrypted)

    def encrypted_ids(self) -> set[str]:
        """Return stored ids without attempting to decrypt their payloads."""

        return set(self._encrypted())

    def update(
        self,
        updates: dict[str, str],
        *,
        valid_ids: set[str],
        preserve_ids: set[str] | None = None,
    ) -> set[str]:
        if not self.available:
            raise SecretStoreError("Windows DPAPI secure storage is unavailable.")
        encrypted = self._encrypted()
        preserve = preserve_ids or set()
        encrypted = {
            provider_id: payload
            for provider_id, payload in encrypted.items()
            if provider_id in valid_ids
        }
        for provider_id in valid_ids:
            if provider_id in updates:
                value = str(updates[provider_id] or "")
                if value:
                    try:
                        encrypted[provider_id] = self._protect(value)
                    except Exception as exc:  # noqa: BLE001
                        raise SecretStoreError(
                            f"Cannot encrypt Provider key: {provider_id}"
                        ) from exc
                else:
                    encrypted.pop(provider_id, None)
            elif provider_id not in preserve:
                encrypted.pop(provider_id, None)
        atomic_write_json(
            self.path,
            {"schemaVersion": 1, "providers": encrypted},
        )
        return set(encrypted)
