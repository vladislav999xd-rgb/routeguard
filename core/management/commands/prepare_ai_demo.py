from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from core.demo import create_demo_workspace
from core.models import Membership


class Command(BaseCommand):
    help = "Assign an existing dedicated staff account to a synthetic AI exhibition workspace."

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_staff=True, is_active=True).first()
        if user is None:
            raise CommandError("Create a dedicated active staff account first (createsuperuser).")
        if Membership.objects.filter(user=user).exists():
            raise CommandError("Use a dedicated account without existing workspace memberships.")
        workspace = create_demo_workspace()
        Membership.objects.create(workspace=workspace, user=user, role=Membership.Role.ADMIN)
        self.stdout.write(f"Synthetic workspace ready: {workspace.pk}; external API remains controlled by AI_ENABLED.")
