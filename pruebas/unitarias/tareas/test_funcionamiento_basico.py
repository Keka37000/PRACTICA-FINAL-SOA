
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import TracebackType
from typing import Literal
from unittest.case import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.responses import JSONResponse
import httpx
import jwt
from pydantic import ValidationError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from sistemas.tareas.estado_datos import (
    AsignacionDatos,
    EstadoDatos,
    PlanDatos,
)
from sistemas.tareas.validacion_datos import EventoAsignacionCancelada, NuevaTarea, Tarea
from sistemas.tareas.tareas_server import (
    AlmacenJson,
    RespuestaSalud,
    UsuarioAutenticado,
    crear_aplicacion,
    obtener_usuario_autenticado,
)


# Firma un sobre de prueba con la serialización canónica del contrato.
def firmar_evento(evento: dict[str, object], secreto: str) -> dict[str, object]:
    sobre = {clave: valor for clave, valor in evento.items() if clave != "signature"}
    contenido = json.dumps(
        sobre,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return {
        **sobre,
        "signature": "sha256="
        + hmac.new(secreto.encode("utf-8"), contenido, hashlib.sha256).hexdigest(),
    }


# Pruebas unitarias. No son todas de monento, pero para ir comprobando
class PruebasTareas(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        clave_privada = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwt_privado = clave_privada.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")
        cls.jwt_publico = clave_privada.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")
        clave_privada_ajena = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwt_privado_ajeno = clave_privada_ajena.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("utf-8")

    def setUp(self) -> None:
        self._jwt_entorno = patch.dict(
            os.environ,
            {
                "JWT_PUBLIC_KEY_PEM": self.jwt_publico,
                "JWT_ISSUER": "idp-pruebas-tareas",
                "JWT_AUDIENCE": "plataforma-pruebas-tareas",
            },
        )
        self._jwt_entorno.start()
        self.addCleanup(self._jwt_entorno.stop)

    def crear_token_jwt(
        self,
        sub: str = "prof-01",
        role: str = "profesor",
        scopes: tuple[str, ...] = ("tareas.read", "tareas.write"),
        exp_offset: int = 3600,
        issuer: str = "idp-pruebas-tareas",
        audience: str = "plataforma-pruebas-tareas",
        clave_privada_firma: str | None = None,
    ) -> str:
        return jwt.encode(
            {
                "sub": sub,
                "role": role,
                "scope": " ".join(scopes),
                "iss": issuer,
                "aud": audience,
                "exp": int(time.time()) + exp_offset,
            },
            clave_privada_firma or self.jwt_privado,
            algorithm="RS256",
        )

    def autenticar_como(
        self,
        aplicacion: FastAPI,
        sub: str,
        role: str,
        scopes: set[str],
    ) -> None:
        usuario = UsuarioAutenticado(sub=sub, role=role, scopes=frozenset(scopes))
        aplicacion.dependency_overrides[obtener_usuario_autenticado] = lambda: usuario

    def guardar_plan(
        self,
        aplicacion: FastAPI,
        proyecto_id: str,
        alumno_id: str,
        profesor_id: str,
        estado_plan: Literal["PREPARACION", "PUBLICADO", "TERMINADO"],
        tareas: list[Tarea] | None = None,
    ) -> None:
        def guardar(estado: EstadoDatos) -> None:
            estado.planes[proyecto_id] = PlanDatos(
                proyecto_id=proyecto_id,
                alumno_id=alumno_id,
                estado=estado_plan,
                tareas=tareas or [],
            )
            estado.copia_asignaciones[proyecto_id] = AsignacionDatos(
                profesor_id=profesor_id,
                asignacion_id="3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44",
            )

        aplicacion.state.almacen.actualizar(guardar)

    @staticmethod
    def tarea_prueba(
        tarea_id: str,
        proyecto_id: str,
        titulo: str,
        completada: bool = False,
    ) -> Tarea:
        return Tarea(
            id=tarea_id,
            proyectoId=proyecto_id,
            titulo=titulo,
            descripcion="Descripcion de prueba",
            completada=completada,
            creadaEn="2026-12-10T10:15:02Z",
        )

    # Comprueba que las rutas predeterminadas usan las carpetas de datos acordadas.
    def test_rutas_predeterminadas_de_datos(self) -> None:
        """El almacenamiento y el temporal usan base y ejecucion."""
        almacen = crear_aplicacion().state.almacen
        directorio_datos = Path(__file__).resolve().parents[3] / "datos"

        self.assertEqual(
            almacen.ruta,
            directorio_datos / "base" / "tareas.json",
        )
        self.assertEqual(
            almacen.ruta_temporal,
            directorio_datos / "ejecucion" / "tareas.json.tmp",
        )

    # Comprueba que el modelo rechaza estados no definidos en el contrato.
    def test_respuesta_salud_rechaza_estado_no_contemplado(self) -> None:
        """El modelo rechaza estados de salud no definidos."""
        with self.assertRaises(ValidationError):
            RespuestaSalud(status="invalido", servicio="tareas")

    def test_evento_cancelado_admite_alumno_nulo(self) -> None:
        """El contrato permite null si se cancela antes de conocer al alumno."""
        evento = EventoAsignacionCancelada.model_validate(
            {
                "id": "6e1a9d34-0c7b-4f82-b5a3-9d2e7c4f1a08",
                "secuencia": 1,
                "type": "AsignacionCancelada",
                "version": 1,
                "occurredAt": "2026-12-10T10:20:01Z",
                "correlationId": "corr.evento-1",
                "data": {
                    "asignacionId": "9a4e1d70-2b8c-4f35-a7d6-5e0c3b19f822",
                    "proyectoId": "1b7d4c20-9e53-4a6f-8c12-d3f5a0e78b96",
                    "profesorId": "prof-02",
                    "alumnoId": None,
                    "motivo": "CUPO_AGOTADO",
                },
                "signature": f"sha256={'a' * 64}",
            }
        )

        self.assertIsNone(evento.data.alumno_id)

    async def test_validacion_de_peticion_responde_400_con_error_de_contrato(self) -> None:
        """Los errores de validación usan 400 y el envelope contractual."""
        aplicacion = crear_aplicacion()

        @aplicacion.post("/prueba-validacion")
        async def probar_validacion(_: NuevaTarea) -> dict[str, bool]:
            return {"ok": True}

        transporte = httpx.ASGITransport(app=aplicacion)
        async with httpx.AsyncClient(
            transport=transporte,
            base_url="http://testserver",
        ) as cliente:
            respuesta = await cliente.post(
                "/prueba-validacion",
                headers={"X-Correlation-Id": "corr.prueba-1"},
                json={"proyectoId": "no-es-uuid", "titulo": ""},
            )

        self.assertEqual(respuesta.status_code, 400)
        self.assertEqual(
            respuesta.json(),
            {
                "code": "DATOS_INVALIDOS",
                "message": "Datos no válidos",
                "correlationId": "corr.prueba-1",
            },
        )

    async def test_rutas_saga_exigen_jwt_rol_servicio_y_scope(self) -> None:
        """Las rutas de saga validan JWT y requieren el rol y scope contractuales."""
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            token_profesor = self.crear_token_jwt(
                scopes=("tareas.planes",),
            )
            token_sin_scope = self.crear_token_jwt(
                role="servicio",
                scopes=("tareas.read",),
            )
            token_servicio = self.crear_token_jwt(
                sub="asignaciones",
                role="servicio",
                scopes=("tareas.planes",),
            )
            transporte = httpx.ASGITransport(app=aplicacion)

            async with aplicacion.router.lifespan_context(aplicacion):
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    cuerpo = {
                        "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        "alumnoId": "alum-03",
                    }
                    sin_token = await cliente.post("/interno/planes", json=cuerpo)
                    token_invalido = await cliente.post(
                        "/interno/planes",
                        headers={"Authorization": "Bearer token-de-prueba"},
                        json=cuerpo,
                    )
                    rol_incorrecto = await cliente.post(
                        "/interno/planes",
                        headers={"Authorization": f"Bearer {token_profesor}"},
                        json=cuerpo,
                    )
                    scope_incorrecto = await cliente.post(
                        "/interno/planes",
                        headers={"Authorization": f"Bearer {token_sin_scope}"},
                        json=cuerpo,
                    )
                    creado = await cliente.post(
                        "/interno/planes",
                        headers={"Authorization": f"Bearer {token_servicio}"},
                        json=cuerpo,
                    )
                    eliminado = await cliente.delete(
                        f"/interno/planes/{cuerpo['proyectoId']}",
                        headers={"Authorization": f"Bearer {token_servicio}"},
                    )

        self.assertEqual(sin_token.status_code, 401)
        self.assertEqual(sin_token.json()["code"], "NO_AUTENTICADO")
        self.assertEqual(token_invalido.status_code, 401)
        self.assertEqual(token_invalido.json()["code"], "NO_AUTENTICADO")
        self.assertEqual(rol_incorrecto.status_code, 403)
        self.assertEqual(rol_incorrecto.json()["code"], "PERMISO_DENEGADO")
        self.assertEqual(scope_incorrecto.status_code, 403)
        self.assertEqual(scope_incorrecto.json()["code"], "PERMISO_DENEGADO")
        self.assertEqual(creado.status_code, 201)
        self.assertEqual(eliminado.status_code, 204)

    async def test_rutas_saga_abren_idempotentemente_y_compensan_el_plan(self) -> None:
        """La saga crea/reutiliza el plan y puede eliminarlo de forma repetible."""
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            token_servicio = self.crear_token_jwt(
                sub="asignaciones",
                role="servicio",
                scopes=("tareas.planes",),
            )
            cabeceras_servicio = {"Authorization": f"Bearer {token_servicio}"}
            transporte = httpx.ASGITransport(app=aplicacion)

            async with aplicacion.router.lifespan_context(aplicacion):
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    cuerpo = {
                        "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        "alumnoId": "alum-03",
                    }
                    creado = await cliente.post(
                        "/interno/planes",
                        headers=cabeceras_servicio,
                        json=cuerpo,
                    )

                    def publicar_plan(estado: EstadoDatos) -> None:
                        plan = estado.planes[cuerpo["proyectoId"]]
                        plan.estado = "PUBLICADO"
                        plan.tareas.append(
                            Tarea(
                                id="c1a7f3e2-4b90-4d6a-8f25-6e3d9b0a7c51",
                                proyectoId=cuerpo["proyectoId"],
                                titulo="Plan existente",
                                descripcion="No debe reiniciarse al reintentar la saga",
                                completada=False,
                                creadaEn="2026-12-10T10:15:02Z",
                            )
                        )

                    aplicacion.state.almacen.actualizar(publicar_plan)
                    repetido = await cliente.post(
                        "/interno/planes",
                        headers=cabeceras_servicio,
                        json=cuerpo,
                    )
                    conflicto = await cliente.post(
                        "/interno/planes",
                        headers=cabeceras_servicio,
                        json={**cuerpo, "alumnoId": "alum-02"},
                    )
                    eliminado = await cliente.delete(
                        "/interno/planes/7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        headers=cabeceras_servicio,
                    )
                    eliminado_otra_vez = await cliente.delete(
                        "/interno/planes/7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        headers=cabeceras_servicio,
                    )

            self.assertEqual(creado.status_code, 201)
            self.assertEqual(
                creado.json(),
                {
                    "proyectoId": cuerpo["proyectoId"],
                    "estado": "PREPARACION",
                    "tareas": [],
                },
            )
            self.assertEqual(repetido.status_code, 200)
            self.assertEqual(repetido.json()["estado"], "PUBLICADO")
            self.assertEqual(len(repetido.json()["tareas"]), 1)
            self.assertEqual(repetido.json()["tareas"][0]["titulo"], "Plan existente")
            self.assertEqual(conflicto.status_code, 409)
            self.assertEqual(conflicto.json()["code"], "PLAN_CONFLICTO")
            self.assertEqual(eliminado.status_code, 204)
            self.assertEqual(eliminado_otra_vez.status_code, 204)
            self.assertNotIn(cuerpo["proyectoId"], aplicacion.state.almacen.leer()["planes"])

    async def test_rutas_publicas_validan_jwt_localmente(self) -> None:
        """Valida firma, emisor, audiencia, caducidad, scopes y rol desde JWT."""
        proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            transporte = httpx.ASGITransport(app=aplicacion)
            token_profesor = self.crear_token_jwt(scopes=("tareas.read",))
            token_alumno = self.crear_token_jwt(
                sub="alum-03",
                role="alumno",
                scopes=("tareas.read",),
            )
            token_admin = self.crear_token_jwt(
                sub="admin-01",
                role="admin",
                scopes=("tareas.read",),
            )
            token_sin_scope = self.crear_token_jwt(scopes=("tareas.write",))
            token_caducado = self.crear_token_jwt(exp_offset=-1)
            token_otra_audiencia = self.crear_token_jwt(
                audience="otra-audiencia",
            )
            token_otro_emisor = self.crear_token_jwt(
                issuer="otro-emisor",
            )
            token_otra_firma = self.crear_token_jwt(
                clave_privada_firma=self.jwt_privado_ajeno,
            )

            async with aplicacion.router.lifespan_context(aplicacion):
                self.guardar_plan(
                    aplicacion,
                    proyecto_id,
                    "alum-03",
                    "prof-01",
                    "PUBLICADO",
                )
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    sin_token = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    token_invalido = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": "Bearer token-de-prueba"},
                    )
                    caducado = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_caducado}"},
                    )
                    audiencia_invalida = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_otra_audiencia}"},
                    )
                    emisor_invalido = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_otro_emisor}"},
                    )
                    firma_invalida = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_otra_firma}"},
                    )
                    sin_scope = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_sin_scope}"},
                    )
                    admin = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_admin}"},
                    )
                    profesor = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_profesor}"},
                    )
                    alumno = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                        headers={"Authorization": f"Bearer {token_alumno}"},
                    )
                    with patch.dict(
                        os.environ,
                        {
                            "JWT_PUBLIC_KEY_PEM": "",
                            "JWT_ISSUER": "",
                            "JWT_AUDIENCE": "",
                        },
                    ):
                        sin_configurar = await cliente.get(
                            "/tareas",
                            params={"proyectoId": proyecto_id},
                            headers={"Authorization": f"Bearer {token_profesor}"},
                        )
                    with patch.dict(
                        os.environ,
                        {"JWT_PUBLIC_KEY_PEM": "clave-no-valida"},
                    ):
                        clave_malformada = await cliente.get(
                            "/tareas",
                            params={"proyectoId": proyecto_id},
                            headers={"Authorization": f"Bearer {token_profesor}"},
                        )

        self.assertEqual(sin_token.status_code, 401)
        self.assertEqual(sin_token.json()["code"], "NO_AUTENTICADO")
        self.assertEqual(token_invalido.status_code, 401)
        self.assertEqual(caducado.status_code, 401)
        self.assertEqual(audiencia_invalida.status_code, 401)
        self.assertEqual(emisor_invalido.status_code, 401)
        self.assertEqual(firma_invalida.status_code, 401)
        self.assertEqual(sin_scope.status_code, 403)
        self.assertEqual(admin.status_code, 403)
        self.assertEqual(profesor.status_code, 200)
        self.assertEqual(alumno.status_code, 200)
        self.assertEqual(sin_configurar.status_code, 503)
        self.assertEqual(sin_configurar.json()["code"], "SEGURIDAD_NO_CONFIGURADA")
        self.assertEqual(clave_malformada.status_code, 503)
        self.assertEqual(clave_malformada.json()["code"], "SEGURIDAD_NO_CONFIGURADA")

    async def test_crear_tarea_idempotente_y_prioriza_la_clave_al_estado(self) -> None:
        """Reproduce la respuesta original aunque el plan se publique después."""
        proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            self.autenticar_como(aplicacion, "prof-01", "profesor", {"tareas.write"})
            transporte = httpx.ASGITransport(app=aplicacion)

            async with aplicacion.router.lifespan_context(aplicacion):
                self.guardar_plan(
                    aplicacion,
                    proyecto_id,
                    "alum-03",
                    "prof-01",
                    "PREPARACION",
                )
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    solicitud = {
                        "proyectoId": proyecto_id,
                        "titulo": "Preparar la memoria",
                        "descripcion": "Primera versión",
                    }
                    sin_clave = await cliente.post("/tareas", json=solicitud)
                    primera = await cliente.post(
                        "/tareas",
                        headers={"Idempotency-Key": "clave-prueba-1"},
                        json=solicitud,
                    )
                    repetida = await cliente.post(
                        "/tareas",
                        headers={"Idempotency-Key": "clave-prueba-1"},
                        json=solicitud,
                    )
                    publicar = await cliente.post(
                        f"/tareas/planes/{proyecto_id}/publicar"
                    )
                    repetida_publicada = await cliente.post(
                        "/tareas",
                        headers={"Idempotency-Key": "clave-prueba-1"},
                        json=solicitud,
                    )
                    clave_reutilizada = await cliente.post(
                        "/tareas",
                        headers={"Idempotency-Key": "clave-prueba-1"},
                        json={**solicitud, "titulo": "Otro título"},
                    )
                    nueva_clave = await cliente.post(
                        "/tareas",
                        headers={"Idempotency-Key": "clave-prueba-2"},
                        json=solicitud,
                    )

            self.assertEqual(primera.status_code, 201)
            self.assertEqual(sin_clave.status_code, 400)
            self.assertEqual(repetida.status_code, 201)
            self.assertEqual(repetida.json(), primera.json())
            self.assertEqual(publicar.status_code, 200)
            self.assertEqual(repetida_publicada.json(), primera.json())
            self.assertEqual(clave_reutilizada.status_code, 409)
            self.assertEqual(
                clave_reutilizada.json()["code"],
                "IDEMPOTENCY_KEY_REUSADA",
            )
            self.assertEqual(nueva_clave.status_code, 409)
            self.assertEqual(nueva_clave.json()["code"], "PLAN_PUBLICADO")

    async def test_consultar_y_publicar_aplican_roles_y_estado(self) -> None:
        """Solo el profesor asignado y el alumno dueño acceden según el estado."""
        proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
        proyecto_vacio = "1b7d4c20-9e53-4a6f-8c12-d3f5a0e78b96"
        tarea = self.tarea_prueba(
            "c1a7f3e2-4b90-4d6a-8f25-6e3d9b0a7c51",
            proyecto_id,
            "Redactar la memoria",
        )
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            transporte = httpx.ASGITransport(app=aplicacion)

            async with aplicacion.router.lifespan_context(aplicacion):
                self.guardar_plan(
                    aplicacion,
                    proyecto_id,
                    "alum-03",
                    "prof-01",
                    "PREPARACION",
                    [tarea],
                )
                self.guardar_plan(
                    aplicacion,
                    proyecto_vacio,
                    "alum-02",
                    "prof-01",
                    "PREPARACION",
                )
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    self.autenticar_como(
                        aplicacion,
                        "prof-01",
                        "profesor",
                        {"tareas.write"},
                    )
                    sin_scope = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    self.autenticar_como(
                        aplicacion,
                        "prof-01",
                        "profesor",
                        {"tareas.read", "tareas.write"},
                    )
                    profesor_consulta = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    publicar_vacio = await cliente.post(
                        f"/tareas/planes/{proyecto_vacio}/publicar"
                    )
                    self.autenticar_como(
                        aplicacion,
                        "alum-03",
                        "alumno",
                        {"tareas.read"},
                    )
                    alumno_preparacion = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    self.autenticar_como(
                        aplicacion,
                        "alum-02",
                        "alumno",
                        {"tareas.read"},
                    )
                    alumno_ajeno = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    self.autenticar_como(
                        aplicacion,
                        "admin-01",
                        "administrador",
                        {"tareas.read"},
                    )
                    administrador = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )
                    self.autenticar_como(
                        aplicacion,
                        "prof-01",
                        "profesor",
                        {"tareas.read", "tareas.write"},
                    )
                    publicado = await cliente.post(
                        f"/tareas/planes/{proyecto_id}/publicar"
                    )
                    publicar_repetido = await cliente.post(
                        f"/tareas/planes/{proyecto_id}/publicar"
                    )
                    self.autenticar_como(
                        aplicacion,
                        "alum-03",
                        "alumno",
                        {"tareas.read"},
                    )
                    alumno_publicado = await cliente.get(
                        "/tareas",
                        params={"proyectoId": proyecto_id},
                    )

            self.assertEqual(profesor_consulta.status_code, 200)
            self.assertEqual(sin_scope.status_code, 403)
            self.assertEqual(alumno_preparacion.status_code, 404)
            self.assertEqual(alumno_preparacion.json()["code"], "PLAN_NO_PUBLICADO")
            self.assertEqual(alumno_ajeno.status_code, 403)
            self.assertEqual(administrador.status_code, 403)
            self.assertEqual(publicar_vacio.status_code, 409)
            self.assertEqual(publicar_vacio.json()["code"], "PLAN_SIN_TAREAS")
            self.assertEqual(publicado.status_code, 200)
            self.assertEqual(publicado.json()["estado"], "PUBLICADO")
            self.assertEqual(publicar_repetido.json(), publicado.json())
            self.assertEqual(alumno_publicado.status_code, 200)

    async def test_completar_tareas_termina_plan_y_guarda_aviso_una_vez(self) -> None:
        """La última tarea termina el plan y registra un único aviso pendiente."""
        proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
        proyecto_preparacion = "1b7d4c20-9e53-4a6f-8c12-d3f5a0e78b96"
        primera_tarea = "c1a7f3e2-4b90-4d6a-8f25-6e3d9b0a7c51"
        ultima_tarea = "d2b8a4f3-5c01-4e79-9a36-7f4e0b1c8d62"
        tarea_prep = "e3c9b5a4-6d12-4f80-ab47-8a5f1c2d9e73"
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
            transporte = httpx.ASGITransport(app=aplicacion)

            async with aplicacion.router.lifespan_context(aplicacion):
                self.guardar_plan(
                    aplicacion,
                    proyecto_id,
                    "alum-03",
                    "prof-01",
                    "PUBLICADO",
                    [
                        self.tarea_prueba(primera_tarea, proyecto_id, "Primera tarea"),
                        self.tarea_prueba(ultima_tarea, proyecto_id, "Última tarea"),
                    ],
                )
                self.guardar_plan(
                    aplicacion,
                    proyecto_preparacion,
                    "alum-03",
                    "prof-01",
                    "PREPARACION",
                    [
                        self.tarea_prueba(
                            tarea_prep,
                            proyecto_preparacion,
                            "Aún no publicada",
                        )
                    ],
                )
                self.autenticar_como(
                    aplicacion,
                    "alum-02",
                    "alumno",
                    {"tareas.write"},
                )
                async with httpx.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                ) as cliente:
                    alumno_ajeno = await cliente.post(
                        f"/tareas/{primera_tarea}/completar"
                    )
                    self.autenticar_como(
                        aplicacion,
                        "alum-03",
                        "alumno",
                        {"tareas.write"},
                    )
                    primera = await cliente.post(
                        f"/tareas/{primera_tarea}/completar"
                    )
                    primera_repetida = await cliente.post(
                        f"/tareas/{primera_tarea}/completar"
                    )
                    preparacion = await cliente.post(
                        f"/tareas/{tarea_prep}/completar"
                    )
                    ultima = await cliente.post(
                        f"/tareas/{ultima_tarea}/completar"
                    )
                    ultima_repetida = await cliente.post(
                        f"/tareas/{ultima_tarea}/completar"
                    )
                    estado = aplicacion.state.almacen.leer()

            self.assertEqual(alumno_ajeno.status_code, 403)
            self.assertEqual(primera.status_code, 200)
            self.assertEqual(primera_repetida.status_code, 200)
            self.assertEqual(preparacion.status_code, 409)
            self.assertEqual(preparacion.json()["code"], "PLAN_NO_PUBLICADO")
            self.assertEqual(ultima.status_code, 200)
            self.assertEqual(ultima_repetida.status_code, 200)
            self.assertEqual(estado["planes"][proyecto_id]["estado"], "TERMINADO")
            self.assertEqual(len(estado["notificaciones_pendientes"]), 1)

    async def test_consumidor_eventos_valida_firma_idempotencia_y_orden(self) -> None:
        """Aplica asignaciones válidas y descarta duplicados y secuencias antiguas."""
        secreto = "secreto-prueba-esb"
        with patch.dict(os.environ, {"HMAC_SECRET": secreto}):
            with tempfile.TemporaryDirectory() as directorio:
                aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")
                transporte = httpx.ASGITransport(app=aplicacion)

                async with aplicacion.router.lifespan_context(aplicacion):
                    async with httpx.AsyncClient(
                        transport=transporte,
                        base_url="http://testserver",
                    ) as cliente:
                        asignado_1 = firmar_evento(
                            {
                                "id": "0b6c2f1e-7a3d-4c58-9e41-5d8a1f3b6c70",
                                "secuencia": 1,
                                "type": "ProyectoAsignado",
                                "version": 1,
                                "occurredAt": "2026-12-10T10:15:02Z",
                                "correlationId": "corr.evento-1",
                                "data": {
                                    "asignacionId": "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44",
                                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                                    "profesorId": "prof-01",
                                    "alumnoId": "alum-03",
                                },
                            },
                            secreto,
                        )
                        duplicado = await cliente.post(
                            "/interno/eventos",
                            json=asignado_1,
                        )
                        aplicado = await cliente.post(
                            "/interno/eventos",
                            json=asignado_1,
                        )
                        asignado_2 = firmar_evento(
                            {
                                "id": "1c7d3e2f-8b4a-5d69-af52-6e9b2f4c7d81",
                                "secuencia": 2,
                                "type": "ProyectoAsignado",
                                "version": 1,
                                "occurredAt": "2026-12-10T10:16:02Z",
                                "correlationId": "corr.evento-2",
                                "data": {
                                    "asignacionId": "4e3c9d2f-6a5b-4f8c-bb72-1d9e3f8a2c55",
                                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                                    "profesorId": "prof-02",
                                    "alumnoId": "alum-03",
                                },
                            },
                            secreto,
                        )
                        reemplazo = await cliente.post(
                            "/interno/eventos",
                            json=asignado_2,
                        )
                        cancelacion_anterior = firmar_evento(
                            {
                                "id": "2d8e4f30-9c5b-6e7a-b063-7f0c3a5d8e92",
                                "secuencia": 3,
                                "type": "AsignacionCancelada",
                                "version": 1,
                                "occurredAt": "2026-12-10T10:17:02Z",
                                "correlationId": "corr.evento-3",
                                "data": {
                                    "asignacionId": "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44",
                                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                                    "profesorId": "prof-01",
                                    "alumnoId": "alum-03",
                                    "motivo": "ERROR_INTERNO",
                                },
                            },
                            secreto,
                        )
                        no_elimina_nueva = await cliente.post(
                            "/interno/eventos",
                            json=cancelacion_anterior,
                        )
                        evento_atrasado = firmar_evento(
                            {
                                "id": "3e9f5041-ad6c-7f8b-c174-8a1d4b6e9fa3",
                                "secuencia": 2,
                                "type": "AsignacionCancelada",
                                "version": 1,
                                "occurredAt": "2026-12-10T10:18:02Z",
                                "correlationId": "corr.evento-4",
                                "data": {
                                    "asignacionId": "4e3c9d2f-6a5b-4f8c-bb72-1d9e3f8a2c55",
                                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                                    "profesorId": "prof-02",
                                    "alumnoId": None,
                                    "motivo": "ERROR_INTERNO",
                                },
                            },
                            secreto,
                        )
                        atrasado = await cliente.post(
                            "/interno/eventos",
                            json=evento_atrasado,
                        )
                        cancelacion_actual = firmar_evento(
                            {
                                "id": "4fa06152-be7d-809c-d285-9b2e5c7f0ab4",
                                "secuencia": 4,
                                "type": "AsignacionCancelada",
                                "version": 1,
                                "occurredAt": "2026-12-10T10:19:02Z",
                                "correlationId": "corr.evento-5",
                                "data": {
                                    "asignacionId": "4e3c9d2f-6a5b-4f8c-bb72-1d9e3f8a2c55",
                                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                                    "profesorId": "prof-02",
                                    "alumnoId": None,
                                    "motivo": "ERROR_INTERNO",
                                },
                            },
                            secreto,
                        )
                        cancelado = await cliente.post(
                            "/interno/eventos",
                            json=cancelacion_actual,
                        )
                        estado = aplicacion.state.almacen.leer()

                self.assertEqual(duplicado.status_code, 204)
                self.assertEqual(aplicado.status_code, 204)
                self.assertEqual(reemplazo.status_code, 204)
                self.assertEqual(no_elimina_nueva.status_code, 204)
                self.assertEqual(atrasado.status_code, 204)
                self.assertEqual(cancelado.status_code, 204)
                self.assertNotIn(
                    "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    estado["copia_asignaciones"],
                )
                self.assertEqual(
                    estado["secuencias_por_proyecto"][
                        "7c9e6679-7425-40de-944b-e07fc1f90ae7"
                    ],
                    4,
                )

    async def test_consumidor_eventos_falla_cerrado_sin_secreto_hmac(self) -> None:
        """No procesa eventos si falta el secreto compartido."""
        with patch.dict(os.environ, {"HMAC_SECRET": ""}):
            aplicacion = crear_aplicacion()
        transporte = httpx.ASGITransport(app=aplicacion)
        async with httpx.AsyncClient(
            transport=transporte,
            base_url="http://testserver",
        ) as cliente:
            respuesta = await cliente.post(
                "/interno/eventos",
                json={
                    "id": "0b6c2f1e-7a3d-4c58-9e41-5d8a1f3b6c70",
                    "secuencia": 1,
                    "type": "ProyectoAsignado",
                    "version": 1,
                    "occurredAt": "2026-12-10T10:15:02Z",
                    "correlationId": "corr.evento-1",
                    "data": {
                        "asignacionId": "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44",
                        "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                        "profesorId": "prof-01",
                        "alumnoId": "alum-03",
                    },
                    "signature": f"sha256={'a' * 64}",
                },
            )

        self.assertEqual(respuesta.status_code, 503)
        self.assertEqual(respuesta.json()["code"], "SEGURIDAD_NO_CONFIGURADA")

    async def test_consumidor_eventos_rechaza_firma_invalida(self) -> None:
        """Una firma incorrecta recibe 401 y no modifica el estado."""
        secreto = "secreto-prueba-esb"
        with patch.dict(os.environ, {"HMAC_SECRET": secreto}):
            aplicacion = crear_aplicacion()
        evento = firmar_evento(
            {
                "id": "0b6c2f1e-7a3d-4c58-9e41-5d8a1f3b6c70",
                "secuencia": 1,
                "type": "ProyectoAsignado",
                "version": 1,
                "occurredAt": "2026-12-10T10:15:02Z",
                "correlationId": "corr.evento-1",
                "data": {
                    "asignacionId": "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44",
                    "proyectoId": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                    "profesorId": "prof-01",
                    "alumnoId": "alum-03",
                },
            },
            secreto,
        )
        evento["signature"] = f"sha256={'b' * 64}"
        transporte = httpx.ASGITransport(app=aplicacion)
        async with httpx.AsyncClient(
            transport=transporte,
            base_url="http://testserver",
        ) as cliente:
            respuesta = await cliente.post("/interno/eventos", json=evento)

        self.assertEqual(respuesta.status_code, 401)
        self.assertEqual(respuesta.json()["code"], "FIRMA_INVALIDA")

    # Comprueba que el inicio crea el esquema persistido si aún no existe.
    async def test_inicio_crea_esquema_persistido(self) -> None:
        """Al iniciar, se crea la estructura vacía del estado."""
        with tempfile.TemporaryDirectory() as directorio:
            fichero_datos = Path(directorio) / "tareas.json"
            aplicacion = crear_aplicacion(fichero_datos)

            async with aplicacion.router.lifespan_context(aplicacion):
                self.assertEqual(
                    json.loads(fichero_datos.read_text(encoding="utf-8")),
                    {
                        "planes": {},
                        "claves_idempotencia": {},
                        "copia_asignaciones": {},
                        "eventos_procesados": {},
                        "secuencias_por_proyecto": {},
                        "notificaciones_pendientes": {},
                    },
                )

    # Comprueba que el estado vacío anterior se completa sin perder datos.
    def test_inicializar_migra_objeto_vacio(self) -> None:
        """Un JSON vacío existente se normaliza al esquema actual."""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "tareas.json"
            ruta.write_text("{}", encoding="utf-8")
            almacen = AlmacenJson(ruta, Path(directorio) / "ejecucion" / "tareas.tmp")

            almacen.inicializar()

            self.assertEqual(
                almacen.leer(),
                {
                    "planes": {},
                    "claves_idempotencia": {},
                    "copia_asignaciones": {},
                    "eventos_procesados": {},
                    "secuencias_por_proyecto": {},
                    "notificaciones_pendientes": {},
                },
            )

    # Comprueba que leer el estado usa memoria tras la validación inicial.
    def test_leer_no_relee_el_json_despues_de_inicializar(self) -> None:
        """Las lecturas sucesivas no vuelven a analizar el fichero."""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "tareas.json"
            ruta.write_text("{}", encoding="utf-8")
            almacen = AlmacenJson(ruta, Path(directorio) / "ejecucion" / "tareas.tmp")

            with patch(
                "sistemas.tareas.tareas_server.json.load",
                wraps=json.load,
            ) as cargar_json:
                almacen.inicializar()
                almacen.leer()
                almacen.leer()

            self.assertEqual(cargar_json.call_count, 1)

    # Impide que un esquema desconocido se acepte o se sobrescriba silenciosamente.
    def test_inicializar_rechaza_y_conserva_campos_desconocidos(self) -> None:
        """Un documento incompatible falla sin modificar el original."""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "tareas.json"
            datos = {"campo_desconocido": {"valor": 1}}
            ruta.write_text(json.dumps(datos), encoding="utf-8")
            almacen = AlmacenJson(ruta, Path(directorio) / "ejecucion" / "tareas.tmp")

            with self.assertRaises(ValidationError):
                almacen.inicializar()

            self.assertEqual(json.loads(ruta.read_text(encoding="utf-8")), datos)

    # Comprueba que cada colección conserva su estado tipado tras un ciclo JSON.
    def test_roundtrip_del_estado_completo(self) -> None:
        """Planes, idempotencia, eventos y avisos sobreviven al almacenamiento."""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "tareas.json"
            almacen = AlmacenJson(ruta, Path(directorio) / "ejecucion" / "tareas.tmp")
            almacen.inicializar()
            proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
            tarea_id = "c1a7f3e2-4b90-4d6a-8f25-6e3d9b0a7c51"
            asignacion_id = "3f2b8c1e-5d4a-4e7b-9a61-0c8d2f7e1b44"
            evento_id = "0b6c2f1e-7a3d-4c58-9e41-5d8a1f3b6c70"
            datos = {
                "planes": {
                    proyecto_id: {
                        "proyecto_id": proyecto_id,
                        "alumno_id": "alum-03",
                        "estado": "PREPARACION",
                        "tareas": [
                            {
                                "id": tarea_id,
                                "proyecto_id": proyecto_id,
                                "titulo": "Redactar la memoria",
                                "descripcion": "Primer borrador",
                                "completada": False,
                                "creada_en": "2026-12-11T09:00:00Z",
                            }
                        ],
                    }
                },
                "claves_idempotencia": {
                    "alum-03:clave-1234": {
                        "huella_solicitud": "a" * 64,
                        "codigo_http": 201,
                        "cuerpo_respuesta": {"id": tarea_id},
                    }
                },
                "copia_asignaciones": {
                    proyecto_id: {
                        "profesor_id": "prof-01",
                        "asignacion_id": asignacion_id,
                    }
                },
                "eventos_procesados": {
                    evento_id: {
                        "tipo": "ProyectoAsignado",
                        "proyecto_id": proyecto_id,
                        "secuencia": 1,
                    }
                },
                "secuencias_por_proyecto": {proyecto_id: 1},
                "notificaciones_pendientes": {
                    proyecto_id: {
                        "proyecto_id": proyecto_id,
                        "payload": {
                            "motivo": "Todas las tareas del plan han sido completadas"
                        },
                    }
                },
            }

            almacen.escribir(datos)

            almacen_reiniciado = AlmacenJson(
                ruta,
                Path(directorio) / "ejecucion" / "tareas.tmp",
            )
            almacen_reiniciado.inicializar()
            estado_guardado = almacen_reiniciado.leer()
            self.assertEqual(estado_guardado["planes"], datos["planes"])
            self.assertEqual(
                estado_guardado["claves_idempotencia"],
                datos["claves_idempotencia"],
            )
            self.assertEqual(
                estado_guardado["copia_asignaciones"],
                datos["copia_asignaciones"],
            )
            self.assertEqual(
                estado_guardado["eventos_procesados"],
                datos["eventos_procesados"],
            )
            self.assertEqual(
                estado_guardado["secuencias_por_proyecto"],
                datos["secuencias_por_proyecto"],
            )
            self.assertEqual(
                estado_guardado["notificaciones_pendientes"],
                datos["notificaciones_pendientes"],
            )

    # Comprueba que las actualizaciones concurrentes no pierden modificaciones.
    def test_actualizaciones_concurrentes_se_serializan(self) -> None:
        """Cada transacción lee y escribe el estado bajo el mismo bloqueo."""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "tareas.json"
            almacen = AlmacenJson(ruta, Path(directorio) / "ejecucion" / "tareas.tmp")
            almacen.inicializar()

            def incrementar_secuencia(estado: EstadoDatos) -> None:
                proyecto_id = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
                estado.secuencias_por_proyecto[proyecto_id] = (
                    estado.secuencias_por_proyecto.get(proyecto_id, 0) + 1
                )

            with ThreadPoolExecutor(max_workers=8) as ejecutor:
                futuros = [
                    ejecutor.submit(almacen.actualizar, incrementar_secuencia)
                    for _ in range(40)
                ]
                for futuro in futuros:
                    futuro.result()

            self.assertEqual(
                almacen.leer()["secuencias_por_proyecto"][
                    "7c9e6679-7425-40de-944b-e07fc1f90ae7"
                ],
                40,
            )

    # Comprueba que el estado del servicio es correcto con un fichero JSON válido.
    async def test_estado_correcto_con_json_valido(self) -> None:
        """Un fichero JSON válido produce estado de salud correcto."""
        with tempfile.TemporaryDirectory() as directorio:
            aplicacion = crear_aplicacion(Path(directorio) / "tareas.json")

            async with aplicacion.router.lifespan_context(aplicacion):
                ruta_estado = next(
                    ruta for ruta in aplicacion.routes
                    if getattr(ruta, "path", None) == "/health"
                )
                respuesta = await ruta_estado.endpoint()

                self.assertEqual(respuesta.status, "ok")
                self.assertEqual(respuesta.servicio, "tareas")

    # Comprueba que un fichero inválido se rechaza al cargar el estado.
    async def test_inicio_rechaza_json_invalido(self) -> None:
        """Un JSON mal formado impide inicializar el almacenamiento."""
        with tempfile.TemporaryDirectory() as directorio:
            fichero_datos = Path(directorio) / "tareas.json"
            fichero_datos.write_text("{invalid-json", encoding="utf-8")
            aplicacion = crear_aplicacion(fichero_datos)

            with self.assertRaises(RuntimeError):
                async with aplicacion.router.lifespan_context(aplicacion):
                    pass

    # Comprueba que /health detecta si desaparece el fichero ya cargado.
    async def test_estado_degradado_si_desaparece_el_fichero(self) -> None:
        """La comprobación de salud detecta la pérdida de la ruta persistida."""
        with tempfile.TemporaryDirectory() as directorio:
            fichero_datos = Path(directorio) / "tareas.json"
            aplicacion = crear_aplicacion(fichero_datos)

            async with aplicacion.router.lifespan_context(aplicacion):
                fichero_datos.unlink()
                ruta_estado = next(
                    ruta for ruta in aplicacion.routes
                    if getattr(ruta, "path", None) == "/health"
                )
                respuesta = await ruta_estado.endpoint()

                self.assertIsInstance(respuesta, JSONResponse)
                self.assertEqual(respuesta.status_code, 503)
                self.assertEqual(
                    json.loads(respuesta.body),
                    {"status": "degradado", "servicio": "tareas"},
                )


TipoErrorPrueba = tuple[type[BaseException], BaseException, TracebackType | None]


class ResultadoVisual(unittest.TestResult):
    def __init__(self) -> None:
        super().__init__()
        self.resultados: list[tuple[str, str]] = []

    def addSuccess(self, test: TestCase) -> None:
        super().addSuccess(test)
        self.resultados.append((self.descripcion(test), "OK"))

    def addFailure(self, test: TestCase, err: TipoErrorPrueba) -> None:
        super().addFailure(test, err)
        self.resultados.append((self.descripcion(test), "FALLO"))

    def addError(self, test: TestCase, err: TipoErrorPrueba) -> None:
        super().addError(test, err)
        self.resultados.append((self.descripcion(test), "ERROR"))

    def addSkip(self, test: TestCase, reason: str) -> None:
        super().addSkip(test, reason)
        self.resultados.append((self.descripcion(test), "OMITIDA"))

    @staticmethod
    def descripcion(test: TestCase) -> str:
        return test.shortDescription() or test.id()


def mostrar_resultados(resultado: ResultadoVisual) -> None:
    correctas = sum(estado == "OK" for _, estado in resultado.resultados)
    lineas = [
        "RESULTADOS DE LAS PRUEBAS UNITARIAS DE TAREAS",
        *(f"[{estado}] {descripcion}" for descripcion, estado in resultado.resultados),
        (
            f"Resumen: {resultado.testsRun} pruebas, {correctas} correctas, "
            f"{len(resultado.failures)} fallos, {len(resultado.errors)} errores, "
            f"{len(resultado.skipped)} omitidas"
        ),
    ]
    ancho = max(64, max(len(linea) for linea in lineas) + 4)
    borde = "+" + "-" * (ancho - 2) + "+"

    print(borde)
    for linea in lineas:
        print(f"| {linea.ljust(ancho - 4)} |")
    print(borde)

    for prueba, detalle in resultado.failures + resultado.errors:
        print(f"\nDetalle: {resultado.descripcion(prueba)}")
        print(detalle)


def ejecutar_pruebas() -> bool:
    conjunto = unittest.defaultTestLoader.loadTestsFromTestCase(PruebasTareas)
    resultado = ResultadoVisual()
    resultado.startTestRun()
    conjunto.run(resultado)
    resultado.stopTestRun()
    mostrar_resultados(resultado)
    return resultado.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if ejecutar_pruebas() else 1)
