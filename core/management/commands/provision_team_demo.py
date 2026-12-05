"""Create the permanent, synthetic team demonstration space without a password."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.demo import SCENARIOS, seed_workspace
from core.models import Membership, Workspace


class Command(BaseCommand):
    help = "Provision the permanent comanda demo account; set its password with changepassword."

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()
        user = User.objects.select_for_update().filter(username="comanda").first()
        if user is not None:
            memberships = list(Membership.objects.select_related("workspace").filter(user=user))
            if len(memberships) != 1 or memberships[0].workspace.kind != Workspace.Kind.DEMO:
                raise CommandError("Existing comanda account has an unexpected workspace; no changes made.")
            workspace = memberships[0].workspace
            if workspace.expires_at is not None:
                raise CommandError("Existing comanda demo expires; review it manually before continuing.")
            if memberships[0].role != Membership.Role.ADMIN or not user.is_staff or not user.is_active:
                raise CommandError("Existing comanda permissions differ; review manually before continuing.")
            self.stdout.write(f"Team demo already exists: {workspace.pk}. Password and data preserved.")
            return

        workspace = Workspace.objects.create(
            name="МедМаршрут · команда", kind=Workspace.Kind.DEMO,
            demo_date=timezone.localdate(), expires_at=None,
        )
        seed_workspace(workspace, scenarios=SCENARIOS[:5])
        user = User(username="comanda", is_staff=True, is_superuser=False, is_active=True)
        user.set_unusable_password()
        user.save()
        Membership.objects.create(workspace=workspace, user=user, role=Membership.Role.ADMIN)
        employee = workspace.employees.order_by("id").first()
        if employee:
            employee.user = user
            employee.save(update_fields=["user"])
        self.stdout.write(f"Team demo created: {workspace.pk}. Set password privately with changepassword comanda.")
