"""PM -> Designer -> Frontend 编排与落盘。

本模块职责：
1) 组装三阶段 prompt（读取复制过来的 SKILL/agent 文本）
2) 调用 LLM 生成结构化 JSON
3) 将结果落盘为约定目录结构（01_pm / 02_designer / 03_frontend）
4) 提供可续跑能力（from_stage/to_stage）
5) 对“模型偶发非标准 JSON 输出”做兜底修复

实现策略（关键点）：
- 所有阶段统一走 `_chat_json_with_retry`，避免每个阶段重复写容错逻辑
- Frontend 拆为两步：先 manifest，再按 chunk 回传文件内容（降低长 JSON 失败率）
- Frontend 文件内容采用 base64，减少引号/换行导致的 JSON 转义错误
- 全程日志同时打印到 stdout 和 case 内 `pipeline.log`
"""

from __future__ import annotations

import json
import time
import base64
import binascii
import subprocess
from pathlib import Path
from typing import Any

from openai import OpenAI

from openai_web_design_runner.case_utils import (
    build_query_text,
    case_dir_name,
    default_yyyymmdd,
    format_case_id,
)
from openai_web_design_runner.embedded_instructions import API_EXECUTION_NOTE, run_markdown_body
from openai_web_design_runner.json_utils import extract_json_object
from openai_web_design_runner.llm import chat_completion, default_model, make_client
from openai_web_design_runner.prompt_loader import load_web_design_bundle, prompts_root


_LOG_FILE: Path | None = None
_FORBIDDEN_FRONTEND_PREFIXES = ("node_modules/", "dist/", ".next/", "build/")
_REQUIRED_FRONTEND_FILES = ("package.json", "README.md")


def _log(msg: str) -> None:
    """统一日志出口。

    - 控制台实时输出，便于观察执行进度
    - 同步写入当前 case 的 pipeline.log，便于中断后回看
    """
    line = f"[pipeline] {msg}"
    print(line, flush=True)
    if _LOG_FILE is not None:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def _chat_json_with_retry(
    cli: OpenAI,
    *,
    model: str,
    system: str,
    user: str,
    stage: str,
    max_attempts: int = 3,
) -> tuple[str, dict[str, Any]]:
    """请求模型并确保返回可解析 JSON。

    重试链路：
    1) 首次请求正常业务 prompt
    2) 若 JSON 解析失败，先走“JSON 修复回路”（保语义、只修结构）
    3) 修复失败再回退到“要求只返回合法 JSON”的重试 prompt
    4) 超过次数后抛出最后一个错误

    返回：
    - raw: 模型原始文本（可能用于诊断）
    - obj: 已解析 JSON 对象
    """
    last_err: Exception | None = None
    prompt = user
    for attempt in range(1, max_attempts + 1):
        raw = chat_completion(cli, model=model, system=system, user=prompt, response_format_json=True)
        _log(f"stage={stage} raw_json_chars={len(raw)} attempt={attempt}/{max_attempts}")
        try:
            return raw, extract_json_object(raw)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            _log(f"stage={stage} json_parse_failed attempt={attempt} err={type(exc).__name__}: {exc}")
            # 优先走“JSON 修复回路”：让模型仅修复为合法 JSON，而不是重生成内容
            repair_user = (
                "你是 JSON 修复器。请把下面文本修复为一个可被 json.loads 解析的 JSON 对象。"
                "保持语义不变，不要添加解释，不要 markdown 代码围栏，只输出 JSON 对象本身。\n\n"
                f"原始文本如下：\n{raw}"
            )
            try:
                repaired_raw = chat_completion(
                    cli,
                    model=model,
                    system="你只负责 JSON 修复。",
                    user=repair_user,
                    response_format_json=True,
                )
                _log(f"stage={stage} json_repair_chars={len(repaired_raw)} attempt={attempt}/{max_attempts}")
                return repaired_raw, extract_json_object(repaired_raw)
            except Exception as repair_exc:  # noqa: BLE001
                _log(
                    "stage="
                    + stage
                    + f" json_repair_failed attempt={attempt} err={type(repair_exc).__name__}: {repair_exc}"
                )
            prompt = (
                user
                + "\n\n你上一次返回不是合法 JSON。"
                + "请仅返回一个可被 json.loads 解析的 JSON 对象，不要任何额外文字、不要 markdown 代码围栏。"
            )
    assert last_err is not None
    raise last_err


def _write_meta(
    case_root: Path,
    case_id: str,
    pipeline_version: str,
    yyyymmdd: str,
    item: dict[str, Any],
    query_text: str,
    *,
    batch_status: str = "running_openai_pipeline",
) -> None:
    """写 case 元数据文件。

    该文件用于标记：
    - 来源输入信息
    - 当前执行状态（running/completed/dry_run）
    - 后续批处理脚本可读取的关键信息
    """
    meta = {
        "case_id": case_id,
        "pipeline_version": f"v{pipeline_version.lstrip('v')}",
        "generated_date": yyyymmdd,
        "source_type": "openai_web_design_runner",
        "source_file": str(item.get("_source_path", "")),
        "input_summary": query_text[:500],
        "domain": item.get("domain", ""),
        "batch_status": batch_status,
        "notes": "由 openai-web-design-runner 生成；完成后可将 batch_status 改为 completed",
    }
    (case_root / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _ensure_skeleton(case_root: Path) -> None:
    """确保 case 目录骨架存在。"""
    for sub in ("01_pm", "02_designer", "03_frontend"):
        (case_root / sub).mkdir(parents=True, exist_ok=True)
    gitkeep = case_root / "03_frontend" / ".gitkeep"
    if not gitkeep.exists():
        gitkeep.write_text("", encoding="utf-8")


def _system_prompt(phase: str, bundle: dict[str, str]) -> str:
    """按阶段拼装 system prompt。

    公共段：
    - 主 skill 规则
    - 输出结构规范
    - API 环境说明
    阶段段：
    - pm/designer/frontend 对应 agent 文档
    """
    parts = [
        bundle["skill"],
        "\n\n---\n\n## 输出与目录规范\n\n",
        bundle["output_structure"],
        "\n\n---\n\n",
        API_EXECUTION_NOTE,
        "\n\n---\n\n## 当前阶段 Agent 指令\n\n",
    ]
    if phase == "pm":
        parts.append(bundle["pm_agent"])
    elif phase == "designer":
        parts.append(bundle["designer_agent"])
    elif phase == "frontend":
        parts.append(bundle["frontend_agent"])
        parts.append("\n\n---\n\n## 工程防坑\n\n")
        parts.append(bundle["engineering_guardrails"])
    else:
        raise ValueError(f"unknown phase: {phase}")
    return "".join(parts)


def _user_pm(query_text: str) -> str:
    """PM 阶段 user prompt（要求一次返回 3 份结构化产物）。"""
    return f"""你是 PM Agent。请根据下列用户输入完成 STEP 1–4，产出三份交付物。

**必须只输出一个 JSON 对象**（不要 Markdown 围栏），包含三个键：
- `prd_md`：字符串，完整 `prd.md` 正文（Markdown）
- `requirement_spec`：对象，结构与 `pm-agent.md` 中 `requirement_spec.json` 示例一致
- `ia_structure`：对象，结构与 `pm-agent.md` 中 `ia_structure.json` 示例一致

用户输入：

```text
{query_text}
```
"""


def _user_designer(pm_files: dict[str, Any]) -> str:
    """Designer 阶段 user prompt（输入 PM 产物，输出 5 份设计产物）。"""
    req = json.dumps(pm_files["requirement_spec"], ensure_ascii=False, indent=2)
    ia = json.dumps(pm_files["ia_structure"], ensure_ascii=False, indent=2)
    prd = str(pm_files.get("prd_md", ""))[:12000]
    return f"""你是 Designer Agent。上游 PM 产物如下。请完成设计流程并只输出一个 JSON 对象（不要 Markdown 围栏），键为：
- `style_research_md`：字符串
- `design_brief_md`：字符串
- `design_system`：对象（见 designer-agent 的 design_system.json 建议结构）
- `component_specs`：对象
- `visual_effects`：对象（必须包含 `generative_combination`）

## requirement_spec.json

```json
{req}
```

## ia_structure.json

```json
{ia}
```

## prd.md（节选）

```markdown
{prd}
```
"""


def _user_frontend(pm_files: dict[str, Any], ds_files: dict[str, Any]) -> str:
    """Frontend 第 1 步 prompt：只产出 manifest，不产出源码正文。

    目的：先稳定拿到文件清单，再分批生成文件内容。
    """
    req = json.dumps(pm_files["requirement_spec"], ensure_ascii=False, indent=2)[:8000]
    ia = json.dumps(pm_files["ia_structure"], ensure_ascii=False, indent=2)[:6000]
    brief = str(ds_files.get("design_brief_md", ""))[:8000]
    ds = json.dumps(ds_files.get("design_system", {}), ensure_ascii=False, indent=2)[:6000]
    ve = json.dumps(ds_files.get("visual_effects", {}), ensure_ascii=False, indent=2)[:6000]
    cs = json.dumps(ds_files.get("component_specs", {}), ensure_ascii=False, indent=2)[:4000]
    return f"""你是 Frontend Agent。请先输出前端实现计划（不输出具体源码文件内容）。

**只输出一个 JSON 对象**（不要 Markdown 围栏），键为：
- `tech_decision`：对象（结构见 frontend-agent 中 tech_decision.json 建议）
- `self_review`：对象（含 contract_compliance 等）
- `files_manifest`：数组，每项 `{{"path": "相对 03_frontend 根的路径", "purpose": "文件用途"}}`

约束：
- 这是“第 1 步（manifest）”，禁止输出 `files` 的源码正文
- `files_manifest` 需覆盖可运行项目的关键文件（如 `package.json`、`tsconfig.json`、`README.md`、`src/main.tsx`、`src/App.tsx` 等）
- Tailwind v4：遵守 engineering guardrails（globals CSS 使用 @theme 等）

## requirement_spec（节选）

```json
{req}
```

## ia_structure（节选）

```json
{ia}
```

## design_brief.md（节选）

```markdown
{brief}
```

## design_system（节选）

```json
{ds}
```

## visual_effects（节选）

```json
{ve}
```

## component_specs（节选）

```json
{cs}
```
"""


def _user_frontend_files_chunk(
    *,
    files_manifest: list[dict[str, Any]],
    chunk_paths: list[str],
) -> str:
    """Frontend 第 2 步 prompt：按 chunk 路径返回 content_b64。"""
    manifest_json = json.dumps(files_manifest, ensure_ascii=False, indent=2)
    chunk_json = json.dumps(chunk_paths, ensure_ascii=False, indent=2)
    return f"""你正在执行 Frontend 第 2 步：按指定文件列表返回源码内容。

**只输出一个 JSON 对象**（不要 Markdown 围栏），结构必须是：
{{
  "files": [
    {{
      "path": "相对 03_frontend 的路径",
      "content_b64": "UTF-8 文件内容的 base64 编码"
    }}
  ]
}}

硬约束：
- 只返回本批次 `chunk_paths` 中的文件，不能多也不能少
- 必须使用 `content_b64`，不要返回 `content`
- 不要任何解释、不要 markdown 代码围栏、不要额外字段

## 全量文件清单（供一致性参考）
```json
{manifest_json}
```

## 本批次要返回的路径
```json
{chunk_json}
```
"""


def _write_pm(case_root: Path, data: dict[str, Any]) -> None:
    """写入 PM 阶段产物到 01_pm。"""
    (case_root / "01_pm" / "prd.md").write_text(str(data["prd_md"]), encoding="utf-8")
    (case_root / "01_pm" / "requirement_spec.json").write_text(
        json.dumps(data["requirement_spec"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (case_root / "01_pm" / "ia_structure.json").write_text(
        json.dumps(data["ia_structure"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_designer(case_root: Path, data: dict[str, Any]) -> None:
    """写入 Designer 阶段产物到 02_designer。"""
    root = case_root / "02_designer"
    (root / "style_research.md").write_text(str(data["style_research_md"]), encoding="utf-8")
    (root / "design_brief.md").write_text(str(data["design_brief_md"]), encoding="utf-8")
    (root / "design_system.json").write_text(
        json.dumps(data["design_system"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "component_specs.json").write_text(
        json.dumps(data["component_specs"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "visual_effects.json").write_text(
        json.dumps(data["visual_effects"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_frontend(case_root: Path, data: dict[str, Any]) -> None:
    """写入 Frontend 阶段产物到 03_frontend。

    兼容两种内容字段：
    - content_b64: 推荐路径（先解码再写文件）
    - content: 兼容旧格式（直接文本写入）
    """
    fe = case_root / "03_frontend"
    fe.mkdir(parents=True, exist_ok=True)
    (fe / "tech_decision.json").write_text(
        json.dumps(data["tech_decision"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (fe / "self_review.json").write_text(
        json.dumps(data["self_review"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    for item in data.get("files") or []:
        rel = str(item.get("path", "")).lstrip("/")
        if not rel:
            continue
        path = fe / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if item.get("content_b64"):
            b64 = _normalize_b64(str(item["content_b64"]))
            try:
                raw = base64.b64decode(b64, validate=True)
            except binascii.Error as exc:
                raise ValueError(f"invalid content_b64 for path={rel}: {exc}") from exc
            path.write_bytes(raw)
        else:
            path.write_text(str(item.get("content", "")), encoding="utf-8")


def _chunked(seq: list[str], size: int) -> list[list[str]]:
    """将文件列表按固定大小切块。"""
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _normalize_b64(s: str) -> str:
    """去空白并补齐 padding，降低模型输出轻微格式偏差的影响。"""
    compact = "".join(s.split())
    pad_len = (-len(compact)) % 4
    if pad_len:
        compact += "=" * pad_len
    return compact


def _validate_chunk_files(files: list[dict[str, Any]], expected_paths: list[str]) -> str | None:
    """校验 chunk 返回的路径与 base64；返回错误信息，None 表示通过。"""
    returned = {str(x.get("path", "")).lstrip("/") for x in files if isinstance(x, dict)}
    expected = set(expected_paths)
    if returned != expected:
        missing = sorted(expected - returned)
        extra = sorted(returned - expected)
        return f"chunk 文件不匹配: missing={missing}, extra={extra}"

    for x in files:
        if not isinstance(x, dict):
            return "chunk 中存在非对象文件项"
        p = str(x.get("path", "")).lstrip("/")
        b64 = x.get("content_b64")
        if not b64:
            return f"path={p} 缺少 content_b64"
        try:
            base64.b64decode(_normalize_b64(str(b64)), validate=True)
        except binascii.Error as exc:
            return f"path={p} 的 content_b64 非法: {exc}"
    return None


def _validate_manifest_paths(paths: list[str]) -> str | None:
    """校验 frontend manifest 路径，避免危险路径和无效产物。"""
    clean_paths = [p.strip() for p in paths if p.strip()]
    if len(set(clean_paths)) != len(clean_paths):
        return "manifest 存在重复 path"
    for required in _REQUIRED_FRONTEND_FILES:
        if required not in clean_paths:
            return f"manifest 缺少必需文件: {required}"
    for p in clean_paths:
        if p.startswith("/") or p.startswith("../") or "/../" in p:
            return f"manifest path 非法: {p}"
        if any(p.startswith(prefix) for prefix in _FORBIDDEN_FRONTEND_PREFIXES):
            return f"manifest path 不允许: {p}"
    return None


def _validate_frontend_files_semantics(fe_root: Path) -> None:
    """校验 frontend 关键文件语义（重点是 package.json）。"""
    pkg_path = fe_root / "package.json"
    if not pkg_path.is_file():
        raise ValueError("03_frontend 缺少 package.json")
    for required in _REQUIRED_FRONTEND_FILES:
        if not (fe_root / required).is_file():
            raise ValueError(f"03_frontend 缺少必需文件: {required}")

    try:
        pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"package.json 不是合法 JSON: {exc}") from exc
    if not isinstance(pkg, dict):
        raise ValueError("package.json 顶层必须是对象")
    if not str(pkg.get("name", "")).strip():
        raise ValueError("package.json 缺少 name")
    scripts = pkg.get("scripts")
    if not isinstance(scripts, dict):
        raise ValueError("package.json 缺少 scripts 对象")
    if not str(scripts.get("dev", "")).strip():
        raise ValueError("package.json scripts 缺少 dev")


def _run_npm_install_probe(fe_root: Path) -> str | None:
    """执行 npm dry-run 探针，返回错误字符串；None 表示通过。"""
    try:
        proc = subprocess.run(
            [
                "npm",
                "install",
                "--dry-run",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ],
            cwd=str(fe_root),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except FileNotFoundError as exc:
        return f"npm 不可用: {exc}"
    except subprocess.TimeoutExpired:
        return "npm install --dry-run 超时（180s）"

    if proc.returncode == 0:
        return None
    msg = (proc.stderr or proc.stdout or "").strip()
    if len(msg) > 4000:
        msg = msg[:3200] + "\n...[truncated]...\n" + msg[-600:]
    return f"npm install dry-run 失败（exit={proc.returncode}）:\n{msg}"


def _user_frontend_repair_files(
    *,
    files_manifest: list[dict[str, Any]],
    repair_paths: list[str],
    error_reason: str,
    existing_files: dict[str, str],
) -> str:
    """Frontend 修复 prompt：仅修指定文件，不重建整个项目。"""
    manifest_json = json.dumps(files_manifest, ensure_ascii=False, indent=2)
    repair_json = json.dumps(repair_paths, ensure_ascii=False, indent=2)
    existing_json = json.dumps(existing_files, ensure_ascii=False, indent=2)
    return f"""你正在执行 Frontend 修复步骤。请只修复指定文件，其他文件保持不变。

**只输出一个 JSON 对象**（不要 Markdown 围栏），结构必须是：
{{
  "files": [
    {{
      "path": "相对 03_frontend 的路径",
      "content_b64": "UTF-8 文件内容的 base64 编码"
    }}
  ]
}}

硬约束：
- 只返回 repair_paths 中的文件，不能多也不能少
- 必须使用 content_b64，不要返回 content
- 不要任何解释、不要额外字段

## 当前错误
```text
{error_reason}
```

## 全量文件清单（供一致性参考）
```json
{manifest_json}
```

## 需要修复的路径
```json
{repair_json}
```

## 现有文件内容（原文）
```json
{existing_json}
```
"""


def _repair_frontend_installability(
    *,
    cli: OpenAI,
    model: str,
    system: str,
    case_root: Path,
    files_manifest: list[dict[str, Any]],
    max_attempts: int = 3,
) -> None:
    """当 npm 探针失败时，定点修复关键文件并重试。"""
    fe_root = case_root / "03_frontend"
    repair_paths = ["package.json"]
    if (fe_root / "tsconfig.json").is_file():
        repair_paths.append("tsconfig.json")

    last_err = ""
    for attempt in range(1, max_attempts + 1):
        _validate_frontend_files_semantics(fe_root)
        install_err = _run_npm_install_probe(fe_root)
        if install_err is None:
            _log(f"stage=Frontend install_probe_ok attempt={attempt}")
            return
        last_err = install_err
        _log(f"stage=Frontend install_probe_failed attempt={attempt} err={install_err[:200]}")

        existing_files: dict[str, str] = {}
        for rel in repair_paths:
            p = fe_root / rel
            if p.is_file():
                existing_files[rel] = p.read_text(encoding="utf-8", errors="replace")
            else:
                existing_files[rel] = ""
        repair_user = _user_frontend_repair_files(
            files_manifest=files_manifest,
            repair_paths=repair_paths,
            error_reason=install_err,
            existing_files=existing_files,
        )
        _raw_fix, fix_data = _chat_json_with_retry(
            cli,
            model=model,
            system=system,
            user=repair_user,
            stage=f"Frontend(repair:{attempt})",
        )
        files = fix_data.get("files") or []
        if not isinstance(files, list):
            raise ValueError("Frontend 修复输出 files 不是数组")
        err = _validate_chunk_files(files, repair_paths)
        if err is not None:
            raise ValueError(f"Frontend 修复输出非法: {err}")
        for item in files:
            rel = str(item.get("path", "")).lstrip("/")
            dst = fe_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            b64 = _normalize_b64(str(item["content_b64"]))
            try:
                raw = base64.b64decode(b64, validate=True)
            except binascii.Error as exc:
                raise ValueError(f"Frontend 修复 content_b64 非法 path={rel}: {exc}") from exc
            dst.write_bytes(raw)

    raise ValueError(f"Frontend 安装探针多次修复后仍失败: {last_err}")


def _read_pm(case_root: Path) -> dict[str, Any]:
    """续跑时读取已存在 PM 产物。"""
    pm = case_root / "01_pm"
    return {
        "prd_md": (pm / "prd.md").read_text(encoding="utf-8"),
        "requirement_spec": json.loads((pm / "requirement_spec.json").read_text(encoding="utf-8")),
        "ia_structure": json.loads((pm / "ia_structure.json").read_text(encoding="utf-8")),
    }


def _read_designer(case_root: Path) -> dict[str, Any]:
    """续跑时读取已存在 Designer 产物。"""
    ds = case_root / "02_designer"
    return {
        "style_research_md": (ds / "style_research.md").read_text(encoding="utf-8"),
        "design_brief_md": (ds / "design_brief.md").read_text(encoding="utf-8"),
        "design_system": json.loads((ds / "design_system.json").read_text(encoding="utf-8")),
        "component_specs": json.loads((ds / "component_specs.json").read_text(encoding="utf-8")),
        "visual_effects": json.loads((ds / "visual_effects.json").read_text(encoding="utf-8")),
    }


def write_run_artifact(
    case_root: Path,
    *,
    case_folder_name: str,
    case_id: str,
    query_text: str,
    batch_no_pause: bool,
    skill_abs: str,
) -> None:
    """写入 00_RUN_WEB_DESIGN_PIPELINE.md。

    该文件对齐原仓 `batch_web_design_pipeline.py` 生成格式，便于人工审阅与对照。
    """
    rel_out = case_root.name
    pr = prompts_root()
    skill_rel = "web-design-pipeline/SKILL.md"
    if (Path(skill_abs).resolve()).is_file():
        try:
            skill_rel = str(Path(skill_abs).relative_to(pr))
        except ValueError:
            skill_rel = skill_rel
    body = run_markdown_body(
        case_folder_name=case_folder_name,
        case_id=case_id,
        rel_out_posix=rel_out,
        skill_rel=skill_rel,
        output_structure_rel="web-design-pipeline/references/output-structure.md",
        pm_rel="web-design-pipeline/agents/pm-agent.md",
        designer_rel="web-design-pipeline/agents/designer-agent.md",
        frontend_rel="web-design-pipeline/agents/frontend-agent.md",
        skill_abs=skill_abs,
        query_text=query_text,
        batch_mode_no_pause=batch_no_pause,
    )
    (case_root / "00_RUN_WEB_DESIGN_PIPELINE.md").write_text(body, encoding="utf-8")


def run_pipeline_for_item(
    item: dict[str, Any],
    *,
    out_root: Path,
    pipeline_version: str = "4",
    yyyymmdd: str | None = None,
    batch_no_pause: bool = True,
    model: str | None = None,
    client: OpenAI | None = None,
    from_stage: str = "pm",
    to_stage: str = "frontend",
) -> Path:
    """单条 case 主流程。

    支持三种执行方式：
    - 全量跑：pm -> designer -> frontend
    - 续跑：例如 from=designer, to=frontend（复用 PM）
    - 单阶段：例如 from=frontend, to=frontend

    返回值：
    - case_root 路径（用于后续 causal-chain 阶段继续处理）
    """
    global _LOG_FILE
    t0 = time.perf_counter()
    ymd = yyyymmdd or default_yyyymmdd()
    pv = str(pipeline_version).lstrip("v")

    if int(item.get("id") or 0) == 0 and item.get("_source_path") == "cli--user-text":
        case_id = str(item["domain"])
    else:
        case_id = format_case_id(item.get("id"), str(item.get("domain", "")))

    folder = case_dir_name(case_id, pv, ymd)
    case_root = (out_root.resolve() / folder)
    _LOG_FILE = case_root / "pipeline.log"
    _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _LOG_FILE.write_text("", encoding="utf-8")
    _log(f"case_id={case_id}, folder={folder}")
    _log(f"output_dir={case_root}")
    case_root.mkdir(parents=True, exist_ok=True)
    _ensure_skeleton(case_root)

    query_text = build_query_text(item)
    _log(f"query_chars={len(query_text)}")
    _write_meta(case_root, case_id, pv, ymd, item, query_text)

    bundle = load_web_design_bundle()
    skill_abs = str((prompts_root() / "web-design-pipeline" / "SKILL.md").resolve())
    write_run_artifact(
        case_root,
        case_folder_name=folder,
        case_id=case_id,
        query_text=query_text,
        batch_no_pause=batch_no_pause,
        skill_abs=skill_abs,
    )

    cli = client or make_client()
    mdl = model or default_model()
    _log(f"model={mdl}")
    stages = ["pm", "designer", "frontend"]
    if from_stage not in stages or to_stage not in stages:
        raise ValueError("from_stage/to_stage 必须是 pm|designer|frontend")
    if stages.index(from_stage) > stages.index(to_stage):
        raise ValueError("from_stage 不能晚于 to_stage")
    _log(f"stage_range={from_stage}->{to_stage}")

    # ----------------------------
    # PM 阶段：产出需求规格与信息架构
    # ----------------------------
    if stages.index(from_stage) <= stages.index("pm") <= stages.index(to_stage):
        pm_start = time.perf_counter()
        _log("stage=PM start")
        sys_pm = _system_prompt("pm", bundle)
        _raw_pm, pm_data = _chat_json_with_retry(
            cli, model=mdl, system=sys_pm, user=_user_pm(query_text), stage="PM"
        )
        _write_pm(case_root, pm_data)
        _log(f"stage=PM done elapsed={time.perf_counter() - pm_start:.2f}s")
    else:
        _log("stage=PM reuse_existing")
        pm_data = _read_pm(case_root)

    if to_stage == "pm":
        _log(f"completed total_elapsed={time.perf_counter() - t0:.2f}s")
        return case_root

    # ----------------------------
    # Designer 阶段：产出设计系统与组件规范
    # ----------------------------
    if stages.index(from_stage) <= stages.index("designer") <= stages.index(to_stage):
        d_start = time.perf_counter()
        _log("stage=Designer start")
        sys_d = _system_prompt("designer", bundle)
        _raw_d, d_data = _chat_json_with_retry(
            cli,
            model=mdl,
            system=sys_d,
            user=_user_designer(pm_data),
            stage="Designer",
        )
        _write_designer(case_root, d_data)
        _log(f"stage=Designer done elapsed={time.perf_counter() - d_start:.2f}s")
    else:
        _log("stage=Designer reuse_existing")
        d_data = _read_designer(case_root)

    if to_stage == "designer":
        _log(f"completed total_elapsed={time.perf_counter() - t0:.2f}s")
        return case_root

    # ----------------------------
    # Frontend 阶段（两步）
    # 1) 先拿 manifest（文件清单）
    # 2) 再分 chunk 拉取每批文件正文（base64）
    # ----------------------------
    f_start = time.perf_counter()
    _log("stage=Frontend start")
    sys_f = _system_prompt("frontend", bundle)
    _raw_f, f_manifest_data = _chat_json_with_retry(
        cli,
        model=mdl,
        system=sys_f,
        user=_user_frontend(pm_data, d_data),
        stage="Frontend(manifest)",
    )
    files_manifest = f_manifest_data.get("files_manifest") or []
    if not isinstance(files_manifest, list) or not files_manifest:
        raise ValueError("Frontend manifest 缺少 files_manifest 或为空")
    chunk_paths = [
        str(x.get("path", "")).lstrip("/")
        for x in files_manifest
        if isinstance(x, dict) and str(x.get("path", "")).strip()
    ]
    if not chunk_paths:
        raise ValueError("Frontend manifest 中没有有效 path")
    manifest_err = _validate_manifest_paths(chunk_paths)
    if manifest_err is not None:
        raise ValueError(f"Frontend manifest 非法: {manifest_err}")
    _log(f"stage=Frontend manifest_files={len(chunk_paths)}")

    all_files: list[dict[str, Any]] = []
    chunks = _chunked(chunk_paths, 8)
    for idx, ch in enumerate(chunks, start=1):
        _log(f"stage=Frontend chunk_start index={idx}/{len(chunks)} size={len(ch)}")
        chunk_user = _user_frontend_files_chunk(files_manifest=files_manifest, chunk_paths=ch)
        last_err = ""
        files: list[dict[str, Any]] = []
        for sub_try in range(1, 4):
            _raw_chunk, chunk_data = _chat_json_with_retry(
                cli,
                model=mdl,
                system=sys_f,
                user=chunk_user,
                stage=f"Frontend(chunk:{idx}/try:{sub_try})",
            )
            maybe_files = chunk_data.get("files") or []
            if not isinstance(maybe_files, list):
                last_err = "chunk 返回 files 不是数组"
                chunk_user += "\n\n你上次返回里 files 不是数组。请严格按约定返回。"
                _log(f"stage=Frontend chunk_retry index={idx} try={sub_try} reason={last_err}")
                continue
            files = maybe_files
            err = _validate_chunk_files(files, ch)
            if err is None:
                break
            last_err = err
            chunk_user += (
                "\n\n你上一次 chunk 输出未通过校验："
                + err
                + "\n请只返回该 chunk 的合法 JSON，确保每个 content_b64 可被 base64 严格解码（含正确 padding）。"
            )
            _log(f"stage=Frontend chunk_retry index={idx} try={sub_try} reason={err}")
        else:
            raise ValueError(f"Frontend chunk={idx} 多次重试失败: {last_err}")

        all_files.extend(files)
        _log(f"stage=Frontend chunk_done index={idx}/{len(chunks)}")

    f_data = {
        "tech_decision": f_manifest_data.get("tech_decision") or {},
        "self_review": f_manifest_data.get("self_review") or {},
        "files": all_files,
    }
    _write_frontend(case_root, f_data)
    _repair_frontend_installability(
        cli=cli,
        model=mdl,
        system=sys_f,
        case_root=case_root,
        files_manifest=files_manifest,
        max_attempts=3,
    )
    _log(f"stage=Frontend files_written={len(all_files)}")
    _log(f"stage=Frontend done elapsed={time.perf_counter() - f_start:.2f}s")

    # 全部完成后回写 meta 状态
    meta_path = case_root / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["batch_status"] = "completed"
    td = f_data.get("tech_decision") or {}
    stack = td.get("selected_stack") or {}
    if isinstance(stack, dict) and stack.get("framework"):
        meta["selected_stack"] = stack.get("framework")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    _log(f"completed total_elapsed={time.perf_counter() - t0:.2f}s")
    return case_root


def prepare_case_skeleton(
    item: dict[str, Any],
    *,
    out_root: Path,
    pipeline_version: str = "4",
    yyyymmdd: str | None = None,
    batch_no_pause: bool = True,
) -> tuple[Path, str]:
    """仅建壳模式（不请求模型）。

    适用于：
    - 快速检查 case 命名与目录结构是否正确
    - 与原仓批处理脚本做行为对照
    """
    ymd = yyyymmdd or default_yyyymmdd()
    pv = str(pipeline_version).lstrip("v")

    if int(item.get("id") or 0) == 0 and item.get("_source_path") == "cli--user-text":
        case_id = str(item["domain"])
    else:
        case_id = format_case_id(item.get("id"), str(item.get("domain", "")))

    folder = case_dir_name(case_id, pv, ymd)
    case_root = (out_root.resolve() / folder)
    case_root.mkdir(parents=True, exist_ok=True)
    _ensure_skeleton(case_root)

    query_text = build_query_text(item)
    _write_meta(case_root, case_id, pv, ymd, item, query_text, batch_status="dry_run_skeleton")
    skill_abs = str((prompts_root() / "web-design-pipeline" / "SKILL.md").resolve())
    write_run_artifact(
        case_root,
        case_folder_name=folder,
        case_id=case_id,
        query_text=query_text,
        batch_no_pause=batch_no_pause,
        skill_abs=skill_abs,
    )
    return case_root, query_text


def cursor_equivalent_prompt(*, repo_root: str, case_root: Path) -> str:
    """返回与原仓 run_cursor_agent_batch.sh 等价的提示文本。"""
    from openai_web_design_runner.embedded_instructions import cursor_batch_wrapper_prompt

    run_file = case_root / "00_RUN_WEB_DESIGN_PIPELINE.md"
    return cursor_batch_wrapper_prompt(repo_root=repo_root, run_file_abs=str(run_file.resolve()))
