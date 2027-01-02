from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModeloContrato(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RespuestaSalud(ModeloContrato):
    status: Literal["ok", "degradado"]
    servicio: str


class ErrorRespuesta(ModeloContrato):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    message: str
    correlation_id: str = Field(alias="correlationId")


class Tarea(ModeloContrato):
    id: UUID
    proyecto_id: UUID = Field(alias="proyectoId")
    titulo: str = Field(min_length=1, max_length=120)
    descripcion: str = Field(max_length=2000)
    completada: bool
    creada_en: datetime = Field(alias="creadaEn")


class NuevaTarea(ModeloContrato):
    proyecto_id: UUID = Field(alias="proyectoId")
    titulo: str = Field(min_length=1, max_length=120)
    descripcion: str = Field(default="", max_length=2000)


class NuevoPlan(ModeloContrato):
    proyecto_id: UUID = Field(alias="proyectoId")
    alumno_id: str = Field(alias="alumnoId", min_length=1, max_length=64)


class Plan(ModeloContrato):
    proyecto_id: UUID = Field(alias="proyectoId")
    estado: Literal["PREPARACION", "PUBLICADO", "TERMINADO"]
    tareas: list[Tarea]


class NotificacionTerminarProyecto(ModeloContrato):
    motivo: str = Field(
        default="Todas las tareas del plan han sido completadas",
        min_length=1,
        max_length=2000,
    )


class DatosProyectoAsignado(ModeloContrato):
    asignacion_id: UUID = Field(alias="asignacionId")
    proyecto_id: UUID = Field(alias="proyectoId")
    profesor_id: str = Field(alias="profesorId", min_length=1, max_length=64)
    alumno_id: str = Field(alias="alumnoId", min_length=1, max_length=64)


class DatosAsignacionCancelada(ModeloContrato):
    asignacion_id: UUID = Field(alias="asignacionId")
    proyecto_id: UUID = Field(alias="proyectoId")
    profesor_id: str = Field(alias="profesorId", min_length=1, max_length=64)
    alumno_id: str | None = Field(alias="alumnoId", min_length=1, max_length=64)
    motivo: Literal[
        "CUPO_AGOTADO",
        "PROFESORADO_NO_DISPONIBLE",
        "PROYECTO_NO_ASIGNABLE",
        "PROYECTOS_NO_DISPONIBLE",
        "TAREAS_NO_DISPONIBLES",
        "ERROR_INTERNO",
    ]


class EventoBase(ModeloContrato):
    id: UUID
    secuencia: int = Field(ge=1)
    version: Literal[1]
    occurred_at: datetime = Field(alias="occurredAt")
    correlation_id: str = Field(
        alias="correlationId",
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
    )
    signature: str = Field(pattern=r"^sha256=[0-9a-f]{64}$")


class EventoProyectoAsignado(EventoBase):
    type: Literal["ProyectoAsignado"]
    data: DatosProyectoAsignado


class EventoAsignacionCancelada(EventoBase):
    type: Literal["AsignacionCancelada"]
    data: DatosAsignacionCancelada


EventoAsignacion = Annotated[
    EventoProyectoAsignado | EventoAsignacionCancelada,
    Field(discriminator="type"),
]
