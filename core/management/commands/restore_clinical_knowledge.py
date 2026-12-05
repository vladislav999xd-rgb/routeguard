from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.exceptions import DomainError
from core.knowledge_backup import load_backup, restore_payload
from core.models import Workspace


class Command(BaseCommand):
    help = "Restore a clinical knowledge backup into an empty workspace, without automatic medical approvals."

    def add_arguments(self, parser):
        parser.add_argument("file", help="Private exported clinical knowledge JSON")
        parser.add_argument("--workspace", required=True, help="Existing destination workspace UUID")
        parser.add_argument("--preserve-approvals", action="store_true", help="Preserve only approvals whose reviewer ID, username, membership and credential reference match")

    def handle(self, *args, **options):
        try:
            workspace = Workspace.objects.get(pk=options["workspace"])
            result = restore_payload(workspace, load_backup(options["file"]), preserve_approvals=options["preserve_approvals"])
        except (Workspace.DoesNotExist, ValueError, TypeError, KeyError, DomainError, OSError, ValidationError, IntegrityError) as exc:
            raise CommandError("Восстановление отклонено: проверьте целостность, пустое пространство и полномочия экспертов.") from exc
        self.stdout.write(self.style.SUCCESS(f"База КР восстановлена: {result}"))
