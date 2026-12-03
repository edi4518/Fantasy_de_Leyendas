"""
Pruebas de energía unificada en backend usando minutes_played reales de SimulationService (BE-09).
Cubre casos positivos (titular completo, titular reemplazado, suplente ingresado, suplente sin ingresar,
jugador vendido en descanso) y casos límite (clamp [0, 100], rating_fisico extremo).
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
from app.services.stamina_service import calculate_energy_change


@pytest.fixture()
def stamina_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()
    # 11 jugadores: 1..6 titulares, 7..10 suplentes, 11 vendido fuera del club
    # Físicos elegidos para que salgan DEF1(72), MC1(74), DEL1(76) y queden 90' POR, DEF2(88), MC2(88)
    specs = [
        (1, "POR_1", "POR", 80),
        (2, "DEF_1", "DEF", 72),
        (3, "DEF_2", "DEF", 88),
        (4, "MC_1", "MC", 74),
        (5, "MC_2", "MC", 88),
        (6, "DEL_1", "DEL", 76),
        (7, "SUB_1", "DEF", 80),
        (8, "SUB_2", "MC", 80),
        (9, "SUB_3", "DEL", 80),
        (10, "SUB_4", "MC", 75),
        (11, "SOLD_1", "MC", 75),
    ]
    for pid, nombre, pos, fisico in specs:
        db.add(
            Player(
                id=pid,
                nombre=nombre,
                posicion_base=pos,
                posicion_detalle=pos,
                nacionalidad="Leyenda",
                precio=12.0,
                rating_ataque=85,
                rating_creacion=85,
                rating_tecnica=85,
                rating_defensa=85,
                rating_fisico=fisico,
                rating_palmares=85,
                rating_general=88,
                media_juego=88,
            )
        )
    db.commit()
    db.close()

    matches_module._MATCH_RECORD_LIMITER.records.clear()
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
        yield TestClient(app), TestingSessionLocal
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _create_user_with_squad_and_sold(session_factory, initial_energy_map=None):
    if initial_energy_map is None:
        initial_energy_map = {}

    db = session_factory()
    try:
        user = User(
            username="Manager Stamina",
            email="stamina@test.com",
            hashed_password=hash_password("secret123"),
            nombre="Stamina",
            apellido="Test",
            team_name="Stamina FC",
            rol="manager",
            presupuesto=150.0,
            elo_rating=1000,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        pl = Plantilla(
            user_id=user.id,
            nombre="Stamina FC",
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
                energia=initial_energy_map.get(pid, 80),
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

        # Jugador 11 vendido descansando fuera del club con 40% de energía
        db.add(
            UserPlayer(
                user_id=user.id,
                player_id=11,
                precio_compra=12.0,
                energia=initial_energy_map.get(11, 40),
                en_club=False,
            )
        )
        db.commit()
        return user.id, create_access_token(user.id)
    finally:
        db.close()


# ============================================================================
# Casos positivos
# ============================================================================


def test_calculate_energy_change_formula_matches_stamina_service_js():
    # MC 90 min, fisico=80, energia=100 -> desgaste = (14*1.20)*(100/80)*(90/90) = 21.0 -> 79
    mc_full = calculate_energy_change(100, 90, role="MC", rating_fisico=80)
    assert mc_full.desgaste == 21.0
    assert mc_full.recuperacion == 0.0
    assert mc_full.energia_final == 79

    # MC 45 min, fisico=80, energia=100 -> desgaste = 10.5 -> 90 (round(89.5) = 90)
    mc_half = calculate_energy_change(100, 45, role="MC", rating_fisico=80)
    assert mc_half.desgaste == 10.5
    assert mc_half.energia_final > mc_full.energia_final

    # POR 90 min, fisico=80, energia=100 -> desgaste = (14*0.35)*(100/80) = 6.1 -> 94
    por_full = calculate_energy_change(100, 90, role="POR", rating_fisico=80)
    assert por_full.desgaste == 6.1
    assert por_full.energia_final == 94

    # Suplente sin jugar (0 min), fisico=75, energia=50 -> recuperacion = 35.0 -> 85
    bench_rest = calculate_energy_change(50, 0, role="MC", rating_fisico=75)
    assert bench_rest.desgaste == 0.0
    assert bench_rest.recuperacion == 35.0
    assert bench_rest.energia_final == 85


def test_record_match_updates_energy_proportionally_using_real_minutes_and_substitutions(stamina_env):
    client, session_factory = stamina_env
    # SUB_4 (id=10) empieza con 60% para verificar recuperación (0 min),
    # mientras titulares y SUB_1..3 empiezan con 80% (>= 70 para poder ingresar)
    user_id, token = _create_user_with_squad_and_sold(
        session_factory,
        initial_energy_map={10: 60, 11: 40},
    )

    resp = client.post(
        "/api/matches/record",
        json={},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "stamina-real-1"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    energies_by_pid = {item["player_id"]: item for item in data["player_energies"]}
    assert len(energies_by_pid) == 10

    # Titular completo MC_2 (id=5, 90') pierde más energía que suplente ingresado SUB_2 (id=8, 23')
    assert energies_by_pid[5]["minutes_played"] == 90
    assert energies_by_pid[4]["minutes_played"] == 67  # MC_1 reemplazado al 67'
    assert energies_by_pid[8]["minutes_played"] == 23  # SUB_2 ingresó al 67'
    assert energies_by_pid[10]["minutes_played"] == 0  # SUB_4 no ingresó

    assert energies_by_pid[5]["energia_final"] < 80
    assert energies_by_pid[4]["energia_final"] < 80
    assert energies_by_pid[8]["energia_final"] < 80
    # Suplente que ingresó (23') pierde menos energía que titular que jugó 90'
    assert energies_by_pid[8]["energia_final"] > energies_by_pid[5]["energia_final"]
    # Suplente sin ingresar (SUB_4, 0', fisico=75) recupera +35: 60 -> 95
    assert energies_by_pid[10]["energia_final"] == 95

    # Verificar persistencia real en BD (incluyendo jugador vendido id=11: 40 + 35 = 75)
    db = session_factory()
    try:
        ups = {
            up.player_id: up
            for up in db.query(UserPlayer).filter(UserPlayer.user_id == user_id).all()
        }
        for pid, item in energies_by_pid.items():
            assert ups[pid].energia == item["energia_final"]
            assert 0 <= ups[pid].energia <= 100
        assert ups[11].energia == 75
    finally:
        db.close()


# ============================================================================
# Casos negativos y límites
# ============================================================================


def test_energy_clamped_strictly_between_0_and_100():
    # Límite inferior: energía 5 con desgaste alto -> 0 (nunca negativa)
    floor_res = calculate_energy_change(5, 90, role="MC", rating_fisico=50)
    assert floor_res.energia_final == 0

    # Límite superior: energía 95 con descanso 0' -> 100 (nunca > 100)
    ceil_res = calculate_energy_change(95, 0, role="DEF", rating_fisico=90)
    assert ceil_res.energia_final == 100

    # rating_fisico extremo (0 o negativo) no produce división por cero
    zero_fis = calculate_energy_change(80, 90, role="MC", rating_fisico=0)
    assert 0 <= zero_fis.energia_final <= 100
