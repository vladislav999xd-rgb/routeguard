"""Explicit organisational monitoring command; never invoked by a GET or an LLM."""
import hashlib
from datetime import timedelta

from django.db import transaction

from .models import ActionKey, Appointment, ContactResult, Route, RouteStep, ScheduleSlot, Task
from .services import audit, ensure_follow_up_task, priority_info


REASONS = {
    "no_booking": "Нет записи на следующий этап",
    "overdue": "Организационный срок этапа истёк",
    "due_soon": "Срок этапа наступает сегодня или завтра",
    "cancelled": "Запись отменена; требуется повторная запись",
    "missed": "Неявка; требуется связаться с пациентом",
    "no_slot": "Нет подходящего свободного слота до срока этапа",
    "callback": "Наступил срок согласованного повторного звонка",
    "no_document": "Отсутствует подтверждение выполнения этапа",
}


def _step_reason(workspace, route, step, now):
    if step.status == RouteStep.Status.CANCELLED:
        return None
    if step.status == RouteStep.Status.COMPLETED:
        return "no_document" if step.confirmation_required and not step.documents.filter(workspace=workspace).exists() else None
    prior = route.steps.filter(workspace=workspace, required=True)
    prior = prior.filter(sequence__lt=step.sequence) if step.predecessor_sequences is None else prior.filter(sequence__in=step.predecessor_sequences)
    if prior.exclude(status=RouteStep.Status.COMPLETED).exists():
        return None
    appointment = step.appointments.filter(workspace=workspace).order_by("-created_at", "-id").first()
    if appointment and appointment.status in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}:
        return appointment.status
    if step.due_date < now.date():
        return "overdue"
    if step.due_date <= now.date() + timedelta(days=1):
        return "due_soon"
    if step.appointments.filter(workspace=workspace, status=Appointment.Status.SCHEDULED).exists():
        return None
    available = ScheduleSlot.objects.filter(workspace=workspace, service=step.service,
        status=ScheduleSlot.Status.FREE, starts_at__gte=now, starts_at__date__lte=step.due_date).exists()
    return "no_booking" if available else "no_slot"


@transaction.atomic
def monitor_route(workspace, route_id):
    route = Route.objects.select_for_update().filter(workspace=workspace, pk=route_id, status=Route.Status.ACTIVE).first()
    if route is None:
        return []
    now = workspace.reference_now()
    events = []
    for step in route.steps.filter(workspace=workspace).order_by("sequence"):
        reason = _step_reason(workspace, route, step, now)
        if not reason:
            continue
        latest = step.appointments.filter(workspace=workspace).order_by("-created_at", "-id").first()
        state = f"step:{step.pk}:{reason}:{step.due_date}:{latest.pk if latest else 0}"
        events.append((reason, state, step))
    contact = route.contacts.filter(workspace=workspace).order_by("-created_at", "-id").first()
    if contact and contact.outcome == ContactResult.Outcome.CALLBACK and contact.callback_at and contact.callback_at <= now:
        events.append(("callback", f"contact:{contact.pk}", None))
    results = []
    for reason, state, step in events:
        key = hashlib.sha256(state.encode()).hexdigest()
        marker, created = ActionKey.objects.get_or_create(workspace=workspace, action=f"monitor:{route.pk}", key=key)
        if not created:
            continue
        if reason in {"cancelled", "missed"}:
            task = ensure_follow_up_task(workspace, route, reason)
        else:
            kind = Task.Kind.CALLBACK if reason == "callback" else Task.Kind.REVIEW
            title = f"{REASONS[reason]}: {step.title}" if step else REASONS[reason]
            task = route.tasks.filter(workspace=workspace, kind=kind, status=Task.Status.OPEN, title=title[:240]).first()
            if task is None:
                task = Task.objects.create(workspace=workspace, route=route, kind=kind,
                    title=title[:240], assignee=route.assignee, due_at=now)
        marker.response = {"task_id": task.pk, "reason": reason}
        marker.save(update_fields=["response"])
        audit(workspace, route, "monitor_task", REASONS[reason], "Мониторинг маршрутов")
        results.append({"task_id": task.pk, "reason": reason, "priority": priority_info(route)})
    return results
