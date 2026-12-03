"""
Pruebas de seguridad de usuarios, perfil propio, administración y ocultamiento de errores internos (BE-03).
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app, global_exception_handler
from app.models.player import Player
from app.models.user import User


@pytest.fixture()
def admin_env():
    """Entorno aislado con SQLite en memoria y TestClient."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app, raise_server_exceptions=False), TestingSessionLocal
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _create_user(session_factory, email: str, team_name: str, rol: str = "manager"):
    db = session_factory()
    try:
        user = User(
            username=team_name,
            email=email,
            hashed_password=hash_password("secret123"),
            nombre="Nombre",
            apellido="Apellido",
            team_name=team_name,
            rol=rol,
            presupuesto=150.0,
            elo_rating=1000,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, create_access_token(user.id)
    finally:
        db.close()


# ============================================================================
# Casos positivos
# ============================================================================


def test_user_reads_and_updates_own_profile_without_exposing_password_hash(admin_env):
    client, session_factory = admin_env
    user_id, token = _create_user(session_factory, "manager1@test.com", "Club Original")
    headers = {"Authorization": f"Bearer {token}"}

    me_resp = client.get("/api/me", headers=headers)
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["id"] == user_id
    assert "hashed_password" not in me_data
    assert "password" not in me_data

    put_resp = client.put(
        "/api/me",
        json={"first_name": "Marcelo", "last_name": "Gallardo", "team_name": "Club Editado"},
        headers=headers,
    )
    assert put_resp.status_code == 200
    put_data = put_resp.json()
    assert put_data["first_name"] == "Marcelo"
    assert put_data["team_name"] == "Club Editado"
    assert "hashed_password" not in put_data

    patch_resp = client.patch(
        "/api/me",
        json={"team_name": "Club Patch"},
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["team_name"] == "Club Patch"


def test_admin_can_list_users_without_password_hashes(admin_env):
    client, session_factory = admin_env
    _create_user(session_factory, "manager@test.com", "Club M", rol="manager")
    _, admin_token = _create_user(session_factory, "admin@test.com", "Admin FC", rol="ADMIN")

    resp = client.get("/api/auth/users", headers={"Authorization": f"Bearer {admin_token}"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 2
    for u in data["users"]:
        assert "hashed_password" not in u
        assert "password" not in u


def test_admin_can_access_stats_and_player_abm(admin_env):
    client, session_factory = admin_env
    _, admin_token = _create_user(session_factory, "admin@test.com", "Admin FC", rol="admin")
    headers = {"Authorization": f"Bearer {admin_token}"}

    stats_resp = client.get("/api/admin/stats", headers=headers)
    assert stats_resp.status_code == 200
    assert "total_players" in stats_resp.json()

    create_resp = client.post(
        "/api/admin",
        json={
            "nombre": "Pelé",
            "posicion": "DEL",
            "posicion_detalle": "Delantero",
            "nacionalidad": "Brasil",
            "rating_ataque": 98,
            "rating_creacion": 92,
            "rating_defensa": 45,
            "rating_fisico": 88,
            "precio_mercado_mv": 30.0,
        },
        headers=headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    created_id = create_resp.json()["id"]
    assert create_resp.json()["nombre"] == "Pelé"

    update_resp = client.put(
        f"/api/admin/{created_id}",
        json={"nombre": "Edson Arantes", "precio_mercado_mv": 32.5},
        headers=headers,
    )
    assert update_resp.status_code == 200
    assert update_resp.json()["nombre"] == "Edson Arantes"
    assert update_resp.json()["precio"] == 32.5

    delete_resp = client.delete(f"/api/admin/{created_id}", headers=headers)
    assert delete_resp.status_code == 200


# ============================================================================
# Casos negativos
# ============================================================================


def test_unauthenticated_requests_return_401(admin_env):
    client, _ = admin_env

    assert client.get("/api/me").status_code == 401
    assert client.put("/api/me", json={"team_name": "Hack"}).status_code == 401
    assert client.patch("/api/me", json={"team_name": "Hack"}).status_code == 401
    assert client.get("/api/auth/users").status_code == 401
    assert client.get("/api/admin/stats").status_code == 401
    assert client.post("/api/admin", json={"nombre": "Test"}).status_code == 401
    assert client.put("/api/admin/1", json={"nombre": "Test"}).status_code == 401
    assert client.delete("/api/admin/1").status_code == 401


def test_standard_manager_gets_403_on_users_list_and_admin_routes(admin_env):
    client, session_factory = admin_env
    _, token_m = _create_user(session_factory, "m@test.com", "Club M", rol="manager")
    headers = {"Authorization": f"Bearer {token_m}"}

    assert client.get("/api/auth/users", headers=headers).status_code == 403
    assert client.get("/api/admin/stats", headers=headers).status_code == 403
    assert client.post("/api/admin", json={"nombre": "Intruso"}, headers=headers).status_code == 403
    assert client.put("/api/admin/1", json={"nombre": "Intruso"}, headers=headers).status_code == 403
    assert client.delete("/api/admin/1", headers=headers).status_code == 403


def test_user_a_cannot_read_or_modify_user_b_profile_returns_403(admin_env):
    client, session_factory = admin_env
    _, token_a = _create_user(session_factory, "a@test.com", "Club A")
    user_b_id, token_b = _create_user(session_factory, "b@test.com", "Club B Original")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    assert client.get(f"/api/me?user_id={user_b_id}", headers=headers_a).status_code == 403
    assert client.put(
        "/api/me",
        json={"user_id": user_b_id, "team_name": "Hackeado"},
        headers=headers_a,
    ).status_code == 403
    assert client.patch(
        "/api/me",
        json={"user_id": user_b_id, "team_name": "Hackeado"},
        headers=headers_a,
    ).status_code == 403

    # Verificar que el perfil de B permanece intacto
    b_me = client.get("/api/me", headers=headers_b)
    assert b_me.status_code == 200
    assert b_me.json()["team_name"] == "Club B Original"


@pytest.mark.anyio
async def test_global_exception_handler_does_not_leak_internal_exception_text():
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test-boom",
        "headers": [(b"origin", b"http://localhost:3000")],
    }
    req = Request(scope)
    resp = await global_exception_handler(req, RuntimeError("SECRET_INTERNAL_SQL_TRACE_12345"))
    assert resp.status_code == 500
    body = resp.body.decode("utf-8")
    assert "SECRET_INTERNAL_SQL_TRACE_12345" not in body
    assert "Error interno en el servidor." in body


# ============================================================================
# Casos límite
# ============================================================================


def test_update_profile_duplicate_email_returns_409(admin_env):
    client, session_factory = admin_env
    _, token_a = _create_user(session_factory, "a@test.com", "Club A")
    _create_user(session_factory, "b@test.com", "Club B")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    resp = client.put("/api/me", json={"email": "B@TEST.COM"}, headers=headers_a)
    assert resp.status_code == 409

    # El email de A no cambió
    me = client.get("/api/me", headers=headers_a)
    assert me.status_code == 200
    assert me.json()["email"] == "a@test.com"


def test_boundary_empty_or_unknown_role_forbidden_on_admin_endpoints(admin_env):
    client, session_factory = admin_env
    _, token_empty = _create_user(session_factory, "empty@test.com", "Club E", rol="")
    _, token_other = _create_user(session_factory, "other@test.com", "Club O", rol="super")

    assert client.get("/api/auth/users", headers={"Authorization": f"Bearer {token_empty}"}).status_code == 403
    assert client.get("/api/admin/stats", headers={"Authorization": f"Bearer {token_other}"}).status_code == 403


def test_admin_create_player_validation_rejects_invalid_payload(admin_env):
    client, session_factory = admin_env
    _, admin_token = _create_user(session_factory, "admin@test.com", "Admin FC", rol="admin")
    headers = {"Authorization": f"Bearer {admin_token}"}

    resp = client.post(
        "/api/admin",
        json={"nombre": "Test", "posicion": "INVALIDA", "rating_ataque": 150},
        headers=headers,
    )
    assert resp.status_code == 422
