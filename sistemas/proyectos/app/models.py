from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class EstadoProyecto(str, Enum):
    ENTREGADO = "ENTREGADO"
    ASIGNADO = "ASIGNADO"
    TERMINADO = "TERMINADO"
    CALIFICADO = "CALIFICADO"


class EstadoAntiplagio(str, Enum):
    PENDIENTE_ANALISIS = "PENDIENTE_ANALISIS"
    EN_PROCESO = "EN_PROCESO"
    COMPLETADO = "COMPLETADO"
    ERROR = "ERROR"


class ResultadoAntiplagio(BaseModel):
    estado: EstadoAntiplagio = EstadoAntiplagio.PENDIENTE_ANALISIS
    porcentaje_similitud: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    informe_id: Optional[str] = None
    analizado_en: Optional[datetime] = None


class EventoHistorial(BaseModel):
    estado: str
    motivo: str
    actor: str
    timestamp: datetime


class ProyectoCreateRequest(BaseModel):
    titulo: str = Field(..., min_length=3, max_length=150)
    descripcion: str = Field(default="", max_length=2000)
    repositorio_url: Optional[str] = Field(default=None, max_length=500)
    alumno_id: Optional[str] = Field(
        default=None,
        description="Ignorado para alumnos (se toma sub del JWT).",
    )


class ProyectoResponse(BaseModel):
    id: str
    titulo: str
    descripcion: str
    repositorio_url: Optional[str] = None
    alumno_id: str
    profesor_id: Optional[str] = None
    asignacion_id: Optional[str] = None
    estado: EstadoProyecto
    calificacion_final: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    antiplagio: ResultadoAntiplagio
    creado_en: datetime
    actualizado_en: datetime
    historial_estados: list[EventoHistorial] = Field(default_factory=list)


class SagaAsignarRequest(BaseModel):
    asignacion_id: str = Field(..., min_length=2, max_length=100)
    profesor_id: str = Field(..., min_length=2, max_length=100)


class SagaCompensarRequest(BaseModel):
    asignacion_id: str = Field(..., min_length=2, max_length=100)
    motivo: str = Field(..., min_length=2, max_length=500)


class TerminarProyectoRequest(BaseModel):
    motivo: str = Field(
        default="Todas las tareas del plan han sido completadas", max_length=500
    )


class CalificarProyectoRequest(BaseModel):
    calificacion_final: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    revision_id: Optional[str] = Field(default=None, max_length=100)
    motivo: str = Field(
        default="Proyecto calificado por el profesor supervisor", max_length=500
    )


class WebhookAntiplagioRequest(BaseModel):
    proyecto_id: str = Field(..., min_length=2, max_length=100)
    porcentaje_similitud: float = Field(..., ge=0.0, le=100.0)
    estado: EstadoAntiplagio = EstadoAntiplagio.COMPLETADO
    informe_id: Optional[str] = Field(default=None, max_length=100)


class EventoAsignacionPayload(BaseModel):
    proyecto_id: str = Field(..., min_length=2, max_length=100)
    profesor_id: Optional[str] = None
    asignacion_id: Optional[str] = None


class EventoESBRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=128)
    tipo: Literal["ProyectoAsignado", "AsignacionCancelada"]
    secuencia: int = Field(..., ge=1)
    timestamp: Optional[datetime] = None
    payload: EventoAsignacionPayload
