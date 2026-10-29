"""Image attachments: storage admission and per-route projection.

The important behaviour under test is the routing policy (option B): only the
turn whose newest user message carries images runs on the vision model; every
other turn runs on the main model with historical images projected to text, so a
text-only model never receives image parts.
"""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from personai.attachments import store as attachment_store


def png_bytes(width: int, height: int, color=(180, 40, 40)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


class AttachmentStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._dir.name

    def tearDown(self) -> None:
        # The logger opens its file lazily under PERSONAI_DATA_DIR; on Windows an
        # open handle makes the temp directory unremovable.
        from personai.common.log import close_file_handlers

        close_file_handlers()
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._dir.cleanup()

    def test_admit_is_content_addressed_and_deduplicates(self) -> None:
        payload = png_bytes(32, 24)
        first = attachment_store.admit(payload, declared_media_type="image/png", name="a.png")
        second = attachment_store.admit(payload, declared_media_type="image/png", name="b.png")
        self.assertEqual(first.attachment_id, second.attachment_id)
        self.assertTrue(first.attachment_id.startswith("sha256:"))
        self.assertEqual((first.width, first.height), (32, 24))

    def test_declared_media_type_is_corrected_by_real_bytes(self) -> None:
        ref = attachment_store.admit(png_bytes(8, 8), declared_media_type="image/jpeg")
        self.assertEqual(ref.media_type, "image/png")

    def test_non_raster_payloads_are_refused(self) -> None:
        for payload in (b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF89a-nope"):
            with self.subTest(payload=payload[:8]):
                with self.assertRaises(attachment_store.AttachmentError):
                    attachment_store.admit(payload, declared_media_type="image/png")

    def test_oversized_raster_is_normalized_to_bounded_long_edge(self) -> None:
        ref = attachment_store.admit(png_bytes(4000, 1000), name="wide.png")
        self.assertEqual(max(ref.width, ref.height), attachment_store.LIMITS["normalizedLongEdge"])
        self.assertEqual((ref.original_width, ref.original_height), (4000, 1000))
        self.assertLessEqual(ref.bytes, attachment_store.LIMITS["normalizedMaxBytes"])

    def test_load_verified_detects_tampering(self) -> None:
        ref = attachment_store.admit(png_bytes(16, 16), name="t.png")
        path = attachment_store.read_only_path(ref)
        with open(path, "wb") as stream:
            stream.write(b"not the same bytes")
        with self.assertRaises(attachment_store.AttachmentError) as caught:
            attachment_store.load_verified(ref)
        self.assertEqual(caught.exception.code, "attachment_corrupt")

    def test_data_url_roundtrip(self) -> None:
        ref = attachment_store.admit(png_bytes(12, 9), name="r.png")
        url = attachment_store.data_url(ref)
        self.assertTrue(url.startswith("data:image/png;base64,"))
        payload, media_type = attachment_store.decode_data_url(url)
        self.assertEqual(media_type, "image/png")
        self.assertEqual(payload, attachment_store.load_verified(ref))

    def test_offload_placeholder_distinguishes_missing_vision_model(self) -> None:
        ref = attachment_store.admit(png_bytes(20, 20), name="shot.png")
        history = attachment_store.offload_placeholder(ref)
        missing = attachment_store.offload_placeholder(ref, reason="no_vision_model")
        self.assertIn("看不到图片内容", history)
        self.assertIn("没有配置视觉模型", missing)
        # The model must not be told it lacks a tool it actually has.
        self.assertIn("图像识别工具", missing)


class RouteProjectionTest(unittest.TestCase):
    """The runtime decides per call whether bytes or a placeholder go out."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._dir.name
        self.main = SimpleNamespace(model="deepseek-v4-pro", base_url="https://example.invalid/v1")
        self.vision = SimpleNamespace(model="deepseek-v4-flash-vision-exp", base_url="https://example.invalid/v1")
        self.ref = attachment_store.admit(png_bytes(24, 18), name="pasted.png")

    def tearDown(self) -> None:
        # The logger opens its file lazily under PERSONAI_DATA_DIR; on Windows an
        # open handle makes the temp directory unremovable.
        from personai.common.log import close_file_handlers

        close_file_handlers()
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._dir.cleanup()

    def _handle(self, *, vision):
        from personai.agent.runtime import RuntimeEvents, RuntimeRequest
        from personai.agent.runtimes.chat_api import ChatApiRuntimeHandle

        request = RuntimeRequest(
            session_id="s1",
            turn_id="t1",
            target={"providerId": "main"},
            messages=[],
        )
        return ChatApiRuntimeHandle(
            request,
            RuntimeEvents(),
            stream_fn=lambda *a, **k: "",
            resolve_by_id=lambda pid: self.main,
            resolve_default=lambda mode: self.main,
            vision_resolver=lambda: vision,
        )

    def _image_turn(self, handle):
        return [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "这是什么", "_attachments": [self.ref.to_json()]},
        ]

    def _later_turn(self, handle):
        return [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "这是什么", "_attachments": [self.ref.to_json()]},
            {"role": "assistant", "content": "是一只猫"},
            {"role": "user", "content": "那它什么颜色"},
        ]

    def test_image_capable_main_never_resolves_fallback_for_new_history_or_tool_result(self):
        self.main.supports_images = True
        for phase in ("image", "followup", "tool-result"):
            with self.subTest(phase=phase):
                handle = self._handle(vision=self.vision)
                handle._vision_resolver = Mock(side_effect=AssertionError("fallback must not be read"))
                messages = self._later_turn(handle) if phase == "followup" else self._image_turn(handle)
                if phase == "tool-result":
                    messages += [
                        {"role": "assistant", "content": "", "tool_calls": [{"id": "t", "type": "function", "function": {"name": "get_system_status", "arguments": "{}"}}]},
                        {"role": "tool", "tool_call_id": "t", "content": "ok"},
                    ]
                projected, selected, base = handle._project(messages)
                self.assertIs(selected, self.main)
                self.assertIs(base, self.main)
                self.assertEqual(handle._image_route, "main-vision")
                self.assertTrue(any(p.get("type") == "image_url" for p in projected[1]["content"]))
                handle._vision_resolver.assert_not_called()

    def test_main_capability_requires_an_explicit_boolean(self):
        self.main.supports_images = "false"
        handle = self._handle(vision=self.vision)
        _projected, selected, _base = handle._project(self._image_turn(handle))
        self.assertIs(selected, self.vision)

    def test_image_capable_main_handles_pictures_without_a_fallback(self):
        self.main.supports_images = True
        handle = self._handle(vision=None)
        projected, selected, _base = handle._project(self._image_turn(handle))
        self.assertIs(selected, self.main)
        self.assertIsInstance(projected[1]["content"], list)
        self.assertNotIn("没有配置视觉模型", str(projected))

    def test_image_turn_routes_to_vision_model_with_content_parts(self) -> None:
        handle = self._handle(vision=self.vision)
        projected, call_config, _ = handle._project(self._image_turn(handle))
        self.assertIs(call_config, self.vision)
        self.assertEqual(handle._image_route, "vision")
        content = projected[1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0], {"type": "text", "text": "这是什么"})
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("_attachments", projected[1])

    def test_later_turn_offloads_history_images_to_text(self) -> None:
        handle = self._handle(vision=self.vision)
        projected, call_config, _ = handle._project(self._later_turn(handle))
        # Option B: no new images this turn, so the main model serves it.
        self.assertIs(call_config, self.main)
        self.assertEqual(handle._image_route, "text")
        content = projected[1]["content"]
        self.assertIsInstance(content, str)
        self.assertIn("看不到图片内容", content)
        self.assertNotIn("_attachments", projected[1])

    def test_image_turn_without_vision_model_degrades_loudly(self) -> None:
        handle = self._handle(vision=None)
        projected, call_config, _ = handle._project(self._image_turn(handle))
        self.assertIs(call_config, self.main)
        self.assertEqual(handle._image_route, "unconfigured")
        content = projected[1]["content"]
        self.assertIsInstance(content, str)
        self.assertIn("没有配置视觉模型", content)

    def test_vision_turn_tells_the_model_it_can_see_the_image(self) -> None:
        handle = self._handle(vision=self.vision)
        projected, _, _ = handle._project(self._image_turn(handle))
        system = projected[0]
        self.assertEqual(system["role"], "system")
        self.assertIn("sys", system["content"])
        self.assertIn("你能看到图片内容", system["content"])

    def test_plain_text_turn_is_untouched(self) -> None:
        handle = self._handle(vision=self.vision)
        messages = [{"role": "user", "content": "你好"}]
        projected, call_config, _ = handle._project(messages)
        self.assertIs(call_config, self.main)
        self.assertEqual(projected, messages)


class VisionPickTest(unittest.TestCase):
    """兜底只挑唯一命中的视觉模型，不猜。"""

    @staticmethod
    def _provider(model: str, pid: str = "p1"):
        return SimpleNamespace(model=model, id=pid, base_url="https://example.invalid/v1")

    def test_picks_the_only_vision_named_provider(self) -> None:
        from personai.providers.vision_pick import pick_vision_candidate

        picked = pick_vision_candidate([
            self._provider("deepseek-v4-pro", "p1"),
            self._provider("deepseek-v4-flash-vision-exp", "p2"),
        ])
        self.assertIsNotNone(picked)
        self.assertEqual(picked.id, "p2")

    def test_refuses_to_guess_when_ambiguous_or_absent(self) -> None:
        from personai.providers.vision_pick import pick_vision_candidate

        self.assertIsNone(pick_vision_candidate([self._provider("deepseek-v4-pro")]))
        self.assertIsNone(pick_vision_candidate([
            self._provider("deepseek-vision-a", "a"),
            self._provider("qwen-vl-max", "b"),
        ]))

    def test_skips_entries_without_endpoint(self) -> None:
        from personai.providers.vision_pick import pick_vision_candidate

        broken = SimpleNamespace(model="gpt-vision", id="x", base_url="")
        self.assertIsNone(pick_vision_candidate([broken]))


class SessionStorageTest(unittest.TestCase):
    """A message row keeps the reference, never the bytes."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._dir.name

    def tearDown(self) -> None:
        from personai.common.log import close_file_handlers

        close_file_handlers()
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._dir.cleanup()

    def test_append_message_stores_attachment_reference(self) -> None:
        from personai.agent import sessions as agent_sessions

        ref = attachment_store.admit(png_bytes(10, 10), name="s.png")
        session = agent_sessions.create_session(kind="chat", title="图片")
        message = agent_sessions.append_message(
            session["id"], role="user", kind="prompt", content="看图",
            attachments=[ref],
        )
        self.assertIsNotNone(message)
        self.assertEqual(len(message["attachments"]), 1)
        stored = message["attachments"][0]
        self.assertEqual(stored["attachmentId"], ref.attachment_id)
        self.assertNotIn("data", stored)
        # Reading back through the conversation path keeps the reference too.
        rows = agent_sessions.list_conversation_messages(session["id"])
        self.assertEqual(rows[-1]["attachments"][0]["attachmentId"], ref.attachment_id)

    def stored_image(self):
        from personai.agent import sessions
        ref = attachment_store.admit(png_bytes(960, 720), name="history.png")
        session = sessions.create_session(kind="chat", title="History images")
        message = sessions.append_message(session["id"], role="user", kind="prompt", content="", attachments=[ref])
        return session["id"], message["id"], ref

    def test_history_image_thumbnail_and_full_image_survive_reread(self):
        from PIL import Image
        session_id, message_id, ref = self.stored_image()
        for thumbnail, size in ((True, (320, 240)), (False, (960, 720))):
            result = attachment_store.message_image(session_id, message_id, ref.attachment_id, thumbnail=thumbnail)
            self.assertTrue(result["ok"], result)
            raw, _ = attachment_store.decode_data_url(result["dataUrl"])
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual(image.size, size)

    def test_history_image_requires_matching_message_and_session(self):
        session_id, message_id, ref = self.stored_image()
        for ids in (("other-session", message_id, ref.attachment_id),
                    (session_id, "missing-message", ref.attachment_id),
                    (session_id, message_id, "sha256:" + "0" * 64)):
            result = attachment_store.message_image(*ids)
            self.assertFalse(result["ok"])
            self.assertNotIn("dataUrl", result)

    def test_history_image_missing_or_corrupt_returns_displayable_error(self):
        from pathlib import Path
        session_id, message_id, ref = self.stored_image()
        path = Path(attachment_store.read_only_path(ref))
        path.write_bytes(b"corrupt image")
        for thumbnail in (True, False):
            result = attachment_store.message_image(session_id, message_id, ref.attachment_id, thumbnail=thumbnail)
            self.assertFalse(result["ok"])
            self.assertTrue(result["error"])
        path.unlink()
        self.assertFalse(attachment_store.message_image(session_id, message_id, ref.attachment_id)["ok"])

    def test_message_without_attachments_has_no_key(self) -> None:
        from personai.agent import sessions as agent_sessions

        session = agent_sessions.create_session(kind="chat", title="纯文本")
        message = agent_sessions.append_message(
            session["id"], role="user", kind="prompt", content="你好",
        )
        self.assertNotIn("attachments", message)


class RuntimeMessageTest(unittest.TestCase):
    """AgentHost turns stored references into runtime message metadata."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self._old = os.environ.get("PERSONAI_DATA_DIR")
        os.environ["PERSONAI_DATA_DIR"] = self._dir.name

    def tearDown(self) -> None:
        from personai.common.log import close_file_handlers

        close_file_handlers()
        if self._old is None:
            os.environ.pop("PERSONAI_DATA_DIR", None)
        else:
            os.environ["PERSONAI_DATA_DIR"] = self._old
        self._dir.cleanup()

    def test_runtime_messages_carry_attachment_refs(self) -> None:
        from personai.agent import sessions as agent_sessions
        from personai.agent.host import AgentHost

        ref = attachment_store.admit(png_bytes(14, 14), name="r.png")
        session = agent_sessions.create_session(kind="chat", title="图片")
        agent_sessions.append_message(
            session["id"], role="user", kind="prompt", content="看图", attachments=[ref],
        )
        host = AgentHost.__new__(AgentHost)
        host._store = agent_sessions
        messages = host._runtime_messages(session["id"])
        self.assertEqual(messages[-1]["content"], "看图")
        self.assertEqual(messages[-1]["_attachments"][0]["attachmentId"], ref.attachment_id)


if __name__ == "__main__":
    unittest.main()
