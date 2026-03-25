"""CLI：从 JSON（含 original_example_text）或 --user-text 跑 PM→Designer→Frontend。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from openai_web_design_runner.case_utils import default_yyyymmdd, load_items, slug_from_text
from openai_web_design_runner.causal_chain import (
    discover_case_dirs,
    synthesize_causal_chain_for_case,
)
from openai_web_design_runner.runner import (
    cursor_equivalent_prompt,
    prepare_case_skeleton,
    run_pipeline_for_item,
)


def _item_from_args(args: argparse.Namespace) -> dict:
    if args.inputs:
        items = load_items(Path(args.inputs).resolve())
        if args.index < 0 or args.index >= len(items):
            raise SystemExit(f"--index 超出范围: {args.index}（共 {len(items)} 条）")
        it = dict(items[args.index])
        it["_source_path"] = str(args.inputs)
        return it
    if args.user_text.strip():
        slug = args.slug.strip() or slug_from_text(args.user_text)
        return {
            "id": 0,
            "domain": slug,
            "user_req": "",
            "original_example_text": args.user_text.strip(),
            "_source_path": "cli--user-text",
        }
    raise SystemExit("请指定 --inputs <file.json> [--index N] 或 --user-text")


def main() -> int:
    p = argparse.ArgumentParser(description="OpenAI API 驱动的 web-design-pipeline")
    p.add_argument(
        "--mode",
        choices=("pipeline", "causal", "all"),
        default="pipeline",
        help="pipeline=逻辑一；causal=逻辑二；all=逻辑一完成后自动接逻辑二",
    )
    p.add_argument("--inputs", type=Path, help="测试 JSON（数组）")
    p.add_argument("--index", type=int, default=0, help="使用数组中的第几条（默认 0）")
    p.add_argument("--user-text", default="", help="单条需求（与 --inputs 二选一）")
    p.add_argument("--slug", default="", help="单条模式下的 case slug")
    p.add_argument("--out-root", type=Path, help="pipeline 模式输出根目录")
    p.add_argument("--pipeline-version", default="4")
    p.add_argument("--date", default="", help="YYYYMMDD，默认今天")
    p.add_argument("--batch-no-pause", action="store_true", default=True)
    p.add_argument("--model", default="", help="覆盖 OPENAI_MODEL")
    p.add_argument(
        "--from-stage",
        choices=("pm", "designer", "frontend"),
        default="pm",
        help="pipeline/all 模式：从哪个阶段开始",
    )
    p.add_argument(
        "--to-stage",
        choices=("pm", "designer", "frontend"),
        default="frontend",
        help="pipeline/all 模式：到哪个阶段结束",
    )
    p.add_argument(
        "--dry-run-skeleton",
        action="store_true",
        help="只创建目录、meta、00_RUN（不调 API）",
    )
    p.add_argument(
        "--print-cursor-equiv",
        action="store_true",
        help="在运行结束后打印与 run_cursor_agent_batch.sh 等价的 Agent 提示（对照用）",
    )
    p.add_argument(
        "--repo-root-for-print",
        default="",
        help="配合 --print-cursor-equiv：工作区仓库根路径，用于 shell 脚本同款提示",
    )
    p.add_argument("--case-dir", type=Path, help="causal 模式：单个 case 目录")
    p.add_argument("--cases-root", type=Path, help="causal 模式：批量 case 根目录")
    p.add_argument(
        "--causal-out-dir",
        type=Path,
        default=Path("outputs/slow-think-causal-chain-data"),
        help="causal 模式输出目录（默认 outputs/slow-think-causal-chain-data）",
    )
    p.add_argument("--limit", type=int, default=0, help="causal 批量模式最多处理条数")
    p.add_argument("--force-regen", action="store_true", help="causal 批量模式覆盖已有输出")
    args = p.parse_args()

    if args.mode == "causal":
        out_dir = args.causal_out_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        if args.model.strip():
            import os

            os.environ["OPENAI_MODEL"] = args.model.strip()

        if args.case_dir:
            case_dir = args.case_dir.resolve()
            case_id = case_dir.name.split("@")[0]
            out_file = out_dir / f"{case_id}_causal_chains.json"
            pth = synthesize_causal_chain_for_case(case_dir, out_file=out_file)
            print(str(pth))
            return 0

        if not args.cases_root:
            raise SystemExit("causal 模式需提供 --case-dir 或 --cases-root")
        case_dirs = discover_case_dirs(args.cases_root.resolve(), limit=args.limit)
        if not case_dirs:
            raise SystemExit("未找到可执行的 case 目录")
        for case_dir in case_dirs:
            case_id = case_dir.name.split("@")[0]
            out_file = out_dir / f"{case_id}_causal_chains.json"
            if out_file.is_file() and not args.force_regen:
                print(f"[causal] skip existing: {out_file}")
                continue
            synthesize_causal_chain_for_case(case_dir, out_file=out_file)
        return 0

    if not args.out_root:
        raise SystemExit("pipeline 模式需要 --out-root")

    item = _item_from_args(args)
    ymd = args.date.strip() or default_yyyymmdd()

    if args.dry_run_skeleton:
        case_root, qt = prepare_case_skeleton(
            item,
            out_root=args.out_root,
            pipeline_version=args.pipeline_version,
            yyyymmdd=ymd,
            batch_no_pause=args.batch_no_pause,
        )
        print(json.dumps({"case_root": str(case_root), "query_text": qt}, ensure_ascii=False, indent=2))
        return 0

    if args.model.strip():
        import os

        os.environ["OPENAI_MODEL"] = args.model.strip()

    root = run_pipeline_for_item(
        item,
        out_root=args.out_root,
        pipeline_version=args.pipeline_version,
        yyyymmdd=ymd,
        batch_no_pause=args.batch_no_pause,
        from_stage=args.from_stage,
        to_stage=args.to_stage,
    )
    print(str(root))
    if args.mode == "all":
        if args.to_stage != "frontend":
            print("[causal] skip: to-stage 不是 frontend，未触发逻辑二")
            return 0
        out_dir = args.causal_out_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        case_id = root.name.split("@")[0]
        out_file = out_dir / f"{case_id}_causal_chains.json"
        if out_file.is_file() and not args.force_regen:
            print(f"[causal] skip existing: {out_file}")
        else:
            pth = synthesize_causal_chain_for_case(root, out_file=out_file)
            print(str(pth))
    if args.print_cursor_equiv:
        repo = args.repo_root_for_print.strip() or str(args.out_root.resolve())
        print(cursor_equivalent_prompt(repo_root=repo, case_root=root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
