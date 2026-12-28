"""Synthetic course exchange and read-only organisational worklist."""
import re
from collections import Counter
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .appointment_sync import reconcile_route_appointments, require_demo_import
from .exceptions import DomainError
from .models import CoursePlan, ContactResult, Patient, Route, RouteStep, Study, Task
from .serializers import SAFE_DEMO_SERVICES, coordinator_service_label
from .services import BOOKING_REVIEWS, audit, author_name, recalculate_route

FIELDS = ("course_uid", "patient_code", "service_name", "due_days", "check_days", "completed_days")


def _days(value, optional=False):
    result = []
    for part in value.split("|"):
        if optional and part == "?":
            result.append(None)
        elif re.fullmatch(r"-?[0-9]{1,3}", part):
            result.append(int(part))
        else:
            raise DomainError("Ожидаются смещения дней через |. Для неизвестной даты контроля укажите ?.")
    return result


def _prepare(space, row):
    if (not isinstance(row, dict) or set(row) != set(FIELDS)
            or any(not isinstance(v, str) or len(v) > 160 for v in row.values())
            or not re.fullmatch(r"DEMO-COURSE-[0-9]{1,8}", row["course_uid"])
            or not re.fullmatch(r"P[0-9]{3,6}", row["patient_code"])
            or row["service_name"] not in SAFE_DEMO_SERVICES):
        raise DomainError("Допустимы только коды и услуги демонстрационного каталога.")
    patient = space.patients.filter(code=row["patient_code"]).first()
    service = space.services.filter(name=row["service_name"]).first()
    if not patient or not service:
        raise DomainError("Гость или услуга не найдены в демопространстве.")
    due = _days(row["due_days"])
    checks = _days(row["check_days"], optional=True)
    done = _days(row["completed_days"]) if row["completed_days"] else []
    if (not 2 <= len(due) <= 24 or len(due) != len(checks) or len(done) > len(due)
            or due != sorted(due) or done != sorted(set(done))
            or any(day >= 0 for day in done)
            or any(start is not None and start > end for start, end in zip(checks, due))):
        raise DomainError("Проверьте порядок дат, число сеансов и отметки выполнения за прошедшие дни.")
    return patient, service, due, checks, done


@transaction.atomic
def _import_courses(space, user, rows, apply):
    require_demo_import(space, user)
    errors, changes, seen = [], [], {}
    for number, row in enumerate(rows, 2):
        try:
            values = _prepare(space, row)
            uid = row["course_uid"]
            previous = seen.get(uid) or CoursePlan.objects.filter(
                workspace=space, source_uid=uid).values_list("initial_plan", flat=True).first()
            if previous:
                if previous != row:
                    raise DomainError("Курс уже загружен с другим планом. Требуется сверка.")
                continue
            if space.studies.filter(uid=uid).exists():
                raise DomainError("Код уже используется другим документом.")
            seen[uid] = row
            changes.append((row, values))
        except DomainError as exc:
            errors.append({"row": number, "error": exc.message})
    write = apply and not errors
    if write:
        for row, values in changes:
            _create_course(space, user, row, *values)
    return dict(rows=len(rows), new=len(changes), errors=errors,
                duplicates=len(rows)-len(errors)-len(changes), written=len(changes) if write else 0)


def _create_course(space, user, row, patient, service, due, checks, done):
    def day(offset):
        return space.working_date + timedelta(days=offset)

    study = Study.objects.create(workspace=space, patient=patient, uid=row["course_uid"],
        study_type="Учебный курс", study_date=day(min([0, *due, *done])),
        conclusion="Синтетический организационный пример. Не является врачебным заключением.")
    route = Route.objects.create(workspace=space, patient=patient, study=study, status=Route.Status.ACTIVE,
        due_date=day(due[-1]), assignee=space.employees.filter(active=True).order_by("pk").first())
    CoursePlan.objects.create(workspace=space, route=route, source_uid=study.uid, initial_plan=row,
        check_dates=[day(n).isoformat() if n is not None else None for n in checks])
    for i, offset in enumerate(due):
        finished = i < len(done)
        RouteStep.objects.create(workspace=space, route=route, service=service, sequence=i+1,
            title=f"Учебный сеанс {i+1} из {len(due)}", due_date=day(offset),
            status=RouteStep.Status.COMPLETED if finished else RouteStep.Status.PENDING,
            completed_at=timezone.make_aware(datetime.combine(day(done[i]), time(12))) if finished else None)
    audit(space, route, "course_imported", f"Синтетический курс. Выполнено {len(done)} из {len(due)}.",
          author_name(space, user))
    recalculate_route(route)


def current_booking_contact(plan, steps, contact):
    """Keep earlier booking comments in history, not in the next session's decision."""
    if not contact or contact.outcome not in BOOKING_REVIEWS:
        return contact
    initial = len(plan.initial_plan["completed_days"].split("|")) if plan.initial_plan["completed_days"] else 0
    # Imported dates are demo time. Compare only confirmations recorded by the application.
    if any(s.sequence > initial and s.completed_at and s.completed_at > contact.created_at
           and s.prerequisites_met() for s in steps):
        return None
    return contact


def course_decision(state, check, done, contact, patient, now):
    if state == "completed":
        return "done", "Все сеансы подтверждены"
    if state == "scheduled":
        return "booked", "Дождаться отметки о посещении"
    if state not in {"missing", "missed", "cancelled"}:
        return "review", {
            "medical_review": "Передать специалисту",
            "attendance_unconfirmed": "Подтвердить выполнение",
            "out_of_window": "Сверить срок записи",
            "dependency_conflict": "Проверить порядок этапов",
        }.get(state, "Уточнить статус посещения")
    if contact:
        outcome = contact.outcome
        if outcome in {"refused_visit", "declined"}:
            return "hold", "Зафиксирован отказ. Не звонить"
        if outcome in {"already_booked", "examined_elsewhere", "needs_doctor",
                       "no_suitable_time", "reschedule_requested", "no_answer"}:
            return "review", "Проверить итог разговора"
        if outcome == "callback" and contact.callback_at and contact.callback_at > now:
            return "hold", "Перезвонить в согласованное время"
    if not check:
        return "review", "Уточнить дату контроля"
    if date.fromisoformat(check) > now.date() and state == "missing":
        return "hold", "Дата контроля ещё не наступила"
    if (not patient.contact_allowed or patient.preferred_contact_method != Patient.ContactMethod.PHONE
            or patient.communication_restriction in {"no_calls", "do_not_contact"}):
        return "review", "Проверить разрешение на связь"
    return ("paused" if done else "start"), {
        "missed": "Неявка · согласовать перенос", "cancelled": "Запись отменена · уточнить планы",
    }.get(state, "Предложить следующий сеанс" if done else "Предложить первую запись")


def course_board(space, *, manager=False):
    now = space.reference_now()
    rows, counts, guests = [], Counter(), set()
    total = confirmed = started = 0
    plans = CoursePlan.objects.filter(workspace=space, route__workspace=space,
        route__patient__workspace=space, route__status__in=["active", "completed"]
    ).select_related("route__patient", "route__assignee").prefetch_related("route__steps__service")
    for plan in plans:
        route = plan.route
        steps = [s for s in route.steps.all() if s.workspace_id == space.pk and
                 s.service.workspace_id == space.pk and s.required and s.status != "cancelled"]
        if not steps:
            continue
        done = sum(s.prerequisites_met() for s in steps)
        step = next((s for s in steps if not s.prerequisites_met()), None)
        check, booking, state = None, None, "completed"
        contact = ContactResult.objects.filter(workspace=space, route=route).order_by("-created_at", "-id").first()
        if step:
            check = plan.check_dates[step.sequence-1]
            match = next(x for x in reconcile_route_appointments(space, route.pk)["steps"] if x["step_id"] == step.pk)
            state = match["state"] if match["state"] != "completed" else "unknown"
            booking = match["starts_at"]
        active_contact = current_booking_contact(plan, steps, contact)
        group, action = course_decision(state, check, done, active_contact, route.patient, now)
        counts[group] += 1
        guests.add(route.patient_id)
        total += len(steps)
        confirmed += done
        started += int(done > 0)
        if not manager:
            owner = route.assignee
            rows.append(dict(id=route.pk, patient_id=route.patient_id, name=route.patient.full_name,
                code=route.patient.code, service=coordinator_service_label(steps[0].service),
                owner=owner.full_name if owner and owner.workspace_id == space.pk else None,
                group=group, action=action, check=check, booking=booking, done=done, total=len(steps),
                last=contact.get_outcome_display() if contact else None,
                callback=contact.callback_at if contact and contact.outcome == "callback" else None,
                tasks=Task.objects.filter(workspace=space, route=route, status="open").count()))
    result = dict(as_of=now.date(), counts=dict(counts), courses=sum(counts.values()), guests=len(guests),
                  confirmed=confirmed, planned=total, started=started)
    if not manager:
        result["rows"] = sorted(rows, key=lambda x: (["paused","start","review","booked","hold","done"].index(x["group"]),
                                                    x["check"] or "", x["id"]))
    return result
