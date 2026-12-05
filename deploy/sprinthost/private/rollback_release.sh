#!/usr/bin/env bash
# Explicit destructive rollback, only with the exact private backup directory.
set -euo pipefail
umask 077
backup="${1:?Pass exact private backup directory}"
domain="$HOME/domains/irbitdp.ru"
[[ "$backup" == "$domain"/routeguard_backups/* && -f "$backup/SHA256SUMS" ]] || { echo 'Invalid backup'; exit 2; }
cd "$backup" && sha256sum -c SHA256SUMS
[[ -d "$backup/public_html.before" && -d "$backup/routeguard_app.before" && -f "$backup/original.htaccess" ]] || { echo 'Filesystem snapshot missing'; exit 2; }
hash="${backup##*-}"
helper="$domain/routeguard_releases/staged/$hash/private/db_snapshot.py"
[[ -f "$helper" && -f "$backup/database.dump" && -f "$domain/routeguard_app/.env" ]] || { echo 'Private restore helper or dump missing'; exit 2; }
"$domain/routeguard_app/.venv/bin/python" "$helper" verify "$domain/routeguard_app/.env" "$backup/database.dump"
echo 'This will replace the live database and site. Type ROLLBACK:'
read -r answer
[[ "$answer" == ROLLBACK ]] || exit 2
cp "$backup/maintenance.htaccess" "$domain/public_html/.htaccess"
chmod 644 "$domain/public_html/.htaccess"
"$domain/routeguard_app/.venv/bin/python" "$helper" quiescent "$domain/routeguard_app/.env" "$backup/database.dump"
"$domain/routeguard_app/.venv/bin/python" "$helper" restore "$domain/routeguard_app/.env" "$backup/database.dump"
mv "$domain/public_html" "$backup/public_html.failed.$(date -u +%s)"
mv "$domain/routeguard_app" "$backup/routeguard_app.failed.$(date -u +%s)"
mv "$backup/public_html.before" "$domain/public_html"
mv "$backup/routeguard_app.before" "$domain/routeguard_app"
cp -p "$backup/original.htaccess" "$domain/public_html/.htaccess"
touch "$domain/public_html/site.wsgi"
echo 'Rollback completed; verify /api/health/ and team login.'
