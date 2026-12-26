import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from .clients import AntiplagioClient, AsignacionesSyncClient
from .config import Settings, get_settings
from .models import (
    CalificarProyectoRequest,
    EstadoAntiplagio,
    EstadoProyecto,
    EventoESBRequest,
    EventoHistorial,
    ProyectoCreateRequest,
    ProyectoResponse,
    ResultadoAntiplagio,
    SagaAsignarRequest,
    SagaCompensarRequest,
    TerminarProyectoRequest,
    WebhookAntiplagioRequest,
)
from .observability import (
    ObservabilityMiddleware,
    configure_logging,
    get_correlation_id,
    metrics,
)
from .security import (
    ApiError,
    AuthenticatedUser,
    PublicKeyProvider,
    require_roles_and_scopes,
    verify_hmac_request,
)
from .storage import IdempotencyConflictError, JsonProjectStore


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    logger = configure_logging(cfg.service_name)
    store = JsonProjectStore(cfg.data_file)
    antiplagio = AntiplagioClient(cfg)
    asig_sync = AsignacionesSyncClient(cfg)
    key_provider = PublicKeyProvider(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if cfg.sync_assignments_on_startup:
            asignaciones = await asig_sync.obtener_asignaciones_iniciales()
            cargadas = store.cargar_copia_asignaciones_masiva(asignaciones)
            logger.info(
                "copia_local_asignaciones_cargada",
                extra={"extra_fields": {"total_cargadas": cargadas}},
            )
        yield

    app = FastAPI(
        title="Servicio Proyectos",
        version="1.0.0",
        description="Servicio de dominio para proyectos de alumnos, saga de asignación, eventos ESB y antiplagio.",
        lifespan=lifespan,
    )
    app.add_middleware(ObservabilityMiddleware, logger=logger)

    app.state.settings = cfg
    app.state.store = store
    app.state.antiplagio = antiplagio
    app.state.asig_sync = asig_sync
    app.state.key_provider = key_provider
    app.state.logger = logger

    def _get_cfg() -> Settings:
        return app.state.settings

    app.dependency_overrides[get_settings] = _get_cfg

    # --- Formato común de errores: {code, message, correlationId} (comun/README.md) ---

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException):
        if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
            code = str(exc.detail["code"])
            message = str(exc.detail["message"])
        else:
            code = f"HTTP_{exc.status_code}"
            message = str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": code,
                "message": message,
                "correlationId": get_correlation_id(),
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "code": "VALIDATION_ERROR",
                "message": str(exc.errors()),
                "correlationId": get_correlation_id(),
            },
        )

    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def _can_view(user: AuthenticatedUser, proyecto: dict) -> bool:
        if user.role == "admin":
            return True
        if user.role == "alumno":
            return proyecto["alumno_id"] == user.sub
        if user.role == "profesor":
            prof_asignado = store.get_profesor_asignado(proyecto["id"])
            return prof_asignado == user.sub
        return False

    async def _maybe_inject_demo_fault(request: Request) -> None:
        if not cfg.demo_mode:
            return
        delay_ms = request.headers.get("X-Demo-Delay-Ms")
        if delay_ms:
            try:
                await asyncio.sleep(min(int(delay_ms), 15000) / 1000.0)
            except ValueError:
                pass
        if request.headers.get("X-Demo-Fail", "").lower() == "true":
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "DEMO_INJECTED_FAULT",
                "Fallo inyectado intencionadamente en DEMO_MODE.",
            )

    async def _verify_internal_hmac_if_required(request: Request) -> None:
        if cfg.require_internal_hmac:
            await verify_hmac_request(
                request=request,
                secret=cfg.internal_hmac_secret,
                store=store,
                tolerance_seconds=cfg.hmac_tolerance_seconds,
                metric_context="internal",
            )

    # =========================================================================
    # OPERACIÓN Y OBSERVABILIDAD (C10, C12, E1)
    # =========================================================================

    @app.get("/health", tags=["Operación"])
    async def health():
        storage_ok = store.is_healthy()
        cb_state = antiplagio.circuit_breaker.state.value
        if not storage_ok:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "unhealthy",
                    "service": cfg.service_name,
                    "storage": "error",
                    "antiplagio_circuit": cb_state,
                },
            )
        return {
            "status": "ok" if cb_state == "CLOSED" else "degraded",
            "service": cfg.service_name,
            "storage": "ok",
            "antiplagio_circuit": cb_state,
            "demo_mode": cfg.demo_mode,
            "uptime_seconds": round(time.time() - metrics.start_time, 2),
        }

    @app.get("/metrics", tags=["Operación"], response_class=PlainTextResponse)
    async def get_metrics():
        counts = store.count_by_estado()
        return metrics.render_prometheus(counts, antiplagio.circuit_breaker.numeric_state)

    # =========================================================================
    # ENDPOINTS DE DOMINIO (/v1/proyectos)
    # =========================================================================

    @app.get("/v1/proyectos", response_model=list[ProyectoResponse], tags=["Proyectos"])
    async def listar_proyectos(
        estado: Optional[EstadoProyecto] = Query(default=None),
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"alumno", "profesor", "admin"}, {"proyectos:read"})
        ),
    ):
        visibles = [p for p in store.list_proyectos() if _can_view(user, p)]
        if estado is not None:
            visibles = [p for p in visibles if p["estado"] == estado.value]
        return visibles

    @app.get("/v1/proyectos/{proyecto_id}", response_model=ProyectoResponse, tags=["Proyectos"])
    async def obtener_proyecto(
        proyecto_id: str,
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"alumno", "profesor", "admin"}, {"proyectos:read"})
        ),
    ):
        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "PROJECT_NOT_FOUND",
                f"Proyecto '{proyecto_id}' no encontrado.",
            )
        if not _can_view(user, proyecto):
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "FORBIDDEN",
                "No tiene permisos para acceder a este proyecto.",
            )
        return proyecto

    @app.post(
        "/v1/proyectos",
        response_model=ProyectoResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["Proyectos"],
    )
    async def crear_proyecto(
        payload: ProyectoCreateRequest,
        response: Response,
        idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8),
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"alumno", "admin"}, {"proyectos:write"})
        ),
    ):
        if user.role == "alumno" and payload.alumno_id and payload.alumno_id != user.sub:
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "FORBIDDEN",
                "Un alumno solo puede entregar proyectos a su propio nombre.",
            )
        alumno_id = user.sub if user.role == "alumno" else (payload.alumno_id or user.sub)

        canonical_input = {
            "alumno_id": alumno_id,
            "titulo": payload.titulo,
            "descripcion": payload.descripcion,
            "repositorio_url": payload.repositorio_url,
        }
        payload_hash = store.hash_payload(canonical_input)
        idem_scope = f"crear_proyecto:{user.sub}:{idempotency_key}"

        try:
            cached = store.get_idempotent_response(idem_scope, payload_hash)
        except IdempotencyConflictError as exc:
            raise ApiError(
                status.HTTP_409_CONFLICT, "IDEMPOTENCY_CONFLICT", str(exc)
            ) from exc

        if cached is not None:
            cached_status, cached_body = cached
            response.status_code = cached_status
            response.headers["X-Idempotent-Replayed"] = "true"
            return cached_body

        ahora = _now()
        proyecto_id = f"proj-{uuid.uuid4().hex[:8]}"
        proyecto_model = ProyectoResponse(
            id=proyecto_id,
            titulo=payload.titulo,
            descripcion=payload.descripcion,
            repositorio_url=payload.repositorio_url,
            alumno_id=alumno_id,
            profesor_id=None,
            asignacion_id=None,
            estado=EstadoProyecto.ENTREGADO,
            calificacion_final=None,
            antiplagio=ResultadoAntiplagio(estado=EstadoAntiplagio.PENDIENTE_ANALISIS),
            creado_en=ahora,
            actualizado_en=ahora,
            historial_estados=[
                EventoHistorial(
                    estado=EstadoProyecto.ENTREGADO.value,
                    motivo="Entrega inicial del alumno",
                    actor=user.sub,
                    timestamp=ahora,
                )
            ],
        )
        proyecto_dict = proyecto_model.model_dump(mode="json")

        # Envío al antiplagio: resultado meramente informativo; si falla, degradación controlada
        enviado = await antiplagio.solicitar_analisis(proyecto_dict)
        if enviado:
            proyecto_dict["antiplagio"]["estado"] = EstadoAntiplagio.EN_PROCESO.value
        else:
            proyecto_dict["antiplagio"]["estado"] = EstadoAntiplagio.PENDIENTE_ANALISIS.value
            response.headers["X-Degraded-Dependency"] = "antiplagio"

        store.save_proyecto(proyecto_dict)
        store.save_idempotent_response(
            idem_scope, payload_hash, status.HTTP_201_CREATED, proyecto_dict
        )
        logger.info(
            "proyecto_entregado",
            extra={
                "extra_fields": {
                    "proyecto_id": proyecto_id,
                    "alumno_id": alumno_id,
                    "antiplagio_estado": proyecto_dict["antiplagio"]["estado"],
                }
            },
        )
        return proyecto_dict

    @app.post(
        "/v1/proyectos/{proyecto_id}/reintentar-antiplagio",
        response_model=ProyectoResponse,
        tags=["Proyectos"],
    )
    async def reintentar_antiplagio(
        proyecto_id: str,
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"alumno", "admin"}, {"proyectos:write"})
        ),
    ):
        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(status.HTTP_404_NOT_FOUND, "PROJECT_NOT_FOUND", "Proyecto no encontrado.")
        if not _can_view(user, proyecto):
            raise ApiError(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "No autorizado sobre este proyecto.")

        enviado = await antiplagio.solicitar_analisis(proyecto)
        if not enviado:
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "ANTIPLAGIO_UNAVAILABLE",
                f"Servicio antiplagio no disponible (circuito: {antiplagio.circuit_breaker.state.value}).",
            )

        proyecto["antiplagio"]["estado"] = EstadoAntiplagio.EN_PROCESO.value
        proyecto["actualizado_en"] = _now().isoformat()
        store.save_proyecto(proyecto)
        return proyecto

    # =========================================================================
    # ENDPOINTS INTERNOS: SAGA DE ASIGNACIÓN, CIERRE DE TAREAS Y CALIFICACIÓN
    # =========================================================================

    @app.post(
        "/v1/interno/proyectos/{proyecto_id}/asignar",
        response_model=ProyectoResponse,
        tags=["Interno"],
    )
    async def saga_asignar_profesor(
        proyecto_id: str,
        request: Request,
        response: Response,
        idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8),
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"admin", "servicio"}, {"proyectos:saga"})
        ),
    ):
        await _verify_internal_hmac_if_required(request)
        await _maybe_inject_demo_fault(request)

        raw_body = await request.body()
        payload = SagaAsignarRequest.model_validate_json(raw_body)

        payload_hash = store.hash_payload({"proyecto_id": proyecto_id, **payload.model_dump()})
        idem_scope = f"saga_asignar:{proyecto_id}:{idempotency_key}"

        try:
            cached = store.get_idempotent_response(idem_scope, payload_hash)
        except IdempotencyConflictError as exc:
            raise ApiError(status.HTTP_409_CONFLICT, "IDEMPOTENCY_CONFLICT", str(exc)) from exc

        if cached is not None:
            cached_status, cached_body = cached
            response.status_code = cached_status
            response.headers["X-Idempotent-Replayed"] = "true"
            return cached_body

        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(status.HTTP_404_NOT_FOUND, "PROJECT_NOT_FOUND", "Proyecto no encontrado.")

        if (
            proyecto["estado"] == EstadoProyecto.ASIGNADO.value
            and proyecto.get("asignacion_id") == payload.asignacion_id
            and proyecto.get("profesor_id") == payload.profesor_id
        ):
            return proyecto

        if proyecto["estado"] != EstadoProyecto.ENTREGADO.value:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "INVALID_PROJECT_STATE",
                f"Solo se puede asignar un proyecto en estado ENTREGADO (actual: {proyecto['estado']}).",
            )

        ahora = _now().isoformat()
        proyecto["profesor_id"] = payload.profesor_id
        proyecto["asignacion_id"] = payload.asignacion_id
        proyecto["estado"] = EstadoProyecto.ASIGNADO.value
        proyecto["actualizado_en"] = ahora
        proyecto["historial_estados"].append(
            {
                "estado": EstadoProyecto.ASIGNADO.value,
                "motivo": f"Saga asignación {payload.asignacion_id} -> {payload.profesor_id}",
                "actor": user.sub,
                "timestamp": ahora,
            }
        )
        store.save_proyecto(proyecto)
        store.set_copia_asignacion(proyecto_id, payload.profesor_id, payload.asignacion_id)
        store.save_idempotent_response(idem_scope, payload_hash, 200, proyecto)
        metrics.record_saga_event("asignar_ok")
        logger.info(
            "saga_proyecto_asignado",
            extra={
                "extra_fields": {
                    "proyecto_id": proyecto_id,
                    "asignacion_id": payload.asignacion_id,
                    "profesor_id": payload.profesor_id,
                }
            },
        )
        return proyecto

    @app.post(
        "/v1/interno/proyectos/{proyecto_id}/compensar-asignacion",
        response_model=ProyectoResponse,
        tags=["Interno"],
    )
    async def saga_compensar_asignacion(
        proyecto_id: str,
        request: Request,
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"admin", "servicio"}, {"proyectos:saga"})
        ),
    ):
        await _verify_internal_hmac_if_required(request)
        raw_body = await request.body()
        payload = SagaCompensarRequest.model_validate_json(raw_body)

        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(status.HTTP_404_NOT_FOUND, "PROJECT_NOT_FOUND", "Proyecto no encontrado.")

        # Compensación idempotente: si ya está en ENTREGADO sin asignación, devolvemos 200
        if (
            proyecto["estado"] == EstadoProyecto.ENTREGADO.value
            and proyecto.get("asignacion_id") is None
        ):
            metrics.record_saga_event("compensar_idempotente")
            return proyecto

        if proyecto.get("asignacion_id") and proyecto.get("asignacion_id") != payload.asignacion_id:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "ASSIGNMENT_MISMATCH",
                "El proyecto pertenece a otra asignación activa distinta.",
            )

        ahora = _now().isoformat()
        proyecto["profesor_id"] = None
        proyecto["asignacion_id"] = None
        proyecto["estado"] = EstadoProyecto.ENTREGADO.value
        proyecto["actualizado_en"] = ahora
        proyecto["historial_estados"].append(
            {
                "estado": EstadoProyecto.ENTREGADO.value,
                "motivo": f"Compensación saga {payload.asignacion_id}: {payload.motivo}",
                "actor": user.sub,
                "timestamp": ahora,
            }
        )
        store.save_proyecto(proyecto)
        store.set_copia_asignacion(proyecto_id, None, None)
        metrics.record_saga_event("compensar_ok")
        logger.warning(
            "saga_proyecto_compensado",
            extra={
                "extra_fields": {
                    "proyecto_id": proyecto_id,
                    "asignacion_id": payload.asignacion_id,
                    "motivo": payload.motivo,
                }
            },
        )
        return proyecto

    @app.post(
        "/v1/interno/proyectos/{proyecto_id}/terminar",
        response_model=ProyectoResponse,
        tags=["Interno"],
    )
    async def marcar_proyecto_terminado(
        proyecto_id: str,
        request: Request,
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"admin", "servicio", "alumno"}, {"proyectos:write"})
        ),
    ):
        """Invocado por el servicio Tareas cuando el alumno completa la última tarea del plan."""
        await _verify_internal_hmac_if_required(request)
        raw_body = await request.body()
        payload = (
            TerminarProyectoRequest.model_validate_json(raw_body)
            if raw_body.strip()
            else TerminarProyectoRequest()
        )

        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(status.HTTP_404_NOT_FOUND, "PROJECT_NOT_FOUND", "Proyecto no encontrado.")

        if proyecto["estado"] == EstadoProyecto.TERMINADO.value:
            return proyecto

        if proyecto["estado"] != EstadoProyecto.ASIGNADO.value:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "INVALID_PROJECT_STATE",
                f"Solo un proyecto ASIGNADO puede pasar a TERMINADO (actual: {proyecto['estado']}).",
            )

        ahora = _now().isoformat()
        proyecto["estado"] = EstadoProyecto.TERMINADO.value
        proyecto["actualizado_en"] = ahora
        proyecto["historial_estados"].append(
            {
                "estado": EstadoProyecto.TERMINADO.value,
                "motivo": payload.motivo,
                "actor": user.sub,
                "timestamp": ahora,
            }
        )
        store.save_proyecto(proyecto)
        logger.info(
            "proyecto_terminado",
            extra={"extra_fields": {"proyecto_id": proyecto_id}},
        )
        return proyecto

    @app.post(
        "/v1/interno/proyectos/{proyecto_id}/calificar",
        response_model=ProyectoResponse,
        tags=["Interno"],
    )
    async def marcar_proyecto_calificado(
        proyecto_id: str,
        request: Request,
        user: AuthenticatedUser = Depends(
            require_roles_and_scopes({"admin", "servicio", "profesor"}, {"proyectos:write"})
        ),
    ):
        """Invocado por el servicio Revisiones al guardar la calificación del profesor."""
        await _verify_internal_hmac_if_required(request)
        raw_body = await request.body()
        payload = (
            CalificarProyectoRequest.model_validate_json(raw_body)
            if raw_body.strip()
            else CalificarProyectoRequest()
        )

        proyecto = store.get_proyecto(proyecto_id)
        if not proyecto:
            raise ApiError(status.HTTP_404_NOT_FOUND, "PROJECT_NOT_FOUND", "Proyecto no encontrado.")

        if user.role == "profesor" and store.get_profesor_asignado(proyecto_id) != user.sub:
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "FORBIDDEN",
                "Solo el profesor asignado puede calificar este proyecto.",
            )

        if proyecto["estado"] == EstadoProyecto.CALIFICADO.value:
            return proyecto

        if proyecto["estado"] != EstadoProyecto.TERMINADO.value:
            raise ApiError(
                status.HTTP_409_CONFLICT,
                "INVALID_PROJECT_STATE",
                f"Solo un proyecto TERMINADO puede pasar a CALIFICADO (actual: {proyecto['estado']}).",
            )

        ahora = _now().isoformat()
        proyecto["estado"] = EstadoProyecto.CALIFICADO.value
        if payload.calificacion_final is not None:
            proyecto["calificacion_final"] = payload.calificacion_final
        proyecto["actualizado_en"] = ahora
        proyecto["historial_estados"].append(
            {
                "estado": EstadoProyecto.CALIFICADO.value,
                "motivo": payload.motivo,
                "actor": user.sub,
                "timestamp": ahora,
            }
        )
        store.save_proyecto(proyecto)
        logger.info(
            "proyecto_calificado",
            extra={
                "extra_fields": {
                    "proyecto_id": proyecto_id,
                    "calificacion_final": payload.calificacion_final,
                }
            },
        )
        return proyecto

    # =========================================================================
    # WEBHOOK ANTIPLAGIO (C4, C7, E8)
    # =========================================================================

    @app.post("/v1/webhooks/antiplagio", response_model=ProyectoResponse, tags=["Webhooks"])
    async def recibir_webhook_antiplagio(request: Request):
        raw_body = await verify_hmac_request(
            request=request,
            secret=cfg.webhook_secret,
            store=store,
            tolerance_seconds=cfg.hmac_tolerance_seconds,
            metric_context="webhook",
        )
        try:
            payload = WebhookAntiplagioRequest.model_validate(
                json.loads(raw_body.decode("utf-8"))
            )
        except Exception as exc:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "INVALID_WEBHOOK_PAYLOAD",
                f"Payload de webhook inválido: {exc}",
            ) from exc

        proyecto = store.get_proyecto(payload.proyecto_id)
        if not proyecto:
            raise ApiError(
                status.HTTP_404_NOT_FOUND,
                "PROJECT_NOT_FOUND",
                f"Proyecto '{payload.proyecto_id}' no encontrado.",
            )

        ahora = _now().isoformat()
        proyecto["antiplagio"] = {
            "estado": payload.estado.value,
            "porcentaje_similitud": payload.porcentaje_similitud,
            "informe_id": payload.informe_id,
            "analizado_en": ahora,
        }
        proyecto["actualizado_en"] = ahora
        store.save_proyecto(proyecto)
        logger.info(
            "webhook_antiplagio_recibido",
            extra={
                "extra_fields": {
                    "proyecto_id": payload.proyecto_id,
                    "porcentaje_similitud": payload.porcentaje_similitud,
                }
            },
        )
        return proyecto

    # =========================================================================
    # CONSUMO DE EVENTOS DEL ESB (C5, E6)
    # =========================================================================

    @app.post("/v1/eventos", tags=["Eventos"])
    async def consumir_evento_esb(request: Request):
        """
        Recibe ProyectoAsignado y AsignacionCancelada del ESB:
        - Verifica firma HMAC (HMAC_SECRET)
        - Rechaza mensajes envenenados/malformados con 422 (para que pasen a DLQ)
        - Descarta duplicados por id y atrasados por secuencia
        - Devuelve confirmación (ACK)
        """
        raw_body = await verify_hmac_request(
            request=request,
            secret=cfg.hmac_secret,
            store=store,
            tolerance_seconds=cfg.hmac_tolerance_seconds,
            metric_context="esb",
        )
        try:
            evento = EventoESBRequest.model_validate(json.loads(raw_body.decode("utf-8")))
        except Exception as exc:
            metrics.record_esb_event("poisoned")
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "POISON_MESSAGE",
                f"Mensaje de evento inválido o envenenado: {exc}",
            ) from exc

        if evento.tipo == "ProyectoAsignado" and not evento.payload.profesor_id:
            metrics.record_esb_event("poisoned")
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "POISON_MESSAGE",
                "El evento ProyectoAsignado requiere payload.profesor_id.",
            )

        outcome = store.procesar_evento_esb(
            event_id=evento.id,
            tipo=evento.tipo,
            secuencia=evento.secuencia,
            proyecto_id=evento.payload.proyecto_id,
            profesor_id=evento.payload.profesor_id,
            asignacion_id=evento.payload.asignacion_id,
        )
        metrics.record_esb_event(outcome)
        logger.info(
            "evento_esb_consumido",
            extra={
                "extra_fields": {
                    "event_id": evento.id,
                    "tipo": evento.tipo,
                    "secuencia": evento.secuencia,
                    "proyecto_id": evento.payload.proyecto_id,
                    "outcome": outcome,
                }
            },
        )
        return {
            "ack": True,
            "eventId": evento.id,
            "tipo": evento.tipo,
            "status": outcome,
        }

    return app


app = create_app()


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.proyectos_port,
    )
