from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .exceptions import DomainError
from .models import Membership, Workspace


@transaction.atomic
def delete_demo_workspace(workspace):
    if workspace.kind != Workspace.Kind.DEMO:
        return False
    # A non-expiring team demo is a persistent workspace, even though its data
    # is synthetic. It must never be removed through guest reset/cleanup.
    if workspace.expires_at is None:
        return False
    # Keep accounting evidence until a human has reconciled uncertain provider charges.
    if workspace.ai_generations.filter(reservation_status__in=["held", "legacy_unverified"]).exists():
        return False
    from .clinical_models import ClinicalDeadlineProposal, ClinicalDeadlineRule, GuidelineDocument
    from .terminology_models import MedicalTermMapping
    from .knowledge_backup import KB_EVENTS, write_backup
    from .models import AuditEvent

    has_knowledge = (GuidelineDocument.objects.filter(workspace=workspace).exists()
                     or MedicalTermMapping.objects.filter(workspace=workspace).exists()
                     or AuditEvent.objects.filter(workspace=workspace, route__isnull=True, event_type__in=KB_EVENTS).exists())
    if has_knowledge:
        backup_dir = getattr(settings, "CLINICAL_KNOWLEDGE_BACKUP_DIR", "")
        if not backup_dir:
            return False
        destination = Path(backup_dir) / f"clinical-{workspace.pk}-{uuid4().hex}.json"
        try:
            write_backup(workspace, destination)
        except (DomainError, OSError):
            return False
    workspace.routes.all().delete()
    workspace.slots.all().delete()
    workspace.specialists.all().delete()
    # Explicit order is required because a rule protects its document and a
    # proposal protects its rule. This happens only after the verified export.
    ClinicalDeadlineProposal.objects.filter(workspace=workspace).delete()
    ClinicalDeadlineRule.objects.filter(workspace=workspace).delete()
    GuidelineDocument.objects.filter(workspace=workspace).delete()
    workspace.delete()
    return True


def cleanup_expired_demo_workspaces():
    expired = list(Workspace.objects.filter(kind=Workspace.Kind.DEMO, expires_at__lte=timezone.now()))
    return sum(bool(delete_demo_workspace(workspace)) for workspace in expired)


def get_workspace(request, *, required=True):
    workspace = None
    if request.user.is_authenticated:
        membership = Membership.objects.select_related("workspace").filter(user=request.user).first()
        workspace = membership.workspace if membership else None
        if workspace and workspace.kind == Workspace.Kind.DEMO and workspace.expires_at and workspace.expires_at <= timezone.now():
            if required:
                raise DomainError("Срок демонстрационного пространства истёк.", code="workspace_expired", status_code=401)
            return None
    if workspace is None:
        workspace_id = request.session.get("routeguard_workspace_id")
        if workspace_id:
            workspace = Workspace.objects.filter(pk=workspace_id, kind=Workspace.Kind.DEMO).first()
            if workspace and workspace.expires_at and workspace.expires_at <= timezone.now():
                workspace = None
    if required and workspace is None:
        raise DomainError("Сессия не найдена. Откройте деморежим или войдите.", code="workspace_required", status_code=401)
    return workspace
