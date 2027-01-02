import hashlib
import hmac
import json
import logging
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncGenerator, Callable, TypeVar
from uuid import UUID, uuid4

import uvicorn
import jwt
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Path as FastAPIPath,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .estado_datos import (
    AsignacionDatos,
    EstadoDatos,
    EventoProcesado,
    NotificacionPendiente,
    PlanDatos,
    RegistroIdempotencia,
)
from .validacion_datos import (
    ErrorRespuesta,
    EventoAsignacion,
    EventoProyectoAsignado,
    NuevaTarea,
    NotificacionTerminarProyecto,
    NuevoPlan,
    Plan,
    RespuestaSalud,
    Tarea,
)


_PATRON_ID_CORRELACION = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_LOGGER = logging.getLogger("tareas")
# Conserva el tipo de retorno de la operación recibida por el almacén.
_TipoResultado = TypeVar("_TipoResultado")
_ESQUEMA_BEARER = HTTPBearer(auto_error=False, scheme_name="bearerAuth")


@dataclass(frozen=True)
class UsuarioAutenticado:
    sub: str
    role: str
    scopes: frozenset[str]


# Verifica localmente los JWT emitidos por el IdP hasta que exista el módulo compartido.
def obtener_usuario_autenticado(
    credenciales: HTTPAuthorizationCredentials | None = Depends(_ESQUEMA_BEARER),
) -> UsuarioAutenticado:
    if credenciales is None:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "NO_AUTENTICADO",
                "message": "Se requiere un token Bearer válido",
            },
        )
    clave_publica = os.environ.get("JWT_PUBLIC_KEY_PEM")
    emisor = os.environ.get("JWT_ISSUER")
    audiencia = os.environ.get("JWT_AUDIENCE")
    if not clave_publica or not emisor or not audiencia:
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
            clave_publica,
            algorithms=["RS256"],
            issuer=emisor,
            audience=audiencia,
            options={"require": ["sub", "role", "scope", "iss", "aud", "exp"]},
        )
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "NO_AUTENTICADO",
                "message": "El token Bearer no es válido",
            },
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
    if not isinstance(sub, str) or not sub or not isinstance(role, str) or not role:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "NO_AUTENTICADO",
                "message": "El token no contiene claims válidas",
            },
        )
    if isinstance(scope, str):
        scopes = frozenset(scope.split())
    elif isinstance(scope, list) and all(isinstance(item, str) for item in scope):
        scopes = frozenset(scope)
    else:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "NO_AUTENTICADO",
                "message": "El token no contiene scopes válidos",
            },
        )
    return UsuarioAutenticado(sub=sub, role=role, scopes=scopes)


def _exigir_scope(usuario: UsuarioAutenticado, scope: str) -> None:
    if scope not in usuario.scopes:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "PERMISO_DENEGADO",
                "message": "El usuario no tiene el permiso requerido",
            },
        )


# Solo permite a servicios internos abrir o compensar planes de la saga.
def obtener_usuario_servicio(
    usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
) -> UsuarioAutenticado:
    if usuario.role != "servicio":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "PERMISO_DENEGADO",
                "message": "Solo un servicio puede ejecutar esta operación",
            },
        )
    _exigir_scope(usuario, "tareas.planes")
    return usuario


def _exigir_profesor_asignado(
    estado: EstadoDatos,
    usuario: UsuarioAutenticado,
    id_proyecto: UUID,
) -> None:
    asignacion = estado.copia_asignaciones.get(str(id_proyecto))
    if (
        usuario.role != "profesor"
        or asignacion is None
        or asignacion.profesor_id != usuario.sub
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "PERMISO_DENEGADO",
                "message": "Solo el profesor asignado puede realizar esta operación",
            },
        )


def _representar_plan(plan_datos: PlanDatos) -> Plan:
    return Plan(
        proyectoId=plan_datos.proyecto_id,
        estado=plan_datos.estado,
        tareas=plan_datos.tareas,
    )


# Verifica la firma canónica definida para los eventos del bus.
# Delegar esta comprobación en la librería común de seguridad cuando exista.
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
    firma_esperada = "sha256=" + hmac.new(
        secreto.encode("utf-8"),
        contenido,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(firma_esperada, firma)


# Aplica eventos únicos y ordenados a la copia local de asignaciones.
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
            profesor_id=evento.data.profesor_id,
            asignacion_id=evento.data.asignacion_id,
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


def _huella_solicitud_tarea(nueva_tarea: NuevaTarea) -> str:
    contenido = json.dumps(
        nueva_tarea.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(contenido).hexdigest()


# Gestiona la lectura, escritura e inicialización del almacenamiento JSON.
class AlmacenJson:
    # Inicializa el almacenamiento con la ruta del fichero de datos.
    def __init__(self, ruta: Path, ruta_temporal: Path) -> None:
        self.ruta = ruta
        self.ruta_temporal = ruta_temporal
        self._bloqueo = threading.RLock()
        self._estado: EstadoDatos | None = None

    # Crea el directorio y el fichero si no existen, o comprueba su validez.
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

    # Devuelve una copia serializable del estado que se cargó al arrancar.
    def leer(self) -> dict[str, object]:
        with self._bloqueo:
            return self._obtener_estado().model_dump(mode="json")

    def consultar(
        self,
        consulta: Callable[[EstadoDatos], _TipoResultado],
    ) -> _TipoResultado:
        with self._bloqueo:
            estado_copiado = self._obtener_estado().model_copy(deep=True)
            return consulta(estado_copiado)

    # Valida una sustitución completa y actualiza disco y memoria en ese orden.
    def escribir(self, datos: dict[str, object]) -> None:
        with self._bloqueo:
            estado = EstadoDatos.model_validate(datos)
            self._guardar_estado(estado)
            self._estado = estado

    # Aplica una operación a una copia y la publica solo después de persistirla.
    def actualizar(
        self,
        operacion: Callable[[EstadoDatos], _TipoResultado],
    ) -> _TipoResultado:
        with self._bloqueo:
            estado_actual = self._obtener_estado()
            estado_nuevo = estado_actual.model_copy(deep=True)
            resultado = operacion(estado_nuevo)
            self._guardar_estado(estado_nuevo)
            self._estado = estado_nuevo
            return resultado

    # Comprueba que las rutas de almacenamiento siguen disponibles sin releer el JSON.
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

    # Exige que el ciclo de vida haya cargado antes el estado en memoria.
    def _obtener_estado(self) -> EstadoDatos:
        if self._estado is None:
            raise RuntimeError("El almacenamiento de Tareas no se ha inicializado")
        return self._estado

    # Lee el JSON original durante la inicialización y rechaza raíces no objeto.
    def _leer_archivo(self) -> dict[str, object]:
        with self.ruta.open("r", encoding="utf-8") as archivo_datos:
            datos = json.load(archivo_datos)
        if not isinstance(datos, dict):
            raise ValueError("El fichero de datos de Tareas debe contener un objeto JSON")
        return datos

    # Serializa el estado y reemplaza el fichero de manera atómica.
    def _guardar_estado(self, estado: EstadoDatos) -> None:
        datos = estado.model_dump(mode="json")
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self.ruta_temporal.parent.mkdir(parents=True, exist_ok=True)
        with self.ruta_temporal.open("w", encoding="utf-8") as archivo_datos:
            json.dump(datos, archivo_datos, ensure_ascii=False, indent=2)
            archivo_datos.write("\n")
        os.replace(self.ruta_temporal, self.ruta)


# Crea y configura la aplicación FastAPI y su almacenamiento.
def crear_aplicacion(ruta_datos: Path | None = None):
    ruta_configurada = os.environ.get("DATA_FILE")
    directorio_datos = Path(__file__).resolve().parents[2] / "datos"
    ruta_almacen = ruta_datos or (
        Path(ruta_configurada)
        if ruta_configurada
        else directorio_datos / "base" / "tareas.json"
    )
    ruta_temporal = directorio_datos / "ejecucion" / "tareas.json.tmp"
    almacen = AlmacenJson(ruta_almacen, ruta_temporal)

    # Inicializa el almacenamiento durante el arranque de la aplicación.
    @asynccontextmanager
    async def ciclo_vida(_: FastAPI) -> AsyncGenerator[None, None]:
        try:
            almacen.inicializar()
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise RuntimeError(
                f"No se pudo inicializar el fichero de datos de Tareas: {almacen.ruta}"
            ) from error
        yield

    app = FastAPI(
        title="API de Tareas",
        version="1.0.0",
        lifespan=ciclo_vida,
    )
    app.state.almacen = almacen
    app.state.secreto_hmac = os.environ.get("HMAC_SECRET")
    # La validación JWT local es temporal, mientras se implementa la biblioteca compartida.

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
        return JSONResponse(
            status_code=error.status_code,
            content=cuerpo.model_dump(by_alias=True),
        )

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
        return JSONResponse(
            status_code=400,
            content=cuerpo.model_dump(by_alias=True),
        )

    @app.get(
        "/tareas",
        response_model=Plan,
        responses={
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "Permiso denegado."},
            404: {"model": ErrorRespuesta, "description": "El plan no existe o no está publicado."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
        operation_id="obtenerPlan",
    )
    def obtener_plan(
        proyecto_id: UUID = Query(alias="proyectoId"),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> Plan:
        _exigir_scope(usuario, "tareas.read")

        def consultar_plan(estado: EstadoDatos) -> Plan:
            if usuario.role not in {"alumno", "profesor"}:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "PERMISO_DENEGADO",
                        "message": "Este rol no puede consultar tareas",
                    },
                )
            plan = estado.planes.get(str(proyecto_id))
            if plan is None:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "code": "PLAN_NO_PUBLICADO",
                        "message": "El plan todavía no está publicado",
                    },
                )

            if usuario.role == "profesor":
                _exigir_profesor_asignado(estado, usuario, proyecto_id)
            elif usuario.role == "alumno":
                if plan.alumno_id != usuario.sub:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "PERMISO_DENEGADO",
                            "message": "El usuario no es dueño del proyecto",
                        },
                    )
                if plan.estado == "PREPARACION":
                    raise HTTPException(
                        status_code=404,
                        detail={
                            "code": "PLAN_NO_PUBLICADO",
                            "message": "El plan todavía no está publicado",
                        },
                    )
            return _representar_plan(plan)

        return almacen.consultar(consultar_plan)

    @app.post(
        "/tareas",
        response_model=Tarea,
        status_code=201,
        responses={
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "Permiso denegado."},
            409: {"model": ErrorRespuesta, "description": "Conflicto de plan o idempotencia."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
        operation_id="crearTarea",
    )
    def crear_tarea(
        nueva_tarea: NuevaTarea,
        idempotency_key: str = Header(
            min_length=8,
            max_length=128,
            alias="Idempotency-Key",
        ),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> JSONResponse:
        _exigir_scope(usuario, "tareas.write")
        huella = _huella_solicitud_tarea(nueva_tarea)
        clave_idempotencia = f"{usuario.sub}:tareas:{idempotency_key}"

        def crear_en_estado(estado: EstadoDatos) -> tuple[int, dict[str, object]]:
            _exigir_profesor_asignado(estado, usuario, nueva_tarea.proyecto_id)
            registro = estado.claves_idempotencia.get(clave_idempotencia)
            if registro is not None:
                if registro.huella_solicitud != huella:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "IDEMPOTENCY_KEY_REUSADA",
                            "message": "La clave de idempotencia ya se usó con otros datos",
                        },
                    )
                return registro.codigo_http, registro.cuerpo_respuesta

            clave_proyecto = str(nueva_tarea.proyecto_id)
            plan = estado.planes.get(clave_proyecto)
            if plan is None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "PLAN_NO_ABIERTO",
                        "message": "El proyecto no tiene un plan de tareas abierto",
                    },
                )
            if plan.estado == "PUBLICADO":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "PLAN_PUBLICADO",
                        "message": "El plan ya está publicado y no admite nuevas tareas",
                    },
                )
            if plan.estado == "TERMINADO":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "PLAN_TERMINADO",
                        "message": "El plan ya está terminado y no admite nuevas tareas",
                    },
                )

            tarea = Tarea(
                id=uuid4(),
                proyectoId=nueva_tarea.proyecto_id,
                titulo=nueva_tarea.titulo,
                descripcion=nueva_tarea.descripcion,
                completada=False,
                creadaEn=datetime.now(timezone.utc),
            )
            plan.tareas.append(tarea)
            cuerpo_respuesta = tarea.model_dump(mode="json", by_alias=True)
            estado.claves_idempotencia[clave_idempotencia] = RegistroIdempotencia(
                huella_solicitud=huella,
                codigo_http=201,
                cuerpo_respuesta=cuerpo_respuesta,
            )
            return 201, cuerpo_respuesta

        codigo_http, cuerpo = almacen.actualizar(crear_en_estado)
        return JSONResponse(status_code=codigo_http, content=cuerpo)

    @app.post(
        "/tareas/planes/{proyectoId}/publicar",
        response_model=Plan,
        operation_id="publicarPlan",
        responses={
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "Permiso denegado."},
            404: {"model": ErrorRespuesta, "description": "El plan no existe."},
            409: {"model": ErrorRespuesta, "description": "El plan no contiene tareas."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
    )
    def publicar_plan(
        proyecto_id: UUID = FastAPIPath(alias="proyectoId"),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> Plan:
        _exigir_scope(usuario, "tareas.write")

        def publicar_en_estado(estado: EstadoDatos) -> Plan:
            plan = estado.planes.get(str(proyecto_id))
            if plan is None:
                raise HTTPException(
                    status_code=404,
                    detail={
                        "code": "PLAN_NO_ABIERTO",
                        "message": "El proyecto no tiene plan de tareas",
                    },
                )
            _exigir_profesor_asignado(estado, usuario, proyecto_id)
            if plan.estado == "PREPARACION":
                if not plan.tareas:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "PLAN_SIN_TAREAS",
                            "message": "Añade al menos una tarea antes de publicar el plan",
                        },
                    )
                plan.estado = "PUBLICADO"
            return _representar_plan(plan)

        return almacen.actualizar(publicar_en_estado)

    @app.post(
        "/tareas/{tareaId}/completar",
        response_model=Tarea,
        operation_id="completarTarea",
        responses={
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "Permiso denegado."},
            404: {"model": ErrorRespuesta, "description": "La tarea no existe."},
            409: {"model": ErrorRespuesta, "description": "El plan no está publicado."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
    )
    def completar_tarea(
        tarea_id: UUID = FastAPIPath(alias="tareaId"),
        usuario: UsuarioAutenticado = Depends(obtener_usuario_autenticado),
    ) -> Tarea:
        _exigir_scope(usuario, "tareas.write")

        def completar_en_estado(estado: EstadoDatos) -> Tarea:
            for plan in estado.planes.values():
                tarea = next(
                    (tarea for tarea in plan.tareas if tarea.id == tarea_id),
                    None,
                )
                if tarea is None:
                    continue
                if usuario.role != "alumno" or plan.alumno_id != usuario.sub:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "PERMISO_DENEGADO",
                            "message": "Solo el alumno dueño del proyecto puede completar tareas",
                        },
                    )
                if tarea.completada:
                    return tarea
                if plan.estado != "PUBLICADO":
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "PLAN_NO_PUBLICADO",
                            "message": "El profesor todavía no ha publicado el plan",
                        },
                    )

                tarea.completada = True
                if all(tarea_plan.completada for tarea_plan in plan.tareas):
                    plan.estado = "TERMINADO"
                    id_proyecto = str(plan.proyecto_id)
                    estado.notificaciones_pendientes.setdefault(
                        id_proyecto,
                        NotificacionPendiente(
                            proyecto_id=plan.proyecto_id,
                            payload=NotificacionTerminarProyecto(),
                        ),
                    )
                return tarea

            raise HTTPException(
                status_code=404,
                detail={
                    "code": "TAREA_NO_ENCONTRADA",
                    "message": "No existe la tarea",
                },
            )

        return almacen.actualizar(completar_en_estado)

    @app.post(
        "/interno/planes",
        response_model=Plan,
        status_code=201,
        responses={
            200: {"model": Plan, "description": "El plan ya existía para ese alumno."},
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "El token no es de servicio o no tiene scope."},
            409: {"model": ErrorRespuesta, "description": "El plan pertenece a otro alumno."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
        operation_id="abrirPlan",
        dependencies=[Depends(obtener_usuario_servicio)],
    )
    def abrir_plan(nuevo_plan: NuevoPlan, respuesta: Response) -> Plan:
        def abrir_en_estado(estado: EstadoDatos) -> tuple[int, PlanDatos]:
            clave_proyecto = str(nuevo_plan.proyecto_id)
            plan_existente = estado.planes.get(clave_proyecto)
            if plan_existente is not None:
                if plan_existente.alumno_id != nuevo_plan.alumno_id:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "PLAN_CONFLICTO",
                            "message": "El plan pertenece a otro alumno",
                        },
                    )
                return 200, plan_existente

            plan_nuevo = PlanDatos(
                proyecto_id=nuevo_plan.proyecto_id,
                alumno_id=nuevo_plan.alumno_id,
                estado="PREPARACION",
            )
            estado.planes[clave_proyecto] = plan_nuevo
            return 201, plan_nuevo

        codigo_http, plan_datos = almacen.actualizar(abrir_en_estado)
        respuesta.status_code = codigo_http
        return _representar_plan(plan_datos)

    @app.delete(
        "/interno/planes/{proyectoId}",
        status_code=204,
        operation_id="eliminarPlan",
        dependencies=[Depends(obtener_usuario_servicio)],
        responses={
            400: {"model": ErrorRespuesta, "description": "Datos no válidos."},
            401: {"model": ErrorRespuesta, "description": "Token ausente o inválido."},
            403: {"model": ErrorRespuesta, "description": "El token no es de servicio o no tiene scope."},
            503: {"model": ErrorRespuesta, "description": "Configuración JWT no disponible."},
        },
    )
    def eliminar_plan(
        proyecto_id: UUID = FastAPIPath(alias="proyectoId"),
    ) -> Response:
        almacen.actualizar(
            lambda estado: estado.planes.pop(str(proyecto_id), None)
        )
        return Response(status_code=204)

    @app.post(
        "/interno/eventos",
        status_code=204,
        responses={
            401: {"model": ErrorRespuesta, "description": "Firma inválida."},
            503: {"model": ErrorRespuesta, "description": "HMAC_SECRET no configurado."},
        },
        operation_id="recibirEvento",
    )
    async def recibir_evento(
        peticion: Request,
        evento: EventoAsignacion,
    ) -> Response:
        secreto_hmac = app.state.secreto_hmac
        if not secreto_hmac:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "SEGURIDAD_NO_CONFIGURADA",
                    "message": "No está configurado HMAC_SECRET para verificar eventos",
                },
            )

        sobre = await peticion.json()
        if not isinstance(sobre, dict) or not _firma_evento_valida(sobre, secreto_hmac):
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "FIRMA_INVALIDA",
                    "message": "La firma del evento no es válida",
                },
            )

        almacen.actualizar(
            lambda estado: _aplicar_evento_asignacion(estado, evento)
        )
        return Response(status_code=204)

    # Middleware que gestiona el identificador de correlación de cada petición.
    @app.middleware("http")
    async def agregar_id_correlacion(peticion: Request, call_next):
        id_correlacion = peticion.headers.get("X-Correlation-Id", "")

        if not _PATRON_ID_CORRELACION.fullmatch(id_correlacion):
            id_correlacion = str(uuid.uuid4())
        peticion.state.id_correlacion = id_correlacion
        respuesta = await call_next(peticion)
        respuesta.headers["X-Correlation-Id"] = id_correlacion
        return respuesta

    # Endpoint que comprueba la disponibilidad y el estado del servicio.
    @app.get(
        "/health",
        response_model=RespuestaSalud,
        responses={503: {"model": RespuestaSalud, "description": "No está listo."}},
        operation_id="comprobarSalud",
    )
    async def comprobar_salud() -> RespuestaSalud | JSONResponse:
        try:
            # Comprueba el estado cargado y la disponibilidad de sus rutas.
            if not almacen.esta_disponible():
                raise OSError("El fichero de datos de Tareas no está disponible")
        except OSError:
            # Devuelve un error 503 si el almacenamiento no está disponible.
            return JSONResponse(
                status_code=503,
                content={"status": "degradado", "servicio": "tareas"},
            )
        # Devuelve el estado correcto si la comprobación se supera.
        return RespuestaSalud(status="ok", servicio="tareas")

    return app


# Crea la instancia principal de la aplicación.
app = crear_aplicacion()


# Ejecuta el servidor Uvicorn cuando el archivo se inicia directamente.
if __name__ == "__main__":
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("TAREAS_PORT", "8003")),
    )