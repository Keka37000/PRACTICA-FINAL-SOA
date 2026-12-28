import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator, Literal

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel


_PATRON_ID_CORRELACION = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


# Define la estructura de las respuestas del endpoint de salud.
class RespuestaSalud(BaseModel):
    status: Literal["ok", "degradado"]
    servicio: str


# Gestiona la lectura, escritura e inicialización del almacenamiento JSON.
class AlmacenJson:
    # Inicializa el almacenamiento con la ruta del fichero de datos.
    def __init__(self, ruta: Path) -> None:
        self.ruta = ruta

    # Crea el directorio y el fichero si no existen, o comprueba su validez.
    def inicializar(self) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        if not self.ruta.exists():
            self.escribir({})
        else:
            self.leer()

    # Lee el fichero JSON y comprueba que contiene un objeto de tipo diccionario.
    def leer(self) -> dict[str, object]:
        with self.ruta.open("r", encoding="utf-8") as archivo_datos:
            datos = json.load(archivo_datos)
        if not isinstance(datos, dict):
            raise ValueError("El fichero de datos de Tareas debe contener un objeto JSON")
        return datos

    # Escribe los datos en un fichero temporal y sustituye el fichero original para no perder ni modificar sus datos.
    def escribir(self, datos: dict[str, object]) -> None:
        ruta_temporal = self.ruta.with_suffix(f"{self.ruta.suffix}.tmp")
        with ruta_temporal.open("w", encoding="utf-8") as archivo_datos:
            json.dump(datos, archivo_datos, ensure_ascii=False, indent=2)
            archivo_datos.write("\n")
        os.replace(ruta_temporal, self.ruta)


# Crea y configura la aplicación FastAPI y su almacenamiento.
def crear_aplicacion(ruta_datos: Path | None = None):
    ruta_configurada = os.environ.get("DATA_FILE")
    ruta_almacen = ruta_datos or (
        Path(ruta_configurada)
        if ruta_configurada
        else Path(__file__).with_name("datos.json")
    )
    almacen = AlmacenJson(ruta_almacen)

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
            # Comprueba que el fichero de datos puede leerse correctamente.
            almacen.leer()
        except (OSError, json.JSONDecodeError, ValueError):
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