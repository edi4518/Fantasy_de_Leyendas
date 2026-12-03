"""
Pruebas de migraciones versionadas Alembic (upgrade/downgrade), precisión DECIMAL(10,2)
y política fail-closed en producción sin fallback silencioso a SQLite (BE-11).
"""

from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.core.database import create_db_engine
from app.core.security import hash_password
from app.models.player import Player
from app.models.squad import Plantilla, UserPlayer
from app.models.user import User

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _run_alembic(args, db_url: str):
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["APP_ENV"] = "development"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


# ============================================================================
# Casos positivos: Alembic upgrade/downgrade y precisión DECIMAL(10, 2)
# ============================================================================


def test_alembic_upgrade_downgrade_cycle_and_decimal_persistence(tmp_path):
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file}"

    # 1. Upgrade completo desde base limpia hasta head (0001 -> 0002)
    up_res = _run_alembic(["upgrade", "head"], db_url)
    assert up_res.returncode == 0, up_res.stderr

    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    try:
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        expected_tables = {
            "users",
            "players",
            "user_players",
            "plantillas",
            "plantilla_jugadores",
            "partidos",
            "eventos_partido",
        }
        assert expected_tables.issubset(tables)

        # Verificar que las 4 columnas monetarias son NUMERIC(10, 2)
        for table_name, col_name in [
            ("users", "presupuesto"),
            ("players", "precio"),
            ("user_players", "precio_compra"),
            ("plantillas", "costo_total"),
        ]:
            col_info = next(c for c in insp.get_columns(table_name) if c["name"] == col_name)
            col_type_str = str(col_info["type"]).upper()
            assert "NUMERIC" in col_type_str or "DECIMAL" in col_type_str, (table_name, col_name, col_type_str)

        # Verificar persistencia decimal exacta sin drift float
        Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = Session()
        try:
            u = User(
                username="Decimal Tester",
                email="dec@test.com",
                hashed_password=hash_password("secret123"),
                nombre="Dec",
                apellido="Tester",
                team_name="Decimal FC",
                rol="manager",
                presupuesto=Decimal("135.01"),
                elo_rating=1000,
            )
            p = Player(
                id=1,
                nombre="Diego Maradona",
                posicion_base="MC",
                posicion_detalle="Enganche",
                nacionalidad="Argentina",
                precio=Decimal("14.99"),
                rating_general=98,
                media_juego=98,
            )
            db.add_all([u, p])
            db.flush()

            up = UserPlayer(
                user_id=u.id,
                player_id=p.id,
                precio_compra=Decimal("14.99"),
                energia=100,
                en_club=True,
            )
            pl = Plantilla(
                user_id=u.id,
                nombre="Decimal FC",
                formacion="1-2-2-1",
                costo_total=Decimal("14.99"),
                es_activa=True,
            )
            db.add_all([up, pl])
            db.commit()

            db.expire_all()
            u_db = db.query(User).filter(User.id == u.id).first()
            p_db = db.query(Player).filter(Player.id == 1).first()
            up_db = db.query(UserPlayer).filter(UserPlayer.user_id == u.id).first()
            pl_db = db.query(Plantilla).filter(Plantilla.user_id == u.id).first()

            assert Decimal(str(u_db.presupuesto)) == Decimal("135.01")
            assert Decimal(str(p_db.precio)) == Decimal("14.99")
            assert Decimal(str(up_db.precio_compra)) == Decimal("14.99")
            assert Decimal(str(pl_db.costo_total)) == Decimal("14.99")
            assert Decimal(str(u_db.presupuesto)) + Decimal(str(pl_db.costo_total)) == Decimal("150.00")
        finally:
            db.close()
    finally:
        engine.dispose()

    # 2. Downgrade a 0001_initial_schema (reversión de Numeric -> Float)
    down_0001 = _run_alembic(["downgrade", "0001_initial_schema"], db_url)
    assert down_0001.returncode == 0, down_0001.stderr

    # 3. Downgrade completo a base (elimina las 7 tablas)
    down_base = _run_alembic(["downgrade", "base"], db_url)
    assert down_base.returncode == 0, down_base.stderr

    engine_check = create_engine(db_url, connect_args={"check_same_thread": False})
    try:
        remaining = set(inspect(engine_check).get_table_names()) - {"alembic_version"}
        assert remaining == set()
    finally:
        engine_check.dispose()

    # 4. Re-upgrade limpio hasta head
    re_up = _run_alembic(["upgrade", "head"], db_url)
    assert re_up.returncode == 0, re_up.stderr


# ============================================================================
# Casos negativos y límites: Fail-closed en producción
# ============================================================================


def test_production_rejects_empty_or_sqlite_database_url():
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        create_db_engine(db_url="", production=True)

    with pytest.raises(RuntimeError, match="SQLite"):
        create_db_engine(db_url="sqlite:///./prod_forbidden.db", production=True)


def test_production_unreachable_db_fails_closed_without_sqlite_fallback_or_credential_leak():
    fake_url = "mysql+pymysql://admin_user:SUPER_SECRET_DB_PASS_999@127.0.0.1:1/fantasy_leyendas"
    with pytest.raises(RuntimeError) as exc_info:
        create_db_engine(db_url=fake_url, production=True)

    msg = str(exc_info.value)
    assert "producción" in msg
    assert "SUPER_SECRET_DB_PASS_999" not in msg


def test_non_production_allows_explicit_sqlite_memory():
    eng = create_db_engine(db_url="sqlite:///:memory:", production=False)
    try:
        assert eng.dialect.name == "sqlite"
    finally:
        eng.dispose()
