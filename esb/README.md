# Bus de mensajes (ESB)

Bus de mensajes propio por el que los servicios se comunican de forma asíncrona mediante eventos. Implementado en Node.js sin frameworks. Desacopla a quien publica un evento de quienes lo consumen: el servicio "Asignaciones" publica sin saber qué servicios lo escuchan.

## Funciones

- **Topics por tipo de evento:** cada evento (`ProyectoAsignado`, `AsignacionCancelada`) se publica en su topic y se entrega a todos los servicios suscritos.
- **Persistencia en disco:** los mensajes pendientes se guardan en disco, de modo que no se pierden si el bus o un consumidor se reinicia.
- **Confirmación:** un mensaje solo se da por entregado cuando el consumidor lo confirma; si no, se vuelve a enviar.
- **Reintentos con espera creciente:** los reintentos se espacian con backoff exponencial y jitter para no saturar a un consumidor que se está recuperando.
- **Cola de mensajes muertos (DLQ):** los mensajes que fallan tras el máximo de reintentos, o que no se pueden procesar (mensajes envenenados), pasan a la DLQ. Desde ahí se pueden consultar y reintentar.
- **Firma HMAC:** cada mensaje va firmado, y el consumidor descarta los que no tienen una firma válida.

## Formato de un mensaje

Cada mensaje lleva un `id` único y un número de `secuencia`. Los consumidores usan el `id` para descartar duplicados y la `secuencia` para descartar eventos que llegan atrasados. El formato completo está en `contratos/`.

## Suscripción

Cada servicio se suscribe al arrancar con `POST /suscripciones` y recibe los eventos en su ruta `POST /interno/eventos`. Suscribirse dos veces no tiene efecto. Si el bus todavía no ha arrancado, el servicio lo reintenta hasta lograrlo.

| Servicio | Eventos |
|---|---|
| "Proyectos" | `ProyectoAsignado`, `AsignacionCancelada` |
| "Tareas" | `ProyectoAsignado`, `AsignacionCancelada` |
| "Revisiones" | `ProyectoAsignado`, `AsignacionCancelada` |

## Mensajes alterados y reenviados

- **Alterado:** la firma no coincide, así que el consumidor responde 401 y el mensaje va directo a la DLQ, sin reintentos.
- **Reenviado:** la firma es válida, pero el consumidor lo descarta por su `id` o por su `secuencia` y responde 2xx.
- **Riesgo aceptado:** la firma no incluye la fecha, así que un evento antiguo que nunca llegó a su destino se aceptaría si su `secuencia` es mayor que la última aplicada. Se evitaría firmando también una marca de tiempo y un valor único.

## Configuración

| Variable | Descripción |
|---|---|
| `ESB_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `MAX_RETRIES` | Reintentos antes de enviar un mensaje a la DLQ |
| `HMAC_SECRET` | Secreto con el que se firman y verifican los mensajes |
