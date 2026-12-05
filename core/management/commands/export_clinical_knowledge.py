from django.core.management.base import BaseCommand, CommandError

from core.exceptions import DomainError
from core.knowledge_backup import write_backup
from core.models import Workspace


class Command(BaseCommand):
    help = "Export only clinical knowledge and its expert audit history; no patient records or secrets."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", required=True, help="Source workspace UUID")
        parser.add_argument("--output", required=True, help="New private JSON file outside public_html")

    def handle(self, *args, **options):
        try:
            workspace = Workspace.objects.get(pk=options["workspace"])
            path = write_backup(workspace, options["output"])
        except (Workspace.DoesNotExist, ValueError, DomainError, OSError) as exc:
            raise CommandError("Экспорт базы КР не выполнен: проверьте пространство, целостность и приватный путь.") from exc
        self.stdout.write(self.style.SUCCESS(f"Копия базы КР создана: {path}"))
