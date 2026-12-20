#!/usr/bin/env bash
# Rafraîchit la session Famileo de secours et l'installe dans le backend.
#
# Le login direct de l'API Famileo est protégé par reCAPTCHA : impossible en
# httpx pur. On passe donc par un vrai navigateur (Playwright, headless) une
# fois ; la session capturée (avec REMEMBERME, « Rester connecté ») dure ~1 an.
# À relancer quand la publication échoue avec « session Famileo expirée ».
#
# Prérequis : FAMILEO_EMAIL / FAMILEO_PASSWORD dans .env ; Docker ; le conteneur
# backend (mynautilus-backend-1) en marche.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a; . ./.env; set +a
: "${FAMILEO_EMAIL:?FAMILEO_EMAIL manquant dans .env}"
: "${FAMILEO_PASSWORD:?FAMILEO_PASSWORD manquant dans .env}"

OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
IMG="mcr.microsoft.com/playwright/python:v1.47.0-jammy"

echo "→ Login navigateur Famileo (Playwright headless)…"
docker run --rm -e FAMILEO_EMAIL -e FAMILEO_PASSWORD \
  -v "$PWD/scripts:/work:ro" -v "$OUT:/out" \
  "$IMG" \
  bash -lc "pip install -q playwright==1.47.0 && python -u /work/famileo_login.py"

echo "→ Installation de la session dans le backend…"
docker exec mynautilus-backend-1 mkdir -p /app/data/famileo
docker cp "$OUT/famileo_session.json" mynautilus-backend-1:/app/data/famileo/famileo_session.json
docker exec mynautilus-backend-1 chmod 600 /app/data/famileo/famileo_session.json

echo "✓ Session Famileo rafraîchie et installée."
