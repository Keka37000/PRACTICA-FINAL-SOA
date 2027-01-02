from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from .validacion_datos import Revision


# Rechaza documentos locales incompatibles y conserva sus tipos en disco.
class ModeloDatos(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AsignacionDatos(ModeloDatos):
    asignacion_id: UUID
    profesor_id: Annotated[StrictStr, Field(min_length=1, max_length=64)]
    alumno_id: Annotated[StrictStr, Field(min_length=1, max_length=64)]


class EventoProcesado(ModeloDatos):
    tipo: Literal["ProyectoAsignado", "AsignacionCancelada"]
    proyecto_id: UUID
    secuencia: Annotated[StrictInt, Field(ge=1)]


class RegistroIdempotencia(ModeloDatos):
    huella_solicitud: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    codigo_http: Annotated[StrictInt, Field(ge=200, le=599)]
    cuerpo_respuesta: dict[str, object]


class NotificacionPendiente(ModeloDatos):
    proyecto_id: UUID
    calificacion_final: Decimal
    revision_id: UUID
    correlation_id: StrictStr


class EstadoDatos(ModeloDatos):
    revisiones: dict[str, Revision] = Field(default_factory=dict)
    claves_idempotencia: dict[str, RegistroIdempotencia] = Field(default_factory=dict)
    copia_asignaciones: dict[str, AsignacionDatos] = Field(default_factory=dict)
    eventos_procesados: dict[str, EventoProcesado] = Field(default_factory=dict)
    secuencias_por_proyecto: dict[str, Annotated[StrictInt, Field(ge=1)]] = Field(
        default_factory=dict
    )
    notificaciones_pendientes: dict[str, NotificacionPendiente] = Field(default_factory=dict)
