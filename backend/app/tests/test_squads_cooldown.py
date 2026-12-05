"""
Pruebas de cooldown de 24 horas en plantillas (/api/squads/save y /api/squads/my-squad).
Verifica compatibilidad con fechas naive UTC (MySQL/TiDB Cloud) y aware UTC.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes.squads import (
    COOLDOWN_SECONDS,
    _format_cooldown_duration,
    _get_cooldown_remaining_seconds,
)
from app.core.database import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.player import Player
from app.models.squad import UserPlayer
from app.models.user import User


@pytest.fixture()
def cooldown_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, expire_on_commit=False, bind=engine
    )
    Base.metadata.create_all(bind=engine)

    with TestingSessionLocal() as db:
        roles = ["POR", "DEF", "DEF", "MC", "MC", "DEL", "POR", "DEF", "MC", "DEL", "POR", "DEL"]
        for idx, role in enumerate(roles, start=1):
            db.add(
                Player(
                    id=idx,
                    nombre=f"Leyenda {idx}",
                    posicion_base=role,
                    posicion_detalle=role,
                    nacionalidad="Leyenda",
                    precio=Decimal("10.00"),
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
        user = User(
            email="cooldown@leyendas.test",
            username="CooldownMgr",
            hashed_password=hash_password("Secret123!"),
            nombre="Cooldown",
            apellido="Manager",
            team_name="Club Cooldown",
            rol="manager",
            presupuesto=Decimal("150.00"),
            elo_rating=1000,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        user_id = user.id

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(app) as client:
            token = create_access_token(user_id)
            headers = {"Authorization": f"Bearer {token}"}
            yield client, TestingSessionLocal, user_id, headers
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_cooldown_remaining_handles_naive_and_aware_utc_datetimes():
    # Naive UTC (como devuelve TiDB Cloud / MySQL en columnas DATETIME)
    naive_sold = (datetime.now(timezone.utc) - timedelta(hours=1, minutes=30)).replace(tzinfo=None)
    rem_naive = _get_cooldown_remaining_seconds(naive_sold)
    assert (22 * 3600 + 25 * 60) <= rem_naive <= (22 * 3600 + 31 * 60)

    # Aware UTC
    aware_sold = datetime.now(timezone.utc) - timedelta(hours=23, minutes=45)
    rem_aware = _get_cooldown_remaining_seconds(aware_sold)
    assert 14 * 60 <= rem_aware <= 16 * 60
    assert _format_cooldown_duration(rem_aware) in ("15m", "16m")

    # Expirado (> 24 hs)
    expired = (datetime.now(timezone.utc) - timedelta(hours=25)).replace(tzinfo=None)
    assert _get_cooldown_remaining_seconds(expired) == 0
    assert _get_cooldown_remaining_seconds(None) == 0


def test_purchase_and_sale_24h_cooldowns_block_with_400_and_unlock_after_24h(cooldown_env):
    client, SessionLocal, user_id, headers = cooldown_env

    # 1. Guardar plantilla inicial 1..10 (fecha_compra = ahora UTC)
    r1 = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in range(1, 11)]},
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["cooldowns"] == {}
    first_player = r1.json()["squad"]["players"][0]
    assert first_player["fecha_compra"] is not None
    assert first_player["venta_bloqueada"] is True
    assert first_player["venta_segundos_restantes"] > 0

    # 2. Intentar vender/reemplazar jugador 10 antes de 24 hs desde su compra -> 400 Bad Request
    r_block_sell = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]]},
        headers=headers,
    )
    assert r_block_sell.status_code == 400
    sell_detail = r_block_sell.json()["detail"]
    assert "Leyenda 10" in sell_detail
    assert "24 hs" in sell_detail

    # 3. Simular que pasaron 25 hs desde la compra de jugador 10 (naive UTC como TiDB Cloud)
    with SessionLocal() as db:
        up10 = db.query(UserPlayer).filter(UserPlayer.user_id == user_id, UserPlayer.player_id == 10).first()
        assert up10 is not None
        up10.adquirido_en = (datetime.now(timezone.utc) - timedelta(hours=25)).replace(tzinfo=None)
        db.commit()

    # 4. Ahora sí permite vender/reemplazar jugador 10 por jugador 11 (200 OK) y activa cooldown de recompra
    r2 = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 11]]},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    cd_map = r2.json()["cooldowns"]
    assert "10" in cd_map
    assert 0 < cd_map["10"]["segundos_restantes"] <= COOLDOWN_SECONDS
    assert cd_map["10"]["tiempo_restante"]

    # 5. GET /api/squads/my-squad devuelve el cooldown activo de recompra para jugador 10
    r_my = client.get("/api/squads/my-squad", headers=headers)
    assert r_my.status_code == 200
    assert "10" in r_my.json()["cooldowns"]

    # 6. Simular que pasaron 25 hs desde la compra de jugador 11 para poder intentar recomprar a 10
    with SessionLocal() as db:
        up11 = db.query(UserPlayer).filter(UserPlayer.user_id == user_id, UserPlayer.player_id == 11).first()
        assert up11 is not None
        up11.adquirido_en = (datetime.now(timezone.utc) - timedelta(hours=25)).replace(tzinfo=None)
        db.commit()

    # 7. Intentar recomprar jugador 10 antes de 24 hs tras haberlo vendido -> 400 con nombre y tiempo restante
    r_block_buy = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]]},
        headers=headers,
    )
    assert r_block_buy.status_code == 400
    buy_detail = r_block_buy.json()["detail"]
    assert "Leyenda 10" in buy_detail
    assert "24 hs" in buy_detail

    # 8. Simular paso de 25 horas desde la venta de 10 (naive UTC como TiDB) -> permite recomprar y restaura energía a 100
    with SessionLocal() as db:
        up10 = db.query(UserPlayer).filter(UserPlayer.user_id == user_id, UserPlayer.player_id == 10).first()
        assert up10 is not None
        up10.en_club = False
        up10.energia = 40
        up10.vendido_en = (datetime.now(timezone.utc) - timedelta(hours=25)).replace(tzinfo=None)
        db.commit()

    r_ok = client.post(
        "/api/squads/save",
        json={"formation": "1-2-2-1", "players": [{"id": i} for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]]},
        headers=headers,
    )
    assert r_ok.status_code == 200, r_ok.text
    assert "10" not in r_ok.json()["cooldowns"]
    player10 = next(p for p in r_ok.json()["squad"]["players"] if p["id"] == 10)
    assert player10["energia"] == 100
    assert player10["venta_bloqueada"] is True
