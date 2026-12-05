#!/usr/bin/env bash
set -euo pipefail
hash="${1:?Pass the deployed release SHA256}"
[[ "$hash" =~ ^[0-9a-f]{64}$ ]] || exit 2
domain="$HOME/domains/irbitdp.ru"
script="$domain/routeguard_releases/staged/$hash/private/monitor_routes.sh"
[[ -f "$script" ]] || exit 2
marker='# medmarshrut-monitor-routes'
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
crontab -l 2>/dev/null | sed '/# medmarshrut-monitor-routes/d' > "$tmp" || true
printf '*/10 * * * * /bin/bash %s %s\n' "$script" "$marker" >> "$tmp"
crontab "$tmp"
echo 'Route monitor cron installed; existing entries preserved.'
