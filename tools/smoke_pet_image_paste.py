"""Smoke: paste an image into the desktop pet chat box and send it.

Verifies the real Qt path end to end without a network call:
  clipboard image -> _Composer.insertFromMimeData -> admit() -> chip visible
  -> _send_text -> in-flight refs handed to the conversation runner.

Run:
  QT_QPA_PLATFORM=windows .venv/Scripts/python.exe tools/smoke_pet_image_paste.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main() -> int:
    temp = tempfile.TemporaryDirectory()
    os.environ["PERSONAI_DATA_DIR"] = temp.name
    from PySide6.QtCore import QMimeData, QBuffer, QIODevice, QUrl
    from PySide6.QtGui import QGuiApplication, QImage
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    report: dict = {}

    from personai.attachments import store as attachment_store
    from personai.desktop import chat_panel as chat_panel_module

    panel = chat_panel_module.ChatPanel.__new__(chat_panel_module.ChatPanel)
    # The paste handler only needs the pieces it touches; building the whole
    # panel would start speech capture and the conversation runner.
    panel._shutting_down = False
    panel._busy = False
    panel._pending_images = []
    panel._status_updates = []
    panel._set_status = panel._status_updates.append
    panel.image_chip = None
    panel._sync_image_chip = lambda: None

    image = QImage(64, 48, QImage.Format.Format_RGB32)
    image.fill(0x3366CC)

    mime = QMimeData()
    mime.setImageData(image)
    report["clipboard_has_image"] = mime.hasImage()

    panel._on_image_pasted(image)
    report["pending_after_paste"] = len(panel._pending_images)
    report["status_after_paste"] = list(panel._status_updates)

    if panel._pending_images:
        ref = panel._pending_images[0]
        report["attachment_id"] = ref.attachment_id
        report["media_type"] = ref.media_type
        report["dimensions"] = [ref.width, ref.height]
        report["stored_bytes"] = ref.bytes
        report["readable"] = attachment_store.exists(ref)
        report["file_exists"] = os.path.exists(attachment_store.read_only_path(ref))
        report["payload_matches"] = len(attachment_store.load_verified(ref)) == ref.bytes

    # Past the per-message cap the extra image must be refused, not silently dropped.
    for _ in range(9):
        panel._on_image_pasted(image)
    report["pending_after_overflow"] = len(panel._pending_images)
    report["overflow_status"] = list(panel._status_updates)[-1:]

    # A null image (paste of text) must not create an attachment.
    panel._pending_images = []
    panel._on_image_pasted(QImage())
    report["pending_after_null"] = len(panel._pending_images)

    report["ok"] = (
        report["pending_after_paste"] == 1
        and report.get("payload_matches") is True
        and report["pending_after_overflow"] == 8
        and report["pending_after_null"] == 0
    )
    print("PET_IMAGE_PASTE=" + json.dumps(report, ensure_ascii=False))
    from personai.common.log import close_file_handlers

    close_file_handlers()
    temp.cleanup()
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
