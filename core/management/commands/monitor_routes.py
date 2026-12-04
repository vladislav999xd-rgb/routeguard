from django.core.management.base import BaseCommand

from core.ai_monitor import monitor_route
from core.models import Route, Workspace
from django.utils import timezone


class Command(BaseCommand):
    help = "Create idempotent organisational tasks; suitable for an existing hosting cron."

    def add_arguments(self, parser):
        parser.add_argument("--workspace", help="Workspace UUID; omit to process all non-expired workspaces")

    def handle(self, *args, **options):
        count = 0
        workspaces = Workspace.objects.all()
        if options["workspace"]:
            workspaces = workspaces.filter(pk=options["workspace"])
        for workspace in workspaces.iterator():
            if workspace.expires_at and workspace.expires_at <= timezone.now():
                continue
            for route_id in Route.objects.filter(workspace=workspace).values_list("id", flat=True):
                count += len(monitor_route(workspace, route_id))
        self.stdout.write(f"Created {count} organisational monitoring events.")
