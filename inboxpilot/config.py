"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

from .retry import RetryPolicy

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent / "web"

load_dotenv(BASE_DIR / ".env", override=False)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _resolve_path(value: str | Path, base: Path = BASE_DIR) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


@dataclass(slots=True)
class Settings:
    """Runtime settings for one InboxPilot instance."""

    data_dir: Path = field(default_factory=lambda: _resolve_path("data"))
    owner_name: str = "Soujanya"
    owner_email: str = "soujanya@example.com"
    timezone: str = "Asia/Kolkata"

    workspace_mode: Literal["demo", "google"] = "demo"
    workspace_transport: Literal["mcp", "rest"] = "mcp"

    llm_provider: Literal["auto", "heuristic", "openai"] = "auto"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0

    # Shared retry/backoff policy for LLM, Gmail/Calendar, and MCP API calls.
    api_retry_attempts: int = 3
    api_retry_base_delay: float = 0.5
    api_retry_max_delay: float = 8.0
    api_retry_jitter: float = 0.15

    digest_hour: int = 8
    digest_minute: int = 0
    digest_window_hours: int = 24
    scheduler_enabled: bool = True

    host: str = "127.0.0.1"
    port: int = 8000

    google_credentials_file: Path = field(default_factory=lambda: _resolve_path("data/credentials.json"))
    google_token_file: Path = field(default_factory=lambda: _resolve_path("data/token.json"))
    # Secrets can come from the environment instead of files. The token JSON
    # is an authorized-user JSON document (access_token/refresh_token/client).
    google_credentials_json: str = ""
    google_oauth_token_json: str = ""
    google_calendar_id: str = "primary"
    gmail_label_prefix: str = "InboxPilot"
    gmail_fetch_limit: int = 50

    mcp_config_path: Path = field(default_factory=lambda: BASE_DIR / "config" / "mcp_servers.json")
    max_body_chars: int = 12000

    @classmethod
    def from_env(cls) -> "Settings":
        mode = os.getenv("WORKSPACE_MODE", "demo").strip().lower()
        transport = os.getenv("WORKSPACE_TRANSPORT", "mcp").strip().lower()
        provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()
        data_dir = _resolve_path(os.getenv("INBOXPILOT_DATA_DIR", "data"))

        credentials = os.getenv("GOOGLE_CREDENTIALS_FILE", "data/credentials.json")
        token = os.getenv("GOOGLE_TOKEN_FILE", "data/token.json")
        if not Path(credentials).is_absolute():
            credentials = str(_resolve_path(credentials))
        if not Path(token).is_absolute():
            token = str(_resolve_path(token))

        return cls(
            data_dir=data_dir,
            owner_name=os.getenv("OWNER_NAME", "Soujanya").strip() or "Soujanya",
            owner_email=os.getenv("OWNER_EMAIL", "soujanya@example.com").strip(),
            timezone=os.getenv("TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata",
            workspace_mode=mode if mode in {"demo", "google"} else "demo",
            workspace_transport=transport if transport in {"mcp", "rest"} else "mcp",
            llm_provider=provider if provider in {"auto", "heuristic", "openai"} else "auto",
            llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
            llm_base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip(),
            llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
            llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", 30.0),
            api_retry_attempts=max(1, min(10, _env_int("API_RETRY_ATTEMPTS", 3))),
            api_retry_base_delay=max(0.0, _env_float("API_RETRY_BASE_DELAY", 0.5)),
            api_retry_max_delay=max(0.0, _env_float("API_RETRY_MAX_DELAY", 8.0)),
            api_retry_jitter=max(0.0, min(1.0, _env_float("API_RETRY_JITTER", 0.15))),
            digest_hour=max(0, min(23, _env_int("DIGEST_HOUR", 8))),
            digest_minute=max(0, min(59, _env_int("DIGEST_MINUTE", 0))),
            digest_window_hours=max(1, _env_int("DIGEST_WINDOW_HOURS", 24)),
            scheduler_enabled=_env_bool("SCHEDULER_ENABLED", True),
            host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("PORT", 8000),
            google_credentials_file=_resolve_path(credentials),
            google_token_file=_resolve_path(token),
            google_credentials_json=os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip(),
            google_oauth_token_json=os.getenv("GOOGLE_OAUTH_TOKEN_JSON", "").strip(),
            google_calendar_id=os.getenv("GOOGLE_CALENDAR_ID", "primary").strip() or "primary",
            gmail_label_prefix=os.getenv("GMAIL_LABEL_PREFIX", "InboxPilot").strip(),
            gmail_fetch_limit=max(1, min(500, _env_int("GMAIL_FETCH_LIMIT", 50))),
        )

    @property
    def resolved_llm_provider(self) -> Literal["heuristic", "openai"]:
        if self.llm_provider == "openai":
            return "openai"
        if self.llm_provider == "auto" and self.llm_api_key:
            return "openai"
        return "heuristic"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "inboxpilot.db"

    @property
    def retry_policy(self) -> RetryPolicy:
        return RetryPolicy(
            attempts=self.api_retry_attempts,
            base_delay=self.api_retry_base_delay,
            max_delay=self.api_retry_max_delay,
            jitter=self.api_retry_jitter,
        )

    @property
    def decision_log_path(self) -> Path:
        return self.data_dir / "logs" / "decisions.jsonl"

    @property
    def demo_workspace_path(self) -> Path:
        return self.data_dir / "demo_workspace.json"

    @property
    def is_demo(self) -> bool:
        return self.workspace_mode == "demo"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.google_credentials_file.parent.mkdir(parents=True, exist_ok=True)
        self.google_token_file.parent.mkdir(parents=True, exist_ok=True)

    def with_overrides(self, **changes: object) -> "Settings":
        return replace(self, **changes)
