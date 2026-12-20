# Design — Publication automatique vers Famileo (MyNautilus)

Date : 2026-12-20 · Statut : proposé (en attente de validation)

## Intention & pourquoi
Aujourd'hui la Gazette Famileo de MyNautilus s'arrête à l'export d'un ZIP (photos +
`legendes.txt`) que Vincent ré-importe à la main dans Famileo (25-28 publications à créer
une par une). Objectif : un bouton **« Publier sur Famileo »** qui pousse toute la gazette
curée (photos + légendes + dates) dans la gazette familiale, sans ré-upload manuel.

## Objectifs
- Publier chaque photo « à publier » (`include=true`) de l'édition courante comme un post
  Famileo : image + légende (`text`) + date (`published_at` = `taken_at`).
- Déclenchement **manuel par bouton** (après curation), avec confirmation.
- **Idempotent** : re-cliquer ne republie pas ce qui est déjà posté ; on peut relancer pour
  rattraper les échecs.
- Rester léger : **pas de navigateur dans la stack backend** (httpx seul).

## Non-objectifs
- Pas de planification automatique (Vincent cure puis clique).
- 1 photo par post (pas de montage multi-photos ni « pleine page » en v1).
- Pas d'édition/suppression de posts Famileo existants.
- Pas de notifications.

## Anti-objectifs (échec même si « ça marche »)
- Contourner le reCAPTCHA par des techniques furtives → risque de blocage du **vrai compte
  familial**. Exclu.
- Stocker les identifiants en clair hors `.env`, ou committer une session.
- Double-poster, ou dépasser le quota Famileo sans le dire.

## Contraintes
- Famileo n'a **ni API publique ni envoi par e-mail**. Tout passe par `www.famileo.com`.
- Le **login** est protégé par reCAPTCHA v3 + WAF CloudFront (constaté au spike). Les appels
  d'**API de publication ne le sont pas** (prouvé par le projet de référence `O-Plums/famileo-helper`).
- Ne rien toucher sur seekure-srv01 / prod Digital Siege : le rebuild ne concerne que les
  conteneurs `mynautilus-*`. httpx est déjà une dépendance ; aucun ajout lourd.
- Vincent suit depuis l'iPhone : le repli « session navigateur » doit rester faisable sans Mac.

## Approches considérées
1. **Playwright qui automatise le login** (évasion reCAPTCHA) — **écartée** : fragile, course
   sans fin, et risque de faire flaguer le compte ; déjà bloquée par le WAF au spike.
2. **Playwright dans le backend pour publier** — **écartée** : ajoute ~2 Go de Chromium alors
   que l'API de publication est du HTTP simple une fois authentifié.
3. **Client httpx, login direct + repli session** — **retenue**. Le backend tente le login
   direct (`POST /login_check`) ; si Famileo le refuse (reCAPTCHA/WAF), repli sur une session
   que Vincent fournit une fois. Léger, et autonome si le login direct passe.

## Flux retenu (API, prouvée par la référence)
Base : `https://www.famileo.com`. Auth = cookies `PHPSESSID` + `XSRF-TOKEN`, en-têtes
`Accept: application/json`, `X-Requested-With: XMLHttpRequest`, `X-XSRF-TOKEN: <cookie XSRF décodé>`.

1. **Auth** (ordre) :
   - (A) `POST /login_check` form `_username`/`_password` → cookies de session.
   - (B) repli : session collée par Vincent (cookies `PHPSESSID`+`XSRF-TOKEN`), stockée dans
     `data/famileo/famileo_session.json` (0600), utilisée jusqu'à expiration.
   - Vérif : `GET /api/user/pad` → `pad_id` (la famille) ; 401/redirection ⇒ session morte.
2. **Par photo** (ordre chronologique, celles `include=true` sans `famileo_post_id`) :
   - `POST /api/v1/presigned_urls` → URL S3 présignée + champs → upload de l'image → `imageKey`.
   - `POST /api/families/{pad_id}/posts?return_validation_errors=1` (multipart) :
     `text`=légende, `image`=imageKey, `published_at`=`taken_at` ISO, `is_private=false`,
     `is_mosaic_excluded=false`, `is_full_page=false`.
   - Réponse → `familyPost.wall_post_id` ⇒ enregistré dans `FamileoPhoto.famileo_post_id`.
   - Petit délai (~1,5 s) entre posts.
3. **Erreurs Famileo** (`{code,msg}`) : 103 = quota gazette atteint (stop + message clair),
   104 = date invalide, 5110 = quota pleine page. Autres = échec de cette photo, on continue.

## Décisions de conception (mes choix)
- **Module** `backend/app/services/famileo_publish.py` (httpx + cookie jar).
- **Schéma** : 2 colonnes sur `FamileoPhoto` — `famileo_post_id TEXT NULL`,
  `famileo_published_at DATETIME NULL` (migration ad-hoc dans `_run_migration`).
  `GazetteEdition.status` passe à `published` quand toutes les `include` ont un `famileo_post_id`.
- **Idempotence** : on saute toute photo déjà pourvue d'un `famileo_post_id`.
- **Endpoint** `POST /api/famileo/editions/current/publish` (`require_admin`) →
  `{published, skipped, failed:[{id,error}], quota_reached}`.
- **UI** : bouton **« Publier sur Famileo »** sur l'écran Gazette, avec **confirmation**
  (« Publier N photos ? ») ; affiche le compte publié / en échec ; re-cliquer relance les échecs.
- **Identifiants** : `FAMILEO_EMAIL`/`FAMILEO_PASSWORD` déjà dans `.env` (jamais commités).
- **Sécurité/prudence** : paramètre optionnel `?limit=N` pour un **premier essai à 1 photo**
  (valider le rendu dans Famileo avant d'envoyer les 25).

## Laissé au réalisateur (détails de build)
- Forme exacte de la réponse `/api/v1/presigned_urls` (champs du POST S3, nom du champ fichier,
  d'où vient `imageKey`) : à relire dans `famileo-helper/src/famileo.js` (`uploadPostImage`,
  ~l.954-990) au moment du build.
- Repli (B) : UI pour coller la session, ou petit mode d'emploi pour l'extraire du navigateur.
- Question empirique ouverte (test login direct bloqué par le mode auto) : **le login direct
  (A) passe-t-il ?** On le saura au 1er clic « Publier » (c'est le backend qui s'authentifie,
  pas un appel de l'assistant). Le code gère les deux ; si (A) échoue → (B).

## Impact & risques
- Publication = action sortante vers le vrai compte familial → **confirmation + essai à 1 photo**.
- Dépendance à une UI/API tierce non documentée : peut casser si Famileo change ; erreurs
  cadrées et re-tentables.
