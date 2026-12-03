"""
Rutas administrativas para el mantenimiento del catálogo de leyendas (ABM).
Todas las operaciones requieren autenticación JWT con rol 'admin'.
"""
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import require_admin_user
from app.models.match import Partido
from app.models.player import Player
from app.models.squad import Plantilla
from app.models.user import User
from app.schemas.player_schema import PlayerResponse

router = APIRouter(dependencies=[Depends(require_admin_user)])


class AdminPlayerCreate(BaseModel):
    nombre: str = Field(..., min_length=1, max_length=120)
    posicion: Literal["POR", "DEF", "MC", "DEL"] = "DEL"
    posicion_detalle: str = Field(default="Delantero", min_length=1, max_length=60)
    nacionalidad: str = Field(default="Desconocida", min_length=1, max_length=80)
    rating_ataque: int = Field(default=50, ge=0, le=99)
    rating_creacion: int = Field(default=50, ge=0, le=99)
    rating_defensa: int = Field(default=50, ge=0, le=99)
    rating_fisico: int = Field(default=50, ge=0, le=99)
    precio_mercado_mv: float = Field(default=20.0, gt=0)


class AdminPlayerUpdate(BaseModel):
    nombre: Optional[str] = Field(default=None, min_length=1, max_length=120)
    posicion: Optional[Literal["POR", "DEF", "MC", "DEL"]] = None
    posicion_detalle: Optional[str] = Field(default=None, min_length=1, max_length=60)
    nacionalidad: Optional[str] = Field(default=None, min_length=1, max_length=80)
    rating_ataque: Optional[int] = Field(default=None, ge=0, le=99)
    rating_creacion: Optional[int] = Field(default=None, ge=0, le=99)
    rating_defensa: Optional[int] = Field(default=None, ge=0, le=99)
    rating_fisico: Optional[int] = Field(default=None, ge=0, le=99)
    precio_mercado_mv: Optional[float] = Field(default=None, gt=0)


@router.get("/stats")
def get_admin_stats(db: Session = Depends(get_db)):
    """Estadísticas globales reales de uso del sistema para administradores."""
    total_users = db.scalar(select(func.count()).select_from(User)) or 0
    total_players = db.scalar(select(func.count()).select_from(Player)) or 0
    total_squads = db.scalar(select(func.count()).select_from(Plantilla)) or 0
    total_matches = db.scalar(select(func.count()).select_from(Partido)) or 0
    return {
        "total_users": int(total_users),
        "total_players": int(total_players),
        "total_squads": int(total_squads),
        "total_matches": int(total_matches),
    }


@router.post("", response_model=PlayerResponse, status_code=status.HTTP_201_CREATED)
def create_player(player_data: AdminPlayerCreate, db: Session = Depends(get_db)):
    """Da de alta una nueva leyenda en la base de datos."""
    avg_media = int(
        (
            player_data.rating_ataque
            + player_data.rating_creacion
            + player_data.rating_defensa
            + player_data.rating_fisico
        )
        / 4
    )
    new_player = Player(
        nombre=player_data.nombre.strip(),
        posicion_base=player_data.posicion,
        posicion_detalle=player_data.posicion_detalle.strip(),
        nacionalidad=player_data.nacionalidad.strip(),
        rating_ataque=player_data.rating_ataque,
        rating_creacion=player_data.rating_creacion,
        rating_defensa=player_data.rating_defensa,
        rating_fisico=player_data.rating_fisico,
        precio=player_data.precio_mercado_mv,
        media_juego=avg_media,
    )
    db.add(new_player)
    db.commit()
    db.refresh(new_player)
    return new_player


@router.put("/{player_id}", response_model=PlayerResponse)
def update_player(player_id: int, player_data: AdminPlayerUpdate, db: Session = Depends(get_db)):
    """Modifica los datos y ratings de una leyenda existente."""
    player = db.query(Player).filter(Player.id == player_id).first()
    if not player:
        raise HTTPException(status_code=404, detail="Leyenda no encontrada")

    if player_data.nombre is not None:
        player.nombre = player_data.nombre.strip()
    if player_data.posicion is not None:
        player.posicion_base = player_data.posicion
    if player_data.posicion_detalle is not None:
        player.posicion_detalle = player_data.posicion_detalle.strip()
    if player_data.nacionalidad is not None:
        player.nacionalidad = player_data.nacionalidad.strip()
    if player_data.rating_ataque is not None:
        player.rating_ataque = player_data.rating_ataque
    if player_data.rating_creacion is not None:
        player.rating_creacion = player_data.rating_creacion
    if player_data.rating_defensa is not None:
        player.rating_defensa = player_data.rating_defensa
    if player_data.rating_fisico is not None:
        player.rating_fisico = player_data.rating_fisico
    if player_data.precio_mercado_mv is not None:
        player.precio = player_data.precio_mercado_mv

    db.commit()
    db.refresh(player)
    return player


@router.delete("/{player_id}")
def delete_player(player_id: int, db: Session = Depends(get_db)):
    """Da de baja una leyenda del sistema."""
    player = db.query(Player).filter(Player.id == player_id).first()
    if not player:
        raise HTTPException(status_code=404, detail="Leyenda no encontrada")
    db.delete(player)
    db.commit()
    return {"message": "Leyenda eliminada correctamente"}