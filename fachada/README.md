# Fachada Strangler Fig

Fachada que permite sustituir el legado de profesorado (v1) por el nuevo servicio "Profesorado" (v2) sin que quien consulta a los profesores lo note. Implementada en Node.js sin frameworks. Se sitúa entre "Asignaciones" y las dos implementaciones, y decide a cuál se envía cada petición. Ninguna consulta sobre profesores llega al legado ni a "Profesorado" sin pasar por ella.

## Funciones

- **mTLS:** solo acepta conexiones de "Asignaciones" con un certificado firmado por la CA del proyecto. Rechaza los certificados de una CA desconocida o de un componente no autorizado.
- **Enrutado de la migración:** cada petición se envía al legado (a través del adaptador) o a "Profesorado" según el estado de la migración. Mientras se migra, conviven los dos.
- **Convivencia de versiones:** atiende a la vez las rutas `/v1/profesores` y `/v2/profesores`, de modo que los consumidores antiguos siguen funcionando mientras los nuevos usan la v2. "Asignaciones" es un consumidor de la v1. Sin la migración activada, la v2 no existe y sus rutas responden 404.
- **Compatibilidad hacia atrás:** cuando una petición v1 la atiende "Profesorado", adapta la respuesta v2 al formato v1 que el consumidor espera. En la v1 el profesor se identifica con un número (`1`) y en la v2 con el id del IdP (`prof-01`): cuando una petición v1 la atiende "Profesorado", la fachada traduce el id de la ruta y los de la respuesta.
- **Cabeceras de ciclo de vida:** las respuestas de la v1 incluyen `Deprecation`, `Sunset` con la fecha de retirada y `Link` hacia la ruta v2 equivalente, para avisar a los consumidores de que deben migrar.
- **Vuelta atrás:** un interruptor permite devolver todo el tráfico al legado si "Profesorado" da problemas, sin cambiar código: basta con cambiar la variable y reiniciar la fachada y "Profesorado". Las reservas de cupo hechas en "Profesorado" mientras la migración estaba activa no pasan al legado, y por eso el interruptor no se cambia con asignaciones en curso: si una saga se compensara después del cambio, intentaría liberar en el legado una reserva que este no conoce. Es una limitación aceptada y justificada en un ADR. Al volver a activar la migración, "Profesorado" importa de nuevo el estado actual del legado.

## Configuración

| Variable | Descripción |
|---|---|
| `FACHADA_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `ADAPTADOR_URL` | Dirección del adaptador del legado (v1) |
| `PROFESORADO_URL` | Dirección de "Profesorado" (v2) |
| `TIMEOUT_MS` | Tiempo máximo de espera de cada llamada al adaptador o a "Profesorado". Debe ser mayor que el del adaptador |
| `MIGRADO_PROFESORADO` | Interruptor de la migración, compartido con "Profesorado": con `0`, todo el tráfico vuelve al legado |
