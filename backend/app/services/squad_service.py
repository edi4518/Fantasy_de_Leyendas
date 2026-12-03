"""
Servicio de negocio para validación y gestión de plantillas (BE-07).
Garantiza de forma estricta:
- Composición exacta de 10 jugadores únicos (6 titulares + 4 suplentes).
- Formación perteneciente a las 6 formaciones tácticas oficiales 6v6.
- Tope salarial máximo de 150.00M calculado con Decimal desde los precios reales en BD.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.player import Player

MAX_BUDGET = Decimal("150.00")
REQUIRED_SQUAD_SIZE = 10
REQUIRED_STARTERS = 6
REQUIRED_RESERVES = 4
VALID_FORMATIONS = frozenset(
    {
        "1-2-2-1",
        "1-2-1-2",
        "1-1-2-2",
        "1-3-1-1",
        "1-1-3-1",
        "1-1-1-3",
    }
)


def _to_money(value: Any) -> Decimal:
    return Decimal(str(value if value is not None else 0)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


@dataclass
class ValidatedSquad:
    formation: str
    entries: List[Tuple[int, Player, bool]]
    total_cost: Decimal
    remaining_budget: Decimal


class SquadService:
    """Validador autoritativo de composición, formación y presupuesto de plantillas."""

    def validate_budget(self, total_cost: Any) -> bool:
        """Verifica con precisión Decimal si el costo total no supera los 150.00 Millones."""
        return _to_money(total_cost) <= MAX_BUDGET

    def validate_formation(self, formation: Optional[str]) -> str:
        """Valida que la formación pertenezca a las 6 formaciones oficiales 6v6."""
        cleaned = (formation or "").strip()
        if cleaned not in VALID_FORMATIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Formación inválida '{cleaned}'. "
                    f"Formaciones permitidas: {', '.join(sorted(VALID_FORMATIONS))}."
                ),
            )
        return cleaned

    def validate_squad_submission(
        self,
        raw_players: Optional[List[Optional[Dict[str, Any]]]],
        formation: Optional[str],
        db: Session,
    ) -> ValidatedSquad:
        """
        Valida estrictamente la composición 6+4 (10 jugadores únicos existentes en BD),
        la formación oficial y el presupuesto máximo de 150.00M usando precios reales en BD.
        """
        valid_formation = self.validate_formation(formation)

        if not isinstance(raw_players, list) or len(raw_players) != REQUIRED_SQUAD_SIZE:
            count = len(raw_players) if isinstance(raw_players, list) else 0
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"La plantilla debe contener exactamente {REQUIRED_SQUAD_SIZE} jugadores "
                    f"({REQUIRED_STARTERS} titulares y {REQUIRED_RESERVES} suplentes); recibidos: {count}."
                ),
            )

        parsed_slots: List[Tuple[int, int, bool]] = []
        seen_ids = set()

        for idx, slot in enumerate(raw_players):
            if not slot or not isinstance(slot, dict):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"El slot {idx} de la plantilla está vacío o tiene formato inválido.",
                )

            raw_pid = slot.get("id")
            if raw_pid is None or isinstance(raw_pid, bool):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"El slot {idx} no contiene un id de jugador válido.",
                )
            try:
                pid = int(raw_pid)
            except (ValueError, TypeError):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"El slot {idx} contiene un id de jugador no numérico.",
                )
            if pid <= 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"El slot {idx} contiene un id de jugador inválido ({pid}).",
                )
            if pid in seen_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Jugador duplicado en la plantilla (id={pid}). Los 10 jugadores deben ser únicos.",
                )
            seen_ids.add(pid)

            if "es_titular" in slot and slot["es_titular"] is not None:
                es_titular = bool(slot["es_titular"])
            elif "is_starter" in slot and slot["is_starter"] is not None:
                es_titular = bool(slot["is_starter"])
            else:
                es_titular = idx < REQUIRED_STARTERS

            parsed_slots.append((idx, pid, es_titular))

        starters_count = sum(1 for _, _, is_st in parsed_slots if is_st)
        reserves_count = REQUIRED_SQUAD_SIZE - starters_count
        if starters_count != REQUIRED_STARTERS or reserves_count != REQUIRED_RESERVES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Composición inválida: se requieren exactamente {REQUIRED_STARTERS} titulares "
                    f"y {REQUIRED_RESERVES} suplentes (recibidos: {starters_count} titulares y {reserves_count} suplentes)."
                ),
            )

        # Resolver todos los jugadores contra el catálogo oficial en BD (nunca confiar en precios del cliente)
        db_players = db.query(Player).filter(Player.id.in_(seen_ids)).all()
        players_by_id = {p.id: p for p in db_players}

        entries: List[Tuple[int, Player, bool]] = []
        total_cost = Decimal("0.00")

        for idx, pid, es_titular in parsed_slots:
            player_db = players_by_id.get(pid)
            if not player_db:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"El jugador con id={pid} no existe en el catálogo oficial.",
                )
            total_cost += _to_money(player_db.precio)
            entries.append((idx, player_db, es_titular))

        total_cost = total_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if total_cost > MAX_BUDGET:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"El costo total de la plantilla ({total_cost}M) supera el límite salarial "
                    f"de {MAX_BUDGET}M."
                ),
            )

        remaining_budget = (MAX_BUDGET - total_cost).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        return ValidatedSquad(
            formation=valid_formation,
            entries=entries,
            total_cost=total_cost,
            remaining_budget=remaining_budget,
        )


squad_service = SquadService()
