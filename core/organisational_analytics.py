"""Workspace-scoped operational indicators; no clinical or revenue estimates."""

from collections import Counter, defaultdict

from django.utils import timezone

from .models import Appointment, AppointmentFeedEvent, ContactResult, Route, RouteStep, Workspace


def _restored_step_ids(workspace):
    """Count proven rebookings across local and synthetic appointment sources.

    Use source event time for the synthetic feed and server time for local
    actions. A corrected status on the *same* source appointment is not a new
    booking unless the source explicitly reports a reschedule.
    """
    from .appointment_sync import _step_for_event

    history = defaultdict(list)
    for appointment in Appointment.objects.filter(workspace=workspace):
        interrupted = appointment.status in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}
        occurred_at = appointment.updated_at if interrupted else appointment.created_at
        history[appointment.step_id].append((occurred_at, appointment.pk, "local", "interrupted" if interrupted else "booked"))

    feed = AppointmentFeedEvent.objects.filter(workspace=workspace).select_related("step__route__study", "service")
    for event in feed:
        if event.step_id:
            candidates = [event.step.route]
        elif event.assignment_uid:
            candidates = Route.objects.filter(workspace=workspace, patient_id=event.patient_id,
                steps__service_id=event.service_id).select_related("study").distinct()
        else:
            continue
        matched = []
        for route in candidates:
            step_id = _step_for_event(workspace, route, event)
            if isinstance(step_id, int):
                matched.append(step_id)
        if len(set(matched)) != 1:
            continue
        if event.state in {AppointmentFeedEvent.State.CANCELLED, AppointmentFeedEvent.State.MISSED}:
            kind = "interrupted"
        elif event.state == AppointmentFeedEvent.State.RESCHEDULED:
            kind = "rescheduled"
        elif event.state in {AppointmentFeedEvent.State.SCHEDULED, AppointmentFeedEvent.State.ATTENDED}:
            kind = "booked"
        else:
            continue
        history[matched[0]].append((event.observed_at, event.appointment_uid, event.source, kind))

    restored = set()
    for step_id, events in history.items():
        interruption = None
        for occurred_at, uid, source, kind in sorted(events, key=lambda row: (row[0], row[3] != "interrupted", str(row[1]))):
            if kind == "interrupted":
                interruption = (occurred_at, uid, source)
            elif interruption and occurred_at > interruption[0] and (
                    (source, uid) != (interruption[2], interruption[1]) or kind == "rescheduled"):
                restored.add(step_id)
                break
    return restored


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
    recovered_step_ids = _restored_step_ids(workspace)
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
