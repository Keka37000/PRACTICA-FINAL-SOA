import base64
import json
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

ROOT_PROYECTOS = Path(__file__).resolve().parents[2] / "sistemas" / "proyectos"
if str(ROOT_PROYECTOS) not in sys.path:
    sys.path.insert(0, str(ROOT_PROYECTOS))

from app.config import Settings
from app.main import create_app
from app.security import compute_hmac_signature


@pytest.fixture(scope="module")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_pem, public_pem


def make_token(
    private_pem: str,
    sub: str,
    role: str,
    scopes: list[str],
    aud: str = "plataforma-proyectos",
    iss: str = "idp-plataforma-proyectos",
    exp_offset: int = 3600,
) -> str:
    payload = {
        "sub": sub,
        "role": role,
        "scope": " ".join(scopes),
        "aud": aud,
        "iss": iss,
        "exp": int(time.time()) + exp_offset,
    }
    return jwt.encode(payload, private_pem, algorithm="RS256")


def sign_headers(secret: str, body: bytes, nonce: str, ts: int | None = None) -> dict[str, str]:
    timestamp = str(ts if ts is not None else int(time.time()))
    sig = compute_hmac_signature(secret, timestamp, nonce, body)
    return {
        "X-Timestamp": timestamp,
        "X-Nonce": nonce,
        "X-Signature": sig,
        "Content-Type": "application/json",
    }


@pytest.fixture
def env_app(tmp_path: Path, rsa_keys):
    private_pem, public_pem = rsa_keys
    settings = Settings(
        DATA_FILE=str(tmp_path / "proyectos.json"),
        JWT_PUBLIC_KEY_PEM=public_pem,
        WEBHOOK_SECRET="test-webhook-secret",
        HMAC_SECRET="test-esb-secret",
        INTERNAL_HMAC_SECRET="test-internal-secret",
        REQUIRE_INTERNAL_HMAC=True,
        HTTP_TIMEOUT_SECONDS=0.2,
        HTTP_MAX_RETRIES=2,
        HTTP_BACKOFF_BASE_SECONDS=0.01,
        CB_FAILURE_THRESHOLD=2,
        CB_RECOVERY_TIMEOUT_SECONDS=1.0,
        SYNC_ASSIGNMENTS_ON_STARTUP=False,
        DEMO_MODE=True,
    )
    app = create_app(settings)
    client = TestClient(app)
    return app, client, private_pem, public_pem, settings


def test_ciclo_de_vida_completo_idempotencia_y_visibilidad(env_app, monkeypatch):
    """C2, C6, C8, E2, E5: ENTREGADO -> ASIGNADO -> TERMINADO -> CALIFICADO + visibilidad."""
    app, client, priv, _, cfg = env_app

    async def fake_ok(_proyecto):
        return True

    monkeypatch.setattr(app.state.antiplagio, "solicitar_analisis", fake_ok)

    tok_alum1 = make_token(priv, "alum-01", "alumno", ["proyectos:read", "proyectos:write"])
    tok_alum2 = make_token(priv, "alum-02", "alumno", ["proyectos:read", "proyectos:write"])
    tok_prof1 = make_token(priv, "prof-01", "profesor", ["proyectos:read", "proyectos:write"])
    tok_prof2 = make_token(priv, "prof-02", "profesor", ["proyectos:read"])
    tok_admin = make_token(priv, "admin-01", "admin", ["proyectos:read", "proyectos:write"])
    tok_svc = make_token(priv, "svc-interno", "servicio", ["proyectos:saga", "proyectos:write"])

    body = {
        "titulo": "Plataforma SOA USAL",
        "descripcion": "Entrega del alumno alum-01",
        "repositorio_url": "https://git.local/alum-01/soa",
    }

    # 1. Entrega inicial
    r1 = client.post(
        "/v1/proyectos",
        json=body,
        headers={
            "Authorization": f"Bearer {tok_alum1}",
            "Idempotency-Key": "idem-crear-0001",
            "X-Correlation-Id": "corr-flujo-01",
        },
    )
    assert r1.status_code == 201
    assert r1.headers["X-Correlation-Id"] == "corr-flujo-01"
    proj = r1.json()
    proj_id = proj["id"]
    assert proj["estado"] == "ENTREGADO"
    assert proj["alumno_id"] == "alum-01"

    # E5: Reenvío idempotente -> no duplica
    r2 = client.post(
        "/v1/proyectos",
        json=body,
        headers={"Authorization": f"Bearer {tok_alum1}", "Idempotency-Key": "idem-crear-0001"},
    )
    assert r2.status_code == 201
    assert r2.headers.get("X-Idempotent-Replayed") == "true"
    assert r2.json()["id"] == proj_id

    # Clave idempotente con payload distinto -> 409 con formato común
    r_conf = client.post(
        "/v1/proyectos",
        json={**body, "titulo": "Título distinto"},
        headers={"Authorization": f"Bearer {tok_alum1}", "Idempotency-Key": "idem-crear-0001"},
    )
    assert r_conf.status_code == 409
    assert set(r_conf.json().keys()) == {"code", "message", "correlationId"}

    # Visibilidad inicial: alum-02 recibe 403; admin ve 1 proyecto
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_alum2}"}).status_code == 403
    assert len(client.get("/v1/proyectos", headers={"Authorization": f"Bearer {tok_admin}"}).json()) == 1

    # 2. Paso de saga: ENTREGADO -> ASIGNADO
    asig_raw = json.dumps({"asignacion_id": "asig-01", "profesor_id": "prof-01"}).encode()
    r_asig = client.post(
        f"/v1/interno/proyectos/{proj_id}/asignar",
        content=asig_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            "Idempotency-Key": "idem-saga-0001",
            **sign_headers(cfg.internal_hmac_secret, asig_raw, "nonce-asig-1"),
        },
    )
    assert r_asig.status_code == 200
    assert r_asig.json()["estado"] == "ASIGNADO"

    # prof-01 lo ve, prof-02 recibe 403
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_prof1}"}).status_code == 200
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_prof2}"}).status_code == 403

    # No se puede calificar antes de estar TERMINADO -> 409
    cal_early = json.dumps({"calificacion_final": 9.5}).encode()
    r_early = client.post(
        f"/v1/interno/proyectos/{proj_id}/calificar",
        content=cal_early,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            **sign_headers(cfg.internal_hmac_secret, cal_early, "nonce-cal-0"),
        },
    )
    assert r_early.status_code == 409

    # 3. Cierre de tareas: ASIGNADO -> TERMINADO
    term_raw = json.dumps({"motivo": "Plan de tareas completado"}).encode()
    r_term = client.post(
        f"/v1/interno/proyectos/{proj_id}/terminar",
        content=term_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            **sign_headers(cfg.internal_hmac_secret, term_raw, "nonce-term-1"),
        },
    )
    assert r_term.status_code == 200
    assert r_term.json()["estado"] == "TERMINADO"

    # 4. Calificación: TERMINADO -> CALIFICADO
    cal_raw = json.dumps({"calificacion_final": 9.25, "revision_id": "rev-01"}).encode()
    r_cal = client.post(
        f"/v1/interno/proyectos/{proj_id}/calificar",
        content=cal_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            **sign_headers(cfg.internal_hmac_secret, cal_raw, "nonce-cal-1"),
        },
    )
    assert r_cal.status_code == 200
    assert r_cal.json()["estado"] == "CALIFICADO"
    assert r_cal.json()["calificacion_final"] == 9.25


def test_saga_compensacion_y_fallo_demo(env_app, monkeypatch):
    """C6, E3: Compensación devuelve el proyecto de ASIGNADO a ENTREGADO de forma idempotente."""
    app, client, priv, _, cfg = env_app

    async def fake_ok(_proyecto):
        return True

    monkeypatch.setattr(app.state.antiplagio, "solicitar_analisis", fake_ok)

    tok_alum = make_token(priv, "alum-01", "alumno", ["proyectos:read", "proyectos:write"])
    tok_svc = make_token(priv, "svc-asignaciones", "servicio", ["proyectos:saga"])

    proj_id = client.post(
        "/v1/proyectos",
        json={"titulo": "Proyecto Compensación"},
        headers={"Authorization": f"Bearer {tok_alum}", "Idempotency-Key": "idem-comp-001"},
    ).json()["id"]

    asig_raw = json.dumps({"asignacion_id": "asig-77", "profesor_id": "prof-01"}).encode()
    assert client.post(
        f"/v1/interno/proyectos/{proj_id}/asignar",
        content=asig_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            "Idempotency-Key": "idem-step-77",
            **sign_headers(cfg.internal_hmac_secret, asig_raw, "nonce-c-1"),
        },
    ).status_code == 200

    comp_raw = json.dumps({"asignacion_id": "asig-77", "motivo": "Tareas no respondió"}).encode()
    r_comp = client.post(
        f"/v1/interno/proyectos/{proj_id}/compensar-asignacion",
        content=comp_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            **sign_headers(cfg.internal_hmac_secret, comp_raw, "nonce-c-2"),
        },
    )
    assert r_comp.status_code == 200
    assert r_comp.json()["estado"] == "ENTREGADO"
    assert r_comp.json()["profesor_id"] is None

    # Reintento idempotente de compensación -> 200
    r_comp_2 = client.post(
        f"/v1/interno/proyectos/{proj_id}/compensar-asignacion",
        content=comp_raw,
        headers={
            "Authorization": f"Bearer {tok_svc}",
            **sign_headers(cfg.internal_hmac_secret, comp_raw, "nonce-c-3"),
        },
    )
    assert r_comp_2.status_code == 200


def test_consumo_eventos_esb_duplicados_atrasados_y_envenenados(env_app, monkeypatch):
    """C5, E6: Eventos ProyectoAsignado/AsignacionCancelada con HMAC, dedup, secuencia y DLQ."""
    app, client, priv, _, cfg = env_app

    async def fake_ok(_proyecto):
        return True

    monkeypatch.setattr(app.state.antiplagio, "solicitar_analisis", fake_ok)

    tok_alum = make_token(priv, "alum-01", "alumno", ["proyectos:read", "proyectos:write"])
    tok_prof1 = make_token(priv, "prof-01", "profesor", ["proyectos:read"])

    proj_id = client.post(
        "/v1/proyectos",
        json={"titulo": "Proyecto Eventos ESB"},
        headers={"Authorization": f"Bearer {tok_alum}", "Idempotency-Key": "idem-esb-001"},
    ).json()["id"]

    # Evento secuencia 2: ProyectoAsignado -> procesado
    ev2 = json.dumps(
        {
            "id": "evt-2",
            "tipo": "ProyectoAsignado",
            "secuencia": 2,
            "payload": {"proyecto_id": proj_id, "profesor_id": "prof-01", "asignacion_id": "asig-2"},
        }
    ).encode()
    r_ok = client.post("/v1/eventos", content=ev2, headers=sign_headers(cfg.hmac_secret, ev2, "n-esb-1"))
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "processed"
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_prof1}"}).status_code == 200

    # Duplicado con mismo event id (en nueva entrega del bus) -> duplicate + ACK
    r_dup = client.post("/v1/eventos", content=ev2, headers=sign_headers(cfg.hmac_secret, ev2, "n-esb-2"))
    assert r_dup.status_code == 200
    assert r_dup.json()["status"] == "duplicate"

    # Atrasado con secuencia 1 -> out_of_order + ACK (no sobrescribe la copia local)
    ev1_late = json.dumps(
        {
            "id": "evt-1",
            "tipo": "AsignacionCancelada",
            "secuencia": 1,
            "payload": {"proyecto_id": proj_id},
        }
    ).encode()
    r_late = client.post("/v1/eventos", content=ev1_late, headers=sign_headers(cfg.hmac_secret, ev1_late, "n-esb-3"))
    assert r_late.status_code == 200
    assert r_late.json()["status"] == "out_of_order"
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_prof1}"}).status_code == 200

    # Mensaje envenenado -> 422 (el ESB lo envía a DLQ)
    poison = json.dumps({"id": "evt-bad", "tipo": "ProyectoAsignado", "secuencia": 3, "payload": {"proyecto_id": proj_id}}).encode()
    r_poison = client.post("/v1/eventos", content=poison, headers=sign_headers(cfg.hmac_secret, poison, "n-esb-4"))
    assert r_poison.status_code == 422

    # Evento secuencia 3: AsignacionCancelada -> prof-01 pierde visibilidad (403)
    ev3 = json.dumps(
        {
            "id": "evt-3",
            "tipo": "AsignacionCancelada",
            "secuencia": 3,
            "payload": {"proyecto_id": proj_id},
        }
    ).encode()
    r_cancel = client.post("/v1/eventos", content=ev3, headers=sign_headers(cfg.hmac_secret, ev3, "n-esb-5"))
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "processed"
    assert client.get(f"/v1/proyectos/{proj_id}", headers={"Authorization": f"Bearer {tok_prof1}"}).status_code == 403


def test_ataques_jwt_y_webhook_antiplagio(env_app, monkeypatch):
    """C7, E7, E8: Rechazo de ataques JWT y manipulación/replay en webhook antiplagio."""
    app, client, priv, pub, cfg = env_app

    async def fake_ok(_proyecto):
        return True

    monkeypatch.setattr(app.state.antiplagio, "solicitar_analisis", fake_ok)

    # Algoritmo none -> 401
    h_none = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
    p_b64 = base64.urlsafe_b64encode(
        json.dumps(
            {
                "sub": "admin-01",
                "role": "admin",
                "scope": "proyectos:read",
                "aud": "plataforma-proyectos",
                "iss": "idp-plataforma-proyectos",
                "exp": int(time.time()) + 3600,
            }
        ).encode()
    ).rstrip(b"=").decode()
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {h_none}.{p_b64}."}).status_code == 401

    # Confusión HS256 -> 401
    tok_hs = jwt.encode(
        {
            "sub": "admin-01",
            "role": "admin",
            "scope": "proyectos:read",
            "aud": "plataforma-proyectos",
            "iss": "idp-plataforma-proyectos",
            "exp": int(time.time()) + 3600,
        },
        pub,
        algorithm="HS256",
    )
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {tok_hs}"}).status_code == 401

    # Caducado, audiencia incorrecta, emisor incorrecto -> 401
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {make_token(priv, 'alum-01', 'alumno', ['proyectos:read'], exp_offset=-10)}"}).status_code == 401
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {make_token(priv, 'alum-01', 'alumno', ['proyectos:read'], aud='otra')}"}).status_code == 401
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {make_token(priv, 'alum-01', 'alumno', ['proyectos:read'], iss='otro')}"}).status_code == 401

    # Scope insuficiente -> 403
    assert client.get("/v1/proyectos", headers={"Authorization": f"Bearer {make_token(priv, 'alum-01', 'alumno', ['tareas:read'])}"}).status_code == 403

    # Webhook antiplagio: alterado -> 401, válido -> 200, replay -> 409
    tok_alum = make_token(priv, "alum-01", "alumno", ["proyectos:read", "proyectos:write"])
    proj_id = client.post(
        "/v1/proyectos",
        json={"titulo": "Proyecto Webhook"},
        headers={"Authorization": f"Bearer {tok_alum}", "Idempotency-Key": "idem-wh-001"},
    ).json()["id"]

    wh_raw = json.dumps({"proyecto_id": proj_id, "porcentaje_similitud": 12.5, "informe_id": "rep-1"}).encode()
    wh_headers = sign_headers(cfg.webhook_secret, wh_raw, "nonce-wh-01")

    assert client.post("/v1/webhooks/antiplagio", content=wh_raw.replace(b"12.5", b"99.0"), headers=wh_headers).status_code == 401
    r_wh = client.post("/v1/webhooks/antiplagio", content=wh_raw, headers=wh_headers)
    assert r_wh.status_code == 200
    assert r_wh.json()["antiplagio"]["porcentaje_similitud"] == 12.5
    assert client.post("/v1/webhooks/antiplagio", content=wh_raw, headers=wh_headers).status_code == 409


def test_circuit_breaker_degradacion_y_observabilidad(env_app, monkeypatch):
    """C8, E4, C10: Fallo del antiplagio abre circuito, degrada sin bloquear entregas y expone métricas."""
    app, client, priv, _, _ = env_app
    tok_alum = make_token(priv, "alum-01", "alumno", ["proyectos:read", "proyectos:write"])

    async def fail_post(self, *args, **kwargs):
        raise httpx.ConnectTimeout("Antiplagio caído")

    monkeypatch.setattr(httpx.AsyncClient, "post", fail_post)

    for idx in range(2):
        r = client.post(
            "/v1/proyectos",
            json={"titulo": f"Proyecto Degradado {idx}"},
            headers={"Authorization": f"Bearer {tok_alum}", "Idempotency-Key": f"idem-deg-000{idx}"},
        )
        assert r.status_code == 201
        assert r.headers.get("X-Degraded-Dependency") == "antiplagio"
        assert r.json()["antiplagio"]["estado"] == "PENDIENTE_ANALISIS"

    health = client.get("/health").json()
    assert health["status"] == "degraded"
    assert health["antiplagio_circuit"] == "OPEN"

    metrics_text = client.get("/metrics").text
    assert "proyectos_circuit_breaker_state 2" in metrics_text
