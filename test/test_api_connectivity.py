#!/usr/bin/env python3
"""最小化 API 连通性测试脚本。

用法：
  cd /Users/chenqiaobing/Desktop/proj/openai-web-design-runner
  .venv/bin/python test/test_api_connectivity.py
"""

from __future__ import annotations

from openai_web_design_runner.llm import default_model, make_client


def mask(value: str) -> str:
    if len(value) <= 12:
        return value
    return f"{value[:6]}...{value[-4:]}"


def main() -> int:
    client = make_client()
    # model = default_model()
    model = 'claude-opus-4-6'
    base_url = str(getattr(client, "base_url", ""))
    api_key = str(getattr(client, "api_key", ""))

    print(f"base_url={base_url}")
    print(f"model={model}")
    print(f"api_key={api_key}")

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "请只回复: ok"}],
            max_tokens=8,
        )
        content = (resp.choices[0].message.content or "").strip()
        print(f"status=ok, reply={content!r}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"status=error, type={type(exc).__name__}, detail={exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
