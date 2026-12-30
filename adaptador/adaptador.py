# Ejecutar: uvicorn adaptador:app --port $ADAPTADOR_PORT

import os
import time
import xmlrpc.client
import uuid

from fastapi import FastAPI, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

LEGACY_URL = os.environ.get("LEGACY_URL", "http://localhost:8000")

TIMEOUT_MS = int(os.environ.get("TIMEOUT_MS", "2000"))

CIRCUIT_FAILURES = int(os.environ.get("CIRCUIT_FAILURES", "3"))
CIRCUIT_RESET_MS = int(os.environ.get("CIRCUIT_RESET_MS", "10000"))

app = FastAPI()

class PeticionReserva(BaseModel):
    proyectoId: str

# Códigos del contrato para los errores que devuelve el legado
CODIGOS_LEGADO = {
    "ProfesorNoEncontrado": "PROFESOR_NO_ENCONTRADO",
    "ReservaNoEncontrada": "RESERVA_NO_ENCONTRADA",
    "CupoCompleto": "CUPO_COMPLETO"
}

# Guarda el correlationId de la petición (o crea uno) y lo devuelve en la respuesta
@app.middleware("http")
async def correlacion(request, call_next):
    request.state.correlation_id = request.headers.get("X-Correlation-Id") or str(uuid.uuid4())

    respuesta = await call_next(request)
    respuesta.headers["X-Correlation-Id"] = request.state.correlation_id

    return respuesta

# Error con formato {code, message, correlationId}
class ErrorAdaptador(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        self.message = message

def respuesta_error(request, status, code, message):
    return JSONResponse(status_code=status, content={
        "code": code,
        "message": message,
        "correlationId": request.state.correlation_id
    })

@app.exception_handler(ErrorAdaptador)
def manejar_error(request, e):
    return respuesta_error(request, e.status, e.code, e.message)

@app.exception_handler(RequestValidationError)
def manejar_peticion_invalida(request, e):
    return respuesta_error(request, 400, "DATOS_INVALIDOS", "La petición no tiene el formato esperado")

# Cliente XML-RPC con timeout
class TransporteConTimeout(xmlrpc.client.Transport):
    def make_connection(self, host):
        conexion = super().make_connection(host)
        conexion.timeout = TIMEOUT_MS / 1000

        return conexion

def legado():
    return xmlrpc.client.ServerProxy(LEGACY_URL, transport=TransporteConTimeout())

# Cortocircuitos
cortocircuito = {
    "fallos": 0,
    "abierto_hasta": 0.0
}

def llamar(operacion, *args):
    if time.monotonic() < cortocircuito["abierto_hasta"]:
        raise ErrorAdaptador(503, "LEGADO_NO_DISPONIBLE", "El sistema legado ha fallado varias veces seguidas. Se volverá a probar en unos segundos")

    try:
        resultado = getattr(legado(), operacion)(*args)
    except xmlrpc.client.Fault as f:
        # Como el legado ha respondido, es error de negocio
        cortocircuito["fallos"] = 0
        error, _, mensaje = f.faultString.partition(": ")

        if f.faultCode in (404, 409):
            raise ErrorAdaptador(f.faultCode, CODIGOS_LEGADO.get(error, "ERROR_LEGADO"), mensaje)

        raise ErrorAdaptador(503, "ERROR_LEGADO", "El legado ha devuelto un error inesperado")
    except (OSError, xmlrpc.client.ProtocolError):
        # Timeout, conexión rechazada o respuesta incorrecta
        cortocircuito["fallos"] += 1

        if cortocircuito["fallos"] >= CIRCUIT_FAILURES:
            cortocircuito["abierto_hasta"] = time.monotonic() + CIRCUIT_RESET_MS / 1000

            # Tras el tiempo de espera, solo hará falta otro fallo más para volver a dar cortocircuito
            cortocircuito["fallos"] = CIRCUIT_FAILURES - 1

        raise ErrorAdaptador(503, "LEGADO_NO_DISPONIBLE", "El sistema de profesorado no responde")

    cortocircuito["fallos"] = 0

    return resultado

# ENDPOINTS

@app.get("/profesores")
def listar_profesores():
    profesores = llamar("listarProfesores")

    return [
        {
            "id": p["id"],
            "nombre": p["nombre"],
            "departamento": p["departamento"],
            "cupoMaximo": p["cupo_maximo"],
            "reservas": [
                {
                    "id": r["id"],
                    "proyectoId": r["proyecto_id"]
                } for r in p["reservas"]
            ]
        } for p in profesores
    ]

@app.get("/profesores/{profesor_id}")
def obtener_profesor(profesor_id: int):
    p = llamar("obtenerProfesor", profesor_id)

    return {
        "id": p["id"],
        "nombre": p["nombre"],
        "departamento": p["departamento"]
    }

@app.get("/profesores/{profesor_id}/carga")
def carga_docente(profesor_id: int):
    c = llamar("cargaDocente", profesor_id)

    return {
        "id": c["id"],
        "proyectosAsignados": c["proyectos_asignados"],
        "cupoMaximo": c["cupo_maximo"]
    }

@app.get("/profesores/{profesor_id}/reservas")
def listar_reservas(profesor_id: int):
    profesores = llamar("listarProfesores")

    profesor = next((p for p in profesores if p["id"] == profesor_id), None)

    if profesor is None:
        raise ErrorAdaptador(404, "PROFESOR_NO_ENCONTRADO", f"no existe el profesor {profesor_id}")

    return {
        "items": [
            {
                "id": r["id"],
                "profesorId": profesor_id,
                "proyectoId": r["proyecto_id"]
            } for r in profesor["reservas"]
        ]
    }

@app.post("/profesores/{profesor_id}/reservas", status_code=201)
def reservar_cupo(profesor_id: int, peticion: PeticionReserva, response: Response):
    r = llamar("reservarCupo", profesor_id, peticion.proyectoId)

    response.headers["Location"] = f"/v1/profesores/{profesor_id}/reservas/{r['id']}"

    return {
        "id": r["id"],
        "profesorId": r["profesor_id"],
        "proyectoId": r["proyecto_id"]
    }

@app.delete("/profesores/{profesor_id}/reservas/{reserva_id}", status_code=204)
def liberar_cupo(profesor_id: int, reserva_id: str):
    llamar("liberarCupo", profesor_id, reserva_id)

    return Response(status_code=204)
