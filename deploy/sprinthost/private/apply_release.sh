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
[[ -f "$domain/public_html/.htaccess" ]] || { echo 'Current web configuration missing'; exit 2; }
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
# Keep both sites in maintenance mode while the schema and directories change.
cp -p "$domain/public_html/.htaccess" "$backup/original.htaccess"
cp -p "$stage/public_html/.htaccess" "$stage/private/new.htaccess"
cat > "$backup/maintenance.htaccess" <<'EOF'
Options -Indexes
RewriteEngine On
RewriteRule ^ - [R=503,L]
EOF
# The file snapshot is taken before the maintenance gate; the database snapshot
# follows only after all in-flight transactions have finished.
tar -czf "$backup/files.tar.gz" -C "$domain" public_html routeguard_app
maintenance=0
switched=0
recover_on_error() {
    code=$?
    if (( code != 0 )); then
        if (( switched == 0 && maintenance == 1 )); then
            cp -p "$backup/original.htaccess" "$domain/public_html/.htaccess"
            echo 'Pre-cutover failure; original site reopened.' >&2
        elif (( switched == 1 )); then
            echo "Cutover failed. Maintenance remains; use rollback: $backup" >&2
        fi
    fi
}
trap recover_on_error EXIT
cp "$backup/maintenance.htaccess" "$domain/public_html/.htaccess"
chmod 644 "$domain/public_html/.htaccess"
maintenance=1
status="$(curl -ksS -o /dev/null -w '%{http_code}' https://irbitdp.ru/api/health/)"
[[ "$status" == 503 ]] || { echo "Maintenance gate failed (HTTP $status)"; exit 1; }
"$stage/routeguard_app/.venv/bin/python" "$stage/private/db_snapshot.py" quiescent "$domain/routeguard_app/.env" "$backup/database.dump"
"$stage/routeguard_app/.venv/bin/python" "$stage/private/db_snapshot.py" backup "$domain/routeguard_app/.env" "$backup/database.dump"
chmod 600 "$backup/files.tar.gz" "$backup/database.dump"
sha256sum "$backup/files.tar.gz" "$backup/database.dump" "$backup/original.htaccess" > "$backup/SHA256SUMS"
echo "Backup verified: $backup"
cd "$backup" && sha256sum -c SHA256SUMS
cp "$backup/maintenance.htaccess" "$stage/public_html/.htaccess"
chmod 644 "$stage/public_html/.htaccess"
switched=1
mv "$domain/public_html" "$backup/public_html.before"
mv "$domain/routeguard_app" "$backup/routeguard_app.before"
cp -p "$backup/original.htaccess" "$backup/public_html.before/.htaccess"
mv "$stage/public_html" "$domain/public_html"
mv "$stage/routeguard_app" "$domain/routeguard_app"
cd "$domain/routeguard_app"
"$domain/routeguard_app/.venv/bin/python" "$domain/routeguard_app/manage.py" migrate --noinput
"$domain/routeguard_app/.venv/bin/python" "$domain/routeguard_app/manage.py" provision_team_demo
cp -p "$stage/private/new.htaccess" "$domain/public_html/.htaccess"
touch "$domain/public_html/site.wsgi"
trap - EXIT
echo "Cutover completed. Backup: $backup"
echo 'Set comanda password in a private SSH terminal: routeguard_app/.venv/bin/python routeguard_app/manage.py changepassword comanda'
