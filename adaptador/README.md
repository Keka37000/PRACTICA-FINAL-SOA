# Adaptador del legado

Capa que se sitúa delante del legado de profesorado y lo hace accesible al resto del sistema como un servicio REST más. Implementado en Python. Nadie habla XML-RPC con el legado salvo él: la fachada Strangler Fig le envía las peticiones de la v1, "Profesorado" lo usa para importar los datos del legado cada vez que se activa la migración, y el adaptador las traduce y se comunica con el legado. Su API REST es la v1 del contrato de profesorado.

## Funciones

- **Traducción de protocolo:** convierte las peticiones REST en llamadas XML-RPC al legado, y sus respuestas en JSON.
- **Traducción de identificadores:** convierte los ids del sistema (`prof-01`) en los identificadores de empleado del legado (`EMP-0042`) y viceversa.
- **Traducción de errores:** transforma los fallos del legado (profesor inexistente, cupo lleno) en errores HTTP claros con el formato común del sistema.
- **Timeouts:** si el legado tarda más de lo permitido, corta la espera y responde con un error, en lugar de dejar bloqueada la saga.
- **Cortocircuito:** si el legado falla varias veces seguidas, deja de llamarlo durante un tiempo y responde con un error inmediato. Pasado ese tiempo, vuelve a probar.
- **Sin reintentos a ciegas:** las operaciones de reserva no se repiten automáticamente, porque el legado no es idempotente. Antes de repetir una reserva se consulta la carga docente del profesor.

## Endpoints

| Método y ruta | Operación del legado |
|---|---|
| `GET /profesores/{id}` | `obtenerProfesor` |
| `GET /profesores/{id}/carga` | `cargaDocente` |
| `POST /profesores/{id}/reservas` | `reservarCupo` |
| `DELETE /profesores/{id}/reservas/{reserva}` | `liberarCupo` |

## Configuración

| Variable | Descripción |
|---|---|
| `ADAPTADOR_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `LEGACY_URL` | Dirección XML-RPC del legado |
| `TIMEOUT_MS` | Tiempo máximo de espera de cada llamada al legado |
| `CIRCUIT_FAILURES` | Fallos seguidos que abren el cortocircuito |
| `CIRCUIT_RESET_MS` | Tiempo que el cortocircuito permanece abierto |
