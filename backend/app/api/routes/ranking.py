"""
Rutas para el ranking general de directores técnicos y puntos de temporada (ELO y diferencia de gol en MySQL).
Delega la lógica de ordenamiento, cálculo y caché en app.services.ranking_service (BE-10).
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services.ranking_service import (
    get_leaderboard_cached,
    get_user_rank,
    invalidate_leaderboard_cache,
)

router = APIRouter()


@router.get("/leaderboard")
def get_leaderboard(db: Session = Depends(get_db)):
    """Retorna la tabla general de posiciones de los mánagers registrados ordenados por ELO y diferencia de gol."""
    return get_leaderboard_cached(db)
