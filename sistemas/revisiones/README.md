# Servicio "Revisiones"

Gestiona la calificación y el comentario final que el profesor hace de cada proyecto. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio.

## Funciones

- **Calificación:** el profesor asignado califica un proyecto en estado TERMINADO con una nota y un comentario. Cada proyecto tiene una única revisión. Antes de guardarla, consulta el estado en "Proyectos" reenviando el token del profesor, que necesita también el scope `proyectos.read`.
- **Resultado del antiplagio:** al revisar un proyecto, el profesor consulta también el porcentaje de similitud que guarda "Proyectos", como información de apoyo; el endpoint de agregación del gateway lo reúne con la revisión.
- **Cierre del proyecto:** al guardar la calificación, avisa a "Proyectos" con un token de servicio y scope `proyectos.estado`, enviando `calificacionFinal` y `revisionId`. `motivo` es opcional. Si "Proyectos" no responde, Revisiones conserva la notificación pendiente y la reintenta; la operación de "Proyectos" es idempotente. Este estado de entrega es interno, no parte de la revisión que recibe el cliente.
- **Consulta:** el alumno ve la revisión de sus proyectos y el profesor la de los proyectos que tiene asignados. El administrador no tiene acceso a las revisiones. Cualquier otro acceso se responde con 403.
- **Copia local de asignaciones:** mantiene qué profesor y alumno tienen asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede calificar o ver cada revisión. Descarta eventos duplicados y atrasados, y verifica la firma HMAC.
- **Idempotencia:** las peticiones de creación aceptan una `Idempotency-Key`; si la misma petición llega dos veces, la revisión solo se crea una vez.
- **Reintentos:** el aviso de calificación se persiste antes de enviarse y se reintenta periódicamente si Proyectos no lo confirma. Un fallo del aviso no revierte la revisión.

## Configuración

| Variable | Descripción |
|---|---|
| `REVISIONES_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON (por defecto, `datos/base/revisiones.json`) |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `JWT_PUBLIC_KEY_PEM` | Clave pública RSA del IdP para validar JWT |
| `JWT_ISSUER` | Emisor esperado de los JWT |
| `JWT_AUDIENCE` | Audiencia esperada de los JWT |
| `PROYECTOS_SERVICE_TOKEN` | Bearer de servicio con scope `proyectos.estado` |
| `HMAC_SECRET` | Secreto compartido con el bus para verificar eventos |
| `PROYECTOS_TIMEOUT_SECONDS` | Timeout de las llamadas a Proyectos (por defecto, 2) |
| `NOTIFICATION_RETRY_SECONDS` | Intervalo de reintento de avisos (por defecto, 5) |

La copia de asignaciones se reconstruye mediante los eventos definidos en
`contratos/eventos.yaml`; el contrato de Revisiones no define una carga inicial
desde Asignaciones.

El servicio comprueba en `/health` el almacenamiento y que estén configuradas
las variables necesarias para validar JWT, consumir eventos y comunicarse con
Proyectos.

El bloqueo del fichero JSON coordina peticiones del mismo proceso. El arranque
incluido usa un único worker; varios workers necesitarían coordinación entre
procesos o un almacenamiento transaccional.
