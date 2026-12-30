# Pruebas de extremo a extremo

Este directorio contiene pruebas que recorren flujos completos del sistema a través de sus puntos de entrada, como el gateway, e involucran los servicios necesarios.

Cada prueba debe representar un flujo de usuario o de negocio completo, por ejemplo, entregar un proyecto, asignar un profesor, completar sus tareas y obtener una calificación. También corresponden aquí los escenarios de fallo que se validen recorriendo el sistema completo, como detener un servicio a mitad de una saga y comprobar el resultado final.

Estas pruebas validan el sistema integrado y no reemplazan las pruebas unitarias, de contrato o de integración.
