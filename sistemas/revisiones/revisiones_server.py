import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import AsyncGenerator, Callable, TypeVar
from uuid import UUID, uuid4

import httpx
import jwt
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from .validacion_datos import (
    ErrorRespuesta,
    EventoAsignacion,
    EventoProyectoAsignado,
    ListaRevisiones,
    NuevaRevision,
    RespuestaSalud,
    Revision,
)
from .estado_datos import (
    AsignacionDatos,
    EstadoDatos,
    EventoProcesado,
    NotificacionPendiente,
    RegistroIdempotencia,
)


_PATRON_ID_CORRELACION = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_LOGGER = logging.getLogger("revisiones")
_TipoResultado = TypeVar("_TipoResultado")
_ESQUEMA_BEARER = HTTPBearer(auto_error=False, scheme_name="bearerAuth")
_CABECERA_CORRELACION = {"X-Correlation-Id": {"schema": {"type": "string"}}}


@dataclass(frozen=True)
class UsuarioAutenticado:
    sub: str
    role: str
    scopes: frozenset[str]
    token: str = field(default="", repr=False)


# Publica el header opcional en OpenAPI; el middleware normaliza su valor real.
def _documentar_correlacion(
    _: str | None = Header(
        default=None,
        alias="X-Correlation-Id",
        description="Si falta o no es válido, se genera otro.",
        json_schema_extra={"pattern": r"^[A-Za-z0-9._:-]{1,128}$"},
    ),
) -> None:
    return None


# Verifica JWT RS256 y extrae las claims usadas por los controles del contrato.
def obtener_usuario_autenticado(
    credenciales: HTTPAuthorizationCredentials | None = Depends(_ESQUEMA_BEARER),
) -> UsuarioAutenticado:
    if credenciales is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "NO_AUTENTICADO", "message": "Se requiere un token Bearer válido"},
        )

    clave = os.environ.get("JWT_PUBLIC_KEY_PEM")
    emisor = os.environ.get("JWT_ISSUER")
    audiencia = os.environ.get("JWT_AUDIENCE")
    if not clave or not emisor or not audiencia:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SEGURIDAD_NO_CONFIGURADA",
                "message": "Falta configurar la clave pública o los datos del emisor JWT",
            },
        )

    try:
        claims = jwt.decode(
            credenciales.credentials,
            clave,
            algorithms=["RS256"],
            issuer=emisor,
            audience=audiencia,
            options={"require": ["sub", "role", "scope", "iss", "aud", "exp"]},
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            status_code=401,
            detail={"code": "NO_AUTENTICADO", "message": "El token Bearer no es válido"},
        ) from error
    except jwt.PyJWTError as error:
        _LOGGER.exception("No se pudo verificar el JWT por un error de configuración")
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SEGURIDAD_NO_CONFIGURADA",
                "message": "No se pudo verificar la configuración JWT",
            },
        ) from error

    sub = claims.get("sub")
    role = claims.get("role")
    scope = claims.get("scope")
    if not isinstance(sub, str) or not sub or not isinstance(role, str):
        raise HTTPException(
            status_code=401,
            detail={"code": "NO_AUTENTICADO", "message": "El token no contiene claims válidas"},
        )
    if isinstance(scope, str):
        scopes = frozenset(scope.split())
    elif isinstance(scope, list) and all(isinstance(item, str) for item in scope):
        scopes = frozenset(scope)
    else:
        raise HTTPException(
            status_code=401,
            detail={"code": "NO_AUTENTICADO", "message": "El token no contiene scopes válidos"},
        )
    return UsuarioAutenticado(
        sub=sub,
        role=role,
        scopes=scopes,
        token=credenciales.credentials,
    )


# Rechaza la falta de scopes o el acceso de roles no admitidos por cada ruta.
def _exigir_scope(usuario: UsuarioAutenticado, scope: str) -> None:
    if scope not in usuario.scopes:
        raise HTTPException(
            status_code=403,
            detail={"code": "PERMISO_DENEGADO", "message": "El usuario no tiene el permiso requerido"},
        )


def _exigir_alumno_o_profesor(
    estado: EstadoDatos,
    usuario: UsuarioAutenticado,
    proyecto_id: UUID,
) -> None:
    asignacion = estado.copia_asignaciones.get(str(proyecto_id))
    tiene_acceso = asignacion is not None and (
        (usuario.role == "alumno" and asignacion.alumno_id == usuario.sub)
        or (usuario.role == "profesor" and asignacion.profesor_id == usuario.sub)
    )
    if not tiene_acceso:
        raise HTTPException(
            status_code=403,
            detail={"code": "PERMISO_DENEGADO", "message": "No tienes acceso a este recurso"},
        )


def _exigir_profesor_asignado(
    estado: EstadoDatos,
    usuario: UsuarioAutenticado,
    proyecto_id: UUID,
) -> None:
    asignacion = estado.copia_asignaciones.get(str(proyecto_id))
    if (
        usuario.role != "profesor"
        or asignacion is None
        or asignacion.profesor_id != usuario.sub
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "PERMISO_DENEGADO",
                "message": "Solo el profesor asignado puede calificar el proyecto",
            },
        )


# Calcula la firma con el objeto recibido, antes de que Pydantic normalice sus valores.
def _firma_evento_valida(evento: dict[str, object], secreto: str) -> bool:
    firma = evento.get("signature")
    if not isinstance(firma, str):
        return False
    sobre = {clave: valor for clave, valor in evento.items() if clave != "signature"}
    contenido = json.dumps(
        sobre,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    esperada = "sha256=" + hmac.new(
        secreto.encode("utf-8"),
        contenido,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(esperada, firma)


# Actualiza asignaciones solo con eventos nuevos y ordenados por proyecto.
def _aplicar_evento_asignacion(estado: EstadoDatos, evento: EventoAsignacion) -> None:
    id_evento = str(evento.id)
    if id_evento in estado.eventos_procesados:
        return

    id_proyecto = str(evento.data.proyecto_id)
    secuencia_actual = estado.secuencias_por_proyecto.get(id_proyecto, 0)
    if evento.secuencia <= secuencia_actual:
        return

    if isinstance(evento, EventoProyectoAsignado):
        estado.copia_asignaciones[id_proyecto] = AsignacionDatos(
            asignacion_id=evento.data.asignacion_id,
            profesor_id=evento.data.profesor_id,
            alumno_id=evento.data.alumno_id,
        )
    else:
        asignacion_actual = estado.copia_asignaciones.get(id_proyecto)
        if (
            asignacion_actual is not None
            and asignacion_actual.asignacion_id == evento.data.asignacion_id
        ):
            del estado.copia_asignaciones[id_proyecto]

    estado.eventos_procesados[id_evento] = EventoProcesado(
        tipo=evento.type,
        proyecto_id=evento.data.proyecto_id,
        secuencia=evento.secuencia,
    )
    estado.secuencias_por_proyecto[id_proyecto] = evento.secuencia


# Almacena el hash para comparar la clave idempotente sin errores de coma flotante.
def _huella_solicitud(nueva_revision: NuevaRevision) -> str:
    cuerpo = {
        "proyectoId": str(nueva_revision.proyecto_id),
        "nota": str(nueva_revision.nota.normalize()),
        "comentario": nueva_revision.comentario,
    }
    contenido = json.dumps(
        cuerpo,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(contenido).hexdigest()


# Persiste las colecciones tipadas mediante reemplazo atómico y bloqueo local.
class AlmacenJson:
    def __init__(self, ruta: Path, ruta_temporal: Path) -> None:
        self.ruta = ruta
        self.ruta_temporal = ruta_temporal
        self._bloqueo = threading.RLock()
        self._estado: EstadoDatos | None = None

    def inicializar(self) -> None:
        with self._bloqueo:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            if not self.ruta.exists():
                estado = EstadoDatos()
                self._guardar_estado(estado)
                self._estado = estado
                return
            datos = self._leer_archivo()
            estado = EstadoDatos.model_validate(datos)
            if datos != estado.model_dump(mode="json"):
                self._guardar_estado(estado)
            self._estado = estado

    def leer(self) -> dict[str, object]:
        with self._bloqueo:
            return self._obtener_estado().model_dump(mode="json")

    def consultar(
        self,
        consulta: Callable[[EstadoDatos], _TipoResultado],
    ) -> _TipoResultado:
        with self._bloqueo:
            return consulta(self._obtener_estado().model_copy(deep=True))

    def actualizar(
        self,
        operacion: Callable[[EstadoDatos], _TipoResultado],
    ) -> _TipoResultado:
        with self._bloqueo:
            estado_actual = self._obtener_estado()
            estado_nuevo = estado_actual.model_copy(deep=True)
            resultado = operacion(estado_nuevo)
            if estado_nuevo == estado_actual:
                return resultado
            self._guardar_estado(estado_nuevo)
            self._estado = estado_nuevo
            return resultado

    def esta_disponible(self) -> bool:
        with self._bloqueo:
            return (
                self._estado is not None
                and self.ruta.is_file()
                and os.access(self.ruta, os.R_OK)
                and os.access(self.ruta.parent, os.W_OK)
                and self.ruta_temporal.parent.is_dir()
                and os.access(self.ruta_temporal.parent, os.W_OK)
            )

    def _obtener_estado(self) -> EstadoDatos:
        if self._estado is None:
            raise RuntimeError("El almacenamiento de Revisiones no se ha inicializado")
        return self._estado

    def _leer_archivo(self) -> dict[str, object]:
        with self.ruta.open("r", encoding="utf-8") as archivo_datos:
            datos = json.load(archivo_datos)
        if not isinstance(datos, dict):
            raise ValueError("El fichero de Revisiones debe contener un objeto JSON")
        return datos

    def _guardar_estado(self, estado: EstadoDatos) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self.ruta_temporal.parent.mkdir(parents=True, exist_ok=True)
        with self.ruta_temporal.open("w", encoding="utf-8") as archivo_datos:
            json.dump(estado.model_dump(mode="json"), archivo_datos, ensure_ascii=False, indent=2)
            archivo_datos.write("\n")
        os.replace(self.ruta_temporal, self.ruta)


# Envía llamadas a Proyectos con timeout y propagación de JWT y correlación.
def _llamar_a_proyectos(
    app: FastAPI,
    metodo: str,
    ruta: str,
    token: str,
    id_correlacion: str,
    cuerpo: dict[str, object] | None = None,
) -> httpx.Response:
    base_url = app.state.proyectos_url
    transporte = app.state.transporte_proyectos
    with httpx.Client(
        base_url=base_url,
        timeout=app.state.timeout_proyectos,
        transport=transporte() if transporte else None,
    ) as cliente:
        return cliente.request(
            metodo,
            ruta,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Correlation-Id": id_correlacion,
            },
            json=cuerpo,
        )


# Conserva y reintenta los avisos; una caída de Proyectos nunca revierte la revisión.
def _entregar_notificacion(app: FastAPI, proyecto_id: str) -> None:
    with app.state.bloqueo_notificaciones:
        try:
            pendiente = app.state.almacen.consultar(
                lambda estado: estado.notificaciones_pendientes.get(proyecto_id)
            )
        except OSError:
            _LOGGER.exception("No se pudo leer el aviso pendiente")
            return
        if pendiente is None:
            return

        token_servicio = app.state.token_servicio_proyectos
        if not token_servicio:
            _LOGGER.error("Falta PROYECTOS_SERVICE_TOKEN; se conserva aviso pendiente")
            return
        payload = {
            "calificacionFinal": float(pendiente.calificacion_final),
            "revisionId": str(pendiente.revision_id),
        }
        try:
            respuesta = _llamar_a_proyectos(
                app,
                "POST",
                f"/interno/proyectos/{proyecto_id}/calificar",
                token_servicio,
                pendiente.correlation_id,
                payload,
            )
        except (httpx.HTTPError, ValueError):
            _LOGGER.exception("No se pudo enviar la calificación a Proyectos")
            return
        if not 200 <= respuesta.status_code < 300:
            _LOGGER.error(
                "Proyectos rechazó el aviso de calificación: HTTP %s",
                respuesta.status_code,
            )
            return

        try:
            app.state.almacen.actualizar(
                lambda estado: estado.notificaciones_pendientes.pop(proyecto_id, None)
            )
        except OSError:
            _LOGGER.exception("No se pudo retirar el aviso ya entregado; se reintentará")


async def _ciclo_reintentos_notificacion(app: FastAPI) -> None:
    while True:
        try:
            pendientes = app.state.almacen.consultar(
                lambda estado: list(estado.notificaciones_pendientes)
            )
        except OSError:
            _LOGGER.exception("No se pudieron consultar los avisos pendientes")
            pendientes = []
        for proyecto_id in pendientes:
            await asyncio.to_thread(_entregar_notificacion, app, proyecto_id)
        await asyncio.sleep(app.state.intervalo_reintentos)


# Crea la aplicación, inicia el estado persistido y reintenta los avisos pendientes.
def crear_aplicacion(ruta_datos: Path | None = None) -> FastAPI:
    ruta_configurada = os.environ.get("DATA_FILE")
    directorio_datos = Path(__file__).resolve().parents[2] / "datos"
    ruta_almacen = ruta_datos or (
        Path(ruta_configurada)
        if ruta_configurada
        else directorio_datos / "base" / "revisiones.json"
    )
    ruta_temporal = directorio_datos / "ejecucion" / "revisiones.json.tmp"
    almacen = AlmacenJson(ruta_almacen, ruta_temporal)

    @asynccontextmanager
    async def ciclo_vida(_: FastAPI) -> AsyncGenerator[None, None]:
        try:
            almacen.inicializar()
        except (OSError, json.JSONDecodeError, ValueError, ValidationError) as error:
            raise RuntimeError(
                f"No se pudo inicializar el fichero de datos de Revisiones: {almacen.ruta}"
            ) from error
        tarea_reintentos = asyncio.create_task(_ciclo_reintentos_notificacion(app))
        try:
            yield
        finally:
            tarea_reintentos.cancel()
            try:
                await tarea_reintentos
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="API de Revisiones",
        version="1.0.0",
        lifespan=ciclo_vida,
    )
    app.state.almacen = almacen
    app.state.secreto_hmac = os.environ.get("HMAC_SECRET")
    app.state.proyectos_url = os.environ.get("PROYECTOS_URL", "").rstrip("/")
    # Mientras no exista la biblioteca común, se usa el token de servicio provisionado por entorno.
    app.state.token_servicio_proyectos = os.environ.get("PROYECTOS_SERVICE_TOKEN")
    app.state.timeout_proyectos = float(os.environ.get("PROYECTOS_TIMEOUT_SECONDS", "2"))
    app.state.intervalo_reintentos = float(os.environ.get("NOTIFICATION_RETRY_SECONDS", "5"))
    app.state.transporte_proyectos = None
    app.state.bloqueo_creacion = asyncio.Lock()
    app.state.bloqueo_notificaciones = threading.Lock()

    @app.exception_handler(HTTPException)
    async def gestionar_error_http(peticion: Request, error: HTTPException) -> JSONResponse:
        if isinstance(error.detail, dict):
            codigo = str(error.detail.get("code", f"HTTP_{error.status_code}"))
            mensaje = str(error.detail.get("message", error.detail))
        else:
            codigo = f"HTTP_{error.status_code}"
            mensaje = str(error.detail)
        cuerpo = ErrorRespuesta(
            code=codigo,
            message=mensaje,
            correlationId=peticion.state.id_correlacion,
        )
        return JSONResponse(status_code=error.status_code, content=cuerpo.model_dump(by_alias=True))

    @app.exception_handler(RequestValidationError)
    async def gestionar_datos_invalidos(
        peticion: Request,
        _: RequestValidationError,
    ) -> JSONResponse:
        cuerpo = ErrorRespuesta(
            code="DATOS_INVALIDOS",
            message="Datos no válidos",
            correlationId=peticion.state.id_correlacion,
        )
        return JSONResponse(status_code=400, content=cuerpo.model_dump(by_alias=True))

    @app.exception_handler(Exception)
    async def gestionar_error_interno(peticion: Request, error: Exception) -> JSONResponse:
        _LOGGER.exception("Error interno en Revisiones", exc_info=error)
        cuerpo = ErrorRespuesta(
            code="ERROR_INTERNO",
            message="No se pudo completar la operación",
            correlationId=peticion.state.id_correlacion,
        )
        return JSONResponse(status_code=500, content=cuerpo.model_dump(by_alias=True))

    @app.get(
        "/revisiones",
        response_model=ListaRevisiones,
        dependencies=[Depends(_documentar_correlacion)],
        responses={
            200: {"headers": _CABECERA_CORRELACION},
            400: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            401: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            403: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
        },
        operation_id="listarRevisiones",
    )
    def listar_revisiones(
        proyecto_id: UUID = Query(alias="proyectoId"),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> ListaRevisiones:
        _exigir_scope(usuario, "revisiones.read")

        def consultar(estado: EstadoDatos) -> ListaRevisiones:
            _exigir_alumno_o_profesor(estado, usuario, proyecto_id)
            revision = estado.revisiones.get(str(proyecto_id))
            return ListaRevisiones(items=[revision] if revision is not None else [])

        return almacen.consultar(consultar)

    @app.post(
        "/revisiones",
        response_model=Revision,
        status_code=201,
        dependencies=[Depends(_documentar_correlacion)],
        responses={
            201: {"headers": _CABECERA_CORRELACION},
            400: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            401: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            403: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            409: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            503: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
        },
        operation_id="crearRevision",
    )
    async def crear_revision(
        peticion: Request,
        nueva_revision: NuevaRevision,
        respuesta: Response,
        idempotency_key: str = Header(
            min_length=8,
            max_length=128,
            alias="Idempotency-Key",
        ),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> Revision | JSONResponse:
        _exigir_scope(usuario, "revisiones.write")
        _exigir_scope(usuario, "proyectos.read")
        try:
            datos_originales = json.loads(
                await peticion.body(),
                parse_float=Decimal,
            )
            nueva_revision = NuevaRevision.model_validate(datos_originales)
        except (json.JSONDecodeError, TypeError, ValidationError) as error:
            raise HTTPException(
                status_code=400,
                detail={"code": "DATOS_INVALIDOS", "message": "Datos no válidos"},
            ) from error

        _exigir_profesor_asignado(
            almacen.consultar(lambda estado: estado),
            usuario,
            nueva_revision.proyecto_id,
        )

        clave = f"{usuario.sub}:revisiones:{idempotency_key}"
        huella = _huella_solicitud(nueva_revision)
        id_proyecto = str(nueva_revision.proyecto_id)

        # Conserva también los conflictos de negocio para reproducir la primera respuesta.
        def guardar_conflicto_idempotente(codigo: str, mensaje: str) -> JSONResponse:
            cuerpo_error = ErrorRespuesta(
                code=codigo,
                message=mensaje,
                correlationId=peticion.state.id_correlacion,
            ).model_dump(by_alias=True)
            try:
                almacen.actualizar(
                    lambda estado: estado.claves_idempotencia.__setitem__(
                        clave,
                        RegistroIdempotencia(
                            huella_solicitud=huella,
                            codigo_http=409,
                            cuerpo_respuesta=cuerpo_error,
                        ),
                    )
                )
            except OSError as error:
                _LOGGER.exception("No se pudo persistir la respuesta idempotente")
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "ALMACEN_NO_DISPONIBLE",
                        "message": "No se pudo guardar el resultado de la petición",
                    },
                ) from error
            return JSONResponse(status_code=409, content=cuerpo_error)

        async with app.state.bloqueo_creacion:
            existente = almacen.consultar(
                lambda estado: (
                    estado.claves_idempotencia.get(clave),
                    estado.revisiones.get(id_proyecto),
                    estado.copia_asignaciones.get(id_proyecto),
                )
            )
            registro, revision_existente, asignacion = existente
            if asignacion is None or asignacion.profesor_id != usuario.sub:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "PERMISO_DENEGADO",
                        "message": "Solo el profesor asignado puede calificar el proyecto",
                    },
                )
            if registro is not None:
                if registro.huella_solicitud != huella:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "IDEMPOTENCY_KEY_REUSADA",
                            "message": "La clave de idempotencia ya se usó con otros datos",
                        },
                    )
                if registro.codigo_http == 201:
                    respuesta.status_code = registro.codigo_http
                    return Revision.model_validate(registro.cuerpo_respuesta)
                return JSONResponse(
                    status_code=registro.codigo_http,
                    content=registro.cuerpo_respuesta,
                )
            if revision_existente is not None:
                return guardar_conflicto_idempotente(
                    "REVISION_YA_EXISTE",
                    "El proyecto ya tiene una revisión",
                )
            if not app.state.proyectos_url:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "PROYECTOS_NO_DISPONIBLE",
                        "message": "Inténtalo de nuevo en unos segundos",
                    },
                )

            try:
                consulta = await asyncio.to_thread(
                    _llamar_a_proyectos,
                    app,
                    "GET",
                    f"/proyectos/{id_proyecto}",
                    usuario.token,
                    peticion.state.id_correlacion,
                )
            except httpx.HTTPError as error:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "PROYECTOS_NO_DISPONIBLE",
                        "message": "Inténtalo de nuevo en unos segundos",
                    },
                ) from error
            if not 200 <= consulta.status_code < 300:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "PROYECTOS_NO_DISPONIBLE",
                        "message": "Inténtalo de nuevo en unos segundos",
                    },
                )
            try:
                proyecto = consulta.json()
            except ValueError as error:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "PROYECTOS_NO_DISPONIBLE",
                        "message": "Inténtalo de nuevo en unos segundos",
                    },
                ) from error
            if not isinstance(proyecto, dict):
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "PROYECTOS_NO_DISPONIBLE",
                        "message": "Inténtalo de nuevo en unos segundos",
                    },
                )
            if proyecto.get("estado") != "TERMINADO":
                return guardar_conflicto_idempotente(
                    "PROYECTO_NO_TERMINADO",
                    "El proyecto aún no está terminado",
                )

            revision = Revision(
                id=uuid4(),
                proyectoId=nueva_revision.proyecto_id,
                profesorId=usuario.sub,
                nota=nueva_revision.nota,
                comentario=nueva_revision.comentario,
                creadaEn=datetime.now(timezone.utc),
            )
            cuerpo = revision.model_dump(mode="json", by_alias=True)

            def guardar(estado: EstadoDatos) -> None:
                asignacion_actual = estado.copia_asignaciones.get(id_proyecto)
                if (
                    asignacion_actual is None
                    or asignacion_actual.profesor_id != usuario.sub
                ):
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "PERMISO_DENEGADO",
                            "message": "Solo el profesor asignado puede calificar el proyecto",
                        },
                    )
                if id_proyecto in estado.revisiones:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "REVISION_YA_EXISTE",
                            "message": "El proyecto ya tiene una revisión",
                        },
                    )
                registro_actual = estado.claves_idempotencia.get(clave)
                if registro_actual is not None:
                    if registro_actual.huella_solicitud != huella:
                        raise HTTPException(
                            status_code=409,
                            detail={
                                "code": "IDEMPOTENCY_KEY_REUSADA",
                                "message": "La clave de idempotencia ya se usó con otros datos",
                            },
                        )
                    return
                estado.revisiones[id_proyecto] = revision
                estado.claves_idempotencia[clave] = RegistroIdempotencia(
                    huella_solicitud=huella,
                    codigo_http=201,
                    cuerpo_respuesta=cuerpo,
                )
                estado.notificaciones_pendientes[id_proyecto] = NotificacionPendiente(
                    proyecto_id=nueva_revision.proyecto_id,
                    calificacion_final=nueva_revision.nota,
                    revision_id=revision.id,
                    correlation_id=peticion.state.id_correlacion,
                )

            try:
                almacen.actualizar(guardar)
            except OSError as error:
                _LOGGER.exception("No se pudo persistir la revisión")
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "ALMACEN_NO_DISPONIBLE",
                        "message": "No se pudo guardar la revisión",
                    },
                ) from error

        await asyncio.to_thread(_entregar_notificacion, app, id_proyecto)
        return revision

    @app.post(
        "/interno/eventos",
        status_code=204,
        dependencies=[Depends(_documentar_correlacion)],
        responses={
            204: {"headers": _CABECERA_CORRELACION},
            400: {"model": ErrorRespuesta, "headers": _CABECERA_CORRELACION},
            401: {
                "model": ErrorRespuesta,
                "description": "Firma inválida.",
                "headers": _CABECERA_CORRELACION,
            },
            503: {
                "model": ErrorRespuesta,
                "description": "Error transitorio de configuración o persistencia; el bus reintenta.",
                "headers": _CABECERA_CORRELACION,
            },
        },
        operation_id="recibirEvento",
    )
    async def recibir_evento(peticion: Request, evento: EventoAsignacion) -> Response:
        secreto = app.state.secreto_hmac
        if not secreto:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "SEGURIDAD_NO_CONFIGURADA",
                    "message": "No está configurado HMAC_SECRET para verificar eventos",
                },
            )
        sobre = await peticion.json()
        if not isinstance(sobre, dict) or not _firma_evento_valida(sobre, secreto):
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "FIRMA_INVALIDA",
                    "message": "La firma del evento no es válida",
                },
            )
        try:
            almacen.actualizar(
                lambda estado: _aplicar_evento_asignacion(estado, evento)
            )
        except OSError as error:
            _LOGGER.exception("No se pudo persistir el evento de asignación")
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "ALMACEN_NO_DISPONIBLE",
                    "message": "No se pudo guardar el evento",
                },
            ) from error
        return Response(status_code=204)

    # Normaliza la correlación y la devuelve también en la cabecera de respuesta.
    @app.middleware("http")
    async def agregar_id_correlacion(peticion: Request, call_next):
        id_correlacion = peticion.headers.get("X-Correlation-Id", "")
        if not _PATRON_ID_CORRELACION.fullmatch(id_correlacion):
            id_correlacion = str(uuid.uuid4())
        peticion.state.id_correlacion = id_correlacion
        respuesta_http = await call_next(peticion)
        respuesta_http.headers["X-Correlation-Id"] = id_correlacion
        return respuesta_http

    # Expone la disponibilidad del fichero sin filtrar información interna.
    @app.get(
        "/health",
        response_model=RespuestaSalud,
        dependencies=[Depends(_documentar_correlacion)],
        responses={
            200: {"headers": _CABECERA_CORRELACION},
            503: {"model": RespuestaSalud, "headers": _CABECERA_CORRELACION},
        },
        operation_id="comprobarSalud",
    )
    async def comprobar_salud() -> RespuestaSalud | JSONResponse:
        # La instancia está lista cuando el almacenamiento y la configuración están disponibles.
        configuracion_completa = all(
            (
                app.state.secreto_hmac,
                app.state.proyectos_url,
                app.state.token_servicio_proyectos,
                os.environ.get("JWT_PUBLIC_KEY_PEM"),
                os.environ.get("JWT_ISSUER"),
                os.environ.get("JWT_AUDIENCE"),
            )
        )
        if not almacen.esta_disponible() or not configuracion_completa:
            return JSONResponse(
                status_code=503,
                content={"status": "degradado", "servicio": "revisiones"},
            )
        return RespuestaSalud(status="ok", servicio="revisiones")

    # Elimina el 422 implícito de FastAPI porque este servicio valida con 400.
    def generar_openapi() -> dict[str, object]:
        if app.openapi_schema is None:
            esquema = get_openapi(
                title=app.title,
                version=app.version,
                routes=app.routes,
            )
            for operaciones in esquema.get("paths", {}).values():
                for nombre, operacion in operaciones.items():
                    if nombre in {"get", "post", "put", "patch", "delete", "options", "head"}:
                        operacion.get("responses", {}).pop("422", None)
            app.openapi_schema = esquema
        return app.openapi_schema

    app.openapi = generar_openapi
    return app


app = crear_aplicacion()


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("REVISIONES_PORT", "8004")),
    )
