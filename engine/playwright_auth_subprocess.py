# -*- coding: utf-8 -*-
"""独立登录态子进程。

当前机器里 Playwright driver 在 GUI 派生子进程下会触发 Node/libuv:
``Assertion failed: process_title``，driver 还没连上就退出。因此这里改为
等价的独立浏览器 profile 方案：

- 启动系统 Edge/Chrome
- 使用项目内 browser_profile/ 作为 user-data-dir
- 开启临时 CDP 端口
- 用户在这个独立浏览器里登录
- 通过运行中浏览器的 CDP Network.getAllCookies 导出 cookie

这不读取 Chrome/Edge 本地 SQLite，也不解密本机浏览器 cookie。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import requests
import websocket

from .cookie_utils import COOKIE_VERIFY_URL, write_cookie_file

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SALT = "Uu0KfOB8iUP69d3c:"


def _generate_auth() -> dict[str, str]:
    ts = str(int(time.time() * 1000))
    token = hashlib.md5((SALT + ts).encode()).hexdigest()
    return {"platform": "3", "timestamp": ts, "token": token}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _browser_candidates() -> list[Path]:
    return [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]


def _find_browser() -> Path:
    for path in _browser_candidates():
        if path.exists():
            return path
    raise RuntimeError("未找到系统 Edge/Chrome 可执行文件")


def _wait_json(url: str, timeout: int = 20) -> Any:
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        try:
            resp = requests.get(url, timeout=2)
            if resp.status_code == 200:
                return resp.json()
            last_error = f"HTTP {resp.status_code}"
        except Exception as e:
            last_error = str(e)
        time.sleep(0.5)
    raise RuntimeError(f"等待浏览器 CDP 端口超时: {url}; {last_error}")


class CDPClient:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=10)
        self._id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        msg_id = self._id
        self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        while True:
            raw = self.ws.recv()
            data = json.loads(raw)
            if data.get("id") != msg_id:
                continue
            if "error" in data:
                raise RuntimeError(f"CDP {method} 失败: {data['error']}")
            return data.get("result", {})

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def _launch_browser(browser: Path, profile_dir: Path, port: int, base_url: str) -> subprocess.Popen:
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(browser),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-popup-blocking",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        base_url,
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _page_ws_url(port: int) -> tuple[str, str]:
    pages = _wait_json(f"http://127.0.0.1:{port}/json", timeout=20)
    if not pages:
        raise RuntimeError("CDP 未发现页面 target")
    page = next((p for p in pages if p.get("type") == "page"), pages[0])
    return page["webSocketDebuggerUrl"], page.get("url", "")


def _cookies_from_cdp(port: int) -> tuple[list[dict], str]:
    ws_url, current_url = _page_ws_url(port)
    client = CDPClient(ws_url)
    try:
        client.call("Network.enable")
        result = client.call("Network.getAllCookies")
        cookies = result.get("cookies", [])
        return cookies, current_url
    finally:
        client.close()


def _cookie_header(cookies: list[dict]) -> str:
    usable = []
    for c in cookies:
        domain = c.get("domain", "")
        name = c.get("name", "")
        value = c.get("value", "")
        if name and value and "jiuyangongshe.com" in domain:
            usable.append(f"{name}={value}")
    return "; ".join(usable)


def _verify_cookie_header(header: str, base_url: str, timeout: int = 15) -> tuple[bool, str]:
    if not header:
        return False, "未发现 jiuyangongshe.com Cookie"
    auth = _generate_auth()
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Cookie": header,
        "Origin": base_url,
        "Referer": f"{base_url}/focus",
        "platform": auth["platform"],
        "timestamp": auth["timestamp"],
        "token": auth["token"],
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
        ),
    }
    body = {"type": 0, "limit": 1, "start": 1}
    try:
        resp = requests.post(COOKIE_VERIFY_URL, headers=headers, json=body, timeout=timeout)
        if resp.status_code != 200:
            return False, f"登录检测 HTTP {resp.status_code}"
        data = resp.json()
    except Exception as e:
        return False, f"登录检测失败: {e}"
    if data.get("errCode") == "0":
        return True, "登录有效"
    msg = data.get("msg") or data.get("errMsg") or data.get("message") or str(data)
    return False, f"登录失效: {msg}"


def _run(args) -> dict[str, Any]:
    profile_dir = Path(args.profile_dir)
    if not profile_dir.is_absolute():
        profile_dir = PROJECT_ROOT / profile_dir
    base_url = args.base_url.rstrip("/") or "https://www.jiuyangongshe.com"
    browser = _find_browser()
    port = _free_port()
    proc = _launch_browser(browser, profile_dir, port, base_url)

    try:
        _wait_json(f"http://127.0.0.1:{port}/json/version", timeout=20)
        deadline = time.time() + (args.timeout if args.interactive else 1)
        last_message = "未检测"
        cookies: list[dict] = []
        current_url = ""

        while True:
            cookies, current_url = _cookies_from_cdp(port)
            header = _cookie_header(cookies)
            valid, message = _verify_cookie_header(header, base_url)
            last_message = message
            if valid:
                cookie_file = ""
                if args.cookie_file:
                    cookie_file = write_cookie_file(header, args.cookie_file, source=f"cdp_profile:{browser.name}")
                return {
                    "ok": True,
                    "valid": True,
                    "message": f"CDP 登录有效，Cookie {len(cookies)} 条",
                    "cookie_count": len(cookies),
                    "current_url": current_url,
                    "cookie_file": cookie_file,
                    "browser": browser.name,
                    "port": port,
                }
            if not args.interactive or time.time() >= deadline:
                return {
                    "ok": True,
                    "valid": False,
                    "message": f"等待登录超时: {last_message}" if args.interactive else last_message,
                    "cookie_count": len(cookies),
                    "current_url": current_url,
                    "cookie_file": "",
                    "browser": browser.name,
                    "port": port,
                }
            time.sleep(2)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile-dir", default="./browser_profile")
    parser.add_argument("--base-url", default="https://www.jiuyangongshe.com")
    parser.add_argument("--proxy", default="")  # 保留参数兼容，CDP fallback 暂不使用
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--cookie-file", default="")
    args = parser.parse_args()

    try:
        payload = _run(args)
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if payload.get("valid") else 2
    except Exception as e:
        print(json.dumps({
            "ok": False,
            "valid": False,
            "message": str(e),
            "traceback": traceback.format_exc(),
            "cookie_count": 0,
            "current_url": "",
            "cookie_file": "",
            "browser": "",
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
