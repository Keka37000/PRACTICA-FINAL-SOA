# Utilidades comunes

Código Python compartido por los servicios de dominio ("Proyectos", "Asignaciones", "Tareas" y "Revisiones"), "Profesorado", el adaptador y el antiplagio. Reúne lo que todos necesitan para que se haga de la misma forma en cada uno.

## Módulos

- **`json_store`:** guarda los datos de cada servicio en su fichero JSON. Cada escritura se hace primero en un fichero temporal que después se renombra, de modo que el fichero nunca queda a medio escribir aunque el servicio se pare de golpe. Un bloqueo evita que dos peticiones simultáneas se pisen.
- **Cliente HTTP:** cliente común para las llamadas entre servicios. Toda llamada lleva un timeout explícito, propaga el `X-Correlation-Id` y aplica reintentos con espera creciente y cortocircuito ante un servicio que no responde.
- **Idempotencia:** guarda la respuesta de cada petición con `Idempotency-Key`; si la misma petición llega otra vez, devuelve la respuesta guardada en lugar de repetir la operación.
- **Consumo de eventos:** recibe los eventos del bus y descarta los duplicados (por su `id`) y los atrasados (por su `secuencia`), además de confirmar su recepción.
- **Errores:** formato común para todas las respuestas de error: `{code, message, correlationId}`.
- **Logs:** registro con el `X-Correlation-Id` de cada petición, para seguir una operación a través de todos los servicios.
