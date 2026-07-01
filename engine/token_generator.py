# -*- coding: utf-8 -*-
"""
API Token 签名生成器 — 韭研公社
"""
import hashlib
import time
from dataclasses import dataclass


SALT = "Uu0KfOB8iUP69d3c:"


@dataclass
class ApiAuth:
    platform: str = "3"
    timestamp: str = ""
    token: str = ""


def generate_auth() -> ApiAuth:
    """生成 API 认证头"""
    ts = str(int(time.time() * 1000))
    sign_str = SALT + ts
    token = hashlib.md5(sign_str.encode()).hexdigest()
    return ApiAuth(platform="3", timestamp=ts, token=token)


def generate_auth_headers() -> dict:
    """直接返回认证头字典"""
    auth = generate_auth()
    return {
        "platform": auth.platform,
        "timestamp": auth.timestamp,
        "token": auth.token,
    }
