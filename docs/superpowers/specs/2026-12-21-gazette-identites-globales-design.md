# Identités globales + légendes nommées pour la gazette — Design

**Date :** 2026-12-21
**Statut :** approuvé (Vincent, 2026-12-21) — « Go implementer »

## Décisions arbitrées

- **Modèle : refonte complète (identités vraiment globales).** On reconstruit
  `people` (`trip_id` nullable) et `faces` (`photo_id` nullable + `famileo_photo_id`),
  l'appartenance d'une personne à un voyage est dérivée (union visages +
  trip_id d'origine), le matching devient global. **Sauvegarde de la base
  avant migration.**
- **Nommage : seulement les visages confirmés.** Une légende ne nomme que les
  personnes dont le propriétaire a **confirmé** le visage sur la photo. Les
  auto-reconnaissances (seuil 0.4) renseignent `person_id` mais ne nomment pas
  tant qu'elles ne sont pas confirmées → jamais de faux prénom affirmatif.
- **Idempotence visages** (réglé builder) : détecter les visages d'une photo de
  gazette seulement si elle n'en a pas déjà ; `prepare_edition` relançable sans
  dupliquer.
- **Garde troncature** (réglé builder) : remonter `stop_reason` depuis
  `_anthropic_vision` ; si `max_tokens`, logguer un avertissement (et régénérer
  une fois) pour qu'une légende coupée ne soit jamais publiée.

## Intention et pourquoi

Aujourd'hui, les légendes de la gazette Famileo sont « aveugles » aux identités :
`generate_famileo_caption` ne reçoit que la photo, la date, la ville et un
contexte texte libre **par moment** (remis à zéro à chaque édition). Résultat :
des légendes descriptives (« un chat noir », « une petite fille ») qui ne
**nomment** jamais les personnes.

Vincent veut deux choses :
1. Des légendes **de qualité qui nomment** les gens (et les animaux) des photos.
2. Un savoir qui **se cumule mois après mois** — nommer quelqu'un une fois suffit
   pour qu'il soit reconnu dans les gazettes suivantes, sans tout re-saisir.

Décision cadrée avec Vincent : **converger avec l'existant** côté Voyages
(reconnaissance faciale + fiches `Person`), en **identités globales** (une même
personne = une seule identité sur **tous** les voyages ET la gazette), plus un
**encart texte libre « profil famille »** pour ce que la reco faciale ne couvre
pas (chats, surnoms, contexte durable).

## Objectifs

- Une personne nommée une fois est reconnue **partout** (voyages + gazette) et
  dans les gazettes **futures** (cumulatif).
- Les légendes de gazette **nomment** automatiquement les personnes reconnues,
  avec leur rôle (« Linh, notre fille »), et s'appuient sur l'encart famille pour
  le reste (chats, contexte).
- Réutiliser le moteur existant (`detect_faces`, `find_matching_person`,
  `cluster_faces`, fiches `Person`) — pas de second système parallèle.

## Non-objectifs (v1)

- **Reconnaissance des animaux** : InsightFace ne détecte que les visages
  humains. Noctis et Luna passent par l'encart texte libre, pas par la reco.
- **Fusion automatique des doublons historiques** : les `Person` déjà créées par
  voyage restent des identités distinctes ; une action de **fusion manuelle**
  est prévue mais peut arriver en v1.1 si le périmètre déborde.
- Pas de nouveau planificateur ni de notifications (inchangé).

## Contraintes

- SQLite + migrations ad-hoc dans `_run_migration` (`ALTER TABLE ... ADD COLUMN`
  sous garde PRAGMA ; `create_all` ne crée que les tables neuves).
- Backend **baké dans l'image** → `docker compose build backend && up -d`.
- Tout texte utilisateur / prompt en **français**.
- Le worker de traitement doit rester **crash-proof** (fallbacks, jamais
  d'exception non gérée sur une mauvaise photo).
- GPS de la gazette : jamais renvoyé ni envoyé au LLM (inchangé).

## Approches considérées

**A. `Person` global (trip_id optionnel) — RECOMMANDÉE.**
`people.trip_id` devient nullable ; une `Person` est une identité **de toute
l'app**. L'appartenance d'une personne à un voyage est **dérivée des visages**
(les personnes ayant un visage sur une photo du voyage), au lieu du filtre
`trip_id`. Le matching devient global (toutes les personnes). Les visages de
gazette rejoignent la **même** table `faces`.
- *Pour* : vraie convergence, un seul concept (`Person`), une seule table de
  visages, matching trivialement global. Migration douce (les données
  existantes gardent leur comportement, les nouveaux matchs peuvent traverser
  les voyages).
- *Contre* : touche ~4 requêtes « people par voyage » (à dériver des visages) et
  la création de personne (plus forcément liée à un voyage).

**B. Couche `Identity` au-dessus de `Person`.**
`Person` reste par voyage ; une nouvelle table `Identity` regroupe des `Person` +
les visages de gazette. Moins de casse côté voyages, mais **deux concepts** à
maintenir et une UI de liaison Person↔Identity. Écartée : plus de complexité
conceptuelle pour un bénéfice de risque modéré, et éloigne de « un seul
système ».

→ **On retient A.**

## Modèle de données

> **Migration SQLite — rebuild de table (corrigé).** SQLite **applique** NOT NULL
> à l'INSERT (vérifié : `people.trip_id notnull=1`, `faces.photo_id notnull=1`).
> Rendre une colonne nullable impose donc un **rebuild** : `CREATE TABLE
> <x>_new (...)` avec le schéma cible, `INSERT INTO <x>_new SELECT ...`, `DROP
> TABLE <x>`, `ALTER TABLE <x>_new RENAME TO <x>`, puis recréer index et FK.
> `_run_migration` ne sait faire que `ADD COLUMN` : on y ajoute un helper de
> rebuild, **gardé** (ne rebuild que si le PRAGMA montre encore `notnull=1`),
> exécuté sous `PRAGMA foreign_keys=OFF` dans une transaction. **Sauvegarde de
> `travel_tracker.db` (dans le volume `photo_data`) juste avant.**

### `people` (rebuild)
- `trip_id` → **nullable** (indice d'origine, plus un filtre d'appartenance).
- Champs inchangés : `name`, `role`, `description`.
- (`is_family` écarté en v1 : non nécessaire au nommage.)

### `faces` (rebuild)
- `photo_id` → **nullable** (un visage vient soit d'une photo de voyage, soit
  d'une photo de gazette).
- Ajout `famileo_photo_id: int | None` (FK `famileo_photos.id`, `ON DELETE
  CASCADE`, indexé).
- Ajout `confirmed: bool = False` — `True` quand le propriétaire a **assigné
  manuellement** ce visage à une personne. L'auto-match met `person_id` mais
  laisse `confirmed=False`. **Seuls les visages `confirmed=True` nomment** dans
  une légende.
- Invariant applicatif : exactement un parmi `photo_id` / `famileo_photo_id` est
  renseigné.
- Embedding + crop stockés comme pour les visages de voyage (mêmes chemins de
  crops servis par `/face_crops`, propriétaire-only).

### Encart « profil famille » (texte libre)
- Nouvelle table singleton `gazette_settings` (id=1) avec
  `family_note: Text | None`, ou réutilisation d'une ligne de réglages existante.
  Choix builder : singleton dédié, plus simple à exposer. Éditable sur l'écran
  Gazette, injectée dans **chaque** légende de gazette.

## Intégration (points de couture)

1. **Matching global.** `_get_known_embeddings` ne filtre plus par `trip_id` :
   renvoie **toutes** les personnes ayant des embeddings. Utilisé par le
   traitement des photos de voyage **et** de gazette. (Conséquence voulue : les
   voyages aussi reconnaissent les personnes d'autres voyages.)

2. **Visages sur la gazette.** Pendant le traitement de la gazette (là où
   `count_faces` est appelé, `famileo.py:239`), remplacer par `detect_faces` →
   créer des `Face` (embedding + crop + bbox) rattachées à `famileo_photo_id`,
   renseigner `face_count` depuis le nombre réel, puis **auto-matcher**
   globalement (`find_matching_person`, `confirmed=False`). CPU-lourd → rester en
   threadpool. **Idempotent** : ne détecter que si la photo n'a aucun `Face`
   (`famileo_photo_id` absent), pour que re-`prepare_edition` ne duplique rien.

3. **Légendes nommées.** `generate_famileo_caption` gagne deux entrées :
   - `people: list[dict] | None` — `[{name, role, description}]` des personnes
     dont un visage **confirmé** (`Face.confirmed=True`) est sur cette photo. Les
     auto-matchs non confirmés ne sont **pas** passés → pas de faux prénom.
   - `family_note: str | None` — l'encart texte libre.
   Les deux sont injectées dans le prompt en réutilisant le style de
   `_build_trip_hint` (ex. « Personnes présentes : Linh (notre fille) ».
   « Contexte famille : … »). L'IA **n'invente pas** : si une personne n'est pas
   reconnue, elle n'est pas nommée (légende descriptive). Le site d'appel
   `_generate_caption_for` (main.py:654) construit `people` depuis les visages de
   la photo et lit `family_note`.

4. **Nommer les visages (UI).** Réutiliser le flux « nommer ces visages »
   existant, rendu **global** : `cluster_faces` sur les visages non identifiés de
   **tous** les sources (voyages + gazette) ; nommer une fois → auto-match
   partout et dans le futur. L'écran Gazette montre, par photo, les personnes
   reconnues et permet de corriger (assigner/détacher). Détail builder : un
   écran « Personnes » global, ou l'onglet people existant élargi.

5. **Endpoints people.** La liste des personnes d'un voyage devient une **union**
   (règle arbitrée) : personnes ayant un `Face` sur une photo du voyage **∪**
   personnes dont le `trip_id` d'origine = ce voyage (préserve les personnes
   créées à la main sans visage encore assigné). Concerne `main.py:1122, 2474,
   2698` et `list_unidentified_faces:2771`. `_get_known_embeddings` (2100)
   devient **global** (toutes les personnes, sans filtre `trip_id`).
   `create_person` n'exige plus de `trip_id` (création globale) ; un endpoint de
   création de personne hors voyage est ajouté pour la gazette. L'assignation
   manuelle d'un visage met `confirmed=True`.

6. **Préparation / régénération.** `prepare_edition` déclenche la détection de
   visages (idempotent) ; la génération de légendes passe `people` + `family_note`.
   `force=true` régénère tout. (Note de fiabilité : la génération doit détecter
   une réponse LLM coupée — `stop_reason == "max_tokens"` — et au minimum logguer,
   pour qu'une légende tronquée ne soit jamais publiée silencieusement ; cf. le
   bug de données corrigé le 2026-12-20.)

## Ce qui est laissé au builder

- Forme exacte de l'UI « Personnes globales / nommer les visages » (réutiliser
  l'onglet existant vs écran dédié), tant que : nommer une fois suffit, et la
  correction par photo est possible depuis la Gazette.
- Détail du stockage de l'encart famille (singleton dédié recommandé).
- Opportunité de `is_family` en v1.
- Stratégie de fusion des doublons historiques (action manuelle v1 ou v1.1).

## Risques

- **Refonte du « people » des voyages** : dériver l'appartenance des visages
  change un comportement qui marche. Mitigation : les données existantes gardent
  leur comportement (les personnes n'ont de visages que dans leur voyage
  d'origine au départ) ; les tests couvrent « une personne vue dans 2 voyages
  apparaît dans les deux ».
- **Coût CPU** de `detect_faces` sur toutes les photos de gazette (vs simple
  comptage) : rester en threadpool, idempotent.
