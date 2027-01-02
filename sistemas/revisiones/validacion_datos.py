from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_serializer,
    field_validator,
    WithJsonSchema,
)


# Mantiene la nota como decimal exacto y la publica como número JSON.
NotaContrato = Annotated[
    Decimal,
    Field(ge=0, le=10, multiple_of=Decimal("0.01")),
    WithJsonSchema(
        {
            "type": "number",
            "minimum": 0,
            "maximum": 10,
            "multipleOf": 0.01,
        }
    ),
]


def _exigir_instante_texto(valor: object) -> object:
    if not isinstance(valor, str):
        raise ValueError("Debe ser una fecha y hora en formato de texto")
    return valor


def _exigir_version_uno(valor: object) -> object:
    if type(valor) is not int or valor != 1:
        raise ValueError("La versión del evento debe ser 1")
    return valor


# Mantiene los errores y los modelos HTTP conforme al contrato.
class ModeloContrato(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RespuestaSalud(ModeloContrato):
    status: Literal["ok", "degradado"]
    servicio: Literal["revisiones"]


class ErrorRespuesta(ModeloContrato):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    message: str
    correlation_id: str = Field(alias="correlationId")


# Valida entradas y salidas públicas con rechazo de campos adicionales.
class NuevaRevision(ModeloContrato):
    proyecto_id: UUID = Field(alias="proyectoId")
    nota: NotaContrato
    comentario: Annotated[StrictStr, Field(min_length=1, max_length=2000)]

    @field_validator("nota", mode="before")
    @classmethod
    def validar_tipo_nota(cls, valor: object) -> object:
        if isinstance(valor, bool) or not isinstance(valor, (int, float, Decimal)):
            raise ValueError("La nota debe ser un número")
        return valor


class Revision(ModeloContrato):
    id: UUID
    proyecto_id: UUID = Field(alias="proyectoId")
    profesor_id: StrictStr = Field(alias="profesorId", min_length=1, max_length=64)
    nota: NotaContrato
    comentario: Annotated[StrictStr, Field(min_length=1, max_length=2000)]
    creada_en: datetime = Field(alias="creadaEn")

    @field_serializer("nota", when_used="json")
    def serializar_nota(self, valor: Decimal) -> float:
        return float(valor)


class ListaRevisiones(ModeloContrato):
    items: list[Revision] = Field(max_length=1)


# Modela los sobres firmados de asignación y cancelación publicados por el bus.
class DatosProyectoAsignado(ModeloContrato):
    asignacion_id: UUID = Field(alias="asignacionId")
    proyecto_id: UUID = Field(alias="proyectoId")
    profesor_id: Annotated[StrictStr, Field(alias="profesorId", min_length=1, max_length=64)]
    alumno_id: Annotated[StrictStr, Field(alias="alumnoId", min_length=1, max_length=64)]


class DatosAsignacionCancelada(ModeloContrato):
    asignacion_id: UUID = Field(alias="asignacionId")
    proyecto_id: UUID = Field(alias="proyectoId")
    profesor_id: Annotated[StrictStr, Field(alias="profesorId", min_length=1, max_length=64)]
    alumno_id: Annotated[
        StrictStr | None,
        Field(alias="alumnoId", min_length=1, max_length=64),
    ]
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
    secuencia: Annotated[StrictInt, Field(ge=1)]
    version: Literal[1]
    occurred_at: Annotated[datetime, BeforeValidator(_exigir_instante_texto)] = Field(
        alias="occurredAt"
    )
    correlation_id: Annotated[
        StrictStr,
        Field(alias="correlationId", pattern=r"^[A-Za-z0-9._:-]{1,128}$"),
    ]
    signature: Annotated[StrictStr, Field(pattern=r"^sha256=[0-9a-f]{64}$")]

    @field_validator("version", mode="before")
    @classmethod
    def validar_version(cls, valor: object) -> object:
        return _exigir_version_uno(valor)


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
