"""Outils partagés par les solveurs du catalogue (lot P2-b) : résultat standard à partir
d'une affectation op -> station, mise à l'échelle entière pour CP-SAT, borne supérieure
gloutonne. N'est pas utilisé par `rpw` ni `cp_sat` (comportement historique intact)."""
from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Dict, Iterable, List, Optional

from engine.diagnostics import line_kpis, precheck, validate_result
from engine.models import BalancingResult, LineBalancingProblem, Operation
from engine.resources import assign_workers, assign_workstations, collapse_details, station_time

SCALE = 1000  # temps -> entiers (millièmes de l'unité de la gamme)


def to_int(t: float) -> int:
    return int(round(t * SCALE))


def topo_order(ops: List[Operation]) -> List[str]:
    ids = {o.id for o in ops}
    indeg = {o.id: 0 for o in ops}
    succ = defaultdict(list)
    for o in ops:
        for q in o.predecessors:
            if q in ids:
                succ[q].append(o.id)
                indeg[o.id] += 1
    order, stack = [], [o.id for o in ops if indeg[o.id] == 0]
    while stack:
        x = stack.pop(0)
        order.append(x)
        for s in succ[x]:
            indeg[s] -= 1
            if indeg[s] == 0:
                stack.append(s)
    if len(order) != len(ops):
        raise ValueError("Cycle dans les précédences")
    return order


def greedy_stations(ops: List[Operation], cap: float, times: Optional[Dict[str, float]] = None) -> int:
    """Borne supérieure : remplissage glouton station par station dans l'ordre topologique."""
    times = times or {o.id: o.duration for o in ops}
    n, load = 1, 0.0
    for oid in topo_order(ops):
        t = times[oid]
        if load > 0 and load + t > cap + 1e-9:
            n, load = n + 1, 0.0
        load += t
    return n


def build_result(original: LineBalancingProblem, expanded: LineBalancingProblem, origin: Dict[str, str],
                 stations: List[List[str]], solver_label: str, status: str, t0: float,
                 warnings: Optional[List[str]] = None, cycle: Optional[float] = None,
                 extra_ok: bool = True) -> BalancingResult:
    """Construit un BalancingResult standard (postes physiques et ouvriers affectés après
    coup, comme RPW) à partir des listes d'opérations (ids développés) par station."""
    warnings = list(warnings or [])
    ops = {o.id: o for o in expanded.operations}
    prob = original
    if cycle is not None and abs(cycle - original.target_cycle_time) > 1e-12:
        import copy
        prob = copy.copy(original)
        prob.target_cycle_time = cycle
    C = prob.target_cycle_time
    details = []
    for k, st in enumerate([s for s in stations if s], start=1):
        t = station_time(st, ops, expanded)
        details.append({"station": k, "total_time": round(t, 3),
                        "load_pct": round(t / C * 100, 1) if C > 0 else 0,
                        "operations": list(st), "workers": [], "workstation": "", "parallel": 1})
    durations = {o.id: o.duration for o in expanded.operations}
    op_assign, split_msgs = collapse_details(details, origin, durations)
    oops = {o.id: o for o in prob.operations}
    assign_workstations(prob, details, oops, warnings)
    assign_workers(prob, details, oops, warnings)
    warnings.extend(split_msgs)
    k = line_kpis(prob, details) if details else {"actual_cycle_time": 0.0, "efficiency": 0.0,
                                                    "balance_delay": 100.0, "smoothness_index": 0.0}
    issues = precheck(prob)
    warnings.extend(str(i) for i in issues if i.severity == "warning")
    violations = validate_result(prob, details) if details else []
    unassigned = [o.id for o in prob.operations if o.id not in op_assign]
    ok = bool(details) and extra_ok and not violations and not unassigned
    err = ""
    if not ok:
        msgs = [str(v) for v in violations]
        if unassigned:
            msgs.insert(0, f"Opérations non affectées : {', '.join(unassigned)}")
        err = ("Solution non conforme : " + " | ".join(msgs)) if msgs else f"Aucune solution ({status})"
    return BalancingResult(
        problem=prob, success=ok, solver_used=solver_label,
        solve_time_seconds=time.time() - t0, status=status if ok or not details else "INFEASIBLE_CONSTRAINTS",
        stations_used=len(details), actual_cycle_time=k["actual_cycle_time"], efficiency=k["efficiency"],
        balance_delay=k["balance_delay"], smoothness_index=k["smoothness_index"],
        station_details=details, operation_assignments=op_assign,
        worker_assignments={wid: f"WS{sd['station']}" for sd in details for wid in sd.get("worker_ids", [])},
        warnings=warnings, error_message=err)


def failed_result(problem: LineBalancingProblem, solver_label: str, status: str, t0: float, msg: str) -> BalancingResult:
    return BalancingResult(problem=problem, success=False, solver_used=solver_label,
                           solve_time_seconds=time.time() - t0, status=status, error_message=msg)


def cp_status_name(cp_model, st) -> str:
    return {cp_model.OPTIMAL: "OPTIMAL", cp_model.FEASIBLE: "FEASIBLE", cp_model.INFEASIBLE: "INFEASIBLE",
            cp_model.MODEL_INVALID: "MODEL_INVALID"}.get(st, "UNKNOWN")


def make_solver(cp_model, time_limit: float, seed: int = 0, workers: int = 1):
    """Solveur CP-SAT déterministe par défaut (1 fil, graine fixe) : mêmes réponses
    d'un appel à l'autre, adapté à l'offre gratuite (1 cœur)."""
    s = cp_model.CpSolver()
    s.parameters.max_time_in_seconds = float(max(0.1, time_limit))
    s.parameters.num_search_workers = int(max(1, workers))
    s.parameters.random_seed = int(seed)
    return s


def iter_ids(items: Iterable) -> List[str]:
    return [getattr(i, "id", i) for i in items]


def lb_stations(total: float, cap: float, tmax: float = 0.0) -> int:
    return max(1, math.ceil(total / cap - 1e-9)) if cap > 0 else 1
