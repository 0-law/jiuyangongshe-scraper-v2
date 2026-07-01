# -*- coding: utf-8 -*-
"""
内容解析器 - 可插拔解析引擎，支持自定义字段映射
"""
import re
import json
import logging
from datetime import datetime
from typing import Any, Optional, Callable
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

logger = logging.getLogger("scraper.parser")


@dataclass
class ParseRule:
    """解析规则"""
    name: str                          # 规则名称
    selector: str                      # CSS 选择器
    attribute: Optional[str] = None    # 提取属性（如 href, src），None 表示提取文本
    regex: Optional[str] = None        # 正则提取
    transform: Optional[str] = None    # 转换函数: "int" / "float" / "datetime" / "strip"
    default: Any = ""                  # 默认值
    is_list: bool = False              # 是否提取列表
    fields: list = field(default_factory=list)  # 列表项的子字段（嵌套解析）


class ContentParser:
    """
    内容解析器
    支持：
    - CSS 选择器 + 属性提取
    - 正则匹配
    - 类型转换
    - 嵌套解析
    - 自定义解析函数注入
    """

    # 内置转换函数
    TRANSFORMS = {
        "int": lambda x: int(x) if x else 0,
        "float": lambda x: float(x) if x else 0.0,
        "strip": lambda x: x.strip() if x else "",
        "lower": lambda x: x.lower() if x else "",
        "upper": lambda x: x.upper() if x else "",
    }

    def __init__(self):
        self._custom_transforms: dict[str, Callable] = {}

    def register_transform(self, name: str, func: Callable):
        """注册自定义转换函数"""
        self._custom_transforms[name] = func

    def parse_html(self, html: str, rules: list[ParseRule]) -> dict:
        """
        解析 HTML 内容
        :param html: HTML 字符串
        :param rules: 解析规则列表
        :return: 解析结果字典
        """
        soup = BeautifulSoup(html, "lxml")
        result = {}

        for rule in rules:
            try:
                if rule.is_list:
                    result[rule.name] = self._parse_list(soup, rule)
                else:
                    result[rule.name] = self._parse_single(soup, rule)
            except Exception as e:
                logger.warning(f"解析规则 [{rule.name}] 执行失败: {e}")
                result[rule.name] = rule.default

        return result

    def _parse_single(self, soup: BeautifulSoup, rule: ParseRule) -> Any:
        """解析单个元素"""
        el = soup.select_one(rule.selector)
        if el is None:
            return rule.default

        # 提取值
        if rule.attribute:
            value = el.get(rule.attribute, rule.default)
        else:
            value = el.get_text(strip=True)

        return self._apply_transforms(value, rule)

    def _parse_list(self, soup: BeautifulSoup, rule: ParseRule) -> list:
        """解析列表元素"""
        elements = soup.select(rule.selector)
        results = []

        for el in elements:
            if rule.fields:
                # 嵌套解析
                item = {}
                for sub_rule in rule.fields:
                    item[sub_rule.name] = self._parse_single_from_element(el, sub_rule)
                results.append(item)
            else:
                # 简单列表
                if rule.attribute:
                    value = el.get(rule.attribute, rule.default)
                else:
                    value = el.get_text(strip=True)
                results.append(self._apply_transforms(value, rule))

        return results

    def _parse_single_from_element(self, el, rule: ParseRule) -> Any:
        """从已知元素解析单个值"""
        sub_el = el.select_one(rule.selector) if rule.selector else el
        if sub_el is None:
            return rule.default

        if rule.attribute:
            value = sub_el.get(rule.attribute, rule.default)
        else:
            value = sub_el.get_text(strip=True)

        return self._apply_transforms(value, rule)

    def _apply_transforms(self, value: str, rule: ParseRule) -> Any:
        """应用转换函数"""
        if not value:
            return rule.default

        result = value

        # 正则提取
        if rule.regex:
            match = re.search(rule.regex, str(result))
            result = match.group(1) if match else rule.default

        # 类型转换
        if rule.transform:
            all_transforms = {**self.TRANSFORMS, **self._custom_transforms}
            if rule.transform in all_transforms:
                try:
                    result = all_transforms[rule.transform](result)
                except Exception:
                    result = rule.default

        return result

    def parse_api_json(self, data: dict, field_map: dict) -> dict:
        """
        解析 API 返回的 JSON 数据
        :param data: 原始 JSON
        :param field_map: 字段映射 {"目标字段": "原始路径"}，支持点号嵌套
        :return: 解析结果
        """
        result = {}
        for target, source_path in field_map.items():
            result[target] = self._get_nested(data, source_path)
        return result

    @staticmethod
    def _get_nested(data: dict, path: str, default: Any = "") -> Any:
        """从嵌套字典中按点号路径获取值"""
        keys = path.split(".")
        current = data
        for key in keys:
            if isinstance(current, dict):
                current = current.get(key)
            elif isinstance(current, list) and key.isdigit():
                idx = int(key)
                current = current[idx] if idx < len(current) else None
            else:
                return default
            if current is None:
                return default
        return current if current is not None else default


# ============================================================
# 韭研公社预定义解析规则
# ============================================================

JIUYANG_POST_RULES = [
    ParseRule(name="title", selector=".post-title, h1, .article-title"),
    ParseRule(name="content", selector=".post-content, .article-content, .detail-content"),
    ParseRule(name="author", selector=".author-name, .user-name, .nickname"),
    ParseRule(name="author_id", selector=".author-name, .user-name", attribute="data-user-id"),
    ParseRule(name="publish_time", selector=".publish-time, .post-time, .time"),
    ParseRule(name="view_count", selector=".view-count, .read-count", transform="int"),
    ParseRule(name="like_count", selector=".like-count, .praise-count", transform="int"),
    ParseRule(name="comment_count", selector=".comment-count, .reply-count", transform="int"),
    ParseRule(name="tags", selector=".tag-item, .topic-tag", is_list=True),
    ParseRule(name="source_url", selector="link[rel='canonical']", attribute="href"),
]

JIUYANG_POST_LIST_RULES = [
    ParseRule(
        name="posts",
        selector=".post-item, .article-item, .feed-item, .list-item",
        is_list=True,
        fields=[
            ParseRule(name="title", selector=".title, h2, h3, .post-title"),
            ParseRule(name="url", selector="a", attribute="href"),
            ParseRule(name="author", selector=".author, .user-name"),
            ParseRule(name="time", selector=".time, .publish-time"),
            ParseRule(name="summary", selector=".summary, .desc, .excerpt"),
            ParseRule(name="views", selector=".views, .view-count", transform="int"),
            ParseRule(name="post_id", selector="a", attribute="data-id"),
        ],
    ),
]
