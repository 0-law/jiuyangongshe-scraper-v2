# -*- coding: utf-8 -*-
"""Create Marvis image-recognition task packages and merge results back."""
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .output_names import dir_name
from .output_names import source_dir


PLACEHOLDER_TEMPLATE = "> 图片识别：等待马维斯识别 image_task_id={task_id}"
DEFAULT_MARVIS_INBOX = Path.home() / "Desktop" / "Marvis_Jiuyang_Tasks"


def build_placeholder(task_id: str) -> str:
    return PLACEHOLDER_TEMPLATE.format(task_id=task_id)


def _as_results_list(raw: Any) -> list[dict]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        for key in ("results", "items", "data"):
            value = raw.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def _safe_filename(value: str, max_len: int = 80) -> str:
    value = re.sub(r'[\\/:*?"<>|\s]+', "_", str(value)).strip("._")
    return (value or "article")[:max_len]


def _markdown_filename(item: dict, index: int) -> str:
    title = _safe_filename(item.get("title") or "article", 60)
    raw_id = str(item.get("id") or index)
    for source in ("study", "square", "life", "action", "follow", "plan", "announcement", "interaction", "industry", "timeline"):
        prefix = f"{source}_"
        if raw_id.startswith(prefix):
            raw_id = source_dir(source) + "_" + raw_id[len(prefix):]
            break
    article_id = _safe_filename(raw_id, 40)
    return f"{index:03d}_{article_id}_{title}.md"


def _export_markdown(items: list[dict], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    index_lines = ["# 韭研公社采集结果", ""]
    for idx, item in enumerate(items, 1):
        filename = _markdown_filename(item, idx)
        (out_dir / filename).write_text(item.get("content_markdown", ""), encoding="utf-8")
        index_lines.append(f"- [{item.get('title') or filename}]({filename})")
    (out_dir / "index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    return out_dir


def _context_around(markdown: str, placeholder: str, window: int = 700) -> tuple[str, str]:
    idx = markdown.find(placeholder)
    if idx < 0:
        return "", ""
    before = markdown[max(0, idx - window):idx].strip()
    after = markdown[idx + len(placeholder):idx + len(placeholder) + window].strip()
    return before, after


def _copy_image(record: dict, tasks_image_dir: Path) -> str:
    raw_path = record.get("path") or ""
    if not raw_path:
        return ""
    src = Path(raw_path)
    if not src.is_file():
        return ""
    task_id = record.get("image_task_id") or src.stem
    dst = tasks_image_dir / f"{task_id}{src.suffix}"
    tasks_image_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return str(dst.resolve())


def write_marvis_task_package(items: list[dict], output_dir: str | Path) -> Path:
    output_dir = Path(output_dir)
    task_dir = output_dir / dir_name("marvis_tasks")
    image_dir = task_dir / dir_name("images")
    task_dir.mkdir(parents=True, exist_ok=True)
    image_dir.mkdir(parents=True, exist_ok=True)

    tasks = []
    for item in items:
        markdown = item.get("content_markdown", "")
        for record in item.get("images", []):
            task_id = record.get("image_task_id")
            if not task_id:
                continue
            placeholder = build_placeholder(task_id)
            before, after = _context_around(markdown, placeholder)
            task_image_path = _copy_image(record, image_dir)
            tasks.append({
                "image_task_id": task_id,
                "article_id": item.get("id", ""),
                "article_title": item.get("title", ""),
                "author": item.get("author", ""),
                "publish_time": item.get("publish_time", ""),
                "article_url": item.get("url", ""),
                "image_url": record.get("url", ""),
                "image_path": task_image_path or str(Path(record.get("path", "")).resolve()),
                "source_image_path": str(Path(record.get("path", "")).resolve()) if record.get("path") else "",
                "context_before": before,
                "context_after": after,
            })

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "task_count": len(tasks),
        "results_file": "results.json",
        "tasks": tasks,
    }
    (task_dir / "tasks.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (task_dir / "README.md").write_text(_readme_text(len(tasks)), encoding="utf-8")
    return task_dir


def publish_marvis_task_inbox(task_dir: str | Path, inbox_dir: str | Path = DEFAULT_MARVIS_INBOX) -> Path:
    """Publish a timestamped task folder under a fixed Marvis watch root."""
    task_dir = Path(task_dir)
    inbox_root = Path(inbox_dir)
    inbox_root.mkdir(parents=True, exist_ok=True)
    for legacy in ("tasks.json", "README.md", "AUTO_TASK_READY.txt", "SOURCE_OUTPUT_DIR.txt", "results.json", "DONE.txt", "ERROR.txt"):
        legacy_path = inbox_root / legacy
        if legacy_path.exists():
            legacy_path.unlink()
    legacy_images = inbox_root / "images"
    if legacy_images.exists() and legacy_images.is_dir():
        shutil.rmtree(legacy_images)

    run_name = f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    inbox_task_dir = inbox_root / run_name
    shutil.copytree(task_dir, inbox_task_dir)

    instruction = _automation_instruction()
    (inbox_root / "马维斯自动任务总说明.md").write_text(instruction, encoding="utf-8")
    (inbox_root / "AUTO_INSTRUCTIONS.md").write_text(instruction, encoding="utf-8")
    (inbox_task_dir / "TASK_INSTRUCTIONS.md").write_text(_single_task_instruction(), encoding="utf-8")
    (inbox_task_dir / "SOURCE_OUTPUT_DIR.txt").write_text(
        str(task_dir.parent.resolve()) + "\n",
        encoding="utf-8",
    )
    (inbox_task_dir / "AUTO_TASK_READY.txt").write_text(
        f"ready_at={datetime.now().isoformat(timespec='seconds')}\n"
        "input=tasks.json\n"
        "output=results.json\n",
        encoding="utf-8",
    )
    (inbox_root / "LATEST_TASK.txt").write_text(str(inbox_task_dir.resolve()) + "\n", encoding="utf-8")
    return inbox_task_dir


def _automation_instruction() -> str:
    return """# 马维斯自动化任务总说明

请把下面这个文件夹配置为固定监控根目录：

`C:\\Users\\Administrator\\Desktop\\Marvis_Jiuyang_Tasks`

自动化规则：

1. 每次采集会在监控根目录下新增一个 `task_YYYYMMDD_HHMMSS` 子文件夹。
2. 只处理包含 `AUTO_TASK_READY.txt` 且尚未包含 `DONE.txt` 的任务文件夹。
3. 每个任务文件夹内都有 `tasks.json`、`images/`、`TASK_INSTRUCTIONS.md`。
4. 读取该任务文件夹内的 `tasks.json`，逐条处理 `tasks[].image_path` 指向的图片。
5. 每张图片必须返回一条识别结果。
6. 处理完成后，把结果保存为同一个任务文件夹下的 `results.json`。
7. 保存成功后写入 `DONE.txt`，内容包含完成时间、任务数量、结果数量。
8. 如果处理失败，写入 `ERROR.txt`，说明失败原因，不要删除原始文件。

识别要求：

- 不要总结发挥，只做图片文字、表格、股票、题材、关键数字提取。
- 表格尽量输出 Markdown 表格。
- 看不清的地方写 `[看不清]`，不要猜。
- `image_task_id` 必须原样返回。
- 不要跨任务文件夹混用结果。

`results.json` 必须是 JSON 数组，格式如下：

```json
[
  {
    "image_task_id": "必须原样返回 tasks.json 里的 image_task_id",
    "text": "图片中的完整文字，尽量按原顺序保留换行",
    "tables_markdown": [
      "| 列1 | 列2 |\\n| --- | --- |\\n| 内容 | 内容 |"
    ],
    "stocks": ["图片中出现的股票名或代码"],
    "topics": ["图片中出现的题材、概念、行业"],
    "key_numbers": ["涨幅、金额、日期、比例、排名等关键数字"],
    "confidence": "high / medium / low"
  }
]
```

硬性要求：

- `image_task_id` 必须完全一致。
- 不要输出解释说明。
- 不要把 JSON 包在 Markdown 代码块里。
- 没有内容的字段填空字符串或空数组。
- 图片无文字时：`text` 填 `""`，`confidence` 填 `"low"`。
"""


def _single_task_instruction() -> str:
    return """# 当前任务说明

请处理本文件夹内的 `tasks.json`。

输入：

- `tasks.json`
- `images/`

输出：

- `results.json`
- `DONE.txt`

处理要求：

1. 每条 `tasks[].image_task_id` 必须返回一条结果。
2. 只识别图片里真实出现的文字、表格、股票、题材、关键数字。
3. 不要总结，不要补充常识，不要根据上下文猜图中没有的信息。
4. 表格用 Markdown 表格放入 `tables_markdown`。
5. 看不清写 `[看不清]`。
6. 最终 `results.json` 必须是 JSON 数组。
"""


def _readme_text(task_count: int) -> str:
    return f"""# 马维斯图片识别任务

共有 {task_count} 张图片需要识别。

请读取 `tasks.json`，逐张处理 `tasks[].image_path` 指向的图片，并把结果写入同目录的 `results.json`。

要求：

- 不要总结发挥，只做图片文字/表格/关键字段提取。
- 表格请尽量输出 Markdown 表格。
- 看不清时 `confidence` 写 `low`，不要猜。
- `image_task_id` 必须原样返回。

返回格式：

```json
[
  {{
    "image_task_id": "articleid_001_abcd1234",
    "text": "图片中的完整文字",
    "tables_markdown": ["| 列1 | 列2 |\\n| --- | --- |\\n| ... | ... |"],
    "stocks": ["股票名/代码"],
    "topics": ["题材"],
    "key_numbers": ["涨幅、金额、日期等"],
    "confidence": "high"
  }}
]
```
"""


def _format_result_block(result: dict) -> str:
    lines = ["> 图片识别（马维斯）："]
    text = str(result.get("text") or "").strip()
    if text:
        for line in text.splitlines():
            lines.append(f"> {line}".rstrip())

    tables = result.get("tables_markdown") or []
    if tables:
        lines.append(">")
        lines.append("> 表格：")
        for table in tables:
            for line in str(table).splitlines():
                lines.append(f"> {line}".rstrip())

    extras = []
    for label, key in (("股票", "stocks"), ("题材", "topics"), ("关键数字", "key_numbers")):
        values = result.get(key) or []
        if values:
            extras.append(f"{label}: {', '.join(str(x) for x in values)}")
    if extras:
        lines.append(">")
        for line in extras:
            lines.append(f"> {line}")

    confidence = result.get("confidence")
    if confidence:
        lines.append(f"> 置信度: {confidence}")
    return "\n".join(lines)


def _markdown_to_text(markdown: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", markdown)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[>#*_`~-]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def merge_marvis_results(output_dir: str | Path, data_file: str | Path | None = None) -> dict:
    output_dir = Path(output_dir)
    results_path = output_dir / dir_name("marvis_tasks") / "results.json"
    if not results_path.exists():
        raise FileNotFoundError(f"未找到马维斯结果文件: {results_path}")

    if data_file is None:
        candidates = sorted(output_dir.glob("jiuyangongshe_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            raise FileNotFoundError(f"未找到采集 JSON: {output_dir}")
        data_path = candidates[0]
    else:
        data_path = Path(data_file)

    items = json.loads(data_path.read_text(encoding="utf-8-sig"))
    raw_results = json.loads(results_path.read_text(encoding="utf-8-sig"))
    result_map = {str(r.get("image_task_id")): r for r in _as_results_list(raw_results) if r.get("image_task_id")}

    merged_count = 0
    for item in items:
        markdown = item.get("content_markdown", "")
        for record in item.get("images", []):
            task_id = record.get("image_task_id")
            result = result_map.get(str(task_id))
            if not task_id or not result:
                continue
            block = _format_result_block(result)
            placeholder = build_placeholder(task_id)
            if placeholder in markdown:
                markdown = markdown.replace(placeholder, block, 1)
            record["vision_text"] = result.get("text", "")
            record["vision_tables_markdown"] = result.get("tables_markdown", [])
            record["vision_stocks"] = result.get("stocks", [])
            record["vision_topics"] = result.get("topics", [])
            record["vision_key_numbers"] = result.get("key_numbers", [])
            record["vision_confidence"] = result.get("confidence", "")
            record["ocr_status"] = "marvis_done"
            record["ocr_source"] = "marvis"
            record["needs_marvis"] = False
            merged_count += 1
        item["content_markdown"] = markdown
        item["content_text"] = _markdown_to_text(markdown)

    merged_json = output_dir / "jiuyangongshe_marvis_merged.json"
    merged_json.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    final_markdown = _export_markdown(items, output_dir / dir_name("markdown_final"))
    summary_input = output_dir / "summary_input_marvis.md"
    summary_input.write_text(
        "\n\n---\n\n".join(item.get("content_markdown", "") for item in items),
        encoding="utf-8",
    )

    return {
        "data_file": str(data_path),
        "results_file": str(results_path),
        "merged_json": str(merged_json),
        "final_markdown": str(final_markdown),
        "summary_input": str(summary_input),
        "merged_count": merged_count,
        "result_count": len(result_map),
    }


def _resolve_inbox_task_dir(inbox_dir: str | Path) -> Path:
    inbox_dir = Path(inbox_dir)
    if (inbox_dir / "tasks.json").exists():
        return inbox_dir
    latest = inbox_dir / "LATEST_TASK.txt"
    if latest.exists():
        candidate = Path(latest.read_text(encoding="utf-8").strip())
        if candidate.exists():
            return candidate
    candidates = sorted(
        [p for p in inbox_dir.glob("task_*") if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if candidates:
        return candidates[0]
    return inbox_dir


def sync_inbox_results(output_dir: str | Path, inbox_dir: str | Path = DEFAULT_MARVIS_INBOX) -> Path:
    """Copy fixed-inbox Marvis results back into an output directory."""
    output_dir = Path(output_dir)
    inbox_task_dir = _resolve_inbox_task_dir(inbox_dir)
    source = inbox_task_dir / "results.json"
    if not source.exists():
        raise FileNotFoundError(f"固定任务目录还没有 results.json: {source}")
    target_dir = output_dir / dir_name("marvis_tasks")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "results.json"
    shutil.copy2(source, target)
    return target
