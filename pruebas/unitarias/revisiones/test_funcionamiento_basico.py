import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from sistemas.revisiones.estado_datos import EstadoDatos
from sistemas.revisiones.revisiones_server import _entregar_notificacion, crear_aplicacion


PROYECTO_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
ASIGNACION_ID = "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44"
ALUMNO_ID = "alum-03"
PROFESOR_ID = "prof-01"
CLAVE_SERVICIO = "secreto-servicio-pruebas"
EMISOR = "idp-pruebas"
AUDIENCIA = "plataforma-pruebas"


@pytest.fixture(scope="module")
def claves_rsa() -> tuple[str, str]:
    clave_privada = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    privada = clave_privada.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    publica = clave_privada.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return privada, publica


def crear_token(
    clave_privada: str,
    usuario: str = PROFESOR_ID,
    rol: str = "profesor",
    scopes: tuple[str, ...] = ("revisiones.read", "revisiones.write", "proyectos.read"),
) -> str:
    claims = {
        "sub": usuario,
        "role": rol,
        "scope": " ".join(scopes),
        "iss": EMISOR,
        "aud": AUDIENCIA,
        "exp": int(time.time()) + 3600,
    }
    return jwt.encode(claims, clave_privada, algorithm="RS256")


def firmar_evento(evento: dict[str, Any]) -> dict[str, Any]:
    sobre = {clave: valor for clave, valor in evento.items() if clave != "signature"}
    contenido = json.dumps(
        sobre,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    firma = "sha256=" + hmac.new(
        b"secreto-eventos-pruebas",
        contenido,
        hashlib.sha256,
    ).hexdigest()
    return {**sobre, "signature": firma}


def evento_asignado(
    *,
    evento_id: str = "0b6c2f1e-7a3d-4c58-9e41-5d8a1f3b6c70",
    secuencia: int = 1,
    profesor: str = PROFESOR_ID,
) -> dict[str, Any]:
    return firmar_evento(
        {
            "id": evento_id,
            "secuencia": secuencia,
            "type": "ProyectoAsignado",
            "version": 1,
            "occurredAt": "2026-12-10T10:15:02.123000Z",
            "correlationId": "corr.evento-prueba",
            "data": {
                "asignacionId": ASIGNACION_ID,
                "proyectoId": PROYECTO_ID,
                "profesorId": profesor,
                "alumnoId": ALUMNO_ID,
            },
        }
    )


class ProyectosSimulado:
    def __init__(self) -> None:
        self.estado = "TERMINADO"
        self.estado_get = 200
        self.estado_post = 200
        self.falla_get = False
        self.peticiones: list[httpx.Request] = []
        self.retraso_get = 0.0

    def atender(self, peticion: httpx.Request) -> httpx.Response:
        self.peticiones.append(peticion)
        if peticion.method == "GET":
            if self.retraso_get:
                time.sleep(self.retraso_get)
            if self.falla_get:
                raise httpx.ConnectError("Proyectos no disponible", request=peticion)
            return httpx.Response(
                self.estado_get,
                json={"estado": self.estado},
                request=peticion,
            )
        return httpx.Response(self.estado_post, json={}, request=peticion)

    @property
    def consultas(self) -> int:
        return sum(peticion.method == "GET" for peticion in self.peticiones)

    @property
    def notificaciones(self) -> int:
        return sum(peticion.method == "POST" for peticion in self.peticiones)


@pytest.fixture
def servicio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    claves_rsa: tuple[str, str],
) -> Any:
    _, clave_publica = claves_rsa
    configuracion = {
        "JWT_PUBLIC_KEY_PEM": clave_publica,
        "JWT_ISSUER": EMISOR,
        "JWT_AUDIENCE": AUDIENCIA,
        "HMAC_SECRET": "secreto-eventos-pruebas",
        "PROYECTOS_URL": "http://proyectos-pruebas",
        "PROYECTOS_SERVICE_TOKEN": CLAVE_SERVICIO,
        "PROYECTOS_TIMEOUT_SECONDS": "1",
        "NOTIFICATION_RETRY_SECONDS": "3600",
    }
    for nombre, valor in configuracion.items():
        monkeypatch.setenv(nombre, valor)

    app = crear_aplicacion(tmp_path / "revisiones.json")
    app.state.clave_privada_pruebas = claves_rsa[0]
    proyectos = ProyectosSimulado()
    app.state.transporte_proyectos = lambda: httpx.MockTransport(proyectos.atender)
    token_profesor = crear_token(claves_rsa[0])
    token_alumno = crear_token(claves_rsa[0], usuario=ALUMNO_ID, rol="alumno")
    with TestClient(app) as cliente:
        yield app, cliente, proyectos, token_profesor, token_alumno


def autorizar(
    token: str,
    correlation_id: str = "corr.peticion-01",
) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Correlation-Id": correlation_id,
    }


def preparar_asignacion(
    cliente: TestClient,
    token: str,
    evento: dict[str, Any] | None = None,
) -> httpx.Response:
    return cliente.post(
        "/interno/eventos",
        json=evento or evento_asignado(),
        headers=autorizar(token),
    )


def crear_revision(
    cliente: TestClient,
    token: str,
    *,
    clave: str = "revision-idem-01",
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    return cliente.post(
        "/revisiones",
        headers={
            **autorizar(token),
            "Idempotency-Key": clave,
        },
        json=body
        or {
            "proyectoId": PROYECTO_ID,
            "nota": 8.50,
            "comentario": "Buen trabajo",
        },
    )


def test_jwt_scopes_propietario_y_profesor_asignado(servicio: Any) -> None:
    app, cliente, _, token_profesor, token_alumno = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204

    sin_token = cliente.get("/revisiones", params={"proyectoId": PROYECTO_ID})
    assert sin_token.status_code == 401
    assert set(sin_token.json()) == {"code", "message", "correlationId"}

    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar("no-es-un-jwt"),
    ).status_code == 401

    lector_sin_scope = jwt.encode(
        {
            "sub": "alum-03",
            "role": "alumno",
            "scope": "proyectos.read",
            "iss": EMISOR,
            "aud": AUDIENCIA,
            "exp": int(time.time()) + 3600,
        },
        app.state.clave_privada_pruebas,
        algorithm="RS256",
    )
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(lector_sin_scope),
    ).status_code == 403
    profesor_sin_scope = crear_token(
        app.state.clave_privada_pruebas,
        scopes=("revisiones.write", "proyectos.read"),
    )
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(profesor_sin_scope),
    ).status_code == 403
    profesor_sin_lectura_proyectos = crear_token(
        app.state.clave_privada_pruebas,
        scopes=("revisiones.write", "revisiones.read"),
    )
    assert crear_revision(
        cliente,
        profesor_sin_lectura_proyectos,
    ).status_code == 403

    assert crear_revision(cliente, token_profesor).status_code == 201
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(token_alumno),
    ).status_code == 200
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(
            crear_token(
                app.state.clave_privada_pruebas,
                usuario="admin-01",
                rol="admin",
            ),
        ),
    ).status_code == 403
    assert len(app.state.almacen.leer()["revisiones"]) == 1


@pytest.mark.parametrize(
    "cuerpo",
    [
        {"proyectoId": PROYECTO_ID, "nota": 8.5, "comentario": "ok", "extra": 1},
        {"proyectoId": PROYECTO_ID, "nota": 8.501, "comentario": "ok"},
        {"proyectoId": PROYECTO_ID, "nota": "8.5", "comentario": "ok"},
        {"proyectoId": PROYECTO_ID, "nota": True, "comentario": "ok"},
        {"proyectoId": PROYECTO_ID, "nota": 11, "comentario": "ok"},
        {"proyectoId": 123, "nota": 8.5, "comentario": "ok"},
        {"proyectoId": PROYECTO_ID, "nota": 8.5, "comentario": 123},
    ],
)
def test_datos_invalidos_responden_400(
    servicio: Any,
    cuerpo: dict[str, Any],
) -> None:
    _, cliente, _, token_profesor, _ = servicio
    respuesta = crear_revision(cliente, token_profesor, body=cuerpo)
    assert respuesta.status_code == 400
    assert respuesta.json()["code"] == "DATOS_INVALIDOS"
    assert respuesta.json()["correlationId"] == "corr.peticion-01"


def test_precision_de_nota_se_verifica_sin_redondeo_float(servicio: Any) -> None:
    _, cliente, _, token_profesor, _ = servicio
    respuesta = cliente.post(
        "/revisiones",
        headers={
            **autorizar(token_profesor),
            "Idempotency-Key": "revision-idem-01",
        },
        content=(
            '{"proyectoId":"' + PROYECTO_ID + '",'
            '"nota":1.0000000000000001,"comentario":"ok"}'
        ),
    )
    assert respuesta.status_code == 400
    assert respuesta.json()["code"] == "DATOS_INVALIDOS"


def test_creacion_consulta_proyectos_notifica_y_lista_revision(servicio: Any) -> None:
    _, cliente, proyectos, token_profesor, token_alumno = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    creada = crear_revision(cliente, token_profesor)
    assert creada.status_code == 201
    assert set(creada.json()) == {
        "id",
        "proyectoId",
        "profesorId",
        "nota",
        "comentario",
        "creadaEn",
    }
    assert creada.json()["nota"] == 8.5
    assert isinstance(creada.json()["nota"], (int, float))
    assert proyectos.consultas == 1
    assert proyectos.notificaciones == 1
    consulta, aviso = proyectos.peticiones
    assert consulta.url.path == f"/proyectos/{PROYECTO_ID}"
    assert consulta.headers["authorization"] == f"Bearer {token_profesor}"
    assert aviso.url.path == f"/interno/proyectos/{PROYECTO_ID}/calificar"
    assert aviso.headers["authorization"] == f"Bearer {CLAVE_SERVICIO}"
    assert json.loads(aviso.content) == {
        "calificacionFinal": 8.5,
        "revisionId": creada.json()["id"],
    }
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(token_alumno),
    ).json()["items"][0]["id"] == creada.json()["id"]
    assert cliente.get(
        "/revisiones",
        params={"proyectoId": PROYECTO_ID},
        headers=autorizar(token_profesor),
    ).status_code == 200


def test_idempotencia_no_reconsulta_y_conflictos(servicio: Any) -> None:
    _, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    primera = crear_revision(cliente, token_profesor)
    repetida = crear_revision(cliente, token_profesor)
    assert primera.status_code == repetida.status_code == 201
    assert primera.json() == repetida.json()
    assert proyectos.consultas == 1

    cambiada = crear_revision(
        cliente,
        token_profesor,
        body={
            "proyectoId": PROYECTO_ID,
            "nota": 8.51,
            "comentario": "Distinto",
        },
    )
    assert cambiada.status_code == 409
    assert cambiada.json()["code"] == "IDEMPOTENCY_KEY_REUSADA"

    otra_clave = crear_revision(cliente, token_profesor, clave="revision-idem-02")
    assert otra_clave.status_code == 409
    assert otra_clave.json()["code"] == "REVISION_YA_EXISTE"
    assert proyectos.consultas == 1


def test_proyecto_no_terminado_responde_409_idempotente(servicio: Any) -> None:
    _, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    proyectos.estado = "ASIGNADO"
    respuesta = crear_revision(cliente, token_profesor)
    assert respuesta.status_code == 409
    assert respuesta.json()["code"] == "PROYECTO_NO_TERMINADO"
    assert cliente.app.state.almacen.leer()["revisiones"] == {}
    proyectos.estado = "TERMINADO"
    repetida = crear_revision(cliente, token_profesor)
    assert repetida.status_code == 409
    assert repetida.json() == respuesta.json()
    assert proyectos.consultas == 1


@pytest.mark.parametrize("caida", ["http", "respuesta"])
def test_fallo_de_consulta_a_proyectos_responde_503_sin_guardar(
    servicio: Any,
    caida: str,
) -> None:
    _, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    if caida == "http":
        proyectos.falla_get = True
    else:
        proyectos.estado_get = 503
    respuesta = crear_revision(cliente, token_profesor)
    assert respuesta.status_code == 503
    assert respuesta.json()["code"] == "PROYECTOS_NO_DISPONIBLE"
    estado = cliente.app.state.almacen.leer()
    assert estado["revisiones"] == {}
    assert estado["notificaciones_pendientes"] == {}
    assert estado["claves_idempotencia"] == {}


def test_fallo_de_notificacion_deja_revision_y_reintenta(servicio: Any) -> None:
    app, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    proyectos.estado_post = 503
    creada = crear_revision(cliente, token_profesor)
    assert creada.status_code == 201
    estado = app.state.almacen.leer()
    assert len(estado["revisiones"]) == 1
    assert PROYECTO_ID in estado["notificaciones_pendientes"]

    proyectos.estado_post = 200
    _entregar_notificacion(app, PROYECTO_ID)
    assert PROYECTO_ID not in app.state.almacen.leer()["notificaciones_pendientes"]


def test_eventos_firma_invalida_duplicado_atrasado_y_cancelacion(servicio: Any) -> None:
    app, cliente, _, token_profesor, _ = servicio
    evento = evento_asignado()
    evento_invalido = {**evento, "signature": "sha256=" + "0" * 64}
    respuesta_invalida = cliente.post("/interno/eventos", json=evento_invalido)
    assert respuesta_invalida.status_code == 401
    assert respuesta_invalida.json()["code"] == "FIRMA_INVALIDA"
    assert app.state.almacen.leer()["eventos_procesados"] == {}

    assert preparar_asignacion(cliente, token_profesor, evento).status_code == 204
    guardado = app.state.almacen.leer()
    fecha_guardada = app.state.almacen.ruta.stat().st_mtime_ns
    assert preparar_asignacion(cliente, token_profesor, evento).status_code == 204
    assert app.state.almacen.leer() == guardado
    assert app.state.almacen.ruta.stat().st_mtime_ns == fecha_guardada

    atrasado = evento_asignado(
        evento_id="1c7d3e2f-8b4a-5d69-af52-6e9b2f4c7d81",
        secuencia=1,
        profesor="prof-02",
    )
    assert preparar_asignacion(cliente, token_profesor, atrasado).status_code == 204
    assert app.state.almacen.leer() == guardado
    assert app.state.almacen.ruta.stat().st_mtime_ns == fecha_guardada

    cancelacion = firmar_evento(
        {
            "id": "2d8e4f30-9c5b-6e7a-b063-7f0c3a5d8e92",
            "secuencia": 2,
            "type": "AsignacionCancelada",
            "version": 1,
            "occurredAt": "2026-12-10T10:20:01Z",
            "correlationId": "corr.cancelacion",
            "data": {
                "asignacionId": ASIGNACION_ID,
                "proyectoId": PROYECTO_ID,
                "profesorId": PROFESOR_ID,
                "alumnoId": None,
                "motivo": "ERROR_INTERNO",
            },
        }
    )
    assert preparar_asignacion(cliente, token_profesor, cancelacion).status_code == 204
    estado = app.state.almacen.leer()
    assert PROYECTO_ID not in estado["copia_asignaciones"]
    assert estado["secuencias_por_proyecto"][PROYECTO_ID] == 2


def test_cancelacion_sin_relacion_actualiza_secuencia(servicio: Any) -> None:
    app, cliente, _, token_profesor, _ = servicio
    cancelacion = firmar_evento(
        {
            "id": "6e1a9d34-0c7b-4f82-b5a3-9d2e7c4f1a08",
            "secuencia": 1,
            "type": "AsignacionCancelada",
            "version": 1,
            "occurredAt": "2026-12-10T10:20:01Z",
            "correlationId": "corr.cancelacion-vacia",
            "data": {
                "asignacionId": ASIGNACION_ID,
                "proyectoId": PROYECTO_ID,
                "profesorId": PROFESOR_ID,
                "alumnoId": None,
                "motivo": "CUPO_AGOTADO",
            },
        }
    )
    assert preparar_asignacion(cliente, token_profesor, cancelacion).status_code == 204
    assert app.state.almacen.leer()["secuencias_por_proyecto"][PROYECTO_ID] == 1


def test_validacion_de_evento_y_fallo_de_persistencia_son_400_y_5xx(
    servicio: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, cliente, _, _, _ = servicio
    invalido = evento_asignado()
    invalido["data"]["campoExtra"] = "no permitido"
    invalido = firmar_evento(invalido)
    assert cliente.post("/interno/eventos", json=invalido).status_code == 400

    evento = evento_asignado()

    def fallar_guardado(_: EstadoDatos) -> None:
        raise OSError("disco no disponible")

    monkeypatch.setattr(app.state.almacen, "_guardar_estado", fallar_guardado)
    respuesta = cliente.post("/interno/eventos", json=evento)
    assert respuesta.status_code == 503
    assert respuesta.json()["code"] == "ALMACEN_NO_DISPONIBLE"


def test_health_y_error_de_persistencia_de_revisiones(servicio: Any) -> None:
    app, cliente, _, token_profesor, _ = servicio
    assert cliente.get("/health").status_code == 200
    assert cliente.get("/health").json() == {"status": "ok", "servicio": "revisiones"}
    assert preparar_asignacion(cliente, token_profesor).status_code == 204

    def fallar_guardado(_: EstadoDatos) -> None:
        raise OSError("disco no disponible")

    app.state.almacen._guardar_estado = fallar_guardado
    respuesta = crear_revision(cliente, token_profesor)
    assert respuesta.status_code == 503
    assert respuesta.json()["code"] == "ALMACEN_NO_DISPONIBLE"
    app.state.almacen.ruta.unlink()
    degradado = cliente.get("/health")
    assert degradado.status_code == 503
    assert degradado.json() == {"status": "degradado", "servicio": "revisiones"}


def test_clave_idempotencia_es_obligatoria(servicio: Any) -> None:
    _, cliente, _, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    respuesta = cliente.post(
        "/revisiones",
        headers=autorizar(token_profesor),
        json={
            "proyectoId": PROYECTO_ID,
            "nota": 8.5,
            "comentario": "Buen trabajo",
        },
    )
    assert respuesta.status_code == 400
    assert respuesta.json()["code"] == "DATOS_INVALIDOS"


def test_openapi_refleja_rutas_y_codigos_del_contrato(servicio: Any) -> None:
    _, cliente, _, _, _ = servicio
    especificacion = cliente.get("/openapi.json").json()
    assert set(especificacion["paths"]) == {
        "/revisiones",
        "/interno/eventos",
        "/health",
    }
    for ruta in especificacion["paths"].values():
        for operacion in ruta.values():
            assert "422" not in operacion["responses"]
            assert any(
                parametro["name"] == "X-Correlation-Id"
                for parametro in operacion["parameters"]
            )
    revision = especificacion["components"]["schemas"]["NuevaRevision"]
    assert revision["additionalProperties"] is False
    assert revision["properties"]["nota"]["type"] == "number"
    assert revision["properties"]["nota"]["multipleOf"] == 0.01


def test_creaciones_concurrentes_comparten_resultado_idempotente(servicio: Any) -> None:
    _, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    proyectos.retraso_get = 0.05

    with ThreadPoolExecutor(max_workers=6) as ejecutor:
        respuestas = list(
            ejecutor.map(
                lambda _: crear_revision(cliente, token_profesor),
                range(6),
            )
        )

    assert all(respuesta.status_code == 201 for respuesta in respuestas)
    assert len({respuesta.json()["id"] for respuesta in respuestas}) == 1
    assert proyectos.consultas == 1


def test_claves_distintas_no_crean_dos_revisiones_concurrentes(servicio: Any) -> None:
    app, cliente, proyectos, token_profesor, _ = servicio
    assert preparar_asignacion(cliente, token_profesor).status_code == 204
    proyectos.retraso_get = 0.05

    with ThreadPoolExecutor(max_workers=6) as ejecutor:
        respuestas = list(
            ejecutor.map(
                lambda indice: crear_revision(
                    cliente,
                    token_profesor,
                    clave=f"revision-idem-{indice:02}",
                ),
                range(6),
            )
        )

    assert sorted(respuesta.status_code for respuesta in respuestas) == [
        201,
        409,
        409,
        409,
        409,
        409,
    ]
    assert len(app.state.almacen.leer()["revisiones"]) == 1
    assert proyectos.consultas == 1
