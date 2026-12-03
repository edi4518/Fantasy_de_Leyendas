"""
Pruebas de autenticación y autorización de plantillas (BE-01).
Verifica que toda operación privada derive user_id exclusivamente del JWT validado
y rechace intentos de acceder o modificar recursos de otro usuario.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.player import Player
from app.models.user import User


def _squad_payload_a():
    return [{"id": i} for i in range(1, 11)]


def _squad_payload_b():
    return [{"id": i} for i in range(2, 12)]


@pytest.fixture()
def squads_env():
    """Entorno aislado con SQLite en memoria, 11 jugadores de catálogo y TestClient."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    roles = ["POR", "DEF", "DEF", "MC", "MC", "DEL", "POR", "DEF", "MC", "DEL", "MC"]
    for idx, role in enumerate(roles, start=1):
        db.add(
            Player(
                id=idx,
                nombre=f"Leyenda {idx}",
                posicion_base=role,
                posicion_detalle=role,
                nacionalidad="Leyenda",
                precio=12.0,
                media_juego=90,
                rating_general=90,
            )
        )
    db.commit()
    db.close()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app), TestingSessionLocal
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
            nombre="Test",
            apellido="Manager",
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


def test_authenticated_user_saves_and_reads_own_squad_without_user_id(squads_env):
    client, session_factory = squads_env
    user_a_id, token_a = _create_user(session_factory, "a@test.com", "Club A")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    save_resp = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a()},
        headers=headers_a,
    )
    assert save_resp.status_code == 200, save_resp.text
    save_data = save_resp.json()
    assert save_data["status"] == "saved"
    assert save_data["squad"]["user_id"] == user_a_id
    assert save_data["squad"]["players"][0]["id"] == 1

    my_squad_resp = client.get("/api/squads/my-squad", headers=headers_a)
    assert my_squad_resp.status_code == 200
    my_squad_data = my_squad_resp.json()
    assert my_squad_data["user_id"] == user_a_id
    assert my_squad_data["players"][0]["id"] == 1

    inv_resp = client.get("/api/squads/club-inventory", headers=headers_a)
    assert inv_resp.status_code == 200
    inv_data = inv_resp.json()
    assert inv_data["user_id"] == user_a_id
    assert inv_data["count"] == 10


def test_authenticated_user_compat_when_sending_matching_own_user_id(squads_env):
    client, session_factory = squads_env
    user_a_id, token_a = _create_user(session_factory, "a@test.com", "Club A")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    save_resp = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_b(), "user_id": user_a_id},
        headers=headers_a,
    )
    assert save_resp.status_code == 200
    assert save_resp.json()["squad"]["user_id"] == user_a_id

    assert client.get(f"/api/squads/my-squad?user_id={user_a_id}", headers=headers_a).status_code == 200
    assert client.get(f"/api/squads/club-inventory?user_id={user_a_id}", headers=headers_a).status_code == 200


def test_admin_can_list_all_squads(squads_env):
    client, session_factory = squads_env
    _, token_a = _create_user(session_factory, "a@test.com", "Club A", rol="manager")
    _, token_admin = _create_user(session_factory, "admin@test.com", "Admin FC", rol="admin")

    save_resp = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a()},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert save_resp.status_code == 200

    resp = client.get("/api/squads/all", headers={"Authorization": f"Bearer {token_admin}"})
    assert resp.status_code == 200
    assert resp.json()["count"] == 1


# ============================================================================
# Casos negativos
# ============================================================================


def test_unauthenticated_requests_return_401_even_with_explicit_user_id(squads_env):
    client, session_factory = squads_env
    user_a_id, token_a = _create_user(session_factory, "a@test.com", "Club A")

    # Guardar plantilla inicial válida de A
    init_resp = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a()},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert init_resp.status_code == 200

    # Sin token: todos deben devolver 401
    assert client.get("/api/squads/my-squad").status_code == 401
    assert client.get(f"/api/squads/my-squad?user_id={user_a_id}").status_code == 401
    assert client.get("/api/squads/club-inventory").status_code == 401
    assert client.get(f"/api/squads/club-inventory?user_id={user_a_id}").status_code == 401
    assert client.get("/api/squads/all").status_code == 401

    unauth_save = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_b(), "user_id": user_a_id},
    )
    assert unauth_save.status_code == 401

    # Verificar que la plantilla de A no fue alterada
    verify = client.get("/api/squads/my-squad", headers={"Authorization": f"Bearer {token_a}"})
    assert verify.status_code == 200
    assert verify.json()["players"][0]["id"] == 1


def test_legacy_token_rejected_on_squads_endpoints(squads_env):
    client, session_factory = squads_env
    user_a_id, _ = _create_user(session_factory, "a@test.com", "Club A")
    legacy_headers = {"Authorization": f"Bearer token_user_{user_a_id}"}

    assert client.get("/api/squads/my-squad", headers=legacy_headers).status_code == 401
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a()},
        headers=legacy_headers,
    ).status_code == 401


def test_user_a_cannot_read_or_overwrite_user_b_squad_returns_403(squads_env):
    client, session_factory = squads_env
    user_a_id, token_a = _create_user(session_factory, "a@test.com", "Club A")
    user_b_id, token_b = _create_user(session_factory, "b@test.com", "Club B")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # B guarda su plantilla (empieza con jugador 2)
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_b()},
        headers=headers_b,
    ).status_code == 200

    # A intenta sobrescribir la plantilla de B pasando user_id=B
    forged_save = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a(), "user_id": user_b_id},
        headers=headers_a,
    )
    assert forged_save.status_code == 403

    # A intenta leer plantilla e inventario de B pasando user_id=B
    assert client.get(f"/api/squads/my-squad?user_id={user_b_id}", headers=headers_a).status_code == 403
    assert client.get(f"/api/squads/club-inventory?user_id={user_b_id}", headers=headers_a).status_code == 403

    # Confirmar que la plantilla de B sigue intacta con jugador 2 en slot 0
    b_squad = client.get("/api/squads/my-squad", headers=headers_b)
    assert b_squad.status_code == 200
    assert b_squad.json()["players"][0]["id"] == 2
    assert b_squad.json()["user_id"] == user_b_id
    assert user_a_id != user_b_id


def test_non_admin_manager_forbidden_on_list_all_squads(squads_env):
    client, session_factory = squads_env
    _, token_a = _create_user(session_factory, "a@test.com", "Club A", rol="manager")

    resp = client.get("/api/squads/all", headers={"Authorization": f"Bearer {token_a}"})
    assert resp.status_code == 403


# ============================================================================
# Casos límite
# ============================================================================


def test_valid_jwt_for_nonexistent_user_returns_401(squads_env):
    client, _ = squads_env
    ghost_token = create_access_token(99999)
    headers = {"Authorization": f"Bearer {ghost_token}"}

    assert client.get("/api/squads/my-squad", headers=headers).status_code == 401
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": _squad_payload_a()},
        headers=headers,
    ).status_code == 401


def test_boundary_invalid_explicit_user_id_values_return_403(squads_env):
    client, session_factory = squads_env
    _, token_a = _create_user(session_factory, "a@test.com", "Club A")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    for bad_uid in (0, -1):
        assert client.get(f"/api/squads/my-squad?user_id={bad_uid}", headers=headers_a).status_code == 403
        assert client.post(
            "/api/squads/save",
            json={"formation": "1-2-2-1", "players": _squad_payload_a(), "user_id": bad_uid},
            headers=headers_a,
        ).status_code == 403
