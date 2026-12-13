"""Explicit, budgeted synthetic-only AI commands. No generation in GET serializers."""
import hashlib
import json
import re
import time
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.db.models import Q

from .ai_assistant import build_provider_context, validate_provider_draft
from .ai_extraction import ExtractionValidationError
from .call_assistant import build_call_assistant
from .exceptions import DomainError
from .llm_client import LLMClient, LLMConfig, LLMError
from dataclasses import replace
from .models import AIBudget, AIGeneration, AIWorkspaceSettings, Membership, Patient, Route, RouteStep, Service, Study, Workspace
from .services import audit


SCRIPT_SYSTEM_PROMPT = '''Return exactly one JSON object with scenario, goal, opening, offer,
closing (strings) and questions (array of strings). This is a ready-to-read Russian
telephone script. opening, questions, offer and closing are the administrator's
spoken lines addressed directly to the patient using «вы». scenario and goal are
short labels for staff; do not put staff instructions in spoken lines. Use only
organizational facts from the supplied synthetic context. Never invent medical
advice, a confirmed booking, an available slot, or a calendar date. A route deadline
is not a free appointment. The administrator checks available times separately.
Do not mention internal statuses or ask the patient to check slots.

Example for a missed visit, without any confirmed new slot:
{"scenario":"Повторный контакт","goal":"Согласовать следующий организационный шаг",
"opening":"Здравствуйте! Я администратор клиники. Удобно сейчас говорить?",
"questions":["Подскажите, вы хотели бы подобрать другое время для посещения?"],
"offer":"Я проверю доступное время и предложу вам варианты для согласования.",
"closing":"Спасибо за ответ. После проверки времени мы свяжемся с вами."}

Example when the patient did not answer earlier:
{"scenario":"Повторный звонок","goal":"Уточнить удобство связи",
"opening":"Здравствуйте! Я администратор клиники. Удобно сейчас поговорить?",
"questions":["Когда вам удобнее обсудить следующий организационный шаг?"],
"offer":"Я передам ваше пожелание сотруднику и мы уточним доступное время.",
"closing":"Спасибо. Мы свяжемся с вами после проверки вариантов."}'''


def authorize(workspace, user, *, allow_expired=False):
    if not user.is_authenticated or not user.is_staff or workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("ИИ доступен только авторизованному демонстратору на синтетических данных.", status_code=403)
    if not Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.ADMIN).exists():
        raise DomainError("Требуется роль администратора демонстрации.", status_code=403)
    if not allow_expired and workspace.expires_at and workspace.expires_at <= timezone.now():
        raise DomainError("Срок демонстрационного пространства истёк.", code="workspace_expired", status_code=403)


def _day_name(day=None):
    return "day:" + (day or timezone.localdate()).isoformat()


def _locked_budgets(day=None):
    names = ["project", _day_name(day)]
    for name in sorted(names):
        AIBudget.objects.get_or_create(name=name)
    rows = {r.name: r for r in AIBudget.objects.select_for_update().filter(name__in=names).order_by("name")}
    return rows["project"], rows[names[1]]


def _price(tokens, name):
    value = getattr(settings, name, getattr(settings, "AI_TOKEN_PRICE_PER_MILLION", "0"))
    return Decimal(tokens) * Decimal(str(value)) / Decimal(1000000)


def usage_cost(input_tokens, output_tokens, additional_tokens=0):
    return (_price(input_tokens, "AI_INPUT_PRICE_PER_MILLION")
            + _price(output_tokens, "AI_OUTPUT_PRICE_PER_MILLION")
            + _price(additional_tokens, "AI_ADDITIONAL_PRICE_PER_MILLION"))


def extraction_source_hash(study):
    context = {"source_text": study.conclusion, "services": dict(Service.objects.filter(workspace=study.workspace).values_list("id", "name")), "reference_date": study.study_date.isoformat()}
    return hashlib.sha256(json.dumps(context, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def clinical_rule_vocabulary(workspace, source_text):
    """Expose relevant reviewed rule fields as questions, never as source facts."""
    from .clinical_deadlines import validate_rule
    from .clinical_models import ClinicalDeadlineRule

    codes = set(re.findall(r"(?<![A-Z0-9])([A-Z][0-9]{2}(?:\.[0-9A-Z]{1,4})?)(?![A-Z0-9])", source_text.upper()))
    allowed = {"primary_diagnosis", "comorbid_diagnoses", "icd_codes", "age_category", "stage",
               "therapy_changes", "medical_events", "assignment_conditions", "emergency"}
    dynamic = re.compile(r"(?:event|condition):[\w-]{1,60}\Z")
    requirements = []
    if not codes:
        return requirements
    rules = ClinicalDeadlineRule.objects.filter(workspace=workspace, expert_verified=True,
        guideline__full_section=True, guideline__current=True, guideline__expert_verified=True).select_related("guideline").order_by("pk")
    for rule in rules:
        if not codes.intersection(rule.diagnosis_codes):
            continue
        try:
            validate_rule(rule)
        except DomainError:
            continue
        fields = [(rule.reference_event, "reference_event", None)]
        fields += [(key, "required_information", None) for key in rule.required_information]
        fields += [(key, "condition", value) for key, value in rule.conditions.items()]
        fields += [(key, "exclusion", value) for key, value in rule.exclusions.items()]
        for field_id, role, expected in fields:
            if field_id not in allowed and not dynamic.fullmatch(field_id):
                continue
            item = {"rule_id": rule.identifier, "field_id": field_id, "role": role}
            if expected is not None:
                item["expected_value"] = expected
            requirements.append(item)
    return requirements


def clinical_routing_clearance(workspace, study, assignment):
    """Require sourced routine evidence before an AI assignment enters a route."""
    from .clinical_deadlines import approved_deadline_for_assignment, checksum, validate_context
    from .clinical_models import ClinicalDeadlineProposal

    source_hash = checksum(study.conclusion)
    # The model can omit facts. A positive or contradictory emergency statement
    # anywhere in the immutable source overrides a quoted negative statement.
    remaining = re.sub(r"экстренных состояний нет|экстренное состояние отсутствует|неотложных состояний нет",
        "", study.conclusion.casefold())
    remaining = re.sub(r"(?:признак|сведения об)\s+экстренн\w*\s+не\s+указан\w*", "", remaining)
    if re.search(r"\b(?:экстренн\w*|неотложн\w*)\b", remaining):
        return False
    generation = AIGeneration.objects.filter(workspace=workspace, study=study, kind="clinical_context",
        status="validated", source_hash=source_hash).exclude(prompt_version="v2-lab-alias").order_by("-id").first()
    if generation:
        return validate_context(generation.result, study.conclusion).get("emergency") is False
    # A separately approved proposal also contains a medically reviewed, sourced
    # context. It remains valid only while the exact assignment and source match.
    approved_date = approved_deadline_for_assignment(workspace, study, assignment)
    if approved_date and (assignment.get("due_date") is None or approved_date == assignment["due_date"]):
        proposal = ClinicalDeadlineProposal.objects.filter(workspace=workspace, study=study,
            assignment_id=assignment["id"], source_hash=source_hash, reviewed_at__isnull=False).order_by("-id").first()
        return bool(proposal and proposal.assignment == assignment and
            validate_context(proposal.clinical_context, study.conclusion).get("emergency") is False)
    return False


def synthetic_source(study, *, allow_persistent=False):
    from .demo import SCENARIOS, STANDARD_CONCLUSION
    expected = {f"DEMO-{s['code']}-STUDY": s.get("conclusion", STANDARD_CONCLUSION) for s in SCENARIOS}
    expected[f"AI-DEMO-{study.patient_id}"] = synthetic_conclusion()
    from .synthetic_conclusions import CATALOG
    for case in CATALOG:
        if study.uid == f"AI-CATALOG-v{case.version}-{case.id}-{study.patient_id}" and study.study_date == case.reference_date:
            expected[study.uid] = case.source
    if study.uid.startswith("AI-LAB-"):
        from .ai_lab import scenarios, clinical_scenarios
        for case in scenarios() + clinical_scenarios():
            if study.uid == f"AI-LAB-{case['id']}-{study.patient_id}" and study.study_date.isoformat() == case.get("reference_date", "2026-12-04"):
                expected[study.uid] = case["source"]
                break
    if (study.workspace.kind != Workspace.Kind.DEMO and not allow_persistent) or expected.get(study.uid) != study.conclusion:
        raise DomainError("Разрешены только неизменённые встроенные синтетические заключения.", status_code=403)


def synthetic_conclusion():
    return ("Синтетическое учебное заключение. Не является медицинским документом. "
            "Консультация по результатам через 3 дня. Контрольное исследование через 10 дней.")


@transaction.atomic
def create_synthetic_study(workspace, patient_id, case_id=None):
    """Fixed server-authored source, never arbitrary medical input; idempotent per patient."""
    from .models import Patient
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Синтетический источник доступен только в демонстрации.", status_code=403)
    patient = Patient.objects.select_for_update().filter(pk=patient_id, workspace=workspace).first()
    if patient is None:
        raise DomainError("Пациент не найден.", status_code=404)
    for name in ("Консультация по результатам", "Контрольное исследование", "Повторный приём",
                 "Исследование уровня тиреотропного гормона (ТТГ) в крови"):
        Service.objects.get_or_create(workspace=workspace, name=name)
    from .synthetic_conclusions import catalog_case
    case = catalog_case(case_id) if case_id is not None else None
    if case_id is not None and case is None:
        raise DomainError("Выберите заключение из закрытого синтетического каталога.")
    study, _ = Study.objects.get_or_create(workspace=workspace, uid=f"AI-CATALOG-v{case.version}-{case.id}-{patient.pk}" if case else f"AI-DEMO-{patient.pk}", defaults={
        "patient": patient, "study_type": case.title if case else "Синтетическое заключение для ИИ", "study_date": case.reference_date if case else workspace.demo_date,
        "conclusion": case.source if case else synthetic_conclusion()})
    synthetic_source(study)
    return study


def generate(workspace, user, kind, obj=None, *, retry=False, request_key="", expenses_approved=False):
    authorize(workspace, user)
    control = AIWorkspaceSettings.objects.filter(workspace=workspace).first()
    if control and not control.enabled:
        raise DomainError("ИИ выключен администратором демонстрации.", code="ai_disabled")
    if kind not in {"script", "extraction", "clinical_context", "probe", "lab_script"}:
        raise DomainError("Неизвестный тип запроса.")
    if kind not in {"probe", "lab_script"}:
        source = obj.study if kind == "script" else obj
        if obj.workspace_id != workspace.pk or source.workspace_id != workspace.pk:
            raise DomainError("Источник не найден в текущем пространстве.", status_code=404)
        synthetic_source(source)
    if kind == "probe":
        if expenses_approved is not True:
            raise DomainError("Для проверки подключения подтвердите расход бюджета.")
        context = {"synthetic": True, "instruction": "Return JSON: {\"status\": \"ok\"}"}
        system = 'Return exactly the JSON object {"status":"ok"}. This is a synthetic connectivity diagnostic.'
        model = settings.AI_MODEL
    elif kind in {"script", "lab_script"}:
        if kind == "lab_script":
            from .ai_lab import script_scenarios
            case = next((c for c in script_scenarios() if c["id"] == getattr(obj, "pk", None)), None)
            if case is None:
                raise DomainError("Неизвестный синтетический сценарий лаборатории.")
            context = {**case["context"], "approved_steps": [{"title": "Повторный приём", "status": "pending", "confirmation_required": False}]}
        else:
            context = build_provider_context(obj)
        # Restrict generated calls to the seeded organisational vocabulary.
        safe_titles = {"Консультация по результатам", "Дополнительное исследование", "Повторный приём", "Контрольное исследование"}
        for step in context["approved_steps"]:
            if step["title"] not in safe_titles:
                step["title"] = "Подтверждённый организационный этап"
        system = SCRIPT_SYSTEM_PROMPT
        model = settings.AI_SCRIPT_MODEL
    elif kind == "clinical_context":
        from .ai_extraction import CLINICAL_CONTEXT_PROMPT
        requirements = clinical_rule_vocabulary(workspace, obj.conclusion)
        event_keys = sorted({item["field_id"] for item in requirements if item["role"] == "reference_event"})
        context = {"source_text": obj.conclusion, "reference_date": obj.study_date.isoformat(),
                   "documented_event_keys": event_keys, "rule_fact_requirements": requirements}
        system = CLINICAL_CONTEXT_PROMPT
        model = settings.AI_EXTRACTION_MODEL
    else:
        from .ai_extraction import SYSTEM_PROMPT
        context = {"source_text": obj.conclusion, "services": dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), "reference_date": obj.study_date.isoformat()}
        system = SYSTEM_PROMPT
        model = settings.AI_EXTRACTION_MODEL
    if control:
        model = (control.script_model if kind in {"script", "lab_script"} else control.extraction_model) or model
    allowed_models = set(settings.AI_ALLOWED_MODELS) | {settings.AI_MODEL, settings.AI_SCRIPT_MODEL, settings.AI_EXTRACTION_MODEL}
    if model not in allowed_models:
        raise DomainError("Выбранная модель больше не разрешена сервером.", code="model_not_allowed")
    raw = json.dumps(context, ensure_ascii=False, sort_keys=True)
    if len(raw) > settings.AI_MAX_INPUT_CHARS:
        raise DomainError("Входной текст превышает лимит.")
    source_hash = hashlib.sha256(raw.encode()).hexdigest()
    if kind == "clinical_context":
        source_hash = hashlib.sha256(obj.conclusion.encode()).hexdigest()
    prompt_version = "v7" if kind == "extraction" else "v4" if kind in {"clinical_context", "script", "lab_script"} else "v3"
    base_fingerprint = hashlib.sha256((str(obj.pk if obj else "probe") + kind + raw + model + prompt_version).encode()).hexdigest()
    if retry:
        if not isinstance(request_key, str) or not 8 <= len(request_key) <= 100:
            raise DomainError("Для повторного запроса требуется новый ключ действия.")
        fingerprint = hashlib.sha256((base_fingerprint + ":retry:" + request_key).encode()).hexdigest()
    elif kind == "probe":
        if not isinstance(request_key, str) or not 8 <= len(request_key) <= 100:
            raise DomainError("Для проверки требуется ключ действия.")
        fingerprint = hashlib.sha256((base_fingerprint + ":probe:" + request_key).encode()).hexdigest()
    else:
        fingerprint = base_fingerprint
    config = replace(LLMConfig.from_settings(), model=model)
    additional_reserve = max(0, int(getattr(settings, "AI_ADDITIONAL_TOKEN_RESERVE", config.max_output_tokens)))
    reserve = (len(raw.encode()) + len(system.encode()) + 3000 + config.max_output_tokens + additional_reserve) * (1 + config.retries)
    if settings.AI_FALLBACK_ENABLED:
        reserve *= 2
    with transaction.atomic():
        budget, daily_budget = _locked_budgets()
        previous = AIGeneration.objects.filter(workspace=workspace, kind=kind, fingerprint=fingerprint).first()
        if previous:
            return previous
        if retry and not AIGeneration.objects.filter(workspace=workspace, kind=kind, status="rejected").filter(Q(fingerprint=base_fingerprint) | Q(source_hash=source_hash)).exists():
            raise DomainError("Повтор разрешён только после ошибки того же источника.")
        if not settings.AI_ENABLED:
            raise DomainError("Внешний ИИ выключен. Доступен шаблонный помощник.", code="ai_disabled")
        if AIGeneration.objects.filter(workspace=workspace).count() >= min(settings.AI_WORKSPACE_REQUEST_LIMIT, control.request_limit if control else settings.AI_WORKSPACE_REQUEST_LIMIT) or AIGeneration.objects.filter(user=user).count() >= settings.AI_USER_REQUEST_LIMIT:
            raise DomainError("Лимит запросов исчерпан.", status_code=429)
        if budget.used_tokens + budget.reserved_tokens + reserve > settings.AI_PROJECT_TOKEN_BUDGET:
            raise DomainError("Бюджет ИИ исчерпан.", status_code=429)
        today = timezone.localdate()
        daily = AIGeneration.objects.filter(created_at__date=today)
        if daily.filter(workspace=workspace).count() >= getattr(settings, "AI_DAILY_WORKSPACE_REQUEST_LIMIT", settings.AI_WORKSPACE_REQUEST_LIMIT) or daily.filter(user=user).count() >= getattr(settings, "AI_DAILY_USER_REQUEST_LIMIT", settings.AI_USER_REQUEST_LIMIT):
            raise DomainError("Дневной лимит запросов исчерпан.", status_code=429)
        if daily_budget.used_tokens + daily_budget.reserved_tokens + reserve > getattr(settings, "AI_DAILY_TOKEN_BUDGET", settings.AI_PROJECT_TOKEN_BUDGET):
            raise DomainError("Дневной бюджет ИИ исчерпан.", status_code=429)
        for counter in (budget, daily_budget):
            counter.reserved_tokens += reserve
            counter.save()
        row = AIGeneration.objects.create(workspace=workspace, user=user, kind=kind, fingerprint=fingerprint,
            route=obj if kind == "script" else None, study=obj if kind in {"extraction", "clinical_context"} else None, reserved_tokens=reserve, model=model,
            source_hash=source_hash, prompt_version=prompt_version)
    started = time.monotonic()
    fallback_attempted = False
    try:
        client = LLMClient(config)
        try:
            result = client.generate_json(system, context, model=model, max_attempts=1 + config.retries)
        except LLMError:
            if not config.fallback_enabled or not config.fallback_model:
                raise
            fallback_attempted = True
            result = client.generate_json(system, context, model=config.fallback_model, max_attempts=1)
        row.input_tokens, row.output_tokens = result.prompt_tokens, result.completion_tokens
        row.additional_tokens = getattr(result, "additional_tokens", 0)
        row.usage_details = getattr(result, "usage_details", {})
        if getattr(result, "diagnostic", None):
            row.usage_details = {**row.usage_details, "provider_diagnostic": result.diagnostic}
        row.model = result.model
        row.returned_model = (getattr(result, "returned_model", "") or
            (result.diagnostic.get("returned_model") or "" if getattr(result, "diagnostic", None) else ""))
        from .ai_extraction import normalize_response_structure
        provider_payload = normalize_response_structure(result.payload, kind=kind)
        if kind == "probe":
            if provider_payload != {"status": "ok"}:
                raise LLMError("invalid_diagnostic_reply")
            row.result = {"status": "available", "message": "Модель ответила на диагностический запрос."}
        elif kind in {"script", "lab_script"}:
            draft = validate_provider_draft(provider_payload)
            row.result = {**(build_call_assistant(obj) if kind == "script" else {}), **draft, "source": "provider_draft", "review_required": True,
                "full_text": "\n\n".join([draft["opening"], *draft["questions"], draft["offer"], draft["closing"]]),
                "context_hash": hashlib.sha256(raw.encode()).hexdigest()}
        elif kind == "clinical_context":
            from .ai_extraction import validate_clinical_context
            row.result = validate_clinical_context(provider_payload, obj.conclusion)
        else:
            from .ai_extraction import validate_extraction
            row.result = validate_extraction(provider_payload, obj.conclusion, dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), obj.study_date)
        row.status = "validated"
    except LLMError as error:
        row.status, row.error_code = "rejected", error.code
        if error.diagnostic:
            row.usage_details = {"provider_diagnostic": error.diagnostic}
            row.returned_model = error.diagnostic.get("returned_model") or ""
        if kind == "script":
            row.result = {**build_call_assistant(obj), "source": "template", "review_required": False}
    except ExtractionValidationError as error:
        row.status, row.error_code = "rejected", "invalid_extraction"
        row.usage_details = {**row.usage_details, "validation_issue": str(error)[:120]}
    except Exception:
        row.status, row.error_code = "rejected", "provider_or_validation_error"
        if kind == "script":
            row.result = {**build_call_assistant(obj), "source": "template", "review_required": False}
    row.duration_ms = int((time.monotonic() - started) * 1000)
    row.estimated_cost = usage_cost(row.input_tokens, row.output_tokens, row.additional_tokens)
    with transaction.atomic():
        budget, daily_budget = _locked_budgets(timezone.localtime(row.created_at).date())
        # Failed calls may have been billed before transport failure: retain reservation.
        known_usage = row.input_tokens + row.output_tokens + row.additional_tokens
        unambiguous = ("result" in locals() and result.attempts == 1 and result.model == model
            and not fallback_attempted)
        for counter in (budget, daily_budget):
            if unambiguous:
                counter.reserved_tokens -= reserve
            counter.used_tokens += known_usage
            counter.save()
        row.reservation_status = "settled" if unambiguous else "held"
        row.save()
    return row


@transaction.atomic
def review(workspace, user, generation_id, assignments):
    authorize(workspace, user)
    row = AIGeneration.objects.select_for_update().filter(pk=generation_id, workspace=workspace, kind="extraction").first()
    if row is None:
        raise DomainError("Генерация не найдена.", status_code=404)
    if row.reviewed_at:
        return row.route
    if row.status != "validated":
        raise DomainError("Отклонённый ответ нельзя подтвердить.")
    if row.prompt_version == "v2-lab-alias":
        raise DomainError("Экспериментальный ответ доступен только в лаборатории.", status_code=403)
    if row.study is None or row.study.workspace_id != workspace.pk:
        raise DomainError("Источник заключения недоступен.", status_code=404)
    synthetic_source(row.study)
    current_hash = extraction_source_hash(row.study)
    if not row.source_hash or row.source_hash != current_hash:
        raise DomainError("Источник или справочник изменились. Выполните анализ заново.", status_code=409)
    original = row.result.get("assignments", [])
    if row.result.get("rejected_assignments"):
        raise DomainError("Модель предложила неподтверждённое назначение. Проверьте его и остальные назначения; требуется новый анализ исходного заключения.")
    if not isinstance(assignments, list) or {a.get("id") for a in assignments if isinstance(a, dict)} != {a.get("id") for a in original} or len(assignments) != len(original):
        raise DomainError("Нельзя пропускать извлечённые назначения при подтверждении.")
    from .ai_extraction import ExtractionValidationError, validate_extraction
    try:
        validated = validate_extraction({"assignments": assignments, "clarifications": []}, row.study.conclusion,
            dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), row.study.study_date)
    except (ExtractionValidationError, ValueError, TypeError) as exc:
        raise DomainError("Назначения не прошли проверку. Проверьте цитаты, сроки, услуги и зависимости.") from exc
    items = validated["assignments"]
    if any(not clinical_routing_clearance(workspace, row.study, item) for item in items):
        raise DomainError("Плановый характер помощи не подтверждён. Требуется медицинская проверка.")
    from .clinical_deadlines import approved_deadline_for_assignment
    resolved_dates = {item["id"]: (item.get("due_date") or approved_deadline_for_assignment(workspace, row.study, item)) for item in items}
    remaining_warnings = [warning for warning in validated["warnings"]
        if not warning.endswith(": deterministic_relative_deadline_requires_review")
        and not (warning.endswith(": missing_deadline") and resolved_dates.get(warning.split(":", 1)[0]))]
    allowed_date_questions = {"Уточните срок выполнения назначения."} | {f"Уточните срок выполнения назначения {item['id']}." for item in items if not item.get("due_date") and resolved_dates.get(item["id"])}
    if any(question not in allowed_date_questions for question in row.result.get("clarifications", [])):
        raise DomainError("Заключение содержит вопросы для врача. Сначала уточните исходные назначения.")
    if remaining_warnings or not items or any(not resolved_dates[item["id"]] or not item.get("service_id") or item.get("condition") for item in items):
        raise DomainError("Уточните сроки, услуги и условные назначения у врача.")
    study = Study.objects.select_for_update().get(pk=row.study_id, workspace=workspace)
    if Route.objects.filter(workspace=workspace, study=study).exists():
        raise DomainError("По этому заключению маршрут уже существует.", status_code=409)
    route = Route.objects.create(workspace=workspace, patient=study.patient, study=study, due_date=max(resolved_dates.values()), status=Route.Status.DRAFT)
    indices = {item["id"]: n for n, item in enumerate(items, 1)}
    for n, item in enumerate(items, 1):
        step = RouteStep.objects.create(workspace=workspace, route=route, sequence=n, title=item["title"], service_id=item["service_id"], due_date=resolved_dates[item["id"]], predecessor_sequences=[indices[d] for d in item["depends_on"]])
        if not item.get("due_date"):
            from .models import ClinicalDeadlineProposal
            proposals = ClinicalDeadlineProposal.objects.filter(workspace=workspace, study=study,
                assignment_id=item["id"], reviewed_at__isnull=False,
                source_hash=hashlib.sha256(study.conclusion.encode()).hexdigest()).order_by("-id")
            for proposal in proposals:
                if proposal.assignment == item and proposal.result.get("selected_date") == resolved_dates[item["id"]]:
                    proposal.step = step
                    proposal.save(update_fields=["step"])
                    break
    row.route, row.reviewed_at, row.reviewed_by = route, timezone.now(), user
    row.save(update_fields=["route", "reviewed_at", "reviewed_by"])
    audit(workspace, route, "ai_reviewed", "Назначения проверены сотрудником; создан черновик маршрута", user.username)
    return route


@transaction.atomic
def approve_script(workspace, user, generation_id):
    authorize(workspace, user)
    row = AIGeneration.objects.select_for_update(of=("self",)).filter(pk=generation_id, workspace=workspace, kind="script").select_related("route__study").first()
    if row is None:
        raise DomainError("Сценарий не найден.", status_code=404)
    if row.status != "validated" or row.route is None:
        raise DomainError("Отклонённый сценарий нельзя подтвердить.")
    synthetic_source(row.route.study)
    digest = hashlib.sha256(json.dumps(build_provider_context(row.route), ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if row.source_hash != digest or row.result.get("context_hash") != digest:
        raise DomainError("Контекст маршрута изменился. Сформируйте новый сценарий.", status_code=409)
    try:
        validate_provider_draft({key: row.result.get(key) for key in ("scenario", "goal", "opening", "offer", "closing", "questions")})
    except ValueError as exc:
        raise DomainError("Сценарий не прошёл проверку безопасности.") from exc
    if row.reviewed_at is None:
        row.reviewed_by, row.reviewed_at = user, timezone.now()
        row.result = {**row.result, "review_required": False, "approval_status": "approved"}
        row.save(update_fields=["reviewed_by", "reviewed_at", "result"])
        audit(workspace, row.route, "ai_script_approved", "Сценарий звонка проверен сотрудником", user.username)
    return row


@transaction.atomic
def reconcile_generation(workspace, user, generation_id, *, input_tokens, output_tokens, additional_tokens=0, evidence="", confirmed=False):
    """Manual reconciliation against provider billing; no age-based release is permitted."""
    authorize(workspace, user, allow_expired=True)
    if confirmed is not True or not isinstance(evidence, str) or not 8 <= len(evidence.strip()) <= 240:
        raise DomainError("Подтвердите сверку с биллингом и укажите номер/основание отчёта.")
    values = (input_tokens, output_tokens, additional_tokens)
    if any(type(value) is not int or value < 0 for value in values):
        raise DomainError("Расход токенов должен быть неотрицательным целым числом.")
    # Lock order matches generation completion: project/day before generation.
    target = AIGeneration.objects.filter(pk=generation_id, workspace=workspace).first()
    if target is None:
        raise DomainError("Генерация не найдена.", status_code=404)
    budget, daily_budget = _locked_budgets(timezone.localtime(target.created_at).date())
    row = AIGeneration.objects.select_for_update().get(pk=target.pk)
    if row.reservation_status != "held":
        raise DomainError("Резерв уже обработан.", status_code=409)
    # An actively executing request must never be reconciled underneath the transport.
    maximum_runtime = 2 * (1 + min(2, max(0, settings.AI_RETRIES))) * 30 + 60
    if row.status == "pending" and (timezone.now() - row.created_at).total_seconds() < maximum_runtime:
        raise DomainError("Запрос ещё может выполняться. Сверка пока недоступна.", status_code=409)
    previous_known = row.input_tokens + row.output_tokens + row.additional_tokens
    delta = sum(values) - previous_known
    if delta < 0:
        raise DomainError("Сверка не может уменьшать уже подтверждённый расход.")
    for counter in (budget, daily_budget):
        if counter.reserved_tokens < row.reserved_tokens:
            raise DomainError("Счётчик резерва не согласован; требуется проверка администратора.", status_code=409)
        counter.reserved_tokens -= row.reserved_tokens
        counter.used_tokens += delta
        counter.save()
    row.input_tokens, row.output_tokens, row.additional_tokens = values
    row.estimated_cost = usage_cost(*values)
    row.reservation_status = "reconciled"
    row.reconciliation_note = evidence.strip()
    row.reconciled_at, row.reconciled_by = timezone.now(), user
    if row.status == "pending":
        row.status, row.error_code = "rejected", "reconciled_interrupted_request"
    row.save()
    audit(workspace, row.route, "ai_budget_reconciled", "Резерв ИИ сверен с биллингом провайдера", user.username)
    return row


def _approved_call_plan(route):
    """Recognise only server-created demo plans, exclusively for call drafts."""
    from .services import APPROVED_DEMO_ROUTE_PLANS

    study = route.study
    patient = route.patient
    if (patient.workspace_id != route.workspace_id or study.patient_id != patient.pk
            or not re.fullmatch(r"P[0-9]+", patient.code)
            or not re.fullmatch(rf"DEMO-{patient.code}-[A-F0-9]{{10}}", study.uid)):
        return False
    for plan in APPROVED_DEMO_ROUTE_PLANS.values():
        if study.study_type != plan["study_type"] or study.conclusion != plan["conclusion"]:
            continue
        if not route.events.filter(workspace_id=route.workspace_id, event_type="route_created",
                                   demo_date=study.study_date,
                                   message=f"Создан синтетический маршрут: {plan['title']}").exists():
            continue
        steps = list(route.steps.order_by("sequence").values_list(
            "workspace_id", "sequence", "title", "service__workspace_id", "service__name",
            "required", "confirmation_required"))
        expected = [(route.workspace_id, i, step["title"], route.workspace_id, step["service"],
                     True, step["confirmation_required"]) for i, step in enumerate(plan["steps"], 1)]
        if steps == expected:
            return True
    return False


def authorize_communication(workspace, user, route):
    """The front desk may draft only from an unchanged built-in synthetic source."""
    # A copied conclusion does not prove that the linked patient and event stream
    # are synthetic. Fail closed for persistent spaces until provenance covers all
    # organisational facts in the provider context.
    if not user.is_authenticated or not user.is_active or workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Организационный ИИ доступен только для проверенных синтетических источников.", status_code=403)
    if not Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.FRONT_DESK).exists():
        raise DomainError("Требуется роль администратора рабочего пространства.", status_code=403)
    if workspace.expires_at and workspace.expires_at <= timezone.now():
        raise DomainError("Срок демонстрационного пространства истёк.", code="workspace_expired", status_code=403)
    if route.workspace_id != workspace.pk or route.study.workspace_id != workspace.pk:
        raise DomainError("Маршрут не найден.", status_code=404)
    if not _approved_call_plan(route):
        synthetic_source(route.study)
    patient = route.patient
    if (not patient.contact_allowed or patient.preferred_contact_method != Patient.ContactMethod.PHONE
            or patient.communication_restriction in {Patient.CommunicationRestriction.NO_CALLS,
                Patient.CommunicationRestriction.DO_NOT_CONTACT}):
        raise DomainError("Звонок не разрешён для этого контакта.", code="contact_not_allowed", status_code=403)


def communication_context_hash(route, response_code="", *, context=None):
    from .communication_ai import communication_context_hash as digest
    return digest(route, response_code, context=context)


def communication_script_payload(row, route):
    """A strictly allowlisted DTO; the saved result may never add patient fields."""
    from .ai_assistant import ScriptValidationError
    from .communication_ai import (RESPONSE_CODES, communication_template,
                                   communication_prompt_version,
                                   render_local_communication_names)
    if row.workspace_id != route.workspace_id or row.route_id != route.pk or row.kind != "communication_script":
        raise DomainError("Сценарий не найден.", status_code=404)
    result = row.result if isinstance(row.result, dict) else {}
    response_code = result.get("response_code", "")
    invalid_code = response_code not in RESPONSE_CODES
    if invalid_code:
        response_code = ""
    current_hash = communication_context_hash(route, response_code)
    stale = row.source_hash != current_hash or row.prompt_version != communication_prompt_version()
    script = {key: result.get(key) for key in ("scenario", "goal", "opening", "questions", "offer", "closing")}
    structurally_valid = (all(isinstance(script[key], str) and script[key].strip()
                              for key in ("scenario", "goal", "opening", "offer", "closing"))
                          and isinstance(script["questions"], list)
                          and bool(script["questions"])
                          and all(isinstance(item, str) and item.strip() for item in script["questions"]))
    invalid_saved = invalid_code or not structurally_valid
    source = result.get("source") if result.get("source") in {"provider_draft", "template"} else "template"
    if invalid_saved:
        script = communication_template(response_code)
        source = "template"
    elif not stale:
        try:
            script = render_local_communication_names(script, route)
        except ScriptValidationError:
            script = communication_template(response_code)
            source = "template"
            invalid_saved = True
    effective_status = "rejected" if invalid_saved else row.status
    return {
        "id": row.pk, "status": effective_status,
        "source": source,
        "response_code": response_code,
        "review_required": invalid_saved or row.reviewed_at is None,
        "approval_status": "approved" if row.reviewed_at and not invalid_saved else "pending",
        "context_hash": row.source_hash,
        "stale": stale or invalid_code,
        **script,
        "full_text": "\n\n".join((script["opening"], *script["questions"], script["offer"], script["closing"])),
        "model": row.model,
        "returned_model": row.returned_model,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "additional_tokens": row.additional_tokens,
        "duration_ms": row.duration_ms,
        "estimated_cost": str(row.estimated_cost),
        "error_code": "invalid_saved_script" if invalid_saved else row.error_code,
    }


def generate_communication_script(workspace, user, route_id, *, response_code="", request_key=""):
    """One explicit, budgeted call. Never retries or sends free text/identifiers."""
    from .communication_ai import (COMMUNICATION_SYSTEM_PROMPT, RESPONSE_CODES,
                                   build_communication_context, communication_template, provider_context,
                                   communication_prompt_version,
                                   normalize_communication_wording,
                                   validate_communication_draft, validate_communication_style)
    from .ai_assistant import ScriptValidationError
    route = Route.objects.filter(pk=route_id, workspace=workspace).select_related("study").first()
    if route is None:
        raise DomainError("Маршрут не найден.", status_code=404)
    authorize_communication(workspace, user, route)
    if not isinstance(response_code, str) or response_code not in RESPONSE_CODES:
        raise DomainError("Выберите организационный ответ из списка.")
    context = build_communication_context(route, response_code)
    source_hash = communication_context_hash(route, response_code, context=context)
    request_context = provider_context(context)
    prompt_version = communication_prompt_version()
    control = AIWorkspaceSettings.objects.filter(workspace=workspace).first()
    if control and not control.enabled:
        raise DomainError("ИИ выключен администратором демонстрации.", code="ai_disabled")
    if not settings.AI_ENABLED:
        raise DomainError("Внешний ИИ выключен. Доступен шаблонный помощник.", code="ai_disabled")
    model = (control.script_model if control else "") or settings.AI_SCRIPT_MODEL
    allowed = set(settings.AI_ALLOWED_MODELS) | {settings.AI_MODEL, settings.AI_SCRIPT_MODEL}
    if model not in allowed:
        raise DomainError("Выбранная модель больше не разрешена сервером.", code="model_not_allowed")
    config = replace(LLMConfig.from_settings(), model=model, retries=0,
                     fallback_enabled=False, fallback_model="")
    raw = json.dumps(request_context, ensure_ascii=False, sort_keys=True)
    if len(raw) + len(COMMUNICATION_SYSTEM_PROMPT) > settings.AI_MAX_INPUT_CHARS:
        raise DomainError("Входной текст превышает лимит.")
    reserve = len(raw.encode()) + len(COMMUNICATION_SYSTEM_PROMPT.encode()) + 3000 + config.max_output_tokens + max(
        0, int(getattr(settings, "AI_ADDITIONAL_TOKEN_RESERVE", config.max_output_tokens)))
    base_fingerprint = hashlib.sha256((str(route.pk) + "communication_script" + source_hash + model + prompt_version).encode()).hexdigest()
    if request_key:
        if not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", request_key):
            raise DomainError("Некорректный ключ повторного действия.")
        fingerprint = hashlib.sha256((base_fingerprint + ":retry:" + request_key).encode()).hexdigest()
    else:
        fingerprint = base_fingerprint
    with transaction.atomic():
        project_budget, daily_budget = _locked_budgets()
        previous = AIGeneration.objects.filter(workspace=workspace, kind="communication_script", fingerprint=fingerprint).first()
        if previous:
            return previous
        if request_key and not AIGeneration.objects.filter(workspace=workspace, kind="communication_script",
                source_hash=source_hash, status="rejected").exists():
            raise DomainError("Повторный запрос разрешён только после ошибки того же состояния.")
        all_generations = AIGeneration.objects.filter(workspace=workspace)
        if all_generations.count() >= min(settings.AI_WORKSPACE_REQUEST_LIMIT,
                control.request_limit if control else settings.AI_WORKSPACE_REQUEST_LIMIT):
            raise DomainError("Лимит запросов исчерпан.", status_code=429)
        if AIGeneration.objects.filter(user=user).count() >= settings.AI_USER_REQUEST_LIMIT:
            raise DomainError("Лимит запросов исчерпан.", status_code=429)
        daily = AIGeneration.objects.filter(created_at__date=timezone.localdate())
        if daily.filter(workspace=workspace).count() >= getattr(settings, "AI_DAILY_WORKSPACE_REQUEST_LIMIT", settings.AI_WORKSPACE_REQUEST_LIMIT) or daily.filter(user=user).count() >= getattr(settings, "AI_DAILY_USER_REQUEST_LIMIT", settings.AI_USER_REQUEST_LIMIT):
            raise DomainError("Дневной лимит запросов исчерпан.", status_code=429)
        if project_budget.used_tokens + project_budget.reserved_tokens + reserve > settings.AI_PROJECT_TOKEN_BUDGET or daily_budget.used_tokens + daily_budget.reserved_tokens + reserve > getattr(settings, "AI_DAILY_TOKEN_BUDGET", settings.AI_PROJECT_TOKEN_BUDGET):
            raise DomainError("Бюджет ИИ исчерпан.", status_code=429)
        for counter in (project_budget, daily_budget):
            counter.reserved_tokens += reserve
            counter.save(update_fields=["reserved_tokens"])
        row = AIGeneration.objects.create(workspace=workspace, user=user, route=route,
            kind="communication_script", fingerprint=fingerprint, source_hash=source_hash,
            prompt_version=prompt_version, reserved_tokens=reserve, model=model,
            result={"response_code": response_code, "context_hash": source_hash,
                    "source": "template", "review_required": True, **communication_template(response_code, context)})
    started = time.monotonic()
    provider_result = None
    try:
        provider_result = LLMClient(config).generate_json(
            COMMUNICATION_SYSTEM_PROMPT, request_context, model=model, max_attempts=1)
        row.input_tokens, row.output_tokens = provider_result.prompt_tokens, provider_result.completion_tokens
        row.additional_tokens = getattr(provider_result, "additional_tokens", 0)
        row.usage_details = getattr(provider_result, "usage_details", {})
        if getattr(provider_result, "diagnostic", None):
            row.usage_details = {**row.usage_details, "provider_diagnostic": provider_result.diagnostic}
        row.model = provider_result.model
        row.returned_model = getattr(provider_result, "returned_model", "") or ""
        from .ai_extraction import normalize_response_structure
        draft = validate_communication_draft(
            normalize_communication_wording(normalize_response_structure(provider_result.payload, kind="script")), context)
        validate_communication_style(draft, context)
        row.result = {**draft, "source": "provider_draft", "response_code": response_code,
                      "context_hash": source_hash, "review_required": True}
        row.status = "validated"
    except LLMError as error:
        row.status, row.error_code = "rejected", error.code
        if error.diagnostic:
            row.usage_details = {"provider_diagnostic": error.diagnostic}
            row.returned_model = error.diagnostic.get("returned_model") or ""
    except ScriptValidationError:
        row.status, row.error_code = "rejected", "invalid_communication_script"
    except Exception:
        row.status, row.error_code = "rejected", "provider_or_validation_error"
    row.duration_ms = int((time.monotonic() - started) * 1000)
    row.estimated_cost = usage_cost(row.input_tokens, row.output_tokens, row.additional_tokens)
    with transaction.atomic():
        project_budget, daily_budget = _locked_budgets(timezone.localtime(row.created_at).date())
        known_usage = row.input_tokens + row.output_tokens + row.additional_tokens
        certain = provider_result is not None and getattr(provider_result, "attempts", 0) == 1
        for counter in (project_budget, daily_budget):
            if certain:
                counter.reserved_tokens -= reserve
            counter.used_tokens += known_usage
            counter.save(update_fields=["reserved_tokens", "used_tokens"])
        row.reservation_status = "settled" if certain else "held"
        row.save()
    return row


@transaction.atomic
def approve_communication_script(workspace, user, generation_id, *, expected_hash, confirmed=False):
    from .communication_ai import (RESPONSE_CODES, build_communication_context,
                                   communication_prompt_version, validate_communication_draft)
    from .ai_assistant import ScriptValidationError
    row = AIGeneration.objects.select_for_update(of=("self",)).filter(
        pk=generation_id, workspace=workspace, kind="communication_script").select_related("route__study").first()
    if row is None or row.route is None:
        raise DomainError("Сценарий не найден.", status_code=404)
    authorize_communication(workspace, user, row.route)
    if confirmed is not True or not isinstance(expected_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
        raise DomainError("Подтвердите проверку сценария и текущего состояния маршрута.")
    response_code = row.result.get("response_code", "")
    if (response_code not in RESPONSE_CODES or row.source_hash != expected_hash
            or row.prompt_version != communication_prompt_version()
            or row.source_hash != communication_context_hash(row.route, response_code)):
        raise DomainError("Состояние маршрута изменилось. Сформируйте новый сценарий.", status_code=409)
    if row.status == "validated":
        try:
            context = build_communication_context(row.route, response_code)
            validate_communication_draft({key: row.result.get(key) for key in
                ("scenario", "goal", "opening", "questions", "offer", "closing")}, context)
        except ScriptValidationError as exc:
            raise DomainError("Сценарий не прошёл проверку безопасности.") from exc
    elif row.status != "rejected" or row.result.get("source") != "template":
        raise DomainError("Этот сценарий нельзя подтвердить.")
    if row.reviewed_at is None:
        row.reviewed_by, row.reviewed_at = user, timezone.now()
        row.result = {**row.result, "review_required": False, "approval_status": "approved"}
        row.save(update_fields=["reviewed_by", "reviewed_at", "result"])
        audit(workspace, row.route, "communication_script_approved",
              "Организационный сценарий звонка проверен сотрудником", user.username)
    return row
