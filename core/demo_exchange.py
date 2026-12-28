"""Synthetic exchange contract. File readers and future transports supply the same rows."""
import re
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .appointment_sync import (
    _step_for_event, prepare_synthetic_event, record_synthetic_appointment_event, require_demo_import,
)
from .exceptions import DomainError
from .courses import FIELDS as COURSE_FIELDS, _import_courses
from .models import AppointmentFeedEvent, RouteStep, Service, ServicePrice, Workspace


COLUMNS = {
    "courses": COURSE_FIELDS,
    "events": ("event_uid", "appointment_uid", "patient_code", "study_uid", "step_sequence",
               "assignment_uid", "service_name", "state", "booking_actor", "starts_at", "observed_at"),
    "prices": ("service_name", "valid_from", "amount"),
}
MAX_ROWS = 1000


def _price(workspace, row):
    service = Service.objects.filter(workspace=workspace, name=row["service_name"]).first()
    if not service:
        raise DomainError("Услуга не найдена в демопространстве.")
    if not re.fullmatch(r"[0-9]{1,10}([.,][0-9]{1,2})?", row["amount"]):
        raise DomainError("Ожидается неотрицательная цена в рублях с точностью до копеек.")
    try:
        day = date.fromisoformat(row["valid_from"])
        if day.isoformat() != row["valid_from"]:
            raise ValueError
    except ValueError:
        raise DomainError("Дата начала действия цены должна быть в формате ГГГГ-ММ-ДД.") from None
    return (service.pk, day), Decimal(row["amount"].replace(",", "."))


def _event(workspace, row):
    if not all(row[key].startswith("DEMO-") for key in ("event_uid", "appointment_uid", "study_uid", "assignment_uid")):
        raise DomainError("Допустимы только синтетические идентификаторы DEMO-.")
    if not re.fullmatch(r"[1-9][0-9]{0,3}", row["step_sequence"]):
        raise DomainError("Неверный номер этапа.")
    steps = list(RouteStep.objects.filter(
        workspace=workspace, route__workspace=workspace, route__patient__workspace=workspace,
        route__patient__code=row["patient_code"], route__study__workspace=workspace,
        route__study__uid=row["study_uid"], service__workspace=workspace,
        service__name=row["service_name"], sequence=int(row["step_sequence"]),
    ).select_related("route__study")[:2])
    if len(steps) != 1 or steps[0].route.study.patient_id != steps[0].route.patient_id:
        raise DomainError("Нет однозначного соответствия пациента, назначения и услуги.")
    step = steps[0]
    payload = {key: row[key] for key in ("event_uid", "appointment_uid", "assignment_uid",
                                         "state", "booking_actor", "starts_at", "observed_at")}
    payload.update(patient_id=step.route.patient_id, step_id=step.pk, service_id=step.service_id)
    uid, values = prepare_synthetic_event(workspace, payload)
    event = AppointmentFeedEvent(workspace=workspace, event_uid=uid, **values)
    if _step_for_event(workspace, step.route, event) != step.pk:
        raise DomainError("Назначение не прошло сверку с подтверждённым этапом.")
    if values["observed_at"] > timezone.now():
        raise DomainError("Событие ещё не наблюдалось.")
    if event.state in {"missed", "attended"} and event.starts_at and event.starts_at > event.observed_at:
        raise DomainError("Посещение или неявка указаны до начала записи.")
    return uid, values, payload


@transaction.atomic
def import_demo_rows(workspace, user, kind, rows, *, apply=False):
    """Preview is read-only. Serialize writes per workspace and reject the entire invalid batch."""
    if type(apply) is not bool:
        raise DomainError("Ожидается явный булев признак записи.")
    spaces = Workspace.objects.select_for_update() if apply else Workspace.objects
    workspace = spaces.get(pk=workspace.pk)
    require_demo_import(workspace, user)
    if kind not in COLUMNS or not 1 <= len(rows) <= MAX_ROWS:
        raise DomainError("Ожидается от 1 до 1000 строк одного типа.")
    if kind == "courses":
        return _import_courses(workspace, user, rows, apply)
    errors, changes = [], []
    seen, bookings, instants, assignments = {}, {}, set(), {}
    duplicates = 0
    if kind == "events":
        existing = AppointmentFeedEvent.objects.filter(workspace=workspace, source="synthetic")
    for number, row in enumerate(rows, 2):
        try:
            if (not isinstance(row, dict) or set(row) != set(COLUMNS[kind])
                    or any(not isinstance(v, str) or len(v) > 160 for v in row.values())):
                raise DomainError("Неверный набор полей или тип значения.")
            if kind == "prices":
                key, amount = _price(workspace, row)
                old = seen.get(key)
                if old is None:
                    old = ServicePrice.objects.filter(service_id=key[0], valid_from=key[1]).values_list(
                        "amount", flat=True).first()
                if old is not None and old != amount:
                    raise DomainError("На эту дату уже задана другая цена.")
                seen[key] = amount
                if old is None:
                    changes.append(ServicePrice(service_id=key[0], valid_from=key[1], amount=amount))
                else:
                    duplicates += 1
                continue

            key, values, payload = _event(workspace, row)
            old = existing.filter(event_uid=key).first()
            if key in seen or old:
                if ((key in seen and seen[key] != values)
                        or (old and any(getattr(old, k) != v for k, v in values.items()))):
                    raise DomainError("Идентификатор события занят другими данными.")
                duplicates += 1
                continue

            booking = values["appointment_uid"]
            assignment = values["assignment_uid"]
            step_id = values["step"].pk
            identity = (step_id, assignment)
            history = existing.filter(appointment_uid=booking)
            if (bookings.get(booking, identity) != identity or history.exclude(
                    step_id=step_id, patient=values["patient"], service=values["service"],
                    assignment_uid=assignment).exists()):
                raise DomainError("Запись уже связана с другим назначением.")
            instant = (booking, values["observed_at"])
            if instant in instants or history.filter(observed_at=instant[1]).exists():
                raise DomainError("Повтор записи с тем же временем наблюдения и другим кодом события.")
            scope = (values["patient"].pk, assignment)
            if (assignments.get(scope, step_id) != step_id or existing.filter(
                    patient=values["patient"], assignment_uid=assignment).exclude(step_id=step_id).exists()):
                raise DomainError("Идентификатор назначения неоднозначен.")
            assignments[scope] = step_id
            bookings[booking] = identity
            instants.add(instant)
            seen[key] = values
            changes.append(payload)
        except DomainError as exc:
            errors.append({"row": number, "error": exc.message})

    if apply and not errors:
        if kind == "prices":
            ServicePrice.objects.bulk_create(changes)
        else:
            for payload in sorted(changes, key=lambda p: seen[p["event_uid"]]["observed_at"]):
                record_synthetic_appointment_event(workspace, user, payload)
    return {"rows": len(rows), "new": len(changes), "duplicates": duplicates, "errors": errors,
            "written": len(changes) if apply and not errors else 0}
