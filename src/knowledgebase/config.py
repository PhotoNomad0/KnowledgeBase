from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Settings, overridable via KB_* environment variables or a .env file."""

    model_config = SettingsConfigDict(env_prefix="KB_", env_file=PROJECT_ROOT / ".env", extra="ignore")

    db_path: Path = PROJECT_ROOT / "data" / "kb.sqlite"
    lmstudio_url: str = "http://localhost:1234/v1"
    lmstudio_api_key: str = "lm-studio"
    embedding_model: str = "text-embedding-nomic-embed-text-v1.5"
    chat_model: str = ""  # empty = first loaded non-embedding model
    strip_date: bool = False  # strip a trailing date from notebook folder names on import
    thinking: bool = True  # let reasoning models think before answering (slower)
    chunk_chars: int = 2000
    chunk_overlap: int = 200
    embed_batch: int = 32

    @field_validator("db_path")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        """Expand ~ and make relative paths relative to the project, not the current directory."""
        v = Path(v).expanduser()
        return v if v.is_absolute() else PROJECT_ROOT / v


settings = Settings()
