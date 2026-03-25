"""逻辑二：基于 case 产物合成 slow-think-causal-chain。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from openai import OpenAI

from openai_web_design_runner.embedded_instructions import causal_chain_batch_prompt
from openai_web_design_runner.json_utils import extract_json_object
from openai_web_design_runner.llm import chat_completion, default_model, make_client
from openai_web_design_runner.prompt_loader import load_slow_think_skill, upstream_repo_root


def _log(msg: str) -> None:
    print(f"[causal] {msg}", flush=True)


CAUSAL_SCHEMA_HINT = """
输出 JSON 必须满足以下结构（严格）：
{
  "case_id": "string",
  "domain": "string",
  "pipeline_version": "string",
  "samples": [
    {
      "id": "sample_01",
      "focus": "tech_stack_selection",
      "conversations": [
        {"role": "user", "content": "..."},
        {"role": "assistant", "content": "<think>...</think>..."}
      ]
    }
  ],
  "metadata": {
    "source_case": "string",
    "synth_method": "causal-chain-v2",
    "total_samples": 8-15,
    "stage_files_used": ["..."]
  }
}
禁止使用 decision_anchor/thought/action/rationale 这类替代字段。
"""


def _validate_schema(obj: dict[str, Any]) -> str | None:
    """校验产物是否符合 slow-think-causal-chain 约定结构。"""
    required_top = ["case_id", "domain", "pipeline_version", "samples", "metadata"]
    for k in required_top:
        if k not in obj:
            return f"missing top-level field: {k}"
    if not isinstance(obj["samples"], list):
        return "samples must be a list"
    if not (8 <= len(obj["samples"]) <= 15):
        return "samples length must be between 8 and 15"
    meta = obj["metadata"]
    if not isinstance(meta, dict):
        return "metadata must be an object"
    for mk in ["source_case", "synth_method", "total_samples", "stage_files_used"]:
        if mk not in meta:
            return f"metadata missing field: {mk}"
    if not isinstance(meta["stage_files_used"], list):
        return "metadata.stage_files_used must be a list"
    for i, s in enumerate(obj["samples"]):
        if not isinstance(s, dict):
            return f"samples[{i}] must be an object"
        for sk in ["id", "focus", "conversations"]:
            if sk not in s:
                return f"samples[{i}] missing field: {sk}"
        conv = s["conversations"]
        if not isinstance(conv, list) or len(conv) < 2:
            return f"samples[{i}].conversations must have at least 2 turns"
        for j, turn in enumerate(conv):
            if not isinstance(turn, dict):
                return f"samples[{i}].conversations[{j}] must be an object"
            if "role" not in turn or "content" not in turn:
                return f"samples[{i}].conversations[{j}] missing role/content"
            if turn["role"] not in ("user", "assistant"):
                return f"samples[{i}].conversations[{j}].role must be user/assistant"
    return None


def _chat_json_with_retry(
    cli: OpenAI,
    *,
    model: str,
    system: str,
    user: str,
    max_attempts: int = 3,
) -> tuple[str, dict[str, Any]]:
    last_err: Exception | None = None
    prompt = user
    for attempt in range(1, max_attempts + 1):
        try:
            raw = chat_completion(cli, model=model, system=system, user=prompt, response_format_json=True)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            # 对空内容、限流、网关波动做退避重试
            backoff = min(10 * attempt, 30)
            _log(
                f"request_failed attempt={attempt}/{max_attempts} "
                f"err={type(exc).__name__}: {exc}; sleep={backoff}s"
            )
            time.sleep(backoff)
            continue
        _log(f"raw_json_chars={len(raw)} attempt={attempt}/{max_attempts}")
        try:
            obj = extract_json_object(raw)
            schema_err = _validate_schema(obj)
            if schema_err is None:
                return raw, obj
            _log(f"schema_invalid attempt={attempt} err={schema_err}")
            repair_prompt = (
                "请将下面 JSON 修复为 slow-think-causal-chain 目标结构，保持语义尽量不变。"
                "只输出修复后的 JSON 对象，不要解释。\n\n"
                + CAUSAL_SCHEMA_HINT
                + "\n原始 JSON：\n"
                + raw
            )
            repaired_raw = chat_completion(
                cli,
                model=model,
                system="你是严格 JSON 结构修复器。",
                user=repair_prompt,
                response_format_json=True,
            )
            repaired_obj = extract_json_object(repaired_raw)
            repaired_err = _validate_schema(repaired_obj)
            if repaired_err is None:
                _log(f"schema_repair_ok attempt={attempt}")
                return repaired_raw, repaired_obj
            _log(f"schema_repair_failed attempt={attempt} err={repaired_err}")
            last_err = ValueError(repaired_err)
            prompt = (
                user
                + "\n\n上一次输出结构不符合要求："
                + str(schema_err)
                + "\n请严格按约定 schema 输出。"
                + "\n"
                + CAUSAL_SCHEMA_HINT
            )
            continue
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            _log(f"json_parse_failed attempt={attempt} err={type(exc).__name__}: {exc}")
            prompt = (
                user
                + "\n\n你上一次返回不是合法 JSON。"
                + "请仅返回一个可被 json.loads 解析的 JSON 对象，不要任何额外文字、不要 markdown 代码围栏。"
            )
    assert last_err is not None
    raise last_err


def _read_case_context(case_dir: Path) -> str:
    parts: list[str] = []
    candidates = [
        "meta.json",
        "01_pm/prd.md",
        "01_pm/requirement_spec.json",
        "01_pm/ia_structure.json",
        "02_designer/style_research.md",
        "02_designer/design_brief.md",
        "02_designer/design_system.json",
        "02_designer/component_specs.json",
        "02_designer/visual_effects.json",
        "03_frontend/tech_decision.json",
        "03_frontend/self_review.json",
        "03_frontend/README.md",
        "03_frontend/package.json",
    ]
    for rel in candidates:
        p = case_dir / rel
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        if len(text) > 5000:
            text = text[:3200] + "\n...[truncated]...\n" + text[-1200:]
        parts.append(f"\n## FILE: {rel}\n\n{text}\n")
    return "\n".join(parts)


def _list_frontend_sources(case_dir: Path, max_files: int = 10) -> str:
    root = case_dir / "03_frontend" / "src"
    if not root.is_dir():
        return ""
    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in {".ts", ".tsx", ".js", ".jsx", ".css", ".json", ".md"}:
            files.append(p)
    files = files[:max_files]
    chunks: list[str] = []
    for p in files:
        rel = p.relative_to(case_dir).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        if len(text) > 1800:
            text = text[:1100] + "\n...[truncated]...\n" + text[-400:]
        chunks.append(f"\n## FILE: {rel}\n\n{text}\n")
    return "\n".join(chunks)


def synthesize_causal_chain_for_case(
    case_dir: Path,
    *,
    out_file: Path,
    model: str | None = None,
    client: OpenAI | None = None,
) -> Path:
    """单 case 合成 <case_id>_causal_chains.json。"""
    t0 = time.perf_counter()
    case_dir = case_dir.resolve()
    out_file = out_file.resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)

    skill_text = load_slow_think_skill()
    repo = upstream_repo_root() or Path.cwd()
    skill_abs = str((repo / ".cursor" / "skills" / "slow-think-causal-chain" / "SKILL.md").resolve())
    if not Path(skill_abs).is_file():
        # fallback to bundled path
        skill_abs = str((Path(__file__).resolve().parents[2] / "prompts" / "slow-think-causal-chain" / "SKILL.md").resolve())

    _log(f"case_dir={case_dir}")
    _log(f"out_file={out_file}")
    _log("loading case context ...")
    context = _read_case_context(case_dir)
    src = _list_frontend_sources(case_dir)
    _log(f"context_chars={len(context)}, src_chars={len(src)}")

    system = (
        skill_text
        + "\n\n---\n\n"
        + "你现在在 OpenAI API 环境执行。必须输出单个 JSON 对象，不要 Markdown 代码围栏。"
        + "\n"
        + CAUSAL_SCHEMA_HINT
    )
    user = (
        causal_chain_batch_prompt(
            repo_root=str(repo.resolve()),
            skill_abs=skill_abs,
            case_abs=str(case_dir),
            target_json=str(out_file),
        )
        + "\n\n## 读取到的 case 资料\n"
        + context
        + "\n\n## 读取到的前端源码片段\n"
        + src
        + "\n\n请直接返回最终 JSON 对象，且严格满足上述 schema。"
    )

    cli = client or make_client()
    mdl = model or default_model()
    _log(f"model={mdl}")
    _raw, obj = _chat_json_with_retry(cli, model=mdl, system=system, user=user)
    out_file.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(f"done elapsed={time.perf_counter() - t0:.2f}s")
    return out_file


def discover_case_dirs(cases_root: Path, limit: int = 0) -> list[Path]:
    """对齐 run_cursor_agent_batch_causal_chain.sh 的 case 发现逻辑。"""
    root = cases_root.resolve()
    found: list[Path] = []
    for p in sorted(root.iterdir()):
        if not p.is_dir():
            continue
        if p.name.startswith("."):
            continue
        if p.name in ("slow-think-causal-chain-data", "slow-think-causal-chain- v1"):
            continue
        has_meta = (p / "meta.json").is_file()
        has_pm = (p / "01_pm").is_dir()
        has_designer = (p / "02_designer").is_dir()
        has_frontend = (p / "03_frontend").is_dir()
        if not (has_meta or (has_pm and has_designer and has_frontend)):
            continue
        found.append(p)
        if limit and len(found) >= limit:
            break
    return found

