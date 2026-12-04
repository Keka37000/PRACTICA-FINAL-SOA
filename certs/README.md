# Certificados

Generación de los certificados que se usan para el TLS mutuo (mTLS) entre "Asignaciones" y la fachada Strangler Fig de profesorado. Los certificados no se guardan en el repositorio: se generan automáticamente al arrancar el sistema y se ignoran en git.

## Generación

Al ejecutar `docker compose up`, antes de levantar los servicios se ejecuta `generar_certs.sh`, que crea los certificados si todavía no existen. No hace falta ningún paso manual.

El script crea una autoridad de certificación (CA) propia del proyecto y, a partir de ella, los certificados de los dos componentes que usan mTLS.

## Certificados generados

| Fichero | Descripción |
|---|---|
| `ca.pem` / `ca.key` | CA del proyecto, que firma todos los certificados válidos |
| `asignaciones.pem` / `.key` | Certificado de "Asignaciones", firmado por la CA |
| `fachada.pem` / `.key` | Certificado de la fachada, firmado por la CA |
| `falso.pem` / `.key` | Certificado firmado por una CA desconocida: la conexión se rechaza |
| `intruso.pem` / `.key` | Certificado firmado por la CA pero de un componente no autorizado: la conexión se rechaza |

Los certificados `falso` e `intruso` solo se usan en modo demo, para comprobar que el sistema rechaza conexiones con certificados no válidos.
