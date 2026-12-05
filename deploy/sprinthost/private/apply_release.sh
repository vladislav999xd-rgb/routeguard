#!/usr/bin/env bash
# Run only after explicit cutover approval. Archive and all backups stay outside public_html.
set -euo pipefail
umask 077
hash="${1:?Pass the verified release SHA256}"
[[ "$hash" =~ ^[0-9a-f]{64}$ ]] || { echo 'Invalid release identifier'; exit 2; }
domain="$HOME/domains/irbitdp.ru"
incoming="$domain/routeguard_releases/incoming/$hash.zip"
stage="$domain/routeguard_releases/staged/$hash"
backup="$domain/routeguard_backups/$(date -u +%Y%m%dT%H%M%SZ)-$hash"
[[ -f "$incoming" && -f "$domain/routeguard_app/.env" ]] || { echo 'Release or private environment missing'; exit 2; }
echo "$hash  $incoming" | sha256sum -c -
[[ ! -e "$stage" ]] || { echo 'Stage already exists'; exit 2; }
mkdir -p "$stage" "$backup"
unzip -q "$incoming" -d "$stage"
cp -p "$domain/routeguard_app/.env" "$stage/routeguard_app/.env"
chmod 600 "$stage/routeguard_app/.env"
python3.11 -m venv "$stage/routeguard_app/.venv"
"$stage/routeguard_app/.venv/bin/pip" install -r "$stage/routeguard_app/requirements.txt"
"$stage/routeguard_app/.venv/bin/python" "$stage/routeguard_app/manage.py" check
"$stage/routeguard_app/.venv/bin/python" "$stage/routeguard_app/manage.py" makemigrations --check --dry-run
DJANGO_STATIC_ROOT="$stage/public_html/static" "$stage/routeguard_app/.venv/bin/python" "$stage/routeguard_app/manage.py" collectstatic --noinput
# A verified database dump and a full private filesystem snapshot precede mutations.
"$stage/routeguard_app/.venv/bin/python" "$stage/private/db_snapshot.py" backup "$domain/routeguard_app/.env" "$backup/database.dump"
tar -czf "$backup/files.tar.gz" -C "$domain" public_html routeguard_app
chmod 600 "$backup/files.tar.gz" "$backup/database.dump"
sha256sum "$backup/files.tar.gz" "$backup/database.dump" > "$backup/SHA256SUMS"
echo "Backup verified: $backup"
cd "$backup" && sha256sum -c SHA256SUMS
mv "$domain/public_html" "$backup/public_html.before"
mv "$domain/routeguard_app" "$backup/routeguard_app.before"
mv "$stage/public_html" "$domain/public_html"
mv "$stage/routeguard_app" "$domain/routeguard_app"
cd "$domain/routeguard_app"
"$domain/routeguard_app/.venv/bin/python" "$domain/routeguard_app/manage.py" migrate --noinput
"$domain/routeguard_app/.venv/bin/python" "$domain/routeguard_app/manage.py" provision_team_demo
touch "$domain/public_html/site.wsgi"
echo "Cutover completed. Backup: $backup"
echo 'Set comanda password in a private SSH terminal: routeguard_app/.venv/bin/python routeguard_app/manage.py changepassword comanda'
