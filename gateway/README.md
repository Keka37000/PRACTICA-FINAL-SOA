# API Gateway

Punto único de entrada al sistema. Todos los clientes (navegador, Postman, el antiplagio) llaman al gateway; ningún servicio interno se expone directamente. Implementado en Node.js sin frameworks.

## Funciones

- **Enrutamiento:** dirige cada petición al servicio que corresponde según su ruta (`/proyectos`, `/asignaciones`, `/tareas`, `/revisiones`, `/auth`).
- **Autenticación:** verifica la firma, el emisor, la audiencia y la caducidad del JWT con la clave pública del IdP antes de dejar pasar la petición. Las peticiones sin token válido se rechazan con 401.
- **Agregación:** ofrece un endpoint que reúne en una sola respuesta un proyecto con sus tareas y su revisión, consultando a varios servicios.
- **Cuotas por API Key:** limita el número de peticiones por cliente y responde 429 cuando se supera.
- **Correlación:** asigna un `X-Correlation-Id` a cada petición (o respeta el que llega) y lo propaga a los servicios, para seguir una operación en todos los logs.
- **Resiliencia:** aplica timeouts y cortocircuito ante servicios que no responden, devolviendo un error claro en lugar de quedarse colgado.
- **Webhook del antiplagio:** recibe el resultado del antiplagio, comprueba su firma HMAC y lo entrega a "Proyectos"; rechaza firmas alteradas y reenvíos.
- **Red interna:** se comunica con los servicios internos por HTTP dentro de la red privada de Docker, en la que solo el gateway publica puerto. Cada servicio vuelve a verificar el JWT que recibe.

## Configuración

| Variable | Descripción |
|---|---|
| `GATEWAY_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `IDP_URL` | Dirección del IdP para obtener su clave pública |
| `RATE_LIMIT` | Peticiones permitidas por API Key antes de recibir 429 |
| `RELOAD_MS` | Cada cuántos milisegundos se recarga el cupo de peticiones |
| `WEBHOOK_SECRET` | Secreto compartido con el antiplagio para verificar la firma |
