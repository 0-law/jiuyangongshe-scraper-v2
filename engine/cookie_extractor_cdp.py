# -*- coding: utf-8 -*-
"""
Chrome Cookie 提取模块 v2 — CDP 方案

绕过 Chrome v127+ 的 Application-Bound Encryption，通过启动
Chrome 加载用户 Profile，使用 DevTools Protocol
直接提取指定域名的 Cookie（需非 headless 模式以支持 ABE 解密）。
"""
import os
import json
import shutil
import socket
import signal
import tempfile
import subprocess
import logging
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Optional

import requests
from websocket import create_connection

logger = logging.getLogger("scraper.cookie_extractor_cdp")


class ChromeCDPCookieExtractor:
    """通过 CDP 提取 Chrome Cookie"""

    CHROME_PATHS = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]

    TARGET_DOMAIN = "www.jiuyangongshe.com"
    TARGET_URLS = [
        "https://www.jiuyangongshe.com/",
        "https://app.jiuyangongshe.com/",
        "https://jiuyangongshe.com/",
    ]

    def __init__(self, debug_port: int = 0):
        self._debug_port = debug_port or self._find_free_port()
        self._process: Optional[subprocess.Popen] = None
        self._ws = None

    @staticmethod
    def _find_free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _find_chrome_exe(self) -> Optional[str]:
        for path in self.CHROME_PATHS:
            if os.path.exists(path):
                return path
        return None

    def _copy_file(self, src: str, dst: str) -> bool:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            shutil.copy2(src, dst)
            return True
        except OSError:
            pass

        try:
            from .cookie_extractor import ChromeCookieExtractor

            return ChromeCookieExtractor()._copy_locked_db(Path(src), dst)
        except Exception as e:
            logger.debug(f"locked file copy failed: {src}: {e}")
            return False

    def _find_existing_cdp_url(self) -> str:
        for port in [9222, 9223, 9224, self._debug_port]:
            try:
                resp = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=1)
                if resp.ok:
                    self._debug_port = port
                    return self._page_cdp_url(port)
            except requests.RequestException:
                pass
        return ""

    def _page_cdp_url(self, port: int) -> str:
        try:
            resp = requests.put(
                f"http://127.0.0.1:{port}/json/new?{self.TARGET_URLS[0]}",
                timeout=5,
            )
            if resp.ok:
                return resp.json().get("webSocketDebuggerUrl", "")
        except requests.RequestException:
            pass

        try:
            resp = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=5)
            if resp.ok:
                for item in resp.json():
                    ws_url = item.get("webSocketDebuggerUrl", "")
                    if ws_url:
                        return ws_url
        except requests.RequestException:
            pass
        return ""

    def _is_chrome_running(self) -> bool:
        try:
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq chrome.exe"],
                capture_output=True, text=True, timeout=5,
            )
            return "chrome.exe" in r.stdout.lower()
        except Exception:
            return False

    def _stop_chrome(self) -> None:
        subprocess.run(
            ["taskkill", "/IM", "chrome.exe", "/T"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            if not self._is_chrome_running():
                return
            time.sleep(0.5)
        subprocess.run(
            ["taskkill", "/F", "/IM", "chrome.exe", "/T"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )

    def _restart_chrome(self, chrome: str) -> None:
        try:
            subprocess.Popen(
                [chrome, "--restore-last-session"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception:
            pass

    def _extract_from_user_profile(self, chrome: str, user_data: str) -> str:
        cmd = [
            chrome,
            f"--remote-debugging-port={self._debug_port}",
            f"--user-data-dir={user_data}",
            "--profile-directory=Default",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "about:blank",
        ]
        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            cdp_url = self._wait_for_cdp(timeout=30)
            if not cdp_url:
                return ""
            page_cdp_url = self._page_cdp_url(self._debug_port) or cdp_url
            return self._get_cookies_via_cdp(page_cdp_url)
        finally:
            self._cleanup_process()

    def extract(self, output_file: str = "") -> Optional[str]:
        cookie_str = self.extract_to_string()
        if not cookie_str:
            return None
        output = output_file or self._default_output_path()
        with open(output, "w", encoding="utf-8") as f:
            f.write(cookie_str)
        return output

    def extract_to_string(self, allow_restart: bool = False) -> str:
        chrome = self._find_chrome_exe()
        if not chrome:
            logger.error("未找到 Chrome")
            return ""

        user_data = os.path.join(os.environ["LOCALAPPDATA"], "Google", "Chrome", "User Data")
        existing_cdp = self._find_existing_cdp_url()
        if existing_cdp:
            return self._get_cookies_via_cdp(existing_cdp)

        if not self._is_chrome_running():
            cookie_str = self._extract_from_user_profile(chrome, user_data)
            if cookie_str:
                return cookie_str
        elif allow_restart:
            try:
                logger.info("closing Chrome and reopening profile for cookie extraction")
                self._stop_chrome()
                return self._extract_from_user_profile(chrome, user_data)
            finally:
                self._restart_chrome(chrome)
        # 用临时 profile 目录，避免和运行中的 Chrome 冲突
        tmp_profile = os.path.join(tempfile.gettempdir(), f"chrome_cdp_{uuid.uuid4().hex[:8]}")
        os.makedirs(tmp_profile, exist_ok=True)

        # 只复制必要的文件：Local State + Default/Cookies + Default/Login Data
        try:
            shutil.copy2(
                os.path.join(user_data, "Local State"),
                os.path.join(tmp_profile, "Local State"),
            )
            default_src = os.path.join(user_data, "Default")
            default_dst = os.path.join(tmp_profile, "Default")
            os.makedirs(default_dst, exist_ok=True)
            for rel in ["Cookies", "Login Data", "Preferences", "Web Data", os.path.join("Network", "Cookies")]:
                src = os.path.join(default_src, rel)
                if os.path.exists(src):
                    dst = os.path.join(default_dst, rel)
                    if not self._copy_file(src, dst):
                        logger.debug(f"skip locked profile file: {rel}")
            nc_src = os.path.join(default_src, "Network", "Cookies")
            for fname in ["Cookies", "Login Data", "Preferences", "Web Data"]:
                src = os.path.join(default_src, fname)
                if os.path.exists(src):
                    dst = os.path.join(default_dst, fname)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    try:
                        shutil.copy2(src, dst)
                    except PermissionError:
                        logger.debug(f"跳过锁定文件: {fname}")
            # Network/Cookies 尝试单独复制（可能被 Chrome 锁定）
            nc_src = os.path.join(default_src, "Network", "Cookies")
            if os.path.exists(nc_src):
                os.makedirs(os.path.join(default_dst, "Network"), exist_ok=True)
                try:
                    shutil.copy2(nc_src, os.path.join(default_dst, "Network", "Cookies"))
                except PermissionError:
                    logger.debug("跳过锁定文件: Network/Cookies")
        except Exception as e:
            logger.warning(f"复制 profile 文件失败: {e}")

        cmd = [
            chrome,
            f"--remote-debugging-port={self._debug_port}",
            f"--user-data-dir={tmp_profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--disable-extensions",
            "--disable-background-networking",
            "about:blank",
        ]

        logger.info(f"启动 Chrome CDP 端口 {self._debug_port}")
        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

        cookie_str = ""
        try:
            # 等待 CDP 就绪
            cdp_url = self._wait_for_cdp(timeout=30)
            if not cdp_url:
                logger.error("CDP 启动超时")
                return ""

            page_cdp_url = self._page_cdp_url(self._debug_port) or cdp_url
            cookie_str = self._get_cookies_via_cdp(page_cdp_url)
        finally:
            self._cleanup_process()
            # 清理临时 profile
            try:
                shutil.rmtree(tmp_profile, ignore_errors=True)
            except Exception:
                pass

        return cookie_str

    def _wait_for_cdp(self, timeout: int = 30) -> Optional[str]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                resp = requests.get(
                    f"http://127.0.0.1:{self._debug_port}/json/version",
                    timeout=2,
                )
                if resp.ok:
                    data = resp.json()
                    return data.get("webSocketDebuggerUrl", "")
            except requests.RequestException:
                time.sleep(0.5)
        return None

    def _get_cookies_via_cdp(self, cdp_url: str) -> str:
        try:
            self._ws = create_connection(
                cdp_url,
                timeout=30,
                suppress_origin=True,
            )
            self._ws.settimeout(30)
        except Exception as e:
            logger.error(f"WebSocket 连接失败: {e}")
            return ""

        _msg_counter = [0]

        # 清空初始事件
        self._ws.settimeout(2)
        for _ in range(5):
            try:
                raw = self._ws.recv()
            except Exception:
                break

        def _send_cmd(method: str, params: dict = None) -> dict:
            _msg_counter[0] += 1
            msg_id = _msg_counter[0]
            payload = json.dumps({
                "id": msg_id,
                "method": method,
                "params": params or {},
            })
            self._ws.send(payload)
            deadline = time.time() + 15
            while time.time() < deadline:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                self._ws.settimeout(remaining)
                try:
                    raw = self._ws.recv()
                except Exception:
                    continue
                resp = json.loads(raw)
                if resp.get("id") == msg_id:
                    return resp
                if "error" in resp:
                    logger.warning(f"CDP error: {resp.get('error')}")
            raise TimeoutError(f"CDP 命令超时: {method}")

        try:
            _send_cmd("Network.enable")
        except Exception as e:
            logger.warning(f"Network.enable 失败: {e}")

        # 直接获取所有 Cookie（页面是 about:blank，Cookie 从 profile 中自动加载）
        result = _send_cmd("Network.getCookies", {
            "urls": [
                "https://www.jiuyangongshe.com/",
                "https://app.jiuyangongshe.com/",
                "https://jiuyangongshe.com/",
            ]
        })
        cookies = result.get("result", {}).get("cookies", [])
        if not cookies:
            try:
                result = _send_cmd("Network.getAllCookies")
                cookies = result.get("result", {}).get("cookies", [])
            except Exception as e:
                logger.debug(f"Network.getAllCookies failed: {e}")

        # 只保留韭研公社域名的
        target_cookies = [
            c for c in cookies
            if "jiuyangongshe.com" in c.get("domain", "")
        ]

        if not target_cookies:
            logger.warning("CDP 未获取到韭研公社 Cookie")
            return ""

        cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in target_cookies)
        logger.info(f"CDP 提取到 {len(target_cookies)} 条 Cookie")
        return cookie_str

    def get_requests_cookies(self) -> dict:
        cookie_str = self.extract_to_string()
        if not cookie_str:
            return {}
        result = {}
        for item in cookie_str.split("; "):
            if "=" in item:
                k, v = item.split("=", 1)
                result[k] = v
        return result

    def _cleanup_process(self):
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._process:
            try:
                self._process.terminate()
                self._process.wait(timeout=5)
            except Exception:
                try:
                    self._process.kill()
                except Exception:
                    pass
            self._process = None

    @staticmethod
    def _default_output_path() -> str:
        return os.path.join(tempfile.gettempdir(), f"jiuyangongshe_cdp_cookie_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")


def quick_extract() -> Optional[str]:
    return ChromeCDPCookieExtractor().extract()
