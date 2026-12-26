import json
import os
import shutil
import time
from xmlrpc.server import SimpleXMLRPCServer
import xmlrpc.client

PUERTO = int(os.environ.get("LEGACY_PORT", "8000"))

DATA_FILE = os.environ.get("DATA_FILE", "datos/profesores.json")

SEMILLA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datos_iniciales.json")

SLOW_MODE_MS = int(os.environ.get("SLOW_MODE_MS", "0"))

def cargar():
    if not os.path.exists(DATA_FILE):
        os.makedirs(os.path.dirname(DATA_FILE) or ".", exist_ok=True)
        shutil.copy(SEMILLA, DATA_FILE)

    with open(DATA_FILE, encoding="utf-8") as f:
        return json.load(f)

datos = cargar()

def guardar():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)

# Para los fallos, se simulan retrasos en la respuesta de un "sistema antiguo"
def retrasar():
    if SLOW_MODE_MS > 0:
        time.sleep(SLOW_MODE_MS / 1000)

def listar_profesores():
    retrasar()

    return datos["profesores"]

def buscar_profesor(profesor_id):
    return next((p for p in datos["profesores"] if p["id"] == profesor_id), None)

def consultar_profesor(profesor_id):
    profesor = buscar_profesor(profesor_id)

    if profesor is None:
        raise xmlrpc.client.Fault(404, f"ProfesorNoEncontrado: no existe el profesor {profesor_id}")

    return profesor

def obtener_profesor(profesor_id):
    retrasar()

    profesor = consultar_profesor(profesor_id)

    return {
        "id": profesor["id"],
        "nombre": profesor["nombre"],
        "departamento": profesor["departamento"]
    }

def carga_docente(profesor_id):
    retrasar()

    profesor = consultar_profesor(profesor_id)

    return {
        "id": profesor["id"],
        "proyectos_asignados": len(profesor["reservas"]),
        "cupo_maximo": profesor["cupo_maximo"]
    }

def reservar_cupo(profesor_id, proyecto_id):
    retrasar()

    profesor = consultar_profesor(profesor_id)

    if len(profesor["reservas"]) >= profesor["cupo_maximo"]:
        raise xmlrpc.client.Fault(409, f"CupoCompleto: el profesor {profesor_id} no tiene huecos libres")

    datos["ultima_reserva"] += 1

    reserva = {
        "id": f"res-{datos['ultima_reserva']:04d}",
        "proyecto_id": proyecto_id
    }

    profesor["reservas"].append(reserva)

    guardar()

    return {
        "id": reserva["id"],
        "profesor_id": profesor_id,
        "proyecto_id": proyecto_id
    }

def liberar_cupo(profesor_id, reserva_id):
    retrasar()

    profesor = consultar_profesor(profesor_id)

    reserva = next((r for r in profesor["reservas"] if r["id"] == reserva_id), None)

    if reserva is None:
        raise xmlrpc.client.Fault(404, f"ReservaNoEncontrada: el profesor {profesor_id} no tiene la reserva {reserva_id}")

    profesor["reservas"].remove(reserva)

    guardar()

    return {"ok": True, "mensaje": f"Reserva {reserva_id} liberada"}


server = SimpleXMLRPCServer(("0.0.0.0", PUERTO), logRequests=False)

server.register_function(listar_profesores, "listarProfesores")
server.register_function(obtener_profesor, "obtenerProfesor")
server.register_function(carga_docente, "cargaDocente")
server.register_function(reservar_cupo, "reservarCupo")
server.register_function(liberar_cupo, "liberarCupo")

print(f"Servicio legado de profesorado XML-RPC en el puerto {PUERTO}")
server.serve_forever()