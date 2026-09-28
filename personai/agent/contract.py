"""User-confirmed task requirements, not tool permissions or a sandbox."""
from __future__ import annotations

from typing import Any


def normalize_contract(value: Any = None) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("任务确认内容必须是对象")
    if set(value) - {"scope", "constraints", "acceptanceCriteria"}:
        raise ValueError("任务确认包含不支持的字段")
    texts = {}
    for key, label in (("scope", "操作范围"), ("constraints", "限制要求")):
        text = value.get(key, "")
        if not isinstance(text, str) or len(text) > 2000:
            raise ValueError(f"{label}必须是最多 2000 字的文本")
        texts[key] = text.strip()
    criteria = value.get("acceptanceCriteria", [])
    if not isinstance(criteria, (list, tuple)) or len(criteria) > 20:
        raise ValueError("验收条件最多 20 条")
    labels = []
    for item in criteria:
        if not isinstance(item, str) or len(item) > 500:
            raise ValueError("每条验收条件必须是最多 500 字的文本")
        item = item.strip()
        if item and item not in labels:
            labels.append(item)
    return {**texts, "acceptanceCriteria": labels} if labels or any(texts.values()) else {}


def contract_prompt(value: Any) -> str:
    contract = normalize_contract(value)
    if not contract:
        return ""
    lines = ["【执行前确认的任务约定】",
             "以下约定不授予任何额外工具权限。操作仍需遵守原有权限和人工确认；超出范围或与新要求冲突时先询问用户。"]
    if contract['scope']:
        lines.append("操作范围：\n" + contract['scope'])
    if contract['constraints']:
        lines.append("限制要求：\n" + contract['constraints'])
    if contract['acceptanceCriteria']:
        lines.append("验收条件：\n" + "\n".join(f"- {label}" for label in contract['acceptanceCriteria']))
    lines.append("交付时逐条说明完成情况和依据；不能把执行结束自称为已经通过验收。")
    return "\n\n".join(lines)


def merge_acceptance_criteria(contract: Any, additional: list[dict]) -> list[dict]:
    original = normalize_contract(contract).get('acceptanceCriteria', [])
    if not original:
        return additional
    out = [{'id': f'contract-{i + 1}', 'label': label, 'required': True} for i, label in enumerate(original)]
    labels, ids = set(original), {item['id'] for item in out}
    for item in additional:
        if item['label'] in labels:
            continue
        item = dict(item)
        while item['id'] in ids:
            item['id'] = 'extra-' + item['id']
        out.append(item)
        labels.add(item['label'])
        ids.add(item['id'])
    return out
