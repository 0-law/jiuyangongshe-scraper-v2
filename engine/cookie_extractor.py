# -*- coding: utf-8 -*-
"""
Chrome Cookie 自动提取模块（兼容 Chrome 127+ v20 加密）

Chrome 130+ 将 Cookie 加密从纯 DPAPI 升级为：
  DPAPI(AES-256-GCM 密钥) → AES-256-GCM(encrypted_value)
本模块自动识别加密版本，兼容新旧格式。
"""
import os
import json
import shutil
import tempfile
import sqlite3
import base64
import ctypes
import ctypes.wintypes
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional

logger = logging.getLogger("scraper.cookie_extractor")


# ── Windows DPAPI ──────────────────────

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def dpapi_decrypt(data: bytes) -> bytes:
    """Windows DPAPI 解密"""
    in_blob = _DATA_BLOB()
    in_blob.cbData = len(data)
    in_blob.pbData = ctypes.cast(
        ctypes.create_string_buffer(data, len(data)),
        ctypes.POINTER(ctypes.c_char),
    )

    out_blob = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None,
        0, ctypes.byref(out_blob),
    ):
        raise OSError("DPAPI CryptUnprotectData 失败")

    result = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree(out_blob.pbData)
    return result


# ── AES-256-GCM 解密 ───────────────────

def _aes_gcm_decrypt(key: bytes, ciphertext: bytes) -> bytes:
    """
    解密 Chrome v10/v20 格式的 Cookie 值。
    格式: 3字节前缀("v10"或"v20") + 12字节 nonce + ciphertext(含尾部16字节tag)
    """
    import cryptography.hazmat.primitives.ciphers.aead as aead

    prefix = ciphertext[:3]
    nonce = ciphertext[3:15]
    encrypted = ciphertext[15:]

    if prefix not in (b"v10", b"v20"):
        raise ValueError(f"未知 Cookie 前缀: {prefix!r}")

    aesgcm = aead.AESGCM(key)
    return aesgcm.decrypt(nonce, encrypted, None)


# ── Chrome Cookie 提取器 ────────────────

class ChromeCookieExtractor:
    """Chrome Cookie 提取器 — 兼容 Chrome 127+"""

    CHROME_USER_DATA = Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/User Data"

    COOKIE_DB_PATHS = [
        "Default/Network/Cookies",
        "Default/Cookies",
    ]

    TARGET_DOMAINS = [".jiuyangongshe.com", "www.jiuyangongshe.com", "jiuyangongshe.com"]

    def __init__(self, cookie_db_path: str = ""):
        self._cookie_db_path = cookie_db_path
        self._decrypted: list[dict] = []

    @classmethod
    def find_chrome_cookie_db(cls) -> Optional[Path]:
        dbs = cls.find_chrome_cookie_dbs()
        return dbs[0] if dbs else None
        for rel in cls.COOKIE_DB_PATHS:
            candidate = cls.CHROME_USER_DATA / rel
            if candidate.exists():
                logger.info(f"找到 Cookie DB: {candidate}")
                return candidate
        # 遍历所有 Profile
        for profile_dir in cls.CHROME_USER_DATA.iterdir():
            if profile_dir.is_dir():
                for fname in ["Network/Cookies", "Cookies"]:
                    db = profile_dir / fname
                    if db.exists():
                        return db
        return None

    @classmethod
    def find_chrome_cookie_dbs(cls) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()

        def add(candidate: Path) -> None:
            key = str(candidate).lower()
            if candidate.exists() and key not in seen:
                found.append(candidate)
                seen.add(key)

        for rel in cls.COOKIE_DB_PATHS:
            add(cls.CHROME_USER_DATA / rel)

        if not cls.CHROME_USER_DATA.exists():
            return found

        for profile_dir in cls.CHROME_USER_DATA.iterdir():
            if profile_dir.is_dir():
                for fname in ["Network/Cookies", "Cookies"]:
                    add(profile_dir / fname)

        for db in found:
            logger.info(f"Found Cookie DB: {db}")
        return found

    @classmethod
    def _get_aes_key(cls) -> Optional[bytes]:
        """从 Chrome Local State 获取 AES-256 密钥（Chrome 127+）"""
        local_state_path = cls.CHROME_USER_DATA / "Local State"
        if not local_state_path.exists():
            return None
        try:
            with open(local_state_path, "r", encoding="utf-8") as f:
                ls = json.load(f)
            enc_key_b64 = ls.get("os_crypt", {}).get("encrypted_key", "")
            if not enc_key_b64:
                return None
            # Base64 解码，去掉 "DPAPI" 5 字节前缀
            raw = base64.b64decode(enc_key_b64)
            if raw.startswith(b"DPAPI"):
                raw = raw[5:]
            return dpapi_decrypt(raw)
        except Exception as e:
            logger.debug(f"获取 AES key 失败: {e}")
            return None

    def _copy_locked_db(self, src: Path, dst: str) -> bool:
        """使用 VSS 卷影副本读取被 Chrome 锁定的 Cookie 数据库"""
        import subprocess

        src_str = str(src)
        if not src_str.lower().startswith("c:"):
            return False

        try:
            # 创建 VSS 快照
            r = subprocess.run(
                ["wmic", "shadowcopy", "call", "create", "Volume=C:\\"],
                capture_output=True, text=True, timeout=60,
            )
            if r.returncode != 0 and "successfully" not in r.stdout.lower():
                return False

            # 查找最新影副本设备号
            r2 = subprocess.run(
                ["vssadmin", "list", "shadows"],
                capture_output=True, text=True, timeout=10,
            )
            max_copy = 0
            for line in r2.stdout.splitlines():
                if "HarddiskVolumeShadowCopy" in line:
                    try:
                        n = int(line.split("HarddiskVolumeShadowCopy")[-1].strip())
                        max_copy = max(max_copy, n)
                    except ValueError:
                        pass

            if max_copy == 0:
                return False

            # 构造 VSS 路径
            vss_device = f"\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy{max_copy}"
            rel = src_str[2:]  # 去掉 "C:"
            vss_path = vss_device + rel

            # 从 VSS 读取
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateFileW(
                vss_path, 0x80000000, 1 | 2 | 4,
                None, 3, 0x02000000, None,
            )
            if handle == ctypes.wintypes.HANDLE(-1).value:
                return False

            try:
                with open(dst, "wb") as out:
                    buf = ctypes.create_string_buffer(1 << 20)
                    n = ctypes.wintypes.DWORD(0)
                    while kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(n), None) and n.value > 0:
                        out.write(buf.raw[:n.value])
            finally:
                kernel32.CloseHandle(handle)
            return True

        except Exception as e:
            logger.debug(f"VSS 读取失败: {e}")
            return False

    def _read_profile_cookie_db(self, db_path: Path) -> list[dict]:
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            if not self._copy_locked_db(db_path, tmp_path):
                shutil.copy2(db_path, tmp_path)
            return self._read_and_decrypt(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _candidate_cookie_dbs(self) -> list[Path]:
        if self._cookie_db_path:
            return [Path(self._cookie_db_path)]
        return self.find_chrome_cookie_dbs()

    def extract(self, output_file: str = "") -> Optional[str]:
        db_paths = self._candidate_cookie_dbs()
        if not db_paths:
            return None

        self._decrypted = []
        for db_path in db_paths:
            cookies = self._read_profile_cookie_db(db_path)
            if cookies:
                self._decrypted = cookies
                logger.info(f"Matched Cookie DB: {db_path} ({len(cookies)} cookies)")
                break

        if not self._decrypted:
            return None

        output = output_file or self._default_output_path()
        self._write_cookie_file(output)
        logger.info(f"Cookie written: {output} ({len(self._decrypted)} cookies)")
        return output

        db_path = str(self._cookie_db_path) if self._cookie_db_path else self.find_chrome_cookie_db()
        if not db_path:
            return None
        db_path = Path(db_path)

        # 复制 DB 文件（绕过 Chrome 文件锁）
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            if not self._copy_locked_db(db_path, tmp_path):
                shutil.copy2(db_path, tmp_path)
            self._decrypted = self._read_and_decrypt(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

        if not self._decrypted:
            return None

        output = output_file or self._default_output_path()
        self._write_cookie_file(output)
        logger.info(f"Cookie 已写入: {output}（{len(self._decrypted)} 条）")
        return output

    def extract_to_string(self) -> str:
        db_paths = self._candidate_cookie_dbs()
        if not db_paths:
            return ""

        self._decrypted = []
        for db_path in db_paths:
            cookies = self._read_profile_cookie_db(db_path)
            if cookies:
                self._decrypted = cookies
                logger.info(f"Matched Cookie DB: {db_path} ({len(cookies)} cookies)")
                break
        return "; ".join(f"{c['name']}={c['value']}" for c in self._decrypted)

        db_path = self._cookie_db_path if self._cookie_db_path else self.find_chrome_cookie_db()
        if not db_path:
            return ""
        db_path = Path(db_path)
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            if not self._copy_locked_db(db_path, tmp_path):
                shutil.copy2(db_path, tmp_path)
            self._decrypted = self._read_and_decrypt(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return "; ".join(f"{c['name']}={c['value']}" for c in self._decrypted)

    def get_requests_cookies(self) -> dict:
        db_paths = self._candidate_cookie_dbs()
        if not db_paths:
            return {}

        self._decrypted = []
        for db_path in db_paths:
            cookies = self._read_profile_cookie_db(db_path)
            if cookies:
                self._decrypted = cookies
                logger.info(f"Matched Cookie DB: {db_path} ({len(cookies)} cookies)")
                break
        return {c["name"]: c["value"] for c in self._decrypted}

        db_path = self._cookie_db_path if self._cookie_db_path else self.find_chrome_cookie_db()
        if not db_path:
            return {}
        db_path = Path(db_path)
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            if not self._copy_locked_db(db_path, tmp_path):
                shutil.copy2(db_path, tmp_path)
            self._decrypted = self._read_and_decrypt(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return {c["name"]: c["value"] for c in self._decrypted}

    # ── 内部 ──

    @staticmethod
    def _default_output_path() -> str:
        desktop = os.path.expanduser("~/Desktop")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return os.path.join(desktop, f"jiuyangongshe_cookie_{ts}.txt")

    def _read_and_decrypt(self, db_path: str) -> list[dict]:
        """读取 SQLite 并解密所有 Cookie"""
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        try:
            cursor.execute(
                "SELECT host_key, name, encrypted_value, has_expires, expires_utc "
                "FROM cookies ORDER BY creation_utc DESC"
            )
        except sqlite3.OperationalError:
            conn.close()
            return []

        rows = cursor.fetchall()
        conn.close()

        # 检测是否使用 v10/v20 加密
        aes_key = self._get_aes_key()

        decrypted = []
        now_ts = datetime.now().timestamp() * 1_000_000

        for row in rows:
            host = row["host_key"]
            if not any(host.endswith(d) or host == d.lstrip(".") for d in self.TARGET_DOMAINS):
                continue
            if row["has_expires"] and row["expires_utc"] and row["expires_utc"] < now_ts:
                continue

            try:
                enc = row["encrypted_value"]
                if aes_key and enc[:3] in (b"v10", b"v20"):
                    value = _aes_gcm_decrypt(aes_key, enc).decode("utf-8")
                else:
                    value = dpapi_decrypt(enc).decode("utf-8")
                f"{row['name']}={value}".encode("latin-1")
                decrypted.append({"domain": host, "name": row["name"], "value": value})
            except Exception as e:
                logger.debug(f"解密失败 {host}:{row['name']}: {e}")

        return decrypted

    def _write_cookie_file(self, output: str):
        header = (
            "# 韭研公社 Cookie — 自动提取自 Chrome\n"
            f"# 提取时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"# 共 {len(self._decrypted)} 条\n\n"
        )
        with open(output, "w", encoding="utf-8") as f:
            f.write(header)
            f.write("; ".join(f"{c['name']}={c['value']}" for c in self._decrypted))
            f.write("\n")


def quick_extract() -> Optional[str]:
    return ChromeCookieExtractor().extract()
