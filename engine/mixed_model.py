"""Multi-variantes (mixed-model) côté serveur (lot P2-b) : parts du mix, temps pondérés,
contrôle par variante d'un équilibrage et séquencement par poursuite d'objectif.

Miroir du moteur Flutter (`lib/engine/mixed_model.dart`, docs/MIXED_MODEL.md du dépôt
Flutter) : mêmes formules, mêmes arrondis, mêmes règles d'égalité, pour que les deux
applications donnent les mêmes chiffres. Le solveur CP-SAT est dans
`engine/solvers/mixed_cpsat.py`.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from engine.models import BalancingResult, LineBalancingProblem

MODE_AVERAGE = "moyenne"
MODE_VARIANT = "par_variante"
_MODE_ALIASES = {"moyenne": MODE_AVERAGE, "average": MODE_AVERAGE,
                 "par_variante": MODE_VARIANT, "variant": MODE_VARIANT, "par-variante": MODE_VARIANT}


def normalize_mode(mode: Optional[str]) -> str:
    m = _MODE_ALIASES.get(str(mode or MODE_AVERAGE).lower())
    if m is None:
        raise ValueError(f"Mode multi-variantes inconnu « {mode} » (moyenne ou par_variante)")
    return m


@dataclass
class Variant:
    id: str
    name: str = ""
    demand: float = 1.0


@dataclass
class MixedSpec:
    """Variantes + temps par variante. `variant_times[op][v]` : 0 = opération non faite
    pour la variante ; variante absente = durée de l'opération."""
    variants: List[Variant]
    variant_times: Dict[str, Dict[str, float]] = field(default_factory=dict)
    mode: str = MODE_AVERAGE
    tolerance: float = 1.0

    def time_for(self, op, vid: str) -> float:
        vt = self.variant_times.get(op.id) or {}
        return float(vt[vid]) if vid in vt else float(op.duration)


def variant_shares(spec: MixedSpec) -> Dict[str, float]:
    vs = spec.variants
    if not vs:
        return {}
    total = sum(max(0.0, v.demand) for v in vs)
    return {v.id: (max(0.0, v.demand) / total if total > 0 else 1 / len(vs)) for v in vs}


def weighted_time(op, spec: MixedSpec, shares: Dict[str, float]) -> float:
    if not shares:
        return op.duration
    return sum(q * spec.time_for(op, v) for v, q in shares.items())


def weighted_problem(problem: LineBalancingProblem, spec: MixedSpec) -> LineBalancingProblem:
    """Copie dont les durées sont les temps pondérés arrondis à 4 décimales (comme Flutter)."""
    q = copy.deepcopy(problem)
    sh = variant_shares(spec)
    if sh:
        for o in q.operations:
            o.duration = round(weighted_time(o, spec, sh), 4)
    return q


def variant_work_content(problem: LineBalancingProblem, spec: MixedSpec, vid: str) -> float:
    return sum(spec.time_for(o, vid) for o in problem.operations)


def analyze(problem: LineBalancingProblem, spec: MixedSpec, result: BalancingResult,
            tolerance: Optional[float] = None, cycle: Optional[float] = None) -> dict:
    """Charge de chaque variante sur chaque poste (parts partagées au prorata, postes
    dédoublés divisés, temps de changement de machine reportés sur toutes les variantes)."""
    tol = spec.tolerance if tolerance is None else tolerance
    sh = variant_shares(spec)
    ids = [v.id for v in spec.variants]
    c = cycle or (result.problem.target_cycle_time if result.problem else problem.target_cycle_time)
    ops = {o.id: o for o in problem.operations}
    wt = {o.id: weighted_time(o, spec, sh) for o in problem.operations}
    stations, loads, wl = [], [], []
    operators = 0
    for sd in result.station_details:
        par = max(1, int(sd.get("parallel", 1)))
        operators += par
        m = {v: 0.0 for v in ids}
        w = 0.0
        shares = sd.get("shares") or {}
        for oid in sd["operations"]:
            o = ops.get(oid)
            if o is None:
                continue
            full = wt[oid]
            part = shares.get(oid)
            frac = 1.0 if part is None else (min(1.0, max(0.0, part / full)) if full > 0 else 0.0)
            w += full * frac
            for v in ids:
                m[v] += spec.time_for(o, v) * frac
        rest = sd["total_time"] * par - w
        overhead = rest if rest > 1e-3 else 0.0
        stations.append(sd["station"])
        loads.append({v: (m[v] + overhead) / par for v in ids})
        wl.append((w + overhead) / par)
    content = {v: variant_work_content(problem, spec, v) for v in ids}
    wc = sum(wt.values())
    cap = operators * c
    max_over, max_idle, smooth, overloads = {}, {}, {}, []
    for v in ids:
        mo = mi = peak = 0.0
        for i, ld in enumerate(loads):
            l = ld[v]
            mo, mi, peak = max(mo, l - c), max(mi, c - l), max(peak, l)
            if l > c * tol + 1e-9:
                overloads.append({"station": stations[i], "variant": v, "load": round(l, 4),
                                  "excess": round(l - c, 4)})
        max_over[v] = round(max(0.0, mo), 4)
        max_idle[v] = round(max(0.0, mi), 4)
        smooth[v] = round(math.sqrt(sum((peak - ld[v]) ** 2 for ld in loads)), 4)
    overloads.sort(key=lambda o: (o["station"], ids.index(o["variant"])))
    dev = sum(sh[v] * abs(loads[i][v] - wl[i]) for i in range(len(loads)) for v in ids)
    return {
        "cycle": c, "tolerance": tol, "variants": ids, "shares": sh, "stations": stations,
        "loads": [{v: round(x, 4) for v, x in ld.items()} for ld in loads],
        "weighted_loads": [round(x, 4) for x in wl],
        "work_content": {v: round(x, 4) for v, x in content.items()},
        "weighted_content": round(wc, 4),
        "weighted_efficiency": round(wc / cap * 100, 2) if cap > 0 else 0.0,
        "variant_efficiency": {v: (round(content[v] / cap * 100, 2) if cap > 0 else 0.0) for v in ids},
        "max_overload": max_over, "max_idle": max_idle, "smoothness": smooth,
        "horizontal_deviation": round(dev / len(loads), 4) if loads else 0.0,
        "overloads": overloads, "overloaded_stations": sorted({o["station"] for o in overloads}),
        "operators": operators,
        "_raw_loads": loads,
    }


# --------------------------------------------------------------------------- séquencement
def period_demand(spec: MixedSpec) -> Dict[str, int]:
    return {v.id: max(0, int(round(v.demand))) for v in spec.variants}


def minimum_part_set(demand: Dict[str, int]) -> Dict[str, int]:
    g = 0
    for d in demand.values():
        if d > 0:
            g = math.gcd(g, d)
    if g <= 1:
        return dict(demand)
    return {k: v // g for k, v in demand.items()}


def batch_sequence(demand: Dict[str, int]) -> List[str]:
    return [k for k, n in demand.items() for _ in range(n)]


def sequence_goal_chasing(demand: Dict[str, int], loads: Optional[List[Dict[str, float]]] = None) -> List[str]:
    """Poursuite d'objectif (Goal Chasing, Toyota) sur le plus petit lot répétable, répété
    pour couvrir la demande. Égalité : plus grand reste à produire, puis ordre des variantes."""
    mps = minimum_part_set(demand)
    ids = [k for k, v in mps.items() if v > 0]
    n = sum(mps.values())
    if n == 0:
        return []
    reps = 0
    for k, v in demand.items():
        if mps.get(k, 0) > 0:
            reps = v // mps[k]
            break
    if loads:
        dims = [{v: m.get(v, 0.0) for v in ids} for m in loads]
    else:
        dims = [{v: (1.0 if v == d else 0.0) for v in ids} for d in ids]
    avg = [sum(m[v] * mps[v] for v in ids) / n for m in dims]
    cum = [0.0] * len(dims)
    left = dict(mps)
    seq: List[str] = []
    for k in range(1, n + 1):
        best, best_cost = None, math.inf
        for v in ids:
            if left[v] <= 0:
                continue
            cost = 0.0
            for s in range(len(dims)):
                d = cum[s] + dims[s][v] - k * avg[s]
                cost += d * d
            better = cost < best_cost - 1e-12 or (abs(cost - best_cost) <= 1e-12 and best is not None
                                                  and left[v] > left[best])
            if best is None or better:
                best, best_cost = v, cost
        seq.append(best)
        left[best] -= 1
        for s in range(len(dims)):
            cum[s] += dims[s][best]
    return seq * max(1, reps)


def simulate_sequence(analysis: dict, sequence: List[str], drift_allowance: float = 0.10, cycles: int = 1) -> dict:
    """Ligne cadencée : un poste peut déborder jusqu'à cadence × (1 + marge) ; au-delà = renfort."""
    c = analysis["cycle"]
    window = c * (1 + drift_allowance)
    loads = analysis.get("_raw_loads") or analysis["loads"]
    full = list(sequence) * max(1, cycles)
    util = [0.0] * len(loads)
    total = max_drift = 0.0
    units = set()
    drift, cum_over = [], []
    for s, ld in enumerate(loads):
        start = cum = 0.0
        d, co = [], []
        for i, v in enumerate(full):
            t = ld.get(v, 0.0)
            finish = start + t
            if finish > window + 1e-9:
                u = finish - window
                util[s] += u
                total += u
                units.add(i)
                finish = window
            cum += max(0.0, t - c)
            late = max(0.0, finish - c)
            max_drift = max(max_drift, late)
            d.append(round(late, 4))
            co.append(round(cum, 4))
            start = late
        drift.append(d)
        cum_over.append(co)
    return {"sequence": full, "utility_work": [round(u, 4) for u in util], "drift": drift,
            "cumulative_overload": cum_over, "total_utility_work": round(total, 4),
            "max_drift": round(max_drift, 4), "units_with_utility": len(units)}


def compare_sequencing(analysis: dict, demand: Dict[str, int], drift_allowance: float = 0.10) -> dict:
    seq = sequence_goal_chasing(demand, analysis.get("_raw_loads") or analysis["loads"])
    return {"demand": dict(demand),
            "leveled": simulate_sequence(analysis, seq, drift_allowance),
            "batch": simulate_sequence(analysis, batch_sequence(demand), drift_allowance)}


def public_analysis(a: dict) -> dict:
    return {k: v for k, v in a.items() if not k.startswith("_")}
