# -*- coding: utf-8 -*-
"""
PyQt6 主界面 v3 — 韭研公社全站采集系统
现代亮色主题 · 日期选择器 · Chrome Cookie 自动提取
"""
import sys
import json
import yaml
import html
import logging
import subprocess
import traceback
import requests
from pathlib import Path
from datetime import datetime
from typing import Optional

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGroupBox, QLabel, QLineEdit, QSpinBox, QDoubleSpinBox,
    QComboBox, QCheckBox, QPushButton, QTextEdit, QTabWidget,
    QTextBrowser,
    QFileDialog, QMessageBox, QProgressBar, QSplitter, QListWidget,
    QListWidgetItem, QGridLayout, QFormLayout, QScrollArea, QDateEdit,
    QFrame, QSizePolicy,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QDate
from PyQt6.QtGui import QFont, QIcon, QColor, QPalette

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from engine.core import ScraperEngine
from engine.cookie_extractor_direct import extract as extract_chrome_cookie, get_last_error as get_cookie_extract_error
from engine.cookie_utils import load_cookie_file, verify_cookie_file
from engine.subprocess_utils import clean_subprocess_env, project_python
from engine.exporter import DataExporter
from engine.marvis_tasks import (
    DEFAULT_MARVIS_INBOX,
    merge_marvis_results,
    publish_marvis_task_inbox,
    sync_inbox_results,
    write_marvis_task_package,
)
from engine.output_names import dir_name, file_name

logger = logging.getLogger("scraper.gui")


# ──────────────────────────────────────────────
# 采集线程
# ──────────────────────────────────────────────

class CollectorThread(QThread):
    progress_signal = pyqtSignal(dict)
    item_signal = pyqtSignal(dict)
    error_signal = pyqtSignal(str)
    complete_signal = pyqtSignal(dict)
    log_signal = pyqtSignal(str)

    def __init__(self, config: dict):
        super().__init__()
        self.config = config
        self.engine: Optional[ScraperEngine] = None

    def run(self):
        try:
            self.engine = ScraperEngine(self.config)
            self.engine.on_progress(lambda p: self.progress_signal.emit(p))
            self.engine.on_item(lambda item: self.item_signal.emit(item))
            self.engine.on_error(lambda e: self.error_signal.emit(e))
            self.engine.on_complete(lambda data: self.complete_signal.emit(data))
            self.engine.start()
            while self.engine and self.engine._running:
                self.msleep(100)
        except Exception as e:
            self.error_signal.emit(f"引擎启动失败: {e}")

    def pause(self):
        if self.engine:
            self.engine.pause()

    def resume(self):
        if self.engine:
            self.engine.resume()

    def stop(self):
        if self.engine:
            self.engine.stop()


class CookieVerifyWorker(QThread):
    """异步验证 Cookie 有效性"""
    result_signal = pyqtSignal(bool, str)  # valid, message

    def __init__(self, cookie_file: str):
        super().__init__()
        self.cookie_file = cookie_file

    def run(self):
        try:
            cookie_path = Path(self.cookie_file)
            if not cookie_path.exists():
                self.result_signal.emit(False, f"Cookie 文件不存在: {self.cookie_file}")
                return
            valid, message = verify_cookie_file(cookie_path)
            self.result_signal.emit(valid, message)
        except Exception as e:
            self.result_signal.emit(False, f"Cookie 验证异常: {e}")


class PlaywrightLoginWorker(QThread):
    """在独立线程里检测/刷新 Playwright 登录态，避免阻塞 PyQt 主线程。"""
    result_signal = pyqtSignal(bool, str, int, str)  # valid, message, cookie_count, current_url
    error_signal = pyqtSignal(str)
    log_signal = pyqtSignal(str)

    def __init__(self, profile_dir: str, base_url: str, proxy: Optional[str] = None):
        super().__init__()
        self.profile_dir = profile_dir
        self.base_url = base_url
        self.proxy = proxy

    def run(self):
        try:
            profile_path = Path(self.profile_dir)
            if not profile_path.is_absolute():
                profile_path = PROJECT_ROOT / profile_path
            cookie_file = str(profile_path / "playwright_cookie.txt")
            cmd = [
                project_python(),
                "-m",
                "engine.playwright_auth_subprocess",
                "--profile-dir",
                self.profile_dir,
                "--base-url",
                self.base_url,
                "--interactive",
                "--cookie-file",
                cookie_file,
            ]
            if self.proxy:
                cmd.extend(["--proxy", self.proxy])
            self.log_signal.emit(f"Playwright 子进程 Python: {cmd[0]}")
            self.log_signal.emit(f"Playwright 子进程命令: {' '.join(cmd)}")
            completed = subprocess.run(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=clean_subprocess_env(),
                text=True,
                capture_output=True,
                timeout=660,
            )
            self.log_signal.emit(f"Playwright 子进程返回码: {completed.returncode}")
            if completed.stdout:
                self.log_signal.emit(f"Playwright 子进程 stdout: {completed.stdout.strip()[-1000:]}")
            if completed.stderr:
                self.log_signal.emit(f"Playwright 子进程 stderr: {completed.stderr.strip()[-1000:]}")
            payload = {}
            for line in reversed((completed.stdout or "").strip().splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    payload = json.loads(line)
                    break
            if not payload and completed.returncode == 0 and Path(cookie_file).exists():
                valid, message = verify_cookie_file(cookie_file)
                self.log_signal.emit(f"Playwright Cookie 文件兜底验证: {message}")
                if valid:
                    self.result_signal.emit(True, message, 0, self.base_url)
                    return
            if not payload.get("ok", False):
                message = payload.get("traceback") or payload.get("message") or completed.stderr or "Playwright 子进程失败"
                self.error_signal.emit(message)
                return
            self.result_signal.emit(
                bool(payload.get("valid")),
                payload.get("message", ""),
                int(payload.get("cookie_count") or 0),
                payload.get("current_url", ""),
            )
        except Exception:
            self.error_signal.emit(traceback.format_exc())


# ──────────────────────────────────────────────
# 全局样式表
# ──────────────────────────────────────────────

STYLE_SHEET = """
/* 全局 */
QMainWindow, QWidget {
    background-color: #F5F6FA;
    color: #2C3E50;
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #E0E4EA;
    border-radius: 6px;
    background-color: #FFFFFF;
    margin-top: -1px;
}
QTabBar::tab {
    background: #EBEEF3;
    color: #5A6C7D;
    padding: 10px 24px;
    margin-right: 2px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-size: 13px;
    font-weight: 500;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    color: #1677FF;
    font-weight: 700;
    border-bottom: 2px solid #1677FF;
}
QTabBar::tab:hover:!selected {
    background: #DEE3EB;
    color: #34495E;
}
QGroupBox {
    border: 1px solid #E0E4EA;
    border-radius: 8px;
    margin-top: 12px;
    padding: 16px 12px 12px 12px;
    background-color: #FFFFFF;
    font-weight: 600;
    color: #2C3E50;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 8px;
    color: #1677FF;
}
QPushButton {
    background-color: #1677FF;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 8px 20px;
    font-weight: 600;
    font-size: 13px;
}
QPushButton:hover {
    background-color: #4096FF;
}
QPushButton:pressed {
    background-color: #0958D9;
}
QPushButton:disabled {
    background-color: #C5CDD6;
    color: #8C9AAA;
}
QPushButton#secondaryBtn {
    background-color: #FFFFFF;
    color: #1677FF;
    border: 1px solid #1677FF;
}
QPushButton#secondaryBtn:hover {
    background-color: #E6F4FF;
    border-color: #4096FF;
    color: #4096FF;
}
QPushButton#dangerBtn {
    background-color: #FF4D4F;
}
QPushButton#dangerBtn:hover {
    background-color: #FF7875;
}
QPushButton#successBtn {
    background-color: #52C41A;
}
QPushButton#successBtn:hover {
    background-color: #73D13D;
}
QPushButton#chromeBtn {
    background-color: #FFFFFF;
    color: #1A73E8;
    border: 1px solid #DADCE0;
    padding: 6px 14px;
    font-size: 12px;
}
QPushButton#chromeBtn:hover {
    background-color: #E8F0FE;
    border-color: #1A73E8;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {
    border: 1px solid #D9DDE3;
    border-radius: 4px;
    padding: 5px 10px;
    background-color: #FFFFFF;
    color: #2C3E50;
    min-height: 22px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateEdit:focus {
    border-color: #1677FF;
    border-width: 2px;
}
QComboBox::drop-down {
    border: none;
    padding-right: 8px;
}
QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    border: 1px solid #E0E4EA;
    selection-background-color: #E6F4FF;
    selection-color: #1677FF;
}
QCheckBox {
    spacing: 6px;
    color: #2C3E50;
}
QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border: 2px solid #BDBDBD;
    border-radius: 3px;
    background-color: #FFFFFF;
}
QCheckBox::indicator:checked {
    background-color: #4CAF50;
    border-color: #388E3C;
}
QTextEdit {
    border: 1px solid #D9DDE3;
    border-radius: 4px;
    background-color: #FFFFFF;
    color: #2C3E50;
    padding: 6px;
}
QProgressBar {
    border: none;
    border-radius: 4px;
    background-color: #E8ECF1;
    text-align: center;
    color: #2C3E50;
    height: 20px;
}
QProgressBar::chunk {
    background-color: #1677FF;
    border-radius: 4px;
}
QScrollBar:vertical {
    background: #F5F6FA;
    width: 8px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #C0C8D2;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #8C9AAA;
}
QLabel#sectionTitle {
    font-size: 14px;
    font-weight: 700;
    color: #1677FF;
    margin-top: 8px;
    margin-bottom: 4px;
}
QLabel#cookieLabel {
    color: #8C9AAA;
    font-size: 12px;
    padding-left: 6px;
}
QLabel#cookieLabelActive {
    color: #52C41A;
    font-size: 12px;
    padding-left: 6px;
    font-weight: 600;
}
QLabel#cookieLabelExpired {
    color: #FF4D4F;
    font-size: 12px;
    padding-left: 6px;
    font-weight: 600;
}
QFrame#separator {
    background-color: #E0E4EA;
    max-height: 1px;
}
"""


# ──────────────────────────────────────────────
# 主窗口
# ──────────────────────────────────────────────

class MainWindow(QMainWindow):
    WINDOW_TITLE = "韭研公社全站采集系统 v3"
    WINDOW_SIZE = (1280, 860)

    EXPORT_FORMATS = [
        ("json", "JSON"),
        ("csv", "CSV"),
        ("excel", "Excel (.xlsx)"),
        ("sqlite", "SQLite (.db)"),
        ("all", "全部格式"),
    ]

    def __init__(self):
        super().__init__()
        self.setWindowTitle(self.WINDOW_TITLE)
        self.resize(*self.WINDOW_SIZE)

        self.config: dict = {}
        self.collector_thread: Optional[CollectorThread] = None
        self._log_lines: list[str] = []
        self._collected_data: dict = {}
        self._config_file = PROJECT_ROOT / "config.json"

        self._init_ui()
        self._load_default_config()
        self._apply_config_to_ui()

    # ── UI 初始化 ──────────────────────────

    def _init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        self._main_layout = main_layout
        main_layout.setContentsMargins(16, 12, 16, 12)
        main_layout.setSpacing(10)

        # ── 顶部工具栏 ──
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)

        self.btn_load_config = QPushButton("加载配置")
        self.btn_load_config.setObjectName("secondaryBtn")
        self.btn_save_config = QPushButton("保存配置")
        self.btn_save_config.setObjectName("secondaryBtn")

        self.btn_chrome_cookie = QPushButton("登录/刷新登录态")
        self.btn_chrome_cookie.setObjectName("chromeBtn")
        self.btn_chrome_cookie.setToolTip("使用 Playwright 独立 browser_profile 登录并复用登录态")

        self.btn_load_cookie = QPushButton("手动加载 Cookie")
        self.btn_load_cookie.setObjectName("secondaryBtn")

        self.cookie_label = QLabel("Playwright: 未登录")
        self.cookie_label.setObjectName("cookieLabel")

        toolbar.addWidget(self.btn_load_config)
        toolbar.addWidget(self.btn_save_config)
        toolbar.addWidget(self.btn_chrome_cookie)
        toolbar.addWidget(self.btn_load_cookie)
        toolbar.addWidget(self.cookie_label)
        toolbar.addStretch()

        # 版本标签
        version_label = QLabel("v3.0")
        version_label.setStyleSheet("color: #C0C8D2; font-size: 12px;")
        toolbar.addWidget(version_label)

        main_layout.addLayout(toolbar)

        # ── 中部：标签页 ──
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_basic_tab(), "基础设置")
        self.tabs.addTab(self._build_request_tab(), "请求控制")
        self.tabs.addTab(self._build_anti_block_tab(), "反屏蔽")
        self.tabs.addTab(self._build_content_tab(), "内容选择")
        self.tabs.addTab(self._build_export_tab(), "导出设置")
        self.tabs.setMaximumHeight(300)
        main_layout.addWidget(self.tabs, stretch=0)

        # ── 底部 ──
        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(8)

        # 进度条
        progress_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_label = QLabel("就绪")
        self.progress_label.setStyleSheet("color: #8C9AAA; font-size: 12px;")
        progress_row.addWidget(self.progress_bar, stretch=1)
        progress_row.addWidget(self.progress_label)
        bottom_layout.addLayout(progress_row)

        # 日志
        self.log_output = QTextBrowser()
        self.log_output.setReadOnly(True)
        self.log_output.setOpenExternalLinks(True)
        self.log_output.setMinimumHeight(260)
        self.log_output.setFont(QFont("Consolas", 9))
        bottom_layout.addWidget(self.log_output, stretch=1)

        # 控制按钮
        ctrl = QHBoxLayout()
        ctrl.setSpacing(12)
        self.btn_start = QPushButton("开始采集")
        self.btn_start.setObjectName("successBtn")
        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setEnabled(False)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("dangerBtn")
        self.btn_stop.setEnabled(False)
        self.btn_export = QPushButton("导出数据")
        self.btn_export.setObjectName("secondaryBtn")
        self.btn_marvis_merge = QPushButton("回填马维斯")
        self.btn_marvis_merge.setObjectName("secondaryBtn")
        ctrl.addStretch()
        ctrl.addWidget(self.btn_start)
        ctrl.addWidget(self.btn_pause)
        ctrl.addWidget(self.btn_stop)
        ctrl.addWidget(self.btn_export)
        ctrl.addWidget(self.btn_marvis_merge)
        bottom_layout.addLayout(ctrl)

        main_layout.addWidget(bottom, stretch=1)

        # ── 信号 ──
        self.btn_load_config.clicked.connect(self._on_load_config)
        self.btn_save_config.clicked.connect(self._on_save_config)
        self.btn_chrome_cookie.clicked.connect(self._on_chrome_cookie)
        self.btn_load_cookie.clicked.connect(self._on_load_cookie)
        self.btn_start.clicked.connect(self._on_start)
        self.btn_pause.clicked.connect(self._on_pause)
        self.btn_stop.clicked.connect(self._on_stop)
        self.btn_export.clicked.connect(self._on_export)
        self.btn_marvis_merge.clicked.connect(self._on_marvis_merge)
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _on_tab_changed(self, index: int):
        show_log = index == 0
        self.log_output.setVisible(show_log)
        self.tabs.setMaximumHeight(300 if show_log else 16777215)
        self._main_layout.setStretch(1, 0 if show_log else 1)
        self._main_layout.setStretch(2, 1 if show_log else 0)

    def _update_community_options_state(self):
        enabled = any(
            self.source_checkboxes[source_id].isChecked()
            for source_id in ("study", "square", "life")
        )
        self.community_options_group.setEnabled(enabled)

    # ── Tab 构建 ───────────────────────────

    def _build_basic_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 16, 20, 16)

        # 网站配置组
        grp = QGroupBox("网站配置")
        f = QFormLayout(grp)
        f.setSpacing(12)
        f.setContentsMargins(16, 20, 16, 12)

        self.base_url_edit = QLineEdit("https://www.jiuyangongshe.com")
        f.addRow("网站地址:", self.base_url_edit)

        dir_row = QHBoxLayout()
        self.output_dir_edit = QLineEdit("./shuchu")
        btn_browse = QPushButton("浏览")
        btn_browse.setObjectName("secondaryBtn")
        btn_browse.setFixedWidth(80)
        btn_browse.clicked.connect(lambda: self._browse_dir(self.output_dir_edit))
        dir_row.addWidget(self.output_dir_edit)
        dir_row.addWidget(btn_browse)
        f.addRow("输出目录:", dir_row)

        self.log_level_combo = QComboBox()
        self.log_level_combo.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        self.log_level_combo.setCurrentText("INFO")
        f.addRow("日志级别:", self.log_level_combo)

        layout.addWidget(grp)
        layout.addStretch()
        return w

    def _build_request_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 16, 20, 16)

        # 请求频率
        grp1 = QGroupBox("频率控制")
        g1 = QGridLayout(grp1)
        g1.setSpacing(10)
        g1.setContentsMargins(14, 20, 14, 12)

        g1.addWidget(QLabel("最小延迟(秒):"), 0, 0)
        self.min_delay_spin = QDoubleSpinBox()
        self.min_delay_spin.setRange(0.5, 300)
        self.min_delay_spin.setValue(3.0)
        self.min_delay_spin.setSingleStep(0.5)
        g1.addWidget(self.min_delay_spin, 0, 1)

        g1.addWidget(QLabel("最大延迟(秒):"), 0, 2)
        self.max_delay_spin = QDoubleSpinBox()
        self.max_delay_spin.setRange(1.0, 600)
        self.max_delay_spin.setValue(8.0)
        self.max_delay_spin.setSingleStep(1.0)
        g1.addWidget(self.max_delay_spin, 0, 3)

        g1.addWidget(QLabel("单域名 QPS:"), 1, 0)
        self.domain_qps_spin = QDoubleSpinBox()
        self.domain_qps_spin.setRange(0.1, 10.0)
        self.domain_qps_spin.setValue(0.5)
        self.domain_qps_spin.setSingleStep(0.1)
        self.domain_qps_spin.setToolTip("令牌桶速率：每秒允许的最大请求数。0.5=每2秒1次")
        g1.addWidget(self.domain_qps_spin, 1, 1)

        g1.addWidget(QLabel("指纹模式:"), 1, 2)
        self.fingerprint_mode_combo = QComboBox()
        self.fingerprint_mode_combo.addItems(["会话固定", "请求随机"])
        self.fingerprint_mode_combo.setToolTip("会话固定: 同一会话使用同一套浏览器指纹，避免指纹漂移")
        g1.addWidget(self.fingerprint_mode_combo, 1, 3)

        g1.addWidget(QLabel("并发线程数:"), 2, 0)
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 10)
        self.concurrency_spin.setValue(2)
        g1.addWidget(self.concurrency_spin, 2, 1)

        layout.addWidget(grp1)

        # 超时 & 重试
        grp2 = QGroupBox("超时与重试")
        g2 = QGridLayout(grp2)
        g2.setSpacing(10)
        g2.setContentsMargins(14, 20, 14, 12)

        g2.addWidget(QLabel("连接超时(秒):"), 0, 0)
        self.connect_timeout_spin = QSpinBox()
        self.connect_timeout_spin.setRange(5, 120)
        self.connect_timeout_spin.setValue(15)
        g2.addWidget(self.connect_timeout_spin, 0, 1)

        g2.addWidget(QLabel("读取超时(秒):"), 0, 2)
        self.read_timeout_spin = QSpinBox()
        self.read_timeout_spin.setRange(10, 300)
        self.read_timeout_spin.setValue(30)
        g2.addWidget(self.read_timeout_spin, 0, 3)

        g2.addWidget(QLabel("最大重试:"), 1, 0)
        self.max_retries_spin = QSpinBox()
        self.max_retries_spin.setRange(0, 10)
        self.max_retries_spin.setValue(3)
        g2.addWidget(self.max_retries_spin, 1, 1)

        g2.addWidget(QLabel("重试策略:"), 1, 2)
        self.retry_backoff_combo = QComboBox()
        self.retry_backoff_combo.addItems(["指数退避", "线性", "固定"])
        g2.addWidget(self.retry_backoff_combo, 1, 3)

        g2.addWidget(QLabel("重试基础延迟(秒):"), 2, 0)
        self.retry_base_delay_spin = QDoubleSpinBox()
        self.retry_base_delay_spin.setRange(1.0, 60)
        self.retry_base_delay_spin.setValue(5.0)
        g2.addWidget(self.retry_base_delay_spin, 2, 1)

        layout.addWidget(grp2)

        # 代理
        grp3 = QGroupBox("代理设置")
        g3 = QGridLayout(grp3)
        g3.setSpacing(10)
        g3.setContentsMargins(14, 20, 14, 12)

        self.proxy_enabled_cb = QCheckBox("启用代理")
        g3.addWidget(self.proxy_enabled_cb, 0, 0)

        g3.addWidget(QLabel("代理策略:"), 0, 1)
        self.proxy_strategy_combo = QComboBox()
        self.proxy_strategy_combo.addItems(["轮询", "随机"])
        g3.addWidget(self.proxy_strategy_combo, 0, 2)

        g3.addWidget(QLabel("代理池:"), 1, 0)
        self.proxy_pool_edit = QTextEdit()
        self.proxy_pool_edit.setMaximumHeight(80)
        self.proxy_pool_edit.setPlaceholderText("http://ip1:port\nhttp://ip2:port")
        g3.addWidget(self.proxy_pool_edit, 1, 1, 1, 2)

        layout.addWidget(grp3)
        layout.addStretch()
        return w

    def _build_anti_block_tab(self) -> QWidget:
        w = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        scroll._inner = w  # 防止 PyQt GC 过早回收内部 widget
        layout = QVBoxLayout(w)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 16, 20, 16)

        # 请求身份伪装
        grp1 = QGroupBox("请求身份伪装")
        g1 = QVBoxLayout(grp1)
        g1.setSpacing(8)
        g1.setContentsMargins(14, 20, 14, 12)

        self.referer_path_aware_cb = QCheckBox("路径感知 Referer — 与当前访问路径保持一致，杜绝随机伪造痕迹")
        self.referer_path_aware_cb.setChecked(True)
        g1.addWidget(self.referer_path_aware_cb)

        fp_info = QLabel("浏览器指纹由【请求控制→指纹模式】控制，会话固定模式下一套指纹贯穿全程。")
        fp_info.setStyleSheet("color: #8C9AAA; font-size: 12px; padding-left: 22px;")
        fp_info.setWordWrap(True)
        g1.addWidget(fp_info)

        layout.addWidget(grp1)

        # 按失败类型分类冷却
        grp2 = QGroupBox("按失败类型分类冷却")
        g2 = QGridLayout(grp2)
        g2.setSpacing(10)
        g2.setContentsMargins(14, 20, 14, 12)

        self.smart_cooldown_cb = QCheckBox("启用智能冷却（不同类型不同冷却策略）")
        self.smart_cooldown_cb.setChecked(True)
        g2.addWidget(self.smart_cooldown_cb, 0, 0, 1, 4)

        g2.addWidget(QLabel("429 限流冷却(秒):"), 1, 0)
        self.cooldown_429_spin = QSpinBox()
        self.cooldown_429_spin.setRange(30, 3600)
        self.cooldown_429_spin.setValue(120)
        self.cooldown_429_spin.setToolTip("触发 1 次 429 立即冷却")
        g2.addWidget(self.cooldown_429_spin, 1, 1)

        g2.addWidget(QLabel("403 拒绝冷却(秒):"), 1, 2)
        self.cooldown_403_spin = QSpinBox()
        self.cooldown_403_spin.setRange(60, 7200)
        self.cooldown_403_spin.setValue(600)
        self.cooldown_403_spin.setToolTip("触发 1 次 403 立即冷却 10 分钟")
        g2.addWidget(self.cooldown_403_spin, 1, 3)

        g2.addWidget(QLabel("验证码/风控冷却(秒):"), 2, 0)
        self.cooldown_block_spin = QSpinBox()
        self.cooldown_block_spin.setRange(60, 7200)
        self.cooldown_block_spin.setValue(300)
        self.cooldown_block_spin.setToolTip("连续 2 次检测到验证码/风控页面后冷却 5 分钟")
        g2.addWidget(self.cooldown_block_spin, 2, 1)

        g2.addWidget(QLabel("5xx 错误冷却(秒):"), 2, 2)
        self.cooldown_5xx_spin = QSpinBox()
        self.cooldown_5xx_spin.setRange(10, 600)
        self.cooldown_5xx_spin.setValue(30)
        self.cooldown_5xx_spin.setToolTip("连续 5 次 5xx 错误后冷却 30 秒")
        g2.addWidget(self.cooldown_5xx_spin, 2, 3)

        layout.addWidget(grp2)

        # 自适应延迟
        grp3 = QGroupBox("自适应延迟")
        g3 = QGridLayout(grp3)
        g3.setSpacing(10)
        g3.setContentsMargins(14, 20, 14, 12)

        self.adaptive_delay_cb = QCheckBox("启用自适应延迟 — 根据请求成功/失败动态调整等待时间")
        self.adaptive_delay_cb.setChecked(True)
        g3.addWidget(self.adaptive_delay_cb, 0, 0, 1, 4)

        g3.addWidget(QLabel("失败增幅(秒):"), 1, 0)
        self.delay_step_up_spin = QDoubleSpinBox()
        self.delay_step_up_spin.setRange(0.5, 30.0)
        self.delay_step_up_spin.setValue(3.0)
        self.delay_step_up_spin.setToolTip("每次请求失败时，延迟增加此值")
        g3.addWidget(self.delay_step_up_spin, 1, 1)

        g3.addWidget(QLabel("成功降幅(秒):"), 1, 2)
        self.delay_step_down_spin = QDoubleSpinBox()
        self.delay_step_down_spin.setRange(0.1, 10.0)
        self.delay_step_down_spin.setValue(0.5)
        self.delay_step_down_spin.setToolTip("每次请求成功时，延迟减少此值")
        g3.addWidget(self.delay_step_down_spin, 1, 3)

        g3.addWidget(QLabel("延迟上限(秒):"), 2, 0)
        self.max_delay_cap_spin = QDoubleSpinBox()
        self.max_delay_cap_spin.setRange(10.0, 600.0)
        self.max_delay_cap_spin.setValue(120.0)
        self.max_delay_cap_spin.setToolTip("自适应延迟的最大值，防止延迟无限增长")
        g3.addWidget(self.max_delay_cap_spin, 2, 1)

        layout.addWidget(grp3)
        layout.addStretch()
        return scroll

    def _build_content_tab(self) -> QWidget:
        w = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(w)
        scroll._inner = w  # 防止 PyQt GC 过早回收内部 widget
        w.setMinimumHeight(500)
        layout = QVBoxLayout(w)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 16, 20, 16)

        # 网站栏目
        grp1 = QGroupBox("采集栏目")
        g1 = QGridLayout(grp1)
        g1.setHorizontalSpacing(24)
        g1.setVerticalSpacing(10)
        g1.setContentsMargins(14, 20, 14, 12)
        source_configs = [
            ("study", "研选"), ("square", "广场"), ("life", "生活区"),
            ("action", "异动"), ("follow", "关注"), ("plan", "交易计划"),
            ("announcement", "搜公告"), ("interaction", "搜互动"),
            ("industry", "产业库"), ("timeline", "时间轴"),
        ]
        self.source_checkboxes = {}
        for index, (source_id, label) in enumerate(source_configs):
            checkbox = QCheckBox(label)
            checkbox.setChecked(True)
            self.source_checkboxes[source_id] = checkbox
            g1.addWidget(checkbox, index // 5, index % 5)
        g1.setColumnStretch(5, 1)
        layout.addWidget(grp1)

        # 仅社群栏目使用的筛选条件
        grp2 = QGroupBox("社群选项（仅研选 / 广场 / 生活区）")
        self.community_options_group = grp2
        g2 = QGridLayout(grp2)
        g2.setSpacing(10)
        g2.setContentsMargins(14, 20, 14, 12)

        g2.addWidget(QLabel("社群排序:"), 0, 0)
        order_row = QHBoxLayout()
        order_row.setSpacing(16)
        order_configs = [
            ("publish", "最新发布"), ("hot", "最新热度"),
            ("action", "最新互动"), ("hot30", "30天热度"),
        ]
        self.community_order_checkboxes = {}
        for order_id, label in order_configs:
            checkbox = QCheckBox(label)
            checkbox.setChecked(order_id == "publish")
            self.community_order_checkboxes[order_id] = checkbox
            order_row.addWidget(checkbox)
        order_row.addStretch()
        g2.addLayout(order_row, 0, 1, 1, 3)

        g2.addWidget(QLabel("社群分类:"), 1, 0)
        category_row = QHBoxLayout()
        category_row.setSpacing(16)
        category_configs = [
            ("102", "个股研究"), ("97", "题材行业"), ("96", "纪要转载"),
            ("101", "资讯荟萃"), ("98", "复盘实盘"), ("99", "短文"),
        ]
        self.community_category_checkboxes = {}
        for category_id, label in category_configs:
            checkbox = QCheckBox(label)
            checkbox.setChecked(True)
            self.community_category_checkboxes[category_id] = checkbox
            category_row.addWidget(checkbox)
        category_row.addStretch()
        g2.addLayout(category_row, 1, 1, 1, 3)

        layout.addWidget(grp2)

        depth_group = QGroupBox("采集深度")
        depth_layout = QGridLayout(depth_group)
        depth_layout.setSpacing(10)
        depth_layout.setContentsMargins(14, 20, 14, 12)
        depth_layout.addWidget(QLabel("最大页数:"), 0, 0)
        self.max_pages_spin = QSpinBox()
        self.max_pages_spin.setRange(0, 10000)
        self.max_pages_spin.setValue(0)
        self.max_pages_spin.setSpecialValueText("全量")
        depth_layout.addWidget(self.max_pages_spin, 0, 1)

        depth_layout.addWidget(QLabel("每页条数:"), 0, 2)
        self.page_size_spin = QSpinBox()
        self.page_size_spin.setRange(5, 100)
        self.page_size_spin.setValue(20)
        depth_layout.addWidget(self.page_size_spin, 0, 3)

        layout.addWidget(depth_group)
        for source_id in ("study", "square", "life"):
            self.source_checkboxes[source_id].toggled.connect(self._update_community_options_state)
        self._update_community_options_state()

        # 时间过滤
        grp3 = QGroupBox("时间过滤")
        g3 = QGridLayout(grp3)
        g3.setSpacing(10)
        g3.setContentsMargins(14, 20, 14, 12)

        self.time_filter_enabled_cb = QCheckBox("启用时间过滤")
        g3.addWidget(self.time_filter_enabled_cb, 0, 0, 1, 2)

        # 快捷预设按钮
        presets_layout = QHBoxLayout()
        presets_layout.setSpacing(6)
        preset_configs = [
            ("今天", 0), ("近3天", 3), ("近7天", 7),
            ("近30天", 30), ("近90天", 90), ("自定义", -1),
        ]
        self.time_preset_btns = {}
        for label, days in preset_configs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setStyleSheet("""
                QPushButton { background: #F0F2F5; border: 1px solid #D9DDE3; border-radius: 4px;
                              padding: 4px 12px; font-size: 12px; color: #5A6C7D; }
                QPushButton:checked { background: #E6F4FF; border-color: #1677FF; color: #1677FF; font-weight: 600; }
                QPushButton:hover:!checked { background: #E8EBF0; }
            """)
            btn.clicked.connect(lambda checked, d=days, l=label: self._on_time_preset(d, l))
            self.time_preset_btns[label] = btn
            presets_layout.addWidget(btn)
        presets_layout.addStretch()
        g3.addLayout(presets_layout, 1, 0, 1, 4)

        g3.addWidget(QLabel("开始:"), 2, 0)
        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDate(QDate.currentDate().addYears(-1))
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_date_edit.setEnabled(False)
        g3.addWidget(self.start_date_edit, 2, 1)

        g3.addWidget(QLabel("结束:"), 2, 2)
        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDate(QDate.currentDate())
        self.end_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_date_edit.setEnabled(False)
        g3.addWidget(self.end_date_edit, 2, 3)

        layout.addWidget(grp3)
        layout.addStretch()
        return scroll

    def _build_export_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 16, 20, 16)

        grp = QGroupBox("导出设置")
        g = QFormLayout(grp)
        g.setSpacing(12)
        g.setContentsMargins(14, 20, 14, 12)

        self.export_format_combo = QComboBox()
        for val, label in self.EXPORT_FORMATS:
            self.export_format_combo.addItem(label, val)
        self.export_format_combo.setCurrentText("JSON")
        g.addRow("导出格式:", self.export_format_combo)

        self.encoding_combo = QComboBox()
        self.encoding_combo.addItems(["utf-8-sig", "utf-8", "gbk", "gb2312"])
        self.encoding_combo.setCurrentText("utf-8-sig")
        g.addRow("编码:", self.encoding_combo)

        self.fields_edit = QLineEdit()
        self.fields_edit.setPlaceholderText("如: title,author,publish_time,view_count（留空=全部）")
        g.addRow("自定义字段:", self.fields_edit)

        self.sqlite_db_edit = QLineEdit("jiuyangongshe.db")
        g.addRow("SQLite 库名:", self.sqlite_db_edit)

        layout.addWidget(grp)
        layout.addStretch()
        return w

    # ── 配置加载/保存 ─────────────────────

    def _load_default_config(self):
        # 优先加载上次关闭时自动保存的配置
        if self._config_file.exists():
            try:
                with open(self._config_file, "r", encoding="utf-8") as f:
                    self.config = json.load(f)
                self._migrate_output_config()
                self._log(f"已加载上次配置: {self._config_file}")
                self._verify_cookie_later()
                return
            except Exception:
                pass
        # 回退到 config.yaml
        config_path = PROJECT_ROOT / "config.yaml"
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as f:
                self.config = yaml.safe_load(f)
            self._migrate_output_config()
            self._log(f"已加载默认配置: {config_path}")

    def _migrate_output_config(self):
        """把旧英文输出目录迁移为拼音目录，避免新旧目录混在一起。"""
        base = self.config.setdefault("base", {})
        export = self.config.setdefault("export", {})
        output_dir = str(base.get("output_dir", "./shuchu")).replace("\\", "/").rstrip("/")
        media_dir = str(export.get("media_dir", "")).replace("\\", "/").rstrip("/")
        if output_dir in ("./outputs", "outputs"):
            base["output_dir"] = "./shuchu"
        if media_dir in ("./outputs/media", "outputs/media", "./outputs/tupian", "outputs/tupian", ""):
            export["media_dir"] = "./shuchu/tupian"

    def _on_load_config(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "加载配置文件", str(PROJECT_ROOT),
            "YAML/JSON (*.yaml *.yml *.json);;所有文件 (*.*)"
        )
        if path:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    self.config = yaml.safe_load(f) if not path.endswith(".json") else json.load(f)
                self._migrate_output_config()
                self._apply_config_to_ui()
                self._log(f"已加载配置: {path}")
            except Exception as e:
                QMessageBox.critical(self, "错误", f"加载失败:\n{e}")

    def _verify_cookie_later(self):
        """延迟 500ms 后异步验证 Cookie 有效性"""
        if self._is_playwright_auth():
            cookie_file = self._playwright_cookie_file()
            if Path(cookie_file).exists():
                QTimer.singleShot(500, lambda: self._start_cookie_verify(cookie_file))
            else:
                self._set_playwright_label("Playwright: 未登录", False)
            return
        cookie_file = self.config.get("base", {}).get("cookie_file", "")
        if not cookie_file:
            return
        QTimer.singleShot(500, lambda: self._start_cookie_verify(cookie_file))

    def _start_cookie_verify(self, cookie_file: str):
        self._log("正在检测 Cookie 有效性...")
        self.verify_worker = CookieVerifyWorker(cookie_file)
        self.verify_worker.result_signal.connect(self._on_cookie_verified)
        self.verify_worker.start()

    def _on_cookie_verified(self, valid: bool, message: str):
        self._log(f"Cookie 检测: {message}")
        if self._is_playwright_auth():
            if valid:
                self.config.setdefault("base", {})["cookie_file"] = self._playwright_cookie_file()
                self._set_playwright_label("Playwright: 已登录", True)
                self._auto_save_config()
            else:
                self._set_playwright_label("Playwright: 已失效", False)
            return
        if valid:
            self.cookie_label.setText("Cookie: 已就绪")
            self.cookie_label.setObjectName("cookieLabelActive")
            self.cookie_label.style().unpolish(self.cookie_label)
            self.cookie_label.style().polish(self.cookie_label)
        else:
            self.cookie_label.setText("Cookie: 已过期")
            self.cookie_label.setObjectName("cookieLabelExpired")
            self.cookie_label.style().unpolish(self.cookie_label)
            self.cookie_label.style().polish(self.cookie_label)

    def _auto_save_config(self):
        try:
            with open(self._config_file, "w", encoding="utf-8") as f:
                json.dump(self.config, f, ensure_ascii=False, indent=2)
            self._log(f"配置已自动保存: {self._config_file}")
        except Exception as e:
            self._log(f"配置自动保存失败: {e}")

    def _on_time_preset(self, days: int, label: str):
        """时间快捷预设按钮"""
        today = QDate.currentDate()
        # 更新按钮选中状态
        for lbl, btn in self.time_preset_btns.items():
            btn.setChecked(lbl == label)
        if days == -1:  # 自定义
            self.start_date_edit.setEnabled(True)
            self.end_date_edit.setEnabled(True)
        else:
            self.start_date_edit.setEnabled(False)
            self.end_date_edit.setEnabled(False)
            if days == 0:  # 今天
                self.start_date_edit.setDate(today)
            else:
                self.start_date_edit.setDate(today.addDays(-(days - 1)))
            self.end_date_edit.setDate(today)

    def _on_save_config(self):
        self._collect_config_from_ui()
        path, _ = QFileDialog.getSaveFileName(
            self, "保存配置", str(PROJECT_ROOT / "config_export.yaml"),
            "YAML (*.yaml);;JSON (*.json)"
        )
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    if path.endswith(".json"):
                        json.dump(self.config, f, ensure_ascii=False, indent=2)
                    else:
                        yaml.dump(self.config, f, allow_unicode=True, default_flow_style=False)
                self._log(f"配置已保存: {path}")
                QMessageBox.information(self, "成功", f"已保存到:\n{path}")
            except Exception as e:
                QMessageBox.critical(self, "错误", f"保存失败:\n{e}")

    def _on_chrome_cookie(self):
        """登录或刷新 Playwright 独立登录态；遗留模式下才读取 Cookie 文件。"""
        if self._is_playwright_auth():
            self._on_playwright_login()
            return

        self._log("正在从 Chrome 提取 Cookie（遗留模式）...")
        self.btn_chrome_cookie.setEnabled(False)
        self.btn_chrome_cookie.setText("提取中...")
        QApplication.processEvents()
        try:
            save_to = str(Path.home() / "Desktop" / "jiuyangongshe_cookie.txt")
            path = extract_chrome_cookie(save_to=save_to)
            if path:
                self.config.setdefault("base", {})["cookie_file"] = path
                self.cookie_label.setText(f"Chrome: {Path(path).name}")
                self.cookie_label.setObjectName("cookieLabelActive")
                self.cookie_label.style().unpolish(self.cookie_label)
                self.cookie_label.style().polish(self.cookie_label)
                self._log(f"Cookie 提取成功: {path}")
                self._auto_save_config()
                valid, message = verify_cookie_file(path)
                self._log(f"Cookie 检测: {message}")
                if not valid:
                    QMessageBox.warning(
                        self,
                        "Cookie 需要确认",
                        f"已提取 Cookie，但验证未通过：\n{message}\n\n请确认 Chrome 已登录韭研公社后再试。",
                    )
                    return
                QMessageBox.information(self, "提取成功", f"已从 Chrome 提取 Cookie\n保存至: {path}")
            else:
                reason = get_cookie_extract_error() or "未找到韭研公社的登录 Cookie"
                self._log(f"Cookie 本地提取失败：{reason}")
                reply = QMessageBox.question(
                    self,
                    "需要通过浏览器提取",
                    f"{reason}\n\n是否临时关闭并重新拉起 Chrome，通过浏览器读取当前登录 Cookie？\n"
                    "完成后会自动恢复 Chrome。",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._log("正在通过浏览器提取 Cookie...")
                    QApplication.processEvents()
                    path = extract_chrome_cookie(save_to=save_to, allow_browser=True)
                    if path:
                        self.config.setdefault("base", {})["cookie_file"] = path
                        self.cookie_label.setText(f"Chrome: {Path(path).name}")
                        self.cookie_label.setObjectName("cookieLabelActive")
                        self.cookie_label.style().unpolish(self.cookie_label)
                        self.cookie_label.style().polish(self.cookie_label)
                        self._log(f"Cookie 提取成功: {path}")
                        self._auto_save_config()
                        valid, message = verify_cookie_file(path)
                        self._log(f"Cookie 检测: {message}")
                        if not valid:
                            QMessageBox.warning(
                                self,
                                "Cookie 需要确认",
                                f"已提取 Cookie，但验证未通过：\n{message}\n\n请确认 Chrome 已登录韭研公社后再试。",
                            )
                            return
                        QMessageBox.information(self, "提取成功", f"已从 Chrome 提取 Cookie\n保存至: {path}")
                    else:
                        QMessageBox.warning(self, "提取失败", get_cookie_extract_error() or "浏览器提取失败")
                else:
                    QMessageBox.warning(self, "提取失败", reason)
        except Exception as e:
            tb = traceback.format_exc()
            self._log(f"Cookie 提取异常:\n{tb}")
            QMessageBox.critical(self, "错误", f"提取失败:\n{e}")
        finally:
            self.btn_chrome_cookie.setEnabled(True)
            self.btn_chrome_cookie.setText("登录/刷新登录态")

    def _is_playwright_auth(self) -> bool:
        auth = self.config.get("auth", {})
        return auth.get("mode", "playwright_profile") == "playwright_profile"

    def _playwright_profile_dir(self) -> str:
        auth = self.config.setdefault("auth", {})
        return auth.get("profile_dir") or "./browser_profile"

    def _playwright_cookie_file(self) -> str:
        profile_dir = Path(self._playwright_profile_dir())
        if not profile_dir.is_absolute():
            profile_dir = PROJECT_ROOT / profile_dir
        return str(profile_dir / "playwright_cookie.txt")

    def _playwright_proxy_url(self) -> Optional[str]:
        proxy = self.config.get("request", {}).get("proxy", {})
        pool = proxy.get("pool") or []
        if proxy.get("enabled") and pool:
            return pool[0]
        return None

    def _set_playwright_label(self, text: str, active: bool):
        self.cookie_label.setText(text)
        self.cookie_label.setObjectName("cookieLabelActive" if active else "cookieLabelExpired")
        self.cookie_label.style().unpolish(self.cookie_label)
        self.cookie_label.style().polish(self.cookie_label)

    def _on_playwright_login(self):
        self._collect_config_from_ui()
        self.btn_chrome_cookie.setEnabled(False)
        self.btn_chrome_cookie.setText("检测中...")
        QApplication.processEvents()

        base_url = self.config.get("base", {}).get("base_url", "https://www.jiuyangongshe.com")
        profile_dir = self._playwright_profile_dir()
        proxy_url = self._playwright_proxy_url()
        self._log(f"正在检测 Playwright 登录态: profile={profile_dir}")

        self.playwright_login_worker = PlaywrightLoginWorker(
            profile_dir=profile_dir,
            base_url=base_url,
            proxy=proxy_url,
        )
        self.playwright_login_worker.result_signal.connect(self._on_playwright_login_result)
        self.playwright_login_worker.error_signal.connect(self._on_playwright_login_error)
        self.playwright_login_worker.log_signal.connect(self._log)
        self.playwright_login_worker.start()

    def _on_playwright_login_result(self, valid: bool, message: str, cookie_count: int, current_url: str):
        self._log(
            f"Playwright 登录状态: valid={valid}, cookies={cookie_count}, "
            f"url={current_url}, reason={message}"
        )
        if valid:
            self.config.setdefault("auth", {})["mode"] = "playwright_profile"
            self.config.setdefault("auth", {})["profile_dir"] = self._playwright_profile_dir()
            cookie_file = self._playwright_cookie_file()
            if Path(cookie_file).exists():
                self.config.setdefault("base", {})["cookie_file"] = cookie_file
                cookie_count = cookie_count or len(load_cookie_file(cookie_file))
            self._set_playwright_label("Playwright: 已登录", True)
            self._auto_save_config()
            QMessageBox.information(
                self,
                "登录态可用",
                f"Playwright 登录态已可用。\nCookie 数量: {cookie_count}\n当前 URL: {current_url}",
            )
        else:
            self._set_playwright_label("Playwright: 已失效", False)
            QMessageBox.warning(self, "登录态不可用", message)
        self.btn_chrome_cookie.setEnabled(True)
        self.btn_chrome_cookie.setText("登录/刷新登录态")

    def _on_playwright_login_error(self, traceback_text: str):
        self._log(f"Playwright 登录态检测异常:\n{traceback_text}")
        self._set_playwright_label("Playwright: 异常", False)
        self.btn_chrome_cookie.setEnabled(True)
        self.btn_chrome_cookie.setText("登录/刷新登录态")
        QMessageBox.critical(self, "错误", f"登录态检测失败:\n{traceback_text}")

    def _on_load_cookie(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Cookie 文件", "",
            "文本文件 (*.txt);;所有文件 (*.*)"
        )
        if path:
            self.config.setdefault("base", {})["cookie_file"] = path
            self.cookie_label.setText(f"手动: {Path(path).name}")
            self.cookie_label.setObjectName("cookieLabelActive")
            self.cookie_label.style().unpolish(self.cookie_label)
            self.cookie_label.style().polish(self.cookie_label)
            self._log(f"已加载 Cookie: {path}")
            self._auto_save_config()
            self._verify_cookie_later()

    def _ensure_cookie_ready(self) -> bool:
        if self._is_playwright_auth():
            cookie_file = self._playwright_cookie_file()
            if Path(cookie_file).exists():
                valid, message = verify_cookie_file(cookie_file)
                self._log(f"Playwright 启动前 Cookie 检测: {message}")
                if valid:
                    self.config.setdefault("base", {})["cookie_file"] = cookie_file
                    self._set_playwright_label("Playwright: 已登录", True)
                    self._auto_save_config()
                    return True
            self._set_playwright_label("Playwright: 未登录", False)
            QMessageBox.warning(
                self,
                "登录态不可用",
                "Playwright 登录态不可用。请先点击“登录/刷新登录态”，完成登录后再开始采集。",
            )
            return False

        cookie = self.config.get("base", {}).get("cookie_file", "")
        if cookie and Path(cookie).exists():
            valid, message = verify_cookie_file(cookie)
            self._log(f"Cookie 启动前检测: {message}")
            if valid:
                return True

        self._log("Cookie 不可用，正在自动重新提取...")
        save_to = str(Path.home() / "Desktop" / "jiuyangongshe_cookie.txt")
        path = extract_chrome_cookie(save_to=save_to)
        if not path:
            QMessageBox.warning(
                self,
                "Cookie 不可用",
                "未能自动提取 Cookie。请先在 Chrome 登录韭研公社，再点击“Chrome 提取 Cookie”。",
            )
            return False

        self.config.setdefault("base", {})["cookie_file"] = path
        self.cookie_label.setText(f"Chrome: {Path(path).name}")
        self.cookie_label.setObjectName("cookieLabelActive")
        self.cookie_label.style().unpolish(self.cookie_label)
        self.cookie_label.style().polish(self.cookie_label)
        self._auto_save_config()

        valid, message = verify_cookie_file(path)
        self._log(f"Cookie 自动提取后检测: {message}")
        if valid:
            return True

        QMessageBox.warning(self, "Cookie 验证失败", f"已重新提取 Cookie，但仍不可用：\n{message}")
        return False

    def _apply_config_to_ui(self):
        if not self.config:
            return

        base = self.config.get("base", {})
        self.base_url_edit.setText(base.get("base_url", ""))
        self.output_dir_edit.setText(base.get("output_dir", "./shuchu"))
        self.log_level_combo.setCurrentText(base.get("log_level", "INFO"))
        auth = self.config.setdefault("auth", {})
        auth.setdefault("mode", "playwright_profile")
        auth.setdefault("profile_dir", "./browser_profile")
        if self._is_playwright_auth():
            cookie_file = self._playwright_cookie_file()
            if Path(cookie_file).exists():
                self.config.setdefault("base", {})["cookie_file"] = cookie_file
                self._set_playwright_label("Playwright: 检测中", False)
            else:
                self._set_playwright_label("Playwright: 未登录", False)
        elif (cookie := base.get("cookie_file", "")):
            self.cookie_label.setText(f"手动: {Path(cookie).name}")
            self.cookie_label.setObjectName("cookieLabelActive")
            self.cookie_label.style().unpolish(self.cookie_label)
            self.cookie_label.style().polish(self.cookie_label)

        req = self.config.get("request", {})
        self.min_delay_spin.setValue(req.get("min_delay", 3.0))
        self.max_delay_spin.setValue(req.get("max_delay", 8.0))
        self.domain_qps_spin.setValue(req.get("domain_qps_limit", 0.5))
        fp = req.get("fingerprint_mode", "session_fixed")
        if self._is_playwright_auth() and fp == "request_random":
            fp = "session_fixed"
            self._log("Playwright 模式下已禁用“请求随机指纹”，改用会话固定。")
        self.fingerprint_mode_combo.setCurrentIndex(0 if fp == "session_fixed" else 1)
        self.fingerprint_mode_combo.setEnabled(not self._is_playwright_auth())
        self.connect_timeout_spin.setValue(req.get("connect_timeout", 15))
        self.read_timeout_spin.setValue(req.get("read_timeout", 30))
        self.concurrency_spin.setValue(req.get("max_concurrency", 2))
        self.max_retries_spin.setValue(req.get("max_retries", 3))
        bo = {"exponential": 0, "linear": 1, "fixed": 2}
        self.retry_backoff_combo.setCurrentIndex(bo.get(req.get("retry_backoff", "exponential"), 0))
        self.retry_base_delay_spin.setValue(req.get("retry_base_delay", 5.0))
        proxy = req.get("proxy", {})
        self.proxy_enabled_cb.setChecked(proxy.get("enabled", False))
        self.proxy_strategy_combo.setCurrentIndex(0 if proxy.get("rotate_strategy") == "round_robin" else 1)
        self.proxy_pool_edit.setText("\n".join(proxy.get("pool", [])))

        anti = self.config.get("anti_block", {})
        self.referer_path_aware_cb.setChecked(anti.get("referer_mode", "path_aware") == "path_aware")
        self.smart_cooldown_cb.setChecked(anti.get("smart_cooldown", True))
        self.cooldown_429_spin.setValue(anti.get("rate_limit_cooldown", 120))
        self.cooldown_403_spin.setValue(anti.get("forbidden_cooldown", 600))
        self.cooldown_block_spin.setValue(anti.get("block_page_cooldown", 300))
        self.cooldown_5xx_spin.setValue(anti.get("server_error_cooldown", 30))
        self.adaptive_delay_cb.setChecked(anti.get("adaptive_delay", True))
        self.delay_step_up_spin.setValue(anti.get("delay_step_up", 3.0))
        self.delay_step_down_spin.setValue(anti.get("delay_step_down", 0.5))
        self.max_delay_cap_spin.setValue(anti.get("max_delay_cap", 120.0))

        content = self.config.get("content", {})
        sources = content.get("sources")
        if sources is None:
            sources = ["study"]
        sources = ["action" if source == "market_opinion" else source for source in sources]
        for source_id, checkbox in self.source_checkboxes.items():
            checkbox.setChecked(source_id in sources)
        orders = content.get("community_orders")
        if orders is None:
            legacy = content.get("sections", [])
            orders = ["hot" if "hot" in legacy else "publish"]
        for order_id, checkbox in self.community_order_checkboxes.items():
            checkbox.setChecked(order_id in orders)
        categories = content.get("community_categories")
        if categories is None:
            categories = list(self.community_category_checkboxes)
        for category_id, checkbox in self.community_category_checkboxes.items():
            checkbox.setChecked(category_id in categories)
        self._update_community_options_state()
        self.max_pages_spin.setValue(content.get("max_pages_per_section", 0))
        self.page_size_spin.setValue(content.get("page_size", 20))

        tf = self.config.get("time_filter", {})
        self.time_filter_enabled_cb.setChecked(tf.get("enabled", False))
        if tf.get("start_date"):
            self.start_date_edit.setDate(QDate.fromString(tf["start_date"], "yyyy-MM-dd"))
        if tf.get("end_date"):
            self.end_date_edit.setDate(QDate.fromString(tf["end_date"], "yyyy-MM-dd"))
        # 恢复自定义模式下的日期编辑状态
        is_custom = bool(tf.get("start_date") and tf.get("end_date") and tf.get("custom_range", False))
        if is_custom:
            self.start_date_edit.setEnabled(True)
            self.end_date_edit.setEnabled(True)
            self.time_preset_btns["自定义"].setChecked(True)

        exp = self.config.get("export", {})
        idx = self.export_format_combo.findData(exp.get("format", "json"))
        if idx >= 0:
            self.export_format_combo.setCurrentIndex(idx)
        self.encoding_combo.setCurrentText(exp.get("encoding", "utf-8-sig"))
        self.fields_edit.setText(",".join(exp.get("fields", [])))
        self.sqlite_db_edit.setText(exp.get("sqlite_db", "jiuyangongshe.db"))

    def _collect_config_from_ui(self):
        base = self.config.get("base", {})
        base["base_url"] = self.base_url_edit.text().strip()
        base["output_dir"] = self.output_dir_edit.text().strip()
        base["log_level"] = self.log_level_combo.currentText()
        auth = self.config.setdefault("auth", {})
        auth.setdefault("mode", "playwright_profile")
        auth.setdefault("profile_dir", "./browser_profile")

        req = self.config.get("request", {})
        req["min_delay"] = self.min_delay_spin.value()
        req["max_delay"] = self.max_delay_spin.value()
        req["domain_qps_limit"] = self.domain_qps_spin.value()
        if auth.get("mode", "playwright_profile") == "playwright_profile":
            req["fingerprint_mode"] = "session_fixed"
        else:
            req["fingerprint_mode"] = "session_fixed" if self.fingerprint_mode_combo.currentIndex() == 0 else "request_random"
        req["connect_timeout"] = self.connect_timeout_spin.value()
        req["read_timeout"] = self.read_timeout_spin.value()
        req["max_concurrency"] = self.concurrency_spin.value()
        req["max_retries"] = self.max_retries_spin.value()
        bo = {0: "exponential", 1: "linear", 2: "fixed"}
        req["retry_backoff"] = bo.get(self.retry_backoff_combo.currentIndex(), "exponential")
        req["retry_base_delay"] = self.retry_base_delay_spin.value()
        proxy = req.get("proxy", {})
        proxy["enabled"] = self.proxy_enabled_cb.isChecked()
        proxy["rotate_strategy"] = "round_robin" if self.proxy_strategy_combo.currentIndex() == 0 else "random"
        proxy["pool"] = [l.strip() for l in self.proxy_pool_edit.toPlainText().split("\n") if l.strip()]

        anti = self.config.get("anti_block", {})
        anti["referer_mode"] = "path_aware" if self.referer_path_aware_cb.isChecked() else "disabled"
        anti["smart_cooldown"] = self.smart_cooldown_cb.isChecked()
        anti["rate_limit_cooldown"] = self.cooldown_429_spin.value()
        anti["forbidden_cooldown"] = self.cooldown_403_spin.value()
        anti["block_page_cooldown"] = self.cooldown_block_spin.value()
        anti["server_error_cooldown"] = self.cooldown_5xx_spin.value()
        anti["adaptive_delay"] = self.adaptive_delay_cb.isChecked()
        anti["delay_step_up"] = self.delay_step_up_spin.value()
        anti["delay_step_down"] = self.delay_step_down_spin.value()
        anti["max_delay_cap"] = self.max_delay_cap_spin.value()

        content = self.config.get("content", {})
        content["sources"] = [
            source_id for source_id, checkbox in self.source_checkboxes.items()
            if checkbox.isChecked()
        ]
        content["community_orders"] = [
            order_id for order_id, checkbox in self.community_order_checkboxes.items()
            if checkbox.isChecked()
        ]
        content["community_categories"] = [
            category_id for category_id, checkbox in self.community_category_checkboxes.items()
            if checkbox.isChecked()
        ]
        content["fetch_details"] = True
        content["max_pages_per_section"] = self.max_pages_spin.value()
        content["page_size"] = self.page_size_spin.value()

        tf = self.config.get("time_filter", {})
        tf["enabled"] = self.time_filter_enabled_cb.isChecked()
        tf["start_date"] = self.start_date_edit.date().toString("yyyy-MM-dd")
        tf["end_date"] = self.end_date_edit.date().toString("yyyy-MM-dd")
        tf["custom_range"] = self.time_preset_btns["自定义"].isChecked()

        exp = self.config.get("export", {})
        exp["format"] = self.export_format_combo.currentData()
        exp["encoding"] = self.encoding_combo.currentText()
        exp["fields"] = [f.strip() for f in self.fields_edit.text().split(",") if f.strip()]
        exp["sqlite_db"] = self.sqlite_db_edit.text().strip()
        output_dir_norm = base["output_dir"].replace("\\", "/").rstrip("/") or "./shuchu"
        exp["media_dir"] = f"{output_dir_norm}/tupian"

        self.config["base"] = base
        self.config["auth"] = auth
        self.config["request"] = req
        self.config["anti_block"] = anti
        self.config["content"] = content
        self.config["time_filter"] = tf
        self.config["export"] = exp

    # ── 控制操作 ───────────────────────────

    def _on_start(self):
        self._collect_config_from_ui()
        if not self._ensure_cookie_ready():
            return
        sources = self.config.get("content", {}).get("sources", [])
        if not sources:
            QMessageBox.warning(self, "提示", "请至少选择一个采集栏目")
            return
        content_cfg = self.config.get("content", {})
        self._log(
            "当前采集配置: "
            f"栏目={sources}, "
            f"社区排序={content_cfg.get('community_orders', [])}, "
            f"社区分类={content_cfg.get('community_categories', [])}, "
            f"页数={content_cfg.get('max_pages_per_section', 0)}, "
            f"每页={content_cfg.get('page_size', 20)}"
        )
        self.collector_thread = CollectorThread(self.config)
        self.collector_thread.progress_signal.connect(self._on_progress)
        self.collector_thread.item_signal.connect(self._on_item)
        self.collector_thread.error_signal.connect(self._on_error)
        self.collector_thread.complete_signal.connect(self._on_complete)
        self.collector_thread.start()
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_stop.setEnabled(True)
        self.progress_bar.setValue(0)
        self._log("========== 开始采集 ==========")

    def _on_pause(self):
        if self.collector_thread:
            if self.btn_pause.text() == "暂停":
                self.collector_thread.pause()
                self.btn_pause.setText("继续")
                self._log("已暂停")
            else:
                self.collector_thread.resume()
                self.btn_pause.setText("暂停")
                self._log("已恢复")

    def _on_stop(self):
        if self.collector_thread:
            self.collector_thread.stop()
            self._log("正在停止...")
        self._reset_buttons()

    def _on_export(self):
        try:
            data = self._collected_data
            if not data:
                QMessageBox.information(self, "提示", "请先完成采集再导出数据")
                return

            self._collect_config_from_ui()
            exp_cfg = self.config.get("export", {})
            fmt = exp_cfg.get("format", "json")
            encoding = exp_cfg.get("encoding", "utf-8-sig")
            fields = exp_cfg.get("fields", [])
            raw_dir = self.config.get("base", {}).get("output_dir", "./shuchu")
            output_dir = str(PROJECT_ROOT / raw_dir) if not Path(raw_dir).is_absolute() else raw_dir

            exporter = DataExporter(output_dir=output_dir, encoding=encoding)

            all_items = []
            for section_items in data.values():
                all_items.extend(section_items)
            markdown_path = exporter.export_markdown(all_items, name=dir_name("markdown"))
            marvis_path = write_marvis_task_package(all_items, output_dir)
            marvis_inbox = publish_marvis_task_inbox(marvis_path)

            if fmt == "json":
                paths = [exporter.export_json(all_items, name=file_name("jiuyangongshe"))]
            elif fmt == "csv":
                paths = [exporter.export_csv(all_items, name=file_name("jiuyangongshe"), fields=fields if fields else None)]
            elif fmt == "excel":
                paths = [exporter.export_excel(data, filename=file_name("jiuyangongshe"))]
            elif fmt == "sqlite":
                db = exp_cfg.get("sqlite_db", "jiuyangongshe")
                if db.endswith(".db"):
                    db = db[:-3]
                paths = [exporter.export_sqlite(data, db_name=db)]
            elif fmt == "all":
                paths = [
                    exporter.export_json(all_items, name=file_name("jiuyangongshe")),
                    exporter.export_csv(all_items, name=file_name("jiuyangongshe"), fields=fields if fields else None),
                    exporter.export_excel(data, filename=file_name("jiuyangongshe")),
                ]
                db = exp_cfg.get("sqlite_db", "jiuyangongshe")
                if db.endswith(".db"):
                    db = db[:-3]
                paths.append(exporter.export_sqlite(data, db_name=db))
            else:
                paths = [exporter.export_json(all_items, name=file_name("jiuyangongshe"))]

            for p in paths:
                self._log(f"导出: {p}")
            self._log(f"Markdown: {markdown_path}")
            self._log(f"Marvis任务: {marvis_path}")
            self._log(f"Marvis固定目录: {marvis_inbox}")
            path_lines = "\n".join(str(p) for p in paths)
            QMessageBox.information(self, "导出完成", f"已导出 {len(paths)} 个文件，并发布到马维斯固定目录：\n{marvis_inbox}\n\n{path_lines}")
        except Exception as e:
            self._log(f"[导出错误] {e}")
            QMessageBox.critical(self, "导出失败", f"导出过程中发生错误：\n{e}")

    def _latest_marvis_task_dir(self) -> Path:
        latest = DEFAULT_MARVIS_INBOX / "LATEST_TASK.txt"
        if latest.exists():
            candidate = Path(latest.read_text(encoding="utf-8").strip())
            if candidate.exists():
                return candidate
        candidates = sorted(
            [p for p in DEFAULT_MARVIS_INBOX.glob("task_*") if p.is_dir()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
        return DEFAULT_MARVIS_INBOX

    def _on_marvis_merge(self):
        try:
            task_dir = self._latest_marvis_task_dir()
            source_file = task_dir / "SOURCE_OUTPUT_DIR.txt"
            results_file = task_dir / "results.json"
            if not source_file.exists():
                QMessageBox.warning(self, "未找到任务", f"马维斯任务缺少 SOURCE_OUTPUT_DIR.txt:\n{task_dir}")
                return
            if not results_file.exists():
                QMessageBox.warning(self, "马维斯未完成", f"还没有 results.json:\n{results_file}")
                return

            output_dir = Path(source_file.read_text(encoding="utf-8").strip())
            synced = sync_inbox_results(output_dir, task_dir)
            result = merge_marvis_results(output_dir)

            self._log(f"Marvis结果已同步: {synced}")
            self._log(f"Marvis回填完成: {result['merged_count']}/{result['result_count']}")
            self._log(f"最终JSON: {result['merged_json']}")
            self._log(f"最终Markdown: {result['final_markdown']}")
            self._log(f"汇总输入: {result['summary_input']}")
            QMessageBox.information(
                self,
                "回填完成",
                "马维斯结果已回填。\n\n"
                f"匹配图片: {result['merged_count']}/{result['result_count']}\n"
                f"最终 Markdown: {result['final_markdown']}\n"
                f"汇总输入: {result['summary_input']}",
            )
        except Exception as e:
            self._log(f"[Marvis回填错误] {e}")
            QMessageBox.critical(self, "回填失败", f"马维斯结果回填失败：\n{e}")

    def closeEvent(self, event):
        """关闭窗口时自动保存当前配置到 config.json"""
        try:
            self._collect_config_from_ui()
            with open(self._config_file, "w", encoding="utf-8") as f:
                json.dump(self.config, f, ensure_ascii=False, indent=2)
            self._log(f"配置已自动保存: {self._config_file}")
        except Exception as e:
            logger.warning(f"自动保存配置失败: {e}")
        event.accept()

    def _reset_buttons(self):
        self.btn_start.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_pause.setText("暂停")
        self.btn_stop.setEnabled(False)

    def _on_progress(self, p: dict):
        t = p.get("total", 0)
        d = p.get("done", 0)
        if t > 0:
            self.progress_bar.setValue(int(d / t * 100))
        self.progress_label.setText(p.get("current", ""))
        self._log(f"[进度] {d}/{t} | {p.get('current', '')}")

    def _on_item(self, item: dict):
        if "__detail_progress__" in item:
            self._log(f"  {item['__detail_progress__']}")
            return
        title = item.get("title", "")[:40]
        self._log(f"  + {title}")

    def _on_error(self, e: str):
        self._log(f"[错误] {e}")

    def _on_complete(self, data: dict):
        self._collected_data = data
        total = sum(len(v) for v in data.values())
        self._log(f"========== 采集完成！共 {total} 条 ==========")
        output_dir = self._current_output_dir()
        self._log_html(
            f"输出目录: <a href=\"{output_dir.as_uri()}\">{html.escape(str(output_dir))}</a> （点击打开）"
        )
        self._reset_buttons()
        self.progress_bar.setValue(100)
        self.progress_label.setText("完成")
        QMessageBox.information(
            self,
            "采集完成",
            f"共 {len(data)} 个板块，{total} 条数据\n\n输出目录:\n{output_dir}",
        )

    def _current_output_dir(self) -> Path:
        raw_dir = self.config.get("base", {}).get("output_dir", "./shuchu")
        path = Path(raw_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    def _browse_dir(self, le: QLineEdit):
        path = QFileDialog.getExistingDirectory(self, "选择目录")
        if path:
            le.setText(path)

    def _log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {html.escape(str(msg))}"
        self._append_log_html(line)

    def _log_html(self, html_msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._append_log_html(f"[{ts}] {html_msg}")

    def _append_log_html(self, line: str):
        self._log_lines.append(line)
        if len(self._log_lines) > 1000:
            self._log_lines = self._log_lines[-500:]
        body = "<br>".join(self._log_lines[-200:])
        self.log_output.setHtml(
            "<html><body style=\"font-family: Consolas, 'Microsoft YaHei', monospace; "
            "font-size: 9pt; white-space: pre-wrap;\">"
            f"{body}</body></html>"
        )
        sb = self.log_output.verticalScrollBar()
        sb.setValue(sb.maximum())


# ──────────────────────────────────────────────
# 入口
# ──────────────────────────────────────────────

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE_SHEET)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
