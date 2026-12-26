"""Catalogue d'algorithmes (lot P2-b) : heuristiques, SALBP exact, ligne en U,
multi-variantes, ligne bilatérale, API. Les chiffres FPA-01 / chemise ML-MC sont ceux
de l'application Flutter (docs/MIXED_MODEL.md du dépôt Flutter)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from engine.models import LineBalancingProblem, Operation
from engine.parsers import parse_sam_file
from engine.solvers import list_algorithms, registry, run_algorithm
from engine.solvers.rpw_solver import solve_rpw, solve_with_priority

ortools = pytest.importorskip("ortools")

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "samples"


def _problem(d: dict, cycle=None) -> LineBalancingProblem:
    from api.conversion import to_engine_problem
    from api.schemas import ProblemIn
    p = to_engine_problem(ProblemIn.model_validate(d))
    if cycle is not None:
        p.target_cycle_time = cycle
    return p


def _json(rel: str) -> dict:
    return json.loads((SAMPLES / rel).read_text(encoding="utf-8"))


def chemise(cycle=1.5) -> LineBalancingProblem:
    ops = parse_sam_file(SAMPLES / "sam_chemise_homme.csv")
    return LineBalancingProblem(name="chemise", target_cycle_time=cycle, operations=ops, workstations=[], workers=[])


# ------------------------------------------------------------------ non-régression
def test_registry_and_rpw_default_unchanged():
    assert registry.names() == ["cp_sat", "rpw"]
    p = chemise()
    a, b = solve_rpw(p), solve_with_priority(p, None)
    assert a.operation_assignments == b.operation_assignments
    assert (a.stations_used, a.efficiency, a.solver_used) == (13, 84.6, "RPW")


def test_catalog_lists_algorithms_with_sectors_and_params():
    algos = {a["name"]: a for a in list_algorithms()}
    for n in ("rpw", "cp_sat", "lcr", "kilbridge_wester", "comsoal", "annealing", "salbp_cpsat",
              "u_line", "mixed_model", "two_sided"):
        assert n in algos and algos[n]["sectors"] and algos[n]["problem_type"]
    assert any(p["name"] == "tolerance" for p in algos["mixed_model"]["params"])
    with pytest.raises(KeyError):
        run_algorithm("inconnu", chemise())
    with pytest.raises(ValueError):
        run_algorithm("comsoal", chemise(), {"iterations": 0})


# ------------------------------------------------------------------ heuristiques textiles
@pytest.mark.parametrize("name,label", [("lcr", "LCR"), ("kilbridge_wester", "KILBRIDGE-WESTER"),
                                        ("comsoal", "COMSOAL"), ("annealing", "RECUIT")])
def test_heuristics_feasible_and_deterministic(name, label):
    p = chemise()
    r1, _ = run_algorithm(name, p, {"iterations": 10} if name in ("comsoal", "annealing") else {})
    r2, _ = run_algorithm(name, chemise(), {"iterations": 10} if name in ("comsoal", "annealing") else {})
    assert r1.success and r1.solver_used == label
    assert r1.stations_used == 13 and r1.efficiency == 84.6
    assert r1.operation_assignments == r2.operation_assignments


def test_annealing_never_worse_than_rpw():
    d = json.loads((ROOT.parent / "textile-balancer-flutter/test/fixtures/engine/veste_homme_c150.json")
                   .read_text()) if (ROOT.parent / "textile-balancer-flutter").exists() else None
    p = _problem(d["problem"]) if d else LineBalancingProblem(
        name="veste", target_cycle_time=1.5, operations=parse_sam_file(SAMPLES / "sam_veste_homme.csv"),
        workstations=[], workers=[])
    base = solve_rpw(copy.deepcopy(p))
    r, _ = run_algorithm("annealing", p, {"iterations": 40})
    assert r.success and r.stations_used <= base.stations_used


# ------------------------------------------------------------------ SALBP exact / ligne en U
JACKSON_OPT = {7: 8, 9: 6, 10: 5, 13: 4, 14: 4, 21: 3}  # Scholl (1993), JACKSON


@pytest.mark.parametrize("c,opt", sorted(JACKSON_OPT.items()))
def test_salbp1_jackson_published_optima(c, opt):
    p = _problem(_json("secteurs/jackson_salbp.json"), cycle=c)
    r, _ = run_algorithm("salbp_cpsat", p)
    assert r.success and r.stations_used == opt and r.status == "OPTIMAL"
    u, _ = run_algorithm("u_line", _problem(_json("secteurs/jackson_salbp.json"), cycle=c))
    assert u.success and u.stations_used <= opt  # une ligne en U n'est jamais moins bonne


def test_salbp2_and_e_jackson():
    p = _problem(_json("secteurs/jackson_salbp.json"))
    r, _ = run_algorithm("salbp_cpsat", p, {"mode": "2", "stations": 5})
    assert r.success and r.actual_cycle_time == 10 and r.problem.target_cycle_time == 10
    r, _ = run_algorithm("salbp_cpsat", _problem(_json("secteurs/jackson_salbp.json")), {"mode": "2", "stations": 3})
    assert r.success and r.actual_cycle_time == 16
    e, _ = run_algorithm("salbp_cpsat", _problem(_json("secteurs/jackson_salbp.json")), {"mode": "E"})
    assert e.success and (e.stations_used, e.actual_cycle_time) == (5, 10)
    bad, _ = run_algorithm("salbp_cpsat", p, {"mode": "2"})
    assert not bad.success


def _check_u(r, problem):
    """Chaque poste du U = ops de l'aller puis du retour ; vérifie qu'un ordre de positions existe."""
    C = r.problem.target_cycle_time
    ops = {o.id: o for o in problem.operations}
    assert sorted(o for sd in r.station_details for o in sd["operations"]) == sorted(ops)
    for sd in r.station_details:
        assert sum(ops[o].duration for o in sd["operations"]) <= C + 1e-9


def test_u_line_beats_straight_on_jackson_c7_and_chemise():
    p = _problem(_json("secteurs/jackson_salbp.json"), cycle=7)
    u, _ = run_algorithm("u_line", p)
    assert u.success and u.stations_used == 7  # 8 en ligne droite
    _check_u(u, p)
    c, _ = run_algorithm("u_line", chemise())
    assert c.success and c.stations_used == 12  # 13 en ligne droite


# ------------------------------------------------------------------ multi-variantes (parité Flutter)
def _fpa(**kw) -> tuple:
    d = _json("multi/fpa01_cablage.json")
    d.update(kw)
    return _problem(d), d


def test_mixed_fpa01_average_rpw_parity_with_flutter_and_sequence():
    p, d = _fpa()
    r, x = run_algorithm("mixed_model", p, {"mode": "moyenne", "method": "rpw"}, problem_extra=d)
    a = x["analysis"]
    assert r.success and r.stations_used == 10
    assert a["weighted_efficiency"] == 84.63
    assert a["variant_efficiency"] == {"BASE": 75.11, "CONF": 90.89, "PREM": 101.78}
    assert [f"P{o['station']}/{o['variant']}+{o['excess']:.3f}" for o in a["overloads"]] == \
        ["P2/PREM+17.000", "P4/PREM+12.000", "P5/CONF+22.000", "P5/PREM+22.000"]
    assert a["horizontal_deviation"] == 4.7365
    s = x["sequencing"]
    assert s["minimum_part_set"] == {"BASE": 10, "CONF": 7, "PREM": 3}
    assert " ".join(s["leveled"]["sequence"]) == ("CONF BASE CONF BASE PREM BASE CONF BASE CONF BASE PREM BASE "
                                                  "BASE CONF CONF BASE PREM BASE BASE CONF")
    assert s["leveled"]["total_utility_work"] == 239.5 and s["batch"]["total_utility_work"] == 293.5
    assert s["leveled"]["utility_work"][4] == 179.5


def test_mixed_fpa01_cpsat_modes():
    p, d = _fpa()
    r, x = run_algorithm("mixed_model", p, {"mode": "moyenne"}, problem_extra=d)
    assert r.success and r.stations_used == 10 and x["analysis"]["weighted_efficiency"] == 84.63
    p, d = _fpa()
    r, x = run_algorithm("mixed_model", p, {}, problem_extra=d)  # mode de la gamme : par_variante
    a = x["analysis"]
    assert x["mode"] == "par_variante" and r.success and r.status == "OPTIMAL"
    assert r.stations_used == 11 and a["weighted_efficiency"] == 76.94 and a["overloads"] == []
    assert a["variant_efficiency"] == {"BASE": 68.28, "CONF": 82.63, "PREM": 92.53}
    assert max(max(ld.values()) for ld in a["loads"]) <= 45 + 1e-9
    p, d = _fpa(variant_tolerance=1.1)
    r, x = run_algorithm("mixed_model", p, {}, problem_extra=d)
    assert r.stations_used == 11 and max(max(ld.values()) for ld in x["analysis"]["loads"]) <= 49.5 + 1e-9


def test_mixed_fpa01_ten_stations_infeasible_and_mmalbp2():
    p, d = _fpa(max_stations=10)
    r, _ = run_algorithm("mixed_model", p, {"mode": "par_variante"}, problem_extra=d)
    assert not r.success and r.status == "INFEASIBLE"
    p, d = _fpa()
    r, x = run_algorithm("mixed_model", p, {"mode": "par_variante", "stations": 10}, problem_extra=d)
    assert r.success and r.stations_used == 10 and r.problem.target_cycle_time == 55.0
    assert x["analysis"]["overloads"] == []
    p, d = _fpa()
    r, _ = run_algorithm("mixed_model", p, {"mode": "moyenne", "stations": 9}, problem_extra=d)
    assert r.success and r.stations_used == 9 and r.problem.target_cycle_time <= 50.0


def test_mixed_chemise_ml_mc():
    d = _json("multi/chemise_ml_mc.json")
    r, x = run_algorithm("mixed_model", _problem(d), {"mode": "moyenne", "method": "rpw"}, problem_extra=d)
    a = x["analysis"]
    assert r.stations_used == 13 and a["weighted_efficiency"] == 81.74
    assert a["variant_efficiency"] == {"ML": 84.62, "MC": 77.44}
    assert a["overloaded_stations"] == [7] and a["max_overload"]["ML"] == 0.3333
    assert x["sequencing"]["leveled"]["sequence"] == ["ML", "MC", "ML", "MC", "ML"]
    r, x = run_algorithm("mixed_model", _problem(d), {"mode": "par_variante"}, problem_extra=d)
    assert r.success and r.stations_used == 13 and x["analysis"]["overloads"] == []
    assert x["analysis"]["weighted_efficiency"] == 81.74


def test_goal_chasing_quantities():
    from engine.mixed_model import batch_sequence, minimum_part_set, sequence_goal_chasing
    d = {"A": 6, "B": 4, "C": 2}
    assert minimum_part_set(d) == {"A": 3, "B": 2, "C": 1}
    s = sequence_goal_chasing(d)
    assert len(s) == 12 and s[:6] == s[6:] and "".join(s[:6]) == "ABACBA"
    assert batch_sequence({"A": 2, "B": 1}) == ["A", "A", "B"]
    assert sequence_goal_chasing({"A": 0}) == []


# ------------------------------------------------------------------ ligne bilatérale
def _check_two_sided(r, d):
    C = r.problem.target_cycle_time
    info = {o["id"]: o for o in d["operations"]}
    where = {}
    for sd in r.station_details:
        side = info_side = sd["side"]
        sched = sd["schedule"]
        for x in sched:
            o = info[x["operation"]]
            assert o["side"] in ("E", info_side)
            assert x["end"] <= C + 1e-9
            where[x["operation"]] = (sd["position"], side, x["start"], x["end"])
        for a, b in zip(sorted(sched, key=lambda s: s["start"]), sorted(sched, key=lambda s: s["start"])[1:]):
            assert a["end"] <= b["start"] + 1e-9  # pas de chevauchement sur un poste
    assert set(where) == set(info)
    for oid, o in info.items():
        for p in o["predecessors"]:
            assert where[p][0] <= where[oid][0]
            if where[p][0] == where[oid][0]:
                assert where[p][3] <= where[oid][2] + 1e-9  # attente entre côtés respectée


@pytest.mark.parametrize("c,positions,stations", [(10, 2, 3), (6, 3, 6), (5, 4, 6)])
def test_two_sided_sample(c, positions, stations):
    d = _json("secteurs/talbp_faisceau_planche.json")
    d["target_cycle_time"] = c
    r, x = run_algorithm("two_sided", _problem(d), problem_extra=d)
    assert r.success and r.status == "OPTIMAL"
    assert x["positions"] == positions and r.stations_used == stations
    _check_two_sided(r, d)


# ------------------------------------------------------------------ API
@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from api.main import create_app
    from api.settings import Settings
    with TestClient(create_app(Settings())) as c:
        yield c


def test_api_algorithms_and_backward_compat(client):
    assert client.get("/health").json()["solvers"] == ["cp_sat", "rpw"]
    names = [a["name"] for a in client.get("/v1/algorithms").json()]
    assert "mixed_model" in names and "two_sided" in names
    d = _json("secteurs/jackson_salbp.json")
    old = client.post("/v1/balance", json={"problem": d}).json()
    same = client.post("/v1/balance", json={"problem": d, "algorithm": None, "params": {}}).json()
    old.pop("solve_time_seconds"), same.pop("solve_time_seconds")
    assert old == same and old["solver"] == "RPW"
    r = client.post("/v1/balance", json={"problem": d, "algorithm": "salbp_cpsat"}).json()
    assert r["solver"] == "SALBP-1 CP-SAT" and r["stations_used"] == 5
    assert client.post("/v1/balance", json={"problem": d, "algorithm": "nope"}).status_code == 422
    fpa = _json("multi/fpa01_cablage.json")
    out = client.post("/v1/algorithms/run", json={"algorithm": "mixed_model", "problem": fpa}).json()
    assert out["result"]["stations_used"] == 11 and out["extra"]["analysis"]["overloads"] == []
    ts = _json("secteurs/talbp_faisceau_planche.json")
    out = client.post("/v1/algorithms/run", json={"algorithm": "two_sided", "problem": ts}).json()
    assert out["extra"]["positions"] == 3 and out["result"]["station_details"][0]["side"] in ("L", "R")
    bad = client.post("/v1/algorithms/run", json={"algorithm": "lcr", "problem": d, "params": {"x": 1}})
    assert bad.status_code == 422
