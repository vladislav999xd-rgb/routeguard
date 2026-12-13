"""Synthetic appointment exchange and read-only route reconciliation.

This module describes a verifiable contract for a future MIS adapter. It does not
connect to a hospital system, infer a visit from missing data, or complete steps.
"""

import re
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from .exceptions import DomainError
from .models import (
    Appointment, AppointmentFeedEvent, Membership, Patient, Route, RouteStep, Service, Task,
)


def _identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", value):
        raise DomainError(f"Укажите безопасный идентификатор: {label}.")
    return value


def _positive_id(value, label, *, optional=False):
    if optional and value is None:
        return None
    if type(value) is not int or value <= 0:
        raise DomainError(f"Укажите корректный идентификатор: {label}.")
    return value


def _aware_datetime(value, label, *, required=False):
    if value in (None, ""):
        if required:
            raise DomainError(f"Укажите дату и время: {label}.")
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise DomainError(f"Проверьте дату и время: {label}.") from exc
    if timezone.is_naive(parsed):
        raise DomainError(f"Укажите часовой пояс: {label}.")
    return parsed


def require_demo_import(workspace, user):
    if (workspace.kind != workspace.Kind.DEMO or not getattr(user, "is_authenticated", False)
            or not user.is_active or (workspace.expires_at and workspace.expires_at <= timezone.now())):
        raise DomainError("Синтетический источник доступен только в закрытом демопространстве.", status_code=403)
    if not Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.ADMIN).exists():
        raise DomainError("Импорт синтетических событий доступен администратору демопространства.", status_code=403)


def prepare_synthetic_event(workspace, payload):
    """Validate and resolve the structured event without writes or monitoring."""
    if not isinstance(payload, dict):
        raise DomainError("Ожидается структурированное синтетическое событие.")
    event_uid = _identifier(payload.get("event_uid"), "событие")
    appointment_uid = _identifier(payload.get("appointment_uid"), "запись")
    assignment_uid = payload.get("assignment_uid") or ""
    if assignment_uid:
        _identifier(assignment_uid, "назначение")
    state = payload.get("state")
    actor = payload.get("booking_actor", AppointmentFeedEvent.BookingActor.UNKNOWN)
    if state not in AppointmentFeedEvent.State.values or actor not in AppointmentFeedEvent.BookingActor.values:
        raise DomainError("Неизвестный статус записи или источник её оформления.")
    patient_id = _positive_id(payload.get("patient_id"), "пациент")
    service_id = _positive_id(payload.get("service_id"), "услуга")
    step_id = _positive_id(payload.get("step_id"), "этап", optional=True)
    patient = Patient.objects.filter(workspace=workspace, pk=patient_id).first()
    service = Service.objects.filter(workspace=workspace, pk=service_id).first()
    if patient is None or service is None:
        raise DomainError("Пациент или услуга не найдены в рабочем пространстве.", status_code=404)
    step = RouteStep.objects.select_related("route").filter(workspace=workspace, pk=step_id).first() if step_id is not None else None
    if step_id is not None and step is None:
        raise DomainError("Этап не найден в рабочем пространстве.", status_code=404)
    if step and (step.route.patient_id != patient.pk or step.service_id != service.pk):
        raise DomainError("Идентификаторы пациента, назначения и услуги противоречат друг другу.")
    starts_at = _aware_datetime(payload.get("starts_at"), "запись", required=state in {
        AppointmentFeedEvent.State.SCHEDULED, AppointmentFeedEvent.State.RESCHEDULED,
    })
    observed_at = _aware_datetime(payload.get("observed_at"), "событие", required=True)
    values = {
        "appointment_uid": appointment_uid, "patient": patient, "step": step,
        "assignment_uid": assignment_uid, "service": service, "starts_at": starts_at,
        "state": state, "booking_actor": actor, "observed_at": observed_at,
    }
    return event_uid, values


@transaction.atomic
def record_synthetic_appointment_event(workspace, user, payload):
    """Explicit, idempotent import of a structured event in an isolated demo."""
    require_demo_import(workspace, user)
    event_uid, values = prepare_synthetic_event(workspace, payload)
    existing = AppointmentFeedEvent.objects.select_for_update().filter(
        workspace=workspace, source=AppointmentFeedEvent.Source.SYNTHETIC, event_uid=event_uid,
    ).first()
    if existing:
        if any(getattr(existing, field) != value for field, value in values.items()):
            raise DomainError("Идентификатор события уже используется для других данных.", status_code=409)
        return existing
    event = AppointmentFeedEvent.objects.create(
        workspace=workspace, source=AppointmentFeedEvent.Source.SYNTHETIC, event_uid=event_uid, **values,
    )
    from .services import audit, monitor_after_write

    affected = Route.objects.filter(workspace=workspace, patient=values["patient"], status=Route.Status.ACTIVE,
                                    steps__service=values["service"]).distinct()
    for route in affected:
        audit(workspace, route, "synthetic_appointment_event", "Получено синтетическое событие записи", user.username)
        monitor_after_write(workspace, route)
    return event


def _latest_feed_events(workspace, patient):
    """Return the latest event of each source appointment, ordered deterministically."""
    latest = {}
    events = AppointmentFeedEvent.objects.filter(workspace=workspace, patient=patient).select_related(
        "step", "service",
    ).order_by("observed_at", "pk")
    for event in events:
        latest[(event.source, event.appointment_uid)] = event
    return list(latest.values())


def _step_for_event(workspace, route, event):
    from .clinical_models import ClinicalDeadlineProposal
    from .clinical_deadlines import approved_deadline_for_assignment, checksum

    def medically_current(proposal):
        if proposal is None or proposal.study_id != route.study_id or proposal.source_hash != checksum(route.study.conclusion):
            return False
        assignment = proposal.assignment
        if not isinstance(assignment, dict) or assignment.get("id") != event.assignment_uid:
            return False
        try:
            return bool(approved_deadline_for_assignment(workspace, route.study, assignment))
        except (DomainError, KeyError, TypeError, ValueError):
            return False

    if event.step_id:
        if event.step.route_id != route.pk:
            return None
        if event.patient_id != route.patient_id or event.service_id != event.step.service_id:
            return ("conflict", event.step_id)
        latest = ClinicalDeadlineProposal.objects.filter(workspace=workspace, step_id=event.step_id).order_by("-id").first()
        if latest and (latest.assignment_id != event.assignment_uid or not medically_current(latest)):
            return ("conflict", event.step_id)
        return event.step_id
    if event.assignment_uid:
        matches = list(ClinicalDeadlineProposal.objects.filter(
            workspace=workspace, step__route=route, assignment_id=event.assignment_uid,
        ).select_related("step").order_by("-id")[:2])
        if len(matches) == 1:
            proposal = matches[0]
            latest_for_step = ClinicalDeadlineProposal.objects.filter(
                workspace=workspace, step_id=proposal.step_id,
            ).order_by("-id").first()
            if latest_for_step.pk != proposal.pk or proposal.step.service_id != event.service_id or not medically_current(proposal):
                return ("conflict", proposal.step_id)
            return proposal.step_id
    return "ambiguous"


def _dependencies_complete(route, step):
    prior = route.steps.filter(required=True)
    prior = prior.filter(sequence__lt=step.sequence) if step.predecessor_sequences is None else prior.filter(
        sequence__in=step.predecessor_sequences,
    )
    return all(item.prerequisites_met() for item in prior)


def _predecessors_booked_before(route, step, starts_at, reconciled):
    """A future, ordered booking is provisional, not proof of step completion.

    A physician may schedule all visits at once. The later booking needs review
    only when an unfinished predecessor lacks a valid, earlier booking. Actual
    step completion still requires the separate medical confirmation command.
    """
    prior = route.steps.filter(required=True)
    prior = prior.filter(sequence__lt=step.sequence) if step.predecessor_sequences is None else prior.filter(
        sequence__in=step.predecessor_sequences,
    )
    for predecessor in prior:
        if predecessor.prerequisites_met():
            continue
        state = reconciled.get(predecessor.pk)
        if not state or state[0] != "scheduled" or state[1] is None or state[1] >= starts_at:
            return False
    return True


def reconcile_route_appointments(workspace, route_id):
    """Read-only classification; neither appointments nor clinical steps are changed."""
    route = Route.objects.filter(workspace=workspace, pk=route_id).select_related("patient").first()
    if route is None:
        raise DomainError("Маршрут не найден.", status_code=404)
    steps = list(route.steps.filter(workspace=workspace).select_related("service").order_by("sequence"))
    mapped = {step.pk: [] for step in steps}
    ambiguous = {step.pk: False for step in steps}
    for event in _latest_feed_events(workspace, route.patient):
        step_id = _step_for_event(workspace, route, event)
        if isinstance(step_id, tuple) and step_id[0] == "conflict" and step_id[1] in ambiguous:
            ambiguous[step_id[1]] = True
        elif step_id == "ambiguous":
            for step in steps:
                if step.service_id == event.service_id:
                    ambiguous[step.pk] = True
        elif step_id in mapped:
            mapped[step_id].append(event)
    result = []
    reconciled = {}
    for step in steps:
        local = list(step.appointments.filter(workspace=workspace).select_related("slot").order_by("-created_at", "-pk"))
        external = mapped[step.pk]
        current_local = next((item for item in local if item.status == Appointment.Status.SCHEDULED), None)
        current_external = [event for event in external if event.state in {
            AppointmentFeedEvent.State.SCHEDULED, AppointmentFeedEvent.State.RESCHEDULED,
        }]
        starts_at = None
        source = None
        if step.status == RouteStep.Status.COMPLETED:
            state = "completed"
        elif ambiguous[step.pk] or len(current_external) + int(current_local is not None) > 1:
            state = "ambiguous"
        elif any(event.state == AppointmentFeedEvent.State.UNKNOWN for event in external):
            state = "unknown"
        elif current_external or current_local:
            chosen = current_external[0] if current_external else current_local
            starts_at = chosen.starts_at if current_external else chosen.slot.starts_at
            source = "synthetic" if current_external else "local"
            if not (_dependencies_complete(route, step) or
                    _predecessors_booked_before(route, step, starts_at, reconciled)):
                state = "dependency_conflict"
            else:
                from .services import clinical_slot_bounds

                try:
                    earliest, latest = clinical_slot_bounds(workspace, step)
                    day = timezone.localtime(starts_at).date()
                    if (earliest and day < earliest) or day > latest:
                        state = "out_of_window"
                    elif starts_at <= workspace.reference_now():
                        # A past booking without an attendance event is unknown, not a no-show.
                        state = "unknown"
                    else:
                        state = "scheduled"
                except DomainError:
                    state = "medical_review"
        elif any(event.state == AppointmentFeedEvent.State.ATTENDED for event in external) or any(
            item.status == Appointment.Status.COMPLETED for item in local
        ):
            state = "attendance_unconfirmed"
        elif any(event.state == AppointmentFeedEvent.State.MISSED for event in external) or any(
            item.status == Appointment.Status.MISSED for item in local
        ):
            state = "missed"
        elif any(event.state == AppointmentFeedEvent.State.CANCELLED for event in external) or any(
            item.status == Appointment.Status.CANCELLED for item in local
        ):
            state = "cancelled"
        elif not _dependencies_complete(route, step):
            state = "blocked"
        else:
            state = "missing"
        result.append({
            "step_id": step.pk, "state": state, "source": source,
            "starts_at": starts_at.isoformat() if starts_at else None,
            "booking_actor": current_external[0].booking_actor if source == "synthetic" else None,
        })
        reconciled[step.pk] = (state, starts_at)
    return {"route_id": route.pk, "steps": result}
