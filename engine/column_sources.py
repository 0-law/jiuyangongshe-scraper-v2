# -*- coding: utf-8 -*-
"""Website column definitions and source-specific normalization."""
import html
import json
from datetime import datetime
from typing import Optional


SOURCE_NAMES = {
    "study": "研选",
    "square": "广场",
    "life": "生活区",
    "action": "异动",
    "follow": "关注",
    "plan": "交易计划",
    "announcement": "搜公告",
    "interaction": "搜互动",
    "industry": "产业库",
    "timeline": "时间轴",
}

COMMUNITY_SOURCES = {
    "study": 0,
    "square": 1,
    "life": 2,
}

COMMUNITY_ORDER_MAP = {
    "publish": 0,
    "hot": 1,
    "action": 5,
    "hot30": 3,
}

COMMUNITY_CATEGORY_NAMES = {
    "102": "个股研究",
    "97": "题材行业",
    "96": "纪要转载",
    "101": "资讯荟萃",
    "98": "复盘实盘",
    "99": "短文",
}

PAGINATED_SOURCES = {
    "follow",
    "plan",
    "announcement",
    "interaction",
    "industry",
}

ARTICLE_SOURCES = {"study", "square", "life", "follow"}


def build_payload(
    source: str,
    page: int,
    page_size: int,
    start_date: str = "",
    end_date: str = "",
    community_order: str = "publish",
    category_id: str = "",
) -> tuple[str, dict]:
    if source in COMMUNITY_SOURCES:
        payload = {
            "category_id": category_id,
            "limit": page_size,
            "order": COMMUNITY_ORDER_MAP.get(community_order, 0),
            "start": page,
            "type": 0,
            "back_garden": COMMUNITY_SOURCES[source],
        }
        if start_date and end_date:
            payload.update({"start_time": start_date, "end_time": end_date})
        return "/api/v2/article/community", payload

    if source == "follow":
        return "/api/v2/user/article/follow", {"type": 0, "start": page, "limit": page_size}
    if source == "plan":
        payload = {
            "start": page,
            "limit": page_size,
            "order": "",
            "logic": "1",
            "keyword": "",
            "orderBy": "newest",
            "stock_direction": "",
            "stock_name": "",
            "nickname": "",
            "content": "",
        }
        return "/api/v1/article/plan/page", payload
    if source == "announcement":
        return "/api/v1/tool/announcement/search", {
            "com": "",
            "title": "",
            "content": "",
            "content_match_all": 1,
            "start_date": start_date or "2013-01-01",
            "end_date": end_date or datetime.now().strftime("%Y-%m-%d"),
            "start": page,
            "limit": page_size,
        }
    if source == "interaction":
        return "/api/v1/tool/interaction/search", {
            "com": "",
            "keyword": "",
            "start_date": start_date or "2013-01-01",
            "end_date": end_date or datetime.now().strftime("%Y-%m-%d"),
            "start": page,
            "limit": page_size,
            "sort_time": 0,
            "sort_code": 0,
            "sort_name": 0,
            "type": 0,
        }
    if source == "industry":
        return "/api/v1/industry/list", {"keyword": "", "start": page, "limit": page_size}
    raise ValueError(f"不支持的栏目: {source}")


def extract_items(source: str, response_data: dict) -> list[dict]:
    data = response_data.get("data")
    if source == "timeline":
        flattened = []
        for date_group in data or []:
            for item in date_group.get("list") or []:
                copied = dict(item)
                copied["_timeline_date"] = date_group.get("date", "")
                flattened.append(copied)
        return flattened
    if isinstance(data, dict):
        return data.get("result") or []
    return []


def total_pages(response_data: dict) -> int:
    data = response_data.get("data") or {}
    return int(data.get("totalPages") or 0) if isinstance(data, dict) else 0


def _json_list(value) -> list:
    if isinstance(value, list):
        return value
    if not value:
        return []
    try:
        result = json.loads(value)
        return result if isinstance(result, list) else []
    except (TypeError, ValueError):
        return []


def _with_images(content: str, images) -> str:
    image_urls = _json_list(images)
    if not image_urls:
        return content or ""
    image_html = "".join(
        f'<p><img src="{html.escape(str(url), quote=True)}" alt="栏目图片"></p>'
        for url in image_urls if url
    )
    return (content or "") + image_html


def _base_item(source: str, source_id, title: str, content: str) -> dict:
    source_id = str(source_id or "")
    return {
        "id": f"{source}_{source_id}" if source_id else "",
        "source_id": source_id,
        "title": title or "",
        "content": content or "",
        "summary": "",
        "author": "",
        "author_id": "",
        "publish_time": "",
        "view_count": 0,
        "like_count": 0,
        "comment_count": 0,
        "share_count": 0,
        "section": source,
        "section_name": SOURCE_NAMES.get(source, source),
        "stock_codes": [],
        "stock_names": [],
        "tags": [],
        "attachments": [],
        "url": "",
        "collected_at": datetime.now().isoformat(),
    }


def normalize_item(raw: dict, source: str) -> Optional[dict]:
    if source in COMMUNITY_SOURCES or source == "follow":
        source_id = raw.get("article_id")
        item = _base_item(source, source_id, raw.get("title", ""), _with_images(raw.get("content", ""), raw.get("image")))
        user = raw.get("user") or {}
        stock_list = raw.get("stock_list") or []
        item.update({
            "summary": raw.get("subtitle") or raw.get("summary") or "",
            "author": user.get("nickname") or raw.get("nickname") or "",
            "author_id": user.get("user_id") or raw.get("user_id") or "",
            "publish_time": raw.get("sync_time") or raw.get("create_time") or "",
            "view_count": raw.get("browsers_count") or raw.get("view_count") or 0,
            "like_count": raw.get("like_count") or 0,
            "comment_count": raw.get("comment_count") or 0,
            "share_count": raw.get("forward_count") or 0,
            "stock_codes": [x.get("code", "") for x in stock_list if isinstance(x, dict)],
            "stock_names": [x.get("name", "") for x in stock_list if isinstance(x, dict)],
            "tags": raw.get("categoryIdSet") or [],
            "category_ids": raw.get("categoryIdSet") or [],
            "url": f"https://www.jiuyangongshe.com/a/{source_id}",
        })
        return item

    if source == "plan":
        source_id = raw.get("article_id")
        item = _base_item(source, source_id, raw.get("title") or raw.get("stock_name", ""), _with_images(raw.get("content", ""), raw.get("image")))
        item.update({
            "author": raw.get("nickname") or "",
            "author_id": raw.get("user_id") or "",
            "publish_time": raw.get("sync_time") or raw.get("create_time") or "",
            "view_count": raw.get("browsers_count") or 0,
            "like_count": raw.get("like_count") or 0,
            "comment_count": raw.get("comment_count") or 0,
            "share_count": raw.get("forward_count") or 0,
            "stock_codes": [raw.get("stock_code", "")] if raw.get("stock_code") else [],
            "stock_names": [raw.get("stock_name", "")] if raw.get("stock_name") else [],
            "url": f"https://www.jiuyangongshe.com/a/{source_id}",
        })
        return item

    if source == "announcement":
        source_id = raw.get("announcement_id")
        item = _base_item(source, source_id, raw.get("title", ""), raw.get("content", ""))
        pdf = raw.get("pdf")
        item.update({
            "author": raw.get("name") or "",
            "publish_time": raw.get("rec_time") or raw.get("date") or "",
            "stock_codes": [raw.get("code", "")] if raw.get("code") else [],
            "stock_names": [raw.get("name", "")] if raw.get("name") else [],
            "tags": [x for x in str(raw.get("category_codes") or "").split(",") if x],
            "attachments": [{"type": "pdf", "url": pdf}] if pdf else [],
            "url": f"https://www.jiuyangongshe.com/announcement/{source_id}",
        })
        return item

    if source == "interaction":
        source_id = raw.get("TEXTID") or raw.get("text_id")
        question = raw.get("F001V") or raw.get("question") or ""
        answer = raw.get("F002V") or raw.get("answer") or ""
        content = f"<h2>投资者提问</h2><p>{question}</p><h2>公司回复</h2><p>{answer}</p>"
        stock_name = raw.get("stock_name") or raw.get("SECNAME") or ""
        stock_code = raw.get("stock_code") or raw.get("SECCODE") or ""
        item = _base_item(source, source_id, f"{stock_name} 投资者互动", content)
        item.update({
            "publish_time": raw.get("F004D") or raw.get("DECLAREDATE") or "",
            "stock_codes": [stock_code] if stock_code else [],
            "stock_names": [stock_name] if stock_name else [],
            "url": f"https://www.jiuyangongshe.com/announcement/{source_id}?type=action",
        })
        return item

    if source == "industry":
        source_id = raw.get("industry_id")
        item = _base_item(source, source_id, raw.get("title", ""), _with_images(raw.get("content", ""), raw.get("imgs")))
        item.update({
            "author": raw.get("author") or "",
            "publish_time": raw.get("update_time") or raw.get("create_time") or "",
            "view_count": raw.get("browsers_count") or 0,
            "share_count": raw.get("forward_count") or 0,
            "tags": str(raw.get("keyword") or "").split(),
            "url": f"https://www.jiuyangongshe.com/industryChain/{source_id}",
        })
        return item

    if source == "timeline":
        source_id = raw.get("article_id") or (raw.get("timeline") or {}).get("timeline_id")
        timeline = raw.get("timeline") or {}
        user = raw.get("user") or {}
        themes = timeline.get("theme_list") or []
        item = _base_item(source, source_id, raw.get("title", ""), raw.get("content", ""))
        item.update({
            "author": user.get("nickname") or "",
            "author_id": user.get("user_id") or raw.get("user_id") or "",
            "publish_time": raw.get("_timeline_date") or timeline.get("date") or "",
            "like_count": raw.get("like_count") or 0,
            "comment_count": raw.get("comment_count") or 0,
            "share_count": raw.get("forward_count") or 0,
            "tags": [x.get("name", "") for x in themes if isinstance(x, dict)],
            "url": f"https://www.jiuyangongshe.com/timeline?date={raw.get('_timeline_date') or timeline.get('date') or ''}",
        })
        return item

    if source == "action":
        article = raw.get("article") if isinstance(raw.get("article"), dict) else raw
        action_info = article.get("action_info") or {}
        source_id = article.get("article_id") or raw.get("action_id") or raw.get("id")
        title = article.get("title") or action_info.get("title") or raw.get("stock_name") or raw.get("name") or "异动"
        content = article.get("content") or action_info.get("expound") or raw.get("content") or ""
        item = _base_item(source, source_id, title, _with_images(content, article.get("image")))
        stock_list = article.get("stock_list") or raw.get("stock_list") or []
        item.update({
            "author": (article.get("user") or {}).get("nickname") or article.get("nickname") or "",
            "author_id": article.get("user_id") or "",
            "publish_time": article.get("sync_time") or article.get("create_time") or raw.get("create_time") or "",
            "like_count": article.get("like_count") or 0,
            "comment_count": article.get("comment_count") or 0,
            "share_count": article.get("forward_count") or 0,
            "stock_codes": [x.get("code", "") for x in stock_list if isinstance(x, dict)],
            "stock_names": [x.get("name", "") for x in stock_list if isinstance(x, dict)],
            "tags": [raw.get("_action_field_name", "")] if raw.get("_action_field_name") else [],
            "url": f"https://www.jiuyangongshe.com/a/{source_id}" if source_id else "https://www.jiuyangongshe.com/action",
        })
        return item

    return None
