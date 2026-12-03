"""
Pruebas de seguridad JWT y retiro de tokens legacy (BE-02).
Cubre casos positivos, negativos y de límite para emisión, validación y arranque en producción.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import security
from app.core.database import Base, get_db
from app.main import app


BACKEND_DIR = Path(__file__).resolve().parents[2]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _build_custom_jwt(header: dict, payload: dict, secret: str) -> str:
    h_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url(sig)}"


@pytest.fixture()
def auth_client():
    """Cliente FastAPI aislado con base SQLite en memoria por test."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _register_test_user(client: TestClient, email: str = "manager@test.com", password: str = "secret123"):
    resp = client.post(
        "/api/auth/register",
        data={
            "first_name": "Carlos",
            "last_name": "Bianchi",
            "team_name": "Leyendas FC",
            "birthdate": "26/04/1949",
            "email": email,
            "password": password,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ============================================================================
# Casos positivos
# ============================================================================


def test_register_login_and_access_me_with_valid_jwt(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]
    reg_token = reg_data["access_token"]

    assert reg_data["token_type"] == "bearer"
    assert len(reg_token.split(".")) == 3

    login_resp = auth_client.post(
        "/api/auth/login",
        json={"email": "manager@test.com", "password": "secret123"},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    jwt_token = login_data["access_token"]
    assert login_data["token_type"] == "bearer"

    me_resp = auth_client.get("/api/me", headers={"Authorization": f"Bearer {jwt_token}"})
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["id"] == user_id
    assert me_data["email"] == "manager@test.com"


def test_resolve_jwt_secret_in_production_accepts_jwt_secret_and_secret_key():
    assert security.resolve_jwt_secret(jwt_secret="  prod-secret-value-123  ", production=True) == "prod-secret-value-123"
    assert security.resolve_jwt_secret(jwt_secret="", secret_key="fallback-secret-key-456", production=True) == "fallback-secret-key-456"


def test_resolve_jwt_secret_in_dev_generates_ephemeral_secret_and_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="app.security"):
        key_a = security.resolve_jwt_secret(jwt_secret="", secret_key="", production=False)
        key_b = security.resolve_jwt_secret(jwt_secret=None, secret_key=None, production=False)

    assert len(key_a) >= 32
    assert len(key_b) >= 32
    assert key_a != key_b
    assert any("efímera aleatoria" in rec.message for rec in caplog.records)


# ============================================================================
# Casos negativos
# ============================================================================


def test_rejects_legacy_token_user_with_bearer_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]

    resp = auth_client.get("/api/me", headers={"Authorization": f"Bearer token_user_{user_id}"})
    assert resp.status_code == 401


def test_rejects_legacy_token_user_without_bearer_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]

    resp = auth_client.get("/api/me", headers={"Authorization": f"token_user_{user_id}"})
    assert resp.status_code == 401


def test_rejects_raw_jwt_without_bearer_prefix_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    valid_jwt = reg_data["access_token"]

    resp_raw = auth_client.get("/api/me", headers={"Authorization": valid_jwt})
    assert resp_raw.status_code == 401

    resp_basic = auth_client.get("/api/me", headers={"Authorization": f"Basic {valid_jwt}"})
    assert resp_basic.status_code == 401


def test_rejects_expired_jwt_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]

    expired_token = _build_custom_jwt(
        header={"alg": "HS256", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": int(time.time()) - 100, "exp": int(time.time()) - 10},
        secret=security.JWT_SECRET,
    )
    resp = auth_client.get("/api/me", headers={"Authorization": f"Bearer {expired_token}"})
    assert resp.status_code == 401


def test_rejects_invalid_signature_and_old_hardcoded_secret_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]

    wrong_secret_token = _build_custom_jwt(
        header={"alg": "HS256", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": int(time.time()), "exp": int(time.time()) + 3600},
        secret="otra-clave-completamente-distinta",
    )
    old_hardcoded_token = _build_custom_jwt(
        header={"alg": "HS256", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": int(time.time()), "exp": int(time.time()) + 3600},
        secret="fantasy-de-leyendas-super-secret-production-key-2025",
    )

    assert auth_client.get("/api/me", headers={"Authorization": f"Bearer {wrong_secret_token}"}).status_code == 401
    assert auth_client.get("/api/me", headers={"Authorization": f"Bearer {old_hardcoded_token}"}).status_code == 401


def test_rejects_jwt_without_exp_and_alg_none_returns_401(auth_client: TestClient):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]

    no_exp_token = _build_custom_jwt(
        header={"alg": "HS256", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": int(time.time())},
        secret=security.JWT_SECRET,
    )
    alg_none_token = _build_custom_jwt(
        header={"alg": "none", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": int(time.time()), "exp": int(time.time()) + 3600},
        secret=security.JWT_SECRET,
    )

    assert auth_client.get("/api/me", headers={"Authorization": f"Bearer {no_exp_token}"}).status_code == 401
    assert auth_client.get("/api/me", headers={"Authorization": f"Bearer {alg_none_token}"}).status_code == 401


def test_production_startup_fails_when_secret_missing_or_empty():
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        security.resolve_jwt_secret(jwt_secret=None, secret_key=None, production=True)

    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        security.resolve_jwt_secret(jwt_secret="   ", secret_key="", production=True)


@pytest.mark.parametrize(
    "env_overrides",
    [
        {"APP_ENV": "production", "JWT_SECRET": "", "SECRET_KEY": ""},
        {"APP_ENV": "development", "VERCEL_ENV": "production", "JWT_SECRET": "   ", "SECRET_KEY": ""},
    ],
)
def test_app_import_fails_in_production_without_jwt_secret_subprocess(env_overrides):
    env = os.environ.copy()
    env.pop("JWT_SECRET", None)
    env.pop("SECRET_KEY", None)
    env.pop("VERCEL_ENV", None)
    env.update(env_overrides)

    proc = subprocess.run(
        [sys.executable, "-c", "import app.core.security"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode != 0
    assert "RuntimeError" in proc.stderr
    assert "JWT_SECRET" in proc.stderr


# ============================================================================
# Casos límite
# ============================================================================


def test_boundary_exp_equal_to_now_is_rejected(auth_client: TestClient, monkeypatch):
    reg_data = _register_test_user(auth_client)
    user_id = reg_data["user"]["id"]
    fixed_now = 1_800_000_000
    monkeypatch.setattr(security.time, "time", lambda: fixed_now)

    boundary_token = _build_custom_jwt(
        header={"alg": "HS256", "typ": "JWT"},
        payload={"sub": str(user_id), "iat": fixed_now - 60, "exp": fixed_now},
        secret=security.JWT_SECRET,
    )
    assert auth_client.get("/api/me", headers={"Authorization": f"Bearer {boundary_token}"}).status_code == 401


def test_boundary_invalid_sub_values_rejected():
    now = int(time.time())
    for bad_sub in ("0", "-5", "abc", None):
        token = _build_custom_jwt(
            header={"alg": "HS256", "typ": "JWT"},
            payload={"sub": bad_sub, "iat": now, "exp": now + 3600},
            secret=security.JWT_SECRET,
        )
        assert security.decode_access_token(token) is None
