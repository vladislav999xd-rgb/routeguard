from django.core.management.base import BaseCommand

from core.ai_monitor import monitor_route
from core.models import Route, Workspace


class Command(BaseCommand):
    help = "Create idempotent organisational tasks; suitable for an existing hosting cron."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", required=True, help="Workspace UUID")

    def handle(self, *args, **options):
        workspace = Workspace.objects.get(pk=options["workspace"])
        count = 0
        for route_id in Route.objects.filter(workspace=workspace, status=Route.Status.ACTIVE).values_list("id", flat=True):
            count += len(monitor_route(workspace, route_id))
        self.stdout.write(f"Created {count} organisational monitoring events.")
