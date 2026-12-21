from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables / backend/.env."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_name: str = "Legal Document Collaboration Platform"
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001"

    database_url: str = "sqlite:///./storage/vaidh_workspace.db"

    storage_root: str = "./storage"
    encrypted_files_dir: str = "./storage/encrypted_files"
    file_encryption_key: str = ""
    storage_key_file: str = "./storage/master.key"
    max_upload_size_mb: int = 25

    session_ttl_hours: int = 24
    invitation_ttl_hours: int = 48

    sample_data_dir: str = "../sample_data"

    ai_demo_mode: bool = True
    ai_default_service: str = "demo_local"

    seed_default_password: str = "LocalDemo!2026"

    @property
    def cors_origin_list(self) -> List[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def resolve_backend_path(self, raw_path: str) -> Path:
        path = Path(raw_path)
        if path.is_absolute():
            return path
        return (BACKEND_DIR / path).resolve()

    @property
    def storage_root_path(self) -> Path:
        return self.resolve_backend_path(self.storage_root)

    @property
    def encrypted_files_path(self) -> Path:
        return self.resolve_backend_path(self.encrypted_files_dir)

    @property
    def storage_key_path(self) -> Path:
        return self.resolve_backend_path(self.storage_key_file)

    @property
    def sample_data_path(self) -> Path:
        return self.resolve_backend_path(self.sample_data_dir)

    @property
    def resolved_database_url(self) -> str:
        if self.database_url.startswith("sqlite:///./") or self.database_url.startswith("sqlite:///../"):
            rel = self.database_url.replace("sqlite:///", "", 1)
            abs_path = self.resolve_backend_path(rel)
            return f"sqlite:///{abs_path.as_posix()}"
        return self.database_url

    @property
    def is_sqlite(self) -> bool:
        return self.resolved_database_url.startswith("sqlite:")

    def ensure_storage_dirs(self) -> None:
        self.storage_root_path.mkdir(parents=True, exist_ok=True)
        self.encrypted_files_path.mkdir(parents=True, exist_ok=True)
        if self.is_sqlite and self.resolved_database_url.startswith("sqlite:///"):
            db_path = Path(self.resolved_database_url.replace("sqlite:///", "", 1))
            db_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
