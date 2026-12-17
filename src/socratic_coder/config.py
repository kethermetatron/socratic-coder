"""Application configuration backed by EncryptedConfigStore + process env vars (no static .env)."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from socratic_coder.secret_store import (
    EncryptedConfigStore,
    EncryptionMode,
    PassphraseRequiredError,
    SecretStoreError,
)

logger = logging.getLogger(__name__)


def detect_home_dir() -> Path:
    """Resolve app home directory cleanly across source checkouts and portable bundles."""
    env_home = os.environ.get("SOCRATIC_HOME")
    if env_home and env_home.strip():
        return Path(env_home.strip()).resolve()

    here = Path(__file__).resolve()
    if len(here.parents) > 2 and (here.parents[2] / "pyproject.toml").exists():
        return here.parents[2]
    if len(here.parents) > 4 and (here.parents[4] / "Start-Socratic.bat").exists():
        return here.parents[4]
    return Path.cwd().resolve()


PROJECT_ROOT = detect_home_dir()


def resolve_data_dir(raw_data_dir: Optional[str | Path] = None) -> Path:
    """Resolve DATA_DIR anchored to project home for MCP / CLI / Web UI CWD stability."""
    val = raw_data_dir or os.environ.get("DATA_DIR") or "./data"
    path = Path(val)
    if not path.is_absolute():
        return (detect_home_dir() / path).resolve()
    return path.resolve()


def get_secret_store(data_dir: Optional[str | Path] = None) -> EncryptedConfigStore:
    """Return the EncryptedConfigStore anchored under DATA_DIR/secrets.enc.json."""
    return EncryptedConfigStore(resolve_data_dir(data_dir) / "secrets.enc.json")


class Settings(BaseSettings):
    """Runtime settings for Socratic Coder (never reads plaintext static .env files)."""

    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        populate_by_name=True,
    )

    llm_base_url: str = Field(
        default="https://api.deepseek.com/v1",
        alias="LLM_BASE_URL",
        description="OpenAI-compatible API base URL",
    )
    llm_api_key: str = Field(
        default="",
        alias="LLM_API_KEY",
        description="API key for the OpenAI-compatible endpoint",
    )
    llm_model: str = Field(
        default="deepseek-chat",
        alias="LLM_MODEL",
        description="Model identifier",
    )
    llm_instructor_mode: Literal["md_json", "json", "tools"] = Field(
        default="md_json",
        alias="LLM_INSTRUCTOR_MODE",
        description="Structured output mode used by instructor",
    )
    sandbox_timeout_seconds: int = Field(
        default=3,
        ge=1,
        le=30,
        alias="SANDBOX_TIMEOUT_SECONDS",
        description="Maximum execution time for user code subprocess in seconds",
    )
    data_dir: str = Field(
        default="./data",
        alias="DATA_DIR",
        description="Directory containing problems.json, sessions/, and secrets.enc.json",
    )

    @property
    def resolved_data_dir(self) -> Path:
        return resolve_data_dir(self.data_dir)

    @property
    def problems_path(self) -> Path:
        return self.resolved_data_dir / "problems.json"

    @property
    def imported_problems_path(self) -> Path:
        return self.resolved_data_dir / "imported_problems.json"

    @property
    def sessions_dir(self) -> Path:
        return self.resolved_data_dir / "sessions"

    @property
    def secret_store_path(self) -> Path:
        return self.resolved_data_dir / "secrets.enc.json"


def _load_encrypted_overrides(
    data_dir: Optional[str | Path] = None,
    *,
    passphrase: Optional[str] = None,
) -> Dict[str, Any]:
    """Load encrypted config values; explicit process env vars always take precedence."""
    store = get_secret_store(data_dir)
    if not store.exists():
        return {}
    try:
        stored = store.load(passphrase=passphrase)
    except PassphraseRequiredError:
        logger.info("Encrypted config store requires passphrase unlock.")
        return {}
    except SecretStoreError as exc:
        logger.warning("Could not decrypt local config store: %s", exc)
        return {}

    merged: Dict[str, Any] = {}
    for field_name, value in stored.items():
        env_key = field_name.upper()
        if os.environ.get(env_key):
            continue
        merged[field_name] = value
    return merged


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings hydrated from EncryptedConfigStore + process env vars."""
    encrypted = _load_encrypted_overrides()
    return Settings(**encrypted)


def reload_settings(
    *,
    passphrase: Optional[str] = None,
    **overrides: object,
) -> Settings:
    """Clear cache and reload Settings from EncryptedConfigStore + overrides."""
    get_settings.cache_clear()
    target_data_dir = overrides.get("DATA_DIR") or overrides.get("data_dir")
    encrypted = _load_encrypted_overrides(
        target_data_dir if isinstance(target_data_dir, (str, Path)) else None,
        passphrase=passphrase,
    )
    combined: Dict[str, Any] = {**encrypted, **overrides}
    return Settings(**combined)


def save_encrypted_settings(
    updates: Dict[str, Any],
    *,
    passphrase: Optional[str] = None,
    clear_fields: Optional[set[str]] = None,
    data_dir: Optional[str | Path] = None,
) -> tuple[Settings, EncryptionMode]:
    """Persist settings into EncryptedConfigStore and immediately refresh runtime Settings."""
    store = get_secret_store(data_dir)
    mode = store.update(updates, passphrase=passphrase, clear_fields=clear_fields)
    if passphrase:
        os.environ["SOCRATIC_PASSPHRASE"] = passphrase
    settings = reload_settings(passphrase=passphrase)
    return settings, mode
