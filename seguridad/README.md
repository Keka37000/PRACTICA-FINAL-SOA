# Librería de seguridad

Librería compartida con las funciones criptográficas que usan los demás componentes. Existe en dos versiones con el mismo comportamiento: `seguridad.js`, para el gateway, el IdP, el bus y la fachada, y `seguridad.py`, para los servicios de dominio, "Profesorado", el adaptador y el antiplagio. Así, cada comprobación se implementa una sola vez por lenguaje y no se repite en cada servicio.

## Funciones

- **Verificación de JWT:** comprueba la firma RS256 con la clave pública del IdP, además del emisor (`iss`), la audiencia (`aud`) y la caducidad (`exp`). Rechaza los tokens con `alg: none` o con un algoritmo distinto del esperado.
- **Comprobación de permisos:** extrae del token el usuario (`sub`), su rol (`role`) y sus permisos (`scope`), y comprueba que tiene el permiso que exige cada operación. Si no lo tiene, responde 403.
- **Firma HMAC:** firma y verifica mensajes del bus y webhooks del antiplagio con un secreto compartido. Incluye una marca de tiempo para rechazar reenvíos y compara las firmas en tiempo constante.
- **mTLS:** prepara la conexión TLS mutua entre "Asignaciones" y la fachada de profesorado con los certificados de `certs/`, y rechaza los certificados firmados por una CA desconocida o no autorizados.
