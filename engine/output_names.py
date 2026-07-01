# -*- coding: utf-8 -*-
"""用户可读的输出目录/文件命名。

内部仍使用英文 source id 参与接口和去重；落盘目录用拼音，方便直接浏览。
"""
from __future__ import annotations

from .column_sources import SOURCE_NAMES

DIR_NAMES = {
    "root": "shuchu",
    "markdown": "wenzhang",
    "media": "tupian",
    "columns": "lanmu",
    "marvis_tasks": "maweisi_renwu",
    "images": "tupian",
    "markdown_final": "wenzhang_zuizhong",
}

FILE_NAMES = {
    "jiuyangongshe": "jiuyangongshe",
    "markdown": "wenzhang",
}

SOURCE_PINYIN = {
    "study": "yanxuan",
    "square": "guangchang",
    "life": "shenghuoqu",
    "action": "yidong",
    "follow": "guanzhu",
    "plan": "jiaoyijihua",
    "announcement": "sougonggao",
    "interaction": "souhudong",
    "industry": "chanyeku",
    "timeline": "shijianzhou",
}


def dir_name(key: str) -> str:
    return DIR_NAMES.get(key, key)


def file_name(key: str) -> str:
    return FILE_NAMES.get(key, SOURCE_PINYIN.get(key, key))


def source_dir(source: str) -> str:
    return SOURCE_PINYIN.get(source, source)


def source_display(source: str) -> str:
    return SOURCE_NAMES.get(source, source)
