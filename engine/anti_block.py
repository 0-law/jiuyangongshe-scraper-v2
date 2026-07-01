# -*- coding: utf-8 -*-
"""
反屏蔽管理器 v2 - 按失败类型分类处理 / 精细自适应延迟
"""
import time
import logging
from dataclasses import dataclass
from enum import Enum, auto
from typing import Optional, Callable

logger = logging.getLogger("scraper.anti_block")


class FailReason(Enum):
    """失败原因分类"""
    OK = auto()                # 正常
    RATE_LIMIT = auto()        # 429 — 限流，需要冷却
    FORBIDDEN = auto()         # 403 — 被拒绝，需要更长冷却或停止
    SERVER_ERROR = auto()      # 500/502/503 — 服务器异常，短暂重试
    NOT_FOUND = auto()         # 404 — 不存在，不计入失败
    TIMEOUT = auto()           # 超时，可重试但需限制
    BLOCK_PAGE = auto()        # 验证码/空白页/风控页
    EMPTY_RESPONSE = auto()    # 空响应
    NETWORK_ERROR = auto()     # 网络错误
    UNKNOWN = auto()           # 未知错误


@dataclass
class AntiBlockConfig:
    """反屏蔽配置"""
    smart_cooldown: bool = True
    adaptive_delay: bool = True

    # 基础延迟
    min_delay: float = 3.0
    max_delay: float = 8.0
    delay_step_up: float = 3.0      # 失败时延迟增加幅度
    delay_step_down: float = 0.5    # 成功时延迟减少幅度
    max_delay_cap: float = 120.0    # 延迟上限

    # 冷却策略（按类型）
    rate_limit_cooldown: int = 120   # 429 冷却 2 分钟
    forbidden_cooldown: int = 600    # 403 冷却 10 分钟
    block_page_cooldown: int = 300   # 验证码/风控 冷却 5 分钟
    server_error_cooldown: int = 30  # 5xx 冷却 30 秒

    # 冷却触发阈值（连续失败次数）
    cooldown_threshold_rate_limit: int = 1    # 429：1 次就冷却
    cooldown_threshold_forbidden: int = 1     # 403：1 次就冷却
    cooldown_threshold_block_page: int = 2    # 验证码：2 次冷却
    cooldown_threshold_server_error: int = 5  # 5xx：5 次冷却

    # 超时重试限制
    max_timeout_retries: int = 3
    max_network_retries: int = 3


class AntiBlockManager:
    """
    反屏蔽管理器 v2

    改进：
    1. 按状态码/失败类型分类处理 — 429≠403≠404≠500≠超时
    2. 不同类型不同冷却策略和阈值
    3. 精细自适应延迟：失败快升 / 成功慢降 / 恢复后渐进回暖
    4. 信号检测：验证码页、空白页、风控页
    """

    # 被封锁的典型状态码 → 失败原因
    STATUS_TO_REASON = {
        429: FailReason.RATE_LIMIT,
        403: FailReason.FORBIDDEN,
        500: FailReason.SERVER_ERROR,
        502: FailReason.SERVER_ERROR,
        503: FailReason.SERVER_ERROR,
        504: FailReason.SERVER_ERROR,
        404: FailReason.NOT_FOUND,
    }

    # 内容中的风控关键词
    BLOCK_KEYWORDS = [
        "访问过于频繁", "请稍后再试", "IP已被限制",
        "验证码", "captcha", "rate limit", "too many requests",
        "请完成安全验证", "您已被限制访问",
        "request blocked", "access denied",
        "人机验证", "滑块验证",
    ]

    def __init__(self, config: AntiBlockConfig, request_manager=None):
        self.config = config
        self.request_manager = request_manager

        # 当前自适应延迟
        self._current_min_delay = config.min_delay

        # 连续失败计数（按类型）
        self._fail_counts: dict[FailReason, int] = {r: 0 for r in FailReason}
        self._total_requests = 0
        self._total_failures = 0

        # 冷却状态
        self._cooldown_until: float = 0.0
        self._cooldown_reason: Optional[FailReason] = None

        # 回调
        self._on_cooldown: Optional[Callable] = None
        self._on_blocked: Optional[Callable] = None

    # ---- 回调 ----

    def on_cooldown(self, callback: Callable):
        self._on_cooldown = callback

    def on_blocked(self, callback: Callable):
        self._on_blocked = callback

    # ---- 失败原因分类 ----

    @classmethod
    def classify(cls, status_code: int, content: str = "", is_timeout: bool = False,
                 is_network_error: bool = False) -> FailReason:
        """根据状态码+内容分类失败原因"""
        # 超时
        if is_timeout:
            return FailReason.TIMEOUT

        # 网络错误
        if is_network_error:
            return FailReason.NETWORK_ERROR

        # 状态码映射
        reason = cls.STATUS_TO_REASON.get(status_code)
        if reason:
            return reason

        # 200 但内容异常
        if status_code == 200:
            content_lower = content.lower() if content else ""

            # 过短响应
            if len(content.strip()) < 50:
                return FailReason.EMPTY_RESPONSE

            # 风控关键词
            for keyword in cls.BLOCK_KEYWORDS:
                if keyword.lower() in content_lower:
                    return FailReason.BLOCK_PAGE

            return FailReason.OK

        return FailReason.UNKNOWN

    @staticmethod
    def is_retryable(reason: FailReason) -> bool:
        """判断该失败是否值得重试"""
        return reason in (
            FailReason.RATE_LIMIT,
            FailReason.SERVER_ERROR,
            FailReason.TIMEOUT,
            FailReason.NETWORK_ERROR,
        )

    @staticmethod
    def is_blocking(reason: FailReason) -> bool:
        """判断该失败是否是封锁信号"""
        return reason in (
            FailReason.RATE_LIMIT,
            FailReason.FORBIDDEN,
            FailReason.BLOCK_PAGE,
        )

    # ---- 响应检测 ----

    def check_response(self, status_code: int, content: str = "",
                       response_time: float = 0.0,
                       is_timeout: bool = False,
                       is_network_error: bool = False) -> FailReason:
        """
        检测响应是否正常
        返回 FailReason.OK = 正常，其他 = 异常原因
        """
        self._total_requests += 1

        # 1. 冷却期直接拒绝
        if self._in_cooldown():
            return self._cooldown_reason or FailReason.RATE_LIMIT

        # 2. 分类
        reason = self.classify(status_code, content, is_timeout, is_network_error)

        if reason == FailReason.OK:
            self._on_success(response_time)
            return reason

        # 3. 非正常响应
        self._on_failure(reason, status_code)
        return reason

    def _on_success(self, response_time: float):
        """请求成功后的处理"""
        # 重置所有非严重类型的连续计数
        for r in (FailReason.SERVER_ERROR, FailReason.TIMEOUT, FailReason.NETWORK_ERROR):
            self._fail_counts[r] = max(0, self._fail_counts[r] - 1)

        # 自适应延迟：成功时缓慢降低
        if self.config.adaptive_delay and self._current_min_delay > self.config.min_delay:
            self._current_min_delay = max(
                self.config.min_delay,
                self._current_min_delay - self.config.delay_step_down
            )
            if self.request_manager:
                self.request_manager.config.min_delay = self._current_min_delay

    def _on_failure(self, reason: FailReason, status_code: int):
        """请求失败后的处理"""
        self._fail_counts[reason] += 1
        self._total_failures += 1

        logger.warning(
            f"请求失败: {reason.name} (status={status_code}), "
            f"连续计数={self._fail_counts[reason]}"
        )

        if self._on_blocked and self.is_blocking(reason):
            self._on_blocked()

        # 自适应延迟：失败时快速增加
        if self.config.adaptive_delay:
            self._current_min_delay = min(
                self._current_min_delay + self.config.delay_step_up,
                self.config.max_delay_cap
            )
            if self.request_manager:
                self.request_manager.config.min_delay = self._current_min_delay
            logger.debug(f"延迟上调至 {self._current_min_delay:.1f}s")

        # 冷却检查
        self._check_cooldown(reason)

    def _check_cooldown(self, reason: FailReason):
        """根据失败类型和连续次数决定是否进入冷却"""
        if not self.config.smart_cooldown:
            return

        count = self._fail_counts[reason]

        if reason == FailReason.RATE_LIMIT and count >= self.config.cooldown_threshold_rate_limit:
            self._enter_cooldown(reason, self.config.rate_limit_cooldown)
        elif reason == FailReason.FORBIDDEN and count >= self.config.cooldown_threshold_forbidden:
            self._enter_cooldown(reason, self.config.forbidden_cooldown)
        elif reason == FailReason.BLOCK_PAGE and count >= self.config.cooldown_threshold_block_page:
            self._enter_cooldown(reason, self.config.block_page_cooldown)
        elif reason == FailReason.SERVER_ERROR and count >= self.config.cooldown_threshold_server_error:
            self._enter_cooldown(reason, self.config.server_error_cooldown)

    def _enter_cooldown(self, reason: FailReason, duration: int):
        """进入冷却"""
        self._cooldown_until = time.time() + duration
        self._cooldown_reason = reason
        logger.warning(
            f"进入冷却 ({reason.name})，持续 {duration}s，"
            f"预计恢复 {time.strftime('%H:%M:%S', time.localtime(self._cooldown_until))}"
        )
        if self._on_cooldown:
            self._on_cooldown()

    def _in_cooldown(self) -> bool:
        """是否在冷却中"""
        if self._cooldown_until == 0:
            return False
        if time.time() < self._cooldown_until:
            remaining = self._cooldown_until - time.time()
            if int(remaining) % 10 == 0:
                logger.debug(f"冷却中 ({self._cooldown_reason.name if self._cooldown_reason else '?'})，剩余 {remaining:.0f}s")
            return True
        # 冷却结束，渐进恢复
        self._cooldown_until = 0
        self._cooldown_reason = None
        for r in self._fail_counts:
            self._fail_counts[r] = 0
        # 延迟不回到底部，渐进恢复
        mid = (self.config.min_delay + self.config.max_delay) / 2
        self._current_min_delay = mid
        if self.request_manager:
            self.request_manager.config.min_delay = self._current_min_delay
        logger.info(f"冷却结束，延迟渐进恢复至 {self._current_min_delay:.1f}s")
        return False

    def wait_if_cooldown(self):
        """如果需要冷却则等待"""
        while self._in_cooldown():
            remaining = self._cooldown_until - time.time()
            if remaining > 0:
                time.sleep(min(remaining, 30))

    # ---- 统计 ----

    @property
    def stats(self) -> dict:
        fail_detail = {r.name: c for r, c in self._fail_counts.items() if c > 0}
        return {
            "total_requests": self._total_requests,
            "total_failures": self._total_failures,
            "failure_rate": f"{self._total_failures / max(self._total_requests, 1) * 100:.1f}%",
            "current_min_delay": f"{self._current_min_delay:.1f}s",
            "in_cooldown": self._in_cooldown(),
            "cooldown_reason": self._cooldown_reason.name if self._cooldown_reason else "",
            "fail_detail": fail_detail,
        }

    def reset_stats(self):
        self._total_requests = 0
        self._total_failures = 0
        for r in self._fail_counts:
            self._fail_counts[r] = 0
