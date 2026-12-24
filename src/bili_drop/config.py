"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Server & storage
    public_base_url: str = Field(default="http://localhost:8000")
    data_dir: Path = Field(default=Path("./data"))
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000)

    # Admin auth & alerts
    admin_password: str = Field(default="")
    admin_email: str = Field(default="")

    # LLM (DeepSeek default — single key for deepseek-flash + deepseek/asr)
    llm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("LLM_API_KEY", "DEEPSEEK_API_KEY"),
    )
    llm_base_url: str = Field(default="https://api.deepseek.com")
    llm_deep_model: str = Field(default="deepseek-flash")
    llm_deep_thinking: bool = Field(default=True)
    llm_brief_model: str = Field(default="deepseek-flash")
    llm_brief_thinking: bool = Field(default=False)
    llm_timeout_seconds: float = Field(default=180.0)

    # Built-in DeepSeek Agent Harness settings (ported from deepseek-ai/deepseek-harness)
    report_mode: str = Field(default="harness")  # "harness" | "legacy"
    agent_max_steps: int = Field(default=6)
    agent_thinking: bool = Field(default=True)
    agent_max_tokens: int = Field(default=16384)
    agent_web_search_enabled: bool = Field(default=True)
    agent_max_web_searches: int = Field(default=2)

    # Optional VLM override (if blank, Pass 1 sends images directly to llm_deep_model)
    vlm_api_key: str = Field(default="")
    vlm_base_url: str = Field(default="")
    vlm_model: str = Field(default="")

    # Optional low-cost AI image-gen hook (disabled by default; server-side 0-cost PNG diagrams always run)
    image_gen_api_key: str = Field(default="")
    image_gen_base_url: str = Field(default="")
    image_gen_model: str = Field(default="")

    # ASR fallback for subtitle-less videos
    asr_dialect: str = Field(default="deepseek")  # "deepseek" | "openai"
    asr_api_key: str = Field(default="")
    asr_base_url: str = Field(default="https://api.deepseek.com")
    asr_model: str = Field(default="asr")
    asr_max_audio_minutes: float = Field(default=90.0)
    asr_timeout_seconds: float = Field(default=120.0)

    # SMTP delivery (QQ Mail alt account by default)
    smtp_host: str = Field(default="smtp.qq.com")
    smtp_port: int = Field(default=465)
    smtp_use_ssl: bool = Field(default=True)
    smtp_user: str = Field(default="")
    smtp_password: str = Field(default="")
    smtp_from_email: str = Field(default="")
    smtp_from_name: str = Field(default="BiliDrop 哔哩投递箱")
    max_email_bytes: int = Field(default=18_000_000)  # Safe ceiling under Gmail 25MB

    # Extraction, caching & NAS guardrails
    cache_ttl_days: int = Field(default=7)
    low_balance_threshold_cny: float = Field(default=20.0)
    max_video_duration_minutes: int = Field(default=180)  # 0 = unlimited
    max_active_tasks_per_member: int = Field(default=2)   # 0 = unlimited
    project_repo_url: str = Field(default="")             # Optional open-source repo URL for email/card footer
    ios_shortcut_url: str = Field(default="")             # Optional default iOS shortcut link override
    max_comment_pages: int = Field(default=5)
    max_comments: int = Field(default=120)
    max_subreply_roots: int = Field(default=25)
    max_subreplies_per_root: int = Field(default=10)
    max_keyframes: int = Field(default=8)
    max_source_chars: int = Field(default=40000)
    max_retries: int = Field(default=2)
    worker_poll_seconds: float = Field(default=2.0)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bili_drop.db"

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def transcripts_dir(self) -> Path:
        return self.data_dir / "transcripts"

    @property
    def bili_session_path(self) -> Path:
        return self.secrets_dir / "bili_session.json"

    @property
    def effective_asr_api_key(self) -> str:
        return (self.asr_api_key or self.llm_api_key).strip()

    @property
    def effective_smtp_from_email(self) -> str:
        return (self.smtp_from_email or self.smtp_user).strip()

    @property
    def normalized_public_base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.secrets_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)

    def secret_values(self) -> list[str]:
        """Collect configured secret strings for log/error redaction."""
        vals = [
            self.llm_api_key,
            self.vlm_api_key,
            self.image_gen_api_key,
            self.asr_api_key,
            self.smtp_password,
            self.admin_password,
        ]
        return [v for v in vals if v and len(v) >= 6]


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
        _settings.ensure_dirs()
    return _settings


def set_settings(settings: Settings) -> None:
    global _settings
    settings.ensure_dirs()
    _settings = settings
