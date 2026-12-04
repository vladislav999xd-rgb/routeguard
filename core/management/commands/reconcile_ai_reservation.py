from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from core.ai_services import reconcile_generation
from core.exceptions import DomainError
from core.models import Workspace


class Command(BaseCommand):
    help = "Reconcile one held AI reservation against verified provider billing. Never releases by age."

    def add_arguments(self, parser):
        parser.add_argument("generation_id", type=int)
        parser.add_argument("--workspace", required=True)
        parser.add_argument("--username", required=True)
        parser.add_argument("--input-tokens", type=int, required=True)
        parser.add_argument("--output-tokens", type=int, required=True)
        parser.add_argument("--additional-tokens", type=int, default=0)
        parser.add_argument("--evidence", required=True, help="Provider invoice/report reference; no secrets or medical text.")
        parser.add_argument("--confirm-billing-verified", action="store_true")

    def handle(self, *args, **options):
        try:
            workspace = Workspace.objects.get(pk=options["workspace"])
            user = get_user_model().objects.get(username=options["username"])
            row = reconcile_generation(workspace, user, options["generation_id"],
                input_tokens=options["input_tokens"], output_tokens=options["output_tokens"],
                additional_tokens=options["additional_tokens"], evidence=options["evidence"],
                confirmed=options["confirm_billing_verified"])
        except (Workspace.DoesNotExist, get_user_model().DoesNotExist, DomainError, ValueError) as error:
            raise CommandError(getattr(error, "message", "Invalid account, workspace or billing evidence.")) from None
        self.stdout.write(f"Generation {row.pk}: {row.reservation_status}; usage reconciled.")
