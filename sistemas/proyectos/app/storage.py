import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional


class IdempotencyConflictError(Exception):
    """Se lanza cuando una misma clave de idempotencia se usa con distinto payload."""


class JsonProjectStore:
    """
    Almacenamiento JSON atómico con bloqueo (equivalente a comun/json_store):
    - proyectos: diccionario de proyectos por id
    - idempotency_keys: respuestas cacheadas por Idempotency-Key
    - nonces: defensa anti-replay para webhooks y llamadas firmadas
    - copia_asignaciones: mapa local proyecto_id -> {profesor_id, asignacion_id, secuencia}
    - eventos_procesados: registro de ids de eventos ESB ya consumidos
    """

    def __init__(self, file_path: str) -> None:
        self.path = Path(file_path)
        self._lock = threading.RLock()
        self._ensure_initialized()

    def _default_schema(self) -> dict[str, Any]:
        return {
            "proyectos": {},
            "idempotency_keys": {},
            "nonces": {},
            "copia_asignaciones": {},
            "eventos_procesados": {},
        }

    def _ensure_initialized(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self._write_data(self._default_schema())

    def _read_data(self) -> dict[str, Any]:
        with self.path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        for key, default in self._default_schema().items():
            data.setdefault(key, default)
        return data

    def _write_data(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, ensure_ascii=False, indent=2)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def is_healthy(self) -> bool:
        try:
            with self._lock:
                _ = self._read_data()
            return os.access(self.path.parent, os.W_OK)
        except Exception:
            return False

    # --- CRUD de proyectos ---

    def list_proyectos(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_data()
            return list(data["proyectos"].values())

    def get_proyecto(self, proyecto_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            data = self._read_data()
            return data["proyectos"].get(proyecto_id)

    def save_proyecto(self, proyecto: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_data()
            data["proyectos"][proyecto["id"]] = proyecto
            self._write_data(data)
            return proyecto

    def count_by_estado(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for p in self.list_proyectos():
            estado = p.get("estado", "DESCONOCIDO")
            counts[estado] = counts.get(estado, 0) + 1
        return counts

    # --- Copia local de asignaciones y consumo idempotente de eventos ESB ---

    def get_profesor_asignado(self, proyecto_id: str) -> Optional[str]:
        with self._lock:
            data = self._read_data()
            entry = data["copia_asignaciones"].get(proyecto_id)
            if entry and entry.get("profesor_id"):
                return entry["profesor_id"]
            proyecto = data["proyectos"].get(proyecto_id)
            if proyecto:
                return proyecto.get("profesor_id")
            return None

    def set_copia_asignacion(
        self,
        proyecto_id: str,
        profesor_id: Optional[str],
        asignacion_id: Optional[str],
        secuencia: Optional[int] = None,
    ) -> None:
        with self._lock:
            data = self._read_data()
            prev = data["copia_asignaciones"].get(proyecto_id, {})
            prev_seq = prev.get("secuencia", 0)
            new_seq = secuencia if secuencia is not None else prev_seq
            if profesor_id is None:
                data["copia_asignaciones"][proyecto_id] = {
                    "profesor_id": None,
                    "asignacion_id": None,
                    "secuencia": new_seq,
                }
            else:
                data["copia_asignaciones"][proyecto_id] = {
                    "profesor_id": profesor_id,
                    "asignacion_id": asignacion_id,
                    "secuencia": new_seq,
                }
            self._write_data(data)

    def cargar_copia_asignaciones_masiva(self, asignaciones: list[dict[str, Any]]) -> int:
        """Carga inicial desde el servicio Asignaciones al arrancar."""
        count = 0
        with self._lock:
            data = self._read_data()
            for item in asignaciones:
                pid = item.get("proyecto_id")
                estado = str(item.get("estado", "CONFIRMADA")).upper()
                if not pid:
                    continue
                if estado == "CONFIRMADA" and item.get("profesor_id"):
                    data["copia_asignaciones"][pid] = {
                        "profesor_id": item["profesor_id"],
                        "asignacion_id": item.get("id") or item.get("asignacion_id"),
                        "secuencia": int(item.get("secuencia", 0)),
                    }
                    count += 1
            self._write_data(data)
        return count

    def procesar_evento_esb(
        self,
        event_id: str,
        tipo: str,
        secuencia: int,
        proyecto_id: str,
        profesor_id: Optional[str],
        asignacion_id: Optional[str],
    ) -> str:
        """
        Consume un evento del ESB garantizando:
        - Deduplicación por event_id -> 'duplicate'
        - Descarte de eventos atrasados por secuencia -> 'out_of_order'
        - Actualización atómica de la copia local -> 'processed'
        """
        with self._lock:
            data = self._read_data()
            if event_id in data["eventos_procesados"]:
                return "duplicate"

            actual = data["copia_asignaciones"].get(proyecto_id)
            ultima_secuencia = int(actual.get("secuencia", 0)) if actual else 0
            if secuencia <= ultima_secuencia:
                data["eventos_procesados"][event_id] = {
                    "status": "out_of_order",
                    "secuencia": secuencia,
                    "processed_at": time.time(),
                }
                self._write_data(data)
                return "out_of_order"

            if tipo == "ProyectoAsignado":
                data["copia_asignaciones"][proyecto_id] = {
                    "profesor_id": profesor_id,
                    "asignacion_id": asignacion_id,
                    "secuencia": secuencia,
                }
                if proyecto_id in data["proyectos"]:
                    data["proyectos"][proyecto_id]["profesor_id"] = profesor_id
                    data["proyectos"][proyecto_id]["asignacion_id"] = asignacion_id
            elif tipo == "AsignacionCancelada":
                data["copia_asignaciones"][proyecto_id] = {
                    "profesor_id": None,
                    "asignacion_id": None,
                    "secuencia": secuencia,
                }
                if proyecto_id in data["proyectos"]:
                    data["proyectos"][proyecto_id]["profesor_id"] = None
                    data["proyectos"][proyecto_id]["asignacion_id"] = None

            data["eventos_procesados"][event_id] = {
                "status": "processed",
                "tipo": tipo,
                "secuencia": secuencia,
                "processed_at": time.time(),
            }
            self._write_data(data)
            return "processed"

    # --- Idempotencia (C8, E5) ---

    @staticmethod
    def hash_payload(payload: Any) -> str:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def get_idempotent_response(
        self, scope_key: str, payload_hash: str
    ) -> Optional[tuple[int, dict[str, Any]]]:
        with self._lock:
            data = self._read_data()
            entry = data["idempotency_keys"].get(scope_key)
            if not entry:
                return None
            if entry["request_hash"] != payload_hash:
                raise IdempotencyConflictError(
                    "La clave de idempotencia ya fue utilizada con un cuerpo diferente."
                )
            return entry["status_code"], entry["response_body"]

    def save_idempotent_response(
        self,
        scope_key: str,
        payload_hash: str,
        status_code: int,
        response_body: dict[str, Any],
    ) -> None:
        with self._lock:
            data = self._read_data()
            data["idempotency_keys"][scope_key] = {
                "request_hash": payload_hash,
                "status_code": status_code,
                "response_body": response_body,
                "saved_at": time.time(),
            }
            self._write_data(data)

    # --- Defensa anti-replay para firmas HMAC (C7, E8) ---

    def register_nonce(self, nonce: str, ttl_seconds: int) -> bool:
        """Devuelve True si el nonce es nuevo; False si ya fue visto (replay)."""
        now = time.time()
        with self._lock:
            data = self._read_data()
            nonces: dict[str, float] = data["nonces"]
            expired = [k for k, exp in nonces.items() if exp < now]
            for k in expired:
                del nonces[k]

            if nonce in nonces:
                return False

            nonces[nonce] = now + ttl_seconds
            self._write_data(data)
            return True
