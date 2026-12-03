"""
Servicio centralizado de cálculo y actualización de ranking ELO y leaderboard (BE-10).

Fórmula oficial vigente (aprobada):
- ELO base inicial: 1000 puntos.
- Piso mínimo de ELO: 0 puntos (nunca negativo).
- Variación por resultado:
  - Victoria (goles_local > goles_visitante): +25
  - Empate   (goles_local == goles_visitante): +5
  - Derrota  (goles_local < goles_visitante): -15
- Criterio de ordenamiento del leaderboard:
  (elo_rating DESC, diferencia_gol DESC, victorias DESC, user_id ASC).
"""

from dataclasses import dataclass
import time
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.models.user import User

DEFAULT_ELO = 1000
MIN_ELO = 0
ELO_DELTA_WIN = 25
ELO_DELTA_DRAW = 5
ELO_DELTA_LOSS = -15
DEFAULT_PRESUPUESTO = 150.0

_LEADERBOARD_CACHE: Dict[str, Any] = {"data": None, "timestamp": 0.0}
_LEADERBOARD_TTL = 30.0


@dataclass(frozen=True)
class EloCalculationResult:
    resultado_enum: str   # "local" | "empate" | "visitante"
    resultado_label: str  # "VICTORIA" | "EMPATE" | "DERROTA"
    elo_anterior: int
    variacion_elo: int
    nuevo_elo: int


def calculate_match_elo(
    current_elo: Optional[int],
    home_score: int,
    away_score: int,
) -> EloCalculationResult:
    """
    Calcula de forma pura y determinista el resultado, la variación y el nuevo ELO
    acotado al piso mínimo MIN_ELO (0).
    """
    base_elo = max(MIN_ELO, int(current_elo if current_elo is not None else DEFAULT_ELO))

    if home_score > away_score:
        res_enum = "local"
        res_label = "VICTORIA"
        delta = ELO_DELTA_WIN
    elif home_score == away_score:
        res_enum = "empate"
        res_label = "EMPATE"
        delta = ELO_DELTA_DRAW
    else:
        res_enum = "visitante"
        res_label = "DERROTA"
        delta = ELO_DELTA_LOSS

    nuevo_elo = max(MIN_ELO, base_elo + delta)
    return EloCalculationResult(
        resultado_enum=res_enum,
        resultado_label=res_label,
        elo_anterior=base_elo,
        variacion_elo=delta,
        nuevo_elo=nuevo_elo,
    )


def default_elo_delta_for_result(resultado_enum: str) -> int:
    """Devuelve la variación de ELO por defecto según el enum de resultado ('local'|'empate'|'visitante')."""
    if resultado_enum == "local":
        return ELO_DELTA_WIN
    if resultado_enum == "empate":
        return ELO_DELTA_DRAW
    return ELO_DELTA_LOSS


def user_rank_sort_key(user: User) -> Tuple[int, int, int, int]:
    """Clave de ordenamiento del leaderboard (mayor a menor)."""
    return (
        max(MIN_ELO, user.elo_rating if user.elo_rating is not None else DEFAULT_ELO),
        (user.goles_favor or 0) - (user.goles_contra or 0),
        user.victorias or 0,
        -(user.id or 0),
    )


def compute_rank_movement(
    previous_rank: Optional[int],
    current_rank: Optional[int],
) -> str:
    """Calcula la tendencia ('up' | 'down' | 'same') entre la posición previa y la actual."""
    if previous_rank is not None and current_rank is not None:
        if current_rank < previous_rank:
            return "up"
        if current_rank > previous_rank:
            return "down"
    return "same"


def invalidate_leaderboard_cache() -> None:
    """Invalida la caché en memoria del leaderboard."""
    _LEADERBOARD_CACHE["data"] = None
    _LEADERBOARD_CACHE["timestamp"] = 0.0


def get_user_rank(db: Session, user_id: int) -> Optional[int]:
    """Obtiene la posición actual (1-based) de un usuario en la clasificación general."""
    users = db.query(User).all()
    users.sort(key=user_rank_sort_key, reverse=True)
    return next(
        (position for position, user in enumerate(users, start=1) if user.id == user_id),
        None,
    )


def build_leaderboard(db: Session) -> Dict[str, Any]:
    """Construye la tabla general de posiciones desde BD ordenada por ELO, diferencia de gol y victorias."""
    users = db.query(User).all()
    # Ordenar en Python para evitar errores de MySQL/TiDB (1690 BIGINT UNSIGNED out of range en resta)
    users.sort(key=user_rank_sort_key, reverse=True)
    leaderboard: List[Dict[str, Any]] = [
        {
            "position": idx + 1,
            "user_id": u.id,
            "email": u.email,
            "manager_name": f"{u.nombre} {u.apellido}".strip(),
            "team_name": u.team_name,
            "elo_rating": max(MIN_ELO, u.elo_rating if u.elo_rating is not None else DEFAULT_ELO),
            "partidos_jugados": u.partidos_jugados or 0,
            "has_played": bool((u.partidos_jugados or 0) > 0),
            "victorias": u.victorias or 0,
            "empates": u.empates or 0,
            "derrotas": u.derrotas or 0,
            "goles_favor": u.goles_favor or 0,
            "goles_contra": u.goles_contra or 0,
            "diferencia_gol": (u.goles_favor or 0) - (u.goles_contra or 0),
            "presupuesto": float(u.presupuesto if u.presupuesto is not None else DEFAULT_PRESUPUESTO),
            "photo_url": u.photo_url,
        }
        for idx, u in enumerate(users)
    ]
    return {"count": len(leaderboard), "leaderboard": leaderboard}


def get_leaderboard_cached(db: Session) -> Dict[str, Any]:
    """Retorna el leaderboard usando caché en memoria con TTL de 30s."""
    now = time.time()
    if _LEADERBOARD_CACHE["data"] and (now - _LEADERBOARD_CACHE["timestamp"] < _LEADERBOARD_TTL):
        return _LEADERBOARD_CACHE["data"]
    result = build_leaderboard(db)
    _LEADERBOARD_CACHE["data"] = result
    _LEADERBOARD_CACHE["timestamp"] = now
    return result


class RankingService:
    """Fachada orientada a objetos para cálculo y actualización de ranking ELO."""

    def calculate_match_elo(
        self,
        current_elo: Optional[int],
        home_score: int,
        away_score: int,
    ) -> EloCalculationResult:
        return calculate_match_elo(current_elo, home_score, away_score)

    def apply_match_result_to_user(
        self,
        user: User,
        home_score: int,
        away_score: int,
    ) -> EloCalculationResult:
        """
        Aplica en memoria la variación de ELO y el récord competitivo (PJ/V/E/D/GF/GC)
        exclusivamente sobre el usuario participante, sin hacer commit (el llamador controla la transacción).
        """
        calc = calculate_match_elo(user.elo_rating, home_score, away_score)
        user.elo_rating = calc.nuevo_elo
        user.partidos_jugados = (user.partidos_jugados or 0) + 1
        if calc.resultado_enum == "local":
            user.victorias = (user.victorias or 0) + 1
        elif calc.resultado_enum == "empate":
            user.empates = (user.empates or 0) + 1
        else:
            user.derrotas = (user.derrotas or 0) + 1
        user.goles_favor = (user.goles_favor or 0) + int(home_score)
        user.goles_contra = (user.goles_contra or 0) + int(away_score)
        return calc

    def update_ranking(self, db: Session, user_id: int, points: int) -> Optional[User]:
        """Ajusta el ELO de un usuario respetando el piso mínimo MIN_ELO (sin commit)."""
        user = db.query(User).filter(User.id == user_id).first()
        if not user:
            return None
        base_elo = max(MIN_ELO, int(user.elo_rating if user.elo_rating is not None else DEFAULT_ELO))
        user.elo_rating = max(MIN_ELO, base_elo + int(points))
        return user

    def get_user_rank(self, db: Session, user_id: int) -> Optional[int]:
        return get_user_rank(db, user_id)

    def get_leaderboard(self, db: Session) -> Dict[str, Any]:
        return get_leaderboard_cached(db)

    def invalidate_cache(self) -> None:
        invalidate_leaderboard_cache()


ranking_service = RankingService()
