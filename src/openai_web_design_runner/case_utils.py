"""与 ui-data-synth-pipeline/scripts/batch_web_design_pipeline.py 对齐的 case 命名与 query 构建。"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any


def domain_slug(domain: str) -> str:
    domain = (domain or "").strip()
    m = re.search(r"\(([A-Za-z0-9][A-Za-z0-9\s\-&/]*)\)", domain)
    if m:
        s = m.group(1).strip().lower()
        s = re.sub(r"[\s_/]+", "-", s)
        s = re.sub(r"[^a-z0-9\-]", "", s)
        s = re.sub(r"-+", "-", s).strip("-")
        return s or "case"
    parts = re.findall(r"[A-Za-z][A-Za-z0-9\-]*", domain)
    if parts:
        return "-".join(p.lower() for p in parts[:4])
    h = abs(hash(domain)) % 10_000_000
    return f"domain-{h}"


def format_case_id(numeric_id: Any, domain: str) -> str:
    try:
        n = int(numeric_id)
        prefix = f"{n:03d}"
    except (TypeError, ValueError):
        prefix = re.sub(r"[^a-zA-Z0-9]+", "-", str(numeric_id)).strip("-").lower() or "000"
    return f"{prefix}_{domain_slug(domain)}"


def slug_from_text(text: str) -> str:
    text = (text or "").lower()
    words = re.findall(r"[a-z][a-z0-9]{2,}", text)
    if len(words) >= 2:
        return "-".join(words[:4])
    return "custom-query"


def case_dir_name(case_id: str, pipeline_version: str, yyyymmdd: str) -> str:
    ver = pipeline_version.lstrip("v") if pipeline_version.startswith("v") else pipeline_version
    return f"{case_id}@v{ver}_{yyyymmdd}"


def load_items(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    if isinstance(data, list):
        return data
    raise ValueError("输入 JSON 顶层必须是数组")


def build_query_text(item: dict[str, Any]) -> str:
    """优先使用 original_example_text；否则拼接 domain/user_req。"""
    if item.get("original_example_text"):
        return str(item["original_example_text"]).strip()
    parts = []
    if item.get("domain"):
        parts.append(f"领域：{item['domain']}")
    if item.get("user_req"):
        parts.append(f"核心痛点/主题：{item['user_req']}")
    return "\n".join(parts) if parts else json.dumps(item, ensure_ascii=False)


def default_yyyymmdd() -> str:
    return date.today().strftime("%Y%m%d")
