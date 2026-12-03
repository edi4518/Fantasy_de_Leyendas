"""
Pruebas de centralización de cálculo ELO, piso mínimo y leaderboard (BE-10).
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import matches as matches_module
from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.player import Player
from app.models.squad import Plantilla, PlantillaJugador, UserPlayer
from app.models.user import User
from app.services.ranking_service import (
    DEFAULT_ELO,
    ELO_DELTA_DRAW,
    ELO_DELTA_LOSS,
    ELO_DELTA_WIN,
    MIN_ELO,
    calculate_match_elo,
    compute_rank_movement,
    invalidate_leaderboard_cache,
)


def _fake_sim(home_score: int, away_score: int):
    return {
        "match_id": 9001,
        "status": "FINAL",
        "home_team": {"name": "Club A", "score": home_score, "formation": "1-2-2-1", "formation_name": "1-2-2-1"},
        "away_team": {"name": "Club B", "score": away_score, "formation": "1-2-2-1", "formation_name": "1-2-2-1"},
        "stats": {
            "possession": {"home": 50, "away": 50, "label": "Posesión"},
            "shots": {"home": 5, "away": 5, "label": "Tiros a Puerta"},
            "fouls": {"home": 2, "away": 2, "label": "Faltas"},
        },
        "events": [],
        "cycle_snapshots": [],
        "lineups": {"home": [], "away": []},
    }


@pytest.fixture()
def ranking_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    roles = ["POR", "DEF", "DEF", "MC", "MC", "DEL", "POR", "DEF", "MC", "DEL"]
    for idx, role in enumerate(roles, start=1):
        db.add(
            Player(
                id=idx,
                nombre=f"Leyenda {idx}",
                posicion_base=role,
                posicion_detalle=role,
                nacionalidad="Leyenda",
                precio=12.0,
                rating_ataque=85,
                rating_creacion=85,
                rating_tecnica=85,
                rating_defensa=85,
                rating_fisico=85,
                rating_palmares=85,
                rating_general=88,
                media_juego=88,
            )
        )
    db.commit()
    db.close()

    matches_module._MATCH_RECORD_LIMITER.records.clear()
    matches_module._checked_match_binds.clear()
    invalidate_leaderboard_cache()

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
        invalidate_leaderboard_cache()
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _create_manager(session_factory, email: str, team_name: str, elo: int = DEFAULT_ELO):
    db = session_factory()
    try:
        user = User(
            username=team_name,
            email=email,
            hashed_password=hash_password("secret123"),
            nombre="Test",
            apellido="Manager",
            team_name=team_name,
            rol="manager",
            presupuesto=150.0,
            elo_rating=elo,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        pl = Plantilla(
            user_id=user.id,
            nombre=team_name,
            formacion="1-2-2-1",
            costo_total=120.0,
            es_activa=True,
        )
        db.add(pl)
        db.flush()

        for idx in range(10):
            pid = idx + 1
            up = UserPlayer(
                user_id=user.id,
                player_id=pid,
                precio_compra=12.0,
                energia=100,
                en_club=True,
            )
            db.add(up)
            db.flush()
            db.add(
                PlantillaJugador(
                    plantilla_id=pl.id,
                    user_player_id=up.id,
                    player_id=pid,
                    es_titular=(idx < 6),
                    posicion_cancha=f"SLOT_{idx}",
                    orden=idx + 1,
                )
            )
        db.commit()
        return user.id, create_access_token(user.id)
    finally:
        db.close()


# ============================================================================
# Casos positivos
# ============================================================================


def test_calculate_match_elo_win_draw_loss():
    win = calculate_match_elo(1000, 2, 1)
    assert win.resultado_enum == "local"
    assert win.resultado_label == "VICTORIA"
    assert win.variacion_elo == ELO_DELTA_WIN == 25
    assert win.nuevo_elo == 1025

    draw = calculate_match_elo(1000, 1, 1)
    assert draw.resultado_enum == "empate"
    assert draw.resultado_label == "EMPATE"
    assert draw.variacion_elo == ELO_DELTA_DRAW == 5
    assert draw.nuevo_elo == 1005

    loss = calculate_match_elo(1000, 0, 2)
    assert loss.resultado_enum == "visitante"
    assert loss.resultado_label == "DERROTA"
    assert loss.variacion_elo == ELO_DELTA_LOSS == -15
    assert loss.nuevo_elo == 985

    assert compute_rank_movement(2, 1) == "up"
    assert compute_rank_movement(1, 3) == "down"
    assert compute_rank_movement(1, 1) == "same"
    assert compute_rank_movement(None, 1) == "same"


def test_record_match_updates_elo_and_refreshes_leaderboard_without_touching_rival(ranking_env, monkeypatch):
    client, session_factory = ranking_env
    user_a_id, token_a = _create_manager(session_factory, "a@test.com", "Club A", elo=1000)
    user_b_id, _ = _create_manager(session_factory, "b@test.com", "Club B", elo=1000)
    headers_a = {"Authorization": f"Bearer {token_a}"}

    # Calentar caché del leaderboard antes del partido
    initial_lb = client.get("/api/ranking/leaderboard")
    assert initial_lb.status_code == 200
    assert initial_lb.json()["count"] == 2

    # 1. Victoria (2-0): A pasa a 1025, B queda en 1000
    monkeypatch.setattr(matches_module.simulation_service, "simulate", lambda h, a: _fake_sim(2, 0))
    r_win = client.post("/api/matches/record", json={"rival_user_id": user_b_id}, headers=headers_a)
    assert r_win.status_code == 200
    assert r_win.json()["nuevo_elo"] == 1025
    assert r_win.json()["variacion_elo"] == 25

    lb_after_win = client.get("/api/ranking/leaderboard").json()["leaderboard"]
    assert lb_after_win[0]["user_id"] == user_a_id
    assert lb_after_win[0]["elo_rating"] == 1025
    assert lb_after_win[0]["victorias"] == 1
    assert lb_after_win[1]["user_id"] == user_b_id
    assert lb_after_win[1]["elo_rating"] == 1000
    assert lb_after_win[1]["partidos_jugados"] == 0

    # 2. Empate (1-1): A pasa a 1030
    matches_module._MATCH_RECORD_LIMITER.records.clear()
    monkeypatch.setattr(matches_module.simulation_service, "simulate", lambda h, a: _fake_sim(1, 1))
    r_draw = client.post("/api/matches/record", json={"rival_user_id": user_b_id}, headers=headers_a)
    assert r_draw.status_code == 200
    assert r_draw.json()["nuevo_elo"] == 1030

    # 3. Derrota (0-1): A pasa a 1015
    matches_module._MATCH_RECORD_LIMITER.records.clear()
    monkeypatch.setattr(matches_module.simulation_service, "simulate", lambda h, a: _fake_sim(0, 1))
    r_loss = client.post("/api/matches/record", json={"rival_user_id": user_b_id}, headers=headers_a)
    assert r_loss.status_code == 200
    assert r_loss.json()["nuevo_elo"] == 1015

    lb_final = client.get("/api/ranking/leaderboard").json()["leaderboard"]
    assert lb_final[0]["user_id"] == user_a_id
    assert lb_final[0]["elo_rating"] == 1015
    assert lb_final[0]["partidos_jugados"] == 3
    assert lb_final[1]["elo_rating"] == 1000


# ============================================================================
# Casos negativos y límites
# ============================================================================


def test_elo_floor_never_drops_below_zero(ranking_env, monkeypatch):
    client, session_factory = ranking_env
    user_low_id, token_low = _create_manager(session_factory, "low@test.com", "Club Low", elo=10)

    # Unitario
    assert calculate_match_elo(10, 0, 3).nuevo_elo == MIN_ELO == 0
    assert calculate_match_elo(0, 0, 1).nuevo_elo == MIN_ELO == 0
    assert calculate_match_elo(None, 1, 0).nuevo_elo == DEFAULT_ELO + ELO_DELTA_WIN

    # Integración end-to-end: perder desde 10 ELO queda en 0 (nunca -5)
    monkeypatch.setattr(matches_module.simulation_service, "simulate", lambda h, a: _fake_sim(0, 3))
    resp = client.post(
        "/api/matches/record",
        json={},
        headers={"Authorization": f"Bearer {token_low}"},
    )
    assert resp.status_code == 200
    assert resp.json()["nuevo_elo"] == 0

    db = session_factory()
    try:
        u = db.query(User).filter(User.id == user_low_id).first()
        assert u.elo_rating == 0
    finally:
        db.close()
