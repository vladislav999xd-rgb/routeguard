"""Transfer Cloud.ru settings via SSH stdin into the private server .env only.

Run only during an approved cutover. No secret is placed in a command argument,
archive, repository file or public_html.
"""

import argparse
import base64
import json
import subprocess
from pathlib import Path

from dotenv import dotenv_values


REMOTE = r'''
import json, os, shutil, sys, tempfile
from pathlib import Path
from dotenv import set_key
p = Path.home() / 'domains/irbitdp.ru/routeguard_app/.env'
if not p.is_file() or 'public_html' in p.parts:
    raise SystemExit('Private environment missing')
settings = json.load(sys.stdin)
allowed = {'AI_ENABLED','AI_PROVIDER','AI_BASE_URL','AI_API_KEY','AI_MODEL',
           'AI_EXTRACTION_MODEL','AI_SCRIPT_MODEL','AI_ALLOWED_MODELS',
           'AI_TIMEOUT','AI_RETRIES','AI_FALLBACK_ENABLED','AI_FALLBACK_MODEL',
           'AI_DAILY_TOKEN_BUDGET'}
if set(settings) - allowed:
    raise SystemExit('Unexpected setting')
fd, temporary = tempfile.mkstemp(prefix='.env.', dir=str(p.parent))
os.close(fd)
try:
    shutil.copyfile(p, temporary)
    for key, value in settings.items():
        set_key(temporary, key, value, quote_mode='always')
    os.chmod(temporary, 0o600)
    os.replace(temporary, p)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
print('Private AI settings updated; no secret displayed.')
'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enable", action="store_true", help="Enable AI only after hosting timeout verification")
    parser.add_argument("--key", default=str(Path.home() / ".ssh" / "routeguard_sprinthost_ed25519"))
    options = parser.parse_args()
    local_env = dotenv_values(Path(__file__).resolve().parent.parent / ".env")
    key = local_env.get("AI_API_KEY")
    if not key:
        raise SystemExit("Local AI_API_KEY is missing; nothing sent")
    model = "GigaChat/GigaChat-4-708B-A41"
    values = {
        "AI_ENABLED": "1" if options.enable else "0",
        "AI_PROVIDER": "cloudru",
        "AI_BASE_URL": "https://foundation-models.api.cloud.ru/v1",
        "AI_API_KEY": key,
        "AI_MODEL": model,
        "AI_EXTRACTION_MODEL": model,
        "AI_SCRIPT_MODEL": model,
        "AI_ALLOWED_MODELS": model,
        "AI_TIMEOUT": "60",
        "AI_RETRIES": "0",
        "AI_FALLBACK_ENABLED": "0",
        "AI_FALLBACK_MODEL": "",
    }
    if local_env.get("AI_DAILY_TOKEN_BUDGET"):
        values["AI_DAILY_TOKEN_BUDGET"] = local_env["AI_DAILY_TOKEN_BUDGET"]
    encoded = base64.b64encode(REMOTE.encode()).decode()
    remote_command = f"~/domains/irbitdp.ru/routeguard_app/.venv/bin/python -c \"exec(__import__('base64').b64decode('{encoded}'))\""
    result = subprocess.run(["ssh", "-i", options.key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                             "a1239227@irbitdp.ru", remote_command], input=json.dumps(values), text=True,
                            capture_output=True, check=False)
    if result.returncode:
        raise SystemExit("Private AI configuration failed; remote output was suppressed to protect the key")
    print("Private AI configuration completed; key not displayed")


if __name__ == "__main__":
    main()
