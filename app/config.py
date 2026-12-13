"""Service settings, loaded once from the environment (and .env when present)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:////data/defy.db"
    upload_dir: Path = Path("/data/uploads")
    max_upload_mb: int = 100
    max_running_jobs: int = 2
    max_queued_jobs: int = 20
    job_timeout_s: int = 180
    job_memory_mb: int = 1536
    result_ttl_days: int = 7
    rate_limit_per_hour: int = 10
    ip_hash_salt: str = Field(min_length=16)
    sample_report_id: str = ""
    log_level: str = "INFO"
    llm_enabled: bool = False
    feedback_enabled: bool = False  # R9: dropped from the PRD user flow, kept switchable
    job_inline: bool = False  # tests only: run jobs in-process
    # Observability (app/observe.py). LOG_DIR defaults to a "logs" folder next to the database.
    log_dir: Path | None = None
    alert_email_to: str = ""  # set this and SMTP_HOST to get an email when something breaks
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    alert_email_from: str = ""

    @property
    def resolved_log_dir(self) -> Path:
        if self.log_dir:
            return self.log_dir
        if self.database_url.startswith("sqlite:///"):
            return Path(self.database_url.removeprefix("sqlite:///")).parent / "logs"
        return Path("logs")

    def obs_config(self):
        from app.observe import AlertConfig, ObsConfig

        alert = None
        if self.alert_email_to and self.smtp_host:
            alert = AlertConfig(to=self.alert_email_to, host=self.smtp_host, port=self.smtp_port,
                                user=self.smtp_user, password=self.smtp_password, sender=self.alert_email_from)
        return ObsConfig(log_dir=str(self.resolved_log_dir), level=self.log_level, alert=alert)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
