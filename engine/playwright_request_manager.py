# -*- coding: utf-8 -*-
"""基于 Playwright 登录态的请求管理器。"""
from __future__ import annotations

import json
import logging
import random
import subprocess
import time
from pathlib import Path
from typing import Optional

from .anti_block import AntiBlockConfig, AntiBlockManager, FailReason
from .cookie_utils import verify_cookie_file
from .request_manager import RequestConfig, RequestManager
from .subprocess_utils import clean_subprocess_env, project_python

logger = logging.getLogger("scraper.playwright_request")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class PlaywrightRequestManager:
    """复用 browser_profile 登录态，并提供 requests-like get/post 接口。"""

    def __init__(
        self,
        config: RequestConfig,
        profile_dir: str,
        base_url: str,
        anti_block: Optional[dict] = None,
    ):
        self.config = config
        self.profile_dir = profile_dir
        self.base_url = base_url
        self._proxy_index = 0
        self._fallback_rm: Optional[RequestManager] = None

        proxy = self._get_proxy_url()
        cookie_file = self._ensure_cookie_file(proxy=proxy)
        self._fallback_rm = RequestManager(config, cookie_file=cookie_file)

        anti_block = anti_block or {}
        self.anti = AntiBlockManager(
            AntiBlockConfig(
                smart_cooldown=anti_block.get("smart_cooldown", True),
                adaptive_delay=anti_block.get("adaptive_delay", True),
                min_delay=config.min_delay,
                max_delay=config.max_delay,
                delay_step_up=anti_block.get("delay_step_up", 3.0),
                delay_step_down=anti_block.get("delay_step_down", 0.5),
                max_delay_cap=anti_block.get("max_delay_cap", 120.0),
                rate_limit_cooldown=anti_block.get("rate_limit_cooldown", 120),
                forbidden_cooldown=anti_block.get("forbidden_cooldown", 600),
                block_page_cooldown=anti_block.get("block_page_cooldown", 300),
                server_error_cooldown=anti_block.get("server_error_cooldown", 30),
            ),
            request_manager=self,
        )

    def _profile_cookie_file(self) -> Path:
        profile_path = Path(self.profile_dir)
        if not profile_path.is_absolute():
            profile_path = PROJECT_ROOT / profile_path
        return profile_path / "playwright_cookie.txt"

    def _ensure_cookie_file(self, proxy: Optional[str] = None) -> str:
        cookie_file = self._profile_cookie_file()
        if cookie_file.exists():
            valid, message = verify_cookie_file(cookie_file)
            logger.info(f"Playwright profile Cookie 文件检测: {message}")
            if valid:
                return str(cookie_file)
        logger.warning("Playwright profile Cookie 文件不可用，启动独立浏览器刷新登录态")
        return self._ensure_cookie_file_via_subprocess(proxy=proxy)

    def _ensure_cookie_file_via_subprocess(self, proxy: Optional[str] = None) -> str:
        cookie_file = self._profile_cookie_file()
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
            str(cookie_file),
        ]
        if proxy:
            cmd.extend(["--proxy", proxy])
        completed = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=clean_subprocess_env(),
            text=True,
            capture_output=True,
            timeout=660,
        )
        payload = {}
        for line in reversed((completed.stdout or "").strip().splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                payload = json.loads(line)
                break
        if not payload and completed.returncode == 0 and cookie_file.exists():
            logger.info(f"Playwright 子进程返回 0，使用已写入 Cookie 文件: {cookie_file}")
            return str(cookie_file)
        if not payload.get("ok") or not payload.get("valid"):
            message = payload.get("traceback") or payload.get("message") or completed.stderr or "Playwright 子进程登录失败"
            raise RuntimeError(message)
        path = payload.get("cookie_file") or str(cookie_file)
        logger.info(
            f"Playwright 子进程登录有效: cookies={payload.get('cookie_count')} "
            f"url={payload.get('current_url')} cookie_file={path}"
        )
        return path

    def _get_proxy_url(self) -> Optional[str]:
        if not self.config.proxy_enabled or not self.config.proxy_pool:
            return None
        if self.config.proxy_strategy == "random":
            return random.choice(self.config.proxy_pool)
        proxy_url = self.config.proxy_pool[self._proxy_index % len(self.config.proxy_pool)]
        self._proxy_index += 1
        return proxy_url

    def request(self, method: str, url: str, **kwargs):
        if not self._fallback_rm:
            raise RuntimeError("Playwright profile 请求管理器未初始化 Cookie 请求层")
        attempts = max(1, self.config.max_retries + 1)
        last_error: Optional[Exception] = None

        for attempt in range(1, attempts + 1):
            self.anti.wait_if_cooldown()
            started = time.time()
            try:
                response = self._fallback_rm.request(method.upper(), url, **kwargs)
                elapsed = time.time() - started
                text = getattr(response, "text", "") or ""
                reason = self.anti.check_response(response.status_code, text[:2000], response_time=elapsed)
                logger.info(
                    f"[{response.status_code}] {method.upper()} {url} "
                    f"login=playwright_cookie_file delay={self.config.min_delay:.1f}s"
                )

                if reason == FailReason.OK or attempt >= attempts or not self.anti.is_retryable(reason):
                    return response

                self._sleep_before_retry(attempt)
            except Exception as e:
                last_error = e
                reason = self.anti.check_response(0, "", is_network_error=True)
                logger.warning(f"Playwright profile 请求异常({attempt}/{attempts}): {e}")
                if attempt >= attempts or not self.anti.is_retryable(reason):
                    raise
                self._sleep_before_retry(attempt)

        raise last_error or RuntimeError("Playwright profile 请求失败")

    def _sleep_before_retry(self, attempt: int):
        if self.config.retry_backoff == "linear":
            delay = self.config.retry_base_delay * attempt
        elif self.config.retry_backoff == "fixed":
            delay = self.config.retry_base_delay
        else:
            delay = self.config.retry_base_delay * (2 ** (attempt - 1))
        logger.info(f"Playwright 重试等待 {delay:.1f}s")
        time.sleep(delay)

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def close(self):
        if self._fallback_rm:
            self._fallback_rm.close()

    @property
    def profile_name(self) -> str:
        if self._fallback_rm:
            return f"PlaywrightProfile->{self._fallback_rm.profile_name}"
        return "PlaywrightProfile"
