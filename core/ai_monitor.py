"""Explicit organisational monitoring command; never invoked by a GET or an LLM."""
import hashlib
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import ActionKey, Appointment, ContactResult, Route, RouteStep, ScheduleSlot, Task
from .services import BOOKING_REVIEWS, audit, clinical_slot_bounds, no_slot_task_title, priority_info
from .exceptions import DomainError
from .appointment_sync import reconcile_route_appointments


REASONS = {
    "no_booking": "Нет записи на следующий этап",
    "overdue": "Организационный срок этапа истёк",
    "due_soon": "Срок этапа наступает сегодня или завтра",
    "cancelled": "Запись отменена; требуется повторная запись",
    "missed": "Неявка; требуется связаться с пациентом",
    "no_slot": "Нет подходящего свободного слота до срока этапа",
    "callback": "Наступил срок согласованного повторного звонка",
    "no_document": "Отсутствует подтверждение выполнения этапа",
    "medical_review": "Клинический срок требует повторного медицинского согласования",
    "appointment_review": "Данные о записи требуют организационной сверки",
    "outside_window": "Запись за пределами подтверждённого срока",
    "attendance_confirmation": "Посещение состоялось, выполнение назначения не подтверждено",
}


def _step_reason(workspace, route, step, now, appointment_state=None):
    if step.status == RouteStep.Status.CANCELLED:
        return None
    if step.status == RouteStep.Status.COMPLETED:
        return "no_document" if step.confirmation_required and not step.documents.filter(workspace=workspace).exists() else None
    prior = route.steps.filter(workspace=workspace, required=True)
    prior = prior.filter(sequence__lt=step.sequence) if step.predecessor_sequences is None else prior.filter(sequence__in=step.predecessor_sequences)
    if any(not item.prerequisites_met() for item in prior):
        return "appointment_review" if appointment_state not in {"scheduled", "blocked", "missing"} else None
    if appointment_state == "scheduled":
        return None
    if appointment_state in {"ambiguous", "unknown", "dependency_conflict"}:
        return "appointment_review"
    if appointment_state == "out_of_window":
        return "outside_window"
    if appointment_state == "attendance_unconfirmed":
        return "attendance_confirmation"
    if appointment_state == "medical_review":
        return "medical_review"
    if appointment_state in {"cancelled", "missed"}:
        return appointment_state
    if appointment_state == "blocked":
        return None
    if step.due_date < now.date():
        return "overdue"
    if step.due_date <= now.date() + timedelta(days=1):
        return "due_soon"
    if step.appointments.filter(workspace=workspace, status=Appointment.Status.SCHEDULED).exists():
        return None
    try:
        earliest, latest = clinical_slot_bounds(workspace, step)
    except DomainError:
        return "medical_review"
    candidates = ScheduleSlot.objects.filter(workspace=workspace, service=step.service,
        status=ScheduleSlot.Status.FREE, starts_at__gt=now, starts_at__date__lte=latest)
    if earliest:
        candidates = candidates.filter(starts_at__date__gte=earliest)
    available = candidates.exists()
    return "no_booking" if available else "no_slot"


@transaction.atomic
def monitor_route(workspace, route_id):
    route = Route.objects.select_for_update().filter(workspace=workspace, pk=route_id).first()
    if route is None:
        return []
    now = workspace.reference_now()
    events = []
    appointment_states = {}
    if route.status == Route.Status.ACTIVE:
        appointment_states = {
            item["step_id"]: item["state"]
            for item in reconcile_route_appointments(workspace, route.pk)["steps"]
        }
    steps = list(route.steps.filter(workspace=workspace).order_by("sequence")) if route.status == Route.Status.ACTIVE else []
    contact = route.contacts.filter(workspace=workspace).order_by("-created_at", "-id").first()
    course = getattr(route, "course", None)
    if course and course.workspace_id == workspace.pk:
        from .courses import course_decision, current_booking_contact
        contact = current_booking_contact(course, steps, contact)
    for step in steps:
        reason = _step_reason(workspace, route, step, now, appointment_states.get(step.pk))
        if course and course.workspace_id == workspace.pk and reason in {
            "no_booking", "no_slot", "overdue", "due_soon", "missed", "cancelled",
        }:
            group, _ = course_decision(appointment_states[step.pk], course.check_dates[step.sequence-1],
                                       step.sequence > 1, contact, route.patient, now)
            if group == "hold" or (contact and contact.outcome == "callback" and contact.callback_at):
                continue
            if group == "review":
                if contact and contact.outcome in {*BOOKING_REVIEWS, "needs_doctor", "examined_elsewhere", "no_answer"}:
                    continue
                reason = "appointment_review"
        if not reason:
            continue
        latest = step.appointments.filter(workspace=workspace).order_by("-created_at", "-id").first()
        state = f"step:{step.pk}:{reason}:{step.due_date}:{latest.pk if latest else 0}"
        events.append((reason, state, step))
    if route.status == Route.Status.ACTIVE and contact and contact.outcome == ContactResult.Outcome.CALLBACK and contact.callback_at and contact.callback_at <= now:
        events.append(("callback", f"contact:{contact.pk}", None))
    results = []
    live_keys = {hashlib.sha256(state.encode()).hexdigest() for _, state, _ in events}
    markers = ActionKey.objects.select_for_update().filter(workspace=workspace, action=f"monitor:{route.pk}")
    # A resolved episode stays in audit history. If the identical problem returns,
    # resolved=True permits a new task; manually handled active episodes stay quiet.
    for marker in markers:
        if marker.key not in live_keys and not marker.response.get("resolved"):
            marker.response = {**marker.response, "resolved": True}
            marker.save(update_fields=["response"])
    active_task_ids = {m.response.get("task_id") for m in markers if m.key in live_keys and not m.response.get("resolved")}
    if route.status == Route.Status.ACTIVE and contact and contact.outcome == ContactResult.Outcome.CALLBACK:
        # A newer future callback can intentionally reuse the same task as the
        # previous due callback episode. Do not resolve the rescheduled task.
        active_task_ids.update(route.tasks.filter(workspace=workspace, kind=Task.Kind.CALLBACK, status=Task.Status.OPEN).values_list("id", flat=True))
    for marker in markers:
        task_id = marker.response.get("task_id")
        if marker.response.get("resolved") and task_id not in active_task_ids:
            Task.objects.filter(workspace=workspace, route=route, pk=task_id, status=Task.Status.OPEN).update(status=Task.Status.DONE, completed_at=timezone.now())
    for reason, state, step in events:
        key = hashlib.sha256(state.encode()).hexdigest()
        marker, created = ActionKey.objects.get_or_create(workspace=workspace, action=f"monitor:{route.pk}", key=key)
        if not created and not marker.response.get("resolved"):
            continue
        if reason in {"cancelled", "missed", "no_booking", "no_slot"}:
            title = no_slot_task_title(step) if reason == "no_slot" else f"{REASONS[reason]} (этап {step.pk})"[:240]
            task = route.tasks.filter(workspace=workspace, kind=Task.Kind.FOLLOW_UP,
                status=Task.Status.OPEN, title=title).first()
            if task is None and reason in {"cancelled", "missed"}:
                # Adopt the legacy route-level task, once, then bind it to a step.
                legacy_prefix = ("Подобрать новую запись после отмены для " if reason == "cancelled"
                                 else "Связаться после неявки и подобрать запись для ")
                legacy = route.tasks.select_for_update().filter(workspace=workspace, kind=Task.Kind.FOLLOW_UP,
                    status=Task.Status.OPEN, title__startswith=legacy_prefix).exclude(pk__in=active_task_ids).first()
                if legacy is None:
                    legacy = route.tasks.filter(workspace=workspace, kind=Task.Kind.FOLLOW_UP,
                        status=Task.Status.OPEN, title=f"Связаться с пациентом {route.patient.full_name}"
                    ).exclude(pk__in=active_task_ids).first()
                if legacy is not None:
                    # Preserve the title already shown in the route and audit history.
                    # The action marker binds this existing task to the exact step.
                    task = legacy
            if task is None:
                task = Task.objects.create(workspace=workspace, route=route, kind=Task.Kind.FOLLOW_UP,
                    title=title, assignee=route.assignee, due_at=now)
        else:
            kind = Task.Kind.CALLBACK if reason == "callback" else Task.Kind.REVIEW
            title = f"{REASONS[reason]}: {step.title}" if step else REASONS[reason]
            candidates = route.tasks.filter(workspace=workspace, kind=kind, status=Task.Status.OPEN)
            task = candidates.first() if reason == "callback" else candidates.filter(
                title=title[:240]).exclude(pk__in=active_task_ids).first()
            if task is None:
                task = Task.objects.create(workspace=workspace, route=route, kind=kind,
                    title=title[:240], assignee=route.assignee, due_at=now)
        active_task_ids.add(task.pk)
        marker.response = {"task_id": task.pk, "reason": reason, "resolved": False}
        marker.save(update_fields=["response"])
        audit(workspace, route, "monitor_task", REASONS[reason], "Мониторинг маршрутов")
        results.append({"task_id": task.pk, "reason": reason, "priority": priority_info(route)})
    # Explicit slot requests may predate monitoring or coexist with a missed visit.
    resolved_slots = [no_slot_task_title(s) for s in steps
                      if appointment_states[s.pk] in {"scheduled", "completed", "attendance_unconfirmed"}]
    if resolved_slots:
        route.tasks.filter(workspace=workspace, status=Task.Status.OPEN, kind=Task.Kind.FOLLOW_UP,
                           title__in=resolved_slots).update(status=Task.Status.DONE, completed_at=timezone.now())
    # A contact has no step ID. Only resolve it automatically for an unambiguous new booking.
    pending = [s for s in steps if s.status not in {RouteStep.Status.COMPLETED, RouteStep.Status.CANCELLED}]
    # A serial course has only one actionable session, even with multiple sessions left.
    if (course and course.workspace_id == workspace.pk and
            all(s.required and s.predecessor_sequences is None for s in steps)):
        pending = pending[:1]
    if len(pending) == 1 and appointment_states[pending[0].pk] == "scheduled":
        booking = pending[0].appointments.filter(workspace=workspace, status=Appointment.Status.SCHEDULED).first()
        if booking:
            route.tasks.filter(workspace=workspace, status=Task.Status.OPEN, kind=Task.Kind.REVIEW,
                               title__in=BOOKING_REVIEWS.values(), created_at__lte=booking.created_at
                               ).update(status=Task.Status.DONE, completed_at=timezone.now())
    # A change in urgency (e.g. no slot -> overdue) is not evidence of a booking.
    if route.status in {Route.Status.COMPLETED, Route.Status.CANCELLED}:
        route.tasks.filter(workspace=workspace, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN).update(status=Task.Status.DONE, completed_at=timezone.now())
    elif steps and all(appointment_states[s.pk] in {"scheduled", "completed", "attendance_unconfirmed"}
                       for s in steps if s.required):
        route.tasks.filter(workspace=workspace, kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN,
                           title__in=[prefix + route.patient.full_name for prefix in (
                               "Связаться с пациентом ", "Подобрать новую запись после отмены для ",
                               "Связаться после неявки и подобрать запись для ",
                           )]).update(status=Task.Status.DONE, completed_at=timezone.now())
    if route.status != Route.Status.ACTIVE or not contact or contact.outcome != ContactResult.Outcome.CALLBACK:
        route.tasks.filter(workspace=workspace, kind=Task.Kind.CALLBACK, status=Task.Status.OPEN).update(status=Task.Status.DONE, completed_at=timezone.now())
    return results
