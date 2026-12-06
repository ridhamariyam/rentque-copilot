#!/usr/bin/env bash
# Install the copilot's read-only access on Rentque's PRODUCTION database,
# then hand the new credentials straight to the copilot's Railway service.
#
# Run by the owner, from the rentque-copilot folder:   bash deploy/production_readonly.sh
#
# Additive only (see install_readonly.mjs): creates schema `copilot` + role
# `copilot_ro` in one transaction, aborts with nothing changed if either
# exists. The generated password is never printed; it goes to Railway via stdin.
set -euo pipefail

PROJECT_SERVICE=rental-migration      # runs the installer (has DATABASE_URL + node)
COPILOT_SERVICE=rentque-copilot       # receives COPILOT_RO_DATABASE_URL
SSH_KEY="${RAILWAY_SSH_KEY:-$HOME/.ssh/id_ed25519_railway}"
here="$(cd "$(dirname "$0")" && pwd)"

status="$(railway status 2>/dev/null)"
grep -q "Project: *rental-migration" <<<"$status" \
  || { echo "Link the rental-migration project first (railway link)."; exit 1; }
railway variables -s "$COPILOT_SERVICE" --json >/dev/null \
  || { echo "Service $COPILOT_SERVICE not found in this project."; exit 1; }

password="$(openssl rand -hex 32)"
views_b64="$(base64 -w0 "$here/../db/copilot_views.sql")"
program_b64="$(base64 -w0 "$here/install_readonly.mjs")"

echo "Installing read-only access on production (one transaction)..."
output="$(railway ssh -s "$PROJECT_SERVICE" -i "$SSH_KEY" \
  "cd /app 2>/dev/null; COPILOT_VIEWS_B64=$views_b64 COPILOT_RO_PASSWORD=$password node --input-type=module -e \"\$(echo $program_b64 | base64 -d)\"" 2>&1)" || true

report="$(printf '%s\n' "$output" | sed -n 's/.*COPILOT_INSTALL_OK //p' | tail -1)"
if [ -z "$report" ]; then
  echo "Install did NOT complete. Output:"; printf '%s\n' "$output" | grep -v "$password" | tail -20
  exit 1
fi
echo "Report: $report"

field() { printf '%s' "$report" | python3 -c "import json,sys; v=json.load(sys.stdin)['$1']; print(v if v is not None else '')"; }
[ "$(field database)" = "railway" ] || { echo "Unexpected database '$(field database)'; not configuring the copilot."; exit 1; }
[ "$(field grants_outside_copilot)" = "0" ] && [ "$(field can_read_customers)" = "False" ] \
  || { echo "Privilege check failed; not configuring the copilot."; exit 1; }
demo_shop="$(field demo_shop_id)"
[ -n "$demo_shop" ] && [[ "$demo_shop" != *,* ]] || { echo "Expected exactly one demo shop, got '$demo_shop'."; exit 1; }

printf '%s' "postgresql://copilot_ro:${password}@$(field db_host):$(field db_port)/$(field db_name)" \
  | railway variables -s "$COPILOT_SERVICE" --set-from-stdin COPILOT_RO_DATABASE_URL --skip-deploys >/dev/null
railway variables -s "$COPILOT_SERVICE" --set "COPILOT_ALLOWED_SHOP_IDS=$demo_shop" --skip-deploys >/dev/null
echo "Done. Copilot service configured for demo shop $demo_shop (password not shown)."
