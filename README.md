# openai-web-design-runner

用 **OpenAI Chat Completions API** 程序化驱动与 `ui-data-synth-pipeline` 中 **web-design-pipeline** 一致的 **PM → Designer → Frontend** 流程：读取同名提示词、分三阶段调用模型、将产物写入 `01_pm/`、`02_designer/`、`03_frontend/`。

---

## 与原仓库逻辑的对应关系

| 原仓库 | 本项目的等价物 |
|--------|------------------|
| `batch_web_design_pipeline.py` 的 `build_query_text()`：**优先 `original_example_text`** | `case_utils.build_query_text()`（行为一致） |
| `write_run_markdown()` 生成的 `00_RUN_WEB_DESIGN_PIPELINE.md` | `embedded_instructions.run_markdown_body()` + `runner.write_run_artifact()` |
| `run_cursor_agent_batch.sh` 里传给 `cursor agent -p --force` 的 `PROMPT` | `embedded_instructions.cursor_batch_wrapper_prompt()`；完整跑完后可用 CLI `--print-cursor-equiv` 打印对照 |
| Agent 阅读的 `SKILL.md`、`agents/*.md`、`output-structure.md` | 复制在 `prompts/web-design-pipeline/`（见 `prompts/SOURCE_MAP.md`）；或通过 `UI_DATA_SYNTH_PIPELINE_ROOT` 指向原仓库 `.agents/skills` 使用最新版 |

**API 环境说明**：Designer 原文要求 `WebSearch` + `search.py`；本编排器在 `embedded_instructions.API_EXECUTION_NOTE` 中注入「无工具」说明，由模型在文档中标注依据与局限。

---

## 提示词文件布局

```
prompts/
├── SOURCE_MAP.md                    # 与 ui-data-synth-pipeline 的路径对照
└── web-design-pipeline/
    ├── SKILL.md
    ├── references/
    │   ├── output-structure.md
    │   └── engineering-guardrails.md
    └── agents/
        ├── pm-agent.md
        ├── designer-agent.md
        └── frontend-agent.md
```

---

## 安装与运行

```bash
cd openai-web-design-runner
python -m venv .venv && source .venv/bin/activate
pip install -e .
# 默认已指向内网兼容网关（见 src/openai_web_design_runner/llm.py）
# OPENAI_BASE_URL=http://10.90.91.100:9000/v1
# OPENAI_API_KEY=empty
export OPENAI_MODEL=gpt-4o          # 可选，默认 gpt-4o
# 使用官方 OpenAI 时再设置：OPENAI_BASE_URL=https://api.openai.com/v1 与真实 OPENAI_API_KEY
```

**仅建壳（不调 API，与 batch_web_design_pipeline 类似）**：

```bash
python -m openai_web_design_runner \
  --dry-run-skeleton \
  --out-root ./outputs \
  --inputs /path/to/ui-data-synth-pipeline/test_data/example_inputs_5.json \
  --index 0
```

**完整三阶段（需有效 API Key）**：

```bash
python -m openai_web_design_runner \
  --out-root ./outputs \
  --inputs /path/to/example_inputs_5.json \
  --index 0
```

**单条自然语言**：

```bash
python -m openai_web_design_runner --out-root ./outputs --user-text "你的需求……"
```

**打印与 `run_cursor_agent_batch.sh` 等价的提示（路径需按本机改）**：

```bash
python -m openai_web_design_runner --out-root ./outputs --user-text "demo" \
  --print-cursor-equiv --repo-root-for-print /path/to/ui-data-synth-pipeline
```

---

## 实现说明

- **PM**：`response_format=json_object`，键 `prd_md`、`requirement_spec`、`ia_structure`。
- **Designer**：键 `style_research_md`、`design_brief_md`、`design_system`、`component_specs`、`visual_effects`。
- **Frontend**：键 `tech_decision`、`self_review`、`files`（相对 `03_frontend/` 的路径与内容列表）。

Frontend 单次响应可能受长度限制；大项目可后续改为多轮补全或分文件生成。

---

## 环境变量

| 变量 | 含义 |
|------|------|
| `OPENAI_API_KEY` | 默认使用 `llm.py` 中配置值；也可通过环境变量覆盖 |
| `OPENAI_BASE_URL` | 默认 `https://api.gptplus5.com/v1` |
| `OPENAI_MODEL` | 默认 `glm-4.6` |
| `UI_DATA_SYNTH_PIPELINE_ROOT` | 可选；若设置且存在 `.agents/skills`，则从该仓库读提示词，而非本仓库 `prompts/` |
