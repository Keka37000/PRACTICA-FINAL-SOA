# Servicio "Proyectos"

Gestiona los proyectos que entregan los alumnos y el estado de cada uno. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio.

## Funciones

- **Entrega de proyectos:** el alumno crea su proyecto, identificado por su título, y lo entrega. El proyecto pasa a estado ENTREGADO.
- **Consulta:** cada alumno ve solo sus proyectos; cada profesor, solo los que tiene asignados; el administrador, todos. Cualquier otro acceso se responde con 403.
- **Estados:** un proyecto pasa por ENTREGADO → ASIGNADO → TERMINADO → CALIFICADO.
- **Cierre de tareas:** cuando "Tareas" avisa de que el alumno ha completado todas las tareas, el proyecto pasa de ASIGNADO a TERMINADO. La llamada interna es `POST /interno/proyectos/{proyectoId}/terminar`; repetirla es seguro. Solo entonces el profesor puede calificarlo.
- **Calificación:** cuando "Revisiones" guarda la única revisión final, avisa mediante `POST /interno/proyectos/{proyectoId}/calificar` y el proyecto pasa de TERMINADO a CALIFICADO. La llamada es idempotente para permitir reintentos seguros.
- **Paso de la saga:** cuando "Asignaciones" asigna un profesor, este servicio cambia el proyecto de ENTREGADO a ASIGNADO. Si la saga falla en un paso posterior, deshace el cambio y lo devuelve a ENTREGADO.
- **Antiplagio:** al entregar un proyecto, lo envía al antiplagio. Cuando llega el resultado por webhook, guarda el porcentaje de similitud junto al proyecto. El resultado es solo informativo: el profesor lo ve al revisar el proyecto, pero no bloquea ninguna operación.
- **Copia local de asignaciones:** mantiene qué profesor tiene asignado cada proyecto a partir de los eventos `ProyectoAsignado` y `AsignacionCancelada`, para decidir quién puede ver cada proyecto. Al arrancar, carga el estado completo desde "Asignaciones".
- **Idempotencia:** las peticiones de creación aceptan una `Idempotency-Key`; si la misma petición llega dos veces, el proyecto solo se crea una vez.

## Configuración

| Variable | Descripción |
|---|---|
| `PROYECTOS_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los datos |
| `ANTIPLAGIO_URL` | Dirección del antiplagio |
| `ASIGNACIONES_URL` | Dirección de "Asignaciones", para la carga inicial |
| `ESB_URL` | Dirección del bus de mensajes |
