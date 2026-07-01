# -*- coding: utf-8 -*-
"""
韭研公社采集引擎 v3 — v2 API 适配版
API: https://app.jiuyangongshe.com/jystock-app/api/v2/article/community
"""
import json
import time
import hashlib
import logging
import threading
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Callable

from .request_manager import RequestManager, RequestConfig, BROWSER_PROFILES
from .playwright_request_manager import PlaywrightRequestManager
from .exporter import DataExporter
from .content_cleaner import clean_article
from .column_sources import (
    ARTICLE_SOURCES,
    COMMUNITY_CATEGORY_NAMES,
    COMMUNITY_SOURCES,
    SOURCE_NAMES,
    build_payload,
    extract_items,
    normalize_item,
    total_pages,
)
from .marvis_tasks import publish_marvis_task_inbox, write_marvis_task_package
from .output_names import dir_name, file_name, source_dir

logger = logging.getLogger("scraper.core")


# ============================================================
# API 配置
# ============================================================

SALT = "Uu0KfOB8iUP69d3c:"
APP_BASE = "https://app.jiuyangongshe.com/jystock-app"
API_BASE = f"{APP_BASE}/api"
DETAIL_URL = f"{API_BASE}/v2/article/detail"

# ============================================================
# Token 生成
# ============================================================

def _generate_auth() -> dict:
    ts = str(int(time.time() * 1000))
    token = hashlib.md5((SALT + ts).encode()).hexdigest()
    return {"platform": "3", "timestamp": ts, "token": token}


# ============================================================
# 采集引擎
# ============================================================

class ScraperEngine:
    """韭研公社全站采集引擎"""

    def __init__(self, config: dict):
        self.config = config

        # 解析配置
        base_cfg = config.get("base", {})
        auth_cfg = config.get("auth", {})
        req_cfg = config.get("request", {})
        anti_cfg = config.get("anti_block", {})
        content_cfg = config.get("content", {})
        time_filter_cfg = config.get("time_filter", {})
        export_cfg = config.get("export", {})

        self.output_dir = base_cfg.get("output_dir", "./shuchu")
        self.cookie_file = base_cfg.get("cookie_file")
        self.auth_mode = auth_cfg.get("mode", "playwright_profile")
        self.profile_dir = auth_cfg.get("profile_dir", "./browser_profile")

        self.sources = content_cfg.get("sources", ["study"])
        self.sources = ["action" if source == "market_opinion" else source for source in self.sources]
        self.community_orders = content_cfg.get("community_orders", ["publish"])
        if not self.community_orders:
            self.community_orders = ["publish"]
        self.community_categories = content_cfg.get(
            "community_categories", list(COMMUNITY_CATEGORY_NAMES)
        )
        self.category_names = dict(COMMUNITY_CATEGORY_NAMES)
        self.max_pages = content_cfg.get("max_pages_per_section", 1)
        self.page_size = content_cfg.get("page_size", 20)
        self.fetch_details = content_cfg.get("fetch_details", True)

        self.time_filter_enabled = time_filter_cfg.get("enabled", False)
        self.start_date = time_filter_cfg.get("start_date", "")
        self.end_date = time_filter_cfg.get("end_date", "")

        self.export_format = export_cfg.get("format", "json")
        self.export_fields = export_cfg.get("fields", [])
        self.download_media = export_cfg.get("download_media", True)
        self.media_dir = export_cfg.get("media_dir", "")
        history_file = export_cfg.get("history_file", "collected_history.json")
        history_path = Path(history_file)
        self._history_path = history_path if history_path.is_absolute() else Path(self.output_dir) / history_path

        # 请求管理器
        request_config = RequestConfig(
            min_delay=req_cfg.get("min_delay", 0.3),
            max_delay=req_cfg.get("max_delay", 0.8),
            domain_qps_limit=req_cfg.get("domain_qps_limit", 5.0),
            connect_timeout=req_cfg.get("connect_timeout", 20),
            read_timeout=req_cfg.get("read_timeout", 60),
            max_concurrency=req_cfg.get("max_concurrency", 2),
            max_retries=req_cfg.get("max_retries", 2),
            retry_backoff=req_cfg.get("retry_backoff", "exponential"),
            retry_base_delay=req_cfg.get("retry_base_delay", 2.0),
            proxy_enabled=req_cfg.get("proxy", {}).get("enabled", False),
            proxy_pool=req_cfg.get("proxy", {}).get("pool", []),
            proxy_strategy=req_cfg.get("proxy", {}).get("rotate_strategy", "round_robin"),
            fingerprint_mode=req_cfg.get("fingerprint_mode", "session_fixed"),
            referer_mode=anti_cfg.get("referer_mode", "path_aware"),
        )

        if self.auth_mode == "playwright_profile":
            if request_config.fingerprint_mode != "session_fixed":
                logger.info("Playwright 模式下禁用请求随机指纹，改为会话固定")
                request_config.fingerprint_mode = "session_fixed"
            self.rm = PlaywrightRequestManager(
                request_config,
                profile_dir=self.profile_dir,
                base_url=base_cfg.get("base_url", "https://www.jiuyangongshe.com"),
                anti_block=anti_cfg,
            )
        else:
            self.rm = RequestManager(request_config, cookie_file=self.cookie_file)
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

        # 状态
        self._lock = threading.RLock()
        self._running = False
        self._paused = False
        self._stopped = False
        self._thread: Optional[threading.Thread] = None

        # 回调
        self._on_progress: Optional[Callable] = None
        self._on_item: Optional[Callable] = None
        self._on_complete: Optional[Callable] = None
        self._on_error: Optional[Callable] = None

        # 采集结果
        self._all_items: dict[str, list] = {}
        self._seen_ids: set = set()
        self._history_ids: set[tuple[str, str]] = set()
        self._history_records: dict[str, dict] = {}
        self._new_history_records: dict[str, dict] = {}

    # ---- 事件注册 ----

    def on_progress(self, callback: Callable):
        self._on_progress = callback

    def on_item(self, callback: Callable):
        self._on_item = callback

    def on_complete(self, callback: Callable):
        self._on_complete = callback

    def on_error(self, callback: Callable):
        self._on_error = callback

    # ---- 控制 ----

    def start(self):
        """启动采集（非阻塞）"""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stopped = False
            self._paused = False
            self._all_items = {}
            self._seen_ids = set()
            self._load_collection_history()

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def shutdown(self):
        """关闭引擎"""
        with self._lock:
            self._running = False
            self._stopped = True
        if self.rm:
            self.rm.close()

    def pause(self):
        with self._lock:
            self._paused = True

    def resume(self):
        with self._lock:
            self._paused = False

    def stop(self):
        with self._lock:
            self._stopped = True

    # ---- 等待暂停恢复 ----

    def _wait_if_paused_or_stopped(self):
        while True:
            with self._lock:
                if self._stopped:
                    return False
                if not self._paused:
                    return True
            time.sleep(0.1)

    # ---- 栏目请求与规范化 ----

    def _request_api(self, source: str, path: str, body: dict) -> Optional[dict]:
        auth = _generate_auth()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "platform": auth["platform"],
            "timestamp": auth["timestamp"],
            "token": auth["token"],
        }
        try:
            response = self.rm.post(APP_BASE + path, json=body, headers=headers)
            if response.status_code != 200:
                logger.error(f"[{source}] HTTP {response.status_code}: {path}")
                return None
            data = response.json()
            if data.get("errCode") != "0":
                message = data.get("msg") or data.get("errMsg") or "未知错误"
                logger.warning(f"[{source}] 接口拒绝: {message}")
                self._notify_error(f"栏目 [{SOURCE_NAMES.get(source, source)}] 跳过: {message}")
                return None
            return data
        except Exception as exc:
            logger.error(f"[{source}] 请求异常: {exc}")
            return None

    def _fetch_article_detail(self, article_id: str) -> Optional[dict]:
        """请求文章详情"""
        auth = _generate_auth()
        headers = {
            "Content-Type": "application/json",
            "platform": auth["platform"],
            "timestamp": auth["timestamp"],
            "token": auth["token"],
        }
        try:
            resp = self.rm.post(DETAIL_URL, json={"article_id": article_id}, headers=headers)
            if resp.status_code != 200:
                return None
            data = resp.json()
            if data.get("errCode") != "0":
                return None
            return data.get("data", {})
        except Exception:
            return None

    @staticmethod
    def _history_record_key(source: str, source_id: str) -> str:
        return f"{source}\t{source_id}"

    def _load_collection_history(self):
        self._history_ids = set()
        self._history_records = {}
        self._new_history_records = {}
        if not self._history_path.exists():
            self._bootstrap_collection_history()
            return
        try:
            payload = json.loads(self._history_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"collection history load failed, starting empty: {exc}")
            return

        if isinstance(payload, dict):
            records = payload.get("items") or []
        elif isinstance(payload, list):
            records = payload
        else:
            records = []

        for record in records:
            if not isinstance(record, dict):
                continue
            self._add_history_record(record)

    def _bootstrap_collection_history(self):
        output_dir = self._history_path.parent
        if not output_dir.exists():
            return
        for json_path in output_dir.rglob("*.json"):
            if json_path == self._history_path or json_path.name.endswith(".tmp"):
                continue
            try:
                payload = json.loads(json_path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            records = payload.get("items") if isinstance(payload, dict) else payload
            if not isinstance(records, list):
                continue
            for record in records:
                if isinstance(record, dict):
                    self._add_history_record(record)

    def _add_history_record(self, record: dict):
        source = str(record.get("source") or record.get("section") or "")
        source_id = str(record.get("source_id") or record.get("id") or "")
        if source_id.startswith(f"{source}_"):
            source_id = source_id[len(source) + 1:]
        if not source or not source_id:
            return
        key = self._history_record_key(source, source_id)
        self._history_ids.add((source, source_id))
        self._history_records[key] = {
            "source": source,
            "id": source_id,
            "source_id": source_id,
            "title": record.get("title", ""),
            "url": record.get("url", ""),
            "publish_time": record.get("publish_time", ""),
            "collected_at": record.get("collected_at", ""),
        }

    def _remember_new_history_item(self, item: dict):
        source = str(item.get("section") or "")
        source_id = str(item.get("source_id") or item.get("id") or "")
        if not source or not source_id or (source, source_id) in self._history_ids:
            return
        key = self._history_record_key(source, source_id)
        if key in self._new_history_records:
            return
        self._new_history_records[key] = {
            "source": source,
            "id": source_id,
            "source_id": source_id,
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "publish_time": item.get("publish_time", ""),
            "collected_at": item.get("collected_at") or datetime.now().isoformat(),
        }

    def _save_collection_history(self):
        if not self._new_history_records:
            return
        records = dict(self._history_records)
        records.update(self._new_history_records)
        items = sorted(records.values(), key=lambda x: (x.get("source", ""), x.get("id", "")))
        payload = {
            "updated_at": datetime.now().isoformat(),
            "count": len(items),
            "items": items,
        }
        self._history_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._history_path.with_suffix(self._history_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self._history_path)
        self._history_records = records
        self._history_ids.update(
            (record.get("source", ""), record.get("source_id", ""))
            for record in self._new_history_records.values()
        )
        self._new_history_records = {}

    def _store_raw_items(self, source: str, raw_items: list, target: list):
        for raw in raw_items:
            item = normalize_item(raw, source)
            if not item or not item.get("id"):
                continue
            category_ids = item.get("category_ids") or []
            if category_ids:
                item["tags"] = [
                    self.category_names.get(str(category_id), str(category_id))
                    for category_id in category_ids
                ]
            publish_date = str(item.get("publish_time") or "")[:10]
            if (
                self.time_filter_enabled
                and self.start_date
                and self.end_date
                and publish_date
                and not (self.start_date <= publish_date <= self.end_date)
            ):
                continue
            source_id = str(item.get("source_id") or item["id"])
            if (source, source_id) in self._history_ids:
                continue
            key = (source, item["id"])
            if key in self._seen_ids:
                continue
            self._seen_ids.add(key)
            self._remember_new_history_item(item)
            target.append(item)

    def _timeline_months(self) -> list[str]:
        if not (self.time_filter_enabled and self.start_date and self.end_date):
            return [datetime.now().strftime("%Y-%m")]
        try:
            current = datetime.strptime(self.start_date[:7], "%Y-%m")
            end = datetime.strptime(self.end_date[:7], "%Y-%m")
        except ValueError:
            return [datetime.now().strftime("%Y-%m")]
        months = []
        while current <= end:
            months.append(current.strftime("%Y-%m"))
            year = current.year + (1 if current.month == 12 else 0)
            month = 1 if current.month == 12 else current.month + 1
            current = current.replace(year=year, month=month)
        return months

    def _fetch_timeline(self, source: str) -> list[dict]:
        result = []
        months = self._timeline_months()
        for index, month in enumerate(months, 1):
            if not self._wait_if_paused_or_stopped():
                break
            data = self._request_api(source, "/api/v1/timeline/list", {"date": month})
            if data:
                self._store_raw_items(source, extract_items(source, data), result)
            self._notify_progress(source, index, len(months))
        return result

    def _action_dates(self) -> list[str]:
        if not (self.time_filter_enabled and self.start_date and self.end_date):
            return [datetime.now().strftime("%Y-%m-%d")]
        try:
            current = datetime.strptime(self.start_date, "%Y-%m-%d")
            end = datetime.strptime(self.end_date, "%Y-%m-%d")
        except ValueError:
            return [datetime.now().strftime("%Y-%m-%d")]
        dates = []
        while current <= end:
            dates.append(current.strftime("%Y-%m-%d"))
            current += timedelta(days=1)
        return dates

    def _fetch_action(self, source: str) -> list[dict]:
        result = []
        seen_api_dates = set()
        for index, requested_date in enumerate(self._action_dates(), 1):
            if not self._wait_if_paused_or_stopped():
                break
            count_data = self._request_api(
                source, "/api/v1/action/count-pc", {"date": requested_date}
            )
            if not count_data:
                break
            api_date = str((count_data.get("data") or {}).get("date") or requested_date)
            if api_date in seen_api_dates:
                continue
            seen_api_dates.add(api_date)
            fields_data = self._request_api(
                source, "/api/v1/action/field", {"date": api_date, "pc": 1}
            )
            for field in (fields_data or {}).get("data") or []:
                field_id = field.get("action_field_id")
                if not field_id:
                    continue
                limit = 999 if self.max_pages == 0 else max(1, self.max_pages) * self.page_size
                list_data = self._request_api(source, "/api/v1/action/list", {
                    "action_field_id": field_id,
                    "pc": 1,
                    "start": 1,
                    "limit": limit,
                    "sort_price": 0,
                    "sort_range": 0,
                    "sort_time": 0,
                })
                for raw in (list_data or {}).get("data") or []:
                    copied = dict(raw)
                    copied["_action_field_name"] = field.get("name") or field.get("title") or ""
                    self._store_raw_items(source, [copied], result)
            self._notify_progress(source, index, len(self._action_dates()))
        return result

    def _fetch_paginated_source(
        self, source: str, community_order: str = "publish", category_id: str = ""
    ) -> list[dict]:
        result = []
        start_date = self.start_date if self.time_filter_enabled else ""
        end_date = self.end_date if self.time_filter_enabled else ""
        path, body = build_payload(
            source, 1, self.page_size, start_date, end_date, community_order, category_id
        )
        first = self._request_api(source, path, body)
        if first is None:
            return result

        page_count = total_pages(first) or 1
        pages_to_fetch = page_count if self.max_pages == 0 else min(self.max_pages, page_count)
        self._store_raw_items(source, extract_items(source, first), result)
        self._notify_progress(source, 1, pages_to_fetch)

        for page in range(2, pages_to_fetch + 1):
            if not self._wait_if_paused_or_stopped():
                break
            path, body = build_payload(
                source, page, self.page_size, start_date, end_date, community_order, category_id
            )
            data = self._request_api(source, path, body)
            if data:
                self._store_raw_items(source, extract_items(source, data), result)
            self._notify_progress(source, page, pages_to_fetch)
        return result

    def _fetch_article_details(self, source: str, items: list[dict]):
        if not self.fetch_details or source not in ARTICLE_SOURCES:
            return
        total = len(items)
        logger.info(f"[{SOURCE_NAMES.get(source, source)}] 开始抓取 {total} 条详情")
        for index, item in enumerate(items, 1):
            if not self._wait_if_paused_or_stopped():
                break
            detail = self._fetch_article_detail(item.get("source_id", ""))
            if detail:
                item["content"] = detail.get("content", item["content"])
                stock_list = detail.get("stock_list") or []
                item["stock_codes"] = [x.get("code", "") for x in stock_list if isinstance(x, dict)]
                item["stock_names"] = [x.get("name", "") for x in stock_list if isinstance(x, dict)]
                user = detail.get("user") or {}
                item["author"] = user.get("nickname", item["author"])
                for source_key, item_key in (
                    ("comment_count", "comment_count"),
                    ("like_count", "like_count"),
                    ("forward_count", "share_count"),
                ):
                    if detail.get(source_key) is not None:
                        item[item_key] = detail[source_key]
            if index % 5 == 0:
                self._notify_item({"__detail_progress__": f"{SOURCE_NAMES.get(source, source)} 详情 {index}/{total}"})

    def _load_community_categories(self):
        for category_type in (1, 2):
            data = self._request_api(
                "study", "/api/v1/article/category/list/type", {"type": category_type}
            )
            for category in (data or {}).get("data") or []:
                category_id = str(category.get("category_id") or "")
                if category_id:
                    self.category_names[category_id] = category.get("name") or category_id

    # ---- 核心采集流程 ----

    def _fetch_and_parse_source(self, source: str):
        """按栏目规则采集并规范化。"""
        if not self._wait_if_paused_or_stopped():
            return
        name = SOURCE_NAMES.get(source, source)
        logger.info(f"开始采集栏目: {name}")
        if source == "timeline":
            items = self._fetch_timeline(source)
        elif source == "action":
            items = self._fetch_action(source)
        elif source in COMMUNITY_SOURCES:
            items = []
            selected = set(self.community_categories)
            known_categories = set(COMMUNITY_CATEGORY_NAMES)
            category_filters = [""] if not selected or selected >= known_categories else sorted(selected)
            for order in self.community_orders:
                for category_id in category_filters:
                    items.extend(self._fetch_paginated_source(source, order, category_id))
        else:
            items = self._fetch_paginated_source(source)
        self._fetch_article_details(source, items)
        self._all_items[source] = items
        logger.info(f"[{name}] 采集完成: {len(items)} 条")

    # ---- 导出 ----

    def _export_results(self):
        """导出采集结果"""
        all_items = []
        for section, items in self._all_items.items():
            all_items.extend(items)

        if not all_items:
            logger.warning("无数据可导出")
            return

        exporter = DataExporter(output_dir=self.output_dir)
        markdown_path = exporter.export_markdown(all_items, name=dir_name("markdown"))
        columns_root = Path(self.output_dir) / dir_name("columns")
        for source, items in self._all_items.items():
            if not items:
                continue
            source_exporter = DataExporter(output_dir=str(columns_root / source_dir(source)))
            source_exporter.export_json(items, name=file_name(source))
            source_exporter.export_markdown(items, name=dir_name("markdown"))
        marvis_path = write_marvis_task_package(all_items, self.output_dir)
        marvis_inbox = publish_marvis_task_inbox(marvis_path)

        if self.export_format == "json":
            path = exporter.export_json(all_items, name=file_name("jiuyangongshe"))
        elif self.export_format == "csv":
            path = exporter.export_csv(all_items, name=file_name("jiuyangongshe"), fields=self.export_fields or None)
        elif self.export_format in ("excel", "xlsx"):
            path = exporter.export_excel(
                {s: items for s, items in self._all_items.items()},
                filename=file_name("jiuyangongshe")
            )
        elif self.export_format == "sqlite":
            db_name = self.config.get("export", {}).get("sqlite_db", "jiuyangongshe")
            if db_name.endswith(".db"):
                db_name = db_name[:-3]
            path = exporter.export_sqlite(
                {s: items for s, items in self._all_items.items()},
                db_name=db_name,
            )
        elif self.export_format == "all":
            paths = [
                exporter.export_json(all_items, name=file_name("jiuyangongshe")),
                exporter.export_csv(all_items, name=file_name("jiuyangongshe"), fields=self.export_fields or None),
                exporter.export_excel(
                    {s: items for s, items in self._all_items.items()},
                    filename=file_name("jiuyangongshe"),
                ),
            ]
            db_name = self.config.get("export", {}).get("sqlite_db", "jiuyangongshe")
            if db_name.endswith(".db"):
                db_name = db_name[:-3]
            paths.append(exporter.export_sqlite(
                {s: items for s, items in self._all_items.items()},
                db_name=db_name,
            ))
            path = ", ".join(str(p) for p in paths)
        else:
            path = exporter.export_json(all_items, name=file_name("jiuyangongshe"))

        logger.info(f"导出完成: {path}; Markdown: {markdown_path}; Marvis: {marvis_path}; 固定任务目录: {marvis_inbox}")

    def _clean_results(self):
        """清洗 HTML 内容、下载图片，并生成 Markdown 字段。"""
        output_dir = Path(self.output_dir)
        if self.media_dir:
            media_root = Path(self.media_dir)
            if not media_root.is_absolute():
                if media_root.parts and media_root.parts[0] == output_dir.parts[0]:
                    media_root = media_root
                else:
                    media_root = output_dir / media_root
        else:
            media_root = output_dir / dir_name("media")
        markdown_root = output_dir / dir_name("markdown")
        markdown_root.mkdir(parents=True, exist_ok=True)

        total = sum(len(items) for items in self._all_items.values())
        done = 0
        for section, items in self._all_items.items():
            cleaned = []
            for item in items:
                done += 1
                cleaned.append(clean_article(
                    item,
                    media_root=media_root,
                    markdown_root=markdown_root,
                    download_media=self.download_media,
                ))
                if done % 5 == 0:
                    self._notify_item({"__detail_progress__": f"清洗内容 {done}/{total}"})
            self._all_items[section] = cleaned

    # ---- 主循环 ----

    def _run(self):
        """主采集循环（在后台线程中运行）"""
        try:
            if any(source in COMMUNITY_SOURCES for source in self.sources):
                self._load_community_categories()
            for source in self.sources:
                if not self._wait_if_paused_or_stopped():
                    break
                if source not in SOURCE_NAMES:
                    self._notify_error(f"未知栏目 [{source}]，已跳过")
                    continue
                self._fetch_and_parse_source(source)

            # 导出
            with self._lock:
                if not self._stopped:
                    self._clean_results()
                    self._export_results()
                    self._save_collection_history()

            # 回调完成
            if self._on_complete:
                self._on_complete(self._all_items)

        except Exception as e:
            logger.exception(f"引擎运行异常: {e}")
            self._notify_error(f"引擎异常: {e}")
        finally:
            with self._lock:
                self._running = False

    # ---- 通知辅助 ----

    def _notify_progress(self, section: str, current: int, total: int):
        if self._on_progress:
            try:
                self._on_progress({
                    "done": current,
                    "total": total,
                    "current": f"{section} ({current}/{total})",
                })
            except Exception:
                pass

    def _notify_item(self, item: dict):
        if self._on_item:
            try:
                self._on_item(item)
            except Exception:
                pass

    def _notify_error(self, msg: str):
        if self._on_error:
            try:
                self._on_error(msg)
            except Exception:
                pass
