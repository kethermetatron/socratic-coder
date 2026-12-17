"""Security tests for EncryptedConfigStore (DPAPI / PBKDF2-Fernet) and API key leak prevention."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from socratic_coder.config import PROJECT_ROOT, reload_settings, save_encrypted_settings
from socratic_coder.sandbox import LocalSubprocessSandbox
from socratic_coder.schemas import ProblemSpec, TestCase
from socratic_coder.secret_store import (
    EncryptedConfigStore,
    PassphraseRequiredError,
    SecretStoreError,
    mask_secret,
)


def test_encrypted_store_dpapi_or_local_roundtrip_and_no_plaintext_on_disk(tmp_path: Path) -> None:
    store = EncryptedConfigStore(tmp_path / "secrets.enc.json")
    secret_key = "sk-super-secret-socratic-test-key-987654"
    mode = store.save(
        {
            "llm_base_url": "https://api.deepseek.com/v1",
            "llm_api_key": secret_key,
            "llm_model": "deepseek-chat",
        }
    )
    assert mode in {"dpapi_fernet", "local_key_fernet"}

    raw_file = store.store_path.read_text(encoding="utf-8")
    assert secret_key not in raw_file
    assert "deepseek-chat" not in raw_file

    loaded = store.load()
    assert loaded["llm_api_key"] == secret_key
    assert loaded["llm_model"] == "deepseek-chat"


def test_encrypted_store_passphrase_protection(tmp_path: Path) -> None:
    store = EncryptedConfigStore(tmp_path / "secrets.enc.json")
    secret_key = "sk-passphrase-protected-key-123456"
    mode = store.save({"llm_api_key": secret_key}, passphrase="my-strong-passphrase")
    assert mode == "passphrase_fernet"

    raw_file = store.store_path.read_text(encoding="utf-8")
    assert secret_key not in raw_file

    with pytest.raises(PassphraseRequiredError):
        store.load()

    with pytest.raises(SecretStoreError):
        store.load(passphrase="wrong-passphrase")

    loaded = store.load(passphrase="my-strong-passphrase")
    assert loaded["llm_api_key"] == secret_key


def test_mask_secret_redacts_keys() -> None:
    assert mask_secret("") == "（未配置）"
    assert mask_secret("short") == "••••"
    masked = mask_secret("sk-1234567890abcdef")
    assert masked == "sk-1••••cdef"
    assert "567890" not in masked


def test_save_encrypted_settings_hydrates_config_without_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    saved_cfg, _ = save_encrypted_settings(
        {"llm_api_key": "sk-hydrated-key-abcdef", "llm_model": "qwen-plus"},
        data_dir=tmp_path,
    )
    assert saved_cfg.llm_api_key == "sk-hydrated-key-abcdef"

    reloaded = reload_settings(DATA_DIR=str(tmp_path))
    assert reloaded.llm_api_key == "sk-hydrated-key-abcdef"
    assert reloaded.llm_model == "qwen-plus"


def test_sandbox_subprocess_never_receives_llm_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify minimal subprocess env strips LLM_API_KEY even when present in parent process."""
    monkeypatch.setenv("LLM_API_KEY", "sk-must-never-leak-into-sandbox")
    sandbox = LocalSubprocessSandbox(timeout_seconds=2)
    env = sandbox._build_minimal_env(PROJECT_ROOT)
    assert "LLM_API_KEY" not in env
    assert all("sk-must-never-leak" not in v for v in env.values())
