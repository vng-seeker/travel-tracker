# Identités globales + légendes nommées — Plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (native) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** La gazette nomme automatiquement les personnes dont le visage est confirmé, via des identités `Person` partagées entre voyages et gazette, cumulatives.

**Architecture:** Refonte vers identités globales — `people.trip_id` et `faces.photo_id` deviennent nullable (rebuild SQLite), `faces` gagne `famileo_photo_id` + `confirmed`, le matching devient global, les photos de gazette sont passées à la reco faciale, et `generate_famileo_caption` reçoit les personnes **confirmées** + un encart texte libre famille.

**Tech Stack:** FastAPI, SQLAlchemy 2.0, SQLite, InsightFace, Anthropic vision ; frontend React/TS/Vite.

**Spec:** docs/superpowers/specs/2026-12-21-gazette-identites-globales-design.md

## Global Constraints

- Migrations ad-hoc dans `_run_migration` (main.py) ; `create_all` ne crée que les tables neuves. Rendre une colonne nullable en SQLite = **rebuild** (CREATE new + copie + DROP + RENAME + recréer index/FK), gardé par PRAGMA, sous `PRAGMA foreign_keys=OFF` + transaction.
- **Sauvegarde de `data/travel_tracker.db` avant toute migration sur la prod.**
- Backend baké dans l'image → `docker compose build backend && up -d backend` pour déployer.
- Worker de traitement **crash-proof** : fallbacks, jamais d'exception non gérée.
- Tout texte utilisateur / prompt en **français**. GPS gazette jamais envoyé au LLM.
- Tests backend : conteneur `mn-test` (image `mynautilus-backend`, `backend` monté sur `/app`, `pip install pytest`), via `/tmp/claude-1000/s/707545600962/scratchpad/mntest.sh app/tests/<fichier>`. Chaque test utilise une base SQLite jetable (fichier temporaire), jamais la prod.

## Review Focus

- **Migration sur données réelles** : rebuild `people`/`faces` doit préserver toutes les lignes, embeddings (LargeBinary), FK `faces.person_id` (SET NULL) et cascade `faces.photo_id` (CASCADE). → Task 1 teste copie fidèle + idempotence.
- **Idempotence reco gazette** : re-`prepare_edition` ne doit pas dupliquer les `Face` ni double-compter `face_count`. → Task 2.
- **Faux positifs de nommage** : un auto-match (0.4) ne doit **jamais** nommer ; seul `confirmed=True` nomme. → Task 5 teste l'exclusion des non-confirmés.
- **Personne sans visage** : une `Person` créée à la main sans visage doit rester visible dans son voyage d'origine (union). → Task 4.
- **Invariant source du visage** : exactement un de `photo_id`/`famileo_photo_id`. → Task 2 (gazette) et Task 1 (schéma).

---

### Task 1 : Schéma — rebuild `people` et `faces`

**Files:**
- Modify: `backend/app/models.py` (Person, Face)
- Modify: `backend/app/main.py` (`_run_migration`)
- Test: `backend/app/tests/test_identity_migration.py`

**Interfaces:**
- Produces : `Person.trip_id: int | None` ; `Face.photo_id: int | None`, `Face.famileo_photo_id: int | None` (FK `famileo_photos.id`, ondelete CASCADE), `Face.confirmed: bool` (default False). Un helper `_rebuild_table_nullable(cur, table, create_sql, columns)` dans main.py.

- [ ] **Step 1 — test** `test_identity_migration.py` : créer une base jetable avec l'**ancien** schéma (`people.trip_id NOT NULL`, `faces.photo_id NOT NULL`, sans `famileo_photo_id`/`confirmed`), insérer 1 trip, 1 person(trip_id=1), 1 photo, 1 face(photo_id=…, embedding=b"x", person_id=…). Appeler la fonction de migration. Asserts :
  - `PRAGMA table_info(people)` → `trip_id` `notnull==0`.
  - `PRAGMA table_info(faces)` → `photo_id` `notnull==0`, colonnes `famileo_photo_id` et `confirmed` présentes.
  - La person et la face existent encore, `embedding == b"x"`, `person_id` conservé.
  - Re-appel de la migration : aucune erreur, compte de lignes inchangé (idempotent).
- [ ] **Step 2** — lancer le test → échoue (fonction/colonnes absentes).
- [ ] **Step 3** — models : `Person.trip_id` nullable ; `Face.photo_id` nullable, ajouter `famileo_photo_id`, `confirmed`.
- [ ] **Step 4** — main : dans `_run_migration`, ajouter `ADD COLUMN famileo_photo_id`, `ADD COLUMN confirmed` (gardés PRAGMA) ; ajouter `_rebuild_table_nullable` et l'appeler pour `people` (si `trip_id` notnull) et `faces` (si `photo_id` notnull), schéma cible recopié depuis models, sous `PRAGMA foreign_keys=OFF` + transaction, recréant les index existants.
- [ ] **Step 5** — relancer le test → passe.
- [ ] **Step 6** — commit.

### Task 2 : Reconnaissance faciale sur les photos de gazette

**Files:**
- Modify: `backend/app/services/famileo.py` (là où `count_faces` est appelé, ~239)
- Create/Modify: helper `detect_and_store_famileo_faces(db, famileo_photo, image_path)` (dans famileo.py)
- Test: `backend/app/tests/test_gazette_faces.py`

**Interfaces:**
- Consumes : `Face.famileo_photo_id`, `Face.confirmed` (Task 1) ; `detect_faces` (dict: embedding, crop_path, bbox_x/y/w/h, confidence), `find_matching_person`, un `_get_known_embeddings` global (Task 3 — en attendant, matcher avec la liste passée).
- Produces : `detect_and_store_famileo_faces(...) -> int` (nb de visages).

- [ ] **Step 1 — test** `test_gazette_faces.py` avec `detect_faces` monkeypatché renvoyant 2 faux visages : appeler le helper sur une `FamileoPhoto`. Asserts : 2 `Face` créées avec `famileo_photo_id` = la photo, `photo_id is None`, embeddings stockés, `confirmed is False` ; `famileo_photo.face_count == 2`. Re-appel : toujours 2 `Face` (idempotent, pas de doublon). Avec un `known_people` contenant l'embedding d'une personne, le visage correspondant reçoit `person_id` mais `confirmed is False`.
- [ ] **Step 2** — lancer → échoue.
- [ ] **Step 3** — implémenter le helper (calquer le motif main.py:312-327, source = `famileo_photo_id`, `confirmed=False`, garde idempotence : ne rien faire si la photo a déjà un `Face`). Dans `famileo.py`, remplacer le `count_faces` par un appel au helper (en threadpool côté appelant) et dériver `face_count` du résultat.
- [ ] **Step 4** — relancer → passe.
- [ ] **Step 5** — commit.

### Task 3 : Matching global

**Files:**
- Modify: `backend/app/main.py` (`_get_known_embeddings`)
- Test: `backend/app/tests/test_global_matching.py`

**Interfaces:**
- Produces : `_get_known_embeddings(db) -> list[dict]` (plus de paramètre `trip_id`), unifiant par personne les embeddings de **tous** ses `Face` (voyage + gazette).

- [ ] **Step 1 — test** : base avec 2 trips, person P (trip 1) ayant un Face voyage (emb b"a") ET un Face gazette (emb b"b"). `_get_known_embeddings(db)` → une entrée `{person_id:P, embeddings:[b"a", b"b"]}` ; une person sans embedding n'apparaît pas.
- [ ] **Step 2** — lancer → échoue (signature actuelle filtre par trip_id).
- [ ] **Step 3** — réécrire `_get_known_embeddings` sans filtre trip_id ; mettre à jour ses appelants (traitement photo voyage l.313, et l'appelant gazette Task 2) pour l'appeler sans trip_id.
- [ ] **Step 4** — relancer → passe.
- [ ] **Step 5** — commit.

### Task 4 : Endpoints people — union, création globale, confirmation

**Files:**
- Modify: `backend/app/main.py` (listes people par voyage : ~1122, 2474, 2698 ; `create_person` 2713 ; `assign_faces_to_person` 2760 ; `list_unidentified_faces` 2771)
- Modify: `backend/app/schemas.py` (`PersonCreate.trip_id` optionnel si présent)
- Test: `backend/app/tests/test_people_global.py`

**Interfaces:**
- Produces : liste people d'un voyage = union(visages du voyage, trip_id d'origine) ; `POST /api/people` (création sans voyage) ; assignation → `confirmed=True`.

- [ ] **Step 1 — test** : (a) person A trip 1 sans visage → apparaît dans la liste du trip 1 (union via trip_id). (b) person B (trip_id NULL) avec un Face sur une photo du trip 1 → apparaît dans la liste du trip 1 (union via visage). (c) création d'une person sans trip_id réussit. (d) assigner un visage à une person met `Face.confirmed = True`.
- [ ] **Step 2** — lancer → échoue.
- [ ] **Step 3** — implémenter : helper `people_for_trip(db, trip_id)` (union), utilisé par les endpoints de liste ; `create_person` accepte `trip_id` optionnel + route globale `POST /api/people` ; `assign` met `confirmed=True`.
- [ ] **Step 4** — relancer → passe.
- [ ] **Step 5** — commit.

### Task 5 : Légendes — personnes confirmées + encart famille

**Files:**
- Modify: `backend/app/services/ai_analyzer.py` (`generate_famileo_caption`)
- Modify: `backend/app/main.py` (`_generate_caption_for` ~654)
- Test: `backend/app/tests/test_caption_people.py`

**Interfaces:**
- Consumes : `Face.confirmed`, `family_note` (Task 6).
- Produces : `generate_famileo_caption(file, date_str=None, city=None, context=None, people=None, family_note=None)` ; le prompt inclut les personnes et l'encart.

- [ ] **Step 1 — test** (monkeypatch `_anthropic_vision` pour **capturer le prompt**) : avec `people=[{"name":"Linh","role":"notre fille","description":None}]` et `family_note="Les chats Noctis et Luna."`, le prompt contient « Linh », « notre fille » et « Noctis ». Un second appel sans people ne contient pas de bloc personnes. (Et un test au niveau `_generate_caption_for` : seuls les visages `confirmed=True` de la photo alimentent `people`.)
- [ ] **Step 2** — lancer → échoue.
- [ ] **Step 3** — étendre la signature + le prompt (style `_build_trip_hint`) ; dans `_generate_caption_for`, construire `people` depuis les `Face` **confirmés** de la photo (via `person_id`), lire `family_note`.
- [ ] **Step 4** — relancer → passe.
- [ ] **Step 5** — commit.

### Task 6 : Encart famille — stockage + endpoint

**Files:**
- Modify: `backend/app/models.py` (`GazetteSettings` singleton id=1, `family_note: Text|None`)
- Modify: `backend/app/main.py` (GET/PUT `/api/famileo/family-note`)
- Modify: `backend/app/schemas.py` (schéma in/out)
- Test: `backend/app/tests/test_family_note.py`

**Interfaces:**
- Produces : `GET /api/famileo/family-note -> {family_note}` ; `PUT` idem (require_admin) ; helper `get_family_note(db) -> str|None`.

- [ ] **Step 1 — test** : GET par défaut → `None`/"" ; PUT "Les chats…" ; GET → "Les chats…".
- [ ] **Step 2** — lancer → échoue.
- [ ] **Step 3** — modèle (créé par `create_all`), helper get-or-create singleton, endpoints.
- [ ] **Step 4** — relancer → passe.
- [ ] **Step 5** — commit.

### Task 7 : Garde anti-troncature des légendes

**Files:**
- Modify: `backend/app/services/ai_analyzer.py` (`_anthropic_vision`, `_text_from_response`/wrapper, `generate_famileo_caption`)
- Test: `backend/app/tests/test_caption_truncation_guard.py`

**Interfaces:**
- Produces : `_anthropic_vision` expose le `stop_reason` (via un retour `(text, stop_reason)` ou un attribut) ; `generate_famileo_caption` régénère **une** fois si `stop_reason == "max_tokens"` et logue un avertissement.

- [ ] **Step 1 — test** (monkeypatch) : une 1re réponse `stop_reason="max_tokens"` (texte coupé) puis une 2e `stop_reason="end_turn"` (texte complet) → `generate_famileo_caption` renvoie le texte complet et a appelé le modèle 2 fois. Si les deux sont `max_tokens`, renvoie quand même la meilleure et logue.
- [ ] **Step 2** — lancer → échoue.
- [ ] **Step 3** — implémenter (sans casser `analyze_photo` qui partage `_anthropic_vision` : garder une signature rétro-compatible, p. ex. un paramètre `with_stop_reason=False`).
- [ ] **Step 4** — relancer → passe ; relancer la suite entière.
- [ ] **Step 5** — commit.

### Task 8 : Frontend — confirmer les personnes + encart famille

**Files:**
- Modify: `frontend/src/components/Gazette/Gazette.tsx` (afficher les personnes reconnues par photo, bouton confirmer/assigner, éditeur de l'encart famille)
- Modify: `frontend/src/types/index.ts` (champs people/confirmed, family_note)
- Modify: `frontend/src/api/client.ts` (appels family-note, assign, people)
- Verify: `cd frontend && npm run build`

**Interfaces:**
- Consumes : endpoints Task 4 (people/assign), Task 6 (family-note), et les personnes confirmées renvoyées par l'édition courante.

- [ ] **Step 1** — types + client pour family-note et l'assignation de visages de gazette.
- [ ] **Step 2** — UI : éditeur de l'encart famille (charge/sauve) ; par photo, liste des personnes reconnues avec action « confirmer » / « c'est X » ; indiquer visuellement confirmé vs proposé.
- [ ] **Step 3** — `npm run build` (tsc) → aucune erreur.
- [ ] **Step 4** — commit.

---

## Déploiement (hors boucle de tâches, après revue finale)

1. **Sauvegarde** : `docker exec mynautilus-backend-1 cp /app/data/travel_tracker.db /app/data/travel_tracker.db.bak-<date>` (dans le volume).
2. Tester la migration sur une **copie** de la vraie base (conteneur jetable) avant de déployer.
3. `docker compose build backend && docker compose up -d backend` ; vérifier `/api/health`, PRAGMA des colonnes, logs de démarrage propres, voyages/visages intacts.
4. `cd frontend && npm run build` (nginx sert `dist` en direct).
5. Préparer une édition de test (prochaine gazette) pour vérifier reco + nommage de bout en bout.
