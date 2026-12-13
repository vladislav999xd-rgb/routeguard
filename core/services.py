from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import hashlib
import re
import uuid

from django.db import IntegrityError, transaction
from django.utils import timezone

from .exceptions import DomainError
from .models import ActionKey, Appointment, AuditEvent, ContactResult, Document, Membership, Patient, Route, RouteStep, ScheduleSlot, Study, Task, Workspace


APPROVED_DEMO_ROUTE_PLANS = {
    "follow-up-consultation": {
        "id": "follow-up-consultation",
        "title": "Контроль после исследования",
        "description": "Синтетический план: консультация по результатам и контрольный этап.",
        "study_type": "Демонстрационное исследование",
        "conclusion": "Синтетическое заключение: специалист подтвердил организационный план контрольного наблюдения. Не является медицинским документом.",
        "steps": [
            {"title": "Консультация по результатам", "service": "Консультация по результатам", "days": 3, "confirmation_required": False},
            {"title": "Контрольное исследование", "service": "Контрольное исследование", "days": 10, "confirmation_required": True},
        ],
    }
}

ALLOWED_DOCUMENT_TYPES = {
    "application/pdf": {".pdf"},
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "text/plain": {".txt"},
}
MAX_DOCUMENT_SIZE = 1024 * 1024


def document_content_matches_type(content: bytes, content_type: str) -> bool:
    if content_type == "application/pdf":
        return content.startswith(b"%PDF-")
    if content_type == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if content_type == "text/plain":
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return b"\x00" not in content
    return False


def audit(workspace: Workspace, route: Route | None, event_type: str, message: str, author: str) -> None:
    AuditEvent.objects.create(workspace=workspace, route=route, event_type=event_type, message=message, author=author, demo_date=workspace.working_date)


def current_employee(workspace, user):
    if not getattr(user, "is_authenticated", False):
        return None
    return workspace.employees.filter(user=user, active=True).first()


def author_name(workspace, user) -> str:
    employee = current_employee(workspace, user)
    if employee:
        return employee.full_name
    if getattr(user, "is_authenticated", False):
        return user.get_full_name() or user.username
    return "Гость деморежима"


@transaction.atomic
def update_patient_contact(workspace, patient_id, user, *, contact_phone, contact_allowed,
                           preferred_contact_method, preferred_contact_time, communication_restriction):
    """Store only consented contact preferences; never audit the phone number."""
    if not getattr(user, "is_authenticated", False) or not Membership.objects.filter(
        workspace=workspace, user=user, role__in=[Membership.Role.FRONT_DESK, Membership.Role.ADMIN],
    ).exists():
        raise DomainError("Нет права изменять контактные данные.", status_code=403)
    patient = Patient.objects.select_for_update().filter(workspace=workspace, pk=patient_id).first()
    if patient is None:
        raise DomainError("Пациент не найден.", status_code=404)
    if type(contact_allowed) is not bool:
        raise DomainError("Укажите согласие на организационную связь.")
    if preferred_contact_method not in Patient.ContactMethod.values or preferred_contact_time not in Patient.ContactTime.values:
        raise DomainError("Выберите допустимый способ и время связи.")
    if communication_restriction not in Patient.CommunicationRestriction.values:
        raise DomainError("Выберите допустимое ограничение связи.")
    if not isinstance(contact_phone, str) or len(contact_phone) > 40:
        raise DomainError("Проверьте контактный номер.")
    phone = contact_phone.strip()
    if contact_allowed:
        if preferred_contact_method == Patient.ContactMethod.NONE or communication_restriction == Patient.CommunicationRestriction.DO_NOT_CONTACT:
            raise DomainError("Способ связи противоречит разрешению на контакт.")
        if preferred_contact_method == Patient.ContactMethod.PHONE and communication_restriction == Patient.CommunicationRestriction.NO_CALLS:
            raise DomainError("Телефонные звонки запрещены выбранным ограничением.")
        if communication_restriction == Patient.CommunicationRestriction.PREFERRED_TIME_ONLY and preferred_contact_time == Patient.ContactTime.ANY:
            raise DomainError("Укажите предпочтительное время связи.")
        if workspace.kind == Workspace.Kind.DEMO:
            if not re.fullmatch(r"DEMO-[0-9]{4}", phone):
                raise DomainError("В демопространстве допустим только нерабочий синтетический номер.")
        elif not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
            raise DomainError("Укажите номер в международном формате.")
    elif phone or preferred_contact_method != Patient.ContactMethod.NONE:
        raise DomainError("Без разрешения нельзя хранить номер или способ связи.")
    patient.contact_phone = phone
    patient.contact_allowed = contact_allowed
    patient.preferred_contact_method = preferred_contact_method
    patient.preferred_contact_time = preferred_contact_time
    patient.communication_restriction = communication_restriction
    patient.save(update_fields=["contact_phone", "contact_allowed", "preferred_contact_method",
                                "preferred_contact_time", "communication_restriction"])
    audit(workspace, None, "patient_contact_updated", "Изменены разрешённые организационные настройки связи", author_name(workspace, user))
    return patient


def public_demo_route_plans() -> list[dict]:
    return [
        {
            "id": plan["id"],
            "title": plan["title"],
            "description": plan["description"],
            "steps": [{"title": step["title"], "due_in_days": step["days"]} for step in plan["steps"]],
        }
        for plan in APPROVED_DEMO_ROUTE_PLANS.values()
    ]


def normalize_patient_name(value: str) -> str:
    return " ".join((value or "").split())


@transaction.atomic
def register_patient(workspace: Workspace, full_name: str, birth_date_value, user) -> Patient:
    full_name = normalize_patient_name(full_name)
    if len(full_name) < 5 or len(full_name) > 180 or not re.search(r"[A-Za-zА-Яа-яЁё]", full_name):
        raise DomainError("Укажите полное имя пациента.")
    try:
        birth_date = date.fromisoformat(str(birth_date_value))
    except (TypeError, ValueError) as exc:
        raise DomainError("Укажите корректную дату рождения.") from exc
    today = workspace.working_date
    if birth_date >= today or birth_date < today - timedelta(days=365 * 120):
        raise DomainError("Дата рождения находится вне допустимого диапазона.")

    Workspace.objects.select_for_update().get(pk=workspace.pk)
    normalized = full_name.casefold()
    existing = Patient.objects.filter(workspace=workspace, normalized_name=normalized, birth_date=birth_date).first()
    if existing:
        raise DomainError(
            f"Пациент с таким ФИО и датой рождения уже зарегистрирован: {existing.code}.",
            code="duplicate_patient",
            status_code=409,
        )
    max_number = 0
    for code in Patient.objects.filter(workspace=workspace).values_list("code", flat=True):
        match = re.fullmatch(r"P(\d+)", code)
        if match:
            max_number = max(max_number, int(match.group(1)))
    code = f"P{max_number + 1:03d}"
    try:
        return Patient.objects.create(workspace=workspace, code=code, full_name=full_name, birth_date=birth_date)
    except IntegrityError as exc:
        raise DomainError("Пациент уже зарегистрирован.", code="duplicate_patient", status_code=409) from exc


@transaction.atomic
def create_approved_demo_route(workspace: Workspace, patient_id: int, plan_id: str, user) -> Route:
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Синтетические планы доступны только в деморежиме.", status_code=403)
    plan = APPROVED_DEMO_ROUTE_PLANS.get(plan_id)
    if not plan:
        raise DomainError("Выберите утверждённый демонстрационный план.")
    patient = Patient.objects.select_for_update().get(pk=patient_id, workspace=workspace)
    duplicate = Route.objects.filter(
        workspace=workspace,
        patient=patient,
        status__in=[Route.Status.DRAFT, Route.Status.ACTIVE],
        study__study_type=plan["study_type"],
    ).first()
    if duplicate:
        raise DomainError("Для пациента уже существует активный маршрут этого типа.", code="duplicate_route", status_code=409)

    today = workspace.demo_date
    study = Study.objects.create(
        workspace=workspace,
        patient=patient,
        uid=f"DEMO-{patient.code}-{uuid.uuid4().hex[:10].upper()}",
        study_type=plan["study_type"],
        study_date=today,
        conclusion=plan["conclusion"],
    )
    assignee = workspace.employees.filter(active=True).order_by("id").first()
    route = Route.objects.create(
        workspace=workspace,
        patient=patient,
        study=study,
        assignee=assignee,
        status=Route.Status.ACTIVE,
        due_date=today + timedelta(days=max(step["days"] for step in plan["steps"])),
    )
    audit(workspace, route, "route_created", f"Создан синтетический маршрут: {plan['title']}", author_name(workspace, user))
    audit(workspace, route, "route_confirmed", "Утверждённый демонстрационный план принят в работу", author_name(workspace, user))
    for sequence, step_plan in enumerate(plan["steps"], start=1):
        service = workspace.services.filter(name=step_plan["service"]).first()
        if service is None:
            raise DomainError(f"Для плана недоступна услуга: {step_plan['service']}.")
        step = RouteStep.objects.create(
            workspace=workspace,
            route=route,
            sequence=sequence,
            title=step_plan["title"],
            service=service,
            due_date=today + timedelta(days=step_plan["days"]),
            confirmation_required=step_plan["confirmation_required"],
        )
        audit(workspace, route, "step_added", f"Добавлен утверждённый этап: {step.title}", author_name(workspace, user))
    monitor_after_write(workspace, route)
    return route


def executable_steps(route: Route) -> list[RouteStep]:
    """Return unfinished steps whose explicit (or legacy ordered) prerequisites are done."""
    steps = list(route.steps.all())
    result = []
    for step in steps:
        if step.status in {RouteStep.Status.COMPLETED, RouteStep.Status.CANCELLED}:
            continue
        predecessors = [prior for prior in steps if prior.required and (
            prior.sequence < step.sequence if step.predecessor_sequences is None
            else prior.sequence in step.predecessor_sequences
        )]
        if all(prior.prerequisites_met() for prior in predecessors):
            result.append(step)
    return result


def monitor_after_write(workspace, route):
    # Import locally: monitor reuses the service layer, never a GET hook or a signal.
    from .ai_monitor import monitor_route
    monitor_route(workspace, route.pk)


def priority_info(route: Route) -> dict:
    today = route.workspace.working_date
    prefetched_tasks = getattr(route, "_prefetched_objects_cache", {}).get("tasks")
    if prefetched_tasks is None:
        open_task_today = route.tasks.filter(status=Task.Status.OPEN, due_at__date__lte=today).exists()
    else:
        open_task_today = any(
            task.status == Task.Status.OPEN and timezone.localtime(task.due_at).date() <= today
            for task in prefetched_tasks
        )
    if route.status == Route.Status.COMPLETED:
        return {"score": 0, "level": "done", "label": "Завершён", "reason": "Все обязательные шаги выполнены"}
    next_step = min(executable_steps(route), key=lambda step: (step.due_date, step.sequence), default=None)
    deadline = next_step.due_date if next_step else route.due_date
    if deadline < today:
        reason = f"Истёк срок доступного этапа: {next_step.title}" if next_step else "Организационный срок уже истёк"
        return {"score": 100, "level": "critical", "label": "Срочно", "reason": reason}
    if open_task_today:
        return {"score": 90, "level": "critical", "label": "Сегодня", "reason": "Есть задача со сроком сегодня или раньше"}
    if route.attention_reason in {Route.Attention.MISSED, Route.Attention.CANCELLED}:
        return {"score": 80, "level": "high", "label": "Высокий", "reason": "Нужна повторная запись после отмены или неявки"}
    if route.attention_reason in {Route.Attention.NO_SLOT, Route.Attention.NO_ASSIGNEE, Route.Attention.NO_DOCUMENT}:
        return {"score": 65, "level": "high", "label": "Высокий", "reason": route.get_attention_reason_display()}
    if deadline <= today + timezone.timedelta(days=1):
        reason = f"Срок доступного этапа наступает сегодня или завтра: {next_step.title}" if next_step else "Срок наступает сегодня или завтра"
        return {"score": 50, "level": "medium", "label": "Скоро", "reason": reason}
    return {"score": 20, "level": "normal", "label": "Планово", "reason": "Маршрут идёт по плану"}


def patient_operational_info(patient: Patient) -> dict:
    """Return a patient-level organisational summary without clinical inference."""
    cached = getattr(patient, "_operational_info", None)
    if cached is not None:
        return cached

    routes = list(patient.routes.all())
    active_routes = [route for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    ranked = sorted(
        ((route, priority_info(route)) for route in active_routes),
        key=lambda item: (-item[1]["score"], item[0].due_date, item[0].id),
    )
    selected_route = ranked[0][0] if ranked else (routes[-1] if routes else None)
    selected_priority = ranked[0][1] if ranked else {"score": 0, "reason": "Нет незавершённых маршрутов"}
    score = selected_priority["score"]
    category = "high" if score >= 65 else "medium" if score >= 50 else "low" if score > 0 else "none"
    priority_labels = {"high": "Высокий", "medium": "Средний", "low": "Низкий", "none": "Нет"}

    unfinished_steps = [
        step
        for route in active_routes
        for step in executable_steps(route)
        if step.required
    ]
    next_step = min(
        unfinished_steps,
        key=lambda step: (step.due_date, step.route_id, step.sequence, step.id),
        default=None,
    )

    if active_routes:
        status = Route.Status.ACTIVE if any(route.status == Route.Status.ACTIVE for route in active_routes) else Route.Status.DRAFT
        status_label = dict(Route.Status.choices)[status]
    elif any(route.status == Route.Status.COMPLETED for route in routes):
        status, status_label = Route.Status.COMPLETED, dict(Route.Status.choices)[Route.Status.COMPLETED]
    elif routes:
        status, status_label = Route.Status.CANCELLED, dict(Route.Status.choices)[Route.Status.CANCELLED]
    else:
        status, status_label = "none", "Новый пациент"

    result = {
        "status": status,
        "status_label": status_label,
        "requires_attention": any(route.attention_reason for route in active_routes) or category == "high",
        "route_id": selected_route.id if selected_route else None,
        "next_step": (
            {
                "id": next_step.id,
                "title": next_step.title,
                "due_date": next_step.due_date,
                "route_id": next_step.route_id,
            }
            if next_step
            else None
        ),
        "due_date": next_step.due_date if next_step else None,
        "priority": {
            "category": category,
            "label": priority_labels[category],
            "score": score,
            "reason": selected_priority["reason"],
        },
    }
    patient._operational_info = result
    return result


def _finish_open_tasks(workspace: Workspace, route: Route, kind: str) -> int:
    """Resolve open operational tasks after the action they requested succeeds."""
    return Task.objects.select_for_update().filter(
        workspace=workspace,
        route=route,
        kind=kind,
        status=Task.Status.OPEN,
    ).update(status=Task.Status.DONE, completed_at=timezone.now())


def _ensure_previous_required_steps_complete(workspace: Workspace, step: RouteStep) -> None:
    """Keep booking and completion on the first unfinished required step."""
    predecessors = RouteStep.objects.select_for_update().filter(workspace=workspace, route=step.route, required=True)
    if step.predecessor_sequences is None:
        predecessors = predecessors.filter(sequence__lt=step.sequence)
    else:
        predecessors = predecessors.filter(sequence__in=step.predecessor_sequences)
    for prior in predecessors.order_by("sequence"):
        if not prior.prerequisites_met():
            raise DomainError(f"Сначала завершите обязательный шаг: {prior.title}.")


def recalculate_route(route: Route) -> Route:
    """Recalculate only after a write. Never call this from list/detail GET handlers."""
    required = list(route.steps.filter(required=True))
    all_done = bool(required) and all(step.status == RouteStep.Status.COMPLETED for step in required)
    missing_document = any(step.status == RouteStep.Status.COMPLETED and step.confirmation_required and not step.documents.exists() for step in required)
    fields = []
    completed_now = False
    if all_done and not missing_document:
        if route.status != Route.Status.COMPLETED:
            route.status = Route.Status.COMPLETED
            fields.append("status")
            completed_now = True
        if route.completed_at is None:
            route.completed_at = timezone.now()
            fields.append("completed_at")
        if route.attention_reason:
            route.attention_reason = ""
            fields.append("attention_reason")
    elif missing_document and route.attention_reason != Route.Attention.NO_DOCUMENT:
        route.attention_reason = Route.Attention.NO_DOCUMENT
        fields.append("attention_reason")
    if fields:
        route.save(update_fields=fields)
    if completed_now:
        Task.objects.select_for_update().filter(
            workspace=route.workspace,
            route=route,
            status=Task.Status.OPEN,
        ).update(status=Task.Status.DONE, completed_at=timezone.now())
        audit(route.workspace, route, "route_completed", "Все обязательные шаги выполнены, маршрут завершён", "RouteGuard")
    monitor_after_write(route.workspace, route)
    return route


@transaction.atomic
def confirm_route(workspace, route_id, user):
    route = Route.objects.select_for_update().get(pk=route_id, workspace=workspace)
    if route.status != Route.Status.DRAFT:
        raise DomainError("Подтвердить можно только черновик.")
    from .clinical_models import ClinicalDeadlineProposal
    from .clinical_deadlines import approved_deadline_for_assignment
    proposals = ClinicalDeadlineProposal.objects.filter(workspace=workspace, step__route=route).select_related("study", "step").order_by("-id")
    checked_steps = set()
    for proposal in proposals:
        if proposal.step_id in checked_steps:
            continue
        checked_steps.add(proposal.step_id)
        approved_date = approved_deadline_for_assignment(workspace, proposal.study, proposal.assignment)
        if not approved_date or proposal.step.due_date.isoformat() != approved_date:
            raise DomainError("Клинический срок больше не подтверждён. Требуется повторная проверка медицинским специалистом.")
        clinical_slot_bounds(workspace, proposal.step)
    from .ai_services import authorize, clinical_routing_clearance, synthetic_source
    from .models import AIGeneration
    if AIGeneration.objects.filter(workspace=workspace, route=route, kind="extraction").exists():
        authorize(workspace, user)
        synthetic_source(route.study)
        for generation in AIGeneration.objects.filter(workspace=workspace, route=route, kind="extraction"):
            for assignment in generation.result.get("assignments", []):
                if not clinical_routing_clearance(workspace, route.study, assignment):
                    raise DomainError("Плановый характер помощи больше не подтверждён. Требуется медицинская проверка.")
    route.status = Route.Status.ACTIVE
    route.attention_reason = ""
    route.save(update_fields=["status", "attention_reason"])
    audit(workspace, route, "route_confirmed", "Маршрут подтверждён", author_name(workspace, user))
    monitor_after_write(workspace, route)
    return route


def clinical_slot_bounds(workspace, step):
    """Return the accepted clinical window and approved organisational due date."""
    from .clinical_models import ClinicalDeadlineProposal
    from .clinical_deadlines import approved_deadline_for_assignment, determine_deadline

    proposals = ClinicalDeadlineProposal.objects.filter(workspace=workspace, step=step).select_related("study", "rule").order_by("-id")
    if not proposals.exists():
        return None, step.due_date
    for proposal in proposals:
        if proposal.result.get("approval_status") not in {"medical_approved", "simulated_medical_approval"}:
            continue
        selected = approved_deadline_for_assignment(workspace, proposal.study, proposal.assignment)
        if selected != step.due_date.isoformat() or proposal.result.get("selected_date") != selected:
            continue
        fresh, rule = determine_deadline(workspace, proposal.study.conclusion, proposal.study.study_date,
            proposal.assignment, proposal.clinical_context)
        if fresh["deadline_source"] == "physician" and proposal.rule_id is None:
            return step.due_date, step.due_date
        if fresh["deadline_source"] != "clinical_guideline" or not rule or rule.pk != proposal.rule_id:
            continue
        try:
            earliest = date.fromisoformat(fresh["earliest_date"])
            latest = date.fromisoformat(fresh["latest_date"])
        except (TypeError, ValueError):
            continue
        return earliest, min(latest, step.due_date)
    raise DomainError("Клинический срок больше не подтверждён. Требуется повторное медицинское согласование.")


def no_slot_task_title(step):
    return f"Нет подходящего слота (шаг {step.pk}): {step.title}"[:240]


@transaction.atomic
def assign_route(workspace, route_id, employee, user):
    route = Route.objects.select_for_update().get(pk=route_id, workspace=workspace)
    if employee.workspace_id != workspace.id or not employee.active:
        raise DomainError("Сотрудник недоступен.")
    # Transfer outstanding organisational work together with the route.
    route.tasks.filter(workspace=workspace, status=Task.Status.OPEN).exclude(
        title=MEDICAL_HANDOFF
    ).update(assignee=employee)
    route.assignee = employee
    if route.attention_reason == Route.Attention.NO_ASSIGNEE:
        route.attention_reason = ""
    route.save(update_fields=["assignee", "attention_reason"])
    audit(workspace, route, "assignee_changed", f"Назначен ответственный: {employee.full_name}", author_name(workspace, user))
    monitor_after_write(workspace, route)
    return route


@transaction.atomic
def book_slot(workspace, step_id, slot_id, user, idempotency_key=""):
    if idempotency_key:
        previous = ActionKey.objects.filter(workspace=workspace, action="book_slot", key=idempotency_key).first()
        if previous:
            return previous.response
    step = RouteStep.objects.select_for_update().select_related("route").get(pk=step_id, workspace=workspace)
    slot = ScheduleSlot.objects.select_for_update().get(pk=slot_id, workspace=workspace)
    if step.route.status != Route.Status.ACTIVE:
        raise DomainError("Запись доступна только для активного маршрута.")
    if step.status == RouteStep.Status.COMPLETED:
        raise DomainError("Выполненный шаг нельзя записать на приём.")
    _ensure_previous_required_steps_complete(workspace, step)
    if slot.service_id != step.service_id:
        raise DomainError("Слот не соответствует услуге шага.")
    if slot.status != ScheduleSlot.Status.FREE:
        raise DomainError("Этот слот уже недоступен.", code="slot_unavailable", status_code=409)
    if slot.starts_at <= workspace.reference_now():
        raise DomainError("Нельзя записать на прошедшее время.")
    earliest, latest = clinical_slot_bounds(workspace, step)
    slot_day = timezone.localtime(slot.starts_at).date()
    if (earliest and slot_day < earliest) or slot_day > latest:
        raise DomainError("Слот вне подтверждённого клинического интервала и срока этапа.", code="outside_clinical_interval")
    existing = Appointment.objects.filter(step=step, status=Appointment.Status.SCHEDULED).first()
    if existing:
        raise DomainError("Для этого шага уже есть активная запись.", code="duplicate_appointment", status_code=409)
    appointment = Appointment.objects.create(workspace=workspace, step=step, slot=slot)
    slot.status = ScheduleSlot.Status.BUSY
    slot.save(update_fields=["status"])
    step.status = RouteStep.Status.SCHEDULED
    step.save(update_fields=["status"])
    route = step.route
    if route.attention_reason in {Route.Attention.NO_SLOT, Route.Attention.CANCELLED, Route.Attention.MISSED, Route.Attention.NO_CONFIRMATION}:
        route.attention_reason = ""
        route.save(update_fields=["attention_reason"])
    audit(workspace, route, "appointment_booked", f"Запись создана на {timezone.localtime(slot.starts_at):%d.%m.%Y %H:%M}", author_name(workspace, user))
    monitor_after_write(workspace, route)
    response = {"appointment_id": appointment.id}
    if idempotency_key:
        try:
            ActionKey.objects.create(workspace=workspace, action="book_slot", key=idempotency_key, response=response)
        except IntegrityError:
            return ActionKey.objects.get(workspace=workspace, action="book_slot", key=idempotency_key).response
    return response


@transaction.atomic
def reschedule_appointment(workspace, appointment_id, new_slot_id, user, idempotency_key=""):
    """Atomically replace a local booking; keep the cancelled row as history."""
    if not getattr(user, "is_authenticated", False) or not Membership.objects.filter(
        workspace=workspace, user=user, role__in=[Membership.Role.FRONT_DESK, Membership.Role.ADMIN],
    ).exists():
        raise DomainError("Нет права переносить запись.", status_code=403)
    if type(appointment_id) is not int or appointment_id <= 0 or type(new_slot_id) is not int or new_slot_id <= 0:
        raise DomainError("Укажите существующую запись и новый слот.")
    if idempotency_key:
        previous = ActionKey.objects.filter(workspace=workspace, action="reschedule_appointment", key=idempotency_key).first()
        if previous:
            return previous.response
    old_step_id = Appointment.objects.filter(workspace=workspace, pk=appointment_id).values_list("step_id", flat=True).first()
    if old_step_id is None:
        raise DomainError("Запись не найдена.", status_code=404)
    step = RouteStep.objects.select_for_update().select_related("route").filter(workspace=workspace, pk=old_step_id).first()
    old = Appointment.objects.select_for_update().select_related("slot").filter(workspace=workspace, pk=appointment_id,
                                                                               step=step).first()
    slot = ScheduleSlot.objects.select_for_update().filter(workspace=workspace, pk=new_slot_id).first()
    if old is None or slot is None:
        raise DomainError("Запись или новый слот не найдены.", status_code=404)
    if old.status != Appointment.Status.SCHEDULED or step.status != RouteStep.Status.SCHEDULED or step.route.status != Route.Status.ACTIVE:
        raise DomainError("Перенос доступен только для активной записи и маршрута.", status_code=409)
    if slot.pk == old.slot_id or slot.status != ScheduleSlot.Status.FREE:
        raise DomainError("Выберите другой свободный слот.", code="slot_unavailable", status_code=409)
    if slot.service_id != step.service_id:
        raise DomainError("Слот не соответствует услуге этапа.")
    if slot.starts_at <= workspace.reference_now():
        raise DomainError("Нельзя перенести запись на прошедшее время.")
    _ensure_previous_required_steps_complete(workspace, step)
    from .appointment_sync import reconcile_route_appointments

    state = next((item for item in reconcile_route_appointments(workspace, step.route_id)["steps"]
                  if item["step_id"] == step.pk), None)
    if state is None or state["state"] != "scheduled" or state["source"] != "local":
        raise DomainError("Перед переносом сверьте состояние существующей записи.", status_code=409)
    earliest, latest = clinical_slot_bounds(workspace, step)
    day = timezone.localtime(slot.starts_at).date()
    if (earliest and day < earliest) or day > latest:
        raise DomainError("Новый слот вне подтверждённого клинического интервала и срока этапа.",
                          code="outside_clinical_interval")
    old.status = Appointment.Status.CANCELLED
    old.reason = "Организационный перенос записи"
    old.save(update_fields=["status", "reason", "updated_at"])
    old.slot.status = ScheduleSlot.Status.FREE
    old.slot.save(update_fields=["status"])
    replacement = Appointment.objects.create(workspace=workspace, step=step, slot=slot)
    slot.status = ScheduleSlot.Status.BUSY
    slot.save(update_fields=["status"])
    audit(workspace, step.route, "appointment_rescheduled", "Запись перенесена в допустимый интервал", author_name(workspace, user))
    monitor_after_write(workspace, step.route)
    response = {"appointment_id": replacement.pk, "previous_appointment_id": old.pk}
    if idempotency_key:
        ActionKey.objects.create(workspace=workspace, action="reschedule_appointment", key=idempotency_key,
                                 response=response)
    return response


@transaction.atomic
def request_slot_task(workspace, step_id, user):
    """An explicit POST records the lack of suitable slots; read-only listings do not."""
    step = RouteStep.objects.select_for_update().select_related("route", "service").filter(workspace=workspace, pk=step_id).first()
    if step is None:
        raise DomainError("Шаг не найден.", status_code=404)
    if step.route.status != Route.Status.ACTIVE or step.status == RouteStep.Status.COMPLETED:
        raise DomainError("Подбор слота доступен только для невыполненного активного шага.")
    _ensure_previous_required_steps_complete(workspace, step)
    earliest, latest = clinical_slot_bounds(workspace, step)
    available = ScheduleSlot.objects.filter(workspace=workspace, service=step.service,
        status=ScheduleSlot.Status.FREE, starts_at__gt=workspace.reference_now(), starts_at__date__lte=latest)
    if earliest:
        available = available.filter(starts_at__date__gte=earliest)
    if available.exists():
        raise DomainError("Подходящий свободный слот найден; обновите расписание.", status_code=409)
    title = no_slot_task_title(step)
    task = Task.objects.select_for_update().filter(workspace=workspace, route=step.route,
        kind=Task.Kind.FOLLOW_UP, status=Task.Status.OPEN, title=title).first()
    if task is None:
        task = Task.objects.create(workspace=workspace, route=step.route, kind=Task.Kind.FOLLOW_UP,
            assignee=step.route.assignee, title=title, due_at=workspace.reference_now())
        audit(workspace, step.route, "no_clinical_slot", title, author_name(workspace, user))
    return task


@transaction.atomic
def complete_step(workspace, step_id, user):
    step = RouteStep.objects.select_for_update().select_related("route").get(pk=step_id, workspace=workspace)
    if step.status == RouteStep.Status.COMPLETED:
        return step
    if step.route.status != Route.Status.ACTIVE:
        raise DomainError("Выполнить шаг можно только в активном маршруте.")
    _ensure_previous_required_steps_complete(workspace, step)
    appointment = step.appointments.filter(status=Appointment.Status.SCHEDULED).select_related("slot").first()
    # A booking is a plan, not evidence that the visit has already happened.
    # Check both local bookings and the reconciled synthetic/MIS feed before
    # a reviewer can mark the step complete.
    now = workspace.reference_now()
    if appointment and appointment.slot.starts_at > now:
        raise DomainError("Нельзя подтвердить выполнение до времени запланированного посещения.", status_code=409)
    from .appointment_sync import reconcile_route_appointments

    feed_state = next((row for row in reconcile_route_appointments(workspace, step.route_id)["steps"]
                       if row["step_id"] == step.pk), None)
    if feed_state and feed_state["starts_at"] and datetime.fromisoformat(feed_state["starts_at"]) > now:
        raise DomainError("Нельзя подтвердить выполнение до времени запланированного посещения.", status_code=409)
    if appointment:
        appointment.status = Appointment.Status.COMPLETED
        appointment.save(update_fields=["status", "updated_at"])
    step.status = RouteStep.Status.COMPLETED
    if step.completed_at is None:
        step.completed_at = timezone.now()
    step.save(update_fields=["status", "completed_at"])
    audit(workspace, step.route, "step_completed", f"Шаг выполнен: {step.title}", author_name(workspace, user))
    recalculate_route(step.route)
    return step


@transaction.atomic
def add_document(workspace, step_id, label, user, *, kind=Document.Kind.CONFIRMATION, uploaded_file=None):
    step = RouteStep.objects.select_for_update().select_related("route").get(pk=step_id, workspace=workspace)
    if kind not in Document.Kind.values:
        raise DomainError("Выберите корректный тип документа.")
    file_name = ""
    content_type = ""
    content = None
    size = 0
    if uploaded_file is not None:
        if workspace.kind != Workspace.Kind.DEMO:
            raise DomainError("Загрузка синтетических файлов доступна только в деморежиме.", status_code=403)
        file_name = Path(uploaded_file.name).name[:180]
        suffix = Path(file_name).suffix.casefold()
        content_type = (uploaded_file.content_type or "").casefold()
        if content_type not in ALLOWED_DOCUMENT_TYPES or suffix not in ALLOWED_DOCUMENT_TYPES[content_type]:
            raise DomainError("Допустимы только PDF, PNG, JPG и TXT файлы.")
        if uploaded_file.size <= 0 or uploaded_file.size > MAX_DOCUMENT_SIZE:
            raise DomainError("Размер синтетического документа должен быть от 1 байта до 1 МБ.")
        content = uploaded_file.read()
        size = len(content)
        if size != uploaded_file.size or size > MAX_DOCUMENT_SIZE:
            raise DomainError("Не удалось безопасно прочитать документ.")
        if not document_content_matches_type(content, content_type):
            raise DomainError("Содержимое файла не соответствует выбранному безопасному типу.")
    clean_label = (label or Path(file_name).stem or "Синтетический демодокумент").strip()[:240]
    document = Document.objects.create(
        workspace=workspace,
        step=step,
        label=clean_label,
        kind=kind,
        synthetic=True,
        file_name=file_name,
        content_type=content_type,
        content=content,
        size=size,
    )
    audit(workspace, step.route, "document_added", f"Добавлен документ: {document.label}", author_name(workspace, user))
    recalculate_route(step.route)
    return document


MEDICAL_HANDOFF = "Передать вопрос медицинскому специалисту"
UNREACHABLE = "Проверить дальнейшие действия после неудачной связи"
BOOKING_REVIEWS = {
    ContactResult.Outcome.NO_SUITABLE_TIME: "Проверить варианты времени записи",
    ContactResult.Outcome.ALREADY_BOOKED: "Сверить сообщение пациента о существующей записи",
    ContactResult.Outcome.RESCHEDULE_REQUESTED: "Проверить запрос на перенос посещения",
}


def slot_revision(slot):
    fields = (slot.pk, slot.service_id, slot.specialist_id, slot.facility_id, slot.starts_at.isoformat())
    return hashlib.sha256(repr(fields).encode()).hexdigest()


def call_booking_step(route, context):
    """Offer only the same required, executable step described in the call."""
    if route.status != Route.Status.ACTIVE or context["next_step_booking_state"] not in {"missing", "missed", "cancelled"}:
        return None
    return next((step for step in executable_steps(route) if step.required), None)


@transaction.atomic
def book_during_call(workspace, route_id, user, payload, key):
    from .communication_ai import build_communication_context, communication_context_hash

    if (not key or len(key) > 100 or payload.get("confirmed") is not True
            or payload.get("outcome") != ContactResult.Outcome.SLOT_AGREED
            or any(type(payload.get(field)) is not int or not 0 < payload[field] < 2**63
                   for field in ("step_id", "slot_id"))):
        raise DomainError("Подтвердите выбранное время и результат звонка.")
    step_id, slot_id = payload["step_id"], payload["slot_id"]
    route = Route.objects.select_for_update().get(workspace=workspace, pk=route_id)
    action = f"call_booking:{route.pk}:{user.pk}"
    previous = ActionKey.objects.filter(workspace=workspace, action=action, key=key).first()
    if previous:
        if (previous.response["step_id"], previous.response["slot_id"]) != (step_id, slot_id):
            raise DomainError("Этот звонок уже завершён с другой записью.", status_code=409)
        return previous.response
    context = build_communication_context(route)
    step = call_booking_step(route, context)
    if (not step or step.pk != step_id or
            payload.get("context_hash") != communication_context_hash(route, context=context)):
        raise DomainError("Маршрут изменился. Откройте карточку заново.", status_code=409)
    slot = ScheduleSlot.objects.select_for_update().filter(workspace=workspace, pk=slot_id).first()
    if not slot or payload.get("slot_revision") != slot_revision(slot):
        raise DomainError("Расписание изменилось. Выберите время заново.", status_code=409)
    # Both commands share this transaction. A lost slot rolls back contact, tasks and audit.
    contact = save_contact(workspace, route_id, ContactResult.Outcome.SLOT_AGREED, "", None, user)
    booking = book_slot(workspace, step_id, slot_id, user)
    result = {**booking, "id": contact.pk, "step_id": step_id, "slot_id": slot_id}
    ActionKey.objects.create(workspace=workspace, action=action, key=key, response=result)
    return result


@transaction.atomic
def save_contact(workspace, route_id, outcome, note, callback_at, user, idempotency_key=""):
    route = Route.objects.select_for_update().get(pk=route_id, workspace=workspace)
    if getattr(user, "is_authenticated", False) and Membership.objects.filter(
        workspace=workspace, user=user, role=Membership.Role.FRONT_DESK,
    ).exists():
        patient = Patient.objects.select_for_update().get(pk=route.patient_id, workspace=workspace)
        if not patient.contact_allowed or patient.preferred_contact_method != Patient.ContactMethod.PHONE or patient.communication_restriction in {
            Patient.CommunicationRestriction.NO_CALLS, Patient.CommunicationRestriction.DO_NOT_CONTACT,
        }:
            raise DomainError("Телефонный контакт с пациентом не разрешён.", status_code=403)
    if len(idempotency_key) > 100:
        raise DomainError("Ключ идемпотентности слишком длинный.")
    action = f"save_contact:{route.id}"
    if idempotency_key:
        previous = ActionKey.objects.filter(workspace=workspace, action=action, key=idempotency_key).first()
        if previous:
            return ContactResult.objects.get(pk=previous.response["contact_id"], workspace=workspace, route=route)
    if outcome not in ContactResult.Outcome.values:
        raise DomainError("Выберите корректный результат звонка.")
    callback_dt = None
    if callback_at:
        try:
            callback_dt = datetime.fromisoformat(callback_at.replace("Z", "+00:00"))
            if timezone.is_naive(callback_dt):
                callback_dt = timezone.make_aware(callback_dt)
        except ValueError as exc:
            raise DomainError("Укажите корректную дату повторного звонка.") from exc
    if outcome == ContactResult.Outcome.CALLBACK and callback_dt is None:
        raise DomainError("Для результата «Перезвонить» укажите дату и время.")
    if callback_dt is not None and callback_dt <= workspace.reference_now():
        raise DomainError("Время повторного звонка должно быть в будущем.")
    employee = current_employee(workspace, user) or route.assignee
    result = ContactResult.objects.create(workspace=workspace, route=route, employee=employee, outcome=outcome, note=note, callback_at=callback_dt)
    review_titles = {
        **BOOKING_REVIEWS,
        ContactResult.Outcome.NEEDS_DOCTOR: MEDICAL_HANDOFF,
        ContactResult.Outcome.EXAMINED_ELSEWHERE: "Проверить подтверждение посещения в другой организации",
        ContactResult.Outcome.NO_ANSWER: UNREACHABLE,
        ContactResult.Outcome.REFUSED_VISIT: "Передать ответственному отказ от посещения",
        ContactResult.Outcome.DECLINED: "Передать ответственному отказ от разговора",
    }
    if outcome != ContactResult.Outcome.NO_ANSWER:
        route.tasks.filter(workspace=workspace, kind=Task.Kind.REVIEW, title=UNREACHABLE,
                           status=Task.Status.OPEN).update(status=Task.Status.DONE, completed_at=timezone.now())
    if outcome in review_titles:
        # A patient's statement is not proof of a booking or completed medical step.
        responsible = route.assignee if route.assignee and route.assignee.active else current_employee(workspace, user)
        if outcome == ContactResult.Outcome.NEEDS_DOCTOR:
            responsible = None
        task, created = Task.objects.get_or_create(
            workspace=workspace,
            route=route,
            kind=Task.Kind.REVIEW,
            title=review_titles[outcome],
            status=Task.Status.OPEN,
            defaults={"assignee": responsible, "due_at": workspace.reference_now()},
        )
        if created:
            audit(workspace, route, "contact_handoff", task.title, author_name(workspace, user))
    if outcome == ContactResult.Outcome.CALLBACK:
        open_tasks = list(
            Task.objects.select_for_update()
            .filter(workspace=workspace, route=route, kind=Task.Kind.CALLBACK, status=Task.Status.OPEN)
            .order_by("id")
        )
        title = f"Перезвонить пациенту {route.patient.full_name}"
        if open_tasks:
            callback_task = open_tasks[0]
            callback_task.assignee = employee
            callback_task.title = title
            callback_task.due_at = callback_dt
            callback_task.completed_at = None
            callback_task.save(update_fields=["assignee", "title", "due_at", "completed_at"])
            if len(open_tasks) > 1:
                Task.objects.filter(pk__in=[item.pk for item in open_tasks[1:]]).update(status=Task.Status.CANCELLED)
        else:
            Task.objects.create(workspace=workspace, route=route, assignee=employee, kind=Task.Kind.CALLBACK, title=title, due_at=callback_dt)
    audit(workspace, route, "contact_saved", f"Результат звонка: {result.get_outcome_display()}", author_name(workspace, user))
    if idempotency_key:
        ActionKey.objects.create(workspace=workspace, action=action, key=idempotency_key, response={"contact_id": result.id})
    monitor_after_write(workspace, route)
    return result
