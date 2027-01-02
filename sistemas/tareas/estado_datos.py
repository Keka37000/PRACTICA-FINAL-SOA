from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .validacion_datos import NotificacionTerminarProyecto, Tarea


# Exige secuencias positivas en los registros de eventos.
SecuenciaDatos = Annotated[int, Field(ge=1)]


# Define el formato interno común del documento persistido.
class ModeloDatos(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Guarda los datos necesarios para reconstruir el plan y sus tareas.
class PlanDatos(ModeloDatos):
    proyecto_id: UUID
    alumno_id: str = Field(min_length=1, max_length=64)
    estado: Literal["PREPARACION", "PUBLICADO", "TERMINADO"]
    tareas: list[Tarea] = Field(default_factory=list)


# Conserva la copia local de la asignación vigente para cada proyecto.
class AsignacionDatos(ModeloDatos):
    profesor_id: str | None = Field(min_length=1, max_length=64)
    asignacion_id: UUID | None


# Registra los datos mínimos para descartar eventos duplicados o atrasados.
class EventoProcesado(ModeloDatos):
    tipo: Literal["ProyectoAsignado", "AsignacionCancelada"]
    proyecto_id: UUID
    secuencia: int = Field(ge=1)


# Almacena el resultado necesario para reproducir una petición idempotente.
class RegistroIdempotencia(ModeloDatos):
    huella_solicitud: str = Field(pattern=r"^[0-9a-f]{64}$")
    codigo_http: int = Field(ge=200, le=599)
    cuerpo_respuesta: dict[str, object]


# Guarda el aviso pendiente hasta que pueda entregarse a Proyectos.
class NotificacionPendiente(ModeloDatos):
    proyecto_id: UUID
    payload: NotificacionTerminarProyecto


# Agrupa todos los datos de Tareas en una única raíz persistible.
class EstadoDatos(ModeloDatos):
    planes: dict[str, PlanDatos] = Field(default_factory=dict)
    claves_idempotencia: dict[str, RegistroIdempotencia] = Field(default_factory=dict)
    copia_asignaciones: dict[str, AsignacionDatos] = Field(default_factory=dict)
    eventos_procesados: dict[str, EventoProcesado] = Field(default_factory=dict)
    secuencias_por_proyecto: dict[str, SecuenciaDatos] = Field(default_factory=dict)
    notificaciones_pendientes: dict[str, NotificacionPendiente] = Field(default_factory=dict)
