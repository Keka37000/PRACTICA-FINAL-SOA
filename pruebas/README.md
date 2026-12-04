# Pruebas

Todas las pruebas automáticas del sistema, desde las de cada componente por separado hasta las que comprueban que el sistema funciona como un todo. Se ejecutan en la integración continua en cada pull request, y un cambio no se integra si alguna falla.

## Tipos de pruebas

| Tipo | Qué comprueba |
|---|---|
| Unitarias | La lógica interna de cada componente por separado |
| De contrato | Que cada servicio cumple su contrato y que los consumidores de la versión antigua de un contrato siguen funcionando |
| De integración | Que los componentes se comunican correctamente entre sí: gateway con servicios, servicios con el bus, adaptador con el legado, fachada con el legado y con "Profesorado" |
| De extremo a extremo | Flujos completos a través del gateway: entregar un proyecto, asignar un profesor, crear y completar tareas, calificar |
| De escenarios | Los escenarios de fallo de la demostración: servicio parado a mitad de la saga, legado lento, peticiones y eventos duplicados, mensajes envenenados, webhooks alterados y certificados no válidos |

## Datos de prueba

Las pruebas usan los usuarios de laboratorio del IdP y unos registros preparados que provocan errores concretos, como un profesor con el cupo lleno, para comprobar que el sistema responde como se espera.
