# 提示词来源

以下文件从 `ui-data-synth-pipeline` 复制，便于在无 Cursor Agent 环境下用 OpenAI API 执行同一套 PM → Designer → Frontend 流程。

| 本仓库路径 | 源路径（相对 ui-data-synth-pipeline 根目录） |
|------------|---------------------------------------------|
| `web-design-pipeline/SKILL.md` | `.agents/skills/web-design-pipeline/SKILL.md` |
| `web-design-pipeline/references/output-structure.md` | `.agents/skills/web-design-pipeline/references/output-structure.md` |
| `web-design-pipeline/references/engineering-guardrails.md` | `.agents/skills/web-design-pipeline/references/engineering-guardrails.md` |
| `web-design-pipeline/agents/pm-agent.md` | `.agents/skills/web-design-pipeline/agents/pm-agent.md` |
| `web-design-pipeline/agents/designer-agent.md` | `.agents/skills/web-design-pipeline/agents/designer-agent.md` |
| `web-design-pipeline/agents/frontend-agent.md` | `.agents/skills/web-design-pipeline/agents/frontend-agent.md` |
| `slow-think-causal-chain/SKILL.md` | `.cursor/skills/slow-think-causal-chain/SKILL.md` |

编排层字符串（`CURSOR_BATCH_WRAPPER`、`RUN_MD` 模板）对应：

- `scripts/run_cursor_agent_batch.sh` 中传给 `cursor agent -p --force` 的 `PROMPT`
- `scripts/batch_web_design_pipeline.py` 中 `write_run_markdown()` 生成的 `00_RUN_WEB_DESIGN_PIPELINE.md` 正文
- `scripts/run_cursor_agent_batch_causal_chain.sh` 中传给 `cursor agent -p --force` 的 `PROMPT`

实现见 `openai_web_design_runner/embedded_instructions.py`。
