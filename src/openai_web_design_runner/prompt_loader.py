"""加载打包的 prompts（或从 UI_DATA_SYNTH_PIPELINE_ROOT 覆盖）。"""

from __future__ import annotations

import os
from pathlib import Path


def _bundled_prompts_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "prompts"


def prompts_root() -> Path:
    """优先环境变量 UI_DATA_SYNTH_PIPELINE_ROOT/.agents/skills，否则使用本仓库 prompts/。"""
    root = os.environ.get("UI_DATA_SYNTH_PIPELINE_ROOT", "").strip()
    if root:
        p = Path(root) / ".agents" / "skills"
        if p.is_dir():
            return p
    return _bundled_prompts_dir()


def upstream_repo_root() -> Path | None:
    """返回 UI_DATA_SYNTH_PIPELINE_ROOT（若存在）。"""
    root = os.environ.get("UI_DATA_SYNTH_PIPELINE_ROOT", "").strip()
    if not root:
        return None
    p = Path(root)
    return p if p.is_dir() else None


def read_text(rel: str) -> str:
    """rel 如 web-design-pipeline/SKILL.md（相对于 prompts_root）。"""
    base = prompts_root()
    path = base / rel
    if not path.is_file():
        raise FileNotFoundError(f"找不到提示词文件: {path}")
    return path.read_text(encoding="utf-8")


def load_web_design_bundle() -> dict[str, str]:
    """加载管线编排所需正文。"""
    prefix = "web-design-pipeline"
    return {
        "skill": read_text(f"{prefix}/SKILL.md"),
        "output_structure": read_text(f"{prefix}/references/output-structure.md"),
        "engineering_guardrails": read_text(f"{prefix}/references/engineering-guardrails.md"),
        "pm_agent": read_text(f"{prefix}/agents/pm-agent.md"),
        "designer_agent": read_text(f"{prefix}/agents/designer-agent.md"),
        "frontend_agent": read_text(f"{prefix}/agents/frontend-agent.md"),
    }


def load_slow_think_skill() -> str:
    """加载 slow-think-causal-chain 的 SKILL.md。"""
    repo = upstream_repo_root()
    if repo is not None:
        upstream = repo / ".cursor" / "skills" / "slow-think-causal-chain" / "SKILL.md"
        if upstream.is_file():
            return upstream.read_text(encoding="utf-8")
    bundled = _bundled_prompts_dir() / "slow-think-causal-chain" / "SKILL.md"
    if bundled.is_file():
        return bundled.read_text(encoding="utf-8")
    raise FileNotFoundError("找不到 slow-think-causal-chain/SKILL.md")
