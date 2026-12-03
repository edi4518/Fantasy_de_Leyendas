"""
Pruebas de importación idempotente (upsert), validación por fila, modo dry-run,
preservación de FKs y bloqueo en producción del seed de jugadores (BE-12).
"""

import csv
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.security import hash_password
from app.models.player import Player
from app.models.squad import Plantilla, PlantillaJugador, UserPlayer
from app.models.user import User
from app.seed.load_seed import get_csv_path, seed_players_from_csv


@pytest.fixture()
def seed_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


# ============================================================================
# Casos positivos
# ============================================================================


def test_initial_seed_and_second_run_are_100_percent_idempotent(seed_db):
    first = seed_players_from_csv(seed_db, production=False)
    assert first.total_rows == 80
    assert first.inserted == 80
    assert first.updated == 0
    assert first.unchanged == 0
    assert first.rejected == 0
    assert seed_db.query(Player).count() == 80

    # Segunda ejecución idempotente sobre los mismos datos
    second = seed_players_from_csv(seed_db, production=False)
    assert second.total_rows == 80
    assert second.inserted == 0
    assert second.updated == 0
    assert second.unchanged == 80
    assert second.rejected == 0
    assert seed_db.query(Player).count() == 80


def test_upsert_updates_changed_player_preserving_ids_and_fk_relations(seed_db, tmp_path):
    # 1. Sembrar catálogo inicial
    seed_players_from_csv(seed_db, production=False)

    # 2. Crear usuario, inventario (user_players) y plantilla vinculada al jugador id=1
    u = User(
        username="Seed Tester",
        email="seed@test.com",
        hashed_password=hash_password("secret123"),
        nombre="Seed",
        apellido="Tester",
        team_name="Seed FC",
        rol="manager",
        presupuesto=Decimal("145.30"),
        elo_rating=1000,
    )
    seed_db.add(u)
    seed_db.flush()

    up = UserPlayer(
        user_id=u.id,
        player_id=1,
        precio_compra=Decimal("4.70"),
        energia=88,
        partidos_club=5,
        goles_club=0,
        en_club=True,
    )
    pl = Plantilla(
        user_id=u.id,
        nombre="Seed FC",
        formacion="1-2-2-1",
        costo_total=Decimal("4.70"),
        es_activa=True,
    )
    seed_db.add_all([up, pl])
    seed_db.flush()
    pj = PlantillaJugador(
        plantilla_id=pl.id,
        user_player_id=up.id,
        player_id=1,
        es_titular=True,
        posicion_cancha="SLOT_0",
        orden=1,
    )
    seed_db.add(pj)
    seed_db.commit()

    # 3. Crear CSV modificado cambiando solo el precio del jugador id=1 (4.7 -> 9.95)
    orig_csv = get_csv_path()
    mod_csv = tmp_path / "players_modified.csv"
    with open(orig_csv, "r", encoding="utf-8") as src:
        rows = list(csv.DictReader(src))
        fieldnames = list(rows[0].keys())
    rows[0]["precio"] = "9.95"
    with open(mod_csv, "w", encoding="utf-8", newline="") as dst:
        writer = csv.DictWriter(dst, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    report = seed_players_from_csv(seed_db, csv_path=str(mod_csv), production=False)
    assert report.inserted == 0
    assert report.updated == 1
    assert report.unchanged == 79
    assert report.rejected == 0

    # Verificar que el precio se actualizó en Decimal y las FKs/stats en user_players y plantilla_jugadores siguen intactas
    p1 = seed_db.query(Player).filter(Player.id == 1).first()
    assert Decimal(str(p1.precio)) == Decimal("9.95")

    up_after = seed_db.query(UserPlayer).filter(UserPlayer.user_id == u.id, UserPlayer.player_id == 1).first()
    assert up_after is not None
    assert up_after.energia == 88
    assert up_after.partidos_club == 5

    pj_after = seed_db.query(PlantillaJugador).filter(PlantillaJugador.plantilla_id == pl.id).first()
    assert pj_after is not None
    assert pj_after.player_id == 1


def test_dry_run_validates_and_reports_without_modifying_database(seed_db):
    report = seed_players_from_csv(seed_db, dry_run=True, production=False)
    assert report.dry_run is True
    assert report.total_rows == 80
    assert report.inserted == 80
    assert report.rejected == 0
    # Cero registros persistidos en BD
    assert seed_db.query(Player).count() == 0


# ============================================================================
# Casos negativos y límites
# ============================================================================


def test_invalid_rows_rejected_and_reported_without_corrupting_valid_rows(seed_db, tmp_path):
    bad_csv = tmp_path / "mixed_players.csv"
    fieldnames = [
        "id", "nombre", "posicion_base", "posicion_detalle", "nacionalidad",
        "rating_ataque", "rating_creacion", "rating_tecnica", "rating_defensa",
        "rating_fisico", "rating_palmares", "rating_general", "media_juego", "precio",
    ]
    rows = [
        # Válida 1
        {"id": "1", "nombre": "Lev Yashin", "posicion_base": "POR", "posicion_detalle": "Arquero", "nacionalidad": "Rusia",
         "rating_ataque": "10", "rating_creacion": "20", "rating_tecnica": "50", "rating_defensa": "95",
         "rating_fisico": "85", "rating_palmares": "100", "rating_general": "90", "media_juego": "95", "precio": "12.50"},
        # Inválida: precio negativo
        {"id": "2", "nombre": "Bad Price", "posicion_base": "DEF", "posicion_detalle": "Central", "nacionalidad": "Italia",
         "rating_ataque": "40", "rating_creacion": "50", "rating_tecnica": "60", "rating_defensa": "90",
         "rating_fisico": "85", "rating_palmares": "80", "rating_general": "85", "media_juego": "88", "precio": "-5.00"},
        # Inválida: rating > 100
        {"id": "3", "nombre": "Bad Rating", "posicion_base": "MC", "posicion_detalle": "Interior", "nacionalidad": "España",
         "rating_ataque": "150", "rating_creacion": "80", "rating_tecnica": "80", "rating_defensa": "70",
         "rating_fisico": "80", "rating_palmares": "80", "rating_general": "85", "media_juego": "88", "precio": "15.00"},
        # Inválida: posición no permitida
        {"id": "4", "nombre": "Bad Pos", "posicion_base": "EXTREMO", "posicion_detalle": "Extremo", "nacionalidad": "Brasil",
         "rating_ataque": "90", "rating_creacion": "80", "rating_tecnica": "90", "rating_defensa": "40",
         "rating_fisico": "85", "rating_palmares": "80", "rating_general": "85", "media_juego": "88", "precio": "15.00"},
        # Inválida: nombre vacío
        {"id": "5", "nombre": "   ", "posicion_base": "DEL", "posicion_detalle": "Delantero", "nacionalidad": "Argentina",
         "rating_ataque": "90", "rating_creacion": "80", "rating_tecnica": "90", "rating_defensa": "40",
         "rating_fisico": "85", "rating_palmares": "80", "rating_general": "85", "media_juego": "88", "precio": "15.00"},
        # Inválida: id duplicado en el mismo CSV
        {"id": "1", "nombre": "Duplicate Yashin", "posicion_base": "POR", "posicion_detalle": "Arquero", "nacionalidad": "Rusia",
         "rating_ataque": "10", "rating_creacion": "20", "rating_tecnica": "50", "rating_defensa": "95",
         "rating_fisico": "85", "rating_palmares": "100", "rating_general": "90", "media_juego": "95", "precio": "12.50"},
    ]
    with open(bad_csv, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    report = seed_players_from_csv(seed_db, csv_path=str(bad_csv), production=False)
    assert report.total_rows == 6
    assert report.inserted == 1
    assert report.rejected == 5
    assert len(report.errors) == 5
    assert seed_db.query(Player).count() == 1
    assert seed_db.query(Player).filter(Player.id == 1).first().nombre == "Lev Yashin"


def test_production_blocks_write_without_explicit_confirmation(seed_db):
    with pytest.raises(RuntimeError, match="producción"):
        seed_players_from_csv(seed_db, dry_run=False, allow_production=False, production=True)

    # Dry-run en producción sí está permitido para auditoría sin escribir
    dry_report = seed_players_from_csv(seed_db, dry_run=True, allow_production=False, production=True)
    assert dry_report.inserted == 80
    assert seed_db.query(Player).count() == 0

    # Con allow_production=True sí permite ejecutar el upsert
    prod_report = seed_players_from_csv(seed_db, dry_run=False, allow_production=True, production=True)
    assert prod_report.inserted == 80
    assert seed_db.query(Player).count() == 80


def test_load_seed_source_contains_no_truncate_or_fk_disable():
    source_path = Path(__file__).resolve().parents[1] / "seed" / "load_seed.py"
    text = source_path.read_text(encoding="utf-8").upper()
    assert "TRUNCATE TABLE" not in text
    assert "FOREIGN_KEY_CHECKS" not in text
