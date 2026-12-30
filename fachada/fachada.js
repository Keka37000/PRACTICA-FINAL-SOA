const http = require("http");
const crypto = require("crypto");

const PORT = Number(process.env.FACHADA_PORT || 7000);
const BACKENDS = {
  legacy: new URL(process.env.ADAPTADOR_URL || "http://localhost:7001"),
  nuevo: new URL(process.env.PROFESORADO_URL || "http://localhost:7002"),
};

const TIMEOUT_MS = Number(process.env.TIMEOUT_MS || 3000);

// MIGRADO = 1 para atender a v1 y v2. Si no, v2 no existe y v1 va al legado
const MIGRADO = { profesorado: process.env.MIGRADO_PROFESORADO === "1" };

// ---------------------------------------------------------------------------
// Ids: la v1 usa números (1) y la v2 los ids del IdP (prof-01)
// ---------------------------------------------------------------------------
function idV1aV2(id) {
  return `prof-${String(id).padStart(2, "0")}`;
}

function idV2aV1(id) {
  return parseInt(id.split("-")[1]);
}

// ---------------------------------------------------------------------------
// STRANGLER FIG
// ---------------------------------------------------------------------------

// Decide a qué sistema enviar la petición
// Devuelve:
// destino -> "nuevo" o "legacy"
// version -> "v1" o "v2"
// operación -> "profesor", "carga", "listar", "reservar" o "liberar"
function enrutar(metodo, ruta, migrado) {
  const partes = ruta.split("/");
  const [, v, recurso, id, sub, reservaId] = partes;

  if (v !== "v1" && v !== "v2") return null;
  if (recurso !== "profesores") return null;
  if (v === "v1" && !/^\d+$/.test(id || "")) return null;
  if (v === "v2" && !/^prof-\d+$/.test(id || "")) return null;

  let operacion = null;
  if (metodo === "GET" && partes.length === 4) operacion = "profesor";
  else if (metodo === "GET" && partes.length === 5 && sub === "carga") operacion = "carga";
  else if (metodo === "GET" && partes.length === 5 && sub === "reservas") operacion = "listar";
  else if (metodo === "POST" && partes.length === 5 && sub === "reservas") operacion = "reservar";
  else if (metodo === "DELETE" && partes.length === 6 && sub === "reservas" && reservaId) operacion = "liberar";
  if (!operacion) return null;

  // Sin la migración, la v1 va al legado y la v2 no existe
  let destino;
  if (migrado.profesorado) destino = "nuevo";
  else if (v === "v1") destino = "legacy";
  else return null;

  return { destino, version: v, operacion, id, reservaId };
}

// Devuelve la parte final de la ruta según la operación
function sufijo(r) {
  if (r.operacion === "carga") return "/carga";
  if (r.operacion === "listar" || r.operacion === "reservar") return "/reservas";
  if (r.operacion === "liberar") return `/reservas/${r.reservaId}`;
  return "";
}

// Ruta en el sistema de destino
function rutaDestino(r) {
  const id = r.destino === "nuevo" && r.version === "v1" ? idV1aV2(r.id) : r.id;
  return `/profesores/${id}${sufijo(r)}`;
}

// ---------------------------------------------------------------------------
// ADAPTACIÓN V2 -> V1
// ---------------------------------------------------------------------------

// Devolver los datos de una reserva adaptados a la v1
function adaptarReserva(b) {
  return { id: b.reservaId, profesorId: idV2aV1(b.profesorId), proyectoId: b.proyectoId };
}

// Devolver los datos de cada operación adaptados a la v1
function adaptarV2aV1(operacion, b) {
  if (operacion === "profesor") {
    return {
      id: idV2aV1(b.id),
      nombre: b.apellidos ? `${b.nombre} ${b.apellidos}` : b.nombre,
      departamento: b.departamento,
    };
  }
  if (operacion === "carga") {
    return { id: idV2aV1(b.id), proyectosAsignados: b.cupo.asignado, cupoMaximo: b.cupo.maximo };
  }
  if (operacion === "listar") return { items: b.items.map(adaptarReserva) };
  if (operacion === "reservar") return adaptarReserva(b);
  return b;
}

// ---------------------------------------------------------------------------
// CICLO DE VIDA
// ---------------------------------------------------------------------------

// Añadir las cabeceras de deprecación para toda la v1
function cabecerasCicloVida(r) {
  if (r.version !== "v1") return {};

  return {
    Deprecation: "true",
    Sunset: "Wed, 30 Jun 2027 23:59:59 GMT",
    Link: `</v2/profesores/${idV1aV2(r.id)}${sufijo(r)}>; rel="successor-version"`,
  };
}

// ---------------------------------------------------------------------------
// SERVIDOR
// ---------------------------------------------------------------------------

// Hacer una petición
function pedir(destino, metodo, path, cabeceras, cuerpo) {
  return new Promise((resolve) => {
    const req = http.request(
      { host: destino.hostname, port: destino.port, method: metodo, path, headers: cabeceras, timeout: TIMEOUT_MS, agent: false },
      (res) => {
        let b = "";
        res.setEncoding("utf8");
        res.on("data", (c) => (b += c));
        res.on("error", () => resolve({ status: 0, body: null }));
        res.on("end", () => {
          if (b === "") return resolve({ status: res.statusCode, body: null });
          try {
            resolve({ status: res.statusCode, body: JSON.parse(b) });
          } catch (e) {
            resolve({ status: res.statusCode, body: undefined });
          }
        });
      }
    );
    req.on("timeout", () => req.destroy(new Error("timeout")));
    req.on("error", () => resolve({ status: 0, body: null }));
    if (cuerpo) req.write(cuerpo);
    req.end();
  });
}

// Leer el cuerpo de una petición
function leerCuerpo(req) {
  return new Promise((resolve) => {
    let b = "";
    req.setEncoding("utf8");
    req.on("data", (c) => (b += c));
    req.on("end", () => resolve(b));
  });
}

// Escribir la respuesta de la petición
function responder(res, status, obj, cabeceras) {
  if (obj === null) {
    res.writeHead(status, cabeceras);
    return res.end();
  }
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8", ...cabeceras });
  res.end(JSON.stringify(obj));
}

// Error con el formato {code, message, correlationId}
function responderError(res, status, code, message, cabeceras) {
  return responder(res, status, { code, message, correlationId: cabeceras["X-Correlation-Id"] }, cabeceras);
}

// Cabeceras que se envían al sistema de destino
function cabecerasDestino(req, ruta, cuerpo, correlationId) {
  const cab = { "x-correlation-id": correlationId };
  if (req.headers["authorization"]) cab["authorization"] = req.headers["authorization"];
  if (req.headers["idempotency-key"]) cab["idempotency-key"] = req.headers["idempotency-key"];
  if (cuerpo) {
    cab["content-type"] = "application/json";
    cab["content-length"] = Buffer.byteLength(cuerpo);
  }
  // La v1 no tiene Idempotency-Key pero "Profesorado" la exige
  if (ruta.operacion === "reservar" && ruta.destino === "nuevo" && ruta.version === "v1") {
    cab["idempotency-key"] = crypto.randomUUID();
  }
  return cab;
}

// Gestionar una petición y devolver la respuesta
async function atender(req, res) {
  const correlationId = req.headers["x-correlation-id"] || crypto.randomUUID();
  const cabeceras = { "X-Correlation-Id": correlationId };

  const ruta = enrutar(req.method, req.url.split("?")[0], MIGRADO);
  if (!ruta) return responderError(res, 404, "RUTA_NO_ENCONTRADA", "La ruta no existe", cabeceras);

  Object.assign(cabeceras, cabecerasCicloVida(ruta));
  console.log(`[fachada] ${correlationId} ${req.method} ${req.url} -> ${ruta.destino}`);

  const cuerpo = ruta.operacion === "reservar" ? await leerCuerpo(req) : "";
  const back = await pedir(
    BACKENDS[ruta.destino],
    req.method,
    rutaDestino(ruta),
    cabecerasDestino(req, ruta, cuerpo, correlationId),
    cuerpo
  );

  if (back.status === 0) {
    return responderError(res, 503, "PROFESORADO_NO_DISPONIBLE", "El sistema de profesorado no responde", cabeceras);
  }

  try {
    // Los errores del destino ya vienen con el formato común
    if (back.status >= 400) {
      if (!back.body.code) throw new Error(`error ${back.status} sin el formato común`);
      return responder(res, back.status, back.body, cabeceras);
    }
    if (back.status === 204) return responder(res, 204, null, cabeceras);

    const adaptar = ruta.destino === "nuevo" && ruta.version === "v1";
    const respuesta = adaptar ? adaptarV2aV1(ruta.operacion, back.body) : back.body;
    if (ruta.operacion === "reservar") {
      const reservaId = ruta.version === "v1" ? respuesta.id : respuesta.reservaId;
      cabeceras.Location = `/${ruta.version}/profesores/${ruta.id}/reservas/${reservaId}`;
    }
    return responder(res, back.status, respuesta, cabeceras);
  } catch (e) {
    console.log(`[fachada] ${correlationId} respuesta inesperada del destino: ${e.message}`);
    return responderError(res, 503, "RESPUESTA_INESPERADA", "El sistema de profesorado ha dado una respuesta inesperada", cabeceras);
  }
}

module.exports = { enrutar, adaptarV2aV1, cabecerasCicloVida, idV1aV2, idV2aV1 };

if (require.main === module) {
  http.createServer(atender).listen(PORT, () =>
    console.log(`Fachada escuchando en http://localhost:${PORT} (profesorado migrado: ${MIGRADO.profesorado})`)
  );
}

