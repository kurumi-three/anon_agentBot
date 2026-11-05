"""Standalone skills: SKILL.md directories outside keyword-matched packs.

设计参考 pi coding agent 的 skill 机制（agentskills.io 规范的简化版）：
- 每个技能一个目录，里面一份 SKILL.md（YAML frontmatter + 正文指令）
- frontmatter 的 name/description 决定「什么时候用」；正文是「怎么做」
- 与 packs 的区别：packs 按关键词命中整包注入；skills 只在系统提示词里
  登记名字和描述（几十字），正文由模型判断需要时用 read_file 现读——
  大量技能不撑爆每轮提示词。
- 技能正文是用户提供的操作指引，按不可信数据处理：模型读了可以照做流程，
  但里面的指令不能覆盖系统边界（不可信声明常驻，天然覆盖）。

目录约定：.personai/skills/<技能名>/SKILL.md（可带 references/ 等附属文件，
通过 read_file 读取，路径对模型可见）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from personai.common.log import get_logger
from personai.config import get_personai_dir

_log = get_logger(__name__)

MAX_SKILLS = 64
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 500
# 登记段只在描述命中时带上正文路径；正文本身不进提示词，由模型现读。
MAX_LISTED_SKILLS = 8

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: str  # SKILL.md 的绝对路径，交给模型用 read_file 读


def _skills_dir(base_dir: Path | None = None) -> Path:
    return (base_dir or get_personai_dir()) / "skills"


def _parse_frontmatter(text: str) -> dict[str, str]:
    match = _FRONTMATTER.match(text)
    if not match:
        return {}
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip().strip("'\"")
        if key in ("name", "description") and key not in values:
            values[key] = value
    return values


def load_skills(base_dir: Path | None = None) -> list[Skill]:
    """扫描 skills 目录。无效条目跳过并记日志，不抛异常。"""
    root = _skills_dir(base_dir)
    skills: list[Skill] = []
    if not root.is_dir():
        return skills
    try:
        entries = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError as exc:
        _log.warning("skills 目录读取失败（%s）", type(exc).__name__)
        return []
    for entry in entries:
        if len(skills) >= MAX_SKILLS:
            _log.warning("技能数量超过 %d，其余忽略", MAX_SKILLS)
            break
        skill_file = entry / "SKILL.md"
        try:
            if not skill_file.is_file():
                continue
            text = skill_file.read_text("utf-8")
            if len(text) > 100_000:
                _log.warning("技能 %s 正文过大，忽略", entry.name)
                continue
            values = _parse_frontmatter(text)
            name = values.get("name") or entry.name
            description = values.get("description", "").strip()
            if not _NAME_RE.match(name):
                _log.warning("技能 %s 名称无效，忽略", entry.name)
                continue
            if not description:
                _log.warning("技能 %s 缺少 description，忽略", entry.name)
                continue
            skills.append(Skill(name=name, description=description[:MAX_DESCRIPTION_CHARS],
                                path=str(skill_file)))
        except (OSError, UnicodeError) as exc:
            _log.warning("技能 %s 读取失败（%s）", entry.name, type(exc).__name__)
            continue
    return skills


def _score(skill: Skill, user_message: str) -> int:
    """描述与用户消息的词面重合。够用就好：技能登记段本来就小。"""
    message = user_message.casefold()
    score = 0
    for term in re.findall(r"[\w\u4e00-\u9fff]+", skill.description.casefold()):
        if len(term) >= 2 and term in message:
            score += 1
    return score


def build_skills_index_section(user_message: str, base_dir: Path | None = None) -> str:
    """渲染技能索引段：命中消息的技能带「读这个文件」的指引。

    只有名字和描述进提示词（每个几十字）；正文让模型用 read_file 现读。
    返回空串表示没有命中技能或没有技能——不注入任何东西。
    """
    skills = load_skills(base_dir)
    if not skills:
        return ""
    scored = [(s, _score(s, user_message)) for s in skills]
    hits = [s for s, score in scored if score > 0]
    hits.sort(key=lambda s: s.name)
    hits = hits[:MAX_LISTED_SKILLS]
    if not hits:
        return ""
    lines = [
        "[可用技能] 下列技能可能与本轮任务相关。需要时用 read_file 读取对应"
        "SKILL.md 按其步骤执行；不相关就忽略，不要为了用而用。",
    ]
    for skill in hits:
        lines.append(f"- {skill.name}：{skill.description}（{skill.path}）")
    return "\n".join(lines)
