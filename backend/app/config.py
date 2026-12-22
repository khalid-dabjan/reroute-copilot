from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repo-root .env is used when running on the host. In Docker, Compose passes
# environment variables instead and this file does not exist inside the image.
_REPO_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+asyncpg://reroute:reroute_local_only@localhost:5432/reroute"
    log_level: str = "INFO"
    # Not used until M5. Optional so the skeleton runs without a key.
    anthropic_api_key: SecretStr | None = None
    db_connect_timeout_seconds: float = 3.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
