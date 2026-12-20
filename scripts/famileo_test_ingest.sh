#!/usr/bin/env bash
# Test the Gazette Famileo ingest endpoint.
#
# Usage:
#   BASE_URL=https://photos.seek3r.com \
#   TOKEN=<bearer-token-from-the-CLI> \
#   CF_ID=<cf-access-client-id> CF_SECRET=<cf-access-client-secret> \
#   ./scripts/famileo_test_ingest.sh [image.jpg]
#
# - BASE_URL  : site root (default http://localhost:8000 for a local backend).
# - TOKEN     : application Bearer token (see `python -m app.famileo_tokens create`).
# - CF_ID/CF_SECRET : Cloudflare Access service token headers. Required through the
#                     public hostname; omit for a direct-to-backend local test.
# - image.jpg : a JPEG/HEIC to send. If omitted, a throwaway JPEG is generated
#               (needs ImageMagick `convert`, else pass your own file).
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
URL="$BASE_URL/api/famileo/ingest"
IMG="${1:-}"

if [[ -z "${TOKEN:-}" ]]; then
  echo "ERREUR : exporte TOKEN=<bearer> (voir: python -m app.famileo_tokens create \"label\")" >&2
  exit 2
fi

# Cloudflare Access service-token headers (only needed via the public hostname).
cf_headers=()
if [[ -n "${CF_ID:-}" && -n "${CF_SECRET:-}" ]]; then
  cf_headers=(-H "CF-Access-Client-Id: $CF_ID" -H "CF-Access-Client-Secret: $CF_SECRET")
fi

# Make a sample image if none was given.
if [[ -z "$IMG" ]]; then
  IMG="$(mktemp --suffix=.jpg)"
  if command -v convert >/dev/null 2>&1; then
    convert -size 1200x900 xc:steelblue "$IMG"
  else
    echo "ERREUR : pas d'image fournie et ImageMagick absent. Passe un fichier en argument." >&2
    exit 2
  fi
  echo "Image de test générée : $IMG"
fi

TAKEN_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
FN="$(basename "$IMG")"

req() {  # label  extra-curl-args...
  local label="$1"; shift
  echo "=== $label ==="
  curl -sS -o /tmp/famileo_resp.$$ -w "HTTP %{http_code}\n" "$@" || true
  cat /tmp/famileo_resp.$$ 2>/dev/null && echo || true
  rm -f /tmp/famileo_resp.$$
  echo
}

req "1. Ingestion valide (attendu 200 {received:1})" \
  "${cf_headers[@]}" -H "Authorization: Bearer $TOKEN" \
  -F "file=@$IMG;type=image/jpeg" \
  --form-string "taken_at=$TAKEN_AT" --form-string "filename=$FN" \
  "$URL"

req "2. Doublon : mêmes octets (attendu 200 {duplicates:1})" \
  "${cf_headers[@]}" -H "Authorization: Bearer $TOKEN" \
  -F "file=@$IMG;type=image/jpeg" --form-string "filename=$FN" \
  "$URL"

req "3. Sans token Bearer (attendu 401)" \
  "${cf_headers[@]}" \
  -F "file=@$IMG;type=image/jpeg" \
  "$URL"

echo "Terminé. (Le doublon est normal si tu relances le script avec la même image.)"
