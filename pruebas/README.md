# Pruebas

Todas las pruebas automáticas del sistema, desde las de cada componente por separado hasta las que comprueban que el sistema funciona como un todo. Se ejecutan en la integración continua en cada pull request, y un cambio no se integra si alguna falla.

## Tipos de pruebas

| Tipo | Qué comprueba |
|---|---|
| Unitarias | La lógica interna de cada componente por separado. |
| De integración | Que las APIs reales de cada servicio respetan sus contratos y que los componentes se comunican correctamente entre sí. |
| De extremo a extremo | Flujos completos a través del gateway. |
