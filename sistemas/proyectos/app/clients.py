import logging
from typing import Any

import httpx

from .config import Settings
from .observability import get_correlation_id
from .resilience import CircuitBreaker, CircuitBreakerOpenError, call_with_resilience

logger = logging.getLogger("proyectos")


class AntiplagioClient:
    """Cliente HTTP resiliente hacia el simulador externo de antiplagio (C4, C8, E4)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=settings.cb_failure_threshold,
            recovery_timeout=settings.cb_recovery_timeout_seconds,
        )

    async def solicitar_analisis(self, proyecto: dict[str, Any]) -> bool:
        payload = {
            "proyecto_id": proyecto["id"],
            "titulo": proyecto["titulo"],
            "repositorio_url": proyecto.get("repositorio_url"),
            "alumno_id": proyecto["alumno_id"],
            "callback_url": f"{self.settings.self_url.rstrip('/')}/v1/webhooks/antiplagio",
        }
        headers = {
            "X-Correlation-Id": get_correlation_id(),
            "Content-Type": "application/json",
        }

        async def _post() -> httpx.Response:
            async with httpx.AsyncClient(timeout=self.settings.http_timeout_seconds) as client:
                resp = await client.post(
                    f"{self.settings.antiplagio_url.rstrip('/')}/analizar",
                    json=payload,
                    headers=headers,
                )
                resp.raise_for_status()
                return resp

        try:
            await call_with_resilience(
                _post,
                circuit_breaker=self.circuit_breaker,
                max_retries=self.settings.http_max_retries,
                backoff_base=self.settings.http_backoff_base_seconds,
            )
            logger.info(
                "antiplagio_solicitado",
                extra={"extra_fields": {"proyecto_id": proyecto["id"]}},
            )
            return True
        except (CircuitBreakerOpenError, Exception) as exc:
            logger.warning(
                "antiplagio_degradado",
                extra={
                    "extra_fields": {
                        "proyecto_id": proyecto["id"],
                        "cb_state": self.circuit_breaker.state.value,
                        "error": str(exc),
                    }
                },
            )
            return False


class AsignacionesSyncClient:
    """Carga inicial de la copia local de asignaciones al arrancar (sistemas/proyectos/README.md)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def obtener_asignaciones_iniciales(self) -> list[dict[str, Any]]:
        headers = {"X-Correlation-Id": get_correlation_id()}
        for path in ("/v1/asignaciones", "/asignaciones"):
            try:
                async with httpx.AsyncClient(timeout=self.settings.http_timeout_seconds) as client:
                    resp = await client.get(
                        f"{self.settings.asignaciones_url.rstrip('/')}{path}",
                        headers=headers,
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list):
                            return data
                        if isinstance(data, dict) and isinstance(data.get("asignaciones"), list):
                            return data["asignaciones"]
            except Exception as exc:
                logger.warning(
                    "sync_asignaciones_fallida",
                    extra={"extra_fields": {"path": path, "error": str(exc)}},
                )
        return []
