from pathlib import Path
from typing import List, Optional, Union
from urllib.parse import quote_plus
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Root of backend directory
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    # API
    API_V1_STR: str = "/api/v1"
    PROJECT_NAME: str = "FaceGate AI"
    ENVIRONMENT: str = "development"
    DEBUG: Union[bool, str] = False
    METRICS_PUBLIC: bool = False
    ALLOW_SIMULATION_RECOGNITION: bool = False
    COOKIE_SECURE: Optional[bool] = None

    @field_validator("DEBUG", mode="before")
    @classmethod
    def parse_debug(cls, v):
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.lower() in ("true", "1", "yes", "on")
        return bool(v)

    @property
    def is_production(self) -> bool:
        return (self.ENVIRONMENT or "").strip().lower() in ("production", "prod", "staging")

    @property
    def cookie_secure_flag(self) -> bool:
        if self.COOKIE_SECURE is not None:
            return bool(self.COOKIE_SECURE)
        return self.is_production

    def validate_runtime_security(self) -> List[str]:
        """Return security warnings when default secrets are active."""
        warnings: List[str] = []
        if self.SECRET_KEY == "facegate-ai-super-secret-key-production-2026":
            warnings.append("SECRET_KEY is using the default fallback value; override via environment variable.")
        if self.INTERNAL_SERVICE_KEY == "facegate-internal-secret-key":
            warnings.append("INTERNAL_SERVICE_KEY is using the default fallback value; override via environment variable.")
        if not self.BIOMETRIC_INTEGRITY_KEY:
            warnings.append("BIOMETRIC_INTEGRITY_KEY is unset; falling back to SECRET_KEY for profile HMAC.")
        elif self.BIOMETRIC_INTEGRITY_KEY == self.SECRET_KEY:
            warnings.append("BIOMETRIC_INTEGRITY_KEY matches SECRET_KEY; use a dedicated biometric key for independent JWT rotation.")
        if self.DB_PASSWORD == "postgres" and not self.DATABASE_URL:
            warnings.append("DB_PASSWORD is using the default fallback value.")
        return warnings

    def enforce_runtime_security(self) -> List[str]:
        """Log warnings in dev and fail fast in production/staging if default critical secrets remain active."""
        warnings = self.validate_runtime_security()
        if self.is_production:
            fatal: List[str] = []
            if self.SECRET_KEY == "facegate-ai-super-secret-key-production-2026" or len(self.SECRET_KEY or "") < 24:
                fatal.append("SECRET_KEY must be overridden with a strong >=24 char secret in production/staging.")
            if self.INTERNAL_SERVICE_KEY == "facegate-internal-secret-key" or len(self.INTERNAL_SERVICE_KEY or "") < 16:
                fatal.append("INTERNAL_SERVICE_KEY must be overridden in production/staging.")
            if self.DB_PASSWORD == "postgres" and not self.DATABASE_URL:
                fatal.append("DB_PASSWORD or DATABASE_URL must be overridden in production/staging.")
            if fatal:
                raise RuntimeError("Fatal production security misconfiguration: " + " | ".join(fatal))
        return warnings

    # Security
    SECRET_KEY: str = "facegate-ai-super-secret-key-production-2026"
    BIOMETRIC_INTEGRITY_KEY: Optional[str] = None
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "facegate_ai"
    DB_USER: str = "postgres"
    DB_PASSWORD: str = "postgres"
    DATABASE_URL: Optional[str] = None

    # Redis
    REDIS_URL: str = "redis://localhost:6379"

    # AI Service
    AI_SERVICE_URL: str = "http://localhost:8001"
    INTERNAL_SERVICE_KEY: str = "facegate-internal-secret-key"

    # Device Service
    DEVICE_SERVICE_URL: str = "http://localhost:8002"

    # CORS
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
    ]

    # Face Recognition
    FACE_RECOGNITION_THRESHOLD: float = 0.6
    MAX_FACE_ENROLLMENT: int = 10

    # Alerting & Multi-channel Notifications (Phase 2)
    TELEGRAM_BOT_TOKEN: Optional[str] = None
    TELEGRAM_CHAT_ID: Optional[str] = None
    ALERT_WEBHOOK_URL: Optional[str] = None
    WATCHDOG_INTERVAL_SECONDS: int = 15

    # Enterprise Governance & Retention (Phase 4)
    SNAPSHOT_RETENTION_DAYS: int = 30
    S3_ENDPOINT_URL: Optional[str] = None
    S3_BUCKET_NAME: str = "facegate-evidence"

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE) if ENV_FILE.exists() else ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    def get_database_url(self) -> str:
        """
        Return an RFC-compliant SQLAlchemy PostgreSQL connection string.
        Ensures password special characters like '@' are safely escaped.
        """
        if self.DATABASE_URL:
            return self.DATABASE_URL
        safe_password = quote_plus(self.DB_PASSWORD)
        return (
            f"postgresql://{self.DB_USER}:{safe_password}@"
            f"{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )


settings = Settings()
