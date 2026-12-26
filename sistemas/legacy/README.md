# Legado de profesorado

Simulación de un sistema antiguo del departamento que guarda los datos de los profesores y cuántos proyectos puede supervisar cada uno. Implementado en Python con la librería estándar; expone una interfaz XML-RPC, como haría un sistema de hace años, e identifica a cada profesor con un número entero (`1`), el mismo que usa la v1. Ningún servicio lo llama directamente: siempre se accede a través del adaptador. Es la v1 del sistema de profesorado: el servicio "Profesorado" lo sustituye mediante la fachada Strangler Fig, y el legado sigue disponible para volver atrás.

## Operaciones XML-RPC

| Operación | Descripción |
|---|---|
| `obtenerProfesor` | Devuelve los datos de un profesor a partir de su id numérico |
| `cargaDocente` | Devuelve cuántos proyectos supervisa un profesor y su cupo máximo |
| `reservarCupo` | Reserva un hueco en el cupo del profesor; falla si ya está lleno |
| `liberarCupo` | Libera un hueco reservado previamente |
| `listarProfesores` | Devuelve todos los profesores con su cupo y sus reservas |

## Modo lento

En modo demo, y con la migración desactivada para que las peticiones lleguen al legado, este puede retrasar sus respuestas para simular un sistema antiguo que tarda en contestar. Así se comprueba que el adaptador corta la espera con un timeout y que la asignación se cancela de forma controlada.

## Configuración

| Variable | Descripción |
|---|---|
| `LEGACY_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero con los profesores y sus cupos |
| `SLOW_MODE_MS` | Retraso añadido a cada respuesta; solo en modo demo |
