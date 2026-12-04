# Antiplagio simulado

Simulación de un servicio externo de detección de plagio, ajeno al sistema. Implementado en Python. Recibe los proyectos entregados, los "analiza" y, pasado un tiempo, devuelve el resultado llamando a un webhook del sistema, como haría un proveedor real.

## Funcionamiento

1. "Proyectos" le envía un proyecto recién entregado.
2. El antiplagio confirma la recepción al momento y procesa el análisis en segundo plano.
3. Pasado un tiempo, llama al webhook del gateway con el porcentaje de similitud del proyecto.
4. El gateway verifica la firma y entrega el resultado a "Proyectos", que lo guarda.

El resultado es solo informativo: no bloquea la asignación ni la calificación del proyecto.

## Firma de los webhooks

Cada webhook va firmado con HMAC usando un secreto compartido con el gateway, e incluye una marca de tiempo. El gateway rechaza los webhooks con la firma alterada y los que llegan repetidos o demasiado tarde.

## Modo demo

En modo demo, el simulador puede enviar un webhook con la firma alterada o reenviar uno ya entregado, para comprobar que el gateway los rechaza.

## Configuración

| Variable | Descripción |
|---|---|
| `SIMULADOR_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `WEBHOOK_URL` | Dirección del webhook del gateway |
| `WEBHOOK_SECRET` | Secreto compartido con el gateway para firmar los webhooks |
| `ANALYSIS_DELAY_MS` | Tiempo que tarda en devolver el resultado |
