"""Workspace-scoped operational indicators; no clinical or revenue estimates."""

from collections import Counter

from django.utils import timezone

from .models import Appointment, ContactResult, Route, RouteStep, Workspace


def organisational_snapshot(workspace):
    today = workspace.demo_date if workspace.kind == Workspace.Kind.DEMO else timezone.localdate()
    routes = list(Route.objects.filter(workspace=workspace).only("id", "status", "attention_reason"))
    live_ids = [route.id for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    incomplete_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=live_ids, required=True,
    ).exclude(status=RouteStep.Status.COMPLETED).values_list("route_id", flat=True))
    overdue_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=live_ids, required=True, due_date__lt=today,
    ).exclude(status=RouteStep.Status.COMPLETED).values_list("route_id", flat=True))
    reasons = Counter(route.attention_reason for route in routes if route.id in live_ids and route.attention_reason)
    outcomes = Counter(ContactResult.objects.filter(workspace=workspace).values_list("outcome", flat=True))
    interrupted_step_ids = set()
    recovered_step_ids = set()
    for step_id, status in Appointment.objects.filter(workspace=workspace).order_by(
        "created_at", "id",
    ).values_list("step_id", "status"):
        if status in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}:
            interrupted_step_ids.add(step_id)
        elif step_id in interrupted_step_ids and status in {Appointment.Status.SCHEDULED, Appointment.Status.COMPLETED}:
            recovered_step_ids.add(step_id)
    completed_route_ids = {route.id for route in routes if route.status == Route.Status.COMPLETED}
    recovered_route_ids = set(RouteStep.objects.filter(
        workspace=workspace, route_id__in=completed_route_ids, id__in=recovered_step_ids,
    ).values_list("route_id", flat=True))
    return {
        "as_of": today.isoformat(),
        "unfinished_routes": len(incomplete_ids),
        "overdue_routes": len(overdue_ids),
        "attention_reasons": dict(sorted(reasons.items())),
        "contact_outcomes": dict(sorted(outcomes.items())),
        "restored_appointments": len(recovered_step_ids),
        "restored_routes": len(recovered_route_ids),
        "definitions": {
            "unfinished_routes": "Активные или черновые маршруты с обязательным незавершённым этапом.",
            "overdue_routes": "Такие маршруты с обязательным незавершённым этапом, срок которого прошёл.",
            "attention_reasons": "Коды текущей организационной причины внимания у активных и черновых маршрутов.",
            "contact_outcomes": "Количество сохранённых исходов организационных контактов за всё время пространства.",
            "restored_appointments": "Этапы с отменённой или пропущенной записью и последующей запланированной или состоявшейся записью.",
            "restored_routes": "Завершённые маршруты, в которых есть этап с восстановленной записью.",
        },
    }
