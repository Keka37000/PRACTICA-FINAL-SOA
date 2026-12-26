import contextvars
import json
import logging
import sys
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from threading import Lock
from typing import Any

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

correlation_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id", default=""
)


def get_correlation_id() -> str:
    cid = correlation_id_ctx.get()
    if not cid:
        cid = str(uuid.uuid4())
        correlation_id_ctx.set(cid)
    return cid


class JsonLogFormatter(logging.Formatter):
    def __init__(self, service_name: str):
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "correlationId": correlation_id_ctx.get() or None,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(service_name: str = "proyectos") -> logging.Logger:
    logger = logging.getLogger("proyectos")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter(service_name))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


class MetricsRegistry:
    """Registro de métricas en memoria exportable en formato Prometheus."""

    def __init__(self) -> None:
        self._lock = Lock()
        self.http_requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.http_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
        self.webhook_rejected: dict[str, int] = defaultdict(int)
        self.saga_events: dict[str, int] = defaultdict(int)
        self.esb_events: dict[str, int] = defaultdict(int)
        self.start_time = time.time()

    def record_request(self, method: str, path: str, status: int, duration_s: float) -> None:
        with self._lock:
            self.http_requests[(method, path, status)] += 1
            self.http_duration_sum[(method, path)] += duration_s

    def record_webhook_rejection(self, reason: str) -> None:
        with self._lock:
            self.webhook_rejected[reason] += 1

    def record_saga_event(self, event: str) -> None:
        with self._lock:
            self.saga_events[event] += 1

    def record_esb_event(self, outcome: str) -> None:
        with self._lock:
            self.esb_events[outcome] += 1

    def render_prometheus(self, proyectos_por_estado: dict[str, int], cb_state_num: int) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP proyectos_http_requests_total Total de peticiones HTTP")
            lines.append("# TYPE proyectos_http_requests_total counter")
            for (method, path, status), count in sorted(self.http_requests.items()):
                lines.append(
                    f'proyectos_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {count}'
                )

            lines.append("# HELP proyectos_http_request_duration_seconds_sum Duracion acumulada HTTP en segundos")
            lines.append("# TYPE proyectos_http_request_duration_seconds_sum counter")
            for (method, path), total_s in sorted(self.http_duration_sum.items()):
                lines.append(
                    f'proyectos_http_request_duration_seconds_sum{{method="{method}",path="{path}"}} {total_s:.6f}'
                )

            lines.append("# HELP proyectos_total_por_estado Numero de proyectos por estado")
            lines.append("# TYPE proyectos_total_por_estado gauge")
            for estado, count in sorted(proyectos_por_estado.items()):
                lines.append(f'proyectos_total_por_estado{{estado="{estado}"}} {count}')

            lines.append("# HELP proyectos_circuit_breaker_state Estado del cortocircuito antiplagio (0=CLOSED,1=HALF_OPEN,2=OPEN)")
            lines.append("# TYPE proyectos_circuit_breaker_state gauge")
            lines.append(f"proyectos_circuit_breaker_state {cb_state_num}")

            lines.append("# HELP proyectos_webhook_rejected_total Webhooks rechazados por motivo")
            lines.append("# TYPE proyectos_webhook_rejected_total counter")
            for reason, count in sorted(self.webhook_rejected.items()):
                lines.append(f'proyectos_webhook_rejected_total{{reason="{reason}"}} {count}')

            lines.append("# HELP proyectos_saga_events_total Eventos de saga procesados")
            lines.append("# TYPE proyectos_saga_events_total counter")
            for event, count in sorted(self.saga_events.items()):
                lines.append(f'proyectos_saga_events_total{{event="{event}"}} {count}')

            lines.append("# HELP proyectos_esb_events_total Eventos del bus ESB procesados")
            lines.append("# TYPE proyectos_esb_events_total counter")
            for outcome, count in sorted(self.esb_events.items()):
                lines.append(f'proyectos_esb_events_total{{outcome="{outcome}"}} {count}')

        return "\n".join(lines) + "\n"


metrics = MetricsRegistry()


class ObservabilityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, logger: logging.Logger):
        super().__init__(app)
        self.logger = logger

    async def dispatch(self, request: Request, call_next) -> Response:
        cid = request.headers.get("X-Correlation-Id") or str(uuid.uuid4())
        token = correlation_id_ctx.set(cid)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Correlation-Id"] = cid
            return response
        finally:
            duration_s = time.perf_counter() - start
            route = request.scope.get("route")
            route_path = getattr(route, "path", request.url.path)
            metrics.record_request(request.method, route_path, status_code, duration_s)
            self.logger.info(
                "http_request",
                extra={
                    "extra_fields": {
                        "event": "http_request",
                        "method": request.method,
                        "path": request.url.path,
                        "route": route_path,
                        "status_code": status_code,
                        "duration_ms": round(duration_s * 1000, 2),
                    }
                },
            )
            correlation_id_ctx.reset(token)
