"""OpenAI Chat Completions 封装。"""

from __future__ import annotations

import os
from typing import Any

import httpx
from openai import OpenAI

# 默认对接内网 OpenAI 兼容网关（可用环境变量覆盖）
DEFAULT_OPENAI_BASE_URL = "https://api.gptplus5.com/v1"
# 默认 API key（可用 OPENAI_API_KEY 环境变量覆盖）
DEFAULT_OPENAI_API_KEY = "sk-GHYAHGsHYgOHr9HPKSVJ5t9QA4k5wmg169n1hBuLsrt4HQlB"


def make_client() -> OpenAI:
    key = os.environ.get("OPENAI_API_KEY", DEFAULT_OPENAI_API_KEY).strip()
    if not key:
        raise RuntimeError("请设置环境变量 OPENAI_API_KEY（或使用 llm.py 中默认值）")
    base = os.environ.get("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL).strip()
    header = {"Authorization": f"{key}"}
    http_client = httpx.Client(headers=header)
    return OpenAI(api_key=key, base_url=base, http_client=http_client)


def default_model() -> str:
    return os.environ.get("OPENAI_MODEL", "glm-4.7").strip() or "glm-4.7"


def chat_completion(
    client: OpenAI,
    *,
    model: str,
    system: str,
    user: str,
    response_format_json: bool = True,
) -> str:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if response_format_json:
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    choice = resp.choices[0]
    content = choice.message.content
    if not content:
        raise RuntimeError("模型返回空内容")
    return content
