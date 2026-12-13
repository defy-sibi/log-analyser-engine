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

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
