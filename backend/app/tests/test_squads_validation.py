"""
Pruebas de validación estricta de plantilla (10 jugadores: 6 titulares + 4 suplentes),
tope salarial de 150.00M con Decimal, formaciones oficiales y concurrencia (BE-07).
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.player import Player
from app.models.squad import Plantilla, PlantillaJugador
from app.models.user import User


@pytest.fixture()
def validation_env():
    """Catálogo controlado de 13 jugadores para probar límites exactos de 150.00M y 150.01M."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    # Jugadores 1..10: 10 * 15.00 = 150.00M exactos
    # Jugador 11: 15.01M (reemplazar uno de 15.00 por 11 da 150.01M)
    # Jugador 12: 10.00M (reemplazar uno de 15.00 por 12 da 145.00M)
    # Jugador 13: 10.00M (para set alterno en concurrencia)
    prices = {
        1: 15.00, 2: 15.00, 3: 15.00, 4: 15.00, 5: 15.00,
        6: 15.00, 7: 15.00, 8: 15.00, 9: 15.00, 10: 15.00,
        11: 15.01,
        12: 10.00,
        13: 10.00,
    }
    roles = ["POR", "DEF", "DEF", "MC", "MC", "DEL", "POR", "DEF", "MC", "DEL", "DEL", "MC", "DEF"]
    for pid in range(1, 14):
        db.add(
            Player(
                id=pid,
                nombre=f"Leyenda {pid}",
                posicion_base=roles[pid - 1],
                posicion_detalle=roles[pid - 1],
                nacionalidad="Leyenda",
                precio=prices[pid],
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


def _create_manager(session_factory, email: str = "manager@test.com"):
    db = session_factory()
    try:
        user = User(
            username="Manager Test",
            email=email,
            hashed_password=hash_password("secret123"),
            nombre="Manager",
            apellido="Test",
            team_name="Leyendas FC",
            rol="manager",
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


def test_save_valid_6_plus_4_squad_under_budget_and_exact_150m(validation_env):
    client, session_factory = validation_env
    user_id, token = _create_manager(session_factory)
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Costo < 150M (9 * 15.00 + 10.00 = 145.00M)
    under_ids = [1, 2, 3, 4, 5, 6, 7, 8, 9, 12]
    resp_under = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": pid} for pid in under_ids]},
        headers=headers,
    )
    assert resp_under.status_code == 200, resp_under.text
    assert resp_under.json()["squad"]["costo_total"] == 145.0
    assert resp_under.json()["squad"]["presupuesto_disponible"] == 5.0

    # 2. Costo exacto 150.00M (10 * 15.00) con un segundo mánager (sin violar cooldown de 24h tras compra)
    user_exact_id, token_exact = _create_manager(session_factory, email="exact150@leyendas.test")
    headers_exact = {"Authorization": f"Bearer {token_exact}"}
    exact_ids = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    resp_exact = client.post(
        "/api/squads/save",
        json={"formation": "1-3-1-1", "players": [{"id": pid} for pid in exact_ids]},
        headers=headers_exact,
    )
    assert resp_exact.status_code == 200, resp_exact.text
    assert resp_exact.json()["squad"]["costo_total"] == 150.0
    assert resp_exact.json()["squad"]["presupuesto_disponible"] == 0.0

    db = session_factory()
    try:
        user = db.query(User).filter(User.id == user_exact_id).first()
        assert user.presupuesto == 0.0
        pl = db.query(Plantilla).filter(Plantilla.user_id == user_exact_id).first()
        pjs = db.query(PlantillaJugador).filter(PlantillaJugador.plantilla_id == pl.id).all()
        assert len(pjs) == 10
        assert sum(1 for pj in pjs if pj.es_titular) == 6
        assert sum(1 for pj in pjs if not pj.es_titular) == 4
    finally:
        db.close()


# ============================================================================
# Casos negativos y límites
# ============================================================================


def test_rejects_9_players_11_players_and_null_slots(validation_env):
    client, session_factory = validation_env
    _, token = _create_manager(session_factory)
    headers = {"Authorization": f"Bearer {token}"}

    # 9 jugadores -> 400
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in range(1, 10)]},
        headers=headers,
    ).status_code == 400

    # 11 jugadores -> 400
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in range(1, 12)]},
        headers=headers,
    ).status_code == 400

    # 10 slots con un null -> 400
    with_null = [{"id": i} for i in range(1, 10)] + [None]
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": with_null},
        headers=headers,
    ).status_code == 400


def test_rejects_7_starters_3_reserves_duplicates_nonexistent_and_invalid_formation(validation_env):
    client, session_factory = validation_env
    _, token = _create_manager(session_factory)
    headers = {"Authorization": f"Bearer {token}"}

    # 7 titulares + 3 suplentes -> 400
    seven_three = [{"id": i, "es_titular": (i <= 7)} for i in range(1, 11)]
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": seven_three},
        headers=headers,
    ).status_code == 400

    # Jugador repetido (id=1 duplicado) -> 400
    duplicated = [{"id": 1}, {"id": 1}] + [{"id": i} for i in range(3, 11)]
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": duplicated},
        headers=headers,
    ).status_code == 400

    # Jugador inexistente (id=999) -> 400
    nonexistent = [{"id": i} for i in range(1, 10)] + [{"id": 999}]
    assert client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": nonexistent},
        headers=headers,
    ).status_code == 400

    # Formación inválida -> 400
    assert client.post(
        "/api/squads/save",
        json={"formation": "4-4-2", "players": [{"id": i} for i in range(1, 11)]},
        headers=headers,
    ).status_code == 400


def test_rejects_150_01m_and_ignores_client_manipulated_prices(validation_env):
    client, session_factory = validation_env
    _, token = _create_manager(session_factory)
    headers = {"Authorization": f"Bearer {token}"}

    # 9 * 15.00 + 15.01 = 150.01M en BD, aunque el cliente mande precio=1.0
    over_budget_payload = [
        {"id": pid, "precio": 1.0, "price": 1.0}
        for pid in [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]
    ]
    resp = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": over_budget_payload},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "150.00M" in resp.json()["detail"]


def test_concurrent_saves_never_exceed_150m_or_corrupt_squad(tmp_path):
    """Usa SQLite en archivo temporal para conexiones independientes por hilo en el test concurrente."""
    db_file = tmp_path / "concurrent_squads.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    prices = {
        1: 15.00, 2: 15.00, 3: 15.00, 4: 15.00, 5: 15.00,
        6: 15.00, 7: 15.00, 8: 15.00, 9: 15.00, 10: 15.00,
        11: 15.01,
        12: 10.00,
        13: 10.00,
    }
    roles = ["POR", "DEF", "DEF", "MC", "MC", "DEL", "POR", "DEF", "MC", "DEL", "DEL", "MC", "DEF"]
    for pid in range(1, 14):
        db.add(
            Player(
                id=pid,
                nombre=f"Leyenda {pid}",
                posicion_base=roles[pid - 1],
                posicion_detalle=roles[pid - 1],
                nacionalidad="Leyenda",
                precio=prices[pid],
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
        client = TestClient(app)
        user_id, token = _create_manager(TestingSessionLocal)
        headers = {"Authorization": f"Bearer {token}"}

        # Tres peticiones concurrentes del mismo mánager:
        # - A: válida 145.00M (jugadores 1..9 + 12, formación 1-2-2-1)
        # - B: excede presupuesto 150.01M (jugadores 1..9 + 11) -> debe rechazarse 400
        # - C: válida 145.00M (mismos 10 jugadores 1..9 + 12 con cambio de formación 1-2-1-2)
        payloads = [
            {"formation": "1-2-2-1", "players": [{"id": pid} for pid in [1, 2, 3, 4, 5, 6, 7, 8, 9, 12]]},
            {"formation": "1-2-2-1", "players": [{"id": pid} for pid in [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]]},
            {"formation": "1-2-1-2", "players": [{"id": pid} for pid in [1, 2, 3, 4, 5, 6, 7, 8, 9, 12]]},
        ]

        def _call(body):
            return client.post("/api/squads/save", json=body, headers=headers)

        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(_call, payloads))

        status_codes = [r.status_code for r in results]
        assert status_codes[1] == 400
        assert status_codes[0] == 200
        assert status_codes[2] == 200

        # Estado final en BD consistente: exactamente 10 jugadores (6+4), costo <= 150 y presupuesto >= 0
        check_db = TestingSessionLocal()
        try:
            user = check_db.query(User).filter(User.id == user_id).first()
            assert 0.0 <= user.presupuesto <= 150.0
            pl = check_db.query(Plantilla).filter(Plantilla.user_id == user_id).first()
            assert pl is not None
            assert pl.costo_total <= 150.0
            pjs = check_db.query(PlantillaJugador).filter(PlantillaJugador.plantilla_id == pl.id).all()
            assert len(pjs) == 10
            assert sum(1 for pj in pjs if pj.es_titular) == 6
            assert sum(1 for pj in pjs if not pj.es_titular) == 4
        finally:
            check_db.close()
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        engine.dispose()
