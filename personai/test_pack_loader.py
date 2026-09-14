"""Pack discovery, keyword matching and prompt formatting tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from personai.pack_loader import (
    MAX_DOC_CHARS,
    build_relevant_pack_prompt,
    format_packs_for_prompt,
    list_pack_summaries,
    load_packs,
    select_relevant_packs,
    set_pack_enabled,
)


class PackLoaderTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.packs_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_pack(
        self,
        directory: str,
        manifest: dict | str | None,
        *,
        knowledge: dict[str, str] | None = None,
        skills: dict[str, str] | None = None,
    ) -> Path:
        root = self.packs_dir / directory
        root.mkdir(parents=True)
        if manifest is not None:
            raw = manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False)
            (root / "pack.json").write_text(raw, encoding="utf-8")
        for section, docs in (("knowledge", knowledge), ("skills", skills)):
            if not docs:
                continue
            (root / section).mkdir()
            for name, content in docs.items():
                (root / section / name).write_text(content, encoding="utf-8")
        return root


class LoadPacksTest(PackLoaderTestBase):
    def test_skips_disabled_broken_and_manifestless_entries(self) -> None:
        self.make_pack("unity-dev", {"id": "unity-dev", "name": "Unity Dev"})
        self.make_pack("writing", {"id": "writing", "name": "Writing", "enabled": False})
        self.make_pack("broken", "{not json")
        self.make_pack("no-manifest", None)
        (self.packs_dir / "stray.txt").write_text("x", encoding="utf-8")

        packs = load_packs(self.packs_dir)
        self.assertEqual([p.id for p in packs], ["unity-dev"])

        all_packs = load_packs(self.packs_dir, include_disabled=True)
        self.assertEqual(sorted(p.id for p in all_packs), ["unity-dev", "writing"])
        writing = next(p for p in all_packs if p.id == "writing")
        self.assertFalse(writing.enabled)

    def test_manifest_defaults_and_keyword_normalization(self) -> None:
        self.make_pack(
            "my-pack",
            {"name": "  ", "keywords": ["Unity", "unity", "C#", 42, "  "]},
        )
        pack = load_packs(self.packs_dir)[0]
        self.assertEqual(pack.id, "my-pack")   # id 缺省用目录名
        self.assertEqual(pack.name, "my-pack")  # name 空白回退 id
        # 小写、去重、丢非字符串
        self.assertEqual(pack.keywords, ["my-pack", "unity", "c#"])

    def test_reads_docs_with_heading_title_and_sorted_paths(self) -> None:
        self.make_pack(
            "p",
            {"id": "p", "name": "P"},
            knowledge={
                "b-errors.md": "# 常见报错\n内容",
                "a-notes.md": "无标题正文",
                "ignore.txt": "非 markdown",
            },
            skills={"fix.md": "# 修复步骤\n1. 看日志"},
        )
        pack = load_packs(self.packs_dir)[0]
        self.assertEqual(
            [(d.title, d.relative_path) for d in pack.knowledge],
            [("a-notes", "knowledge/a-notes.md"), ("常见报错", "knowledge/b-errors.md")],
        )
        self.assertEqual(pack.skills[0].title, "修复步骤")

    def test_summaries_include_disabled_with_doc_counts(self) -> None:
        self.make_pack(
            "u",
            {"id": "u", "name": "U", "enabled": False, "version": "1.2"},
            knowledge={"a.md": "x", "b.md": "y"},
            skills={"s.md": "z"},
        )
        summaries = list_pack_summaries(self.packs_dir)
        self.assertEqual(len(summaries), 1)
        s = summaries[0]
        self.assertFalse(s.enabled)
        self.assertEqual(s.version, "1.2")
        self.assertEqual((s.knowledge_count, s.skill_count), (2, 1))


class SetPackEnabledTest(PackLoaderTestBase):
    def test_toggles_and_persists_by_id_or_directory(self) -> None:
        root = self.make_pack("unity-dev", {"id": "unity-dev", "name": "Unity Dev"})

        summary = set_pack_enabled("unity-dev", False, self.packs_dir)
        self.assertFalse(summary.enabled)
        on_disk = json.loads((root / "pack.json").read_text(encoding="utf-8"))
        self.assertFalse(on_disk["enabled"])
        self.assertFalse((root / "pack.json.tmp").exists())

        # 也接受目录名定位
        summary = set_pack_enabled("unity-dev", True, self.packs_dir)
        self.assertTrue(summary.enabled)

    def test_unknown_or_blank_id_raises(self) -> None:
        with self.assertRaises(ValueError):
            set_pack_enabled("nope", True, self.packs_dir)
        with self.assertRaises(ValueError):
            set_pack_enabled("  ", True, self.packs_dir)


class SelectRelevantTest(PackLoaderTestBase):
    def _load(self):
        self.make_pack(
            "unity-dev",
            {"id": "unity-dev", "name": "Unity Dev", "keywords": ["unity", "shader"]},
        )
        self.make_pack(
            "writing",
            {"id": "writing", "name": "Writing", "keywords": ["写作", "文案"]},
        )
        return load_packs(self.packs_dir)

    def test_selects_only_packs_matching_message(self) -> None:
        packs = self._load()
        picked = select_relevant_packs(packs, "帮我看看 unity 的 shader 报错")
        self.assertEqual([p.id for p in picked], ["unity-dev"])
        self.assertEqual(select_relevant_packs(packs, "今天天气如何"), [])
        self.assertEqual(select_relevant_packs(packs, ""), [])

    def test_orders_by_score_and_caps_count(self) -> None:
        packs = self._load()
        # 同时命中两个 pack:unity 命中 2 个关键词应排前
        picked = select_relevant_packs(packs, "unity shader 写作")
        self.assertEqual([p.id for p in picked], ["unity-dev", "writing"])
        capped = select_relevant_packs(packs, "unity shader 写作", max_packs=1)
        self.assertEqual([p.id for p in capped], ["unity-dev"])


class FormatPromptTest(PackLoaderTestBase):
    def test_empty_selection_renders_empty_string(self) -> None:
        self.assertEqual(format_packs_for_prompt([]), "")

    def test_renders_docs_with_source_and_truncation(self) -> None:
        long_content = "# 长文档\n" + "内容" * MAX_DOC_CHARS
        self.make_pack(
            "p",
            {"id": "p", "name": "My Pack", "description": "领域包"},
            knowledge={"long.md": long_content},
            skills={"fix.md": "# 修复步骤\n看日志"},
        )
        text = format_packs_for_prompt(load_packs(self.packs_dir))
        self.assertIn("Relevant local knowledge packs", text)
        self.assertIn("## My Pack", text)
        self.assertIn("Description: 领域包", text)
        self.assertIn("### 长文档\nSource: knowledge/long.md", text)
        self.assertIn("### 修复步骤", text)
        self.assertIn("\n...", text)  # 超长截断标记
        self.assertNotIn("内容" * MAX_DOC_CHARS, text)

    def test_build_relevant_pack_prompt_end_to_end(self) -> None:
        self.make_pack(
            "unity-dev",
            {"id": "unity-dev", "name": "Unity Dev", "keywords": ["unity"]},
            knowledge={"err.md": "# 报错手册\n空引用"},
        )
        text = build_relevant_pack_prompt("unity 空引用怎么办", self.packs_dir)
        self.assertIn("Unity Dev", text)
        self.assertIn("报错手册", text)
        self.assertEqual(build_relevant_pack_prompt("聊聊别的", self.packs_dir), "")

    def test_docs_beyond_cap_are_picked_by_relevance(self) -> None:
        from personai.pack_loader import MAX_DOCS_PER_SECTION

        # 文件名 a..e 排序,主题文档 e 排最后;原先按文件名取前 N 篇永远轮不到它
        knowledge = {f"{c}.md": f"# 通用{c}\n无关内容" for c in "abcd"}
        knowledge["e.md"] = "# 洛必达法则\n适用条件与常见错误"
        self.assertGreater(len(knowledge), MAX_DOCS_PER_SECTION)
        self.make_pack(
            "math",
            {"id": "math", "name": "数学", "keywords": ["数学", "极限"]},
            knowledge=knowledge,
        )
        text = build_relevant_pack_prompt("数学 洛必达法则怎么用", self.packs_dir)
        self.assertIn("### 洛必达法则", text)
        # 没有问题时保持文件名顺序(旧行为)
        plain = format_packs_for_prompt(load_packs(self.packs_dir))
        self.assertNotIn("### 洛必达法则", plain)
        self.assertIn("### 通用a", plain)


if __name__ == "__main__":
    unittest.main()
