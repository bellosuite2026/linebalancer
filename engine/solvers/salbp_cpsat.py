"""SALBP générique par CP-SAT (lot P2-b) : ligne droite ou en U, versions 1 / 2 / E.

- SALBP-1 : cadence donnée, minimiser le nombre de postes (puis, à nombre égal, la
  charge du poste le plus chargé = meilleur lissage).
- SALBP-2 : nombre de postes donné, minimiser la cadence.
- SALBP-E : minimiser postes × cadence (rendement maximal) entre la borne inférieure
  et une borne gloutonne du nombre de postes.
- Ligne en U (ULBP, Miltenburg & Wijngaard 1994) : la ligne est « pliée » ; une
  opération est faite à l'aller (positions 1..M) ou au retour (positions 2M..M+1) ; un
  poste k regroupe les positions k et 2M+1-k ; précédence = position(pred) ≤ position(succ).
  Un opérateur peut donc combiner une opération du début et une de la fin de gamme.

Modèle « opérations seules » (précédences + temps) : les postes physiques et les
ouvriers sont affectés après coup comme RPW (manques signalés), les postes
multi-machines, sections, affectations imposées/interdites et groupes ne sont pas
modélisés ici. Les opérations plus longues que la cadence (SALBP-1, mode share) sont
découpées en parts comme dans le moteur textile.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Dict, List, Optional

try:
    from ortools.sat.python import cp_model
except ImportError:  # pragma: no cover
    cp_model = None

from engine.models import BalancingResult, LineBalancingProblem
from engine.resources import expand_problem
from engine.solvers.common import (
    build_result, cp_status_name, failed_result, greedy_stations, make_solver, to_int, topo_order,
)


def _closure(ops) -> tuple[Dict[str, set], Dict[str, set]]:
    ids = {o.id for o in ops}
    pred = {o.id: [q for q in o.predecessors if q in ids] for o in ops}
    succ = defaultdict(list)
    for o in ops:
        for q in pred[o.id]:
            succ[q].append(o.id)
    anc: Dict[str, set] = {}
    for oid in topo_order(ops):
        s = set()
        for q in pred[oid]:
            s |= anc[q] | {q}
        anc[oid] = s
    desc: Dict[str, set] = {}
    for oid in reversed(topo_order(ops)):
        s = set()
        for q in succ[oid]:
            s |= desc[q] | {q}
        desc[oid] = s
    return anc, desc


def _build(ops, M: int, layout: str, cap: Optional[int], max_n: Optional[int] = None,
           cycle_bounds: Optional[tuple[int, int]] = None, fix_n: Optional[int] = None):
    m = cp_model.CpModel()
    u = layout == "u"
    P = 2 * M if u else M
    t = {o.id: to_int(o.duration) for o in ops}
    ids = [o.id for o in ops]
    station_of = (lambda p: p if p <= M else 2 * M + 1 - p) if u else (lambda p: p)
    allowed = {oid: list(range(1, P + 1)) for oid in ids}
    if not u and cap:
        anc, desc = _closure(ops)
        for oid in ids:
            e = math.ceil((t[oid] + sum(t[a] for a in anc[oid])) / cap - 1e-9)
            l = M + 1 - math.ceil((t[oid] + sum(t[d] for d in desc[oid])) / cap - 1e-9)
            rng = [p for p in range(max(1, e), min(M, l) + 1)]
            allowed[oid] = rng or list(range(1, M + 1))
    x = {(i, p): m.NewBoolVar(f"x_{i}_{p}") for i in ids for p in allowed[i]}
    pos = {}
    for i in ids:
        m.AddExactlyOne(x[i, p] for p in allowed[i])
        pos[i] = m.NewIntVar(1, P, f"pos_{i}")
        m.Add(pos[i] == sum(p * x[i, p] for p in allowed[i]))
    for o in ops:
        for q in o.predecessors:
            if q in pos:
                m.Add(pos[q] <= pos[o.id])
    y = [m.NewBoolVar(f"y_{k}") for k in range(1, M + 1)]
    for k in range(M - 1):
        m.Add(y[k] >= y[k + 1])
    loads = []
    c = None
    if cap is None:
        lo, hi = cycle_bounds
        c = m.NewIntVar(lo, hi, "cycle")
    for k in range(1, M + 1):
        terms = [(i, p) for (i, p) in x if station_of(p) == k]
        for (i, p) in terms:
            m.AddImplication(x[i, p], y[k - 1])
        load = sum(t[i] * x[i, p] for (i, p) in terms)
        loads.append(load)
        if cap is not None:
            m.Add(load <= cap)
        else:
            m.Add(load <= c)
    if max_n is not None:
        m.Add(sum(y) <= max_n)
    if fix_n is not None:
        m.Add(sum(y) == fix_n)
    return m, x, y, c, station_of


def _stations(solver, x, M, station_of, ops, u: bool) -> List[List[str]]:
    """Listes d'opérations par poste, dans l'ordre de passage (aller puis retour)."""
    by_pos = defaultdict(list)
    for (i, p), v in x.items():
        if solver.Value(v):
            by_pos[p].append(i)
    order = {oid: n for n, oid in enumerate(topo_order(ops))}
    out = []
    for k in range(1, M + 1):
        st = []
        for p in sorted({p for p in by_pos if station_of(p) == k}):
            st += sorted(by_pos[p], key=lambda i: order[i])
        out.append(st)
    return [s for s in out if s]


def solve_salbp_cpsat(problem: LineBalancingProblem, mode: str = "1", layout: str = "straight",
                      stations: Optional[int] = None, time_limit_seconds: float = 10.0,
                      workers: int = 1, seed: int = 0) -> BalancingResult:
    """Point d'entrée : mode « 1 », « 2 » (nombre de postes `stations`) ou « E »."""
    t0 = time.time()
    mode = str(mode).upper()
    layout = "u" if str(layout).lower() in ("u", "u_line", "u-shaped", "ushape") else "straight"
    label = ("ULBP" if layout == "u" else "SALBP") + f"-{mode}" + " CP-SAT"
    if cp_model is None:
        return failed_result(problem, label, "ERROR", t0, "OR-Tools non installé")
    if not problem.operations:
        return failed_result(problem, label, "ERROR", t0, "Aucune opération")
    try:
        if mode == "1":
            return _salbp1(problem, layout, time_limit_seconds, workers, seed, label, t0)
        if mode == "2":
            if not stations or stations < 1:
                return failed_result(problem, label, "ERROR", t0, "Paramètre « stations » (≥ 1) requis pour le mode 2")
            return _salbp2(problem, layout, int(stations), time_limit_seconds, workers, seed, label, t0)
        if mode == "E":
            return _salbpe(problem, layout, time_limit_seconds, workers, seed, label, t0)
    except ValueError as e:
        return failed_result(problem, label, "ERROR", t0, str(e))
    return failed_result(problem, label, "ERROR", t0, f"Mode inconnu « {mode} » (1, 2 ou E)")


def _salbp1(problem, layout, tl, workers, seed, label, t0):
    exp, origin = expand_problem(problem)
    ops = exp.operations
    cap = to_int(problem.target_cycle_time)
    if any(to_int(o.duration) > cap for o in ops):
        return failed_result(problem, label, "INFEASIBLE", t0,
                             "Une opération dépasse la cadence (mode parallel non géré par ce solveur)")
    M = greedy_stations(ops, problem.target_cycle_time)
    if problem.max_stations:
        M = min(M, int(problem.max_stations))
    m, x, y, _, so = _build(ops, M, layout, cap)
    m.Minimize(sum(y))
    s1 = make_solver(cp_model, tl * 0.7, seed, workers)
    st = s1.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return failed_result(problem, label, cp_status_name(cp_model, st), t0,
                             f"Aucune solution en {M} postes au plus ({cp_status_name(cp_model, st)})")
    n = int(round(s1.ObjectiveValue()))
    status = cp_status_name(cp_model, st)
    stations = _stations(s1, x, M, so, ops, layout == "u")
    # Phase 2 : même nombre de postes, charge maximale minimale (lissage)
    lo = max(to_int(o.duration) for o in ops)
    m2, x2, y2, c2, so2 = _build(ops, M, layout, None, cycle_bounds=(lo, cap), fix_n=n)
    for (i, p), v in x.items():
        m2.AddHint(x2[i, p], s1.Value(v))
    m2.Minimize(c2)
    s2 = make_solver(cp_model, max(0.5, tl - (time.time() - t0)), seed, workers)
    st2 = s2.Solve(m2)
    if st2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        stations = _stations(s2, x2, M, so2, ops, layout == "u")
    warn = [f"{label} : {n} postes ({status.lower()}), modèle opérations seules"]
    return build_result(problem, exp, origin, stations, label, status, t0, warn)


def _salbp2(problem, layout, N, tl, workers, seed, label, t0, expanded=None):
    exp, origin = expanded or (problem, {o.id: o.id for o in problem.operations})
    ops = exp.operations
    total = sum(to_int(o.duration) for o in ops)
    lo = max(max(to_int(o.duration) for o in ops), math.ceil(total / N))
    m, x, y, c, so = _build(ops, N, layout, None, cycle_bounds=(lo, max(lo, total)), max_n=N)
    m.Minimize(c)
    s = make_solver(cp_model, tl, seed, workers)
    st = s.Solve(m)
    status = cp_status_name(cp_model, st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return failed_result(problem, label, status, t0, f"Aucune solution en {N} postes ({status})")
    cyc = s.Value(c) / 1000.0
    stations = _stations(s, x, N, so, ops, layout == "u")
    warn = [f"{label} : cadence minimale {cyc:g} pour {N} postes ({status.lower()})"]
    return build_result(problem, exp, origin, stations, label, status, t0, warn, cycle=cyc)


def _salbpe(problem, layout, tl, workers, seed, label, t0):
    """Cadence maximale = cadence cible de la gamme (demande) ; nombre de postes entre la
    borne ⌈Σt / cadence⌉ et la borne gloutonne à cette cadence (ou `max_stations`)."""
    exp, origin = expand_problem(problem)   # opérations > cadence cible : parts (mode share)
    ops = exp.operations
    total = sum(o.duration for o in ops)
    cmax = problem.target_cycle_time
    if max(o.duration for o in ops) > cmax + 1e-9:
        return failed_result(problem, label, "INFEASIBLE", t0,
                             "Une opération dépasse la cadence maximale (mode parallel non géré par ce solveur)")
    n_lo = max(1, math.ceil(total / cmax - 1e-9))
    n_hi = greedy_stations(ops, cmax)
    if problem.max_stations:
        n_hi = min(n_hi, int(problem.max_stations))
    cands = list(range(n_lo, n_hi + 1))
    best = None
    per = max(0.3, tl / max(1, len(cands)))
    tried = []
    for N in cands:
        if time.time() - t0 > tl:
            break
        r = _salbp2(problem, layout, N, per, workers, seed, label, time.time(), expanded=(exp, origin))
        if not r.success or r.problem.target_cycle_time > cmax + 1e-9:
            continue
        cyc = r.problem.target_cycle_time
        tried.append(f"{N}×{cyc:g}")
        key = (N * cyc, N)
        if best is None or key < best[0]:
            best = (key, r)
    if best is None:
        return failed_result(problem, label, "UNKNOWN", t0, "Aucune solution dans le temps imparti")
    r = best[1]
    r.solve_time_seconds = time.time() - t0
    r.warnings.insert(0, f"{label} : postes × cadence minimal parmi " + ", ".join(tried))
    return r
