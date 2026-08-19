from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from personai.secret_store import ProviderSecretStore, SecretStoreError


def _protect(value: str) -> str:
    return base64.b64encode(("test:" + value).encode("utf-8")).decode("ascii")


def _unprotect(value: str) -> str:
    decoded = base64.b64decode(value).decode("utf-8")
    if not decoded.startswith("test:"):
        raise ValueError("bad payload")
    return decoded.removeprefix("test:")


class ProviderSecretStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "provider-secrets.json"
        self.store = ProviderSecretStore(
            self.path,
            available=True,
            protector=_protect,
            unprotector=_unprotect,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_round_trip_and_plaintext_is_not_written(self) -> None:
        encrypted_ids = self.store.update(
            {"p1": "sk-private"},
            valid_ids={"p1"},
        )
        plain, stored_ids = self.store.load_all()

        self.assertEqual(encrypted_ids, {"p1"})
        self.assertEqual(stored_ids, {"p1"})
        self.assertEqual(plain, {"p1": "sk-private"})
        self.assertNotIn("sk-private", self.path.read_text("utf-8"))

    def test_deleted_provider_removes_ciphertext(self) -> None:
        self.store.update({"p1": "secret"}, valid_ids={"p1"})
        self.store.update({}, valid_ids=set())
        self.assertEqual(self.store.load_all(), ({}, set()))

    def test_preserve_keeps_unread_key_when_no_update_is_available(self) -> None:
        self.store.update({"p1": "secret"}, valid_ids={"p1"})
        self.store.update(
            {},
            valid_ids={"p1"},
            preserve_ids={"p1"},
        )
        self.assertEqual(self.store.load_all()[0], {"p1": "secret"})

    def test_encrypted_ids_do_not_require_successful_decryption(self) -> None:
        self.store.update({"p1": "secret"}, valid_ids={"p1"})
        unreadable = ProviderSecretStore(
            self.path,
            available=True,
            protector=_protect,
            unprotector=lambda _value: (_ for _ in ()).throw(ValueError("unreadable")),
        )
        with self.assertRaises(SecretStoreError):
            unreadable.load_all()
        self.assertEqual(unreadable.encrypted_ids(), {"p1"})

    def test_unavailable_store_never_writes_plaintext(self) -> None:
        store = ProviderSecretStore(self.path, available=False)
        with self.assertRaises(SecretStoreError):
            store.update({"p1": "secret"}, valid_ids={"p1"})
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
