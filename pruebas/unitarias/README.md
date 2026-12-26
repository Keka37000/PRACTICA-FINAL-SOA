# Pruebas unitarias

Este directorio contiene pruebas que verifican la lógica interna de cada servicio de forma aislada. Las dependencias externas y otros servicios deben sustituirse por dobles de prueba para que cada prueba se centre en una unidad concreta.

Organiza las pruebas en un subdirectorio por servicio y nombra los ficheros con el prefijo `test_`. Por ejemplo:

```text
unitarias/
├── revisiones/
└── tareas/
```

Las pruebas que comprueban la comunicación entre servicios pertenecen a `pruebas/integracion/`, no aquí.
