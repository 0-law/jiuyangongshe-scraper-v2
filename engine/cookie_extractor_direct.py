"""
韭研公社 Chrome Cookie 提取器 — 直接从 Chrome 本地数据库读取。

优先使用 browser-cookie3 + pycryptodome。
当 Chrome v20/App-Bound 加密导致本地解密失败时，可由调用方允许通过浏览器/CDP 兜底提取。
"""
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("scraper.cookie_extractor")

TARGET_DOMAIN = "jiuyangongshe.com"
OUTPUT_FILE = r"C:\Users\Administrator\Desktop\jiuyangongshe_cookie.txt"
_LAST_ERROR = ""


def get_last_error() -> str:
    return _LAST_ERROR


def extract(save_to: Optional[str] = None, allow_browser: bool = False) -> Optional[str]:
    """
    从 Chrome 本地 Cookie 数据库中提取韭研公社 Cookie。

    Args:
        save_to: 保存路径，默认 OUTPUT_FILE。

    Returns:
        allow_browser: browser-cookie3 失败时，是否允许通过浏览器/CDP 兜底。

    Returns:
        保存 Cookie 的文件路径，失败返回 None。
    """
    global _LAST_ERROR
    _LAST_ERROR = ""

    if save_to is None:
        save_to = OUTPUT_FILE

    try:
        import browser_cookie3

        cj = browser_cookie3.chrome(domain_name=TARGET_DOMAIN)
        parts = []
        for c in cj:
            parts.append(f"{c.name}={c.value}")
            logger.debug(f"  {c.name} domain={c.domain} expires={c.expires}")

        if not parts:
            _LAST_ERROR = f"未找到 {TARGET_DOMAIN} 的 Cookie"
            logger.warning(_LAST_ERROR)
            return None

        cookie_str = "; ".join(parts)

        Path(save_to).parent.mkdir(parents=True, exist_ok=True)
        with open(save_to, "w", encoding="utf-8") as f:
            f.write(cookie_str)

        logger.info(f"提取成功: {len(parts)} 条 Cookie ({len(cookie_str)} 字符) -> {save_to}")
        return save_to

    except ImportError:
        _LAST_ERROR = "browser_cookie3 未安装，请执行: pip install browser-cookie3 pycryptodome"
        logger.error(_LAST_ERROR)
        return None
    except Exception as e:
        msg = str(e)
        if "Unable to get key for cookie decryption" in msg:
            _LAST_ERROR = (
                "browser-cookie3 已找到 Chrome Cookie，但当前 Chrome 使用 v20/App-Bound 加密，"
                "无法按旧版本地 DPAPI 方式解密。"
            )
        else:
            _LAST_ERROR = f"提取失败: {e}"
        logger.error(_LAST_ERROR)

    if allow_browser:
        try:
            from .cookie_extractor_cdp import ChromeCDPCookieExtractor

            cookie_str = ChromeCDPCookieExtractor().extract_to_string(allow_restart=True)
            if cookie_str:
                Path(save_to).parent.mkdir(parents=True, exist_ok=True)
                with open(save_to, "w", encoding="utf-8") as f:
                    f.write(cookie_str)
                _LAST_ERROR = ""
                logger.info(f"浏览器提取成功 -> {save_to}")
                return save_to
            _LAST_ERROR = "浏览器提取失败：未获取到韭研公社 Cookie"
        except Exception as e:
            _LAST_ERROR = f"浏览器提取失败: {e}"
        logger.error(_LAST_ERROR)

    return None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    path = extract()
    if path:
        print(f"SUCCESS: {path}")
    else:
        print("FAILED")
