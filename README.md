# Plataforma de asignación y revisión de proyectos

Sistema orientado a servicios para gestionar los proyectos de los alumnos: el alumno entrega su proyecto, el administrador le asigna un profesor supervisor, el profesor le plantea tareas que el alumno va completando y, al final, el profesor lo califica y lo comenta. Cada usuario solo ve lo que le corresponde.

## Arquitectura

Los clientes solo entran por el **API Gateway**. Detrás de él:

- **4 servicios de dominio** en Python (FastAPI), cada uno con sus datos en un fichero JSON propio: Proyectos, Asignaciones, Tareas y Revisiones.
- **Proveedor de identidad (IdP)** que autentica a los usuarios y emite tokens JWT firmados con RS256.
- **Bus de mensajes** propio con reintentos y cola de mensajes muertos (DLQ), por el que viajan los eventos de asignación.
- **Sistema legado de profesorado** (XML-RPC) con los datos y el cupo de cada profesor, al que se accede a través de un **adaptador**.
- **Servicio "Profesorado"**, la versión nueva que sustituye al legado.
- **Fachada Strangler Fig** delante del legado y de "Profesorado", por la que pasan todas las consultas sobre profesores y que permite migrar del uno al otro sin que lo note quien las hace.
- **Antiplagio simulado**: un actor externo que analiza cada entrega y devuelve el resultado mediante un webhook firmado.

La asignación de un profesor es una **saga orquestada** por Asignaciones que atraviesa el sistema de profesorado, Proyectos y Tareas, con compensaciones si algún paso falla.

## Estructura del repositorio

| Carpeta | Contenido |
|---|---|
| `gateway/` | API Gateway: punto único de entrada |
| `esb/` | Bus de mensajes |
| `fachada/` | Fachada Strangler Fig para la migración del legado de profesorado (v1) al servicio "Profesorado" (v2) |
| `sistemas/` | IdP, servicios de dominio, sistema legado y servicio "Profesorado" |
| `adaptador/` | Adaptador REST ↔ XML-RPC del legado |
| `simulador/` | Antiplagio simulado |
| `seguridad/` | Librería de seguridad compartida (JWT, HMAC, mTLS) |
| `comun/` | Utilidades compartidas por los servicios Python |
| `certs/` | Generación de certificados para mTLS |
| `contratos/` | Contratos OpenAPI de los servicios de dominio y del sistema de profesorado, y AsyncAPI de los eventos |
| `pruebas/` | Todas las pruebas automáticas: unitarias, de contrato, de integración, de extremo a extremo y de escenarios |
| `docs/` | Documentación de arquitectura: diagramas, ADR, modelo de amenazas, estrategias y guion de demostración |

Cada carpeta tiene su propio README en el que se detallan sus funciones.

## Puesta en marcha

Requisitos: Docker y Docker Compose.

    cp <FICHERO_ENTORNO_EJEMPLO> .env
    docker compose up --build

Todo el sistema se levanta con ese comando. El gateway queda escuchando en `http://localhost:<PUERTO>`.

## Usuarios de laboratorio

| Id | Rol |
|---|---|
| `admin-01` | Administrador |
| `prof-01`, `prof-02` | Profesor |
| `alum-01` … `alum-03` | Alumno |

Las credenciales de laboratorio se encuentran en `<FICHERO_ENTORNO_EJEMPLO>`.

## Modo demo

Con `DEMO_MODE=true` se activan los mecanismos de inyección de fallos usados en las pruebas y la defensa: pausa entre pasos de la saga, modo lento del legado, mensajes duplicados o envenenados en el bus, webhooks alterados y certificados no válidos. Fuera del modo demo, estos mecanismos están desactivados.
