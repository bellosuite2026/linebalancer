# Catalogue d'algorithmes d'équilibrage (lot P2-b, API serveur)

Le moteur garde ses deux solveurs historiques (`rpw` par défaut, `cp_sat`), **inchangés** : une
requête `/v1/balance` sans `algorithm` répond exactement comme avant (contrôle « golden » sur 130 cas,
voir plus bas). Le catalogue ajoute des heuristiques textiles, des modèles exacts CP-SAT pour d'autres
secteurs (câblage, électronique, automobile) et le multi-variantes.

Code : `engine/solvers/catalog.py` (catalogue, paramètres, `run_algorithm`), `heuristics.py`,
`salbp_cpsat.py`, `mixed_cpsat.py` + `engine/mixed_model.py`, `two_sided.py`, `common.py`.
Tests : `tests/test_algorithms.py`. Exemples : `data/samples/multi/` et `data/samples/secteurs/`.

## API

| Route | Rôle |
|---|---|
| `GET /v1/algorithms` | catalogue : `name`, `label`, `description`, `problem_type`, `sectors`, `method`, `params` (nom, type, défaut, bornes, choix), `extra_input`, `textile_constraints`, `deterministic`, `available` |
| `POST /v1/algorithms/run` | `{algorithm, problem, params}` → `{algorithm, result: ResultOut, extra}`. `problem` = gamme au format `ProblemIn` ; les champs en plus de l'application Flutter sont lus : `variants`, `operations[].variant_times`, `mixed_model_mode` (`average`/`variant`), `variant_tolerance`, `operations[].side` |
| `POST /v1/balance` | nouveaux champs **facultatifs** `algorithm` et `params` ; absents = comportement historique (`solver`) |
| `POST /v1/orgs/{org}/runs` | (historique de l'atelier, lot P2-c) champs **facultatifs** `algorithm` et `params` (kind=`balance` seulement) : enregistrés dans la colonne JSON `params` du calcul (`params.algorithm`, `params.algorithm_params`, sans migration), la réponse renvoie aussi `algorithm` ; le résultat stocké ajoute `result.algorithm` et `result.extra`. La gamme brute (variantes, côtés) est lue comme pour `/v1/algorithms/run`. Absents = comportement historique |

`/health` et `/v1/solvers` ne changent pas (toujours `cp_sat`, `rpw`). La limite de temps de chaque
algorithme est plafonnée par `TLB_SYNC_TIME_LIMIT` (15 s) en synchrone et `TLB_JOB_TIME_LIMIT` en file.
Erreurs de paramètre ou d'algorithme inconnu : HTTP 422 avec un message en français.

## Algorithmes

| Nom | Problème | Secteurs | Méthode | Paramètres | À quoi ça sert |
|---|---|---|---|---|---|
| `rpw` | SALBP-1 | textile, général | heuristique (Helgeson & Birnie 1961) | — | défaut ; contraintes textiles complètes (postes multi-machines, partage des opérations longues, sections, ouvriers) |
| `cp_sat` | SALBP-1 | textile, général | exact, modèle complet postes/ouvriers | `time_limit_seconds` | solveur serveur historique |
| `lcr` | SALBP-1 | textile, général | Largest Candidate Rule (Moodie & Young 1965) | — | la plus longue opération disponible d'abord ; proche de la pratique d'atelier |
| `kilbridge_wester` | SALBP-1 | textile, général | Kilbridge & Wester (1961) | — | colonnes de précédence ; utile sur des gammes « larges » (beaucoup d'opérations en parallèle) |
| `comsoal` | SALBP-1 | textile, général | COMSOAL (Arcus 1966) | `iterations` (30), `seed` (1), `time_limit_seconds` | N constructions à priorités aléatoires ; graine fixe = reproductible |
| `annealing` | SALBP-1 | textile, général | recuit simulé sur les priorités | `iterations` (120), `seed`, `time_limit_seconds`, `initial_temperature`, `cooling` | part de RPW, n'est jamais moins bon que lui ; cherche un poste de moins ou un meilleur lissage |
| `salbp_cpsat` | SALBP-1 / 2 / E | général, électronique, câblage, automobile, textile | exact CP-SAT | `mode` (1, 2, E), `stations`, `time_limit_seconds`, `workers` (1), `seed` | mode 1 : moins de postes puis plus petite charge maximale ; mode 2 : cadence minimale pour N postes ; mode E : postes × cadence minimal sous la cadence cible |
| `u_line` | ULBP-1 / 2 / E | câblage, électronique, textile | exact CP-SAT (Miltenburg & Wijngaard 1994) | idem `salbp_cpsat` | cellule en U : un opérateur peut faire une opération du début et une de la fin de gamme |
| `mixed_model` | MMALBP-1 / 2 | câblage, automobile, textile, électronique | exact CP-SAT (+ `method=rpw` pour la parité) | `mode` (moyenne / par_variante), `tolerance`, `method`, `stations`, `sequence`, `variants`, `variant_times`, `time_limit_seconds` | plusieurs variantes sur la même ligne ; voir ci-dessous |
| `two_sided` | TALBP-1 | automobile, aéronautique, câblage | exact CP-SAT (Bartholdi 1993 ; Kim, Kim & Kim 2000) | `sides` ({op: L/R/E}), `time_limit_seconds` | produits larges travaillés des deux côtés (caisse, cabine, grande planche de faisceau) |

**Contraintes textiles.** `rpw`, `cp_sat`, `lcr`, `kilbridge_wester`, `comsoal` et `annealing` utilisent la
même construction que RPW (postes multi-machines, partage, sections, pourvoi par des ouvriers distincts) :
seule la règle de priorité change. Les modèles CP-SAT du catalogue (`salbp_cpsat`, `u_line`,
`mixed_model`, `two_sided`) sont des modèles « opérations seules » (précédences + temps) : postes
physiques et ouvriers sont affectés après coup comme RPW et les manques sont signalés (`compliant`
faux), pas évités ; temps de changement de machine compté dans le temps de poste mais pas dans le
modèle ; affectations imposées/interdites et groupes « même poste » ignorés.

**Déterminisme.** Heuristiques : graine fixe. CP-SAT du catalogue : 1 fil et graine fixe par défaut
(`workers`) — même réponse d'un appel à l'autre tant que la recherche se termine avant la limite de temps.
Le `cp_sat` historique (8 fils) ne l'est pas (affectations qui varient, nombre de postes stable).

### Multi-variantes (`mixed_model`)

Même modèle de données que l'application Flutter (`docs/MIXED_MODEL.md` du dépôt Flutter) : variantes et
demande (seule la proportion compte), temps par variante (0 = non faite), temps pondérés t̄ = Σ qᵥ tᵥ
arrondis à 4 décimales.

- **moyenne** : Σ t̄ ≤ cadence sur chaque poste ; contrôle par variante a posteriori.
- **par_variante** : en plus, Σ tᵥ ≤ tolérance × cadence pour chaque variante et chaque poste.
- Objectif : (1) moins de postes, (2) lissage Σᵥ qᵥ Σₚ chargeₚᵥ² à nombre de postes égal.
- `stations` = N : MMALBP-2, cadence minimale pour N postes.
- Opérations trop longues : r = max(t̄ / c, maxᵥ tᵥ / (tol × c)) ; ⌊r⌋ parts pleines + reliquat, temps de
  chaque variante au prorata (comme Flutter).
- `extra.analysis` : charges par poste et par variante, rendements pondéré et par variante, surcharges
  (> cadence × tolérance), lissage par variante, écart horizontal ; même calcul et mêmes arrondis que
  `analyzeMixedModel` (Dart).
- `extra.sequencing` (si `sequence`, défaut vrai) : plus petit lot répétable, séquence par poursuite
  d'objectif (Goal Chasing, Toyota) sur les charges par poste, simulation (débordement 10 %) et comparaison
  avec l'ordre par lots : renfort total, débordement maximal, unités aidées.
- `method=rpw` (mode moyenne) : RPW sur les temps pondérés = résultat identique à l'application.

### Ligne en U (`u_line`)

La ligne est « pliée » : positions 1..M à l'aller, M+1..2M au retour ; le poste k regroupe les positions
k et 2M+1−k ; précédence : position(prédécesseur) ≤ position(successeur). L'ordre des opérations d'un poste
dans `station_details` est l'aller puis le retour.

### Ligne bilatérale (`two_sided`)

Chaque position a un poste gauche (L) et un poste droit (R) qui travaillent en même temps. Chaque
opération reçoit position, côté et date de début dans le cycle ; pas de chevauchement sur un poste ; si
le prédécesseur est sur la même position (même côté ou en face), l'opération attend sa fin (attente
« dépendant de la séquence », modélisée exactement) ; tout finit dans la cadence. Objectif : positions,
puis postes. `station_details[]` porte en plus `position`, `side`, `schedule` (début/fin de chaque
opération), `finish_time`, `idle_inside` ; `extra.positions` = nombre de positions.

## Banc d'essai (serveur de développement, 1 fil, limite 10 s)

« conforme » = `compliant` (aucune violation : cadence, poste physique, ouvrier). La chemise
« postes + ouvriers » n'est conforme pour aucun algorithme avec l'effectif d'exemple (déjà le cas pour
RPW et CP-SAT historiques : compétences et postes manquants).

| cas | algorithme | paramètres | conforme | postes | opérateurs | cycle réel | rendement % | temps (s) | détail |
|---|---|---|---|---|---|---|---|---|---|
| chemise 1,5 (gamme seule) | rpw | {} | True | 13 | 13 | 1.5 | 84.6 | 0.0 |  |
| chemise 1,5 (gamme seule) | lcr | {} | True | 13 | 13 | 1.5 | 84.6 | 0.0 |  |
| chemise 1,5 (gamme seule) | kilbridge_wester | {} | True | 13 | 13 | 1.5 | 84.6 | 0.0 |  |
| chemise 1,5 (gamme seule) | comsoal | {} | True | 13 | 13 | 1.5 | 84.6 | 0.08 |  |
| chemise 1,5 (gamme seule) | annealing | {} | True | 13 | 13 | 1.5 | 84.6 | 0.39 |  |
| chemise 1,5 (gamme seule) | cp_sat | {"time_limit_seconds": 10} | True | 13 | 13 | 1.5 | 84.6 | 0.12 |  |
| chemise 1,5 (gamme seule) | salbp_cpsat | {} | True | 13 | 13 | 1.5 | 84.6 | 0.09 |  |
| chemise 1,5 (gamme seule) | u_line | {} | True | 12 | 12 | 1.5 | 91.7 | 0.87 |  |
| chemise 1,5 (gamme seule) | salbp_cpsat | {"mode": "E"} | True | 13 | 13 | 1.5 | 84.6 | 1.98 |  |
| chemise 1,5 (postes+ouvriers) | rpw | {} | False | 16 | 16 | 1.5 | 68.8 | 0.05 |  |
| chemise 1,5 (postes+ouvriers) | lcr | {} | False | 16 | 16 | 1.5 | 68.8 | 0.05 |  |
| chemise 1,5 (postes+ouvriers) | kilbridge_wester | {} | False | 15 | 15 | 1.5 | 73.3 | 0.05 |  |
| chemise 1,5 (postes+ouvriers) | comsoal | {} | False | 16 | 16 | 1.5 | 68.8 | 1.57 |  |
| chemise 1,5 (postes+ouvriers) | annealing | {} | False | 16 | 16 | 1.5 | 68.8 | 6.2 |  |
| chemise 1,5 (postes+ouvriers) | cp_sat | {"time_limit_seconds": 10} | False | 0 | 0 | 0.0 | 0.0 | 0.05 |  |
| chemise 1,5 (postes+ouvriers) | salbp_cpsat | {} | False | 13 | 13 | 1.5 | 84.6 | 0.09 |  |
| chemise 1,5 (postes+ouvriers) | u_line | {} | False | 12 | 12 | 1.5 | 91.7 | 0.84 |  |
| chemise 1,5 (postes+ouvriers) | salbp_cpsat | {"mode": "E"} | False | 0 | 0 | 0.0 | 0.0 | 1.98 |  |
| veste homme 1,5 | rpw | {} | True | 17 | 17 | 1.5 | 94.1 | 0.01 |  |
| veste homme 1,5 | lcr | {} | True | 18 | 18 | 1.5 | 88.9 | 0.01 |  |
| veste homme 1,5 | kilbridge_wester | {} | True | 18 | 18 | 1.5 | 88.9 | 0.01 |  |
| veste homme 1,5 | comsoal | {} | True | 18 | 18 | 1.5 | 88.9 | 0.15 |  |
| veste homme 1,5 | annealing | {} | True | 17 | 17 | 1.5 | 94.1 | 0.68 |  |
| veste homme 1,5 | cp_sat | {"time_limit_seconds": 10} | True | 17 | 17 | 1.5 | 94.1 | 1.53 |  |
| veste homme 1,5 | salbp_cpsat | {} | True | 17 | 17 | 1.5 | 94.1 | 0.55 |  |
| veste homme 1,5 | u_line | {} | True | 17 | 17 | 1.5 | 94.1 | 7.48 |  |
| veste homme 1,5 | salbp_cpsat | {"mode": "E"} | True | 17 | 17 | 1.5 | 94.1 | 8.2 |  |
| dos pantalon (ouvriers) | rpw | {} | True | 5 | 5 | 4.2 | 73.2 | 0.0 |  |
| dos pantalon (ouvriers) | lcr | {} | True | 5 | 5 | 4.2 | 73.2 | 0.0 |  |
| dos pantalon (ouvriers) | kilbridge_wester | {} | True | 5 | 5 | 4.2 | 73.2 | 0.0 |  |
| dos pantalon (ouvriers) | comsoal | {} | True | 5 | 5 | 4.2 | 73.2 | 0.08 |  |
| dos pantalon (ouvriers) | annealing | {} | True | 5 | 5 | 4.2 | 73.2 | 0.3 |  |
| dos pantalon (ouvriers) | cp_sat | {"time_limit_seconds": 10} | True | 5 | 5 | 4.2 | 73.2 | 0.01 |  |
| dos pantalon (ouvriers) | salbp_cpsat | {} | True | 5 | 5 | 4.2 | 73.2 | 0.01 |  |
| dos pantalon (ouvriers) | u_line | {} | True | 5 | 5 | 4.2 | 73.2 | 0.02 |  |
| dos pantalon (ouvriers) | salbp_cpsat | {"mode": "E"} | True | 5 | 5 | 4.2 | 87.1 | 0.02 |  |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "moyenne", "method": "rpw"} | True | 10 | 10 | 45.0 | 84.6 | 0.01 | pond. 84.63 % ; surcharges 4 |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "moyenne"} | True | 10 | 10 | 45.0 | 84.6 | 0.14 | pond. 84.63 % ; surcharges 4 |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "par_variante"} | True | 11 | 11 | 45.0 | 76.9 | 0.12 | pond. 76.94 % ; surcharges 0 |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "par_variante", "tolerance": 1.1} | True | 11 | 11 | 45.0 | 76.9 | 0.22 | pond. 76.94 % ; surcharges 0 |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "par_variante", "stations": 10} | True | 10 | 10 | 55.0 | 69.2 | 0.15 | pond. 69.25 % ; surcharges 0 |
| FPA-01 câblage, takt 45 s | mixed_model | {"mode": "moyenne", "stations": 9} | True | 9 | 9 | 47.5 | 89.1 | 0.15 | pond. 89.09 % ; surcharges 6 |
| FPA-01 câblage, max 10 postes | mixed_model | {"mode": "par_variante"} | False | 0 | 0 | 0.0 | 0.0 | 0.0 | pond. 0.0 % ; surcharges 0 |
| FPA-01 temps pondérés (mono-modèle) | salbp_cpsat | {} | True | 10 | 10 | 45.0 | 84.6 | 0.03 |  |
| FPA-01 temps pondérés (mono-modèle) | u_line | {} | True | 9 | 9 | 45.0 | 94.0 | 0.27 |  |
| chemise ML/MC 1,5 | mixed_model | {"mode": "moyenne", "method": "rpw"} | True | 13 | 13 | 1.5 | 81.7 | 0.0 | pond. 81.74 % ; surcharges 1 |
| chemise ML/MC 1,5 | mixed_model | {"mode": "moyenne"} | True | 12 | 12 | 1.5 | 88.6 | 0.21 | pond. 88.56 % ; surcharges 2 |
| chemise ML/MC 1,5 | mixed_model | {"mode": "par_variante"} | True | 13 | 13 | 1.5 | 81.7 | 0.93 | pond. 81.74 % ; surcharges 0 |
| Jackson c=7 | salbp_cpsat | {} | True | 8 | 8 | 7.0 | 82.1 | 0.01 |  |
| Jackson c=7 | u_line | {} | True | 7 | 7 | 7.0 | 93.9 | 0.06 |  |
| Jackson c=10 | salbp_cpsat | {} | True | 5 | 5 | 10.0 | 92.0 | 0.01 |  |
| Jackson c=10 | u_line | {} | True | 5 | 5 | 10.0 | 92.0 | 0.11 |  |
| Jackson c=13 | salbp_cpsat | {} | True | 4 | 4 | 12.0 | 88.5 | 0.01 |  |
| Jackson c=13 | u_line | {} | True | 4 | 4 | 12.0 | 88.5 | 0.08 |  |
| Jackson N=5 | salbp_cpsat | {"mode": "2", "stations": 5} | True | 5 | 5 | 10.0 | 92.0 | 0.02 |  |
| Jackson N=5 | u_line | {"mode": "2", "stations": 5} | True | 5 | 5 | 10.0 | 92.0 | 0.09 |  |
| faisceau planche c=5 | two_sided | {} | True | 6 | 6 | 5.0 | 93.3 | 0.02 | 4 positions |
| faisceau planche c=5 | salbp_cpsat | {} | True | 6 | 6 | 5.0 | 93.3 | 0.01 |  |
| faisceau planche c=6 | two_sided | {} | True | 6 | 6 | 6.0 | 77.8 | 0.02 | 3 positions |
| faisceau planche c=6 | salbp_cpsat | {} | True | 5 | 5 | 6.0 | 93.3 | 0.01 |  |
| faisceau planche c=8 | two_sided | {} | True | 4 | 4 | 7.0 | 87.5 | 0.07 | 3 positions |
| faisceau planche c=8 | salbp_cpsat | {} | True | 4 | 4 | 7.0 | 87.5 | 0.01 |  |
| faisceau planche c=10 | two_sided | {} | True | 3 | 3 | 10.0 | 93.3 | 0.01 | 2 positions |
| faisceau planche c=10 | salbp_cpsat | {} | True | 3 | 3 | 10.0 | 93.3 | 0.01 |  |

Lecture :
- **Chemise** (1,5 min) : 13 postes pour toutes les lignes droites (optimum CP-SAT) ; **ligne en U : 12 postes**.
  Avec postes et ouvriers, Kilbridge-Wester descend à 15 postes contre 16 pour RPW (toujours non conforme).
- **Veste homme** : RPW et recuit 17 postes (optimum), LCR / KW / COMSOAL 18.
- **FPA-01 câblage** (takt 45 s) : Moyenne 10 postes 84,63 % avec 4 surcharges (P2/P4 PREM, P5 CONF et PREM en
  RPW, identique à l'application) ; **Par variante 11 postes, 76,94 %, aucune surcharge** (BASE 68,28 %,
  CONF 82,63 %, PREM 92,53 %), à 100 % comme à 110 % ; **10 postes prouvés infaisables** ; MMALBP-2 : 10 postes
  Par variante → **55 s** (optimum) ; 9 postes en Moyenne → **47,5 s** (l'application trouve ≈ 50,0 s par
  dichotomie RPW). Séquence 10:7:3 identique à l'application, renfort 239,5 s contre 293,5 s par lots.
  Sur les temps pondérés, une **cellule en U tient en 9 postes** (94,0 %) contre 10 en ligne droite.
- **Chemise ML/MC** : Par variante 13 postes, 81,74 %, aucune surcharge (comme l'application) ; CP-SAT Moyenne
  trouve 12 postes (88,56 %) mais avec 2 surcharges par variante.
- **Jackson** (Scholl 1993) : les 6 optima SALBP-1 publiés sont retrouvés (c = 7, 9, 10, 13, 14, 21 → 8, 6, 5, 4,
  4, 3 postes) ; ligne en U à c = 7 : 7 postes au lieu de 8.
- **Faisceau sur planche bilatérale** (exemple fictif) : à 6 min, 3 positions (6 opérateurs) contre 5 postes en
  ligne simple — la ligne bilatérale raccourcit la ligne (positions) au prix d'opérateurs en plus ; à 10 min,
  2 positions / 3 postes.

## Contrôles avant mise en production (golden)

1. Avant toute modification : sorties de `rpw` (94 cas : fixtures de parité Flutter, `data/samples` × cadences
   × effectifs × 1 ou 3 machines, `exemple_tshirt_5postes.json`, `projet.json`, cadence minimale) et de `cp_sat`
   (34 cas, nombre de postes et statut) enregistrées ; après : sorties RPW **identiques octet pour octet**,
   CP-SAT mêmes statuts et nombres de postes.
2. API locale (uvicorn) : `/health`, `/v1/solvers`, `/v1/precheck`, `/v1/balance` (défaut, rpw, cp_sat),
   `/v1/min-cycle`, `/v1/export/json`, `/v1/jobs`, gamme Flutter avec champs en plus : réponses identiques
   (hors temps de calcul ; ordre des messages de `validation_errors` déjà variable d'un processus à l'autre).

## Limites

- Calcul enregistré avec `algorithm` à partir d'un `problem_id` : la gamme stockée ne garde que les champs `ProblemIn` (pas de variantes ni de côtés) ; l'application envoie donc la gamme complète.
- Modèles CP-SAT du catalogue sans postes multi-machines ni compétences dans le modèle (voir plus haut).
- Ligne en U : pas de temps de traversée entre les deux branches ; pas de multi-variantes en U.
- Ligne bilatérale : données de référence P9/P12/P24 de Kim et al. (2000) non reproduites ici (tableaux non
  accessibles) ; validée par un contrôle indépendant de la solution (côtés, chevauchements, attentes,
  cadence) et des bornes inférieures sur l'exemple ; pas de zonage ni de multi-variantes bilatéral.
- SALBP-E : nombre de postes entre ⌈Σt / cadence cible⌉ et une borne gloutonne ; une opération découpée en
  parts égales à la cadence empêche de descendre sous cette cadence.
- Taille : CP-SAT reste rapide jusqu'à ~60 opérations et ~20 postes ; au-delà, la limite de temps peut rendre
  une solution non prouvée optimale (`status` = FEASIBLE) ; ligne en U ≈ 4 à 8 fois plus lente que la ligne droite.
- Recuit simulé / COMSOAL : ~50 ms par évaluation sur une gamme de 30 opérations avec postes et ouvriers
  (5 variantes de construction par évaluation).

## Références

Helgeson & Birnie (1961) ; Kilbridge & Wester (1961) ; Moodie & Young (1965) ; Arcus (1966) ;
Jackson (1956) et jeu de données de Scholl (1993), https://assembly-line-balancing.de/salbp/benchmark-data-sets-1993 ;
Miltenburg & Wijngaard (1994), lignes en U ; Bartholdi (1993) et Kim, Kim & Kim (2000), lignes bilatérales ;
Monden (Toyota), poursuite d'objectif ; Scholl (1999), *Balancing and Sequencing of Assembly Lines*.
