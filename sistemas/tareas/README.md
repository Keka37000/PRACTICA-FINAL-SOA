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
- **Acceso del alumno:** el alumno dueño del proyecto solo puede consultar y completar las tareas después de que el plan esté `PUBLICADO`. Durante la preparación, solo el profesor asignado puede consultar el plan.
- **Fin del plan:** al completar todas las tareas publicadas, el plan pasa a `TERMINADO` y avisa a "Proyectos" con un token de servicio y scope `proyectos.estado` para que marque el proyecto como TERMINADO. Desde la publicación ya no se pueden crear más tareas.
- **Reintentos:** si "Proyectos" no responde, Tareas conserva la notificación pendiente y la reintenta. La operación de "Proyectos" es idempotente para admitir reintentos seguros.
- **Consulta:** el alumno ve las tareas de sus proyectos y el profesor las de los proyectos que tiene asignados. El administrador no tiene acceso a las tareas. Cualquier otro acceso se responde con 403.
- **Paso de la saga:** cuando "Asignaciones" asigna un profesor, este servicio abre el plan en `PREPARACION`. Si la saga falla en un paso posterior, elimina el plan.
- **Copia local de asignaciones:** mantiene qué profesor tiene asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede crear o ver tareas. Al arrancar, carga el estado completo desde "Asignaciones".
- **Idempotencia:** `POST /tareas` acepta una `Idempotency-Key`. Tras autenticar y validar la petición, Tareas comprueba la clave antes del estado del plan: repetirla con el mismo cuerpo devuelve la respuesta original incluso si el plan ya se publicó o terminó; con otro cuerpo responde 409.

## Configuración

| Variable | Descripción |
|---|---|
| `TAREAS_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `ASIGNACIONES_URL` | Dirección de "Asignaciones", para la carga inicial |
| `ESB_URL` | Dirección del bus de mensajes |
