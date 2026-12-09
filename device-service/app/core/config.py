"""Configuration for FaceGate AI Device Service."""
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class DeviceSettings(BaseSettings):
    SERVICE_NAME: str = "FaceGate AI Device Service"
    DEVICE_MODE: str = "SIMULATION"  # SIMULATION | MQTT | HTTP_RELAY
    FAIL_SAFE_ON_DISCONNECT: bool = True

    BACKEND_URL: str = "http://localhost:8000"
    INTERNAL_SERVICE_KEY: str = "facegate-internal-secret-key"
    ALLOWED_ORIGINS: list[str] = ["http://localhost:8000", "http://127.0.0.1:8000", "http://backend:8000"]

    MQTT_BROKER_HOST: Optional[str] = None
    MQTT_BROKER_PORT: int = 1883
    MQTT_TOPIC_PREFIX: str = "facegate/doors"
    MQTT_USERNAME: Optional[str] = None
    MQTT_PASSWORD: Optional[str] = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


device_settings = DeviceSettings()
