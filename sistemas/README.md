# Sistemas

Servicios que forman el núcleo del sistema. Cada uno se ejecuta en su propio contenedor, tiene su propio README y, en el caso de los servicios de dominio, guarda sus datos en un fichero JSON al que solo él accede.

| Carpeta | Servicio | Lenguaje | Función |
|---|---|---|---|
| `idp/` | Proveedor de identidad | Node.js | Usuarios, roles y emisión de tokens JWT |
| `proyectos/` | "Proyectos" | Python | Entregas de los alumnos y su estado |
| `asignaciones/` | "Asignaciones" | Python | Profesor asignado a cada proyecto |
| `tareas/` | "Tareas" | Python | Tareas que el profesor plantea y el alumno completa |
| `revisiones/` | "Revisiones" | Python | Calificación y comentario final del profesor |
| `legacy/` | Legado de profesorado | Python | Sistema antiguo XML-RPC con los datos y el cupo de cada profesor (v1) |
| `profesorado/` | "Profesorado" | Python | Servicio nuevo que sustituye al legado (v2) |

## Cómo se relacionan

- Los clientes nunca llaman directamente a estos servicios: siempre pasan por el gateway.
- Ningún servicio lee los datos de otro. Se comunican por REST dentro de la red privada de Docker o mediante eventos del bus. La llamada de "Asignaciones" a la fachada de profesorado va, además, con mTLS.
- "Proyectos", "Tareas" y "Revisiones" mantienen una copia local de qué profesor tiene asignado cada proyecto, que se actualiza con los eventos que publica "Asignaciones". Así cada uno decide quién puede ver sus datos sin tener que preguntar a otro servicio.
- Al legado y a "Profesorado" solo se accede a través de la fachada Strangler Fig, que decide cuál atiende cada petición. Al legado, además, se llega a través del adaptador, que también usa "Profesorado" para importar los datos del legado cada vez que se activa la migración.

## Roles y permisos

| Rol | Puede |
|---|---|
| Alumno | Ver y gestionar sus proyectos, completar sus tareas y ver su revisión |
| Profesor | Ver los proyectos que tiene asignados, crear tareas en ellos y calificarlos cuando están terminados |
| Administrador | Ver todos los proyectos y asignar un profesor a cada uno; no accede a tareas ni revisiones |

Cualquier intento de acceder a un recurso ajeno se responde con 403.
