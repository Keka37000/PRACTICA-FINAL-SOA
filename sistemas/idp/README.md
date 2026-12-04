# Proveedor de identidad (IdP)

Servicio que gestiona los usuarios del sistema y emite los tokens con los que se identifican. Implementado en Node.js sin frameworks. Es el único que conoce las credenciales: el resto de componentes solo confían en los tokens que firma.

## Funciones

- **Usuarios y roles:** guarda los usuarios de los tres roles (alumno, profesor y administrador), cada uno con un id fijo y legible (`alum-03`, `prof-01`, `admin-01`).
- **Inicio de sesión:** comprueba las credenciales del usuario y, si son correctas, emite un JWT firmado con RS256.
- **Contenido del token:** cada token incluye el usuario (`sub`), su rol (`role`), sus permisos (`scope`), el emisor (`iss`), la audiencia (`aud`) y la caducidad (`exp`).
- **Clave pública:** publica su clave pública en un endpoint, para que el gateway y los servicios puedan verificar los tokens sin conocer la clave privada.
- **Claves persistentes:** el par de claves se guarda en disco, de modo que los tokens emitidos siguen siendo válidos aunque el IdP se reinicie.

## Configuración

| Variable | Descripción |
|---|---|
| `IDP_PORT` | Puerto en el que escucha (`<PUERTO>`) |
| `TOKEN_TTL` | Tiempo de validez de cada token |
| `JWT_ISSUER` | Valor del campo `iss` de los tokens |
| `JWT_AUDIENCE` | Valor del campo `aud` de los tokens |
