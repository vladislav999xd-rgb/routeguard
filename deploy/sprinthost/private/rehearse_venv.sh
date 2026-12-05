#!/usr/bin/env bash
# Check that the exact hosted Python target still works after a directory move.
set -euo pipefail
umask 077
hash="${1:?Pass release SHA256}"
[[ "$hash" =~ ^[0-9a-f]{64}$ ]] || exit 2
domain="$HOME/domains/irbitdp.ru"
archive="$domain/routeguard_releases/incoming/$hash.zip"
probe="$domain/routeguard_releases/venv_probe/$hash"
[[ -f "$archive" && ! -e "$probe" ]] || exit 2
mkdir -p "$probe/from" "$probe/to"
trap '[[ "$probe" == "$domain/routeguard_releases/venv_probe/$hash" ]] && rm -rf -- "$probe"' EXIT
unzip -q "$archive" 'routeguard_app/*' -d "$probe/from"
python3.11 -m venv "$probe/from/routeguard_app/.venv"
"$probe/from/routeguard_app/.venv/bin/pip" install -q --disable-pip-version-check -r "$probe/from/routeguard_app/requirements.txt"
mv "$probe/from/routeguard_app" "$probe/to/routeguard_app"
"$probe/to/routeguard_app/.venv/bin/python" -c 'import django, psycopg, sys; assert sys.prefix == sys.argv[1]; print("Relocated Python, Django and psycopg OK")' "$probe/to/routeguard_app/.venv"
cd "$probe/to/routeguard_app"
DJANGO_DEBUG=1 .venv/bin/python manage.py check
