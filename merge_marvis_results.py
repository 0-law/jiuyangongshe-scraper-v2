# -*- coding: utf-8 -*-
"""Merge Marvis image-recognition results back into exported JSON/Markdown."""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

from engine.marvis_tasks import DEFAULT_MARVIS_INBOX, merge_marvis_results, sync_inbox_results


def _latest_task_dir(inbox: Path) -> Path:
    latest = inbox / "LATEST_TASK.txt"
    if latest.exists():
        candidate = Path(latest.read_text(encoding="utf-8").strip())
        if candidate.exists():
            return candidate
    candidates = sorted(
        [p for p in inbox.glob("task_*") if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else inbox


def main():
    parser = argparse.ArgumentParser(description="合并马维斯图片识别结果")
    parser.add_argument(
        "output_dir",
        nargs="?",
        default=None,
        help="采集输出目录；不填则从马维斯固定目录 SOURCE_OUTPUT_DIR.txt 自动读取",
    )
    parser.add_argument(
        "--data",
        default=None,
        help="指定要回填的采集 JSON；不填则使用 output_dir 下最新的 jiuyangongshe_*.json",
    )
    parser.add_argument(
        "--inbox",
        default=str(DEFAULT_MARVIS_INBOX),
        help="马维斯固定任务目录，默认是桌面 Marvis_Jiuyang_Tasks",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="不从固定任务目录同步 results.json，直接使用 output_dir/marvis_tasks/results.json",
    )
    args = parser.parse_args()
    output_dir = args.output_dir
    if output_dir is None:
        source_file = _latest_task_dir(Path(args.inbox)) / "SOURCE_OUTPUT_DIR.txt"
        if source_file.exists():
            output_dir = source_file.read_text(encoding="utf-8").strip()
        else:
            output_dir = str(PROJECT_ROOT / "outputs")

    if not args.no_sync:
        synced = sync_inbox_results(output_dir, args.inbox)
        print(f"已从马维斯固定目录同步结果: {synced}")

    result = merge_marvis_results(output_dir, args.data)
    print("合并完成")
    print(f"识别结果: {result['results_file']}")
    print(f"采集数据: {result['data_file']}")
    print(f"匹配图片: {result['merged_count']}/{result['result_count']}")
    print(f"最终 JSON: {result['merged_json']}")
    print(f"最终 Markdown: {result['final_markdown']}")
    print(f"汇总输入: {result['summary_input']}")


if __name__ == "__main__":
    main()
