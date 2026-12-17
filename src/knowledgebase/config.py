"""Settings: defaults < KB_* environment variables / .env < per-machine config file < command-line options.

The config file holds choices made interactively (``kb config set``, ``/think``, ``/model``,
``/url`` in ``kb chat``), so they persist between runs. It is per machine on purpose: each PC can
point at a different LM Studio server.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from pydantic import field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Settings that may be stored in the config file (short alias -> field name)
CONFIG_KEYS = {
    "url": "lmstudio_url",
    "embedding_url": "embedding_url",
    "api_key": "lmstudio_api_key",
    "model": "chat_model",
    "embedding_model": "embedding_model",
    "thinking": "thinking",
}


def config_path() -> Path:
    """Per-machine config file: $KB_CONFIG, else ~/.config/knowledgebase/config.json
    (%APPDATA%\\knowledgebase\\config.json on Windows)."""
    if p := os.environ.get("KB_CONFIG"):
        return Path(p).expanduser()
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "knowledgebase" / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "knowledgebase" / "config.json"


def load_user_config() -> dict[str, Any]:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in CONFIG_KEYS.values()} if isinstance(data, dict) else {}


def save_user_config(**changes: Any) -> Path:
    """Merge ``changes`` (field names) into the config file; a value of None removes the key."""
    data = load_user_config()
    for k, v in changes.items():
        if k not in CONFIG_KEYS.values():
            raise KeyError(k)
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def normalize_url(url: str) -> str:
    """Accept 'host', 'host:port', 'http://host:port' or a full .../v1 URL; return http://host:port/v1."""
    url = url.strip().rstrip("/")
    if not url:
        return url
    if not re.match(r"^https?://", url):
        url = "http://" + url
    scheme, rest = url.split("://", 1)
    host, _, path = rest.partition("/")
    if scheme == "http" and ":" not in host.rsplit("]", 1)[-1]:  # no port given (IPv6-safe); LM Studio's default
        host += ":1234"
    return f"{scheme}://{host}/{path or 'v1'}"


class _UserConfigSource(PydanticBaseSettingsSource):
    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return load_user_config().get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return load_user_config()


class Settings(BaseSettings):
    """Settings, overridable via KB_* environment variables, a .env file and the config file."""

    model_config = SettingsConfigDict(env_prefix="KB_", env_file=PROJECT_ROOT / ".env", extra="ignore")

    db_path: Path = PROJECT_ROOT / "data" / "kb.sqlite"
    lmstudio_url: str = "http://localhost:1234/v1"  # LM Studio server; may be another PC on the network
    embedding_url: str = ""  # server for embeddings; empty = same as lmstudio_url
    lmstudio_api_key: str = "lm-studio"
    embedding_model: str = "text-embedding-nomic-embed-text-v1.5"
    chat_model: str = ""  # empty = first loaded non-embedding model
    strip_date: bool = False  # strip a trailing date from notebook folder names on import
    thinking: bool = True  # let reasoning models think before answering (slower)
    chunk_chars: int = 2000
    chunk_overlap: int = 200
    embed_batch: int = 32

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        # the config file beats env/.env so choices saved from `kb chat` / `kb config` stick
        return init_settings, _UserConfigSource(settings_cls), env_settings, dotenv_settings, file_secret_settings

    @field_validator("db_path")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        """Expand ~ and make relative paths relative to the project, not the current directory."""
        v = Path(v).expanduser()
        return v if v.is_absolute() else PROJECT_ROOT / v

    @field_validator("lmstudio_url", "embedding_url")
    @classmethod
    def _url(cls, v: str) -> str:
        return normalize_url(v)

    @property
    def embeddings_url(self) -> str:
        return self.embedding_url or self.lmstudio_url

    def with_changes(self, **changes: Any) -> "Settings":
        """A copy with some fields changed (URLs normalized)."""
        for k in ("lmstudio_url", "embedding_url"):
            if changes.get(k):
                changes[k] = normalize_url(changes[k])
        return self.model_copy(update=changes)


settings = Settings()
