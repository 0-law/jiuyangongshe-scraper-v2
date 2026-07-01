# -*- coding: utf-8 -*-
"""
请求管理器 v2 - 会话级固定指纹 / 路径感知 Referer / 单域名 QPS 限速
"""
import time
import random
import hashlib
import logging
import threading
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .cookie_utils import load_cookie_file

logger = logging.getLogger("scraper.request")


# ============================================================
# 浏览器指纹套件 - UA / Accept / Sec-CH-UA 必须成套一致
# ============================================================

BROWSER_PROFILES = [
    {
        "name": "Chrome_131_Win",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "Sec-Ch-Ua-Platform": '"Windows"',
        "Sec-Ch-Ua-Mobile": "?0",
    },
    {
        "name": "Chrome_131_Mac",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "Sec-Ch-Ua-Platform": '"macOS"',
        "Sec-Ch-Ua-Mobile": "?0",
    },
    {
        "name": "Edge_131_Win",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Ch-Ua": '"Microsoft Edge";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "Sec-Ch-Ua-Platform": '"Windows"',
        "Sec-Ch-Ua-Mobile": "?0",
    },
    {
        "name": "Firefox_133_Win",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.8,en-US;q=0.5,en;q=0.3",
        "Accept-Encoding": "gzip, deflate, br",
        # Firefox 无 Sec-CH-UA，不设置
        "Sec-Ch-Ua": "",
        "Sec-Ch-Ua-Platform": "",
        "Sec-Ch-Ua-Mobile": "",
    },
    {
        "name": "Chrome_130_Win",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Ch-Ua": '"Google Chrome";v="130", "Chromium";v="130", "Not_A Brand";v="24"',
        "Sec-Ch-Ua-Platform": '"Windows"',
        "Sec-Ch-Ua-Mobile": "?0",
    },
]

# 兼容旧配置的 User-Agent 列表（预置）
DEFAULT_USER_AGENTS = [p["User-Agent"] for p in BROWSER_PROFILES]


@dataclass
class RequestConfig:
    """请求配置"""
    # 延迟与限速
    min_delay: float = 3.0
    max_delay: float = 8.0
    # 单域名 QPS 限制（每秒最大请求数）
    domain_qps_limit: float = 0.5  # 默认每 2 秒 1 次
    # 超时
    connect_timeout: int = 15
    read_timeout: int = 30
    # 并发
    max_concurrency: int = 2
    # 重试
    max_retries: int = 3
    retry_backoff: str = "exponential"
    retry_base_delay: float = 5.0
    # 代理
    proxy_enabled: bool = False
    proxy_pool: list = field(default_factory=list)
    proxy_strategy: str = "round_robin"
    # 指纹模式：session_fixed(会话固定) / disabled(关闭)
    fingerprint_mode: str = "session_fixed"
    # Referer 模式：path_aware(路径感知) / disabled(关闭)
    referer_mode: str = "path_aware"


class DomainRateLimiter:
    """单域名 QPS 令牌桶"""

    def __init__(self):
        self._buckets: dict[str, float] = {}
        self._lock = threading.Lock()

    def acquire(self, domain: str, qps_limit: float) -> float:
        """
        获取令牌，返回需要等待的秒数
        qps_limit: 每秒允许请求数
        """
        if qps_limit <= 0:
            return 0.0
        interval = 1.0 / qps_limit

        with self._lock:
            now = time.time()
            last = self._buckets.get(domain, 0.0)
            wait = max(0.0, last + interval - now)
            if wait > 0:
                self._buckets[domain] = last + interval
            else:
                self._buckets[domain] = now
            return wait

        # 清理过期桶
        if len(self._buckets) > 100:
            cutoff = time.time() - 600
            with self._lock:
                self._buckets = {k: v for k, v in self._buckets.items() if v > cutoff}


class RequestManager:
    """
    请求管理器 v2

    核心改进：
    1. 会话级固定指纹 — 一个会话一个 Profile，不请求级随机
    2. 路径感知 Referer — 根据请求 URL 和上一跳自动推导
    3. 单域名 QPS 令牌桶限速
    4. 浏览器指纹条目成套一致
    """

    def __init__(self, config: RequestConfig, cookie_file: Optional[str] = None):
        self.config = config
        self.cookie_file = cookie_file
        self._session: Optional[requests.Session] = None
        self._proxy_index = 0
        self._last_request_time = 0.0
        self._cookies: dict = {}
        self._rate_limiter = DomainRateLimiter()

        # 会话级固定指纹：选择一个 Profile 后整个会话不变
        self._profile: dict = {}
        self._last_url: Optional[str] = None  # 上一跳 URL（用于 Referer 推导）

        self._init_session()

    # ---- 会话初始化 ----

    def _init_session(self):
        """初始化请求会话，固定指纹"""
        self._session = requests.Session()

        # 会话级固定指纹
        if self.config.fingerprint_mode == "session_fixed" and BROWSER_PROFILES:
            # 根据 cookie 文件路径或时间戳种子确定性选择 profile
            seed = self.cookie_file or str(time.time())
            idx = int(hashlib.md5(seed.encode()).hexdigest(), 16) % len(BROWSER_PROFILES)
            self._profile = BROWSER_PROFILES[idx]
            logger.info(f"会话指纹: {self._profile['name']}")
        else:
            self._profile = BROWSER_PROFILES[0]

        # 应用指纹到 session 默认头
        for key, val in self._profile.items():
            if val and key not in ("name",):
                self._session.headers[key] = val

        # 固定补充头
        self._session.headers.update({
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
            "Connection": "keep-alive",
        })

        # 重试适配器
        if self.config.max_retries > 0:
            retry_strategy = Retry(
                total=self.config.max_retries,
                backoff_factor=self.config.retry_base_delay / 10,
                status_forcelist=[429, 500, 502, 503, 504],
                allowed_methods=["GET", "POST"],
            )
            adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10)
            self._session.mount("https://", adapter)
            self._session.mount("http://", adapter)

        # 加载 Cookie
        if self.cookie_file and Path(self.cookie_file).exists():
            self._load_cookies()

    # ---- Cookie ----

    def _load_cookies(self):
        try:
            self._cookies = load_cookie_file(self.cookie_file)
            for k, v in self._cookies.items():
                self._session.cookies.set(k, v)
            logger.info(f"已加载 {len(self._cookies)} 条 Cookie")
        except Exception as e:
            logger.error(f"Cookie 加载失败: {e}")

    @property
    def cookies_dict(self) -> dict:
        return self._cookies

    # ---- 代理 ----

    def _get_proxy(self) -> Optional[dict]:
        if not self.config.proxy_enabled or not self.config.proxy_pool:
            return None
        pool = self.config.proxy_pool
        if self.config.proxy_strategy == "random":
            proxy_url = random.choice(pool)
        else:
            proxy_url = pool[self._proxy_index % len(pool)]
            self._proxy_index += 1
        return {"http": proxy_url, "https": proxy_url}

    # ---- 限速 ----

    def _apply_rate_limit(self, url: str):
        """综合限速：全局延迟 + 单域名 QPS"""
        # 1. 全局最小延迟
        now = time.time()
        elapsed = now - self._last_request_time
        min_delay = self.config.min_delay
        if elapsed < min_delay:
            jitter = random.uniform(0, self.config.max_delay - self.config.min_delay)
            sleep_time = min_delay - elapsed + jitter
            logger.debug(f"全局限速等待 {sleep_time:.1f}s")
            time.sleep(sleep_time)

        # 2. 单域名 QPS 限速
        domain = urlparse(url).netloc
        qps_wait = self._rate_limiter.acquire(domain, self.config.domain_qps_limit)
        if qps_wait > 0:
            logger.debug(f"域名 [{domain}] QPS 限速等待 {qps_wait:.1f}s")
            time.sleep(qps_wait)

        self._last_request_time = time.time()

    # ---- 路径感知 Referer ----

    def _derive_referer(self, url: str, previous_url: Optional[str] = None) -> str:
        """
        路径感知 Referer 推导：
        - 列表页 → 详情页（同一域名下前置页面）
        - API 请求 → 对应前端页面
        - 首页或首次请求 → 站点首页
        """
        if self.config.referer_mode != "path_aware":
            return ""

        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"

        # 如果有上一跳记录且同域，用上一跳
        if previous_url:
            prev_parsed = urlparse(previous_url)
            if prev_parsed.netloc == parsed.netloc:
                return previous_url

        # 否则回退到站点首页
        return base + "/"

    # ---- 请求方法 ----

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        """统一请求入口"""
        self._apply_rate_limit(url)

        kwargs.setdefault("timeout", (self.config.connect_timeout, self.config.read_timeout))
        kwargs.setdefault("allow_redirects", True)

        # 代理
        proxy = self._get_proxy()
        if proxy:
            kwargs["proxies"] = proxy

        # 请求头补充 — 路径感知 Referer
        headers = kwargs.get("headers", {})
        if "Referer" not in headers and self.config.referer_mode == "path_aware":
            headers["Referer"] = self._derive_referer(url, self._last_url)
        if "Origin" not in headers:
            parsed = urlparse(url)
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"

        # 根据请求类型调整 Sec-Fetch
        if method == "POST":
            headers.setdefault("Sec-Fetch-Dest", "empty")
            headers.setdefault("Sec-Fetch-Mode", "cors")
        else:
            headers.setdefault("Sec-Fetch-Dest", "document")
            headers.setdefault("Sec-Fetch-Mode", "navigate")

        kwargs["headers"] = headers

        response = self._session.request(method, url, **kwargs)

        # 更新上一跳（仅成功请求）
        if response.status_code < 400:
            self._last_url = url

        logger.info(f"[{response.status_code}] {method} {url}")
        return response

    def get(self, url: str, **kwargs) -> requests.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.request("POST", url, **kwargs)

    def close(self):
        if self._session:
            self._session.close()

    @property
    def profile_name(self) -> str:
        return self._profile.get("name", "unknown")
