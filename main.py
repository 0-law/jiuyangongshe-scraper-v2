# -*- coding: utf-8 -*-
"""
韭研公社全站采集系统 - 主入口

用法:
    python main.py                  # 启动 GUI
    python main.py --cli            # 命令行模式
    python main.py --config config.yaml  # 指定配置文件（CLI 模式）
"""
import sys
import argparse
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))


def run_cli(config_path: str = None):
    """命令行模式"""
    import yaml
    import logging

    from engine.core import ScraperEngine

    # 加载配置
    if config_path:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
    else:
        default_config = PROJECT_ROOT / "config.yaml"
        if default_config.exists():
            with open(default_config, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
        else:
            print("错误: 未找到配置文件")
            sys.exit(1)

    # 设置日志
    log_level = config.get("base", {}).get("log_level", "INFO")
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    engine = ScraperEngine(config)

    def on_progress(p):
        print(f"\r[进度] {p['done']}/{p['total']} | {p['current']}", end="", flush=True)

    def on_complete(data):
        total = sum(len(v) for v in data.values())
        print(f"\n采集完成！共 {len(data)} 个板块，{total} 条数据")

    engine.on_progress(on_progress)
    engine.on_complete(on_complete)
    engine.start()

    # 等待完成
    import time
    while engine._running:
        time.sleep(1)


def run_gui():
    """GUI 模式"""
    from PyQt6.QtWidgets import QApplication
    from gui.main_window import MainWindow, main as gui_main
    gui_main()


def main():
    parser = argparse.ArgumentParser(description="韭研公社全站采集系统")
    parser.add_argument("--cli", action="store_true", help="命令行模式")
    parser.add_argument("--config", type=str, default=None, help="配置文件路径")
    args = parser.parse_args()

    if args.cli:
        run_cli(args.config)
    else:
        run_gui()


if __name__ == "__main__":
    main()
