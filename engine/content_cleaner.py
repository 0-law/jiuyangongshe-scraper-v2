# -*- coding: utf-8 -*-
"""Clean article HTML, download images, and build Markdown content."""
import hashlib
import html
import logging
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from .marvis_tasks import build_placeholder
from .output_names import source_dir

logger = logging.getLogger("scraper.cleaner")


def _safe_filename(value: str, max_len: int = 80) -> str:
    value = re.sub(r'[\\/:*?"<>|\s]+', "_", value).strip("._")
    return (value or "article")[:max_len]


def _pinyin_article_id(value: str) -> str:
    value = str(value or "article")
    for source in ("study", "square", "life", "action", "follow", "plan", "announcement", "interaction", "industry", "timeline"):
        prefix = f"{source}_"
        if value.startswith(prefix):
            return source_dir(source) + "_" + value[len(prefix):]
    return value


def _clean_text(value: str) -> str:
    value = html.unescape(value or "")
    value = value.replace("\xa0", " ")
    value = re.sub(r"[ \t\r\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _normalize_markdown(value: str) -> str:
    value = _clean_text(value)
    for _ in range(8):
        merged = re.sub(r"\*\*([^*\n]+)\*\*\*\*([^*\n]+)\*\*", r"**\1\2**", value)
        if merged == value:
            break
        value = merged
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _image_extension(url: str, content_type: str = "") -> str:
    path = urlsplit(url).path.lower()
    suffix = Path(path).suffix
    if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        return suffix
    if "png" in content_type:
        return ".png"
    if "webp" in content_type:
        return ".webp"
    if "gif" in content_type:
        return ".gif"
    return ".jpg"


def download_image(url: str, article_id: str, index: int, media_root: Path) -> Optional[dict]:
    media_root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
    try:
        resp = requests.get(url, timeout=25, stream=True)
        resp.raise_for_status()
        ext = _image_extension(url, resp.headers.get("Content-Type", ""))
        article_dir = media_root / _safe_filename(article_id, 50)
        article_dir.mkdir(parents=True, exist_ok=True)
        path = article_dir / f"{index:02d}_{digest}{ext}"
        with open(path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 64):
                if chunk:
                    f.write(chunk)
        return {"url": url, "path": str(path), "downloaded": True}
    except Exception as e:
        logger.warning(f"图片下载失败: {url} ({e})")
        return {"url": url, "path": "", "downloaded": False, "error": str(e)}


def _image_task_id(article_id: str, index: int, url: str) -> str:
    digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:8]
    article = _safe_filename(article_id, 40)
    return f"{article}_{index:03d}_{digest}"


def _node_to_markdown(node, image_map: dict[str, dict]) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name.lower()
    if name in {"script", "style", "meta", "link"}:
        return ""
    if name == "br":
        return "\n"
    if name == "img":
        src = node.get("src") or node.get("data-src") or node.get("data-original") or ""
        alt = _clean_text(node.get("alt") or "image")
        meta = image_map.get(src, {})
        target = meta.get("markdown_path", src)
        task_id = meta.get("image_task_id", "")
        if not target:
            return ""
        image_md = f"![{alt}]({target})"
        if task_id:
            return f"{image_md}\n\n{build_placeholder(task_id)}"
        return image_md
    if name == "a":
        href = node.get("href") or ""
        text = _clean_text("".join(_node_to_markdown(c, image_map) for c in node.children))
        return f"[{text}]({href})" if href and text else text
    if name in {"strong", "b"}:
        text = _clean_text("".join(_node_to_markdown(c, image_map) for c in node.children))
        return f"**{text}**" if text else ""
    if name in {"em", "i"}:
        text = _clean_text("".join(_node_to_markdown(c, image_map) for c in node.children))
        return f"*{text}*" if text else ""
    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(name[1])
        text = _clean_text("".join(_node_to_markdown(c, image_map) for c in node.children))
        return f"\n\n{'#' * level} {text}\n\n" if text else ""
    if name == "li":
        text = _clean_text("".join(_node_to_markdown(c, image_map) for c in node.children))
        return f"- {text}\n" if text else ""
    if name in {"ul", "ol"}:
        return "\n" + "".join(_node_to_markdown(c, image_map) for c in node.children) + "\n"
    if name == "tr":
        cells = [_clean_text(c.get_text(" ", strip=True)) for c in node.find_all(["th", "td"], recursive=False)]
        return "| " + " | ".join(cells) + " |\n" if cells else ""
    if name == "table":
        rows = "".join(_node_to_markdown(c, image_map) for c in node.find_all("tr", recursive=False))
        return "\n" + rows + "\n" if rows else ""

    text = "".join(_node_to_markdown(c, image_map) for c in node.children)
    if name in {"p", "div", "section", "article"}:
        text = _clean_text(text)
        return f"\n\n{text}\n\n" if text else ""
    return text


def clean_article(item: dict, media_root: Path, markdown_root: Path, download_media: bool = True) -> dict:
    raw_html = item.get("content") or item.get("summary") or ""
    soup = BeautifulSoup(raw_html, "lxml")
    body = soup.body or soup

    image_records = []
    image_map: dict[str, dict] = {}
    article_id = _pinyin_article_id(str(item.get("id") or "article"))
    for idx, img in enumerate(body.find_all("img"), 1):
        src = img.get("src") or img.get("data-src") or img.get("data-original") or ""
        if not src:
            continue
        src = urljoin("https://www.jiuyangongshe.com/", src)
        record = download_image(src, article_id, idx, media_root) if download_media else {"url": src, "path": "", "downloaded": False}
        task_id = _image_task_id(article_id, idx, src)
        record.update({
            "image_task_id": task_id,
            "ocr_text": "",
            "ocr_status": "needs_marvis",
            "ocr_source": "marvis",
            "needs_marvis": True,
            "marvis_task_id": task_id,
        })
        image_records.append(record)
        if record.get("path"):
            markdown_path = os.path.relpath(
                Path(record["path"]).resolve(),
                markdown_root.resolve(),
            ).replace("\\", "/")
        else:
            markdown_path = src
        image_map[src] = {
            "markdown_path": markdown_path,
            "image_task_id": task_id,
        }
        img["src"] = src

    markdown_body = _normalize_markdown(_node_to_markdown(body, image_map))
    text = _clean_text(body.get_text("\n", strip=True))
    if image_records:
        text = "\n\n".join([
            text,
            "\n".join(f"图片识别：等待马维斯识别 image_task_id={r['image_task_id']}" for r in image_records),
        ]).strip()

    title = _clean_text(item.get("title") or "无标题")
    front = [
        f"# {title}",
        "",
        f"- ID: {article_id}",
        f"- 栏目: {_clean_text(item.get('section_name') or item.get('section') or '')}",
        f"- 作者: {_clean_text(item.get('author') or '')}",
        f"- 发布时间: {_clean_text(item.get('publish_time') or '')}",
        f"- 原文: {item.get('url') or ''}",
    ]
    stock_names = item.get("stock_names") or []
    stock_codes = item.get("stock_codes") or []
    tags = item.get("tags") or []
    if tags:
        front.append(f"- 分类: {', '.join(str(x) for x in tags)}")
    if stock_names or stock_codes:
        front.append(f"- 股票: {', '.join(str(x) for x in stock_names)} {' '.join(str(x) for x in stock_codes)}".strip())
    markdown = "\n".join(front).strip() + "\n\n---\n\n" + markdown_body + "\n"

    item["content_text"] = text
    item["content_markdown"] = markdown
    item["images"] = image_records
    return item


def markdown_filename(item: dict, index: int) -> str:
    title = _safe_filename(item.get("title") or "article", 60)
    article_id = _safe_filename(_pinyin_article_id(str(item.get("id") or index)), 40)
    return f"{index:03d}_{article_id}_{title}.md"
