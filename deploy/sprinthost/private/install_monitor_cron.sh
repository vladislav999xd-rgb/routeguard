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
umask 077
mkdir -p "$domain/routeguard_private"
old="$domain/routeguard_private/crontab-before-monitor-$(date -u +%Y%m%dT%H%M%SZ).txt"
crontab -l > "$old" 2>/dev/null || : > "$old"
legacy='30 * * * * * * * * * cd ~/domains/irbitdp.ru && php artisan schedule:run >> /dev/null 2>&1'
while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" == *"$marker"* ]] && continue
    if [[ "$line" == "$legacy" && ! -f "$domain/artisan" ]]; then
        printf '# inactive legacy entry (invalid syntax; artisan absent): %s\n' "$line" >> "$tmp"
    else
        printf '%s\n' "$line" >> "$tmp"
    fi
done < "$old"
printf '*/10 * * * * /bin/bash %s %s\n' "$script" "$marker" >> "$tmp"
crontab "$tmp"
echo "Route monitor cron installed; previous crontab backed up privately: $old"
