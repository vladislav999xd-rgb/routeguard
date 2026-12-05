#!/usr/bin/env bash
set -euo pipefail
domain_root="$HOME/domains/irbitdp.ru"
app="$domain_root/routeguard_app"
mkdir -p "$domain_root/routeguard_private/logs"
flock -n "$domain_root/routeguard_private/monitor.lock" "$app/.venv/bin/python" "$app/manage.py" monitor_routes >> "$domain_root/routeguard_private/logs/monitor.log" 2>&1
