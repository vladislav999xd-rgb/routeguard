"""Allowlisted organisational context for a synthetic, employee-reviewed call draft.

No patient identifiers, free text notes, or medical source material cross this boundary.
The provider only writes spoken lines; server commands remain separate.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any, Mapping

from .exceptions import DomainError
from .ai_assistant import (
    INTERNAL_COORDINATION, PROHIBITED_ASSERTIONS, PROHIBITED_CLINICAL_MARKERS,
    PROHIBITED_FORMAT_MARKERS, ScriptValidationError, UNCONFIRMED_DATE,
)
from .models import Appointment, AppointmentFeedEvent, ContactResult, Patient, Route, RouteStep, ScheduleSlot
from .services import clinical_slot_bounds, executable_steps


RESPONSE_CODES = frozenset({
    "", "no_suitable_time", "already_booked", "examined_elsewhere", "callback",
    "refused_visit", "reschedule_requested", "needs_doctor", "other_organisational",
})
SAFE_STEP_TITLES = frozenset({
    "Консультация по результатам", "Дополнительное исследование",
    "Повторный приём", "Контрольное исследование",
})

COMMUNICATION_SYSTEM_PROMPT = '''Верни ровно один JSON-объект с полями scenario, goal, opening, questions,
offer, closing. Все строки на русском языке; questions — массив из 1–5 готовых реплик
администратора, обращённых к пациенту на «вы». Это индивидуальный живой разговор,
а не подстановка в шаблон. Используй только факты из переданного JSON. Никаких
диагнозов, лечения, советов, имён, телефонов, причин неявки, которых нет в данных.
opening — только приветствие и просьба подтвердить личность; не называй посещения,
сроки и запись до подтверждения личности. Остальные реплики произносятся только
после её подтверждения сотрудником. due_date — срок выполнения маршрута, не
свободное время записи. Даты и время можно упоминать лишь если они присутствуют
в исходных полях. available_slots — варианты для предложения после повторной
проверки сотрудником, без обещания брони. Не утверждай, что назначение выполнено,
если указан только факт записи или посещения. Не выполняй действий за сотрудника.
response_code — структурированный ответ пациента; предложи безопасное продолжение
и организационный следующий шаг, без медицинских выводов.

Пример структуры (слова не копировать):
{"scenario":"Повторный контакт","goal":"Уточнить удобство записи",
"opening":"Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
"questions":["Подскажите, удобно ли сейчас обсудить следующий организационный шаг?"],
"offer":"Я проверю доступные варианты и предложу вам время для согласования.",
"closing":"Спасибо за ответ. Я зафиксирую согласованное действие."}'''


def _safe_title(title: str) -> str:
    return title if title in SAFE_STEP_TITLES else "Организационный этап"


def _date(value) -> str | None:
    return value.isoformat() if value is not None else None


def _available_slots(route: Route, step: RouteStep | None) -> list[str]:
    if step is None or route.status != Route.Status.ACTIVE or step not in executable_steps(route):
        return []
    try:
        earliest, latest = clinical_slot_bounds(route.workspace, step)
    except DomainError:
        # A stale or unapproved medical window must never produce a slot offer.
        return []
    today = route.workspace.reference_now().date()
    lower = max(today, earliest) if earliest is not None else today
    occupied = Appointment.objects.filter(workspace=route.workspace,
        status=Appointment.Status.SCHEDULED).values("slot_id")
    feed_occupied = AppointmentFeedEvent.objects.filter(
        workspace=route.workspace, service=step.service,
        state__in=[AppointmentFeedEvent.State.SCHEDULED, AppointmentFeedEvent.State.RESCHEDULED],
    ).exclude(starts_at__isnull=True).values("starts_at")
    rows = (ScheduleSlot.objects.filter(workspace=route.workspace, service=step.service,
        status=ScheduleSlot.Status.FREE, starts_at__date__gte=lower,
        starts_at__date__lte=latest).exclude(pk__in=occupied).exclude(starts_at__in=feed_occupied)
        .order_by("starts_at", "id")[:3])
    return [_date(row.starts_at) for row in rows]


def build_communication_context(route: Route, response_code: str = "") -> dict[str, Any]:
    """Return only controlled facts; no route/patient IDs, names, notes or documents."""
    if response_code not in RESPONSE_CODES:
        raise ValueError("Unknown organisational response code")
    steps = list(route.steps.order_by("sequence", "id"))
    next_step = next((step for step in executable_steps(route) if step.required), None)
    if next_step is None:
        next_step = next((step for step in steps if step.required and step.status != RouteStep.Status.COMPLETED), None)
    appointments = list(Appointment.objects.filter(workspace=route.workspace, step__route=route)
        .select_related("slot").order_by("-updated_at", "-id"))
    completed = next((row for row in appointments if row.status == Appointment.Status.COMPLETED), None)
    contacts = list(ContactResult.objects.filter(workspace=route.workspace, route=route)
        .order_by("-created_at", "-id").values_list("outcome", flat=True)[:3])
    from .appointment_sync import reconcile_route_appointments

    reconciled = reconcile_route_appointments(route.workspace, route.pk)["steps"]
    safe_reconciliation = [{key: item[key] for key in ("state", "source", "starts_at", "booking_actor")}
                           for item in reconciled]
    verified_booking = next((item["starts_at"] for item in reconciled
                             if next_step and item["step_id"] == next_step.pk and item["state"] == "scheduled"), None)
    return {
        "route_status": route.status,
        "attention_reason": route.attention_reason,
        "response_code": response_code,
        "preferred_contact_method": route.patient.preferred_contact_method if
            route.patient.preferred_contact_method in Patient.ContactMethod.values else Patient.ContactMethod.NONE,
        "preferred_contact_time": route.patient.preferred_contact_time if
            route.patient.preferred_contact_time in Patient.ContactTime.values else Patient.ContactTime.ANY,
        "communication_restriction": route.patient.communication_restriction if
            route.patient.communication_restriction in Patient.CommunicationRestriction.values else Patient.CommunicationRestriction.NONE,
        "last_confirmed_visit_date": _date(completed.slot.starts_at.date()) if completed else None,
        "next_step": ({"title": _safe_title(next_step.title), "status": next_step.status,
                       "due_date": _date(next_step.due_date)} if next_step else None),
        "scheduled_visit_at": verified_booking,
        "appointment_reconciliation": safe_reconciliation,
        "previous_appointment_outcomes": [row.status for row in appointments[:4]
                                          if row.status in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}],
        "previous_contact_outcomes": contacts,
        "available_slots": _available_slots(route, next_step),
    }


def communication_context_hash(route: Route, response_code: str = "") -> str:
    context = build_communication_context(route, response_code)
    # IDs stay inside the server digest to detect replacement by an equally timed slot.
    state = {
        "context": context, "route_id": route.pk, "route_status": route.status,
        "route_due_date": route.due_date, "route_attention_reason": route.attention_reason,
        "contact_allowed": route.patient.contact_allowed,
        "appointments": list(Appointment.objects.filter(workspace=route.workspace, step__route=route)
            .order_by("id").values_list("id", "status", "slot_id", "updated_at")),
        "steps": list(route.steps.order_by("id").values_list("id", "status", "title", "service_id", "due_date")),
        "contacts": list(route.contacts.order_by("id").values_list("id", "outcome", "callback_at")),
        "synthetic_appointment_events": list(AppointmentFeedEvent.objects.filter(
            workspace=route.workspace, patient=route.patient).order_by("id").values_list(
                "id", "appointment_uid", "state", "starts_at", "observed_at", "step_id", "service_id",
            )),
    }
    raw = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _permitted_dates(context: Mapping[str, Any]) -> set[str]:
    values = [context.get("last_confirmed_visit_date"), context.get("scheduled_visit_at")]
    step = context.get("next_step") or {}
    values.append(step.get("due_date"))
    values.extend(context.get("available_slots") or [])
    result: set[str] = set()
    months = ("", "января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря")
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            day = date.fromisoformat(value[:10])
        except ValueError:
            continue
        result.update({day.isoformat(), day.strftime("%d.%m.%Y"), day.strftime("%d.%m"),
                       f"{day.day} {months[day.month]}", f"{day.day} {months[day.month]} {day.year}"})
    return {item.casefold() for item in result}


def validate_communication_draft(payload: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    fields = {"scenario", "goal", "opening", "offer", "closing", "questions"}
    if not isinstance(payload, Mapping) or set(payload) != fields:
        raise ScriptValidationError("Unexpected script fields")
    cleaned = {}
    for key in fields - {"questions"}:
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 600:
            raise ScriptValidationError("Invalid script field")
        cleaned[key] = value.strip()
    questions = payload.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 5 or any(
        not isinstance(item, str) or not item.strip() or len(item) > 240 for item in questions
    ):
        raise ScriptValidationError("Invalid questions")
    cleaned["questions"] = [item.strip() for item in questions]
    text = " ".join([*(cleaned[key] for key in fields - {"questions"}), *cleaned["questions"]]).casefold()
    spoken = " ".join((cleaned["opening"], cleaned["offer"], cleaned["closing"], *cleaned["questions"])).casefold()
    if any(marker in text for marker in PROHIBITED_CLINICAL_MARKERS + PROHIBITED_FORMAT_MARKERS) or PROHIBITED_ASSERTIONS.search(text):
        raise ScriptValidationError("Unsupported medical or markup content")
    # Reject medical instructions even when they avoid diagnosis/treatment words.
    # The communication assistant may coordinate a visit; it cannot tell the
    # patient to measure or change a health indicator or undergo a test.
    if re.search(r"\b(?:давлени\w*|пульс\w*|температур\w*|сатурац\w*|сахар\w*|кров\w*|анализ\w*|измеря\w*|контролиру\w*|сда[йт]\w*|принима\w*|прекрат\w*|увелич\w*|уменьш\w*)\b", text):
        raise ScriptValidationError("Medical instructions are outside organisational communication")
    if INTERNAL_COORDINATION.search(spoken) or re.search(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\+7|8)[\s()-]*\d[\d\s()-]{8,}", text):
        raise ScriptValidationError("Unsafe identifiers or internal wording")
    if re.search(r"(?:врач|доктор|специалист)\s+[А-ЯЁ][а-яё]+", spoken, re.I) or re.search(
        r"Здравствуйте\s*,\s*[А-ЯЁ][а-яё]+|\b[А-ЯЁ][а-яё]{2,}\s+[А-ЯЁ][а-яё]{2,}\b",
        " ".join((cleaned["opening"], cleaned["offer"], cleaned["closing"], *cleaned["questions"]))):
        raise ScriptValidationError("Unverified person name")
    safe_openers = {"здравствуйте", "добрый", "спасибо", "подскажите", "пожалуйста",
                    "уточните", "если", "когда", "могу", "давайте", "скажите"}
    for line in (cleaned["opening"], *cleaned["questions"], cleaned["offer"], cleaned["closing"]):
        for word in re.findall(r"\b([А-ЯЁ][а-яё]{2,}),", line):
            if word.casefold() not in safe_openers:
                raise ScriptValidationError("Unverified patient name")
    opening = cleaned["opening"].casefold()
    if ("подтверд" not in opening or "личност" not in opening or UNCONFIRMED_DATE.search(opening)
            or re.search(r"посещени|при[её]м|запис|обследован|этап|срок", opening)):
        raise ScriptValidationError("Identity must be checked before details")
    allowed_dates = _permitted_dates(context)
    for match in UNCONFIRMED_DATE.finditer(text):
        if match.group().casefold() not in allowed_dates:
            raise ScriptValidationError("Unverified date")
    if re.search(r"\b(?:завтра|послезавтра|через\s+(?:\d+|один|одну|два|две|три|четыре|пять)\s*(?:дн|недел|месяц))", text):
        raise ScriptValidationError("Unverified relative date")
    if re.search(r"\b(?:вы\s+(?:уже\s+|теперь\s+)?записаны|запись\s+(?:подтверждена|оформлена|создана|перенесена)|место\s+забронировано|(?:я|мы|вас)\s+записа(?:л[аи]|ли)|забронирова\w*|подтвердили\s+(?:время|запись)|перенесли\s+(?:ваш|вашу|вам)\s+(?:при[её]м|запись)|перезаписали|изменили\s+время\s+записи)\b", text):
        raise ScriptValidationError("Booking must be confirmed by a separate action")
    return cleaned


def communication_template(response_code: str = "") -> dict[str, Any]:
    """A visible fallback, never presented as a provider result."""
    continuation = {
        "no_suitable_time": "Подскажите, какое время вам удобнее? Я проверю новые варианты.",
        "already_booked": "Спасибо. Я проверю организационные данные записи; подтверждение выполнения — отдельно.",
        "examined_elsewhere": "Спасибо. Передам сведения ответственному сотруднику для проверки подтверждения этапа.",
        "callback": "Когда вам будет удобно, чтобы мы связались повторно?",
        "refused_visit": "Спасибо, я зафиксирую ваш ответ и передам его ответственному сотруднику.",
        "reschedule_requested": "Уточните, какое время вам подходит. Я проверю доступные варианты переноса.",
        "needs_doctor": "Я передам вопрос медицинскому специалисту. Когда удобнее получить обратную связь?",
        "other_organisational": "Спасибо, я передам ваше пожелание ответственному сотруднику.",
    }.get(response_code, "Подскажите, удобно ли обсудить следующий организационный шаг?")
    return {
        "scenario": "Организационный звонок", "goal": "Согласовать следующий шаг",
        "opening": "Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
        "questions": [continuation],
        "offer": "Я проверю доступные организационные варианты и предложу их для согласования.",
        "closing": "Спасибо за ответ. Я зафиксирую согласованное действие.",
    }
