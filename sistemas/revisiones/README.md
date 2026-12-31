# Servicio "Revisiones"

Gestiona la calificación y el comentario final que el profesor hace de cada proyecto. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio.

## Funciones

- **Calificación:** el profesor asignado califica un proyecto en estado TERMINADO con una nota y un comentario. Cada proyecto tiene una única revisión. Antes de guardarla, consulta el estado en "Proyectos" reenviando el token del profesor, que necesita también el scope `proyectos.read`.
- **Resultado del antiplagio:** al revisar un proyecto, el profesor consulta también el porcentaje de similitud que guarda "Proyectos", como información de apoyo; el endpoint de agregación del gateway lo reúne con la revisión.
- **Cierre del proyecto:** al guardar la calificación, avisa a "Proyectos" con un token de servicio y scope `proyectos.estado`, enviando `calificacionFinal` y `revisionId`. `motivo` es opcional. Si "Proyectos" no responde, Revisiones conserva la notificación pendiente y la reintenta; la operación de "Proyectos" es idempotente. Este estado de entrega es interno, no parte de la revisión que recibe el cliente.
- **Consulta:** el alumno ve la revisión de sus proyectos y el profesor la de los proyectos que tiene asignados. El administrador no tiene acceso a las revisiones. Cualquier otro acceso se responde con 403.
- **Copia local de asignaciones:** mantiene qué profesor tiene asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede calificar o ver cada revisión. Al arrancar, carga el estado completo desde "Asignaciones".
- **Idempotencia:** las peticiones de creación aceptan una `Idempotency-Key`; si la misma petición llega dos veces, la revisión solo se crea una vez.

## Configuración

| Variable | Descripción |
|---|---|
| `REVISIONES_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `ASIGNACIONES_URL` | Dirección de "Asignaciones", para la carga inicial |
| `ESB_URL` | Dirección del bus de mensajes |
