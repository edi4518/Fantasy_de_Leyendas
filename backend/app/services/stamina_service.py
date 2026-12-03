"""
Servicio de dominio para cálculo autoritativo de energía (Stamina) post-partido (BE-09).
Alineado con la fórmula vigente de src/services/stamina-service.js:
- Si minutos_jugados > 0: desgaste proporcional a minutos, rol táctico y rating_fisico.
- Si minutos_jugados == 0: recuperación proporcional al rating_fisico.
- Energía persistida siempre como entero acotado al rango [0, 100].
"""

from dataclasses import dataclass
from typing import Optional

MODIFICADORES_POSICION = {
    "POR": 0.35,
    "DEF": 1.05,
    "DEL": 1.10,
    "MC": 1.20,
}

DESGASTE_BASE_90_MIN = 14.0
RECUPERACION_BASE_90_MIN = 35.0


@dataclass(frozen=True)
class EnergyChangeResult:
    energia_anterior: int
    energia_final: int
    cambio_neto: float
    desgaste: float
    recuperacion: float
    minutos_jugados: int
    minutos_descansados: int


def calculate_energy_change(
    current_energy: Optional[int],
    minutes_played: int,
    role: Optional[str] = "MC",
    rating_fisico: Optional[int] = 75,
) -> EnergyChangeResult:
    """
    Calcula el cambio neto de energía y la energía final entera en [0, 100]
    a partir de los minutos reales disputados (0..90), rol táctico y rating_fisico.
    """
    jugados = max(0, min(90, int(minutes_played or 0)))
    descansados = 90 - jugados

    try:
        raw_fisico = float(rating_fisico if rating_fisico is not None else 75)
    except (ValueError, TypeError):
        raw_fisico = 75.0
    fisico = max(1.0, min(99.0, raw_fisico if raw_fisico > 0 else 75.0))

    raw_role = (role or "MC").strip().upper()
    mod_posicion = MODIFICADORES_POSICION.get(raw_role, 1.0)

    if jugados > 0:
        mod_fisico = 100.0 / fisico
        desgaste = (DESGASTE_BASE_90_MIN * mod_posicion) * mod_fisico * (jugados / 90.0)
        recuperacion = 0.0
    else:
        recuperacion = RECUPERACION_BASE_90_MIN * (fisico / 75.0)
        desgaste = 0.0

    cambio_neto = round(recuperacion - desgaste, 1)

    if current_energy is None:
        energia_actual = 100
    else:
        try:
            energia_actual = max(0, min(100, int(round(float(current_energy)))))
        except (ValueError, TypeError):
            energia_actual = 100

    energia_final_float = max(0.0, min(100.0, float(energia_actual) + cambio_neto))
    energia_final = max(0, min(100, int(round(energia_final_float))))

    return EnergyChangeResult(
        energia_anterior=energia_actual,
        energia_final=energia_final,
        cambio_neto=cambio_neto,
        desgaste=round(desgaste, 1),
        recuperacion=round(recuperacion, 1),
        minutos_jugados=jugados,
        minutos_descansados=descansados,
    )
