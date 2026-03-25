"""与 ui-data-synth-pipeline 中 shell/Python 编排等价的提示片段（非 SKILL 正文）。"""


def cursor_batch_wrapper_prompt(*, repo_root: str, run_file_abs: str) -> str:
    """对应 scripts/run_cursor_agent_batch.sh 中 PROMPT 变量。"""
    return f"""工作区为仓库根目录: {repo_root}

请完整阅读并按以下文件中的指令执行 Web Design Pipeline（PM → Designer → Frontend），所有产物写入该 case 目录下的 01_pm、02_designer、03_frontend，严格遵守文档中的技能与 output-structure 要求。

必须首先打开并遵循的文件：
{run_file_abs}"""


def run_markdown_body(
    *,
    case_folder_name: str,
    case_id: str,
    rel_out_posix: str,
    skill_rel: str,
    output_structure_rel: str,
    pm_rel: str,
    designer_rel: str,
    frontend_rel: str,
    skill_abs: str,
    query_text: str,
    batch_mode_no_pause: bool,
) -> str:
    """对应 scripts/batch_web_design_pipeline.write_run_markdown 生成的正文。"""
    pause_note = (
        "**批量模式**：请连续执行 PM → Designer → Frontend 三个阶段，**不要在 PM 结束后停下来等待用户确认**。\n"
        if batch_mode_no_pause
        else "（若严格按 SKILL 默认流程，PM 完成后可询问用户是否继续；批量跑批建议开启脚本的 `--batch-no-pause`）\n"
    )
    return f"""# Web Design Pipeline — 本 Case 执行说明

**Case 目录名**：`{case_folder_name}`  
**case_id**：`{case_id}`  
**输出根路径**（相对仓库）：`{rel_out_posix}/`

## 1. 必须先读的技能与规范

1. `{skill_rel}` — **web-design-pipeline** 主技能（总流程、纪律、交付物）
2. `{output_structure_rel}` — 目录与文件命名（**必须遵守**）
3. 分阶段 Agent（按顺序阅读并执行）：
   - `{pm_rel}`
   - `{designer_rel}`
   - `{frontend_rel}`

技能绝对路径（本机）：`{skill_abs}`

## 2. 批量执行约定

{pause_note}

- 禁止「一口气」把三阶段全部臆造完：每阶段按 SKILL 要求思考、检索（如 WebSearch / 脚本）、再写入文件。
- Designer 阶段须真实走 inspiration 与 ui-ux-pro-max 等工作流，不得凭空编造趋势。
- Frontend 须为 **TypeScript + 组件框架** 的可运行工程，交付物写入本目录下的 `03_frontend/`。

## 3. 本 Case 输入（交给 PM Agent 的原始需求）

```text
{query_text}
```

## 4. 必须落盘的结构（完成后自检）

在 **`{rel_out_posix}/`** 下：

- `meta.json`（可更新 `batch_status`、栈与设计摘要等字段）
- `01_pm/prd.md`、`01_pm/requirement_spec.json`、`01_pm/ia_structure.json`
- `02_designer/style_research.md`、`02_designer/design_brief.md`、`02_designer/design_system.json`、`02_designer/component_specs.json`、`02_designer/visual_effects.json`
- `03_frontend/` 完整可运行项目（含 `package.json`、`tech_decision.json`、`self_review.json` 等）

## 5. 完成后

将 `meta.json` 中 `batch_status` 改为 `completed`，并简要记录 `selected_stack` / `design_style` 等（与仓库中其他 case 的 meta 对齐即可）。

---
*本文件由 `openai-web-design-runner` 按 `batch_web_design_pipeline.py` 模板生成。*
"""


API_EXECUTION_NOTE = """## 当前运行环境（OpenAI API 编排器注入）

本回合由程序调用 OpenAI API 执行，**没有** Cursor/Claude 的 `WebSearch`、`Shell`、MCP 等工具。

- 在 `style_research.md` 等文档中，若无法做实时检索，请**明确标注**依据为常识与给定输入，并列出若具备检索能力时建议补充的查询方向。
- 仍须遵守各 Agent 文档中的结构与验收要求；不得因无工具而省略交付物文件。
- Frontend 仍须输出可 `npm install && npm run dev` 的多文件 TypeScript 项目；若单次响应长度不足，在 JSON 的 `_continuation` 字段说明未完部分（本编排器可后续扩展多轮补全）。
"""


def causal_chain_batch_prompt(
    *,
    repo_root: str,
    skill_abs: str,
    case_abs: str,
    target_json: str,
) -> str:
    """对应 run_cursor_agent_batch_causal_chain.sh 的 PROMPT 结构。"""
    return f"""工作区为仓库根目录: {repo_root}

请为以下 case 目录执行 slow-think-causal-chain 数据合成，并将结果写入指定文件。

必须首先打开并严格遵循的文件：
{skill_abs}

case 目录（读取其全阶段产物）：
{case_abs}

输出文件（覆盖写入）：
{target_json}

要求：
1) 严格按 skill 产出单个 JSON 对象，包含 samples 与 metadata。
2) sample 数量 8-15，覆盖多种决策锚点，并满足 negative/比较/否定推理等约束。
3) 所有样本共享同一个 user prompt。
4) 只修改这一个输出文件，不改动其他项目文件。"""
