# Contratos

Contrato formal de cada servicio de dominio, del sistema de profesorado y de cada canal de mensajes. Los contratos se escriben antes de implementar, se versionan en el repositorio y cada servicio debe cumplir el suyo. Sus ejemplos son ejecutables. Cualquier cambio en un contrato se hace mediante un pull request revisado por los componentes que lo usan.

## Contenido

| Fichero | Formato | Qué define |
|---|---|---|
| `proyectos.yaml` | OpenAPI | API REST de "Proyectos" |
| `asignaciones.yaml` | OpenAPI | API REST de "Asignaciones" |
| `tareas.yaml` | OpenAPI | API REST de "Tareas" |
| `revisiones.yaml` | OpenAPI | API REST de "Revisiones" |
| `profesorado.yaml` | OpenAPI | API REST del sistema de profesorado: la v1, que ofrece el adaptador del legado, y la v2, que ofrece "Profesorado" |
| `eventos.yaml` | AsyncAPI | Canales del bus y sus eventos: `ProyectoAsignado` y `AsignacionCancelada` |

## Versionado

Cada contrato es un único fichero e indica su versión. Solo el sistema de profesorado tiene dos versiones a la vez, así que es el único cuyas rutas llevan prefijo (`/v1/…`, `/v2/…`); las de los demás servicios van sin él. Cuando un cambio es incompatible, se añade una versión nueva que convive con la anterior mientras haya consumidores que la usen. Las rutas de la versión antigua se marcan como obsoletas en el contrato y sus respuestas incluyen las cabeceras `Deprecation`, `Sunset` y `Link`, que apunta a la versión que la sustituye.
