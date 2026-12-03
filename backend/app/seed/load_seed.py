"""
Importador idempotente y seguro del catálogo de leyendas (BE-12).

Características:
- Upsert por ID preservando relaciones FK (user_players, plantilla_jugadores, eventos_partido).
- Cero borrados destructivos ni comandos de truncado sobre la tabla 'players'.
- Validación estricta por fila (ratings enteros en [0, 100], precio Decimal >= 0.00, posición válida).
- Reporte detallado de filas insertadas, actualizadas, sin cambios y rechazadas.
- Soporte de modo --dry-run (sin commit) y bloqueo en producción salvo --allow-production.
"""

import argparse
import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
import sys
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.database import create_db_engine, is_production_db_env  # noqa: E402
from app.models.player import Player  # noqa: E402

VALID_POSITIONS = frozenset({"POR", "DEF", "MC", "DEL"})

INT_VOLUME_COLS = (
    "partidos_oficiales",
    "minutos_jugados",
    "vallas_invictas",
    "goles_oficiales",
    "remates_totales",
    "asistencias_oficiales",
    "pases_intentados",
    "pases_completados",
    "pases_clave",
    "regates_intentados",
    "regates_exitosos",
    "recuperaciones",
    "intercepciones",
    "entradas_exitosas",
    "duelos_defensivos_totales",
    "duelos_defensivos_ganados",
    "ocasiones_creadas",
    "goles_sin_penal",
    "distinciones_individuales",
    "balones_de_oro",
    "titulos_totales",
)

FLOAT_METRIC_COLS = (
    "goles_sin_penal_p90",
    "goles_p90",
    "conversion_goles",
    "asistencias_p90",
    "pases_clave_p90",
    "ocasiones_creadas_p90",
    "porcentaje_regates",
    "precision_pases",
    "porcentaje_duelos_defensivos",
    "entradas_exitosas_p90",
    "intercepciones_p90",
    "recuperaciones_p90",
    "duelos_ganados_p90",
    "distinciones_norm",
    "balones_oro_norm",
    "titulos_norm",
)

RATING_COLS = (
    "rating_ataque",
    "rating_creacion",
    "rating_tecnica",
    "rating_defensa",
    "rating_fisico",
    "rating_palmares",
    "rating_general",
    "media_juego",
)


@dataclass
class SeedReport:
    total_rows: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    rejected: int = 0
    dry_run: bool = False
    errors: List[str] = field(default_factory=list)


def get_csv_path(explicit_path: Optional[str] = None) -> Optional[str]:
    """Localiza el archivo CSV de jugadores (ruta explícita o ubicaciones estándar del proyecto)."""
    if explicit_path:
        return explicit_path if os.path.isfile(explicit_path) else None

    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "players_seed.csv"),
        os.path.join(BACKEND_DIR, "app", "seed", "players_seed.csv"),
        os.path.join(os.getcwd(), "players_seed.csv"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _parse_int(raw: Any, field_name: str, default: Optional[int] = None) -> int:
    text_val = str(raw).strip() if raw is not None else ""
    if not text_val:
        if default is not None:
            return default
        raise ValueError(f"Campo entero requerido vacío: '{field_name}'")
    try:
        return int(text_val)
    except ValueError:
        raise ValueError(f"Valor entero inválido en '{field_name}': {text_val!r}")


def _parse_float(raw: Any, field_name: str, default: float = 0.0) -> float:
    text_val = str(raw).strip() if raw is not None else ""
    if not text_val:
        return default
    try:
        return float(text_val)
    except ValueError:
        raise ValueError(f"Valor decimal flotante inválido en '{field_name}': {text_val!r}")


def _parse_decimal_price(raw: Any) -> Decimal:
    text_val = str(raw).strip() if raw is not None else ""
    if not text_val:
        raise ValueError("Campo requerido vacío: 'precio'")
    try:
        val = Decimal(text_val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError(f"Precio inválido: {text_val!r}")
    if val < Decimal("0.00"):
        raise ValueError(f"El precio no puede ser negativo: {val}")
    return val


def validate_player_row(row: Dict[str, Any], row_num: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Valida y normaliza una fila CSV de jugador. Retorna (datos_validos, mensaje_error)."""
    try:
        pid = _parse_int(row.get("id"), "id")
        if pid <= 0:
            raise ValueError(f"El id debe ser positivo: {pid}")

        nombre = (row.get("nombre") or "").strip()
        if not nombre or len(nombre) > 120:
            raise ValueError("Campo 'nombre' vacío o excede 120 caracteres")

        posicion_base = (row.get("posicion_base") or "").strip().upper()
        if posicion_base not in VALID_POSITIONS:
            raise ValueError(f"Posición inválida '{posicion_base}' (esperadas: {sorted(VALID_POSITIONS)})")

        posicion_detalle = (row.get("posicion_detalle") or "").strip()
        if not posicion_detalle or len(posicion_detalle) > 60:
            raise ValueError("Campo 'posicion_detalle' vacío o excede 60 caracteres")

        nacionalidad = (row.get("nacionalidad") or "").strip()
        if not nacionalidad or len(nacionalidad) > 80:
            raise ValueError("Campo 'nacionalidad' vacío o excede 80 caracteres")

        precio = _parse_decimal_price(row.get("precio"))

        data: Dict[str, Any] = {
            "id": pid,
            "nombre": nombre,
            "posicion_base": posicion_base,
            "posicion_detalle": posicion_detalle,
            "nacionalidad": nacionalidad,
            "precio": precio,
        }

        for col in INT_VOLUME_COLS:
            val = _parse_int(row.get(col), col, default=0)
            if val < 0:
                raise ValueError(f"Métrica '{col}' no puede ser negativa: {val}")
            data[col] = val

        for col in FLOAT_METRIC_COLS:
            data[col] = _parse_float(row.get(col), col, default=0.0)

        for col in RATING_COLS:
            rating_val = _parse_int(row.get(col), col, default=0)
            if rating_val < 0 or rating_val > 100:
                raise ValueError(f"Rating '{col}' fuera de rango [0, 100]: {rating_val}")
            data[col] = rating_val

        return data, None
    except ValueError as err:
        return None, f"Fila {row_num}: {err}"


def _values_differ(field_name: str, current_val: Any, new_val: Any) -> bool:
    if field_name == "precio":
        cur_dec = Decimal(str(current_val if current_val is not None else "0.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        return cur_dec != new_val
    if isinstance(new_val, float):
        cur_f = float(current_val) if current_val is not None else 0.0
        return abs(cur_f - new_val) > 1e-6
    return current_val != new_val


def seed_players_from_csv(
    db: Session,
    csv_path: Optional[str] = None,
    dry_run: bool = False,
    allow_production: bool = False,
    production: Optional[bool] = None,
) -> SeedReport:
    """
    Ejecuta un upsert idempotente de jugadores desde CSV dentro de una transacción atómica.
    - Bloquea escrituras en producción salvo allow_production=True (permite dry_run para auditoría).
    - Rechaza y reporta filas inválidas sin alterar filas válidas ni relaciones existentes.
    """
    is_prod = is_production_db_env() if production is None else production
    if is_prod and not dry_run and not allow_production:
        raise RuntimeError(
            "Seed bloqueado en modo producción. Use allow_production=True / --allow-production "
            "para confirmar explícitamente la escritura."
        )

    resolved_csv = get_csv_path(csv_path)
    if not resolved_csv:
        raise FileNotFoundError(
            "No se encontró el archivo CSV de jugadores ('players_seed.csv')."
        )

    report = SeedReport(dry_run=dry_run)
    seen_ids = set()
    validated_rows: List[Dict[str, Any]] = []

    with open(resolved_csv, mode="r", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        for row_num, raw_row in enumerate(reader, start=2):
            report.total_rows += 1
            parsed, err = validate_player_row(raw_row, row_num)
            if err or parsed is None:
                report.rejected += 1
                report.errors.append(err or f"Fila {row_num}: error de validación desconocido")
                continue

            if parsed["id"] in seen_ids:
                report.rejected += 1
                report.errors.append(
                    f"Fila {row_num}: id duplicado en el mismo CSV (id={parsed['id']})"
                )
                continue

            seen_ids.add(parsed["id"])
            validated_rows.append(parsed)

    if not validated_rows:
        return report

    try:
        existing_players = {
            p.id: p
            for p in db.query(Player).filter(Player.id.in_(seen_ids)).all()
        }

        for row_data in validated_rows:
            pid = row_data["id"]
            existing = existing_players.get(pid)
            if existing is None:
                db.add(Player(**row_data))
                report.inserted += 1
            else:
                changed = False
                for key, new_val in row_data.items():
                    if key == "id":
                        continue
                    if _values_differ(key, getattr(existing, key, None), new_val):
                        setattr(existing, key, new_val)
                        changed = True
                if changed:
                    report.updated += 1
                else:
                    report.unchanged += 1

        if dry_run:
            db.rollback()
        else:
            db.commit()
    except Exception:
        db.rollback()
        raise

    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Importador idempotente (upsert) del catálogo de leyendas de Fantasy de Leyendas."
    )
    parser.add_argument("--csv", dest="csv_path", default=None, help="Ruta al archivo CSV de jugadores.")
    parser.add_argument("--dry-run", action="store_true", help="Valida y simula el upsert sin hacer commit.")
    parser.add_argument(
        "--allow-production",
        action="store_true",
        help="Confirma explícitamente la escritura de seed en entorno de producción.",
    )
    args = parser.parse_args(argv)

    from sqlalchemy.orm import sessionmaker

    engine = create_db_engine()
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionLocal()
    try:
        report = seed_players_from_csv(
            db=db,
            csv_path=args.csv_path,
            dry_run=args.dry_run,
            allow_production=args.allow_production,
        )
        mode_tag = "[DRY-RUN] " if report.dry_run else ""
        print(
            f"{mode_tag}Seed completado -> total={report.total_rows}, "
            f"insertados={report.inserted}, actualizados={report.updated}, "
            f"sin_cambios={report.unchanged}, rechazados={report.rejected}"
        )
        for err in report.errors:
            print(f"  [RECHAZADO] {err}")
        return 0
    finally:
        db.close()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
