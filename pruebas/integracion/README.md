# Pruebas de integración y componente

Este directorio contiene pruebas que ejecutan un servicio real y comprueban su comportamiento observable, además de pruebas que verifican la comunicación entre varios componentes.

Las pruebas de API/componente deben enviar peticiones válidas e inválidas al servicio y verificar que las respuestas reales —códigos, cabeceras y cuerpos— cumplen el contrato OpenAPI. Se pueden simular las dependencias externas para aislar el servicio. Nombra los ficheros según el propósito de la prueba, por ejemplo `test_conformidad_contrato.py`.

Organiza las pruebas en un subdirectorio por servicio o interacción, por ejemplo:

```text
integracion/
├── tareas/
├── revisiones/
├── tareas_proyectos/
└── revisiones_proyectos/
```
