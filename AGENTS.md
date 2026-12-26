# AGENTS.md

Guide de contribution pour le projet **Textile Line Balancer**.

## Commandes

```bash
# Environnement virtuel
source .venv/bin/activate

# Tests (moteur + GUI)
QT_QPA_PLATFORM=offscreen pytest tests/ -v

# Lint / format
black gui/ engine/ tests/
mypy engine/   # optionnel

# Lancer l'interface
python -m gui.main

# Lancer l'équilibrage CLI
python scripts/balance.py --sam data/samples/... --cycle-time 1.5 --solver rpw
```

## Architecture

- `engine/` : logique métier pure (modèles, solveurs, parsers, adaptateurs). **Aucune dépendance GUI.**
  - `engine/resources.py` (v2.2) : postes multi-machines, fractionnement des opérations > cadence (parts + reliquat), affectation des postes et des ouvriers (compétences + rendement, méthode hongroise). Partagé par RPW et CP-SAT. Options du problème : `max_machines_per_station` (3), `machine_change_time` (0), `section_policy` (prefer|strict), `split_mode` (share|parallel) ; `Worker.skill_levels` = matrice de polyvalence. Voir `docs/saas/RECHERCHE_ALGO.md`.
  - Catalogue d'algorithmes (lot P2-b, `docs/ALGORITHMES.md`) : `engine/solvers/catalog.py` (`ALGORITHMS`, `run_algorithm`), heuristiques LCR / Kilbridge-Wester / COMSOAL / recuit (`heuristics.py`, même construction que RPW via `solve_with_priority`), SALBP-1/2/E et ligne en U (`salbp_cpsat.py`), multi-variantes MMALBP + séquencement (`mixed_cpsat.py`, `engine/mixed_model.py`, parité Flutter), ligne bilatérale (`two_sided.py`). Le registre historique `registry` (rpw, cp_sat) et `solve_rpw` ne changent pas : toute modification doit garder les sorties RPW identiques (contrôle golden).
- `gui/` : présentation PySide6, découpée par responsabilité :
  - `main.py` — point d'entrée (< 30 lignes)
  - `main_window.py` — MainWindow : composition des vues, coordination (~660 lignes)
  - `balance_bar.py` — BalanceBar : contrôles solveur + terminal + runner thread
  - `project_io.py` — Import/export projets (new, load, save, SAM, glTF)
  - `node_editor.py` — Vue Logique (graphe de nœuds)
  - `inspector.py` — panneau propriétés (3 vues)
  - `theme.py` — source unique des constantes visuelles (couleurs, styles, icônes)
  - `viz_widgets.py` — Yamazumi / Spaghetti / Gantt / Résultats
  - `balance_runner.py` — worker thread d'équilibrage
  - `layout_toolbar.py` — outils Implantation 2D
  - `svg_icons.py` — loader d'icônes SVG (machines + UI)
- `api/` : API FastAPI du SaaS (adaptateur fin, **aucune logique métier** ; dépend de `engine/`, jamais de `gui/`). Lancer : `uvicorn api.main:app --reload`. Doc : `api/README.md`.
- `tests/` : `tests/test_algorithms.py` (catalogue P2-b), 72 tests moteur + 20 GUI + `tests/test_engine_multi.py` (moteur v2.2 : multi-machines, partage, ouvriers) + `tests/test_api.py` (API) + `tests/test_api_saas.py` (comptes, hors-ligne).
- `supabase/migrations/` : schéma Postgres (ateliers, membres, offres, lignes, gammes, calculs) + RLS. Toute évolution de schéma = nouveau fichier horodaté, jamais de modification d'une migration appliquée.
- `scripts/e2e_supabase.py` : test de bout en bout contre un vrai projet Supabase ; `scripts/e2e_admin.py` : super admin (/v1/admin/*).
- `api/routes_production.py` + `api/production.py` + `web/src/pages/Production*.tsx` : suivi de production en direct (sessions depuis un calcul, saisie tablette /production/:id/saisie avec file hors ligne, tableau de bord). `scripts/e2e_production.py`.
- `api/routes_twin.py` + `api/twin.py` + `web/src/pages/Twin.tsx` (/jumeau/:runId) : jumeau numérique (plan 2D animé, implantation ligne/U/libre, scénarios « et si », réel vs simulé). Simulation = `engine/simulation.py` (`simulate_line_day`, `apply_scenario`, `lean_check`, ajout v2.3 sans toucher aux solveurs). Tables `line_layouts`, `twin_simulations`. `scripts/e2e_twin.py`.
- `engine/workshop.py` + `api/routes_workshop.py` + `web/src/pages/WorkshopPlan.tsx` (/atelier/plan) + `web/src/pages/TwinHome.tsx` (/jumeau) + `web/src/lib/workshop.ts` : plan d'atelier (cartographie : fond importé calibré, murs, allées, zones, machines, contrôles), stations placées sur les machines réelles, distances par les allées (`layout.distances` lu par la simulation). Table `workshop_plans`, bucket privé `workshop-plans`. `tests/test_workshop.py`.
- `engine/des/` (v3.1) : simulation à événements discrets (type FlexSim), séparée des solveurs. `conveyor.py` + `conveyor_sim.py` = convoyeur suspendu (rail, dérivations, cintres adressables, routage selon la gamme + réaffectation par compétences). Page `/simulation/:runId`, API `api/des.py` + `api/routes_des.py`. Rail dessinable sur le plan (élément `rail`). Doc : `docs/saas/SIMULATION_DES.md`. Tests `tests/test_des.py`, `tests/test_des_conveyor.py`.
- `engine/des/optimize.py` + `api/optimizer.py` + `web/src/pages/Optimizer.tsx` (/optimiseur/:runId) : optimiseur NSGA-II sur le modèle DES (effectifs, paquets, encours, agents de liaison, cintres, placement ; objectifs pièces / coût minute / encours / marche), `twin_simulations.kind = 'opt'`. Tests `tests/test_des_optimize.py`, e2e `scripts/e2e_opt.py`.
- `api/routes_admin.py` + `web/src/pages/Admin.tsx` : espace super admin (rôle dans `private.platform_admins`).
- `gui/assets/` : icônes machines (15 SVG), icônes UI (10 SVG), ATTRIBUTION.txt.

## Conventions

- `engine/` ne doit jamais importer depuis `gui/` ni `api/`.
- Pas de `sys.path.insert` (imports de packages via `pyproject.toml`).
- Source unique de construction du problème : `engine/builders.build_problem_from_workflow`.
- Pont v1<->v2 : `engine/adapters.py` (`unified_to_problem`, `problem_to_unified`).
- Source unique de constantes visuelles : `gui/theme.py` (couleurs, styles, dimensions nœuds).

## Avant de committer

1. Lancer `QT_QPA_PLATFORM=offscreen pytest tests/ -q` — tous les tests doivent passer (72).
2. Vérifier que `python -m gui.main` démarre (utiliser `QT_QPA_PLATFORM=offscreen` en CI/sans écran).
3. Lancer `python -c "import ast; ast.parse(open('gui/main_window.py').read())"` pour vérifier la syntaxe.

## Hébergement (2026-10-27)
- Interface web : site statique Render gratuit « linebalancer » (srv-dbghps0m7kps739cokr0), https://linebalancer.onrender.com, build `npm ci && npm run build` dans web/, publication dist/, réécriture SPA `/*` → `/index.html`, déploiement auto sur main. Voir render.yaml.
- API : Render tlb-api, https://tlb-api.onrender.com (TLB_CORS_ORIGINS inclut la nouvelle et l'ancienne origine).
- Ancienne adresse https://linebalancer.netlify.app : mini site de redirection 301 (route par route) vers linebalancer.onrender.com, déployé à la main ; aucun build Netlify actif. Ne plus rien publier sur Netlify.
