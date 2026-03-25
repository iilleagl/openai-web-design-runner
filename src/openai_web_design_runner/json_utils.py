"""从模型输出中提取 JSON。"""

from __future__ import annotations

import json
import re
from typing import Any


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    fence = re.match(r"^```(?:json)?\s*\n?", t)
    if fence:
        t = t[fence.end() :]
        t = re.sub(r"\n```\s*$", "", t.strip())
    return t


def _extract_balanced_object(text: str) -> str | None:
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escape = False
    for i, ch in enumerate(text[start:], start=start):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def extract_json_object(text: str) -> dict[str, Any]:
    """去掉可选的 markdown 代码围栏后解析第一个 JSON 对象。"""
    t = _strip_code_fence(text)
    # 若仍包含多余文字，尝试找最外层 { ... }
    if not t.startswith("{"):
        start = t.find("{")
        end = t.rfind("}")
        if start != -1 and end != -1 and end > start:
            t = t[start : end + 1]
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        balanced = _extract_balanced_object(t)
        if balanced:
            return json.loads(balanced)
        raise
