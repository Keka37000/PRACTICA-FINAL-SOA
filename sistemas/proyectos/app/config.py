from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "proyectos"
    host: str = "0.0.0.0"
    proyectos_port: int = Field(default=8001, alias="PROYECTOS_PORT")

    # Persistencia JSON propia
    data_file: str = Field(default="data/proyectos.json", alias="DATA_FILE")

    # Direcciones de servicios vecinos (sistemas/proyectos/README.md)
    antiplagio_url: str = Field(default="http://simulador:8006", alias="ANTIPLAGIO_URL")
    asignaciones_url: str = Field(default="http://asignaciones:8002", alias="ASIGNACIONES_URL")
    esb_url: str = Field(default="http://esb:8090", alias="ESB_URL")
    idp_url: str = Field(default="http://idp:8000", alias="IDP_URL")
    self_url: str = Field(default="http://proyectos:8001", alias="SELF_URL")

    # Seguridad JWT RS256
    jwt_public_key_pem: Optional[str] = Field(default=None, alias="JWT_PUBLIC_KEY_PEM")
    jwt_public_key_path: str = Field(default="certs/idp_public.pem", alias="JWT_PUBLIC_KEY_PATH")
    jwt_issuer: str = Field(default="idp-plataforma-proyectos", alias="JWT_ISSUER")
    jwt_audience: str = Field(default="plataforma-proyectos", alias="JWT_AUDIENCE")

    # Seguridad HMAC (webhooks, bus ESB y llamadas internas)
    webhook_secret: str = Field(default="lab-webhook-secret-change-me", alias="WEBHOOK_SECRET")
    hmac_secret: str = Field(default="lab-esb-hmac-secret-change-me", alias="HMAC_SECRET")
    internal_hmac_secret: str = Field(
        default="lab-internal-secret-change-me", alias="INTERNAL_HMAC_SECRET"
    )
    hmac_tolerance_seconds: int = Field(default=300, alias="HMAC_TOLERANCE_SECONDS")
    require_internal_hmac: bool = Field(default=True, alias="REQUIRE_INTERNAL_HMAC")

    # Resiliencia HTTP
    http_timeout_seconds: float = Field(default=2.0, alias="HTTP_TIMEOUT_SECONDS")
    http_max_retries: int = Field(default=3, alias="HTTP_MAX_RETRIES")
    http_backoff_base_seconds: float = Field(default=0.25, alias="HTTP_BACKOFF_BASE_SECONDS")
    cb_failure_threshold: int = Field(default=3, alias="CB_FAILURE_THRESHOLD")
    cb_recovery_timeout_seconds: float = Field(default=15.0, alias="CB_RECOVERY_TIMEOUT_SECONDS")

    # Sincronización al arrancar
    sync_assignments_on_startup: bool = Field(default=False, alias="SYNC_ASSIGNMENTS_ON_STARTUP")

    # Modo demo
    demo_mode: bool = Field(default=False, alias="DEMO_MODE")

    def resolve_local_public_key(self) -> Optional[str]:
        if self.jwt_public_key_pem:
            return self.jwt_public_key_pem
        path = Path(self.jwt_public_key_path)
        if path.exists():
            return path.read_text(encoding="utf-8")
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
