"""Encrypted local secret & configuration store (Windows DPAPI + Fernet / optional passphrase).

Avoids storing plaintext API keys in static `.env` files while keeping local Web UI, CLI,
and MCP configuration seamless and git-safe.
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import platform
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

EncryptionMode = Literal["dpapi_fernet", "passphrase_fernet", "local_key_fernet"]

SECRET_FIELD_NAMES = frozenset({"llm_api_key"})

ALLOWED_CONFIG_FIELDS = frozenset(
    {
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "llm_instructor_mode",
        "sandbox_timeout_seconds",
    }
)


class SecretStoreError(RuntimeError):
    """Raised when encrypted settings cannot be decrypted or saved."""


class PassphraseRequiredError(SecretStoreError):
    """Raised when the encrypted store requires a user passphrase to unlock."""


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_available() -> bool:
    return platform.system() == "Windows"


def _dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes bound to the current Windows user via CryptProtectData."""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    blob_in = _DATA_BLOB(len(plaintext), in_buf)
    blob_out = _DATA_BLOB()

    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "SocraticCoderConfig",
        None,
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    ):
        raise SecretStoreError(f"Windows DPAPI CryptProtectData failed: {ctypes.WinError()}")

    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt Windows DPAPI bytes for the current Windows user."""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    blob_in = _DATA_BLOB(len(ciphertext), in_buf)
    blob_out = _DATA_BLOB()

    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    ):
        raise SecretStoreError(f"Windows DPAPI CryptUnprotectData failed: {ctypes.WinError()}")

    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _derive_fernet_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=480_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def mask_secret(value: Optional[str]) -> str:
    """Return a safe masked preview of an API key for UI/CLI display."""
    if not value:
        return "（未配置）"
    trimmed = value.strip()
    if len(trimmed) <= 8:
        return "••••"
    return f"{trimmed[:4]}••••{trimmed[-4:]}"


class EncryptedConfigStore:
    """Stores LLM & runtime settings in an authenticated encrypted file outside static .env."""

    def __init__(self, store_path: Path) -> None:
        self.store_path = store_path.resolve()
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._fallback_key_path = Path.home() / ".socratic_coder" / "master.key"

    def exists(self) -> bool:
        return self.store_path.exists()

    def get_encryption_mode(self) -> Optional[EncryptionMode]:
        if not self.store_path.exists():
            return None
        try:
            envelope = json.loads(self.store_path.read_text(encoding="utf-8"))
            mode = envelope.get("mode")
            if mode in {"dpapi_fernet", "passphrase_fernet", "local_key_fernet"}:
                return mode  # type: ignore[return-value]
        except Exception:
            return None
        return None

    def _get_or_create_fallback_key(self) -> bytes:
        self._fallback_key_path.parent.mkdir(parents=True, exist_ok=True)
        if self._fallback_key_path.exists():
            return self._fallback_key_path.read_bytes().strip()
        key = Fernet.generate_key()
        self._fallback_key_path.write_bytes(key)
        try:
            os.chmod(self._fallback_key_path, 0o600)
        except OSError:
            pass
        return key

    def _atomic_write_json(self, envelope: Dict[str, Any]) -> None:
        payload = json.dumps(envelope, ensure_ascii=False, indent=2)
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.store_path.parent,
                prefix=".secrets.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.store_path)
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    def save(
        self,
        values: Dict[str, Any],
        *,
        passphrase: Optional[str] = None,
    ) -> EncryptionMode:
        """Encrypt and atomically persist configuration values."""
        sanitized: Dict[str, Any] = {}
        for k, v in values.items():
            key = k.lower()
            if key not in ALLOWED_CONFIG_FIELDS:
                continue
            if v is None or v == "":
                continue
            sanitized[key] = str(v) if isinstance(v, Path) else v

        plaintext = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")

        if passphrase:
            salt = os.urandom(16)
            fernet_key = _derive_fernet_key(passphrase, salt)
            token = Fernet(fernet_key).encrypt(plaintext).decode("ascii")
            envelope: Dict[str, Any] = {
                "version": 1,
                "mode": "passphrase_fernet",
                "kdf": "pbkdf2_sha256_480k",
                "salt": base64.b64encode(salt).decode("ascii"),
                "ciphertext": token,
            }
            self._atomic_write_json(envelope)
            return "passphrase_fernet"

        if _dpapi_available():
            fernet_key = Fernet.generate_key()
            token = Fernet(fernet_key).encrypt(plaintext).decode("ascii")
            wrapped_key = _dpapi_protect(fernet_key)
            envelope = {
                "version": 1,
                "mode": "dpapi_fernet",
                "wrapped_key": base64.b64encode(wrapped_key).decode("ascii"),
                "ciphertext": token,
            }
            self._atomic_write_json(envelope)
            return "dpapi_fernet"

        fernet_key = self._get_or_create_fallback_key()
        token = Fernet(fernet_key).encrypt(plaintext).decode("ascii")
        envelope = {
            "version": 1,
            "mode": "local_key_fernet",
            "ciphertext": token,
        }
        self._atomic_write_json(envelope)
        return "local_key_fernet"

    def load(self, *, passphrase: Optional[str] = None) -> Dict[str, Any]:
        """Decrypt and return stored configuration dict (empty dict if store does not exist)."""
        if not self.store_path.exists():
            return {}

        envelope = json.loads(self.store_path.read_text(encoding="utf-8"))
        mode = envelope.get("mode")
        ciphertext = str(envelope.get("ciphertext", "")).encode("ascii")

        if mode == "passphrase_fernet":
            effective_pass = passphrase or os.environ.get("SOCRATIC_PASSPHRASE")
            if not effective_pass:
                raise PassphraseRequiredError(
                    "加密配置受自定义口令保护，请在界面输入口令或设置环境变量 SOCRATIC_PASSPHRASE。"
                )
            salt = base64.b64decode(envelope["salt"])
            fernet_key = _derive_fernet_key(effective_pass, salt)
        elif mode == "dpapi_fernet":
            wrapped_key = base64.b64decode(envelope["wrapped_key"])
            fernet_key = _dpapi_unprotect(wrapped_key)
        elif mode == "local_key_fernet":
            fernet_key = self._get_or_create_fallback_key()
        else:
            raise SecretStoreError(f"不支持的加密存储模式: {mode!r}")

        try:
            raw = Fernet(fernet_key).decrypt(ciphertext)
        except InvalidToken as exc:
            raise SecretStoreError("解密本地配置失败（口令错误或文件已损坏）。") from exc

        data = json.loads(raw.decode("utf-8"))
        return {k: v for k, v in data.items() if k in ALLOWED_CONFIG_FIELDS}

    def update(
        self,
        updates: Dict[str, Any],
        *,
        passphrase: Optional[str] = None,
        clear_fields: Optional[set[str]] = None,
    ) -> EncryptionMode:
        """Merge updates into existing encrypted store and re-encrypt atomically."""
        current: Dict[str, Any] = {}
        if self.exists():
            try:
                current = self.load(passphrase=passphrase)
            except PassphraseRequiredError:
                raise
            except SecretStoreError:
                current = {}

        for field in clear_fields or set():
            current.pop(field.lower(), None)

        for k, v in updates.items():
            key = k.lower()
            if key not in ALLOWED_CONFIG_FIELDS:
                continue
            if v is None or v == "":
                continue
            current[key] = v

        return self.save(current, passphrase=passphrase)

    def clear(self) -> bool:
        """Delete the encrypted config file."""
        if self.store_path.exists():
            self.store_path.unlink()
            return True
        return False


def parse_dotenv_file(env_path: Path) -> Dict[str, str]:
    """Parse a legacy .env file for one-time migration into EncryptedConfigStore."""
    parsed: Dict[str, str] = {}
    if not env_path.exists():
        return parsed
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key in ALLOWED_CONFIG_FIELDS and val:
            parsed[key] = val
    return parsed
