"""Ligne bilatérale (TALBP-1, Bartholdi 1993 ; Kim, Kim & Kim 2000) par CP-SAT (lot P2-b).

Lignes larges (automobile, camions, aéronautique, gros faisceaux sur planche) : chaque
position de la ligne a deux postes face à face (gauche L, droite R) qui travaillent en même
temps sur la même unité. Chaque opération a un côté imposé (L, R) ou libre (E).

Modèle exact (pas d'approximation des attentes) : chaque opération reçoit une position, un
côté et une date de début dans le cycle ; sur un même poste, pas de chevauchement ; une
opération dont le prédécesseur est sur la même position (même côté ou côté opposé) ne
commence qu'après la fin de celui-ci, ce qui crée les temps d'attente « dépendant de la
séquence » propres aux lignes bilatérales ; tout doit finir dans la cadence.
Objectif : (1) nombre de positions (postes appariés), (2) nombre de postes (opérateurs).

Modèle « opérations seules » : postes physiques et ouvriers affectés après coup (comme RPW).
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

try:
    from ortools.sat.python import cp_model
except ImportError:  # pragma: no cover
    cp_model = None

from engine.models import BalancingResult, LineBalancingProblem
from engine.solvers.common import (
    build_result, cp_status_name, failed_result, greedy_stations, make_solver, to_int, topo_order,
)

SIDES = ("L", "R")


def _side_of(sides: Dict[str, str], oid: str) -> List[str]:
    s = str(sides.get(oid, "E") or "E").upper()
    if s in ("L", "LEFT", "G", "GAUCHE"):
        return ["L"]
    if s in ("R", "RIGHT", "D", "DROITE"):
        return ["R"]
    return ["L", "R"]


def solve_two_sided(problem: LineBalancingProblem, sides: Optional[Dict[str, str]] = None,
                    time_limit_seconds: float = 10.0, workers: int = 1, seed: int = 0) -> BalancingResult:
    t0 = time.time()
    label = "TALBP CP-SAT"
    sides = sides or {}
    if cp_model is None:
        return failed_result(problem, label, "ERROR", t0, "OR-Tools non installé")
    ops = problem.operations
    if not ops:
        return failed_result(problem, label, "ERROR", t0, "Aucune opération")
    C = to_int(problem.target_cycle_time)
    t = {o.id: to_int(o.duration) for o in ops}
    if any(v > C for v in t.values()):
        return failed_result(problem, label, "INFEASIBLE", t0, "Une opération dépasse la cadence")
    try:
        topo_order(ops)
    except ValueError as e:
        return failed_result(problem, label, "ERROR", t0, str(e))
    unknown = [k for k in sides if k not in t]
    M = greedy_stations(ops, problem.target_cycle_time)  # une ligne simple tient toujours
    if problem.max_stations:
        M = min(M, int(problem.max_stations))
    m = cp_model.CpModel()
    a, pos, start, ivs = {}, {}, {}, {(j, s): [] for j in range(1, M + 1) for s in SIDES}
    for o in ops:
        i = o.id
        start[i] = m.NewIntVar(0, C - t[i], f"st_{i}")
        lits = []
        for j in range(1, M + 1):
            for s in _side_of(sides, i):
                b = m.NewBoolVar(f"a_{i}_{j}_{s}")
                a[i, j, s] = b
                lits.append(b)
                ivs[j, s].append(m.NewOptionalFixedSizeIntervalVar(start[i], t[i], b, f"iv_{i}_{j}_{s}"))
        m.AddExactlyOne(lits)
        pos[i] = m.NewIntVar(1, M, f"pos_{i}")
        m.Add(pos[i] == sum(j * a[i, j, s] for j in range(1, M + 1) for s in _side_of(sides, i)))
    for (j, s), lst in ivs.items():
        if len(lst) > 1:
            m.AddNoOverlap(lst)
    for o in ops:
        for p in o.predecessors:
            if p not in t:
                continue
            same = m.NewBoolVar(f"same_{p}_{o.id}")
            m.Add(pos[p] == pos[o.id]).OnlyEnforceIf(same)
            m.Add(pos[p] < pos[o.id]).OnlyEnforceIf(same.Not())
            m.Add(start[o.id] >= start[p] + t[p]).OnlyEnforceIf(same)
    y = [m.NewBoolVar(f"y_{j}") for j in range(1, M + 1)]
    z = {(j, s): m.NewBoolVar(f"z_{j}_{s}") for j in range(1, M + 1) for s in SIDES}
    for (i, j, s), b in a.items():
        m.AddImplication(b, z[j, s])
    for (j, s), v in z.items():
        m.AddImplication(v, y[j - 1])
    for k in range(M - 1):
        m.Add(y[k] >= y[k + 1])
    # (1) positions, (2) postes, (3) départs au plus tôt (affichage stable)
    big = len(ops) * C + 1
    m.Minimize(big * ((2 * M + 1) * sum(y) + sum(z.values())) + sum(start.values()))
    solver = make_solver(cp_model, time_limit_seconds, seed, workers)
    st = solver.Solve(m)
    status = cp_status_name(cp_model, st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return failed_result(problem, label, status, t0, f"Aucune solution en {M} positions au plus ({status})")
    stations, meta = [], []
    for j in range(1, M + 1):
        for s in SIDES:
            lst = [i for (i, jj, ss), b in a.items() if jj == j and ss == s and solver.Value(b)]
            if lst:
                lst.sort(key=lambda i: solver.Value(start[i]))
                stations.append(lst)
                meta.append((j, s, {i: solver.Value(start[i]) / 1000.0 for i in lst}))
    n_pos = sum(solver.Value(v) for v in y)
    warn = [f"{label} : {n_pos} positions, {len(stations)} postes ({status.lower()})"]
    if unknown:
        warn.append(f"Côtés ignorés (opérations inconnues) : {', '.join(sorted(unknown))}")
    r = build_result(problem, problem, {o.id: o.id for o in ops}, stations, label, status, t0, warn)
    # Postes appariés : position, côté, dates de début et fin dans le cycle, attente forcée
    for sd, (j, s, sched) in zip(r.station_details, meta):
        sd["position"], sd["side"] = j, s
        sd["schedule"] = [{"operation": i, "start": round(v, 3),
                           "end": round(v + t[i] / 1000.0, 3)} for i, v in sched.items()]
        busy_end = max((x["end"] for x in sd["schedule"]), default=0.0)
        sd["finish_time"] = round(busy_end, 3)
        sd["idle_inside"] = round(busy_end - sd["total_time"], 3)
    r.warnings.insert(1, f"Postes appariés : {n_pos} positions × 2 côtés au plus")
    return r
