"""Set comanda password from SSH stdin without command arguments or echo."""

import os
import sys
from pathlib import Path

project = Path.home() / "domains/irbitdp.ru/routeguard_app"
sys.path.insert(0, str(project))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "routeguard.settings")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from core.models import Membership, Workspace


def main():
    user = get_user_model().objects.get(username="comanda", is_staff=True, is_active=True)
    membership = Membership.objects.select_related("workspace").get(user=user, role=Membership.Role.ADMIN)
    if membership.workspace.kind != Workspace.Kind.DEMO or membership.workspace.expires_at is not None:
        raise SystemExit("Unexpected team workspace")
    password = sys.stdin.readline().rstrip("\r\n")
    if not password:
        raise SystemExit("No password received")
    validate_password(password, user)
    user.set_password(password)
    user.save(update_fields=["password"])
    print("Team password hash saved; plaintext not displayed")


if __name__ == "__main__":
    main()
