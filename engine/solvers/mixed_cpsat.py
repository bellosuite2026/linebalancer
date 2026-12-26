"""Équilibrage multi-variantes (MMALBP-1 / MMALBP-2) par CP-SAT (lot P2-b).

Affectation des opérations aux postes commune à toutes les variantes (graphe joint) :
- mode « moyenne » : Σ temps pondérés ≤ cadence sur chaque poste ;
- mode « par_variante » : en plus, pour chaque variante v, Σ tᵥ ≤ tolérance × cadence.
Objectif : (1) nombre minimal de postes, (2) à nombre égal, lissage
Σᵥ qᵥ Σₚ chargeₚᵥ² (critère du mode Par variante de l'application Flutter).
MMALBP-2 (`stations` = N) : cadence minimale pour N postes au plus.

Opérations trop longues (mode share) : r = max(t̄ / c, maxᵥ tᵥ / (tol × c)) ; si r > 1,
⌊r⌋ parts pleines + un reliquat, temps de chaque variante au prorata (comme Flutter).
Postes physiques et ouvriers affectés après coup (comme RPW) ; temps de changement
de machine, postes multi-machines, sections et affectations imposées non modélisés.
`method="rpw"` + mode moyenne = RPW sur les temps pondérés (parité avec l'application).
"""
from __future__ import annotations

import copy
import math
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

try:
    from ortools.sat.python import cp_model
except ImportError:  # pragma: no cover
    cp_model = None

from engine.mixed_model import (
    MODE_AVERAGE, MODE_VARIANT, MixedSpec, analyze, normalize_mode, variant_shares, weighted_problem,
)
from engine.models import BalancingResult, LineBalancingProblem, Operation
from engine.resources import PART_SEP
from engine.solvers.common import build_result, cp_status_name, failed_result, make_solver, topo_order

S = 10000  # échelle entière (temps × 10⁴)


def _expand(wp: LineBalancingProblem, spec: MixedSpec, C: float, tol: float, mode: str):
    """Développe les opérations trop longues. Renvoie (problème développé, origine, temps par variante)."""
    ids = [v.id for v in spec.variants]
    vt: Dict[str, Dict[str, float]] = {}
    origin: Dict[str, str] = {}
    parts_of: Dict[str, List[Tuple[str, float]]] = {}
    for o in wp.operations:
        r = o.duration / C if C > 0 else 1.0
        if mode == MODE_VARIANT:
            r = max(r, max((spec.time_for(o, v) for v in ids), default=0.0) / (tol * C))
        if r <= 1 + 1e-9:
            parts_of[o.id] = [(o.id, 1.0)]
            continue
        k = int(math.floor(r + 1e-9))
        fr = [1.0 / r] * k
        rest = 1.0 - k / r
        if rest * o.duration > 1e-3:
            fr.append(rest)
        parts_of[o.id] = [(f"{o.id}{PART_SEP}{i + 1}", f) for i, f in enumerate(fr)]
    ops: List[Operation] = []
    for o in wp.operations:
        preds = [pid for q in o.predecessors for pid, _ in parts_of.get(q, [(q, 1.0)])]
        for i, (pid, f) in enumerate(parts_of[o.id]):
            origin[pid] = o.id
            ops.append(Operation(id=pid, name=o.name if pid == o.id else f"{o.name} (part {i + 1})",
                                 duration=round(o.duration * f, 6), predecessors=list(preds),
                                 machine_type=o.machine_type, required_skills=list(o.required_skills),
                                 section=o.section, optional=o.optional, task_type=o.task_type))
            vt[pid] = {v: spec.time_for(o, v) * f for v in ids}
    p = copy.copy(wp)
    p.operations = ops
    return p, origin, vt


def _greedy(ops, vt, ids, cw: int, cv: Optional[int]) -> int:
    t = {o.id: int(round(o.duration * S)) for o in ops}
    n, load, lv = 1, 0, defaultdict(int)
    for oid in topo_order(ops):
        tv = {v: int(round(vt[oid][v] * S)) for v in ids}
        fits = load + t[oid] <= cw and (cv is None or all(lv[v] + tv[v] <= cv for v in ids))
        if load > 0 and not fits:
            n, load, lv = n + 1, 0, defaultdict(int)
        load += t[oid]
        for v in ids:
            lv[v] += tv[v]
    return n


def _model(ops, vt, ids, M, cw, cv, q, cyc_bounds=None, variant_mode=False, tol_pct=100, fix_n=None,
           max_n=None, prune=True):
    m = cp_model.CpModel()
    cyc_var = m.NewIntVar(cyc_bounds[0], cyc_bounds[1], "cycle") if cyc_bounds else None
    oid = [o.id for o in ops]
    t = {o.id: int(round(o.duration * S)) for o in ops}
    tv = {(i, v): int(round(vt[i][v] * S)) for i in oid for v in ids}
    allowed = {i: list(range(1, M + 1)) for i in oid}
    if prune and cyc_var is None:
        anc: Dict[str, set] = {}
        pred = {o.id: [p for p in o.predecessors if p in t] for o in ops}
        order = topo_order(ops)
        for i in order:
            s = set()
            for p in pred[i]:
                s |= anc[p] | {p}
            anc[i] = s
        succ = defaultdict(list)
        for i in oid:
            for p in pred[i]:
                succ[p].append(i)
        desc: Dict[str, set] = {}
        for i in reversed(order):
            s = set()
            for x in succ[i]:
                s |= desc[x] | {x}
            desc[i] = s

        def need(group):
            r = math.ceil(sum(t[g] for g in group) / cw - 1e-9)
            if cv is not None:
                r = max([r] + [math.ceil(sum(tv[g, v] for g in group) / cv - 1e-9) for v in ids])
            return max(1, r)
        for i in oid:
            e = need(anc[i] | {i})
            last = M + 1 - need(desc[i] | {i})
            allowed[i] = list(range(e, last + 1)) or [M]
    x = {(i, k): m.NewBoolVar(f"x_{i}_{k}") for i in oid for k in allowed[i]}
    st = {}
    for i in oid:
        m.AddExactlyOne(x[i, k] for k in allowed[i])
        st[i] = m.NewIntVar(1, M, f"s_{i}")
        m.Add(st[i] == sum(k * x[i, k] for k in allowed[i]))
    for o in ops:
        for p in o.predecessors:
            if p in st:
                m.Add(st[p] <= st[o.id])
    y = [m.NewBoolVar(f"y_{k}") for k in range(1, M + 1)]
    for k in range(M - 1):
        m.Add(y[k] >= y[k + 1])
    lv = {}
    for k in range(1, M + 1):
        terms = [i for i in oid if (i, k) in x]
        for i in terms:
            m.AddImplication(x[i, k], y[k - 1])
        w = sum(t[i] * x[i, k] for i in terms)
        if cyc_var is None:
            m.Add(w <= cw)
        else:
            m.Add(w <= cyc_var)
        for v in ids:
            ub = sum(tv[i, v] for i in terms)
            L = m.NewIntVar(0, max(0, ub), f"L_{k}_{v}")
            m.Add(L == sum(tv[i, v] * x[i, k] for i in terms))
            lv[k, v] = (L, ub)
            if cyc_var is None and cv is not None:
                m.Add(L <= cv)
            elif cyc_var is not None and variant_mode:
                m.Add(100 * L <= tol_pct * cyc_var)
    if fix_n is not None:
        m.Add(sum(y) == fix_n)
    if max_n is not None:
        m.Add(sum(y) <= max_n)
    return m, x, y, lv, cyc_var


def _stations(solver, x, M, ops) -> List[List[str]]:
    order = {i: n for n, i in enumerate(topo_order(ops))}
    by = defaultdict(list)
    for (i, k), v in x.items():
        if solver.Value(v):
            by[k].append(i)
    return [sorted(by[k], key=lambda i: order[i]) for k in range(1, M + 1) if by[k]]


def solve_mixed_model(problem: LineBalancingProblem, spec: MixedSpec, method: str = "cp_sat",
                      stations: Optional[int] = None, time_limit_seconds: float = 10.0,
                      workers: int = 1, seed: int = 0) -> Tuple[BalancingResult, dict]:
    """Renvoie (résultat sur les temps pondérés, analyse par variante)."""
    t0 = time.time()
    mode = normalize_mode(spec.mode)
    tol = float(spec.tolerance or 1.0)
    label = f"MIXED-{'VAR' if mode == MODE_VARIANT else 'AVG'}"
    if not spec.variants:
        raise ValueError("Au moins une variante est requise")
    wp = weighted_problem(problem, spec)
    ids = [v.id for v in spec.variants]
    if method == "rpw":
        if mode != MODE_AVERAGE or stations:
            raise ValueError("method=rpw : mode moyenne et MMALBP-1 seulement (utiliser cp_sat)")
        from engine.solvers.rpw_solver import solve_rpw
        r = solve_rpw(wp)
        return r, analyze(wp, spec, r, tolerance=tol)
    if cp_model is None:
        raise RuntimeError("OR-Tools non installé")
    label += " CP-SAT"
    sh = variant_shares(spec)
    q = {v: int(round(sh[v] * 1000)) for v in ids}
    if stations:
        return _mmalbp2(problem, wp, spec, mode, tol, int(stations), ids, q, label, time_limit_seconds, workers, seed, t0)
    C = wp.target_cycle_time
    exp, origin, vt = _expand(wp, spec, C, tol, mode)
    cw = int(round(C * S))
    cv = int(math.floor(tol * C * S + 1e-6)) if mode == MODE_VARIANT else None
    M = _greedy(exp.operations, vt, ids, cw, cv)
    if wp.max_stations:
        M = min(M, int(wp.max_stations))
    m, x, y, _, _ = _model(exp.operations, vt, ids, M, cw, cv, q)
    m.Minimize(sum(y))
    s1 = make_solver(cp_model, time_limit_seconds * 0.6, seed, workers)
    st1 = s1.Solve(m)
    status = cp_status_name(cp_model, st1)
    if st1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        r = failed_result(wp, label, status, t0, f"Aucune solution en {M} postes au plus ({status})")
        return r, analyze(wp, spec, r, tolerance=tol)
    n = int(round(s1.ObjectiveValue()))
    best = _stations(s1, x, M, exp.operations)
    # Phase 2 : lissage Σ qᵥ Σₚ Lₚᵥ² à nombre de postes fixé
    m2, x2, y2, lv, _ = _model(exp.operations, vt, ids, M, cw, cv, q, fix_n=n)
    for key, var in x.items():
        if key in x2:
            m2.AddHint(x2[key], s1.Value(var))
    obj = []
    for (k, v), (L, ub) in lv.items():
        sq = m2.NewIntVar(0, ub * ub, f"sq_{k}_{v}")
        m2.AddMultiplicationEquality(sq, [L, L])
        obj.append(q[v] * sq)
    m2.Minimize(sum(obj))
    s2 = make_solver(cp_model, max(0.5, time_limit_seconds - (time.time() - t0)), seed, workers)
    st2 = s2.Solve(m2)
    smooth_status = cp_status_name(cp_model, st2)
    if st2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        best = _stations(s2, x2, M, exp.operations)
    warn = [f"{label} : {n} postes ({status.lower()} ; lissage {smooth_status.lower()}), "
            f"mode {mode}, tolérance {tol:g}"]
    r = build_result(wp, exp, origin, best, label, status, t0, warn)
    return r, analyze(wp, spec, r, tolerance=tol)


def _mmalbp2(problem, wp, spec, mode, tol, N, ids, q, label, tl, workers, seed, t0):
    ops = wp.operations
    vt = {o.id: {v: spec.time_for(o, v) for v in ids} for o in ops}
    origin = {o.id: o.id for o in ops}
    tw = sum(int(round(o.duration * S)) for o in ops)
    lo = max(max(int(round(o.duration * S)) for o in ops), math.ceil(tw / N))
    if mode == MODE_VARIANT:
        for v in ids:
            tvs = [int(round(vt[o.id][v] * S)) for o in ops]
            lo = max(lo, math.ceil(max(tvs) / tol), math.ceil(sum(tvs) / N / tol))
    hi = max(lo, int(sum(max([int(round(o.duration * S))] + [int(round(vt[o.id][v] * S)) for v in ids]) for o in ops) / min(1.0, tol)) + 1)
    mm, x, _, _, cyc = _model(ops, vt, ids, N, None, None, q, cyc_bounds=(lo, hi),
                              variant_mode=(mode == MODE_VARIANT), tol_pct=int(round(tol * 100)),
                              max_n=N, prune=False)
    return _solve2(mm, x, cyc, ops, wp, spec, origin, N, label, tl, workers, seed, t0, tol)


def _solve2(m, x, cyc, ops, wp, spec, origin, N, label, tl, workers, seed, t0, tol):
    m.Minimize(cyc)
    s = make_solver(cp_model, tl, seed, workers)
    st = s.Solve(m)
    status = cp_status_name(cp_model, st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        r = failed_result(wp, label, status, t0, f"Aucune solution en {N} postes ({status})")
        return r, analyze(wp, spec, r, tolerance=tol)
    c = s.Value(cyc) / S
    best = _stations(s, x, N, ops)
    warn = [f"{label} MMALBP-2 : cadence minimale {c:g} pour {N} postes ({status.lower()})"]
    r = build_result(wp, wp, origin, best, label, status, t0, warn, cycle=c)
    return r, analyze(wp, spec, r, tolerance=tol, cycle=c)
