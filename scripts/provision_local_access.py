"""Create stable local-only logins for the isolated synthetic workspace."""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "routeguard.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction

from core.models import Membership


def main() -> None:
    expected_database = (ROOT / "storage" / "local-site.sqlite3").resolve()
    database = settings.DATABASES["default"]
    if (
        not settings.DEBUG
        or database["ENGINE"] != "django.db.backends.sqlite3"
        or Path(database["NAME"]).resolve() != expected_database
    ):
        raise SystemExit("Local access requires the isolated storage/local-site.sqlite3 database.")

    credentials_path = ROOT / "storage" / "local-login.json"
    if credentials_path.exists():
        credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
        password = credentials["password"]
        if not isinstance(password, str) or len(password) < 20:
            raise SystemExit("Invalid local credential file; remove it to generate new local logins.")
    else:
        password = secrets.token_urlsafe(24)

    with transaction.atomic():
        call_command("provision_team_demo", verbosity=0)
        User = get_user_model()
        owner = User.objects.get(username="comanda")
        workspace = Membership.objects.get(user=owner, role=Membership.Role.ADMIN).workspace
        if os.getenv("MM_LOCAL_COURSES") == "1":
            from core.demo_exchange import import_demo_rows
            from core.management.commands.import_demo_exchange import read_rows

            rows = read_rows(ROOT / "docs/nexima-exchange/courses.csv", "courses")
            report = import_demo_rows(workspace, owner, "courses", rows, apply=True)
            if report["errors"]:
                raise SystemExit("Course import failed. Check the synthetic plan and demo workspace.")

        for username, role in (
            ("comanda", Membership.Role.ADMIN),
            ("comanda_21", Membership.Role.FRONT_DESK),
            ("comanda_manager", Membership.Role.MANAGER),
        ):
            user, created = User.objects.get_or_create(
                username=username,
                defaults={"is_active": True, "is_staff": username == "comanda"},
            )
            membership, _ = Membership.objects.get_or_create(
                user=user, workspace=workspace, defaults={"role": role},
            )
            if not user.is_active or membership.role != role or Membership.objects.filter(user=user).count() != 1:
                raise SystemExit(f"Existing local account {username} has unexpected permissions.")
            if created or not user.check_password(password):
                user.set_password(password)
                user.save(update_fields=["password"])

    if not credentials_path.exists():
        credentials_path.write_text(
            json.dumps(
                {
                    "site": "http://127.0.0.1:8000/",
                    "front_desk": "comanda_21",
                    "manager": "comanda_manager",
                    "admin": "comanda",
                    "password": password,
                    "note": "Local synthetic workspace only; online account passwords are separate.",
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
        os.chmod(credentials_path, 0o600)

    print(f"Local login details: {credentials_path}")


if __name__ == "__main__":
    main()
