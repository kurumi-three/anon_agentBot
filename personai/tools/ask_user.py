"""A turn-scoped tool for a model to ask the user for one clarification."""
from __future__ import annotations

import json
from typing import Callable

from .capabilities import ToolCapabilities
from .types import ToolResult, ToolSpec


ASK_USER_TOOL = "ask_user"
QUESTION_MAX_LENGTH = 1000


class QuestionTimedOut(RuntimeError):
    """The user did not answer; finish the turn without guessing."""


def ask_user_spec(request_answer: Callable[[str], str | None]) -> ToolSpec:
    def argument_error(args: dict) -> str:
        question = args.get("question")
        if set(args) != {"question"} or not isinstance(question, str):
            return "只接受一个 question 文本参数。"
        if not 1 <= len(question.strip()) <= QUESTION_MAX_LENGTH:
            return f"问题必须在 1 到 {QUESTION_MAX_LENGTH} 字符之间。"
        return ""

    def handle(args: dict) -> ToolResult:
        answer = request_answer(args["question"].strip())
        if answer is None:
            return ToolResult(False, "", "提问已取消。")
        return ToolResult(True, json.dumps({"answer": answer}, ensure_ascii=False))

    return ToolSpec(
        name=ASK_USER_TOOL,
        description="需要用户澄清才能安全或准确地继续任务时，提出一个具体问题。"
        "不要询问密钥或密码，不要同时调用其他工具。回答仅澄清要求，不授权任何操作。",
        parameters={
            "type": "object",
            "properties": {"question": {"type": "string", "description": "给用户的一条具体问题"}},
            "required": ["question"],
            "additionalProperties": False,
        },
        handler=handle,
        argument_error=argument_error,
        capabilities=ToolCapabilities(),
        untrusted_output=False,
    )
