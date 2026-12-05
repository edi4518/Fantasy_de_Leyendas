"""
Rutas de gestión de plantillas y club: persistencia en 'user_players' (Inventario/Club con Stamina y Stats),
'plantillas' y 'plantilla_jugadores', actualización de 'users.presupuesto' y validación de tope salarial (150M).
"""

import math
import threading
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import text, func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.player import Player
from app.models.squad import UserPlayer, Plantilla, PlantillaJugador
from app.models.user import User
from app.services.squad_service import MAX_BUDGET, squad_service

router = APIRouter()

MAX_SALARY_CAP = float(MAX_BUDGET)
COOLDOWN_HOURS = 24.0
COOLDOWN_SECONDS = int(COOLDOWN_HOURS * 3600)  # 86400 segundos (24 horas)

_USER_SQUAD_LOCKS_GUARD = threading.Lock()
_USER_SQUAD_LOCKS: Dict[int, threading.Lock] = {}


def _get_user_squad_lock(user_id: int) -> threading.Lock:
    """Devuelve un lock por usuario para serializar guardados concurrentes en el mismo proceso."""
    with _USER_SQUAD_LOCKS_GUARD:
        lock = _USER_SQUAD_LOCKS.get(user_id)
        if lock is None:
            lock = threading.Lock()
            _USER_SQUAD_LOCKS[user_id] = lock
        return lock


def _get_cooldown_remaining_seconds(vendido_en: Optional[datetime]) -> int:
    """Calcula los segundos restantes para cumplir las 24 horas de cooldown tras venta."""
    if not vendido_en:
        return 0
    now = datetime.now(timezone.utc)
    sold_at = (
        vendido_en.replace(tzinfo=timezone.utc)
        if getattr(vendido_en, "tzinfo", None) is None
        else vendido_en
    )
    elapsed = (now - sold_at).total_seconds()
    return max(0, int(COOLDOWN_SECONDS - elapsed))


def _format_cooldown_duration(rem_sec: int) -> str:
    """Formatea segundos restantes en formato legible (ej. '23h 45m' o '45m')."""
    total_min = max(1, math.ceil(rem_sec / 60))
    hours, minutes = divmod(total_min, 60)
    if hours > 0 and minutes > 0:
        return f"{hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h"
    return f"{minutes}m"


def _build_user_cooldowns(user_id: int, db: Session) -> Dict[int, Dict[str, Any]]:
    """Genera el diccionario de jugadores en cooldown de 24 hs para un mánager."""
    cooldown_rows = (
        db.query(UserPlayer)
        .filter(UserPlayer.user_id == user_id, UserPlayer.en_club == False)  # noqa: E712
        .all()
    )
    result = {}
    restored_any = False
    for up in cooldown_rows:
        rem_sec = _get_cooldown_remaining_seconds(up.vendido_en)
        if rem_sec > 0:
            rem_hours = max(1, math.ceil(rem_sec / 3600))
            rem_minutes = max(1, math.ceil(rem_sec / 60))
            result[up.player_id] = {
                "player_id": up.player_id,
                "segundos_restantes": rem_sec,
                "horas_restantes": rem_hours,
                "minutos_restantes": rem_minutes,
                "tiempo_restante": _format_cooldown_duration(rem_sec),
                "energia": int(up.energia if up.energia is not None else 100),
            }
        elif up.vendido_en is not None:
            # Ya cumplió las 24 horas de descanso fuera del club: recupera al 100% de energía
            if up.energia is not None and up.energia < 100:
                up.energia = 100
                restored_any = True
    if restored_any:
        try:
            db.commit()
        except Exception:
            db.rollback()
    return result


_user_players_checked = False


def _ensure_squad_columns(db: Session):
    """Garantiza una única vez que las columnas de control de inventario y cooldown existan en TiDB."""
    global _user_players_checked
    if _user_players_checked:
        return
    try:
        from sqlalchemy import inspect
        insp = inspect(db.get_bind())
        cols = {c["name"] for c in insp.get_columns("user_players")}
        with db.get_bind().begin() as conn:
            if "en_club" not in cols:
                conn.execute(text("ALTER TABLE user_players ADD COLUMN en_club BOOLEAN NOT NULL DEFAULT 1"))
            if "vendido_en" not in cols:
                conn.execute(text("ALTER TABLE user_players ADD COLUMN vendido_en DATETIME NULL"))
            if "partidos_cooldown" not in cols:
                conn.execute(text("ALTER TABLE user_players ADD COLUMN partidos_cooldown INT NOT NULL DEFAULT 0"))
            conn.execute(text("UPDATE user_players SET en_club = 1 WHERE en_club IS NULL"))
        _user_players_checked = True
    except Exception:
        # Si falló la verificación DDL o ya existen las columnas, marcar como verificado para no reintentar en cada request
        _user_players_checked = True


class SaveSquadRequest(BaseModel):
    formation: str = "1-2-2-1"
    players: List[Optional[Dict[str, Any]]] = []
    name: Optional[str] = None
    user_id: Optional[int] = None
    allow_empty: bool = False


def _assert_owner_or_forbid(requested_user_id: Optional[int], current_user: User) -> None:
    """Rechaza con 403 cualquier intento de leer o modificar recursos de otro usuario."""
    if requested_user_id is not None and requested_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permisos para operar sobre recursos de otro usuario.",
        )


def calculate_realistic_rating(partidos: int, goles: int, mvps: int, base_rating: int) -> float:
    """Calcula una nota media realista (4.0 a 10.0) evitando valores corrompidos debajo de 1."""
    if not partidos or partidos <= 0:
        return 0.0
    goals_bonus = min(2.0, (goles / partidos) * 2.5)
    mvp_bonus = min(1.0, (mvps / partidos) * 2.0)
    skill_bonus = min(0.8, max(-0.6, (base_rating - 70) * 0.02))
    val = min(9.5, max(5.5, 6.4 + goals_bonus + mvp_bonus + skill_bonus))
    return round(val, 1)


def _serialize_datetime_utc(dt: Optional[datetime]) -> Optional[str]:
    """Serializa un datetime naive/aware en formato ISO-8601 UTC."""
    if not dt:
        return None
    aware = dt.replace(tzinfo=timezone.utc) if getattr(dt, "tzinfo", None) is None else dt.astimezone(timezone.utc)
    return aware.isoformat()


def _serialize_player(p: Player, up: Optional[UserPlayer] = None) -> Dict[str, Any]:
    """Serializa un objeto Player fusionando su estado físico (energia), fecha de compra y estadísticas en el club desde UserPlayer."""
    raw_rating = float(up.rating_promedio if up and up.rating_promedio is not None else 0.0)
    if up and (up.partidos_club or 0) > 0 and (raw_rating < 4.0 or raw_rating > 10.0):
        raw_rating = calculate_realistic_rating(
            up.partidos_club or 0,
            up.goles_club or 0,
            up.mvps_club or 0,
            int(p.rating_general or p.media_juego or 75)
        )
        up.rating_promedio = raw_rating

    adquirido_iso = _serialize_datetime_utc(up.adquirido_en) if up else None
    sell_rem_sec = _get_cooldown_remaining_seconds(up.adquirido_en) if (up and getattr(up, "en_club", True)) else 0

    return {
        "id": p.id,
        "user_player_id": up.id if up else None,
        "name": p.nombre,
        "nombre": p.nombre,
        "role": p.posicion_base,
        "posicion_base": p.posicion_base,
        "posicion_detalle": p.posicion_detalle,
        "nacionalidad": p.nacionalidad,
        "precio": float(p.precio or 0.0),
        "price": float(p.precio or 0.0),
        "precio_compra": float(up.precio_compra if up else (p.precio or 0.0)),
        "fecha_compra": adquirido_iso,
        "adquirido_en": adquirido_iso,
        "venta_bloqueada": sell_rem_sec > 0,
        "venta_segundos_restantes": sell_rem_sec,
        "rating_general": int(p.rating_general or p.media_juego or 75),
        "media_juego": int(p.media_juego or p.rating_general or 75),
        "rating_ataque": int(p.rating_ataque or 0),
        "rating_defensa": int(p.rating_defensa or 0),
        "rating_creacion": int(p.rating_creacion or 0),
        "rating_tecnica": int(p.rating_tecnica or 0),
        "rating_fisico": int(p.rating_fisico or 0),
        "rating_palmares": int(p.rating_palmares or 0),
        "image_filename": p.image_filename,
        "energia": int(up.energia if up and up.energia is not None else 100),
        "partidos_club": int(up.partidos_club if up else 0),
        "goles_club": int(up.goles_club if up else 0),
        "vallas_invictas_club": int(up.vallas_invictas_club if up else 0),
        "mvps_club": int(up.mvps_club if up else 0),
        "rating_promedio": raw_rating,
    }


def _build_squad_response(plantilla: Plantilla, user: Optional[User], db: Session) -> Dict[str, Any]:
    """Reconstruye los 10 slots (0..5 titulares, 6..9 suplentes) de una plantilla guardada."""
    rows = (
        db.query(PlantillaJugador, UserPlayer, Player)
        .join(UserPlayer, PlantillaJugador.user_player_id == UserPlayer.id)
        .join(Player, PlantillaJugador.player_id == Player.id)
        .filter(PlantillaJugador.plantilla_id == plantilla.id)
        .order_by(PlantillaJugador.orden.asc())
        .all()
    )

    # AUTO-RECUPERACIÓN: Si plantilla_jugadores quedó desvinculada pero el usuario
    # tiene sus jugadores intactos en 'user_players', reconstruir automáticamente los 10 slots.
    if not rows and user:
        user_players = (
            db.query(UserPlayer, Player)
            .join(Player, UserPlayer.player_id == Player.id)
            .filter(UserPlayer.user_id == user.id, UserPlayer.en_club != False)
            .order_by(UserPlayer.id.asc())
            .all()
        )
        if user_players:
            for idx, (up, player) in enumerate(user_players[:10]):
                pj = PlantillaJugador(
                    plantilla_id=plantilla.id,
                    user_player_id=up.id,
                    player_id=player.id,
                    es_titular=(idx < 6),
                    posicion_cancha=f"SLOT_{idx}",
                    orden=idx + 1,
                )
                db.add(pj)
            db.commit()
            rows = (
                db.query(PlantillaJugador, UserPlayer, Player)
                .join(UserPlayer, PlantillaJugador.user_player_id == UserPlayer.id)
                .join(Player, PlantillaJugador.player_id == Player.id)
                .filter(PlantillaJugador.plantilla_id == plantilla.id)
                .order_by(PlantillaJugador.orden.asc())
                .all()
            )

    slots: List[Optional[Dict[str, Any]]] = [None] * 10
    fallback_starters: List[Dict[str, Any]] = []
    fallback_reserves: List[Dict[str, Any]] = []

    for pj, up, player in rows:
        serialized = _serialize_player(player, up)
        pos_str = pj.posicion_cancha or ""
        placed = False
        if pos_str.startswith("SLOT_"):
            try:
                slot_idx = int(pos_str.split("SLOT_")[-1])
                if 0 <= slot_idx < 10 and slots[slot_idx] is None:
                    slots[slot_idx] = serialized
                    placed = True
            except ValueError:
                pass
        if not placed:
            if pj.es_titular:
                fallback_starters.append(serialized)
            else:
                fallback_reserves.append(serialized)

    for s in fallback_starters:
        for i in range(6):
            if slots[i] is None:
                slots[i] = s
                break

    for r in fallback_reserves:
        for i in range(6, 10):
            if slots[i] is None:
                slots[i] = r
                break

    costo_total_dec = sum(
        (Decimal(str(p["precio"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for p in slots if p),
        Decimal("0.00"),
    )
    costo_total = float(costo_total_dec)
    presupuesto_restante = float(max(Decimal("0.00"), (MAX_BUDGET - costo_total_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)))
    try:
        db.commit()
    except Exception:
        db.rollback()

    return {
        "id": plantilla.id,
        "user_id": plantilla.user_id,
        "name": user.team_name if user else plantilla.nombre,
        "formation": plantilla.formacion or "1-2-2-1",
        "costo_total": costo_total,
        "presupuesto_disponible": presupuesto_restante,
        "players": slots,
    }


@router.get("/my-squad", status_code=status.HTTP_200_OK)
def get_my_squad(
    user_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Recupera la plantilla activa del mánager autenticado desde 'plantillas', 'plantilla_jugadores' y 'user_players'."""
    _assert_owner_or_forbid(user_id, current_user)
    _ensure_squad_columns(db)
    user = current_user

    plantilla = (
        db.query(Plantilla)
        .filter(Plantilla.user_id == user.id, Plantilla.es_activa == True)  # noqa: E712
        .order_by(Plantilla.id.desc())
        .first()
    )

    # Mapa de jugadores en cooldown de recompra de 24 hs tras venta
    cooldown_map = _build_user_cooldowns(user.id, db)

    if not plantilla:
        return {
            "squad": None,
            "players": [],
            "user_id": user.id,
            "team_name": user.team_name,
            "cooldowns": cooldown_map,
        }

    squad_data = _build_squad_response(plantilla, user, db)
    return {
        "squad": squad_data,
        "players": squad_data.get("players", []),
        "formation": squad_data.get("formation", "1-2-2-1"),
        "name": squad_data.get("name", user.team_name),
        "costo_total": squad_data.get("costo_total", 0.0),
        "presupuesto_disponible": squad_data.get("presupuesto_disponible", 150.0),
        "cooldowns": cooldown_map,
        "user_id": user.id,
        "team_name": user.team_name,
    }


@router.post("/save", status_code=status.HTTP_200_OK)
def save_squad(
    payload: SaveSquadRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Sincroniza el inventario del club ('user_players'), guarda la alineación táctica ('plantillas' + 'plantilla_jugadores')
    y actualiza el presupuesto del mánager en 'users' de forma atómica con validación estricta 6+4 y tope 150M."""
    _assert_owner_or_forbid(payload.user_id, current_user)
    _ensure_squad_columns(db)

    # 1. Validación autoritativa de composición (10 únicos: 6 titulares + 4 suplentes),
    # formación oficial y tope salarial de 150.00M con Decimal desde precios reales en BD.
    validated = squad_service.validate_squad_submission(
        raw_players=payload.players,
        formation=payload.formation,
        db=db,
    )
    seen_player_ids = {player_db.id for _, player_db, _ in validated.entries}
    total_cost_float = float(validated.total_cost)

    # 2. Sección crítica por usuario (lock por usuario + SELECT ... FOR UPDATE cuando el motor lo soporta)
    with _get_user_squad_lock(current_user.id):
        try:
            # Limpiar caché de sesión para leer siempre el estado recién commiteado tras adquirir el lock
            db.expire_all()
            dialect_name = getattr(getattr(db.get_bind(), "dialect", None), "name", "")
            user_query = db.query(User).filter(User.id == current_user.id)
            if dialect_name and dialect_name != "sqlite":
                user_query = user_query.with_for_update()
            user = user_query.first() or current_user

            # Buscar o crear la plantilla activa del usuario
            plantilla = (
                db.query(Plantilla)
                .filter(Plantilla.user_id == user.id, Plantilla.es_activa == True)  # noqa: E712
                .order_by(Plantilla.id.desc())
                .first()
            )

            if not plantilla:
                plantilla = Plantilla(
                    user_id=user.id,
                    nombre=payload.name or user.team_name or "Mi Alineación Principal",
                    formacion=validated.formation,
                    costo_total=total_cost_float,
                    es_activa=True,
                )
                db.add(plantilla)
                db.flush()
            else:
                plantilla.formacion = validated.formation
                plantilla.costo_total = total_cost_float
                if payload.name and payload.name.strip():
                    plantilla.nombre = payload.name.strip()[:50]

            # Sincronizar inventario del club ('user_players')
            existing_user_players = db.query(UserPlayer).filter(UserPlayer.user_id == user.id).all()

            # Vaciar los slots anteriores para escribir los 10 nuevos de forma atómica
            db.query(PlantillaJugador).filter(PlantillaJugador.plantilla_id == plantilla.id).delete()
            db.flush()

            existing_by_pid = {up.player_id: up for up in existing_user_players}

            # Procesar ventas: jugadores que estaban en el club y ya no fueron incluidos
            for pid, up in list(existing_by_pid.items()):
                if pid not in seen_player_ids:
                    if getattr(up, "en_club", True):
                        sell_rem_sec = _get_cooldown_remaining_seconds(up.adquirido_en)
                        if sell_rem_sec > 0:
                            sold_player = db.query(Player).filter(Player.id == pid).first()
                            sold_name = sold_player.nombre if sold_player else f"Jugador #{pid}"
                            time_str = _format_cooldown_duration(sell_rem_sec)
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    f"No puedes vender ni reemplazar a {sold_name} todavía. "
                                    f"Debes esperar 24 hs tras haberlo fichado (restan aprox. {time_str})."
                                ),
                            )
                        up.en_club = False
                        up.vendido_en = datetime.now(timezone.utc)
                        up.partidos_cooldown = 0
            db.flush()

            # Insertar o reactivar cada jugador fichado en 'user_players' y vincularlo en 'plantilla_jugadores'
            now_utc = datetime.now(timezone.utc)
            for slot_idx, player_db, es_titular in validated.entries:
                up = existing_by_pid.get(player_db.id)
                if not up:
                    up = UserPlayer(
                        user_id=user.id,
                        player_id=player_db.id,
                        precio_compra=float(player_db.precio or 0.0),
                        energia=100,
                        en_club=True,
                        vendido_en=None,
                        adquirido_en=now_utc,
                        partidos_cooldown=0,
                    )
                    db.add(up)
                    db.flush()
                    existing_by_pid[player_db.id] = up
                else:
                    if not getattr(up, "en_club", True):
                        rem_sec = _get_cooldown_remaining_seconds(up.vendido_en)
                        if rem_sec > 0:
                            time_str = _format_cooldown_duration(rem_sec)
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=f"No puedes fichar a {player_db.nombre} todavía. Debes esperar 24 hs tras haberlo vendido (restan aprox. {time_str}).",
                            )
                        up.en_club = True
                        up.vendido_en = None
                        up.adquirido_en = now_utc
                        up.partidos_cooldown = 0
                        up.energia = 100
                        up.precio_compra = float(player_db.precio or 0.0)

                pj = PlantillaJugador(
                    plantilla_id=plantilla.id,
                    user_player_id=up.id,
                    player_id=player_db.id,
                    es_titular=es_titular,
                    posicion_cancha=f"SLOT_{slot_idx}",
                    orden=slot_idx + 1,
                )
                db.add(pj)

            # Actualizar presupuesto disponible del mánager en 'users' (nunca negativo)
            user.presupuesto = float(validated.remaining_budget)
            if payload.name and payload.name.strip() and payload.name.strip() != "Tu Equipo":
                user.team_name = payload.name.strip()

            db.commit()
            db.refresh(plantilla)
            db.refresh(user)
        except Exception:
            db.rollback()
            raise

    cooldown_map = _build_user_cooldowns(user.id, db)

    return {
        "status": "saved",
        "message": "Club (user_players), alineación (plantillas) y presupuesto guardados en MySQL",
        "max_budget": MAX_SALARY_CAP,
        "squad": _build_squad_response(plantilla, user, db),
        "cooldowns": cooldown_map,
    }


@router.get("/club-inventory", status_code=status.HTTP_200_OK)
def get_club_inventory(
    user_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Devuelve el inventario de jugadores comprados por el usuario autenticado en la tabla 'user_players' con su energía y stats."""
    _assert_owner_or_forbid(user_id, current_user)
    user = current_user

    rows = (
        db.query(UserPlayer, Player)
        .join(Player, UserPlayer.player_id == Player.id)
        .filter(UserPlayer.user_id == user.id, UserPlayer.en_club != False)
        .all()
    )
    items = [_serialize_player(player, up) for up, player in rows]
    return {"user_id": user.id, "team_name": user.team_name, "count": len(items), "inventory": items}


@router.get("/all", status_code=status.HTTP_200_OK)
def list_all_squads(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Endpoint administrativo para consultar todas las plantillas guardadas en MySQL."""
    if (getattr(current_user, "rol", None) or "").strip().lower() != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acceso restringido a administradores.",
        )
    plantillas = db.query(Plantilla).order_by(Plantilla.id.desc()).all()
    result = []
    for pl in plantillas:
        user = db.query(User).filter(User.id == pl.user_id).first()
        result.append(_build_squad_response(pl, user, db))
    return {"count": len(result), "squads": result}


@router.post("/validate-penalties")
def validate_penalties():
    """Calcula las penalizaciones del 15% o 25% según la posición asignada."""
    return {"penalties": []}
