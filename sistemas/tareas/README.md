# Servicio "Tareas"

Gestiona las tareas que el profesor plantea en cada proyecto y que el alumno va completando. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio.

## Funciones

- **Plan de tareas:** cada proyecto tiene un plan de tareas, que se abre cuando se le asigna un profesor. Mientras el plan no existe, no se pueden crear tareas en ese proyecto.
- **Creación de tareas:** el profesor asignado crea tareas en el plan de sus proyectos, con un título y una descripción.
- **Completar tareas:** el alumno dueño del proyecto marca sus tareas como completadas.
- **Fin del plan:** cuando el alumno completa la última tarea del plan, avisa a "Proyectos" para que marque el proyecto como TERMINADO.
- **Consulta:** el alumno ve las tareas de sus proyectos y el profesor las de los proyectos que tiene asignados. El administrador no tiene acceso a las tareas. Cualquier otro acceso se responde con 403.
- **Paso de la saga:** cuando "Asignaciones" asigna un profesor, este servicio abre el plan de tareas del proyecto. Si la saga falla en un paso posterior, elimina el plan.
- **Copia local de asignaciones:** mantiene qué profesor tiene asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede crear o ver tareas. Al arrancar, carga el estado completo desde "Asignaciones".
- **Idempotencia:** las peticiones de creación aceptan una `Idempotency-Key`; si la misma petición llega dos veces, la tarea solo se crea una vez.

## Configuración

| Variable | Descripción |
|---|---|
| `TAREAS_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos |
| `PROYECTOS_URL` | Dirección de "Proyectos" |
| `ASIGNACIONES_URL` | Dirección de "Asignaciones", para la carga inicial |
| `ESB_URL` | Dirección del bus de mensajes |
