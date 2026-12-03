"""
Módulo de seguridad criptográfica y gestión de tokens JWT (HS256).
Implementa creación y verificación estricta de tokens firmados con HMAC-SHA256
y hashing de contraseñas con bcrypt.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional
import bcrypt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger("app.security")

JWT_EXPIRATION_SECONDS = 30 * 24 * 3600  # 30 días de validez


def is_production_environment(
    app_env: Optional[str] = None,
    vercel_env: Optional[str] = None,
) -> bool:
    """Determina si la ejecución corresponde a producción (APP_ENV o VERCEL_ENV)."""
    resolved_app_env = (
        app_env
        if app_env is not None
        else (os.getenv("APP_ENV") or settings.APP_ENV or "")
    ).strip().lower()
    resolved_vercel_env = (
        vercel_env
        if vercel_env is not None
        else (os.getenv("VERCEL_ENV") or "")
    ).strip().lower()
    return resolved_app_env in {"production", "prod"} or resolved_vercel_env == "production"


def resolve_jwt_secret(
    jwt_secret: Optional[str] = None,
    secret_key: Optional[str] = None,
    production: Optional[bool] = None,
) -> str:
    """
    Resuelve la clave secreta para firma HMAC-SHA256 de JWT.
    - En producción: falla con RuntimeError si falta JWT_SECRET/SECRET_KEY o está vacío.
    - En desarrollo/test: genera una clave efímera aleatoria en memoria y registra warning.
    """
    is_prod = is_production_environment() if production is None else production

    candidate = (jwt_secret or "").strip() or (secret_key or "").strip()
    if candidate:
        return candidate

    if is_prod:
        raise RuntimeError(
            "Configuración de seguridad inválida: falta la variable de entorno JWT_SECRET "
            "(o SECRET_KEY) en modo producción."
        )

    logger.warning(
        "[Security] JWT_SECRET/SECRET_KEY no configurado en entorno no productivo. "
        "Generando clave efímera aleatoria en memoria para este proceso."
    )
    return secrets.token_urlsafe(32)


# Clave secreta para la firma criptográfica HMAC-SHA256 (sin secretos hardcodeados)
JWT_SECRET = resolve_jwt_secret(
    jwt_secret=os.getenv("JWT_SECRET") or settings.JWT_SECRET,
    secret_key=os.getenv("SECRET_KEY") or settings.SECRET_KEY,
)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _b64url_decode(s: str) -> bytes:
    padding = 4 - (len(s) % 4)
    if padding != 4:
        s += "=" * padding
    return base64.urlsafe_b64decode(s.encode("utf-8"))


def hash_password(plain_password: str) -> str:
    """Genera hash seguro de contraseña usando bcrypt."""
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifica si una contraseña en texto plano coincide con su hash bcrypt."""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False


def create_access_token(user_id: int, extra_claims: Optional[Dict[str, Any]] = None) -> str:
    """
    Genera un token JWT (RFC 7519) firmado con HMAC-SHA256.
    """
    if not JWT_SECRET or not JWT_SECRET.strip():
        raise RuntimeError("Configuración de seguridad inválida: JWT_SECRET no configurado.")

    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + JWT_EXPIRATION_SECONDS,
    }
    if extra_claims:
        payload.update(extra_claims)

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")

    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    signature_b64 = _b64url_encode(signature)

    return f"{header_b64}.{payload_b64}.{signature_b64}"


def decode_access_token(token: str) -> Optional[int]:
    """
    Verifica la firma criptográfica HS256 del JWT y su expiración.
    Retorna el user_id (sub) si es válido y vigente; en caso contrario retorna None.
    """
    if not token or not isinstance(token, str):
        return None
    if not JWT_SECRET or not JWT_SECRET.strip():
        return None

    try:
        parts = token.strip().split(".")
        if len(parts) != 3 or any(not p for p in parts):
            return None

        header_b64, payload_b64, signature_b64 = parts

        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None
        if header.get("typ") not in (None, "JWT"):
            return None

        signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
        expected_sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
        provided_sig = _b64url_decode(signature_b64)

        if not hmac.compare_digest(expected_sig, provided_sig):
            return None

        payload_bytes = _b64url_decode(payload_b64)
        payload = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(payload, dict):
            return None

        exp = payload.get("exp")
        if exp is None or isinstance(exp, bool):
            return None
        if int(exp) <= int(time.time()):
            return None

        user_id = payload.get("sub")
        if user_id is None or isinstance(user_id, bool):
            return None
        uid = int(user_id)
        if uid <= 0:
            return None
        return uid
    except Exception:
        logger.debug("[Security] Token JWT inválido o rechazado.")
        return None


def extract_user_id_from_header(auth_header: str) -> Optional[int]:
    """
    Extrae y valida el user_id exclusivamente desde un header
    'Authorization: Bearer <jwt>' con firma HS256 válida y no expirada.
    Rechaza cualquier formato sin prefijo Bearer o tokens legacy (token_user_X).
    """
    if not auth_header or not isinstance(auth_header, str):
        return None

    parts = auth_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None

    token = parts[1].strip()
    if not token:
        return None

    return decode_access_token(token)


def resolve_authenticated_user(
    request: Request,
    db: Session,
    explicit_user_id: Optional[int] = None,
    allow_explicit: bool = False,
):
    """
    Resuelve el usuario de la base de datos a partir del header Authorization (Bearer JWT).
    Solo permite fallback a explicit_user_id si allow_explicit=True (consultas de solo lectura).
    """
    from app.models.user import User

    auth_header = request.headers.get("Authorization", "")
    uid = extract_user_id_from_header(auth_header)
    if uid is not None:
        user = db.query(User).filter(User.id == uid).first()
        if user:
            return user

    if allow_explicit and explicit_user_id:
        user = db.query(User).filter(User.id == explicit_user_id).first()
        if user:
            return user

    return None


from app.core.database import get_db


def get_current_user(request: Request, db: Session = Depends(get_db)):
    """
    Dependencia FastAPI que obtiene el usuario autenticado exclusivamente desde
    un JWT válido y vigente en el header 'Authorization: Bearer <jwt>'.
    Lanza 401 Unauthorized si falta el token, es inválido/expirado o el usuario no existe.
    """
    user = resolve_authenticated_user(
        request,
        db,
        explicit_user_id=None,
        allow_explicit=False,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No autenticado",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_admin_user(current_user=Depends(get_current_user)):
    """
    Dependencia FastAPI que exige un usuario autenticado con rol administrador.
    Lanza 403 Forbidden si el usuario autenticado no posee rol 'admin'.
    """
    if (getattr(current_user, "rol", None) or "").strip().lower() != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso restringido a administradores.",
        )
    return current_user
