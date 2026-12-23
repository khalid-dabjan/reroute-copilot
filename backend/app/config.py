from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repo-root .env is used when running on the host. In Docker, Compose passes
# environment variables instead and this file does not exist inside the image.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_REPO_ENV_FILE = _REPO_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_REPO_ENV_FILE, env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+asyncpg://reroute:reroute_local_only@localhost:5432/reroute"
    log_level: str = "INFO"
    # Optional: everything except starting an agent run works without a key.
    anthropic_api_key: SecretStr | None = None
    db_connect_timeout_seconds: float = 3.0

    # MCP server (python -m mcp_server). Compose runs it on an internal network only.
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8001
    # Host headers the server answers to; each also matches with any port.
    mcp_allowed_hosts: list[str] = ["localhost", "127.0.0.1", "mcp"]
    mcp_allowed_origins: list[str] = []

    # The agent. The simple model reads notes and explains routine bookings.
    llm_model_simple: str = "claude-haiku-5-5"
    llm_model_unusual: str = "claude-opus-5-6"
    llm_budget_usd: Decimal = Decimal("2.00")  # per run
    llm_concurrency: int = 5
    llm_timeout_seconds: float = 90.0
    llm_max_retries: int = 2
    mcp_url: str = "http://localhost:8001/mcp"

    # Policy search. Compose mounts the repo's policies/ folder at /policies.
    policies_dir: Path = _REPO_ROOT / "policies"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Model files are downloaded here once. Compose keeps them in a named volume.
    embedding_cache_dir: Path = Path.home() / ".cache" / "fastembed"


@lru_cache
def get_settings() -> Settings:
    return Settings()
