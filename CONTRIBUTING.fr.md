# Contribuer

*[English](CONTRIBUTING.md) · Français*

Le projet n'est pas maintenu (voir le [README](README.fr.md)), mais les
copies (forks) sont les bienvenues. Voici comment il est construit et
testé.

## Tests

```bash
cd backend
pip install -r requirements-test.txt
python -m pytest                       # tests du serveur
pip install -r requirements-browser.txt
python -m playwright install --with-deps chromium
python -m pytest tests_browser         # les pages, dans Chromium sans interface
```

Les tests demandent les mêmes paquets système que l'image Docker
(`tesseract-ocr` et les bibliothèques de WeasyPrint; voir le `Dockerfile`),
et chaque exécution utilise un dossier de données temporaire.

- [`backend/tests/README.md`](backend/tests/README.md) indique quels fichiers de test couvrent quelle
  fonction, et décrit le corpus d'importation (`python -m app.corpus`), qui
  relit de vraies sources après un changement et signale celles qui
  sortent moins bien.
- Chaque test de navigateur échoue aussi sur une erreur JavaScript ou une
  violation de la Content-Security-Policy. `test_accessibility.py` passe
  axe-core sur chaque écran (anglais/clair, français/sombre); la règle du
  zoom est désactivée, puisque le zoom l'est exprès.

## Intégration continue

L'intégration continue (`.github/workflows/ci.yml`) s'exécute à chaque
envoi, chaque dimanche et sur demande : les deux suites de tests; une
vérification du code Python (ruff : noms non définis, importations
inutilisées, fonctions qui lisent une variable de boucle); une
vérification des noms non définis dans les scripts des pages (ESLint); un
audit des dépendances Python (celles de l'application et des tests) et
des paquets npm d'ESLint (avis modérés et plus graves); et une
construction Docker démarrée et vérifiée. L'image n'est publiée qu'une
fois ces étapes réussies;
l'exécution hebdomadaire la reconstruit donc avec l'image de base, les
racines et la version de Chrome les plus récentes (le nom de navigateur
qu'envoient les importations par lien). GitHub suspend les exécutions
planifiées après 60 jours sans commit.

## Organisation des sources

```
backend/app/        application FastAPI (main.py : démarrage, middleware), modèles, sauvegarde, HTTPS, On mange quoi?,
                    feeds.py (lecture, actualisation et conservation des fils), have.py (Ce que je peux faire avec…),
                    seasons.py (De saison au Québec), similar.py (Dans le même genre),
                    originals.py (les fichiers dont une recette a été lue),
                    db_helpers.py (lignes de réglages, listes JSON, lignes d'ingrédients par recette)
  routes/           l'API par domaine : recettes, étiquettes, have (Ce que je peux faire avec…), importation,
                    courriel, paramètres (avec l'apprentissage), sauvegarde, fils; common.py partagé
  ingestion/        lecture des liens, PDF (pdf_read), OCR (ocr), découpage en titre, ingrédients
                    et étapes (segment), fichiers Word et texte (document_read), courriels; étiquetage
  ml/               Paramètres -> Apprentissage (numpy seulement)
  templates/        le gabarit d'impression/PDF/HTML
backend/tests/      tests du serveur; corpus/ : cas du corpus d'importation
backend/tests_browser/  tests des pages (Playwright)
frontend/           l'application : index.html, js/app.js (un module JavaScript, sans compilation),
                    js/settings.js (les panneaux des Paramètres), js/add_recipe.js (la fenêtre Ajouter),
                    js/feeds.js (la page Fils, #feeds), js/icons.js (icônes au trait), js/i18n.js, css/;
                    js/have.js (Ce que je peux faire avec… et les produits de base des Paramètres);
                    js/cook.js (le mode cuisine); js/recipe.js (la fiche recette et sa modification);
                    js/select.js (le mode Sélection et ses actions groupées); js/filters.js (le
                    tiroir des étiquettes, les filtres, la recherche, le regroupement);
                    js/toggle_list.js (lignes avec interrupteur et × : règles des fils, produits de base);
                    js/amounts.js + js/weights.js : ajustement, Poids, Volumes;
                    js/share.js : le menu Partager (ces trois aussi pour On mange quoi?);
                    js/reference.js + js/reference-data.json : l'aide-mémoire (contenu et sources
                    dans le JSON, vérifiés par backend/tests/test_reference_charts.py)
frontend-picker/    la page On mange quoi? (port 8091)
docker-compose*.yml image publiée, construction depuis les sources, HTTPS par Traefik
```

### Déplacer du code hors d'un gros fichier

`app.js` et `routes/recipes.py` sont découpés par domaine, et seulement quand
une modification touche ce domaine. Un déplacement ne change aucun code :

- **Un nouveau module JavaScript** importe ce qu'il lui faut d'`app.js`, et
  `app.js` l'importe, donc le module s'exécute en premier. Son niveau supérieur
  ne contient que des déclarations de fonctions, des recherches d'éléments avec
  `$` et des constantes qui ne lisent rien d'`app.js`. Ses écouteurs vont dans
  une fonction `initX()` qu'`app.js` appelle là où ils étaient ajoutés, donc
  dans le même ordre. Un module ne peut pas affecter une variable qu'il
  importe; `app.js` exporte une fonction pour cela (par exemple
  `renderListIfStale()`).
- **Ajouter le fichier** à la liste des fichiers du service worker en changeant
  le nom de son cache, à `APP_MODULES` dans `backend/tests/conftest.py` et aux
  fichiers d'`eslint.config.mjs`.
- **Les commentaires suivent le code** qu'ils expliquent, dans `initX()` si
  c'est là qu'il est allé.
- **Les tests qui lisent les sources** ou remplacent une fonction déplacée
  visent son nouveau fichier dans le même commit.
- **Un nouveau routeur** va dans la liste des routeurs de `main.py`. Un chemin
  fixe comme `/api/recipes/duplicates` doit précéder un chemin à paramètre
  qui le couvre aussi, comme `/api/recipes/{recipe_id}`.
- **Vérifier :** les mêmes déclarations de premier niveau avant et après, et
  pour l'API, les mêmes routes.

## Le journal pendant le débogage

Chaque entrée porte l'étiquette de son domaine, comme `otp.scan`,
`otp.email`, `otp.url`, `otp.ocr`, `otp.feeds` et `otp.client` (les erreurs
des pages), p. ex.
`docker logs open-the-pantry 2>&1 | grep otp.scan`. `RECIPE_APP_LOG_LEVEL`
vaut `DEBUG` pour plus de détails, `WARNING` pour moins. Le fichier du
journal tourne à 1 Mo, et 3 anciens fichiers sont gardés.
