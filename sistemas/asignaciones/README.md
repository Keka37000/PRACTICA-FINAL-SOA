# Servicio "Asignaciones"

Registra qué profesor supervisa cada proyecto y orquesta la saga de asignación. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio.

## Funciones

- **Asignación de profesor:** solo el administrador puede asignar un profesor a un proyecto entregado, indicando el id del profesor. Cada proyecto tiene un único profesor y la asignación no se puede cambiar una vez confirmada.
- **Validación del profesor:** antes de asignar, comprueba con el sistema de profesorado, a través de la fachada Strangler Fig, que el id corresponde a un profesor. Usa la v1 del contrato de profesorado, de modo que sigue funcionando igual tanto si la atiende el legado como "Profesorado". Como la v1 identifica a los profesores con un número, convierte el id del IdP (`prof-01`) en su número (`1`) antes de llamar, y al revés al leer la respuesta. Todas las llamadas a la fachada van con mTLS. Si no existe o no es un profesor, responde 422.
- **Orquestación de la saga:** coordina los pasos de la asignación y, si alguno falla, deshace los anteriores en orden inverso.
- **Publicación de eventos:** publica `ProyectoAsignado` cuando la asignación se confirma y `AsignacionCancelada` cuando se deshace. Cada evento lleva su `id` y su `secuencia`.
- **Consulta de asignaciones:** el alumno ve las asignaciones de sus proyectos, el profesor las suyas y el administrador todas. Cualquier otro acceso se responde con 403. Además, ofrece el listado completo de asignaciones, que los demás servicios usan para cargar su copia local al arrancar.

## Saga de asignación

| Paso | Servicio | Acción | Compensación |
|---|---|---|---|
| 1 | "Asignaciones" | Crea la asignación en PENDIENTE | Pasa a CANCELADA y publica `AsignacionCancelada` |
| 2 | Profesorado (legado o "Profesorado", según la migración) | Reserva un hueco en el cupo del profesor | Libera el hueco |
| 3 | "Proyectos" | ENTREGADO → ASIGNADO | Vuelve a ENTREGADO |
| 4 | "Tareas" | Abre el plan de tareas del proyecto | Elimina el plan |
| 5 | "Asignaciones" | CONFIRMADA y publica `ProyectoAsignado` | — |

Si el sistema de profesorado no responde, la asignación termina en CANCELADA con un error claro. El estado de cada paso se guarda en el fichero JSON, de modo que la saga se retoma donde se quedó si el servicio se reinicia.

### Qué ocurre si falla un paso

| Fallo | Resultado |
|---|---|
| Profesorado no responde al validar | 503 `PROFESORADO_NO_DISPONIBLE`; no se crea la asignación |
| El profesor no tiene cupo | CANCELADA con `CUPO_AGOTADO` |
| Profesorado no responde al reservar | CANCELADA con `PROFESORADO_NO_DISPONIBLE` |
| El proyecto no existe o no está ENTREGADO | CANCELADA con `PROYECTO_NO_ASIGNABLE` |
| "Proyectos" no responde | CANCELADA con `PROYECTOS_NO_DISPONIBLE` |
| "Tareas" no responde o el plan es de otro alumno | CANCELADA con `TAREAS_NO_DISPONIBLES` |
| Cualquier otro error | CANCELADA con `ERROR_INTERNO` |

- **Reserva repetida:** antes de reservar se listan las reservas del profesor y, si ya hay una de ese proyecto, se reutiliza.
- **Paso sin respuesta:** si un paso termina en timeout o 5xx no se sabe si llegó a hacerse, así que también se compensa: se libera la reserva de ese proyecto, se llama a `compensar-asignacion` o se elimina el plan.
- **Compensación fallida:** se reintenta hasta lograrla. Mientras tanto la asignación sigue en PENDIENTE; después pasa a CANCELADA y publica `AsignacionCancelada`.
- **Token de servicio:** necesita los scopes `profesores.read`, `profesores.write`, `proyectos.saga` y `tareas.planes`.

## Configuración

| Variable | Descripción |
|---|---|
| `ASIGNACIONES_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos |
| `FACHADA_URL` | Dirección de la fachada Strangler Fig de profesorado |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `TAREAS_URL` | Dirección de "Tareas" |
| `ESB_URL` | Dirección del bus de mensajes |
| `SAGA_STEP_DELAY_MS` | Pausa entre pasos de la saga; solo en modo demo |
