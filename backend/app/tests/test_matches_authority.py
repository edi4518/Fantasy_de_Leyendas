"""
Pruebas de autoridad servidor, validación de rival, idempotencia y transacción atómica en partidos (BE-04, BE-05, BE-06).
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
from app.models.match import EventoPartido, Partido
from app.models.player import Player
from app.models.squad import Plantilla, PlantillaJugador, UserPlayer
from app.models.user import User


def _seed_players(db):
    specs = [
        (1, "Lev Yashin", "POR", "Arquero", 12.0),
        (2, "Franz Beckenbauer", "DEF", "Líbero", 15.0),
        (3, "Paolo Maldini", "DEF", "Lateral", 14.0),
        (4, "Diego Maradona", "MC", "Enganche", 18.0),
        (5, "Zinedine Zidane", "MC", "Interior", 16.0),
        (6, "Pelé", "DEL", "Delantero", 19.0),
        (7, "Gianluigi Buffon", "POR", "Arquero", 10.0),
        (8, "Franco Baresi", "DEF", "Central", 11.0),
        (9, "Xavi Hernández", "MC", "Organizador", 12.0),
        (10, "Johan Cruyff", "DEL", "Segundo Delantero", 13.0),
    ]
    for pid, nombre, pos, det, precio in specs:
        db.add(
            Player(
                id=pid,
                nombre=nombre,
                posicion_base=pos,
                posicion_detalle=det,
                nacionalidad="Leyenda",
                precio=precio,
                rating_ataque=85,
                rating_creacion=85,
                rating_tecnica=85,
                rating_defensa=85,
                rating_fisico=85,
                rating_palmares=85,
                rating_general=90,
                media_juego=90,
            )
        )
    db.commit()


def _create_user_with_squad(session_factory, email: str, team_name: str, with_squad: bool = True, initial_energy: int = 80):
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
            elo_rating=1000,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        plantilla_id = None
        if with_squad:
            pl = Plantilla(
                user_id=user.id,
                nombre=team_name,
                formacion="1-2-2-1",
                costo_total=140.0,
                es_activa=True,
            )
            db.add(pl)
            db.flush()
            plantilla_id = pl.id

            for idx in range(10):
                pid = idx + 1
                up = UserPlayer(
                    user_id=user.id,
                    player_id=pid,
                    precio_compra=10.0,
                    energia=initial_energy,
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

        return user.id, plantilla_id, create_access_token(user.id)
    finally:
        db.close()


def _fake_sim_result(home_score: int, away_score: int):
    return {
        "match_id": 4242,
        "status": "FINAL",
        "home_team": {"name": "Club A", "score": home_score, "formation": "1-2-2-1", "formation_name": "1-2-2-1"},
        "away_team": {"name": "Club B", "score": away_score, "formation": "1-2-2-1", "formation_name": "1-2-2-1"},
        "stats": {
            "possession": {"home": 54, "away": 46, "label": "Posesión"},
            "shots": {"home": 7, "away": 5, "label": "Tiros a Puerta"},
            "fouls": {"home": 2, "away": 3, "label": "Faltas"},
        },
        "events": [
            {"minute": 0, "isPeriodBreak": True, "label": "INICIO DEL PARTIDO"},
            {"minute": 22, "side": "home", "type": "goal", "player": "Pelé", "detail": "(Gol)"},
            {"minute": 60, "side": "away", "type": "save", "player": "Lev Yashin", "detail": "(Atajada Clave)"},
            {"minute": 90, "isPeriodBreak": True, "label": "FIN DEL PARTIDO"},
        ],
        "cycle_snapshots": [],
        "lineups": {"home": [], "away": []},
    }


@pytest.fixture()
def matches_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    _seed_players(db)
    db.close()

    matches_module._MATCH_RECORD_LIMITER.records.clear()
    matches_module._MATCH_SIMULATE_LIMITER.records.clear()
    matches_module._checked_match_binds.clear()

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


# ============================================================================
# Casos positivos (BE-04, BE-05, BE-06)
# ============================================================================


def test_record_match_server_authoritative_updates_only_authenticated_user_not_rival(matches_env, monkeypatch):
    client, session_factory = matches_env
    user_a_id, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True, initial_energy=80)
    user_b_id, pl_b_id, _ = _create_user_with_squad(session_factory, "b@test.com", "Club B", with_squad=True, initial_energy=80)

    monkeypatch.setattr(
        matches_module.simulation_service,
        "simulate",
        lambda home, away: _fake_sim_result(home_score=2, away_score=0),
    )

    resp = client.post(
        "/api/matches/record",
        json={"rival_user_id": user_b_id},
        headers={"Authorization": f"Bearer {token_a}", "Idempotency-Key": "match-pos-1"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "recorded"
    assert data["idempotent_replay"] is False
    assert data["goles_local"] == 2
    assert data["goles_visitante"] == 0
    assert data["resultado"] == "VICTORIA"
    assert data["variacion_elo"] == 25
    assert data["nuevo_elo"] == 1025
    assert data["visitante_user_id"] == user_b_id
    assert data["plantilla_visitante_id"] == pl_b_id

    # Verificar en BD: A actualizado (ELO, récord, energía titulares -15 y suplentes +25), B SIN tocar
    db = session_factory()
    try:
        user_a = db.query(User).filter(User.id == user_a_id).first()
        user_b = db.query(User).filter(User.id == user_b_id).first()
        assert user_a.elo_rating == 1025
        assert user_a.partidos_jugados == 1
        assert user_a.victorias == 1

        # Rival B no debe ver alterado su ELO ni su récord
        assert user_b.elo_rating == 1000
        assert user_b.partidos_jugados == 0
        assert user_b.derrotas == 0

        # Energía de A calculada con fórmula unificada BE-09 desde slots/minutos en BD
        # (POR fisico=85 90' -> -5.8 => 74; DEL fisico=85 90' -> -18.1 => 62; suplente 0' -> +39.7 => 100)
        ups_a = {
            up.player_id: up
            for up in db.query(UserPlayer).filter(UserPlayer.user_id == user_a_id).all()
        }
        assert ups_a[1].energia == 74
        assert ups_a[6].energia == 62
        assert ups_a[6].goles_club == 1 # Pelé metió gol en simulación server-side
        assert ups_a[7].energia == 100
        assert len(data["player_energies"]) == 10
    finally:
        db.close()


def test_simulate_match_uses_db_squads_and_requires_auth(matches_env):
    client, session_factory = matches_env
    _, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True)
    user_b_id, _, _ = _create_user_with_squad(session_factory, "b@test.com", "Club B", with_squad=True)

    assert client.post("/api/matches/simulate", json={}).status_code == 401

    resp = client.post(
        "/api/matches/simulate",
        json={"rival_user_id": user_b_id},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["home_team"]["name"] == "Club A"
    assert body["away_team"]["name"] == "Club B"


# ============================================================================
# Casos negativos (BE-04, BE-05, BE-06)
# ============================================================================


def test_client_tampered_score_events_and_stats_are_ignored(matches_env, monkeypatch):
    client, session_factory = matches_env
    user_a_id, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True)

    # El servidor simula derrota 0-3 aunque el cliente mande 20-0 y stats falsas
    monkeypatch.setattr(
        matches_module.simulation_service,
        "simulate",
        lambda home, away: _fake_sim_result(home_score=0, away_score=3),
    )

    forged_payload = {
        "home_score": 20,
        "away_score": 0,
        "events": [{"minute": 1, "side": "home", "type": "goal", "player": "Pelé"}],
        "mvp": {"name": "Fake MVP", "matchRating": 10.0},
        "player_stats": {"Pelé": {"matchesPlayed": 99, "goals": 999, "mvpAwards": 50}},
    }
    resp = client.post(
        "/api/matches/record",
        json=forged_payload,
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["goles_local"] == 0
    assert data["goles_visitante"] == 3
    assert data["resultado"] == "DERROTA"
    assert data["variacion_elo"] == -15
    assert data["nuevo_elo"] == 985

    db = session_factory()
    try:
        pele_up = db.query(UserPlayer).filter(UserPlayer.user_id == user_a_id, UserPlayer.player_id == 6).first()
        assert pele_up.goles_club != 999
        assert pele_up.partidos_club == 1
    finally:
        db.close()


def test_unauthenticated_and_cross_user_access_rejected(matches_env):
    client, session_factory = matches_env
    _, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True)
    user_b_id, _, _ = _create_user_with_squad(session_factory, "b@test.com", "Club B", with_squad=True)

    # Sin JWT -> 401
    assert client.post("/api/matches/record", json={}).status_code == 401
    assert client.get("/api/matches/history").status_code == 401
    assert client.get("/api/matches/opponents").status_code == 401

    # Con JWT de A pero intentando operar con user_id=B -> 403
    headers_a = {"Authorization": f"Bearer {token_a}"}
    assert client.post("/api/matches/record", json={"user_id": user_b_id}, headers=headers_a).status_code == 403
    assert client.get(f"/api/matches/history?user_id={user_b_id}", headers=headers_a).status_code == 403
    assert client.get(f"/api/matches/opponents?user_id={user_b_id}", headers=headers_a).status_code == 403


def test_invalid_rivals_rejected_self_nonexistent_or_no_squad(matches_env):
    client, session_factory = matches_env
    user_a_id, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True)
    user_c_id, _, _ = _create_user_with_squad(session_factory, "c@test.com", "Club C", with_squad=False)
    headers_a = {"Authorization": f"Bearer {token_a}"}

    # Auto-partido -> 400
    assert client.post("/api/matches/record", json={"rival_user_id": user_a_id}, headers=headers_a).status_code == 400

    # Rival inexistente -> 404
    matches_module._MATCH_RECORD_LIMITER.records.clear()
    assert client.post("/api/matches/record", json={"rival_user_id": 99999}, headers=headers_a).status_code == 404

    # Rival sin plantilla activa -> 400
    matches_module._MATCH_RECORD_LIMITER.records.clear()
    assert client.post("/api/matches/record", json={"rival_user_id": user_c_id}, headers=headers_a).status_code == 400


# ============================================================================
# Casos límite: Idempotencia y Rollback atómico (BE-06)
# ============================================================================


def test_idempotent_retry_does_not_duplicate_match_or_reapply_elo_and_energy(matches_env, monkeypatch):
    client, session_factory = matches_env
    user_a_id, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True, initial_energy=90)
    headers_a = {"Authorization": f"Bearer {token_a}", "Idempotency-Key": "idem-retry-001"}

    sim_calls = {"count": 0}

    def _counting_sim(home, away):
        sim_calls["count"] += 1
        return _fake_sim_result(home_score=3, away_score=1)

    monkeypatch.setattr(matches_module.simulation_service, "simulate", _counting_sim)

    first = client.post("/api/matches/record", json={}, headers=headers_a)
    assert first.status_code == 200
    first_data = first.json()
    assert first_data["idempotent_replay"] is False
    assert first_data["nuevo_elo"] == 1025

    # Reintento inmediato (dentro de la ventana del rate limiter!) con la misma Idempotency-Key
    second = client.post("/api/matches/record", json={}, headers=headers_a)
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["idempotent_replay"] is True
    assert second_data["partido_id"] == first_data["partido_id"]
    assert second_data["nuevo_elo"] == 1025
    assert sim_calls["count"] == 1

    # Verificar en BD que solo hay 1 partido y ELO/energía se aplicaron una sola vez
    db = session_factory()
    try:
        assert db.query(Partido).filter(Partido.local_user_id == user_a_id).count() == 1
        user_a = db.query(User).filter(User.id == user_a_id).first()
        assert user_a.elo_rating == 1025
        assert user_a.partidos_jugados == 1
        starter_up = db.query(UserPlayer).filter(UserPlayer.user_id == user_a_id, UserPlayer.player_id == 1).first()
        assert starter_up.energia == 84  # POR fisico=85 90': 90 - 5.8 = 84 (una sola vez, no 78)
    finally:
        db.close()


def test_mid_transaction_failure_rolls_back_all_changes_atomically(matches_env, monkeypatch):
    client, session_factory = matches_env
    user_a_id, _, token_a = _create_user_with_squad(session_factory, "a@test.com", "Club A", with_squad=True, initial_energy=100)
    headers_a = {"Authorization": f"Bearer {token_a}", "Idempotency-Key": "idem-rollback-1"}

    monkeypatch.setattr(
        matches_module.simulation_service,
        "simulate",
        lambda home, away: _fake_sim_result(home_score=2, away_score=1),
    )

    # Simular fallo justo al intentar persistir EventoPartido (después de flush de Partido)
    def _boom_event(*args, **kwargs):
        raise RuntimeError("Simulated DB write failure mid-transaction")

    monkeypatch.setattr(matches_module, "EventoPartido", _boom_event)

    resp = client.post("/api/matches/record", json={}, headers=headers_a)
    assert resp.status_code == 500
    assert "Simulated DB write failure" not in resp.text

    # Verificar rollback completo: 0 partidos, 0 eventos, ELO intacto (1000), energía intacta (100)
    db = session_factory()
    try:
        assert db.query(Partido).filter(Partido.local_user_id == user_a_id).count() == 0
        assert db.query(EventoPartido).count() == 0
        user_a = db.query(User).filter(User.id == user_a_id).first()
        assert user_a.elo_rating == 1000
        assert user_a.partidos_jugados == 0
        starter_up = db.query(UserPlayer).filter(UserPlayer.user_id == user_a_id, UserPlayer.player_id == 1).first()
        assert starter_up.energia == 100
    finally:
        db.close()
