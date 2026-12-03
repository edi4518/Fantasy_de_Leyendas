"""
Rutas de simulación e historial de partidos en MySQL (tablas 'partidos' y 'eventos_partido').
Flujo 100% server-authoritative: el backend obtiene plantillas desde la BD, ejecuta la simulación,
valida rivales sin alterar ELO de terceros, garantiza idempotencia y persiste en transacción atómica.
"""

import json
import logging
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.api.routes.ranking import get_user_rank, invalidate_leaderboard_cache
from app.models.match import EventoPartido, Partido
from app.models.player import Player
from app.models.squad import Plantilla, PlantillaJugador, UserPlayer
from app.models.user import User
from app.services.simulation_service import SimulationService
from app.services.stamina_service import calculate_energy_change

logger = logging.getLogger("app.matches")
router = APIRouter()
simulation_service = SimulationService()

# Carga de equipos CPU
CPU_TEAMS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "seed", "cpu_teams.json"
)
CPU_TEAMS: List[Dict[str, Any]] = []

if os.path.exists(CPU_TEAMS_PATH):
    try:
        with open(CPU_TEAMS_PATH, "r", encoding="utf-8") as f:
            CPU_TEAMS = json.load(f)
    except Exception as e:
        logger.warning("[Matches API] Error cargando cpu_teams.json: %s", type(e).__name__)

MATCH_HISTORY_CACHE: List[Dict[str, Any]] = []
_checked_match_binds: set = set()


def _ensure_match_columns(db: Session) -> None:
    """Garantiza de forma idempotente que la columna idempotency_key exista en 'partidos'."""
    bind = db.get_bind()
    bind_key = id(bind)
    if bind_key in _checked_match_binds:
        return
    try:
        insp = sa_inspect(bind)
        cols = {c["name"] for c in insp.get_columns("partidos")}
        if "idempotency_key" not in cols:
            with bind.begin() as conn:
                conn.execute(text("ALTER TABLE partidos ADD COLUMN idempotency_key VARCHAR(128) NULL"))
                try:
                    conn.execute(
                        text(
                            "CREATE UNIQUE INDEX uk_partido_user_idempotency "
                            "ON partidos (local_user_id, idempotency_key)"
                        )
                    )
                except Exception:
                    pass
        _checked_match_binds.add(bind_key)
    except Exception:
        _checked_match_binds.add(bind_key)


class SimulateRequest(BaseModel):
    home_squad: Optional[Dict[str, Any]] = None
    away_squad: Optional[Dict[str, Any]] = None
    user_id: Optional[int] = None
    rival_user_id: Optional[int] = None


class RecordMatchRequest(BaseModel):
    # Campos legacy aceptados como opcionales por compatibilidad con el frontend actual,
    # pero IGNORADOS por el servidor (la autoridad es la simulación server-side).
    rival_name: Optional[str] = None
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    formation: Optional[str] = None
    away_formation: Optional[str] = None
    events: Optional[List[Dict[str, Any]]] = None
    stats: Optional[Dict[str, Any]] = None
    mvp: Optional[Dict[str, Any]] = None
    squad_players: Optional[List[Optional[Dict[str, Any]]]] = None
    player_stats: Optional[Dict[str, Any]] = None
    user_id: Optional[int] = None
    rival_user_id: Optional[int] = None
    idempotency_key: Optional[str] = None


class SimpleRateLimiter:
    """Rate limiter en memoria thread-safe con ventana de enfriamiento y limpieza periódica."""

    def __init__(self, cooldown_seconds: float = 6.0, max_entries: int = 5000):
        self.cooldown_seconds = cooldown_seconds
        self.max_entries = max_entries
        self.records: Dict[str, float] = {}
        self.lock = threading.Lock()

    def check_and_update(self, key: str) -> Tuple[bool, float]:
        now = time.time()
        with self.lock:
            if len(self.records) > self.max_entries:
                cutoff = now - 3600.0
                self.records = {k: v for k, v in self.records.items() if v > cutoff}

            last_time = self.records.get(key, 0.0)
            elapsed = now - last_time
            if elapsed < self.cooldown_seconds:
                remaining = self.cooldown_seconds - elapsed
                return False, remaining

            self.records[key] = now
            return True, 0.0


# Instancias globales de protección anti-spam / anti-farming
_MATCH_RECORD_LIMITER = SimpleRateLimiter(cooldown_seconds=6.0)
_MATCH_SIMULATE_LIMITER = SimpleRateLimiter(cooldown_seconds=3.0)


def _assert_owner_or_forbid(requested_user_id: Optional[int], current_user: User) -> None:
    """Rechaza con 403 cualquier intento de operar sobre recursos de otro usuario."""
    if requested_user_id is not None and requested_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No tienes permisos para operar sobre recursos de otro usuario.",
        )


def _extract_idempotency_key(request: Request, body_key: Optional[str]) -> Optional[str]:
    """Obtiene y normaliza la clave de idempotencia desde el header Idempotency-Key o el body."""
    raw = request.headers.get("Idempotency-Key") or body_key
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key excede la longitud máxima permitida (128 caracteres).",
        )
    return cleaned


def _normalize_event_type(raw_type: str) -> str:
    t = (raw_type or "").lower().strip()
    mapping = {
        "goal": "GOL",
        "penalty-goal": "GOL",
        "save": "PARADA",
        "post": "DISPARO_POSTE",
        "crossbar": "DISPARO_POSTE",
        "foul": "FALTA",
        "freekick": "FALTA",
        "yellow-card": "TARJETA_AMARILLA",
        "red-card": "TARJETA_ROJA",
        "substitution": "CAMBIO",
    }
    return mapping.get(t, t.upper()[:50] or "EVENTO")


def _get_random_cpu_squad() -> Dict[str, Any]:
    if not CPU_TEAMS:
        return {
            "name": "Equipo Rival",
            "formation": "1-1-3-1",
            "players": [
                {"name": "Buffon", "role": "POR", "rating_general": 88, "rating_defensa": 30, "rating_fisico": 80, "rating_palmares": 85},
                {"name": "Beckenbauer", "role": "DEF", "rating_general": 90, "rating_defensa": 92, "rating_fisico": 85, "rating_palmares": 95},
                {"name": "Maradona", "role": "MC", "rating_general": 95, "rating_creacion": 98, "rating_tecnica": 99, "rating_fisico": 78, "rating_palmares": 98},
                {"name": "Cruyff", "role": "MC", "rating_general": 93, "rating_creacion": 95, "rating_tecnica": 96, "rating_fisico": 82, "rating_palmares": 95},
                {"name": "Pirlo", "role": "MC", "rating_general": 89, "rating_creacion": 94, "rating_tecnica": 93, "rating_fisico": 75, "rating_palmares": 90},
                {"name": "Pelé", "role": "DEL", "rating_general": 97, "rating_ataque": 98, "rating_tecnica": 97, "rating_fisico": 88, "rating_palmares": 99},
            ],
        }
    team = random.choice(CPU_TEAMS)
    return {
        "name": team["nombre_equipo"],
        "formation": team["formacion"],
        "players": [
            {
                "name": j["nombre"],
                "role": j.get("role") or j.get("posicion_base") or "MC",
                "posicion_base": j.get("posicion_base") or j.get("role") or "MC",
                "rating_general": j.get("media_juego") or j.get("rating_general") or 75,
                "rating_ataque": j.get("rating_ataque") or 70,
                "rating_defensa": j.get("rating_defensa") or 70,
                "rating_creacion": j.get("rating_creacion") or 70,
                "rating_tecnica": j.get("rating_tecnica") or 70,
                "rating_fisico": j.get("rating_fisico") or 80,
                "rating_palmares": j.get("rating_palmares") or 70,
            }
            for j in team.get("jugadores", [])
        ],
    }


def _load_user_active_squad_from_db(
    target_user: User,
    db: Session,
) -> Tuple[Optional[Plantilla], Optional[Dict[str, Any]], List[UserPlayer], List[UserPlayer]]:
    """
    Carga la plantilla activa oficial de un usuario directamente desde BD ('plantillas',
    'plantilla_jugadores', 'user_players', 'players') sin confiar en datos del cliente.
    Retorna (plantilla, squad_dict, starter_user_players, bench_user_players).
    """
    plantilla = (
        db.query(Plantilla)
        .filter(Plantilla.user_id == target_user.id, Plantilla.es_activa == True)  # noqa: E712
        .order_by(Plantilla.id.desc())
        .first()
    )
    if not plantilla:
        return None, None, [], []

    rows = (
        db.query(PlantillaJugador, UserPlayer, Player)
        .join(UserPlayer, PlantillaJugador.user_player_id == UserPlayer.id)
        .join(Player, PlantillaJugador.player_id == Player.id)
        .filter(PlantillaJugador.plantilla_id == plantilla.id)
        .order_by(PlantillaJugador.orden.asc())
        .all()
    )
    if not rows:
        return plantilla, None, [], []

    slots: List[Optional[Tuple[PlantillaJugador, UserPlayer, Player]]] = [None] * 10
    fallback_starters: List[Tuple[PlantillaJugador, UserPlayer, Player]] = []
    fallback_bench: List[Tuple[PlantillaJugador, UserPlayer, Player]] = []

    for row in rows:
        pj = row[0]
        pos_str = pj.posicion_cancha or ""
        placed = False
        if pos_str.startswith("SLOT_"):
            try:
                slot_idx = int(pos_str.split("SLOT_")[-1])
                if 0 <= slot_idx < 10 and slots[slot_idx] is None:
                    slots[slot_idx] = row
                    placed = True
            except ValueError:
                pass
        if not placed:
            if pj.es_titular:
                fallback_starters.append(row)
            else:
                fallback_bench.append(row)

    for s in fallback_starters:
        for i in range(6):
            if slots[i] is None:
                slots[i] = s
                break

    for b in fallback_bench:
        for i in range(6, 10):
            if slots[i] is None:
                slots[i] = b
                break

    starter_rows = [r for r in slots[:6] if r is not None]
    bench_rows = [r for r in slots[6:10] if r is not None]
    if len(starter_rows) < 6:
        return plantilla, None, [], []

    def _to_sim_player(p: Player, up: UserPlayer) -> Dict[str, Any]:
        return {
            "id": p.id,
            "name": p.nombre,
            "nombre": p.nombre,
            "role": p.posicion_base,
            "posicion_base": p.posicion_base,
            "energia": int(up.energia if up.energia is not None else 100),
            "rating_general": int(p.rating_general or p.media_juego or 75),
            "media_juego": int(p.media_juego or p.rating_general or 75),
            "rating_ataque": int(p.rating_ataque or 70),
            "rating_defensa": int(p.rating_defensa or 70),
            "rating_creacion": int(p.rating_creacion or 70),
            "rating_tecnica": int(p.rating_tecnica or 70),
            "rating_fisico": int(p.rating_fisico or 75),
            "rating_palmares": int(p.rating_palmares or 70),
        }

    ordered_players = [_to_sim_player(r[2], r[1]) for r in starter_rows] + [
        _to_sim_player(r[2], r[1]) for r in bench_rows
    ]
    squad_dict = {
        "name": target_user.team_name or plantilla.nombre or "Tu Equipo",
        "formation": plantilla.formacion or "1-2-2-1",
        "players": ordered_players,
    }
    starter_ups = [r[1] for r in starter_rows]
    bench_ups = [r[1] for r in bench_rows]
    return plantilla, squad_dict, starter_ups, bench_ups


def _resolve_rival_squad(
    rival_user_id: Optional[int],
    current_user: User,
    db: Session,
) -> Tuple[Optional[User], Optional[Plantilla], Dict[str, Any], str]:
    """
    Valida al rival especificado por rival_user_id o asigna CPU oficial del servidor.
    - Rechaza auto-partidos (400), rival inexistente (404) o rival sin plantilla activa válida (400).
    """
    if rival_user_id is None:
        cpu_squad = _get_random_cpu_squad()
        return None, None, cpu_squad, cpu_squad["name"]

    if rival_user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No puedes disputar un partido contra ti mismo.",
        )

    rival_user = db.query(User).filter(User.id == rival_user_id).first()
    if not rival_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="El rival especificado no existe.",
        )

    rival_plantilla, rival_squad, _, _ = _load_user_active_squad_from_db(rival_user, db)
    if not rival_plantilla or not rival_squad:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El rival especificado no posee una plantilla activa válida (mínimo 6 titulares).",
        )

    rival_label = rival_user.team_name or rival_plantilla.nombre or "Equipo Rival"
    return rival_user, rival_plantilla, rival_squad, rival_label


def _compute_server_mvp(
    sim_result: Dict[str, Any],
    home_squad: Dict[str, Any],
    away_squad: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str], Optional[float], str]:
    """Deriva el MVP exclusivamente de los eventos simulados en el servidor."""
    events = sim_result.get("events") or []
    goal_counts: Dict[Tuple[str, str], int] = {}
    save_counts: Dict[Tuple[str, str], int] = {}

    for ev in events:
        if ev.get("isPeriodBreak"):
            continue
        p_name = str(ev.get("player") or "").strip()
        side = "visitante" if ev.get("side") == "away" else "local"
        ev_type = str(ev.get("type") or "").lower()
        if not p_name:
            continue
        if ev_type in ("goal", "penalty-goal"):
            goal_counts[(p_name, side)] = goal_counts.get((p_name, side), 0) + 1
        elif ev_type == "save":
            save_counts[(p_name, side)] = save_counts.get((p_name, side), 0) + 1

    role_by_name: Dict[str, str] = {}
    for p in (home_squad.get("players") or []) + (away_squad.get("players") or []):
        if p.get("name"):
            role_by_name[p["name"]] = str(p.get("role") or p.get("posicion_base") or "MC")[:10]

    if goal_counts:
        (mvp_name, mvp_side), goals = max(goal_counts.items(), key=lambda kv: kv[1])
        mvp_rating = round(min(9.9, 7.6 + goals * 0.7), 1)
        return mvp_name[:120], role_by_name.get(mvp_name, "DEL"), mvp_rating, mvp_side

    if save_counts:
        (mvp_name, mvp_side), saves = max(save_counts.items(), key=lambda kv: kv[1])
        mvp_rating = round(min(9.5, 7.3 + saves * 0.4), 1)
        return mvp_name[:120], role_by_name.get(mvp_name, "POR"), mvp_rating, mvp_side

    first_home = (home_squad.get("players") or [{}])[0]
    fallback_name = str(first_home.get("name") or "Leyenda")[:120]
    fallback_role = str(first_home.get("role") or "MC")[:10]
    return fallback_name, fallback_role, 7.2, "local"


def _build_record_response(
    partido: Partido,
    user: User,
    previous_rank: Optional[int],
    current_rank: Optional[int],
    is_replay: bool = False,
    player_energies: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    if partido.resultado == "local":
        res_label = "VICTORIA"
    elif partido.resultado == "empate":
        res_label = "EMPATE"
    else:
        res_label = "DERROTA"

    rank_movement = "same"
    if previous_rank is not None and current_rank is not None:
        if current_rank < previous_rank:
            rank_movement = "up"
        elif current_rank > previous_rank:
            rank_movement = "down"

    return {
        "status": "recorded",
        "idempotent_replay": is_replay,
        "partido_id": partido.id,
        "idempotency_key": partido.idempotency_key,
        "user_id": user.id,
        "goles_local": partido.goles_local,
        "goles_visitante": partido.goles_visitante,
        "resultado": res_label,
        "variacion_elo": partido.variacion_elo_local,
        "nuevo_elo": user.elo_rating,
        "previous_rank": previous_rank,
        "current_rank": current_rank,
        "rank_movement": rank_movement,
        "visitante_user_id": partido.visitante_user_id,
        "plantilla_visitante_id": partido.plantilla_visitante_id,
        "mvp": {
            "name": partido.mvp_nombre,
            "role": partido.mvp_rol,
            "matchRating": partido.mvp_rating,
            "isRival": partido.mvp_equipo == "visitante",
        } if partido.mvp_nombre else None,
        "player_energies": player_energies if player_energies is not None else [],
        "record": {
            "partidos_jugados": user.partidos_jugados,
            "victorias": user.victorias,
            "empates": user.empates,
            "derrotas": user.derrotas,
        },
    }


@router.post("/record")
def record_finished_match(
    payload: RecordMatchRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Simula y registra de forma 100% server-authoritative un partido oficial en transacción atómica.
    Ignora marcadores, eventos, MVP, estadísticas y plantillas enviados por el cliente.
    Soporta idempotencia vía header 'Idempotency-Key' o 'payload.idempotency_key'.
    """
    _assert_owner_or_forbid(payload.user_id, current_user)
    _ensure_match_columns(db)

    # 1. Idempotencia evaluada ANTES del rate limiter para responder reintentos legítimos
    idem_key = _extract_idempotency_key(request, payload.idempotency_key)
    if idem_key:
        existing_match = (
            db.query(Partido)
            .filter(
                Partido.local_user_id == current_user.id,
                Partido.idempotency_key == idem_key,
            )
            .first()
        )
        if existing_match:
            current_rank = get_user_rank(db, current_user.id)
            return _build_record_response(
                existing_match,
                current_user,
                previous_rank=current_rank,
                current_rank=current_rank,
                is_replay=True,
            )

    # 2. Protección Anti-Spam / Rate Limiting (mínimo 6s entre partidos nuevos)
    rate_key = f"user_{current_user.id}"
    allowed, remaining = _MATCH_RECORD_LIMITER.check_and_update(rate_key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Anti-spam activo: espera {round(remaining, 1)}s antes de registrar otro partido.",
        )

    # 3. Cargar plantilla activa oficial del usuario autenticado desde BD
    plantilla_local, home_squad_db, starter_ups, bench_ups = _load_user_active_squad_from_db(
        current_user, db
    )
    if not plantilla_local or not home_squad_db:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Necesitas una plantilla activa con al menos 6 titulares guardados para disputar un partido.",
        )

    # 4. Validar rival (si viene rival_user_id) o asignar CPU del servidor
    rival_user, rival_plantilla, away_squad_db, rival_label = _resolve_rival_squad(
        payload.rival_user_id, current_user, db
    )

    # 5. Ejecutar simulación oficial 100% en servidor (ignorando datos del cliente)
    sim_result = simulation_service.simulate(home_squad_db, away_squad_db)
    home_score = int(sim_result["home_team"]["score"])
    away_score = int(sim_result["away_team"]["score"])

    if home_score > away_score:
        res_enum = "local"
        elo_var_local = 25
    elif home_score == away_score:
        res_enum = "empate"
        elo_var_local = 5
    else:
        res_enum = "visitante"
        elo_var_local = -15

    # BE-05: No alterar ELO ni récord de terceros en retos asíncronos
    elo_var_visitante = 0

    events_list = [e for e in (sim_result.get("events") or []) if not e.get("isPeriodBreak")]
    sim_stats = sim_result.get("stats") or {}
    pos_obj = sim_stats.get("possession") or {}
    shots_obj = sim_stats.get("shots") or {}

    pos_home = int(pos_obj.get("home") or 50)
    pos_away = max(0, 100 - pos_home)
    home_saves = sum(1 for e in events_list if e.get("side") == "home" and e.get("type") == "save")
    away_saves = sum(1 for e in events_list if e.get("side") == "away" and e.get("type") == "save")
    home_yellows = sum(1 for e in events_list if e.get("side") == "home" and e.get("type") == "yellow-card")
    away_yellows = sum(1 for e in events_list if e.get("side") == "away" and e.get("type") == "yellow-card")
    home_reds = sum(1 for e in events_list if e.get("side") == "home" and e.get("type") == "red-card")
    away_reds = sum(1 for e in events_list if e.get("side") == "away" and e.get("type") == "red-card")
    tiros_local = int(shots_obj.get("home") or 0)
    tiros_visitante = int(shots_obj.get("away") or 0)

    mvp_name, mvp_role, mvp_rating, mvp_side = _compute_server_mvp(
        sim_result, home_squad_db, away_squad_db
    )

    previous_rank = get_user_rank(db, current_user.id)

    # 6. Persistencia atómica (commit completo o rollback total)
    try:
        partido = Partido(
            idempotency_key=idem_key,
            local_user_id=current_user.id,
            visitante_user_id=rival_user.id if rival_user else None,
            nombre_visitante_ia=rival_label[:100],
            plantilla_local_id=plantilla_local.id,
            plantilla_visitante_id=rival_plantilla.id if rival_plantilla else None,
            formacion_local=(home_squad_db.get("formation") or "1-2-2-1")[:10],
            formacion_visitante=(away_squad_db.get("formation") or "1-2-2-1")[:10],
            goles_local=home_score,
            goles_visitante=away_score,
            resultado=res_enum,
            variacion_elo_local=elo_var_local,
            variacion_elo_visitante=elo_var_visitante,
            mvp_nombre=mvp_name,
            mvp_rol=mvp_role,
            mvp_rating=mvp_rating,
            mvp_equipo=mvp_side,
            posesion_local=pos_home,
            posesion_visitante=pos_away,
            tiros_local=tiros_local,
            tiros_visitante=tiros_visitante,
            atajadas_local=home_saves,
            atajadas_visitante=away_saves,
            amarillas_local=home_yellows,
            amarillas_visitante=away_yellows,
            rojas_local=home_reds,
            rojas_visitante=away_reds,
        )
        db.add(partido)
        db.flush()

        all_players = db.query(Player.id, Player.nombre).all()
        player_id_by_name = {p.nombre.lower(): p.id for p in all_players if p.nombre}
        home_goals_by_pid: Dict[int, int] = {}

        for ev in events_list:
            minute = max(0, min(120, int(ev.get("minute") or 0)))
            second = max(0, min(59, int(ev.get("second") or 0)))
            ev_type = _normalize_event_type(str(ev.get("type") or "EVENTO"))
            side = "visitante" if ev.get("side") == "away" else "local"
            p_name = str(ev.get("player") or "").strip()
            detail = str(ev.get("detail") or "").strip()
            desc = f"{p_name} - {detail}".strip(" -") or ev_type
            matched_pid = player_id_by_name.get(p_name.lower()) if p_name else None

            if side == "local" and ev_type == "GOL" and matched_pid:
                home_goals_by_pid[matched_pid] = home_goals_by_pid.get(matched_pid, 0) + 1

            db.add(
                EventoPartido(
                    partido_id=partido.id,
                    minuto=minute,
                    segundo=second,
                    tipo=ev_type,
                    descripcion=desc[:255],
                    equipo=side,
                    player_id=matched_pid,
                    jugador_nombre=p_name[:120] if p_name else None,
                )
            )

        # Actualizar récord competitivo y ELO únicamente del participante autenticado (current_user)
        current_elo = current_user.elo_rating if current_user.elo_rating is not None else 1000
        current_user.elo_rating = max(0, current_elo + elo_var_local)
        current_user.partidos_jugados = (current_user.partidos_jugados or 0) + 1
        if res_enum == "local":
            current_user.victorias = (current_user.victorias or 0) + 1
        elif res_enum == "empate":
            current_user.empates = (current_user.empates or 0) + 1
        else:
            current_user.derrotas = (current_user.derrotas or 0) + 1
        current_user.goles_favor = (current_user.goles_favor or 0) + home_score
        current_user.goles_contra = (current_user.goles_contra or 0) + away_score

        # Actualizar energía (BE-09: fórmula unificada con minutes_played reales) y estadísticas de club
        home_minutes_list = (sim_result.get("minutes_played") or {}).get("home") or []
        minutes_by_pid: Dict[int, int] = {}
        role_by_pid: Dict[int, str] = {}
        for m_entry in home_minutes_list:
            m_pid = m_entry.get("id")
            if m_pid is not None:
                minutes_by_pid[int(m_pid)] = int(m_entry.get("minutes_played") or 0)
                if m_entry.get("role"):
                    role_by_pid[int(m_pid)] = str(m_entry["role"])

        sim_player_meta_by_pid = {
            int(p["id"]): p for p in (home_squad_db.get("players") or []) if p.get("id") is not None
        }
        mvp_pid = player_id_by_name.get(mvp_name.lower()) if (mvp_name and mvp_side == "local") else None
        starter_pid_set = {up.player_id for up in starter_ups}
        player_energies_out: List[Dict[str, Any]] = []

        for up in starter_ups + bench_ups:
            meta = sim_player_meta_by_pid.get(up.player_id, {})
            if up.player_id in minutes_by_pid:
                mins_played = minutes_by_pid[up.player_id]
            else:
                mins_played = 90 if up.player_id in starter_pid_set else 0

            role = role_by_pid.get(up.player_id) or meta.get("role") or meta.get("posicion_base") or "MC"
            fisico = meta.get("rating_fisico", 75)

            energy_res = calculate_energy_change(
                current_energy=up.energia,
                minutes_played=mins_played,
                role=role,
                rating_fisico=fisico,
            )
            up.energia = energy_res.energia_final
            player_energies_out.append(
                {
                    "player_id": up.player_id,
                    "minutes_played": energy_res.minutos_jugados,
                    "energia_anterior": energy_res.energia_anterior,
                    "energia_final": energy_res.energia_final,
                    "cambio_neto": energy_res.cambio_neto,
                }
            )

            if mins_played > 0:
                up.partidos_club = (up.partidos_club or 0) + 1
                up.goles_club = (up.goles_club or 0) + home_goals_by_pid.get(up.player_id, 0)
                if away_score == 0:
                    up.vallas_invictas_club = (up.vallas_invictas_club or 0) + 1
                if mvp_pid and up.player_id == mvp_pid:
                    up.mvps_club = (up.mvps_club or 0) + 1

        # Recuperación unificada de jugadores vendidos en descanso fuera del club (0 minutos jugados)
        sold_players = (
            db.query(UserPlayer)
            .filter(UserPlayer.user_id == current_user.id, UserPlayer.en_club == False)  # noqa: E712
            .all()
        )
        if sold_players:
            sold_pids = [sp.player_id for sp in sold_players]
            sold_catalog = {
                p.id: p for p in db.query(Player).filter(Player.id.in_(sold_pids)).all()
            }
            for sp in sold_players:
                if (sp.partidos_cooldown or 0) > 0:
                    sp.partidos_cooldown = max(0, int(sp.partidos_cooldown) - 1)
                p_obj = sold_catalog.get(sp.player_id)
                sp_energy = calculate_energy_change(
                    current_energy=sp.energia,
                    minutes_played=0,
                    role=p_obj.posicion_base if p_obj else "MC",
                    rating_fisico=p_obj.rating_fisico if p_obj else 75,
                )
                sp.energia = sp_energy.energia_final

        db.commit()
    except IntegrityError:
        db.rollback()
        if idem_key:
            existing_match = (
                db.query(Partido)
                .filter(
                    Partido.local_user_id == current_user.id,
                    Partido.idempotency_key == idem_key,
                )
                .first()
            )
            if existing_match:
                current_rank = get_user_rank(db, current_user.id)
                return _build_record_response(
                    existing_match,
                    current_user,
                    previous_rank=current_rank,
                    current_rank=current_rank,
                    is_replay=True,
                )
        raise
    except Exception:
        db.rollback()
        raise

    db.refresh(current_user)
    invalidate_leaderboard_cache()
    current_rank = get_user_rank(db, current_user.id)

    return _build_record_response(
        partido,
        current_user,
        previous_rank=previous_rank,
        current_rank=current_rank,
        is_replay=False,
        player_energies=player_energies_out,
    )


@router.post("/simulate")
def simulate_match(
    request: Request,
    req: Optional[SimulateRequest] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ejecuta el motor de simulación 6v6 en servidor usando plantillas oficiales desde BD."""
    if req is not None:
        _assert_owner_or_forbid(req.user_id, current_user)

    rate_key = f"user_{current_user.id}"
    allowed, remaining = _MATCH_SIMULATE_LIMITER.check_and_update(rate_key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Anti-spam activo: espera {round(remaining, 1)}s antes de simular otro partido.",
        )

    plantilla_local, home_squad_db, _, _ = _load_user_active_squad_from_db(current_user, db)
    if not plantilla_local or not home_squad_db:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Necesitas una plantilla activa con al menos 6 titulares guardados para simular un partido.",
        )

    rival_user_id = req.rival_user_id if req else None
    _, _, away_squad_db, _ = _resolve_rival_squad(rival_user_id, current_user, db)

    sim_result = simulation_service.simulate(home_squad_db, away_squad_db)
    home_score = sim_result["home_team"]["score"]
    away_score = sim_result["away_team"]["score"]

    if home_score > away_score:
        res_type = "VICTORIA"
        pts = 25
        elo_var = 25
    elif home_score == away_score:
        res_type = "EMPATE"
        pts = 5
        elo_var = 5
    else:
        res_type = "DERROTA"
        pts = -15
        elo_var = -15

    mvp_name, _, _, _ = _compute_server_mvp(sim_result, home_squad_db, away_squad_db)

    sim_result["summary"] = {
        "result_type": res_type,
        "points_gained": pts,
        "elo_variation": elo_var,
        "mvp": mvp_name,
    }
    return sim_result


@router.get("/opponents")
def get_real_opponents(
    user_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retorna las plantillas activas de otros usuarios reales registrados en MySQL para Matchmaking P2P."""
    _assert_owner_or_forbid(user_id, current_user)

    query = (
        db.query(Plantilla)
        .join(User, User.id == Plantilla.user_id)
        .filter(Plantilla.es_activa == True, Plantilla.user_id != current_user.id)  # noqa: E712
    )

    plantillas = query.order_by(Plantilla.id.desc()).all()
    opponents = []
    for pl in plantillas:
        u = db.query(User).filter(User.id == pl.user_id).first()
        rows = (
            db.query(PlantillaJugador, Player)
            .join(Player, PlantillaJugador.player_id == Player.id)
            .filter(PlantillaJugador.plantilla_id == pl.id)
            .order_by(PlantillaJugador.orden.asc())
            .all()
        )
        players_list = []
        for pj, p in rows:
            players_list.append({
                "id": p.id,
                "name": p.nombre,
                "nombre": p.nombre,
                "role": p.posicion_base,
                "posicion_base": p.posicion_base,
                "rating_general": p.media_juego or p.rating_general or 75,
                "media_juego": p.media_juego or p.rating_general or 75,
                "rating_ataque": p.rating_ataque or 70,
                "rating_defensa": p.rating_defensa or 70,
                "rating_creacion": p.rating_creacion or 70,
                "rating_tecnica": p.rating_tecnica or 70,
                "rating_fisico": p.rating_fisico or 75,
                "rating_palmares": p.rating_palmares or 70,
                "es_titular": pj.es_titular,
                "posicion_cancha": pj.posicion_cancha,
                "precio": float(p.precio or 0.0),
                "image_filename": p.image_filename,
            })

        if len(players_list) >= 6:
            team_label = (u.team_name if u and u.team_name else pl.nombre) or "Equipo Rival"
            manager_label = (
                f"{u.nombre} {u.apellido}".strip()
                if u and (u.nombre or u.apellido)
                else (u.username if u else "Mánager Rival")
            )
            opponents.append({
                "id": pl.id,
                "user_id": u.id if u else None,
                "team_name": team_label,
                "name": team_label,
                "nombre_equipo": team_label,
                "manager_name": manager_label,
                "owner": manager_label,
                "avatar_url": u.photo_url if u else None,
                "photo_url": u.photo_url if u else None,
                "formation": pl.formacion or "1-2-2-1",
                "costo_total": float(pl.costo_total or 0.0),
                "players": players_list,
                "jugadores": players_list,
            })

    return {"count": len(opponents), "opponents": opponents, "teams": opponents}


@router.get("/cpu-opponents")
def get_cpu_opponents(
    user_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retorna los rivales reales registrados en MySQL para Matchmaking P2P."""
    res = get_real_opponents(user_id=user_id, current_user=current_user, db=db)
    return {"count": res["count"], "teams": res["opponents"]}


@router.get("/history")
def get_match_history(
    limit: int = Query(15, ge=1, le=50),
    user_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Retorna el historial de partidos del mánager autenticado desde MySQL ('partidos' + 'eventos_partido')."""
    _assert_owner_or_forbid(user_id, current_user)
    _ensure_match_columns(db)

    query = db.query(Partido).filter(Partido.local_user_id == current_user.id)
    partidos = query.order_by(Partido.id.desc()).limit(limit).all()

    history_list = []
    for p in partidos:
        eventos = (
            db.query(EventoPartido)
            .filter(EventoPartido.partido_id == p.id)
            .order_by(EventoPartido.minuto.asc(), EventoPartido.id.asc())
            .all()
        )
        if p.resultado == "local":
            res_label = "VICTORIA"
            res_type = "win"
            pts = p.variacion_elo_local if p.variacion_elo_local is not None else 25
        elif p.resultado == "empate":
            res_label = "EMPATE"
            res_type = "draw"
            pts = p.variacion_elo_local if p.variacion_elo_local is not None else 5
        else:
            res_label = "DERROTA"
            res_type = "loss"
            pts = p.variacion_elo_local if p.variacion_elo_local is not None else -15

        serialized_events = [
            {
                "minute": ev.minuto,
                "second": ev.segundo,
                "type": "goal" if ev.tipo == "GOL" else (
                    "save" if ev.tipo == "PARADA" else (
                        "yellow-card" if ev.tipo == "TARJETA_AMARILLA" else (
                            "red-card" if ev.tipo == "TARJETA_ROJA" else (
                                "substitution" if ev.tipo == "CAMBIO" else ev.tipo.lower()
                            )
                        )
                    )
                ),
                "tipo": ev.tipo,
                "side": "away" if ev.equipo == "visitante" else "home",
                "player": ev.jugador_nombre or "",
                "detail": ev.descripcion,
            }
            for ev in eventos
        ]

        history_list.append(
            {
                "id": p.id,
                "rival": p.nombre_visitante_ia or "Leyendas Rival",
                "opponent": p.nombre_visitante_ia or "Leyendas Rival",
                "homeScore": p.goles_local,
                "awayScore": p.goles_visitante,
                "score": f"{p.goles_local} - {p.goles_visitante}",
                "resultado": res_label,
                "resultType": res_type,
                "points": pts,
                "elo": p.variacion_elo_local,
                "homeTeam": {
                    "name": current_user.team_name or "Tu Equipo",
                    "score": p.goles_local,
                    "formation": p.formacion_local,
                },
                "awayTeam": {
                    "name": p.nombre_visitante_ia or "Leyendas Rival",
                    "score": p.goles_visitante,
                    "formation": p.formacion_visitante,
                },
                "mvp": {
                    "name": p.mvp_nombre,
                    "role": p.mvp_rol,
                    "matchRating": p.mvp_rating,
                    "isRival": p.mvp_equipo == "visitante",
                } if p.mvp_nombre else None,
                "stats": {
                    "homePossession": p.posesion_local,
                    "awayPossession": p.posesion_visitante,
                    "homeShots": p.tiros_local,
                    "awayShots": p.tiros_visitante,
                    "homeSaves": p.atajadas_local,
                    "awaySaves": p.atajadas_visitante,
                    "homeYellowCards": p.amarillas_local,
                    "awayYellowCards": p.amarillas_visitante,
                    "homeRedCards": p.rojas_local,
                    "awayRedCards": p.rojas_visitante,
                },
                "events": serialized_events,
                "fecha": p.fecha_partido.strftime("%H:%M") if p.fecha_partido else "Reciente",
                "relativeDate": p.fecha_partido.strftime("%d/%m/%Y") if p.fecha_partido else "Hoy",
            }
        )

    return {"history": history_list}
