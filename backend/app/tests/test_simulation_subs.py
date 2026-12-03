"""
Pruebas del motor de simulación 6v6: carga de 4 suplentes (índices 6..9),
sustituciones escalonadas en el 2do tiempo, eventos 'substitution' y minutos jugados reales (BE-08).
"""

from app.services.simulation_service import SimulationService


def _make_squad(prefix: str, bench_energies=None, gk_energy: int = 100, gk_fisico: int = 85, include_bench: bool = True):
    if bench_energies is None:
        bench_energies = [100, 100, 100, 100]

    starters = [
        {"id": 1, "name": f"{prefix}_POR", "role": "POR", "rating_ataque": 30, "rating_creacion": 40, "rating_tecnica": 50, "rating_defensa": 88, "rating_fisico": gk_fisico, "rating_general": 88, "energia": gk_energy},
        {"id": 2, "name": f"{prefix}_DEF1", "role": "DEF", "rating_ataque": 50, "rating_creacion": 65, "rating_tecnica": 70, "rating_defensa": 90, "rating_fisico": 72, "rating_general": 88, "energia": 100},
        {"id": 3, "name": f"{prefix}_DEF2", "role": "DEF", "rating_ataque": 55, "rating_creacion": 68, "rating_tecnica": 72, "rating_defensa": 88, "rating_fisico": 85, "rating_general": 87, "energia": 100},
        {"id": 4, "name": f"{prefix}_MC1", "role": "MC", "rating_ataque": 80, "rating_creacion": 90, "rating_tecnica": 90, "rating_defensa": 70, "rating_fisico": 74, "rating_general": 90, "energia": 100},
        {"id": 5, "name": f"{prefix}_MC2", "role": "MC", "rating_ataque": 78, "rating_creacion": 88, "rating_tecnica": 88, "rating_defensa": 72, "rating_fisico": 88, "rating_general": 89, "energia": 100},
        {"id": 6, "name": f"{prefix}_DEL1", "role": "DEL", "rating_ataque": 94, "rating_creacion": 82, "rating_tecnica": 90, "rating_defensa": 40, "rating_fisico": 76, "rating_general": 92, "energia": 100},
    ]

    if not include_bench:
        return {"name": f"Club {prefix}", "formation": "1-2-2-1", "players": starters}

    bench = [
        {"id": 7, "name": f"{prefix}_SUB1", "role": "DEF", "rating_ataque": 60, "rating_creacion": 70, "rating_tecnica": 74, "rating_defensa": 85, "rating_fisico": 86, "rating_general": 84, "energia": bench_energies[0]},
        {"id": 8, "name": f"{prefix}_SUB2", "role": "MC", "rating_ataque": 78, "rating_creacion": 85, "rating_tecnica": 86, "rating_defensa": 68, "rating_fisico": 88, "rating_general": 85, "energia": bench_energies[1]},
        {"id": 9, "name": f"{prefix}_SUB3", "role": "DEL", "rating_ataque": 89, "rating_creacion": 78, "rating_tecnica": 85, "rating_defensa": 45, "rating_fisico": 87, "rating_general": 86, "energia": bench_energies[2]},
        {"id": 10, "name": f"{prefix}_SUB4", "role": "MC", "rating_ataque": 82, "rating_creacion": 86, "rating_tecnica": 87, "rating_defensa": 70, "rating_fisico": 90, "rating_general": 87, "energia": bench_energies[3]},
    ]
    return {"name": f"Club {prefix}", "formation": "1-2-2-1", "players": starters + bench}


# ============================================================================
# Casos positivos
# ============================================================================


def test_loads_all_4_reserves_executes_staggered_subs_and_tracks_minutes():
    sim = SimulationService()
    home = _make_squad("H")
    away = _make_squad("A")

    res = sim.simulate(home, away, seed=42)

    # 1. Los 4 suplentes (índices 6..9) están cargados en ambos bancos
    assert len(res["lineups"]["homeBench"]) == 4
    assert len(res["lineups"]["awayBench"]) == 4
    assert res["lineups"]["homeBench"][3]["name"] == "H_SUB4"
    assert res["lineups"]["awayBench"][3]["name"] == "A_SUB4"

    # 2. Se ejecutan 3 cambios escalonados por equipo en el 2do tiempo
    sub_events = [e for e in res["events"] if e.get("type") == "substitution"]
    home_sub_events = [e for e in sub_events if e["side"] == "home"]
    away_sub_events = [e for e in sub_events if e["side"] == "away"]

    assert [e["minute"] for e in home_sub_events] == [53, 67, 75]
    assert [e["minute"] for e in away_sub_events] == [57, 71, 80]
    assert len(res["substitutions"]["home"]) == 3
    assert len(res["substitutions"]["away"]) == 3

    # 3. Minutos jugados exactos diferenciando titulares completos, reemplazados, ingresados y sin ingresar
    home_min_by_name = {m["name"]: m["minutes_played"] for m in res["minutes_played"]["home"]}
    assert len(home_min_by_name) == 10
    assert home_min_by_name["H_POR"] == 90
    # Los 3 titulares con menor físico (DEF1=72, MC1=74, DEL1=76) salen en 53', 67' y 75'
    assert home_min_by_name["H_DEF1"] == 53
    assert home_min_by_name["H_MC1"] == 67
    assert home_min_by_name["H_DEL1"] == 75
    # Los otros 2 titulares de campo (DEF2=85, MC2=88) completan 90'
    assert home_min_by_name["H_DEF2"] == 90
    assert home_min_by_name["H_MC2"] == 90
    # Los 3 suplentes que ingresan juegan 90 - minuto de ingreso; el 4to suplente queda en 0'
    assert home_min_by_name["H_SUB1"] == 37
    assert home_min_by_name["H_SUB2"] == 23
    assert home_min_by_name["H_SUB3"] == 15
    assert home_min_by_name["H_SUB4"] == 0


def test_fourth_reserve_index_9_enters_when_earlier_reserve_has_low_energy():
    sim = SimulationService()
    # SUB1 tiene energia=50 (< 70), por lo que debe ser saltado y el 4to suplente (SUB4, índice 9) debe ingresar
    home = _make_squad("H", bench_energies=[50, 95, 95, 95])
    away = _make_squad("A")

    res = sim.simulate(home, away, seed=101)
    home_min_by_name = {m["name"]: m["minutes_played"] for m in res["minutes_played"]["home"]}
    home_sub_in_names = [s["playerIn"] for s in res["substitutions"]["home"]]

    assert home_sub_in_names == ["H_SUB2", "H_SUB3", "H_SUB4"]
    assert home_min_by_name["H_SUB1"] == 0
    assert home_min_by_name["H_SUB4"] == 15  # Ingresó en minuto 75' -> jugó 15 minutos


def test_simulation_is_reproducible_with_same_seed():
    sim = SimulationService()
    home = _make_squad("H")
    away = _make_squad("A")

    r1 = sim.simulate(home, away, seed=777)
    r2 = sim.simulate(home, away, seed=777)

    assert r1["home_team"]["score"] == r2["home_team"]["score"]
    assert r1["away_team"]["score"] == r2["away_team"]["score"]
    assert r1["events"] == r2["events"]
    assert r1["minutes_played"] == r2["minutes_played"]


# ============================================================================
# Casos negativos y límites
# ============================================================================


def test_simulation_without_bench_runs_cleanly_with_zero_subs():
    sim = SimulationService()
    home = _make_squad("H", include_bench=False)
    away = _make_squad("A", include_bench=False)

    res = sim.simulate(home, away, seed=15)

    assert res["lineups"]["homeBench"] == []
    assert res["lineups"]["awayBench"] == []
    assert res["substitutions"]["home"] == []
    assert res["substitutions"]["away"] == []
    assert all(m["minutes_played"] == 90 for m in res["minutes_played"]["home"])
    assert all(m["minutes_played"] == 90 for m in res["minutes_played"]["away"])


def test_all_reserves_below_70_energy_blocks_substitutions():
    sim = SimulationService()
    home = _make_squad("H", bench_energies=[69, 50, 40, 10])
    away = _make_squad("A", bench_energies=[69, 69, 69, 69])

    res = sim.simulate(home, away, seed=99)

    assert res["substitutions"]["home"] == []
    assert res["substitutions"]["away"] == []
    assert [e for e in res["events"] if e.get("type") == "substitution"] == []

    home_min = {m["name"]: m["minutes_played"] for m in res["minutes_played"]["home"]}
    for sub_name in ("H_SUB1", "H_SUB2", "H_SUB3", "H_SUB4"):
        assert home_min[sub_name] == 0


def test_goalkeeper_is_never_substituted_even_with_lowest_energy_and_fisico():
    sim = SimulationService()
    home = _make_squad("H", gk_energy=20, gk_fisico=30)
    away = _make_squad("A", gk_energy=15, gk_fisico=25)

    res = sim.simulate(home, away, seed=33)

    home_out_names = [s["playerOut"] for s in res["substitutions"]["home"]]
    away_out_names = [s["playerOut"] for s in res["substitutions"]["away"]]
    assert "H_POR" not in home_out_names
    assert "A_POR" not in away_out_names

    home_min = {m["name"]: m["minutes_played"] for m in res["minutes_played"]["home"]}
    away_min = {m["name"]: m["minutes_played"] for m in res["minutes_played"]["away"]}
    assert home_min["H_POR"] == 90
    assert away_min["A_POR"] == 90
