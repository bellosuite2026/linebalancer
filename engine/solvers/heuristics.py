"""Heuristiques et métaheuristiques SALBP-1 « textile » (lot P2-b).

Toutes réutilisent la construction gloutonne du solveur RPW (stations multi-machines,
partage des opérations longues, sections, pourvoi par des ouvriers distincts, postes
et ouvriers affectés ensuite) : seule la règle de priorité change. Le comportement
du solveur `rpw` n'est pas modifié (règle None = poids positionnel).

- LCR (Largest Candidate Rule, Moodie & Young 1965) : plus grand temps d'abord.
- Kilbridge & Wester (1961) : colonne de précédence la plus petite d'abord, puis plus grand temps.
- COMSOAL (Arcus 1966) : priorités tirées au hasard, N essais, graine fixe (déterministe).
- Recuit simulé (SA) sur le vecteur de priorités (codage par priorités, décodage glouton),
  départ RPW, voisinage = échange de deux priorités ; budget en évaluations + limite de temps.
"""
from __future__ import annotations

import math
import random
import time
from collections import defaultdict
from typing import Dict, Optional

from engine.models import BalancingResult, LineBalancingProblem
from engine.solvers.rpw_solver import RPWSolver, solve_with_priority


# --------------------------------------------------------------------------- règles
def rule_lcr(p: LineBalancingProblem) -> Dict[str, object]:
    return {o.id: (o.duration, -i) for i, o in enumerate(p.operations)}


def columns(p: LineBalancingProblem) -> Dict[str, int]:
    """Colonne de Kilbridge & Wester : 1 + colonne max des prédécesseurs."""
    col: Dict[str, int] = {}
    ops = {o.id: o for o in p.operations}

    def c(oid: str, stack=()) -> int:
        if oid in col:
            return col[oid]
        if oid in stack:  # cycle : protégé par validate(), valeur neutre
            return 1
        o = ops.get(oid)
        v = 1 + max((c(q, stack + (oid,)) for q in (o.predecessors if o else []) if q in ops), default=0)
        col[oid] = v
        return v

    for o in p.operations:
        c(o.id)
    return col


def rule_kw(p: LineBalancingProblem) -> Dict[str, object]:
    col = columns(p)
    return {o.id: (-col[o.id], o.duration, -i) for i, o in enumerate(p.operations)}


def rpw_weights(p: LineBalancingProblem) -> Dict[str, float]:
    succ = defaultdict(list)
    for o in p.operations:
        for q in o.predecessors:
            succ[q].append(o.id)
    ops = {o.id: o for o in p.operations}
    memo: Dict[str, float] = {}

    def w(oid: str) -> float:
        if oid not in memo:
            memo[oid] = ops[oid].duration + sum(w(s) for s in succ.get(oid, []) if s in ops)
        return memo[oid]

    return {o.id: w(o.id) for o in p.operations}


# --------------------------------------------------------------------------- comparaison
def result_key(r: BalancingResult) -> tuple:
    """Critère lexicographique : conforme, opérateurs, stations, rendement, lissage."""
    ops_ = sum(int(sd.get("parallel", 1)) for sd in r.station_details)
    return (0 if r.success else 1, ops_, r.stations_used, -r.efficiency, r.smoothness_index)


def _cost(r: BalancingResult, C: float) -> float:
    k = result_key(r)
    return k[0] * 1e6 + k[1] * 100.0 + k[2] * 10.0 + (r.smoothness_index / C if C > 0 else 0.0)


def _expanded_ids(problem: LineBalancingProblem) -> list[str]:
    return [o.id for o in RPWSolver(problem).problem.operations]


# --------------------------------------------------------------------------- points d'entrée
def solve_lcr(problem: LineBalancingProblem, max_stations: Optional[int] = None) -> BalancingResult:
    return solve_with_priority(problem, rule_lcr, max_stations, solver_label="LCR")


def solve_kilbridge_wester(problem: LineBalancingProblem, max_stations: Optional[int] = None) -> BalancingResult:
    return solve_with_priority(problem, rule_kw, max_stations, solver_label="KILBRIDGE-WESTER")


def solve_comsoal(problem: LineBalancingProblem, max_stations: Optional[int] = None,
                  iterations: int = 30, seed: int = 1, time_limit_seconds: float = 10.0) -> BalancingResult:
    t0 = time.time()
    rng = random.Random(seed)
    ids = _expanded_ids(problem)
    best: Optional[BalancingResult] = None
    done = 0
    for _ in range(max(1, int(iterations))):
        prio = {oid: rng.random() for oid in ids}
        r = solve_with_priority(problem, lambda p, pr=prio: {o.id: pr.get(o.id, 0.0) for o in p.operations},
                                max_stations, solver_label="COMSOAL")
        done += 1
        if best is None or result_key(r) < result_key(best):
            best = r
        if time.time() - t0 > time_limit_seconds:
            break
    best.solve_time_seconds = time.time() - t0
    best.warnings.insert(1, f"COMSOAL : {done} essais aléatoires (graine {seed})"
                         + (" — arrêt sur limite de temps" if done < iterations else ""))
    return best


def solve_annealing(problem: LineBalancingProblem, max_stations: Optional[int] = None,
                    iterations: int = 120, seed: int = 1, time_limit_seconds: float = 10.0,
                    initial_temperature: float = 30.0, cooling: float = 0.96) -> BalancingResult:
    """Recuit simulé sur les priorités (départ = poids positionnel RPW)."""
    t0 = time.time()
    rng = random.Random(seed)
    base = RPWSolver(problem).problem
    ids = [o.id for o in base.operations]
    w = rpw_weights(base)
    cur = {oid: w[oid] for oid in ids}

    def run(prio):
        return solve_with_priority(problem, lambda p, pr=dict(prio): {o.id: pr.get(o.id, 0.0) for o in p.operations},
                                   max_stations, solver_label="RECUIT")

    C = problem.target_cycle_time
    r_cur = run(cur)
    best, best_c = r_cur, _cost(r_cur, C)
    cur_c = best_c
    T = initial_temperature
    done = 1
    for _ in range(max(0, int(iterations))):
        if len(ids) < 2 or time.time() - t0 > time_limit_seconds:
            break
        a, b = rng.sample(ids, 2)
        nxt = dict(cur)
        nxt[a], nxt[b] = nxt[b], nxt[a]
        r = run(nxt)
        done += 1
        c = _cost(r, C)
        if c <= cur_c or rng.random() < math.exp(-(c - cur_c) / max(T, 1e-9)):
            cur, cur_c = nxt, c
            if c < best_c or (c == best_c and result_key(r) < result_key(best)):
                best, best_c = r, c
        T *= cooling
    best.solve_time_seconds = time.time() - t0
    best.warnings.insert(1, f"Recuit simulé : {done} évaluations (graine {seed})"
                         + (" — arrêt sur limite de temps" if done < iterations + 1 else ""))
    return best
