"""
Pruebas de hardening y cierre de auditoría backend (BE-13):
- Cierre de IDOR en GET /api/analytics/summary y limpieza de resolve_authenticated_user
- Endurecimiento de GET /api/health y GET /health
- Política CORS en producción vs desarrollo y global_exception_handler seguro
- Conteos reales en GET /api/admin/stats
"""

import asyncio
import inspect
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.api.routes import analytics as analytics_module
from app.core.database import Base, get_db
from app.core.security import (
    create_access_token,
    hash_password,
    resolve_authenticated_user,
)
from app.main import (
    app,
    get_cors_config,
    global_exception_handler,
    is_origin_allowed,
)
from app.models.match import Partido
from app.models.player import Player
from app.models.squad import Plantilla
from app.models.user import User


@pytest.fixture()
def hardening_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, expire_on_commit=False, bind=engine
    )
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    analytics_module._ANALYTICS_SUMMARY_CACHE.clear()
    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(app) as client:
            yield client, TestingSessionLocal
    finally:
        analytics_module._ANALYTICS_SUMMARY_CACHE.clear()
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _create_user(session, email: str, username: str, rol: str = "manager") -> User:
    user = User(
        email=email,
        username=username,
        hashed_password=hash_password("Secret123!"),
        nombre=username,
        apellido="Test",
        team_name=f"Club {username}",
        rol=rol,
        presupuesto=Decimal("150.00"),
        elo_rating=1000,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _auth_header(user: User) -> dict[str, str]:
    token = create_access_token(user.id)
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# 1. IDOR en /api/analytics/summary y firma de resolve_authenticated_user
# ---------------------------------------------------------------------------


def test_resolve_authenticated_user_no_longer_accepts_allow_explicit():
    sig = inspect.signature(resolve_authenticated_user)
    assert "allow_explicit" not in sig.parameters
    assert "explicit_user_id" not in sig.parameters


def test_analytics_summary_requires_authentication(hardening_env):
    client, _ = hardening_env
    res = client.get("/api/analytics/summary")
    assert res.status_code == 401

    res_with_param = client.get("/api/analytics/summary?user_id=1")
    assert res_with_param.status_code == 401


def test_analytics_summary_forbids_other_user_id(hardening_env):
    client, SessionLocal = hardening_env
    with SessionLocal() as db:
        user_a = _create_user(db, "a@leyendas.test", "UsuarioA")
        user_b = _create_user(db, "b@leyendas.test", "UsuarioB")

    res = client.get(
        f"/api/analytics/summary?user_id={user_b.id}",
        headers=_auth_header(user_a),
    )
    assert res.status_code == 403


def test_analytics_summary_allows_authenticated_user_own_data(hardening_env):
    client, SessionLocal = hardening_env
    with SessionLocal() as db:
        user_a = _create_user(db, "own@leyendas.test", "Propio")

    res_default = client.get(
        "/api/analytics/summary",
        headers=_auth_header(user_a),
    )
    assert res_default.status_code == 200
    body_default = res_default.json()
    assert body_default["has_matches"] is False
    assert "streak" in body_default
    assert body_default["streak"]["recentResults"] == []

    res_explicit_self = client.get(
        f"/api/analytics/summary?user_id={user_a.id}",
        headers=_auth_header(user_a),
    )
    assert res_explicit_self.status_code == 200
    assert res_explicit_self.json()["has_matches"] is False


# ---------------------------------------------------------------------------
# 2. Endurecimiento de /api/health y /health
# ---------------------------------------------------------------------------


def test_health_endpoints_return_minimal_ok_payload(hardening_env):
    client, _ = hardening_env
    for path in ("/api/health", "/health"):
        res = client.get(path)
        assert res.status_code == 200
        data = res.json()
        assert data == {"status": "ok"}
        for forbidden_key in ("database_url", "database_engine", "tables", "counts"):
            assert forbidden_key not in data


# ---------------------------------------------------------------------------
# 3. Restricción de CORS en producción vs desarrollo y global_exception_handler
# ---------------------------------------------------------------------------


def test_cors_production_restricts_vercel_and_blocks_localhost():
    origins, regex = get_cors_config(production=True)
    assert regex == r"^https://fantasy-de-leyendas.*\.vercel\.app$"
    assert all("localhost" not in o and "127.0.0.1" not in o for o in origins)

    assert is_origin_allowed("https://fantasy-de-leyendas.vercel.app", production=True)
    assert is_origin_allowed("https://fantasy-de-leyendas-preview-123.vercel.app", production=True)

    assert not is_origin_allowed("https://other-project.vercel.app", production=True)
    assert not is_origin_allowed("https://evil.com", production=True)
    assert not is_origin_allowed("http://localhost:3000", production=True)
    assert not is_origin_allowed("http://127.0.0.1:5500", production=True)


def test_cors_development_allows_localhost_and_blocks_untrusted_origins():
    assert is_origin_allowed("http://localhost:3000", production=False)
    assert is_origin_allowed("http://127.0.0.1:5500", production=False)
    assert is_origin_allowed("https://fantasy-de-leyendas.vercel.app", production=False)

    assert not is_origin_allowed("https://other-project.vercel.app", production=False)
    assert not is_origin_allowed("https://evil.com", production=False)


def test_global_exception_handler_sets_cors_only_for_allowed_origin():
    def _make_request(origin: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/boom",
            "headers": [(b"origin", origin.encode("latin-1"))],
        }
        return Request(scope)

    allowed_resp = asyncio.run(
        global_exception_handler(
            _make_request("https://fantasy-de-leyendas.vercel.app"),
            RuntimeError("boom"),
        )
    )
    assert allowed_resp.status_code == 500
    assert allowed_resp.headers.get("access-control-allow-origin") == "https://fantasy-de-leyendas.vercel.app"
    assert allowed_resp.headers.get("access-control-allow-credentials") == "true"
    assert allowed_resp.headers.get("vary") == "Origin"

    disallowed_resp = asyncio.run(
        global_exception_handler(
            _make_request("https://evil.com"),
            RuntimeError("boom"),
        )
    )
    assert disallowed_resp.status_code == 500
    assert "access-control-allow-origin" not in disallowed_resp.headers
    assert "access-control-allow-credentials" not in disallowed_resp.headers


# ---------------------------------------------------------------------------
# 4. Conteos reales en GET /api/admin/stats
# ---------------------------------------------------------------------------


def test_admin_stats_returns_real_database_counts(hardening_env):
    client, SessionLocal = hardening_env
    with SessionLocal() as db:
        admin = _create_user(db, "admin@leyendas.test", "AdminUser", rol="admin")
        user_1 = _create_user(db, "u1@leyendas.test", "Manager1")
        user_2 = _create_user(db, "u2@leyendas.test", "Manager2")

        for idx in range(1, 4):
            db.add(
                Player(
                    id=idx,
                    nombre=f"Leyenda {idx}",
                    posicion_base="DEL",
                    posicion_detalle="DEL",
                    nacionalidad="Argentina",
                    precio=Decimal("10.00"),
                    rating_ataque=90,
                    rating_creacion=85,
                    rating_tecnica=88,
                    rating_defensa=45,
                    rating_fisico=80,
                    rating_palmares=92,
                    rating_general=89,
                    media_juego=89,
                )
            )

        squad_1 = Plantilla(user_id=user_1.id, nombre="Club 1", formacion="1-2-2-1")
        squad_2 = Plantilla(user_id=user_2.id, nombre="Club 2", formacion="1-2-2-1")
        db.add_all([squad_1, squad_2])
        db.flush()

        db.add(
            Partido(
                local_user_id=user_1.id,
                visitante_user_id=user_2.id,
                plantilla_local_id=squad_1.id,
                plantilla_visitante_id=squad_2.id,
                goles_local=2,
                goles_visitante=1,
                resultado="local",
            )
        )
        db.commit()

    res = client.get("/api/admin/stats", headers=_auth_header(admin))
    assert res.status_code == 200
    assert res.json() == {
        "total_users": 3,
        "total_players": 3,
        "total_squads": 2,
        "total_matches": 1,
    }
