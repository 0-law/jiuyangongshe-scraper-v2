# -*- coding: utf-8 -*-
"""Cookie parsing and validation helpers."""
import hashlib
import time
from pathlib import Path
from typing import Optional

import requests

SALT = "Uu0KfOB8iUP69d3c:"
COOKIE_VERIFY_URL = "https://app.jiuyangongshe.com/jystock-app/api/v2/user/article/follow"


def parse_cookie_text(raw: str) -> dict[str, str]:
    """Parse a browser Cookie header, ignoring comments written by extractors."""
    lines = []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            lines.append(stripped)

    cookies: dict[str, str] = {}
    for item in "; ".join(lines).split(";"):
        item = item.strip()
        if not item or "=" not in item:
            continue
        key, _, val = item.partition("=")
        key = key.strip()
        val = val.strip()
        if not key or "\ufffd" in val or "\r" in val or "\n" in val:
            continue
        try:
            f"{key}={val}".encode("latin-1")
        except UnicodeEncodeError:
            continue
        cookies[key] = val
    return cookies


def load_cookie_file(cookie_file: str | Path) -> dict[str, str]:
    path = Path(cookie_file)
    if not path.exists():
        return {}
    return parse_cookie_text(path.read_text(encoding="utf-8", errors="ignore"))


def cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def _generate_auth() -> dict[str, str]:
    ts = str(int(time.time() * 1000))
    token = hashlib.md5((SALT + ts).encode()).hexdigest()
    return {"platform": "3", "timestamp": ts, "token": token}


def verify_cookie_file(cookie_file: str | Path, timeout: int = 15) -> tuple[bool, str]:
    cookies = load_cookie_file(cookie_file)
    if not cookies:
        return False, "Cookie 文件为空或格式不正确"

    auth = _generate_auth()
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Cookie": cookie_header(cookies),
        "Origin": "https://www.jiuyangongshe.com",
        "Referer": "https://www.jiuyangongshe.com/focus",
        "platform": auth["platform"],
        "timestamp": auth["timestamp"],
        "token": auth["token"],
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    body = {
        "type": 0,
        "limit": 1,
        "start": 1,
    }

    try:
        resp = requests.post(COOKIE_VERIFY_URL, headers=headers, json=body, timeout=timeout)
    except Exception as e:
        return False, f"验证请求失败: {e}"

    if resp.status_code != 200:
        return False, f"验证请求失败 HTTP {resp.status_code}"

    try:
        data = resp.json()
    except ValueError:
        return False, "验证响应不是 JSON"

    if data.get("errCode") == "0":
        return True, f"Cookie 可用，已识别 {len(cookies)} 条"

    code = data.get("errCode", data.get("code", "unknown"))
    msg = data.get("msg") or data.get("errMsg") or data.get("message", "")
    return False, f"Cookie 不可用: {code} {msg}".strip()


def write_cookie_file(cookie_value: str, output_file: str | Path, source: Optional[str] = None) -> str:
    cookies = parse_cookie_text(cookie_value)
    if not cookies:
        raise ValueError("没有可写入的有效 Cookie")

    path = Path(output_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "# 韭研公社 Cookie",
        f"# 提取时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if source:
        header.append(f"# 来源: {source}")
    text = "\n".join(header) + "\n\n" + cookie_header(cookies) + "\n"
    path.write_text(text, encoding="utf-8")
    return str(path)
