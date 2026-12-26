"""Catalogue des algorithmes d'équilibrage (lot P2-b) : nom, secteurs, type de problème,
paramètres, et point d'entrée uniforme `run_algorithm`.

Indépendant du registre historique `registry` (rpw, cp_sat), qui reste inchangé pour que
/health, /v1/solvers et /v1/balance sans `algorithm` répondent exactement comme avant.
Voir docs/ALGORITHMES.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from engine.models import BalancingResult, LineBalancingProblem


@dataclass
class Param:
    name: str
    type: str                      # int | float | str | bool | dict | list
    default: Any = None
    description: str = ""
    choices: Optional[List[Any]] = None
    min: Optional[float] = None
    max: Optional[float] = None


@dataclass
class AlgorithmSpec:
    name: str
    label: str
    description: str
    problem_type: str              # SALBP-1, SALBP-2, SALBP-E, MMALBP-1/2, ULBP, TALBP-1
    sectors: List[str]
    method: str                    # heuristique | métaheuristique | exact (CP-SAT)
    params: List[Param] = field(default_factory=list)
    extra_input: str = ""          # données en plus de la gamme standard
    textile_constraints: bool = True  # postes multi-machines, partage, sections, ouvriers pendant la construction
    deterministic: bool = True
    requires_ortools: bool = False

    def public(self) -> dict:
        d = asdict(self)
        d["params"] = [{k: v for k, v in asdict(p).items() if v is not None} for p in self.params]
        return d


TL = Param("time_limit_seconds", "float", 10.0, "Limite de temps (s), plafonnée par le serveur", min=0.5, max=300)
SEED = Param("seed", "int", 1, "Graine du hasard (même graine = même résultat)", min=0)
WORKERS = Param("workers", "int", 1, "Fils CP-SAT (1 = déterministe, conseillé sur l'offre gratuite)", min=1, max=8)

ALGORITHMS: Dict[str, AlgorithmSpec] = {}


def _add(spec: AlgorithmSpec) -> None:
    ALGORITHMS[spec.name] = spec


_add(AlgorithmSpec("rpw", "Poids positionnel (RPW)", "Helgeson & Birnie (1961). Heuristique par défaut de "
                   "l'application, multi-départ, contraintes textiles complètes.", "SALBP-1",
                   ["textile", "general"], "heuristique"))
_add(AlgorithmSpec("cp_sat", "CP-SAT complet", "Modèle exact OR-Tools avec postes, machines et ouvriers "
                   "(solveur serveur historique).", "SALBP-1", ["textile", "general"], "exact (CP-SAT)",
                   [Param("time_limit_seconds", "int", 10, "Limite de temps (s)", min=1, max=300)],
                   requires_ortools=True, deterministic=False))
_add(AlgorithmSpec("lcr", "Plus grand candidat (LCR)", "Moodie & Young (1965) : à chaque poste, la plus longue "
                   "opération disponible d'abord. Simple, proche des pratiques d'atelier.", "SALBP-1",
                   ["textile", "general"], "heuristique"))
_add(AlgorithmSpec("kilbridge_wester", "Kilbridge & Wester", "Kilbridge & Wester (1961) : opérations rangées par "
                   "colonne de précédence (les plus en amont d'abord), puis par durée.", "SALBP-1",
                   ["textile", "general"], "heuristique"))
_add(AlgorithmSpec("comsoal", "COMSOAL", "Arcus (1966) : N constructions à priorités aléatoires, meilleure gardée. "
                   "Graine fixe = résultat reproductible.", "SALBP-1", ["textile", "general"], "métaheuristique",
                   [Param("iterations", "int", 30, "Nombre d'essais", min=1, max=2000), SEED, TL]))
_add(AlgorithmSpec("annealing", "Recuit simulé", "Recuit simulé sur l'ordre de priorité (départ RPW, échanges de "
                   "deux priorités) : jamais moins bon que RPW, souvent un poste de moins ou un meilleur lissage.",
                   "SALBP-1", ["textile", "general"], "métaheuristique",
                   [Param("iterations", "int", 120, "Évaluations", min=1, max=5000), SEED, TL,
                    Param("initial_temperature", "float", 30.0, "Température initiale", min=0.01),
                    Param("cooling", "float", 0.96, "Refroidissement par itération", min=0.5, max=0.9999)]))
_add(AlgorithmSpec("salbp_cpsat", "SALBP exact (1, 2 ou E)", "CP-SAT sur précédences et temps : mode 1 = moins de "
                   "postes à cadence donnée (puis meilleur lissage) ; 2 = cadence minimale pour N postes ; E = "
                   "postes × cadence minimal sous la cadence cible.", "SALBP-1 / SALBP-2 / SALBP-E",
                   ["general", "electronique", "cablage", "automobile", "textile"], "exact (CP-SAT)",
                   [Param("mode", "str", "1", "Version du problème", choices=["1", "2", "E"]),
                    Param("stations", "int", None, "Nombre de postes (mode 2)", min=1), TL, WORKERS, SEED],
                   textile_constraints=False, requires_ortools=True))
_add(AlgorithmSpec("u_line", "Ligne en U (ULBP)", "Miltenburg & Wijngaard (1994) : une opération se fait à l'aller "
                   "ou au retour du U ; un opérateur peut combiner début et fin de gamme. Cellules de câblage, "
                   "électronique, finition.", "ULBP-1 / ULBP-2 / ULBP-E",
                   ["cablage", "electronique", "textile", "general"], "exact (CP-SAT)",
                   [Param("mode", "str", "1", "Version du problème", choices=["1", "2", "E"]),
                    Param("stations", "int", None, "Nombre de postes (mode 2)", min=1), TL, WORKERS, SEED],
                   textile_constraints=False, requires_ortools=True))
_add(AlgorithmSpec("mixed_model", "Multi-variantes (MMALBP)", "Affectation commune à toutes les variantes ; mode "
                   "moyenne (temps pondérés) ou par_variante (chaque variante ≤ tolérance × cadence sur chaque poste) ; "
                   "moins de postes puis lissage ; MMALBP-2 avec `stations` ; analyse par variante et séquence de "
                   "lancement (poursuite d'objectif).", "MMALBP-1 / MMALBP-2",
                   ["cablage", "automobile", "textile", "electronique"], "exact (CP-SAT)",
                   [Param("mode", "str", None, "moyenne ou par_variante (défaut : mode de la gamme, sinon moyenne)",
                          choices=["moyenne", "par_variante", "average", "variant"]),
                    Param("tolerance", "float", None, "Charge max d'une variante en part de la cadence "
                          "(défaut : tolérance de la gamme, sinon 1,0)", min=0.5, max=2.0),
                    Param("method", "str", "cp_sat", "cp_sat ou rpw (rpw : mode moyenne, parité application)",
                          choices=["cp_sat", "rpw"]),
                    Param("stations", "int", None, "MMALBP-2 : nombre de postes", min=1),
                    Param("sequence", "bool", True, "Calculer la séquence de lancement"),
                    Param("variants", "list", None, "[{id, name, demand}] (sinon problem.variants)"),
                    Param("variant_times", "dict", None, "{op: {variante: temps}} (sinon operations[].variant_times)"),
                    TL, WORKERS, SEED],
                   extra_input="problem.variants + operations[].variant_times (format de l'application Flutter)",
                   textile_constraints=False, requires_ortools=True))
_add(AlgorithmSpec("two_sided", "Ligne bilatérale (TALBP)", "Bartholdi (1993), Kim et al. (2000) : postes "
                   "appariés gauche/droite, côté imposé L/R ou libre E, attentes dues aux précédences entre côtés "
                   "modélisées exactement ; moins de positions puis moins de postes.", "TALBP-1",
                   ["automobile", "aeronautique", "cablage"], "exact (CP-SAT)",
                   [Param("sides", "dict", None, "{op: L|R|E} (sinon operations[].side ; défaut E)"), TL, WORKERS, SEED],
                   extra_input="côté de chaque opération (L, R ou E)",
                   textile_constraints=False, requires_ortools=True))


def list_algorithms() -> List[dict]:
    from engine.solvers.cpsat_solver import ORTOOLS_AVAILABLE
    out = []
    for spec in ALGORITHMS.values():
        d = spec.public()
        d["available"] = (not spec.requires_ortools) or ORTOOLS_AVAILABLE
        out.append(d)
    return out


def _coerce(spec: AlgorithmSpec, params: Dict[str, Any]) -> Dict[str, Any]:
    known = {p.name: p for p in spec.params}
    out: Dict[str, Any] = {}
    for p in spec.params:
        if p.default is not None:
            out[p.name] = p.default
    for k, v in (params or {}).items():
        p = known.get(k)
        if p is None:
            raise ValueError(f"Paramètre inconnu « {k} » pour {spec.name} (attendus : {', '.join(known) or 'aucun'})")
        if v is None:
            out.pop(k, None)
            continue
        try:
            if p.type == "int":
                v = int(v)
            elif p.type == "float":
                v = float(v)
            elif p.type == "str":
                v = str(v)
            elif p.type == "bool":
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "oui", "yes")
        except (TypeError, ValueError):
            raise ValueError(f"Paramètre « {k} » : valeur invalide « {v} » ({p.type} attendu)")
        if p.choices is not None and v not in p.choices:
            raise ValueError(f"Paramètre « {k} » : {v!r} hors de {p.choices}")
        if p.min is not None and isinstance(v, (int, float)) and v < p.min:
            raise ValueError(f"Paramètre « {k} » : {v} < {p.min}")
        if p.max is not None and isinstance(v, (int, float)) and v > p.max:
            raise ValueError(f"Paramètre « {k} » : {v} > {p.max}")
        out[k] = v
    return out


def mixed_spec_from(problem_extra: Dict[str, Any], params: Dict[str, Any]):
    """Variantes depuis les paramètres ou depuis la gamme au format de l'application
    (variants, operations[].variant_times, mixed_model_mode average|variant, variant_tolerance)."""
    from engine.mixed_model import MixedSpec, Variant, normalize_mode
    vs = params.get("variants") or problem_extra.get("variants") or []
    variants = [Variant(id=str(v["id"]), name=str(v.get("name", "")), demand=float(v.get("demand", 1.0))) for v in vs]
    vt = params.get("variant_times")
    if not vt:
        vt = {str(o["id"]): {str(k): float(x) for k, x in (o.get("variant_times") or {}).items()}
              for o in problem_extra.get("operations", []) if o.get("variant_times")}
    mode = params.get("mode") or problem_extra.get("mixed_model_mode") or "moyenne"
    tol = params.get("tolerance")
    if tol is None:
        tol = float(problem_extra.get("variant_tolerance") or 1.0)
    return MixedSpec(variants=variants, variant_times=vt, mode=normalize_mode(mode), tolerance=float(tol))


def run_algorithm(name: str, problem: LineBalancingProblem, params: Optional[Dict[str, Any]] = None,
                  time_cap: Optional[float] = None,
                  problem_extra: Optional[Dict[str, Any]] = None) -> Tuple[BalancingResult, Dict[str, Any]]:
    """Exécute l'algorithme `name`. Renvoie (résultat standard, données propres à l'algorithme).
    `problem_extra` = gamme brute (dict) pour les champs hors modèle (variantes, côtés)."""
    spec = ALGORITHMS.get(name)
    if spec is None:
        raise KeyError(f"Algorithme inconnu « {name} ». Disponibles : {', '.join(ALGORITHMS)}")
    p = _coerce(spec, params or {})
    if time_cap is not None and "time_limit_seconds" in p:
        p["time_limit_seconds"] = min(float(p["time_limit_seconds"]), float(time_cap))
    extra: Dict[str, Any] = {}
    ms = problem.max_stations
    if name == "rpw":
        from engine.solvers.rpw_solver import solve_rpw
        return solve_rpw(problem, ms), extra
    if name == "cp_sat":
        from engine.solvers.cpsat_solver import solve_cp_sat
        return solve_cp_sat(problem, time_limit_seconds=int(p.get("time_limit_seconds", 10))), extra
    if name in ("lcr", "kilbridge_wester", "comsoal", "annealing"):
        from engine.solvers import heuristics as h
        f = {"lcr": h.solve_lcr, "kilbridge_wester": h.solve_kilbridge_wester,
             "comsoal": h.solve_comsoal, "annealing": h.solve_annealing}[name]
        return f(problem, ms, **p), extra
    if name in ("salbp_cpsat", "u_line"):
        from engine.solvers.salbp_cpsat import solve_salbp_cpsat
        return solve_salbp_cpsat(problem, layout="u" if name == "u_line" else "straight", **p), extra
    if name == "two_sided":
        from engine.solvers.two_sided import solve_two_sided
        sides = p.pop("sides", None) or {str(o["id"]): str(o["side"]) for o in (problem_extra or {}).get("operations", [])
                                          if o.get("side")}
        r = solve_two_sided(problem, sides, **p)
        extra["positions"] = len({sd.get("position") for sd in r.station_details})
        return r, extra
    if name == "mixed_model":
        from engine.mixed_model import compare_sequencing, minimum_part_set, period_demand, public_analysis
        from engine.solvers.mixed_cpsat import solve_mixed_model
        spec_m = mixed_spec_from(problem_extra or {}, p)
        r, a = solve_mixed_model(problem, spec_m, method=p.get("method", "cp_sat"), stations=p.get("stations"),
                                 time_limit_seconds=p.get("time_limit_seconds", 10.0),
                                 workers=p.get("workers", 1), seed=p.get("seed", 1))
        extra["mode"], extra["tolerance"] = spec_m.mode, spec_m.tolerance
        extra["analysis"] = public_analysis(a)
        if p.get("sequence", True) and r.station_details:
            mps = minimum_part_set(period_demand(spec_m))
            cmp = compare_sequencing(a, mps)
            extra["sequencing"] = {"minimum_part_set": mps,
                                   "leveled": {k: cmp["leveled"][k] for k in ("sequence", "total_utility_work", "max_drift", "units_with_utility", "utility_work")},
                                   "batch": {k: cmp["batch"][k] for k in ("sequence", "total_utility_work", "max_drift", "units_with_utility", "utility_work")}}
        return r, extra
    raise KeyError(name)  # pragma: no cover
