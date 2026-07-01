# -*- coding: utf-8 -*-
"""
数据导出器 - 支持 JSON / CSV / Excel / SQLite 多格式导出
"""
import json
import csv
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

from .content_cleaner import markdown_filename

logger = logging.getLogger("scraper.exporter")


class DataExporter:
    """
    数据导出器
    - JSON: 结构化完整数据
    - CSV: 扁平化表格
    - Excel (.xlsx): 多 Sheet 工作簿
    - SQLite: 关系型数据库
    """

    def __init__(self, output_dir: str = "./outputs", encoding: str = "utf-8-sig"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.encoding = encoding
        self._timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    def _build_filename(self, name: str, ext: str) -> Path:
        return self.output_dir / f"{name}_{self._timestamp}.{ext}"

    @staticmethod
    def _clean_export_item(item: dict) -> dict:
        """构造对用户友好的导出记录。

        采集详情接口返回的 content 通常是大段 HTML/style。清洗阶段已经生成
        content_text 和 content_markdown；默认导出时让 content 指向纯文本，
        避免 JSON/CSV/Excel 里一打开就是一堆 HTML 代码。
        """
        result = dict(item)
        if result.get("content_text"):
            result["content"] = result.get("content_text", "")
        elif "<" in str(result.get("content", "")) and ">" in str(result.get("content", "")):
            result["content"] = BeautifulSoup(str(result.get("content", "")), "lxml").get_text("\n", strip=True)
        result.pop("raw_content", None)
        return result

    @classmethod
    def _clean_export_data(cls, data: list[dict]) -> list[dict]:
        return [cls._clean_export_item(item) for item in data]

    # ---- JSON ----

    def export_json(self, data: list[dict], name: str = "data") -> Path:
        """导出 JSON"""
        filepath = self._build_filename(name, "json")
        data = self._clean_export_data(data)
        with open(filepath, "w", encoding=self.encoding) as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info(f"JSON 导出完成: {filepath} ({len(data)} 条)")
        return filepath

    # ---- Markdown ----

    def export_markdown(self, data: list[dict], name: str = "markdown") -> Path:
        """导出每篇文章一个 Markdown 文件，并生成 index.md。"""
        out_dir = self.output_dir / name
        out_dir.mkdir(parents=True, exist_ok=True)

        index_lines = ["# 韭研公社采集结果", ""]
        for idx, item in enumerate(data, 1):
            filename = markdown_filename(item, idx)
            filepath = out_dir / filename
            filepath.write_text(item.get("content_markdown", ""), encoding="utf-8")
            title = item.get("title") or filename
            index_lines.append(f"- [{title}]({filename})")

        (out_dir / "index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
        logger.info(f"Markdown 导出完成: {out_dir} ({len(data)} 篇)")
        return out_dir

    # ---- CSV ----

    def export_csv(self, data: list[dict], name: str = "data", fields: Optional[list[str]] = None) -> Path:
        """导出 CSV"""
        filepath = self._build_filename(name, "csv")
        data = self._clean_export_data(data)
        if not data:
            Path(filepath).touch()
            return filepath

        # 确定字段
        if fields is None:
            fields = list(data[0].keys())

        # 展平嵌套字段
        flat_data = [self._flatten(item) for item in data]
        all_fields = self._collect_fields(flat_data)
        ordered_fields = [f for f in fields if f in all_fields] + [f for f in all_fields if f not in fields]

        with open(filepath, "w", encoding=self.encoding, newline="") as f:
            writer = csv.DictWriter(f, fieldnames=ordered_fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(flat_data)

        logger.info(f"CSV 导出完成: {filepath} ({len(data)} 条, {len(ordered_fields)} 列)")
        return filepath

    # ---- Excel ----

    def export_excel(self, datasets: dict[str, list[dict]], filename: str = "data") -> Path:
        """
        导出 Excel（多 Sheet）
        :param datasets: {"Sheet名": [数据列表]}
        """
        try:
            import openpyxl
        except ImportError:
            logger.error("请安装 openpyxl: pip install openpyxl")
            raise

        filepath = self._build_filename(filename, "xlsx")
        wb = openpyxl.Workbook()
        wb.remove(wb.active)  # 删除默认 sheet

        for sheet_name, data in datasets.items():
            data = self._clean_export_data(data)
            if not data:
                continue
            ws = wb.create_sheet(title=sheet_name[:31])  # Excel sheet 名限制 31 字符

            # 确定字段
            flat_data = [self._flatten(item) for item in data]
            all_fields = self._collect_fields(flat_data)

            # 写表头
            for col_idx, field in enumerate(all_fields, 1):
                ws.cell(row=1, column=col_idx, value=field)

            # 写数据
            for row_idx, item in enumerate(flat_data, 2):
                for col_idx, field in enumerate(all_fields, 1):
                    val = item.get(field, "")
                    # 处理复杂类型
                    if isinstance(val, (list, dict)):
                        val = json.dumps(val, ensure_ascii=False)
                    ws.cell(row=row_idx, column=col_idx, value=val)

            # 自动列宽（近似）
            for col_idx, field in enumerate(all_fields, 1):
                max_len = max(len(str(field)), 10)
                for row_idx in range(2, min(len(flat_data) + 2, 100)):  # 采样前 100 行
                    val = ws.cell(row=row_idx, column=col_idx).value
                    if val:
                        max_len = max(max_len, min(len(str(val)), 50))
                ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = max_len + 2

        wb.save(filepath)
        total = sum(len(v) for v in datasets.values())
        logger.info(f"Excel 导出完成: {filepath} ({len(datasets)} sheets, {total} 条)")
        return filepath

    # ---- SQLite ----

    def export_sqlite(self, datasets: dict[str, list[dict]], db_name: str = "data") -> Path:
        """导出 SQLite 数据库"""
        import sqlite3

        filepath = self.output_dir / f"{db_name}.db"
        conn = sqlite3.connect(str(filepath))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")

        for table_name, data in datasets.items():
            data = self._clean_export_data(data)
            if not data:
                continue

            # 展平并收集字段
            flat_data = [self._flatten(item) for item in data]
            all_fields = self._collect_fields(flat_data)

            # 清理表名
            safe_name = self._safe_table_name(table_name)

            # 创建表
            columns = ", ".join(f'"{f}" TEXT' for f in all_fields)
            conn.execute(f'CREATE TABLE IF NOT EXISTS "{safe_name}" (id INTEGER PRIMARY KEY AUTOINCREMENT, {columns})')

            # 批量插入
            placeholders = ", ".join("?" for _ in all_fields)
            quoted_fields = [f'"{f}"' for f in all_fields]
            sql = f'INSERT INTO "{safe_name}" ({", ".join(quoted_fields)}) VALUES ({placeholders})'
            rows = [[str(item.get(f, "")) for f in all_fields] for item in flat_data]
            conn.executemany(sql, rows)

        conn.commit()
        conn.close()

        total = sum(len(v) for v in datasets.values())
        logger.info(f"SQLite 导出完成: {filepath} ({len(datasets)} tables, {total} 条)")
        return filepath

    # ---- 工具方法 ----

    @staticmethod
    def _flatten(item: dict, parent_key: str = "", sep: str = "_") -> dict:
        """展平嵌套字典"""
        result = {}
        for k, v in item.items():
            new_key = f"{parent_key}{sep}{k}" if parent_key else k
            if isinstance(v, dict):
                result.update(DataExporter._flatten(v, new_key, sep))
            elif isinstance(v, list):
                # 列表转为 JSON 字符串
                result[new_key] = json.dumps(v, ensure_ascii=False) if v else ""
            else:
                result[new_key] = v
        return result

    @staticmethod
    def _collect_fields(data: list[dict]) -> list[str]:
        """收集所有字段名"""
        fields = []
        seen = set()
        for item in data:
            for key in item:
                if key not in seen:
                    fields.append(key)
                    seen.add(key)
        return fields

    @staticmethod
    def _safe_table_name(name: str) -> str:
        """清理表名"""
        import re
        name = re.sub(r'[^\w]', '_', name)
        if name[0].isdigit():
            name = f"t_{name}"
        return name[:64]
