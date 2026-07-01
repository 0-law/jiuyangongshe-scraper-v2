# jiuyangongshe-scraper-v2

PyQt6 + Python 的韭研公社采集工具。

## 功能

- 支持 GUI 和 CLI 两种启动方式
- 支持 Playwright 登录态复用
- 支持多栏目采集、时间过滤、详情补全
- 支持图片下载、Markdown 导出、Marvis 图片识别回填

## 安装

```bash
pip install -r requirements.txt
```

## 启动

GUI:

```bash
python main.py
```

CLI:

```bash
python main.py --cli --config config.yaml
```

Windows 也可以直接双击 `start_gui.bat`。

## 说明

- 仓库默认不包含本地虚拟环境、浏览器登录态、测试目录和采集输出
- 可按需修改 `config.yaml` 作为模板配置
- 本地运行后生成的结果默认会输出到 `shuchu/`
