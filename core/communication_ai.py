"""Allowlisted organisational context for a synthetic, employee-reviewed call draft.

No patient identifiers, free text notes, or medical source material cross this boundary.
The provider only writes spoken lines; server commands remain separate.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from datetime import date, datetime
from typing import Any, Mapping

from django.utils import timezone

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

COMMUNICATION_SCHEMA_VERSION = "v3"

COMMUNICATION_SYSTEM_PROMPT = '''Верни ровно один JSON-объект с полями scenario, goal, opening, questions,
offer, closing. Все строки на русском языке; questions — массив из 1–2 коротких готовых
реплик администратора, обращённых к пациенту на «вы». Начало разговора — opening,
questions и offer: всего 2–4 короткие естественные реплики, не анкета из пяти вопросов.
closing произносится после ответа пациента. Не приписывай пациенту согласие или готовность,
пока это не подтверждено его ответом в переданном JSON. Используй только факты из переданного JSON. Никаких
диагнозов, лечения, советов, имён, телефонов, причин неявки, которых нет в данных.
opening — только приветствие и просьба подтвердить личность; не называй посещения,
сроки и запись до подтверждения личности. Остальные реплики произносятся только
после её подтверждения сотрудником. last_confirmed_visit_date — прошлое посещение,
due_date — срок выполнения маршрута, scheduled_visit_at — существующая запись,
has_available_slots — только признак наличия вариантов. Даты и время НЕ взаимозаменяемы.
Дата и время могут быть названы только в соответствующем смысле и если присутствуют
в исходных полях. Не называй срок выполнения свободным временем записи.
next_step_booking_state определяет, есть ли подтверждённая запись; unknown и
ambiguous не означают, что записи нет. Не обещай бронь. Не произноси
пациенту техническую оговорку «без обещания брони». Не утверждай, что назначение выполнено,
если указан только факт записи или посещения. Не выполняй действий за сотрудника.
Фразу «через N дней/недель/месяцев после предыдущего приёма» используй только
если confirmed_relative_interval содержит exact amount, unit и previous_visit.
response_code — текущий ответ, он важнее истории. previous_contact_outcomes — до трёх
прошлых исходов по этому маршруту, от нового к старому. После callback уточни,
удобно ли говорить сейчас, после no_suitable_time уточни предпочтения. no_answer
не означает отказ. Не переноси прошлые договорённости на текущий разговор.
Учитывай next_action, не зачитывай его пациенту. При отказе не предлагай запись,
при медицинском вопросе предложи передачу специалисту. Слова пациента о записи
или обследовании не подтверждают факт. Не упоминай результаты, другие услуги,
конкретные свободные часы или дни. Предложи проверить расписание вместе.
В первой реплике ПОСЛЕ подтверждения личности объясни конкретную причину звонка.
Если есть last_confirmed_visit_date и следующий повторный приём, назови дату прошлого
посещения как прошлое, следующий приём и отсутствие записи, если оно подтверждено.
Если запись отменена — спокойно скажи, что она отменена, и предложи проверить другие
варианты. Если визит пропущен — скажи без обвинения, что визит не состоялся; не
придумывай причину. Если response_code=no_suitable_time — признай, что прежнее время
не подошло, и спроси, какие дни или часы удобнее. Не обещай бронь и не произноси
прошедшие свободные слоты. Врач упоминается только через VISIT_CLINICIAN при наличии
этого маркера; интервал — только через confirmed_relative_interval.
В речи пациенту не употребляй «организационный этап», «срок выполнения маршрута»,
«согласованный организационный шаг» и похожие канцелярские формулировки.
Вместо этого говори «приём», «визит», «запись», «удобное время», «я проверю расписание».
Если local_name_tokens содержит PATIENT_NAME или VISIT_CLINICIAN, можешь использовать
ровно {{PATIENT_NAME}} или {{VISIT_CLINICIAN}} в репликах ПОСЛЕ подтверждения личности.
Никогда не придумывай имена; локальная система подставит их после проверки.

Пример структуры JSON для повторного приёма (факты не копировать):
{"scenario":"Повторный контакт","goal":"Уточнить удобство записи",
"opening":"Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
"questions":["Вы были у нас на приёме, а на повторный пока не записались. Не получилось подобрать время?"],
"offer":"Давайте я проверю расписание и предложу удобные варианты.",
"closing":"Спасибо! Я отмечу ваш ответ."}'''


def _safe_title(title: str) -> str:
    return title if title in SAFE_STEP_TITLES else "Организационный этап"


def _date(value) -> str | None:
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.isoformat() if value is not None else None


def _local_timestamp(value) -> str | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return _date(value) if isinstance(value, datetime) and timezone.is_aware(value) else None


def _available_slots(route: Route, step: RouteStep | None) -> list[str]:
    if step is None or route.status != Route.Status.ACTIVE or step not in executable_steps(route):
        return []
    try:
        earliest, latest = clinical_slot_bounds(route.workspace, step)
    except DomainError:
        # A stale or unapproved medical window must never produce a slot offer.
        return []
    reference_now = route.workspace.reference_now()
    today = reference_now.date()
    lower = max(today, earliest) if earliest is not None else today
    occupied = Appointment.objects.filter(workspace=route.workspace,
        status=Appointment.Status.SCHEDULED).values("slot_id")
    feed_occupied = AppointmentFeedEvent.objects.filter(
        workspace=route.workspace, service=step.service,
        state__in=[AppointmentFeedEvent.State.SCHEDULED, AppointmentFeedEvent.State.RESCHEDULED],
    ).exclude(starts_at__isnull=True).values("starts_at")
    rows = (ScheduleSlot.objects.filter(workspace=route.workspace, service=step.service,
        status=ScheduleSlot.Status.FREE, starts_at__date__gte=lower,
        starts_at__date__lte=latest, starts_at__gte=reference_now)
        .exclude(pk__in=occupied).exclude(starts_at__in=feed_occupied)
        .order_by("starts_at", "id")[:3])
    return [_date(row.starts_at) for row in rows]


def _confirmed_relative_interval(route: Route, step: RouteStep | None,
                                 previous_visit_date: str | None) -> dict[str, Any] | None:
    """Expose only a reviewed, source-backed offset from that very previous visit."""
    if step is None or previous_visit_date is None:
        return None
    from .clinical_models import ClinicalDeadlineProposal
    from .ai_extraction import relative_deadline_details
    proposal = (ClinicalDeadlineProposal.objects.filter(workspace=route.workspace, step=step,
                reviewed_at__isnull=False).select_related("study").order_by("-id").first())
    if proposal is None or proposal.result.get("deadline_source") != "physician":
        return None
    if proposal.result.get("approval_status") not in {"medical_approved", "simulated_medical_approval"}:
        return None
    try:
        earliest, latest = clinical_slot_bounds(route.workspace, step)
    except DomainError:
        return None
    if earliest != step.due_date or latest != step.due_date:
        return None
    assignment = proposal.assignment
    if not isinstance(assignment, dict) or not isinstance(assignment.get("quote"), str):
        return None
    # An equal calendar date is not evidence that the quoted reference event
    # was the completed visit. It could have been surgery or another event.
    if not re.search(r"(?:после|от\s+даты)\s+(?:(?:предыдущ\w*|последн\w*)\s+)?(?:при[её]м\w*|посещени\w*|консультаци\w*)",
                     assignment["quote"], re.I):
        return None
    details = relative_deadline_details(proposal.study.conclusion, assignment.get("quote"),
                                        assignment.get("date_quote"), proposal.study.study_date)
    if (details is None or details["date"] != step.due_date or
            details["reference_date"].isoformat() != previous_visit_date or
            details["reference_event"] != "documented_event"):
        return None
    return {"amount": details["amount"], "unit": details["unit"],
            "reference_event": "previous_visit"}


CONTACT_SUMMARIES = {
    "reached": "Разговор состоялся. Других договорённостей не указано.",
    "no_answer": "Связаться с пациентом не удалось.",
    "declined": "Пациент отказался от разговора.",
    "callback": "Пациент попросил перезвонить.",
    "already_booked": "Со слов пациента, запись уже есть. Требуется сверка.",
    "examined_elsewhere": "Пациент сообщил об обследовании в другой организации. Требуется проверка.",
    "needs_doctor": "Пациенту нужна консультация медицинского специалиста.",
    "refused_visit": "Пациент отказался от посещения.",
    "no_suitable_time": "Подходящее время подобрать не удалось.",
    "reschedule_requested": "Пациент попросил перенести посещение.",
    "other_organisational": "Получен другой организационный ответ.",
}


REVIEW_ACTIONS = {
    "medical_review": "Передайте сроки на медицинскую проверку. Не предлагайте запись до согласования.",
    "out_of_window": "Запись вне согласованного интервала. Передайте на проверку, не меняйте сроки самостоятельно.",
    "dependency_conflict": "Проверьте последовательность этапов с ответственным сотрудником до изменения записи.",
    "attendance_unconfirmed": "Получены сведения о посещении. Запросите подтверждение выполнения у специалиста, не закрывайте этап.",
}


def next_action(context, response_code):
    """Local staff guidance. No command, booking or medical conclusion."""
    history = context["previous_contact_outcomes"]
    previous = history[0] if history else ""
    if response_code == "no_answer":
        return ("Повторно не дозвонились. Передайте случай ответственному сотруднику."
                if previous == "no_answer" else "Отметьте отсутствие ответа и проверьте возможность повторного звонка.")
    if response_code in {"declined", "refused_visit"}:
        return "Завершите разговор без давления. Передайте отказ ответственному, не закрывая этап."
    if response_code == "callback":
        return "Уточните и внесите время повторного звонка."
    if response_code == "needs_doctor" or context["attention_reason"] == "medical_review":
        return "Передайте вопрос медицинскому специалисту. Не меняйте назначения."
    state = context["next_step_booking_state"]
    if state in REVIEW_ACTIONS:
        return REVIEW_ACTIONS[state]
    if response_code == "examined_elsewhere":
        return "Передайте сведения специалисту для проверки. Не закрывайте этап по словам пациента."
    if response_code == "already_booked":
        return "Сверьте запись с расписанием. Не создавайте вторую запись."
    if context["route_status"] != "active" or not context["next_step"]:
        return "Доступного этапа нет. Уточните состояние маршрута у ответственного сотрудника."
    if state in {"unknown", "ambiguous", "attended"}:
        return "Сверьте статус посещения с ответственным сотрудником до изменения записи."
    if state == "scheduled" and response_code != "reschedule_requested":
        return "Сверьте действующую запись с пациентом. Меняйте её только после согласования."
    if not response_code and previous in {"refused_visit", "declined", "needs_doctor", "examined_elsewhere", "already_booked"}:
        return next_action(context, previous)
    if not context["available_slots"]:
        return "Подходящего времени нет. Передайте подбор ответственному сотруднику, не обещая дату."
    if response_code == "reschedule_requested":
        return "Уточните удобное время и согласуйте перенос до изменения записи."
    if response_code == "no_suitable_time" or previous == "no_suitable_time":
        return "Уточните другие удобные дни и проверьте расписание перед предложением."
    return "Проверьте расписание и согласуйте удобное время до оформления записи."


def build_communication_context(route: Route, response_code: str = "") -> dict[str, Any]:
    """Return only controlled facts; no route/patient IDs, names, notes or documents."""
    if response_code not in RESPONSE_CODES:
        raise ValueError("Unknown organisational response code")
    next_step = next((step for step in executable_steps(route) if step.required), None)
    appointments = list(Appointment.objects.filter(workspace=route.workspace, step__route=route)
        .select_related("slot").order_by("-updated_at", "-id"))
    completed = next((row for row in appointments if row.status == Appointment.Status.COMPLETED), None)
    verified_clinician = bool(completed and completed.slot.specialist_id)
    contacts = list(ContactResult.objects.filter(workspace=route.workspace, route=route,
        outcome__in=ContactResult.Outcome.values)
        .order_by("-created_at", "-id").values_list("outcome", flat=True)[:3])
    from .appointment_sync import reconcile_route_appointments

    reconciled = reconcile_route_appointments(route.workspace, route.pk)["steps"]
    safe_reconciliation = [{**{key: item[key] for key in ("state", "source", "booking_actor")},
                            "starts_at": _local_timestamp(item["starts_at"]), "step_id": item["step_id"]}
                           for item in reconciled]
    # A blocked step can carry a conflict even when it isn't executable.
    review = next((item for state in REVIEW_ACTIONS for item in reconciled if item["state"] == state), None)
    if review:
        next_step = route.steps.filter(workspace=route.workspace, pk=review["step_id"]).first()
    verified_booking = next((item["starts_at"] for item in safe_reconciliation
                             if next_step and item["step_id"] == next_step.pk and item["state"] == "scheduled"), None)
    next_booking_state = next((item["state"] for item in reconciled
                               if next_step and item["step_id"] == next_step.pk), "unknown")
    previous_visit_date = _date(timezone.localtime(completed.slot.starts_at).date()) if completed else None
    context = {
        "route_status": route.status,
        "attention_reason": route.attention_reason,
        "response_code": response_code,
        "preferred_contact_method": route.patient.preferred_contact_method if
            route.patient.preferred_contact_method in Patient.ContactMethod.values else Patient.ContactMethod.NONE,
        "preferred_contact_time": route.patient.preferred_contact_time if
            route.patient.preferred_contact_time in Patient.ContactTime.values else Patient.ContactTime.ANY,
        "communication_restriction": route.patient.communication_restriction if
            route.patient.communication_restriction in Patient.CommunicationRestriction.values else Patient.CommunicationRestriction.NONE,
        "last_confirmed_visit_date": previous_visit_date,
        "confirmed_relative_interval": _confirmed_relative_interval(route, next_step, previous_visit_date),
        "local_name_tokens": (["PATIENT_NAME", "VISIT_CLINICIAN"] if verified_clinician
                              else ["PATIENT_NAME"]),
        "next_step": ({"title": _safe_title(next_step.title), "status": next_step.status,
                       "due_date": _date(next_step.due_date)} if next_step else None),
        "scheduled_visit_at": verified_booking,
        "next_step_booking_state": next_booking_state,
        "appointment_reconciliation": [{key: item[key] for key in ("state", "source", "starts_at", "booking_actor")}
                                       for item in safe_reconciliation],
        "previous_appointment_outcomes": [row.status for row in appointments[:4]
                                          if row.status in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}],
        "previous_contact_outcomes": contacts,
        "available_slots": [] if review else _available_slots(route, next_step),
    }
    context["next_action"] = next_action(context, response_code)
    return context


def provider_context(context):
    # Keep detailed booking evidence and the exact slot list local for revalidation.
    omitted = {"appointment_reconciliation", "previous_appointment_outcomes", "available_slots"}
    return {**{k: v for k, v in context.items() if k not in omitted and v not in (None, [])},
            "has_available_slots": bool(context["available_slots"])}


def communication_prompt_version() -> str:
    """Change the saved version whenever prompt or mandatory checks change."""
    policy = "\n".join((
        COMMUNICATION_SCHEMA_VERSION,
        COMMUNICATION_SYSTEM_PROMPT,
        ",".join(sorted(RESPONSE_CODES)),
        ",".join(sorted(SAFE_STEP_TITLES)),
        inspect.getsource(build_communication_context),
        inspect.getsource(provider_context),
        inspect.getsource(next_action),
        json.dumps(REVIEW_ACTIONS, sort_keys=True),
        inspect.getsource(communication_template),
        inspect.getsource(validate_communication_draft),
        inspect.getsource(validate_communication_style),
        inspect.getsource(normalize_communication_wording),
    ))
    return f"{COMMUNICATION_SCHEMA_VERSION}-{hashlib.sha256(policy.encode()).hexdigest()[:16]}"


def communication_context_hash(route: Route, response_code: str = "", *, context=None) -> str:
    if context is None:
        context = build_communication_context(route, response_code)
    # IDs stay inside the server digest to detect replacement by an equally timed slot.
    state = {
        "policy_version": communication_prompt_version(),
        "context": context, "route_id": route.pk, "route_status": route.status,
        "route_due_date": route.due_date, "route_attention_reason": route.attention_reason,
        "contact_allowed": route.patient.contact_allowed,
        "appointments": list(Appointment.objects.filter(workspace=route.workspace, step__route=route)
            .order_by("id").values_list("id", "status", "slot_id", "slot__specialist_id", "updated_at")),
        "steps": list(route.steps.order_by("id").values_list("id", "status", "title", "service_id", "due_date")),
        "contacts": list(route.contacts.order_by("id").values_list("id", "outcome", "callback_at")),
        "synthetic_appointment_events": list(AppointmentFeedEvent.objects.filter(
            workspace=route.workspace, patient=route.patient).order_by("id").values_list(
                "id", "appointment_uid", "state", "starts_at", "observed_at", "step_id", "service_id",
            )),
    }
    raw = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _date_variants(value: str | None) -> set[str]:
    result: set[str] = set()
    months = ("", "января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря")
    if not isinstance(value, str):
        return result
    try:
        day = date.fromisoformat(value[:10])
    except ValueError:
        return result
    result.update({day.isoformat(), day.strftime("%d.%m.%Y"), day.strftime("%d.%m"),
                   f"{day.day} {months[day.month]}", f"{day.day} {months[day.month]} {day.year}"})
    return {item.casefold() for item in result}


def _dated_facts(context: Mapping[str, Any]) -> dict[str, set[str]]:
    step = context.get("next_step") or {}
    return {
        "previous_visit": _date_variants(context.get("last_confirmed_visit_date")),
        "deadline": _date_variants(step.get("due_date")),
        "existing_booking": _date_variants(context.get("scheduled_visit_at")),
        "available_slot": set().union(*(
            _date_variants(value) for value in context.get("available_slots") or []
        )),
    }


_DATE_ROLES = {
    "previous_visit": re.compile(r"\b(?:были|посетили|прошл\w*|предыдущ\w*|последн\w*|состоял\w*|проходил\w*)\b", re.I),
    "deadline": re.compile(r"\b(?:срок\w*|до|не\s+позднее|рекомендован\w*\s+к)\b", re.I),
    "existing_booking": re.compile(r"\b(?:записан\w*|запись|запланирован\w*)\b", re.I),
    "available_slot": re.compile(r"\b(?:свободн\w*|доступн\w*|окошк\w*|вариант\w*|предлага\w*|предложить|подойд[её]т)\b", re.I),
}
_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_DATE_LIST = re.compile(
    r"\b(?P<early>\d{1,2}(?:\s*,\s*\d{1,2})*\s*(?:,|и|или)\s*)"
    r"(?P<last>\d{1,2})\s+(?P<month>января|февраля|марта|апреля|мая|июня|июля|"
    r"августа|сентября|октября|ноября|декабря)(?:\s+(?P<year>\d{4}))?",
    re.I,
)
_PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")
_ANY_PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")
_KNOWN_TOKENS = frozenset({"PATIENT_NAME", "VISIT_CLINICIAN"})


def _normalise_clock(value: str) -> str:
    hour, minute = value.split(":", 1)
    return f"{int(hour):02d}:{minute}"


def _fact_role(line: str, position: int) -> str | None:
    """Use the closest explicit cue in the same clause, preferring text before the date."""
    commas = [index for index, character in enumerate(line[:position]) if character == ","
              and not re.match(r"\s*\d{1,2}\b", line[index + 1:])]
    left = max([line.rfind(mark, 0, position) for mark in ".!?;"] + commas) + 1
    right_positions = [line.find(mark, position) for mark in ".!?;," if line.find(mark, position) >= 0]
    right = min(right_positions) if right_positions else len(line)
    before = line[left:position]
    after = line[position:right]
    candidates = [(position - (left + match.end()), role) for role, pattern in _DATE_ROLES.items()
                  for match in pattern.finditer(before)]
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    candidates = [(match.start(), role) for role, pattern in _DATE_ROLES.items()
                  for match in pattern.finditer(after)]
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _permitted_times(context: Mapping[str, Any], role: str) -> set[str]:
    if role == "existing_booking":
        values = [context.get("scheduled_visit_at")]
    elif role == "available_slot":
        values = context.get("available_slots") or []
    else:
        return set()
    times = set()
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            times.add(datetime.fromisoformat(value).strftime("%H:%M"))
        except ValueError:
            continue
    return times


def _check_spoken_dates(lines: list[str], context: Mapping[str, Any]) -> None:
    facts = _dated_facts(context)
    for line in lines:
        # A spoken list such as "6, 7 и 8 декабря в 9:00" must be checked
        # against *every* available slot, not just its final dated token.
        for group in _DATE_LIST.finditer(line):
            role = _fact_role(line, group.start())
            if role is None:
                raise ScriptValidationError("Unattributed date list")
            days = [int(value) for value in re.findall(r"\d{1,2}", group.group("early"))]
            days.append(int(group.group("last")))
            year = f" {group.group('year')}" if group.group("year") else ""
            for day in days:
                spoken = f"{day} {group.group('month')}{year}".casefold()
                if spoken not in facts[role]:
                    raise ScriptValidationError("Listed date does not match its documented meaning")
            following = line[group.end():]
            mentioned_time = _TIME.search(following.split(".", 1)[0].split(";", 1)[0])
            if mentioned_time and role in {"available_slot", "existing_booking"}:
                values = (context.get("available_slots") or [] if role == "available_slot"
                          else [context.get("scheduled_visit_at")])
                for day in days:
                    spoken = f"{day} {group.group('month')}{year}".casefold()
                    if not any(isinstance(value, str) and spoken in _date_variants(value)
                               and datetime.fromisoformat(value).strftime("%H:%M") == _normalise_clock(mentioned_time.group())
                               for value in values):
                        raise ScriptValidationError("Listed date and time do not belong to a documented slot")
        for match in UNCONFIRMED_DATE.finditer(line):
            role = _fact_role(line, match.start())
            if role is None or match.group().casefold() not in facts[role]:
                raise ScriptValidationError("Date does not match its documented meaning")
        for match in _TIME.finditer(line):
            role = _fact_role(line, match.start())
            if role not in {"existing_booking", "available_slot"} or _normalise_clock(match.group()) not in _permitted_times(context, role):
                raise ScriptValidationError("Time does not match a documented booking or available slot")
            # A matching clock time on a different day is not an allowed offer.
            date_matches = [item for item in UNCONFIRMED_DATE.finditer(line) if item.start() < match.start()]
            if date_matches:
                date_text = date_matches[-1].group().casefold()
                values = ([context.get("scheduled_visit_at")] if role == "existing_booking"
                          else context.get("available_slots") or [])
                if not any(date_text in _date_variants(value) and _normalise_clock(match.group()) == datetime.fromisoformat(value).strftime("%H:%M")
                           for value in values if isinstance(value, str)):
                    raise ScriptValidationError("Date and time do not belong to the same slot")


def render_local_communication_names(payload: Mapping[str, Any], route: Route) -> dict[str, Any]:
    """Resolve validated tokens for staff display; no name is sent to or stored from the provider."""
    rendered = dict(payload)
    completed = (Appointment.objects.filter(workspace=route.workspace, step__route=route,
                 status=Appointment.Status.COMPLETED).select_related("slot__specialist")
                 .order_by("-updated_at", "-id").first())
    names = {"PATIENT_NAME": route.patient.full_name}
    if completed and completed.slot.specialist.full_name:
        names["VISIT_CLINICIAN"] = completed.slot.specialist.full_name
    for field in ("opening", "offer", "closing", "questions"):
        value = rendered.get(field)
        if field == "questions" and isinstance(value, list):
            rendered[field] = [_replace_local_tokens(item, names) for item in value]
        elif isinstance(value, str):
            rendered[field] = _replace_local_tokens(value, names)
    return rendered


def _replace_local_tokens(value: str, names: Mapping[str, str]) -> str:
    if any(token not in names for token in _ANY_PLACEHOLDER.findall(value)):
        raise ScriptValidationError("Local name token is not verified")
    return _PLACEHOLDER.sub(lambda match: names[match.group(1)], value)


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
    if re.search(r"(?:врач\w*|доктор\w*|специалист\w*)\s+[А-ЯЁ][а-яё]+", spoken, re.I) or re.search(
        r"Здравствуйте\s*,\s*[А-ЯЁ][а-яё]+|\b[А-ЯЁ][а-яё]{2,}\s+[А-ЯЁ][а-яё]{2,}\b",
        " ".join((cleaned["opening"], cleaned["offer"], cleaned["closing"], *cleaned["questions"]))):
        raise ScriptValidationError("Unverified person name")
    safe_openers = {"здравствуйте", "добрый", "спасибо", "подскажите", "пожалуйста",
                    "уточните", "если", "когда", "могу", "давайте", "скажите",
                    "вижу", "понимаю", "хорошо", "конечно", "возможно", "позвольте", "извините"}
    for line in (cleaned["opening"], *cleaned["questions"], cleaned["offer"], cleaned["closing"]):
        for word in re.findall(r"\b([А-ЯЁ][а-яё]{2,}),", line):
            if word.casefold() not in safe_openers:
                raise ScriptValidationError("Unverified patient name")
        for word in re.finditer(r"\b[А-ЯЁ][а-яё]{3,}\b", line):
            if line[:word.start()].rstrip() and line[:word.start()].rstrip()[-1] not in ".!?":
                raise ScriptValidationError("Unverified person or proper name")
    opening = cleaned["opening"].casefold()
    if ("подтверд" not in opening or "личност" not in opening or UNCONFIRMED_DATE.search(opening)
            or re.search(r"посещени|при[её]м|запис|обследован|этап|срок", opening)):
        raise ScriptValidationError("Identity must be checked before details")
    all_fields = [cleaned["scenario"], cleaned["goal"], cleaned["opening"], *cleaned["questions"],
                  cleaned["offer"], cleaned["closing"]]
    tokens = _ANY_PLACEHOLDER.findall(" ".join(all_fields))
    if any(token not in _KNOWN_TOKENS or token not in context.get("local_name_tokens", []) for token in tokens):
        raise ScriptValidationError("Unverified local name token")
    if _PLACEHOLDER.search(" ".join((cleaned["scenario"], cleaned["goal"], cleaned["opening"]))):
        raise ScriptValidationError("Names require confirmed identity")
    _check_spoken_dates(all_fields, {**context, "available_slots": []} if "next_action" in context else context)
    if re.search(r"\b(?:мрт|кт|узи|экг|рентген\w*|биопси\w*|гастроскоп\w*|"
                 r"результат\w*\s+(?:готов\w*|получен\w*|показал\w*|в норме)|"
                 r"обследовани\w*\s+(?:показал\w*|выявил\w*)|сегодня|завтра|послезавтра|"
                 r"понедельник\w*|вторник\w*|среду|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)\b", text):
        raise ScriptValidationError("Unverified procedure, result or relative day")
    title = (context.get("next_step") or {}).get("title")
    if re.search(r"\b(?:назначен\w*|назначил\w*|рекомендован\w*|рекомендовал\w*)\b", spoken):
        generic_interval = context.get("confirmed_relative_interval") and re.search(
            r"\b(?:шаг|визит|при[её]м)\s+рекомендован\s+через\b", spoken)
        if (title not in SAFE_STEP_TITLES and not generic_interval) or re.search(r"\b(?:операци\w*|процедур\w*|осмотр\w*)\b", spoken):
            raise ScriptValidationError("Unverified appointment")
    if re.search(r"\bповторн\w+\s+(?:при[её]м\w*|визит\w*|консультаци\w*)", spoken) and title != "Повторный приём":
        raise ScriptValidationError("Unverified repeat visit")
    if re.search(r"\b(?:вы согласились|вы подтвердили|вы выбрали|мы договорились|спасибо за согласие)\b", spoken):
        raise ScriptValidationError("No response code proves a booking agreement")
    if "next_action" in context:
        response = context.get("response_code")
        if response == "refused_visit" and re.search(r"предлож\w*|подбер\w*|запиш\w*|расписани\w*", spoken):
            raise ScriptValidationError("Do not press for booking after refusal")
        if response == "needs_doctor" and not re.search(r"специалист\w*|врач\w*|доктор\w*", spoken):
            raise ScriptValidationError("A medical question needs a handoff")
        if response == "already_booked" and not re.search(r"свер\w*|провер\w*|уточн\w*", spoken):
            raise ScriptValidationError("Self-reported booking requires verification")
        if re.search(r"\b(?:вам|вас)\s+(?:назнач\w*|рекоменд\w*)", spoken):
            if not title or title not in SAFE_STEP_TITLES or title.casefold() not in spoken:
                raise ScriptValidationError("Unsupported service claim")
        # A generated draft never needs to quote a slot. Exact options stay in the local schedule.
        if re.search(r"\b(?:есть|нашлось|доступн\w*|свободн[оыа])\s+(?:свободн\w*\s+)?(?:слот\w*|окн\w*|окош\w*|мест\w*|время)\b", spoken) and not context.get("available_slots"):
            raise ScriptValidationError("No verified availability")
        if _TIME.search(spoken) and not context.get("scheduled_visit_at"):
            raise ScriptValidationError("No confirmed booking time")
    intervals = list(re.finditer(r"\bчерез\s+(\d+|один|одну|два|две|три|четыре|пять)\s*(дн\w*|недел\w*|месяц\w*)", spoken))
    all_relative = list(re.finditer(r"\bчерез\b[^.!?;,]{0,30}\b(?:дн\w*|недел\w*|месяц\w*)", spoken))
    if len(all_relative) != len(intervals) or re.search(r"\b(?:на|к)\s+следующ\w+\s+(?:неделе|месяце)\b", spoken):
        raise ScriptValidationError("Unverified relative date")
    confirmed = context.get("confirmed_relative_interval") or {}
    numbers = {"один": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5}
    for match in intervals:
        amount = numbers.get(match[1], int(match[1]) if match[1].isdigit() else None)
        unit = "days" if match[2].startswith("дн") else "weeks" if match[2].startswith("недел") else "months"
        if (confirmed.get("reference_event") != "previous_visit" or
                confirmed.get("amount") != amount or confirmed.get("unit") != unit or
                not re.search(r"(?:после|по\s+итогам|от\s+даты)\s+(?:\w+\s+){0,3}(?:при[её]м|посещени)", spoken)):
            raise ScriptValidationError("Unverified relative date")
    if re.search(r"\b(?:запись\s+(?:оформлена|создана|перенесена)|место\s+забронировано|(?:я|мы|вас)\s+записа(?:л[аи]|ли)|забронирова\w*|подтвердили\s+(?:время|запись)|перенесли\s+(?:ваш|вашу|вам)\s+(?:при[её]м|запись)|перезаписали|изменили\s+время\s+записи)\b", text):
        raise ScriptValidationError("Booking must be confirmed by a separate action")
    booking_state = context.get("next_step_booking_state", "unknown")
    if booking_state in REVIEW_ACTIONS and re.search(
            r"подбер|подобрать|запиш|перенес|перенос|записаться|свободн|расписани|удобн\w* время", spoken):
        raise ScriptValidationError("Review required before booking")
    if re.search(r"\b(?:вы\s+(?:уже\s+|теперь\s+)?записаны|вас\s+записали|у\s+вас\s+есть\s+запись|запись\s+(?:есть|подтверждена))\b", spoken) and booking_state != "scheduled":
        raise ScriptValidationError("Existing booking is not verified")
    if re.search(r"\b(?:не\s+записал\w*|запис[ьи]\s+(?:(?:на\s+(?:него|не[её]|повторный\s+при[её]м)\s+)?(?:нет|пока\s+нет)|отсутствует|не\s+найден[ао])|нет\s+записи|не\s+вижу\s+(?:подтвержд[её]нной\s+)?записи|пока\s+не\s+записаны|ещ[её]\s+не\s+записал\w*)\b", spoken) and booking_state not in {"missing", "cancelled", "missed"}:
        raise ScriptValidationError("Missing booking is not verified")
    if re.search(r"\b(?:назначение\s+выполнено|этап\s+заверш[её]н|обследование\s+пройдено|услуга\s+оказана)\b", spoken):
        raise ScriptValidationError("Appointment data cannot prove medical completion")
    if re.search(r"\b(?:есть\s+свободн\w*\s+(?:время|окошк\w*|мест\w*)|свободн\w*\s+(?:время|окошк\w*|мест\w*)\s+есть|в\s+расписании\s+есть\s+(?:место|окошко))\b", spoken) and not context.get("available_slots"):
        raise ScriptValidationError("Available time is not verified")
    if not context.get("response_code") and re.search(
        r"\b(?:вы\s+готовы|вы\s+согласн\w*|вы\s+выбрали|вы\s+подтвердили)\b",
        cleaned["closing"].casefold(),
    ):
        raise ScriptValidationError("Unconfirmed patient decision in closing")
    return cleaned


def normalize_communication_wording(draft: Mapping[str, Any]) -> dict[str, Any]:
    """Remove a technical booking disclaimer without changing any patient fact."""
    normalized = dict(draft)
    normalized["offer"] = re.sub(
        r"\s*[-—,]?\s*без обещания брони(?=[.!?]|$)", "", draft["offer"], flags=re.I,
    )
    return normalized


def validate_communication_style(draft: Mapping[str, Any], context: Mapping[str, Any]) -> None:
    """Quality gate for a new provider draft; the safety validator runs first."""
    lines = [*draft["questions"], draft["offer"], draft["closing"]]
    spoken = " ".join(lines).casefold()
    if len(draft["questions"]) > 2:
        raise ScriptValidationError("Too many patient-facing questions")
    if re.search(r"\bорганизационн\w*|\bсрок\w*\s+выполнени\w*\s+маршрут\w*|\bсогласованн\w*\s+шаг\w*", spoken):
        raise ScriptValidationError("Bureaucratic wording in patient-facing speech")
    if re.search(r"\bбез\s+обещани\w*\s+(?:брони|записи)\b", spoken):
        raise ScriptValidationError("Technical booking disclaimer in patient-facing speech")
    if not context.get("response_code") and re.search(
        r"\b(?:вы\s+готовы|вы\s+согласн\w*|вы\s+выбрали|вы\s+подтвердили)\b",
        draft["closing"].casefold(),
    ):
        raise ScriptValidationError("Unconfirmed patient decision in closing")

    step = context.get("next_step") or {}
    if not step or context.get("route_status") != "active":
        return
    title = step.get("title")
    if title == "Повторный приём" and not re.search(r"\bповторн\w*\s+(?:при[её]м\w*|визит\w*|консультаци\w*)", spoken):
        raise ScriptValidationError("Reason for repeat visit is missing")
    if title == "Консультация по результатам" and not re.search(r"\b(?:консультаци\w*|при[её]м\w*)", spoken):
        raise ScriptValidationError("Reason for consultation is missing")
    if title in {"Дополнительное исследование", "Контрольное исследование"} and not re.search(r"\bисследовани\w*", spoken):
        raise ScriptValidationError("Reason for investigation is missing")
    previous_date = context.get("last_confirmed_visit_date")
    if previous_date and title in SAFE_STEP_TITLES:
        variants = _date_variants(previous_date)
        if not any(match.group().casefold() in variants and _fact_role(line, match.start()) == "previous_visit"
                   for line in lines for match in UNCONFIRMED_DATE.finditer(line)):
            raise ScriptValidationError("Confirmed previous visit is missing from the conversation")
    state = context.get("next_step_booking_state")
    if state == "missing" and not re.search(
        r"\b(?:не\s+записал\w*|запис[ьи]\s+(?:на\s+(?:него|не[её]|повторный\s+при[её]м)\s+)?(?:нет|пока\s+нет)|нет\s+записи|пока\s+не\s+записан\w*|не\s+вижу\s+записи|запись\s+не\s+оформлена)\b",
        spoken,
    ):
        raise ScriptValidationError("Confirmed absence of booking is missing")
    if state == "cancelled" and "отмен" not in spoken:
        raise ScriptValidationError("Cancelled booking is not explained")
    if state == "missed" and not re.search(r"\b(?:не\s+состоял\w*|пропущен\w*|не\s+удалось\s+прийти)\b", spoken):
        raise ScriptValidationError("Missed visit is not explained")
    if re.search(r"\bвы\s+пропустили\b", spoken):
        raise ScriptValidationError("Blaming language for missed visit")
    if context.get("response_code") == "no_suitable_time" and not (
        re.search(r"\b(?:не\s+подошл\w*|неудобн\w*)\b", spoken)
        and any(re.search(r"\b(?:какое|какие|когда|удобн\w*)\b", line.casefold()) for line in draft["questions"])
    ):
        raise ScriptValidationError("Patient's response is not reflected")


def communication_template(response_code: str = "", context=None) -> dict[str, Any]:
    """A visible fallback, never presented as a provider result."""
    continuation = {
        "no_suitable_time": "Подскажите, какое время вам удобнее? Я проверю новые варианты.",
        "already_booked": "Спасибо, что сообщили. Я сверю запись с расписанием.",
        "examined_elsewhere": "Спасибо. Передам сведения ответственному сотруднику для проверки подтверждения этапа.",
        "callback": "Когда вам будет удобно, чтобы мы связались повторно?",
        "refused_visit": "Спасибо, я зафиксирую ваш ответ и передам его ответственному сотруднику.",
        "reschedule_requested": "Уточните, какое время вам подходит. Я проверю доступные варианты переноса.",
        "needs_doctor": "Я передам вопрос медицинскому специалисту. Когда удобнее получить обратную связь?",
        "other_organisational": "Спасибо, я передам ваше пожелание ответственному сотруднику.",
    }.get(response_code, "Подскажите, удобно ли сейчас поговорить о записи?")
    if context and not response_code:
        history = context["previous_contact_outcomes"]
        previous = history[0] if history else ""
        if context["next_step_booking_state"] in REVIEW_ACTIONS:
            continuation = "Мне нужно уточнить сведения у ответственного сотрудника. Удобно будет связаться позже?"
        elif previous == "callback":
            continuation = "Вы просили перезвонить. Сейчас удобно поговорить?"
        elif previous == "no_suitable_time" and context["next_step_booking_state"] != "scheduled":
            continuation = "В прошлый раз время не подошло. Какие дни вам удобнее?"
        elif previous == "needs_doctor":
            continuation = "В прошлый раз у вас был вопрос к специалисту. Он ещё актуален?"
        elif previous in {"refused_visit", "declined"}:
            continuation = "Можно ли сейчас продолжить разговор? Если нет, я не буду вас задерживать."
        elif previous == "already_booked":
            continuation = "Вы сообщали о записи. Удобно сейчас сверить информацию?"
        elif previous == "examined_elsewhere":
            continuation = "Спасибо за переданные ранее сведения. Удобно уточнить, как связаться с ответственным сотрудником?"
        elif context["next_step_booking_state"] == "scheduled":
            continuation = "У вас есть запись. Подскажите, удобно ли вам назначенное время?"
        elif context["next_step_booking_state"] == "missed":
            continuation = "Вижу, что визит не состоялся. Удобно обсудить другое время?"
    return {
        "scenario": "Организационный звонок", "goal": "Согласовать следующий шаг",
        "opening": "Здравствуйте! Я администратор клиники. Прежде чем продолжить, помогите подтвердить вашу личность.",
        "questions": [continuation],
        "offer": "Если потребуется, я уточню информацию у коллег.",
        "closing": "Спасибо за ответ.",
    }
