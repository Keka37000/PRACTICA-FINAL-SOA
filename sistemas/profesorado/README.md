# Servicio "Profesorado"

Servicio nuevo que sustituye al legado de profesorado: guarda los datos de los profesores y cuántos proyectos puede supervisar cada uno. Implementado en Python con FastAPI; sus datos se guardan en un fichero JSON propio. Es la v2 del sistema de profesorado y solo se accede a él a través de la fachada Strangler Fig.

## Funciones

- **API REST nativa:** ofrece directamente en REST lo que el legado ofrecía en XML-RPC, sin necesidad de adaptador.
- **Identificadores del sistema:** usa los mismos ids que el IdP (`prof-01`), en lugar de los ids numéricos del legado.
- **Consulta de profesores:** devuelve los datos de un profesor y su carga docente: cuántos proyectos supervisa y su cupo máximo.
- **Reservas de cupo:** reserva y libera huecos en el cupo de un profesor. A diferencia del legado, las reservas aceptan una `Idempotency-Key`, de modo que una reserva repetida no ocupa dos huecos.
- **Migración de datos:** cuando se activa la migración, importa los profesores, sus cupos y sus reservas tal como están en ese momento en el legado, a través del adaptador. Las reservas nuevas siguen la numeración a partir de la última importada, para no repetir ids, y a partir de ahí trabaja solo con sus propios datos. Si se reinicia con la migración todavía activa, conserva sus datos y no vuelve a importar, para no perder las reservas hechas desde la activación. Al arrancar con la migración desactivada, vacía sus datos, de modo que la siguiente activación parte del estado real del legado y no de uno antiguo.

## Endpoints

| Método y ruta | Operación |
|---|---|
| `GET /profesores/{id}` | Datos del profesor |
| `GET /profesores/{id}/carga` | Carga docente y cupo |
| `POST /profesores/{id}/reservas` | Reserva un hueco en el cupo |
| `DELETE /profesores/{id}/reservas/{reserva}` | Libera un hueco reservado |

## Configuración

| Variable | Descripción |
|---|---|
| `PROFESORADO_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `DATA_FILE` | Ruta del fichero JSON con los profesores y sus cupos |
| `ADAPTADOR_URL` | Dirección del adaptador del legado, para la importación de datos |
| `MIGRADO_PROFESORADO` | Estado de la migración: con `1`, atiende peticiones e importa los datos del legado si no los tiene; con `0`, vacía sus datos |
