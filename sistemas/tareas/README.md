# Servicio "Tareas"

Gestiona las tareas que el profesor plantea en cada proyecto y que el alumno va completando.

## Tecnologías

- Python
- FastAPI para la API HTTP
- Uvicorn como servidor ASGI
- Fichero JSON para el almacenamiento local

Las dependencias están declaradas en [requirements.txt](./requirements.txt).

## Funciones

- **Plan de tareas:** cada proyecto tiene un plan, abierto en estado `PREPARACION` como paso de la saga de asignación. Si la saga falla después, se elimina el plan.
- **Creación y publicación:** el profesor asignado crea una o más tareas mientras el plan está en `PREPARACION`. Cuando termina de definirlas, publica el plan; un plan vacío no se puede publicar. La publicación congela la lista de tareas.
- **API pública:** `GET /tareas`, `POST /tareas`, `POST /tareas/planes/{proyectoId}/publicar` y `POST /tareas/{tareaId}/completar` consultan, crean, publican y completan tareas con las reglas de acceso del dominio.
- **Acceso del alumno:** el alumno dueño del proyecto solo puede consultar y completar las tareas después de que el plan esté `PUBLICADO`. Durante la preparación, solo el profesor asignado puede consultar el plan.
- **Fin del plan:** al completar todas las tareas publicadas, el plan pasa a `TERMINADO` y guarda una notificación pendiente para "Proyectos" con scope `proyectos.estado`. Desde la publicación ya no se pueden crear más tareas.
- **Entrega de notificaciones:** la llamada a "Proyectos" y sus reintentos quedan pendientes de la fase de notificaciones; completar la última tarea no pierde el aviso, que ya queda persistido.
- **Consulta:** el alumno ve las tareas de sus proyectos y el profesor las de los proyectos que tiene asignados. El administrador no tiene acceso a las tareas. Cualquier otro acceso se responde con 403.
- **Paso de la saga:** cuando "Asignaciones" asigna un profesor, este servicio abre el plan en `PREPARACION`. Si la saga falla en un paso posterior, elimina el plan.
- **Rutas internas de saga:** `POST /interno/planes` abre o reutiliza el plan y `DELETE /interno/planes/{proyectoId}` lo elimina como compensación. Ambas rutas permanecen cerradas con `503` hasta integrar la librería común de seguridad.
- **Eventos de asignación:** `POST /interno/eventos` verifica la firma HMAC del ESB y actualiza la copia local de asignaciones descartando duplicados y eventos atrasados.
- **Copia local de asignaciones:** mantiene qué profesor tiene asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede crear o ver tareas. Al arrancar, carga el estado completo desde "Asignaciones".
- **Idempotencia:** `POST /tareas` acepta una `Idempotency-Key`. Tras autenticar y validar la petición, Tareas comprueba la clave antes del estado del plan: repetirla con el mismo cuerpo devuelve la respuesta original incluso si el plan ya se publicó o terminó; con otro cuerpo responde 409.

## Configuración

| Variable | Descripción |
|---|---|
| `TAREAS_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos (por defecto, `datos/base/tareas.json`) |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `ASIGNACIONES_URL` | Dirección de "Asignaciones", para la carga inicial |
| `ESB_URL` | Dirección del bus de mensajes |
| `HMAC_SECRET` | Secreto compartido con el ESB para verificar los eventos |

La validación JWT se integrará cuando esté disponible la librería común de seguridad;
hasta entonces, las rutas protegidas rechazan con `503` si reciben un Bearer y `401`
si no se envía ninguno.
Si `HMAC_SECRET` no está configurado, el consumidor de eventos responde `503`.

El fichero temporal de escritura se crea en `datos/ejecucion/tareas.json.tmp`.

## Estado persistido

El fichero JSON contiene:

- `planes`: planes por proyecto, con alumno, estado y tareas.
- `claves_idempotencia`: huella de la petición y respuesta original.
- `copia_asignaciones`: profesor y asignación conocidos localmente.
- `eventos_procesados` y `secuencias_por_proyecto`: deduplicación y orden por proyecto.
- `notificaciones_pendientes`: avisos a Proyectos aún no entregados.

Al arrancar se valida el documento y se completa el esquema si faltan colecciones
vacías. El estado validado se mantiene en memoria; las lecturas no vuelven a analizar
el JSON. Cada modificación se serializa bajo un bloqueo del proceso y se persiste con
un reemplazo atómico antes de actualizar la copia en memoria.
Este bloqueo no coordina varios procesos; para ejecutar varios workers habría que
añadir coordinación entre procesos o cambiar de almacenamiento.
