import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Callable, Optional

import httpx
import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import Settings, get_settings
from .observability import metrics
from .storage import JsonProjectStore

bearer_scheme = HTTPBearer(auto_error=False)


class ApiError(HTTPException):
    """Excepción estructurada que se serializa como {code, message, correlationId}."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code=status_code, detail={"code": code, "message": message})


@dataclass
class AuthenticatedUser:
    sub: str
    role: str
    scopes: set[str]


class PublicKeyProvider:
    """Obtiene y cachea la clave pública RS256 desde fichero, variable de entorno o IdP."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cached_pem: Optional[str] = None

    def get_public_key(self) -> str:
        if self._cached_pem:
            return self._cached_pem

        local_pem = self.settings.resolve_local_public_key()
        if local_pem:
            self._cached_pem = local_pem
            return local_pem

        # Fallback: consultar el endpoint de clave pública del IdP
        for path in ("/public-key", "/auth/public-key"):
            try:
                resp = httpx.get(
                    f"{self.settings.idp_url.rstrip('/')}{path}",
                    timeout=self.settings.http_timeout_seconds,
                )
                if resp.status_code == 200:
                    ct = resp.headers.get("content-type", "")
                    if "application/json" in ct:
                        body = resp.json()
                        pem = body.get("publicKey") or body.get("public_key") or body.get("pem")
                        if pem:
                            self._cached_pem = pem
                            return pem
                    elif "BEGIN PUBLIC KEY" in resp.text:
                        self._cached_pem = resp.text
                        return resp.text
            except Exception:
                continue

        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "IDP_KEY_UNAVAILABLE",
            "No se pudo cargar la clave pública RS256 del IdP.",
        )


def verify_jwt_rs256(token: str, settings: Settings, key_provider: PublicKeyProvider) -> AuthenticatedUser:
    """
    Verificación criptográfica estricta según seguridad/README.md y C7/E7:
    - Rechaza explícitamente alg='none' y confusión de algoritmo (p. ej. HS256).
    - Valida firma RS256, caducidad (exp), emisor (iss) y audiencia (aud).
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_TOKEN_HEADER",
            f"Cabecera JWT malformada: {exc}",
        ) from exc

    alg = header.get("alg")
    if not alg or str(alg).lower() == "none" or alg != "RS256":
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "UNSUPPORTED_JWT_ALG",
            f"Algoritmo JWT no permitido: {alg}. Solo se acepta RS256.",
        )

    public_key = key_provider.get_public_key()
    try:
        payload = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "TOKEN_EXPIRED",
            "El token JWT ha caducado.",
        ) from exc
    except jwt.InvalidAudienceError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_AUDIENCE",
            "Audiencia (aud) del token incorrecta.",
        ) from exc
    except jwt.InvalidIssuerError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_ISSUER",
            "Emisor (iss) del token incorrecto.",
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_TOKEN",
            f"Token JWT inválido o manipulado: {exc}",
        ) from exc

    raw_scopes = payload.get("scope", payload.get("scopes", ""))
    if isinstance(raw_scopes, str):
        scopes = {s for s in raw_scopes.split() if s}
    elif isinstance(raw_scopes, list):
        scopes = {str(s) for s in raw_scopes}
    else:
        scopes = set()

    role = str(payload.get("role") or payload.get("rol") or "").lower()
    if role == "administrador":
        role = "admin"
    if not role:
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "MISSING_ROLE",
            "El token JWT no contiene el claim role.",
        )

    return AuthenticatedUser(sub=str(payload["sub"]), role=role, scopes=scopes)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "MISSING_TOKEN",
            "Se requiere cabecera Authorization: Bearer <token>.",
        )
    key_provider: PublicKeyProvider = request.app.state.key_provider
    return verify_jwt_rs256(credentials.credentials, settings, key_provider)


def require_roles_and_scopes(
    allowed_roles: set[str], required_scopes: set[str] | None = None
) -> Callable:
    req_scopes = required_scopes or set()

    def _checker(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed_roles:
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "ROLE_NOT_ALLOWED",
                f"Rol '{user.role}' no autorizado para esta operación.",
            )
        if req_scopes and not req_scopes.issubset(user.scopes):
            missing = sorted(req_scopes - user.scopes)
            raise ApiError(
                status.HTTP_403_FORBIDDEN,
                "INSUFFICIENT_SCOPE",
                f"Permisos insuficientes. Faltan scopes: {', '.join(missing)}.",
            )
        return user

    return _checker


def compute_hmac_signature(secret: str, timestamp: str, nonce: str, raw_body: bytes) -> str:
    signing_input = f"{timestamp}.{nonce}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


async def verify_hmac_request(
    request: Request,
    secret: str,
    store: JsonProjectStore,
    tolerance_seconds: int,
    metric_context: str = "webhook",
) -> bytes:
    """
    Valida firma HMAC-SHA256 en tiempo constante, frescura temporal y anti-replay por nonce.
    """
    signature = request.headers.get("X-Signature")
    timestamp_str = request.headers.get("X-Timestamp")
    nonce = request.headers.get("X-Nonce")

    if not signature or not timestamp_str or not nonce:
        if metric_context == "webhook":
            metrics.record_webhook_rejection("missing_headers")
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "MISSING_HMAC_HEADERS",
            "Faltan cabeceras de firma obligatorias (X-Signature, X-Timestamp, X-Nonce).",
        )

    try:
        ts = int(timestamp_str)
    except ValueError as exc:
        if metric_context == "webhook":
            metrics.record_webhook_rejection("invalid_timestamp")
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_TIMESTAMP",
            "Cabecera X-Timestamp inválida.",
        ) from exc

    if abs(time.time() - ts) > tolerance_seconds:
        if metric_context == "webhook":
            metrics.record_webhook_rejection("expired_timestamp")
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "EXPIRED_TIMESTAMP",
            "Mensaje fuera de la ventana temporal permitida.",
        )

    raw_body = await request.body()
    expected = compute_hmac_signature(secret, timestamp_str, nonce, raw_body)
    if not hmac.compare_digest(expected, signature):
        if metric_context == "webhook":
            metrics.record_webhook_rejection("invalid_signature")
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "INVALID_SIGNATURE",
            "Firma HMAC inválida: mensaje manipulado o secreto incorrecto.",
        )

    is_fresh = store.register_nonce(
        f"{metric_context}:{nonce}", ttl_seconds=tolerance_seconds * 2
    )
    if not is_fresh:
        if metric_context == "webhook":
            metrics.record_webhook_rejection("replay_detected")
        raise ApiError(
            status.HTTP_409_CONFLICT,
            "REPLAY_DETECTED",
            "Reenvío detectado (replay): este mensaje ya fue procesado.",
        )

    return raw_body
