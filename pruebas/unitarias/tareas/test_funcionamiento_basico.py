
import json
import tempfile
import unittest
from pathlib import Path
from types import TracebackType
from unittest.case import TestCase

from fastapi.responses import JSONResponse
from pydantic import ValidationError

from sistemas.tareas.tareas_server import RespuestaSalud, crear_aplicacion

# Pruebas unitarias. No son todas de monento, pero para ir comprobando
class PruebasTareas(unittest.IsolatedAsyncioTestCase):

    # Comprueba que el modelo rechaza estados no definidos en el contrato.
    def test_respuesta_salud_rechaza_estado_no_contemplado(self) -> None:
        """El modelo rechaza estados de salud no definidos."""
        with self.assertRaises(ValidationError):
            RespuestaSalud(status="invalido", servicio="tareas")

    # Comprueba que el inicio crea el fichero de datos si todavía no existe.
    async def test_inicio_crea_fichero_json_vacio(self) -> None:
        """Al iniciar, se crea un fichero JSON vacío si no existía."""
        with tempfile.TemporaryDirectory() as directorio:
            fichero_datos = Path(directorio) / "tareas.json"
            aplicacion = crear_aplicacion(fichero_datos)

            async with aplicacion.router.lifespan_context(aplicacion):
                self.assertEqual(
                    json.loads(fichero_datos.read_text(encoding="utf-8")),
                    {}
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

    # Comprueba que un fichero JSON inválido provoca una respuesta HTTP 503.
    async def test_estado_degradado_con_json_invalido(self) -> None:
        """Un fichero JSON inválido devuelve HTTP 503 y estado degradado."""
        with tempfile.TemporaryDirectory() as directorio:
            fichero_datos = Path(directorio) / "tareas.json"
            aplicacion = crear_aplicacion(fichero_datos)

            async with aplicacion.router.lifespan_context(aplicacion):
                fichero_datos.write_text("{invalid-json", encoding="utf-8")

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
