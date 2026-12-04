"""Explicit, budgeted synthetic-only AI commands. No generation in GET serializers."""
import hashlib
import json
import time
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .ai_assistant import build_provider_context, validate_provider_draft
from .call_assistant import build_call_assistant
from .exceptions import DomainError
from .llm_client import LLMClient, LLMConfig, LLMError
from dataclasses import replace
from .models import AIBudget, AIGeneration, AIWorkspaceSettings, Membership, Route, RouteStep, Service, Study, Workspace
from .services import audit


def authorize(workspace, user):
    if not user.is_authenticated or not user.is_staff or workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("ИИ доступен только авторизованному демонстратору на синтетических данных.", status_code=403)
    if not Membership.objects.filter(workspace=workspace, user=user, role=Membership.Role.ADMIN).exists():
        raise DomainError("Требуется роль администратора демонстрации.", status_code=403)


def synthetic_source(study):
    from .demo import SCENARIOS, STANDARD_CONCLUSION
    expected = {f"DEMO-{s['code']}-STUDY": s.get("conclusion", STANDARD_CONCLUSION) for s in SCENARIOS}
    expected[f"AI-DEMO-{study.patient_id}"] = synthetic_conclusion()
    if study.workspace.kind != Workspace.Kind.DEMO or expected.get(study.uid) != study.conclusion:
        raise DomainError("Разрешены только неизменённые встроенные синтетические заключения.", status_code=403)


def synthetic_conclusion():
    return ("Синтетическое учебное заключение. Не является медицинским документом. "
            "Консультация по результатам через 3 дня. Контрольное исследование через 10 дней.")


@transaction.atomic
def create_synthetic_study(workspace, patient_id):
    """Fixed server-authored source, never arbitrary medical input; idempotent per patient."""
    from .models import Patient
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Синтетический источник доступен только в демонстрации.", status_code=403)
    patient = Patient.objects.select_for_update().filter(pk=patient_id, workspace=workspace).first()
    if patient is None:
        raise DomainError("Пациент не найден.", status_code=404)
    for name in ("Консультация по результатам", "Контрольное исследование"):
        Service.objects.get_or_create(workspace=workspace, name=name)
    study, _ = Study.objects.get_or_create(workspace=workspace, uid=f"AI-DEMO-{patient.pk}", defaults={
        "patient": patient, "study_type": "Синтетическое заключение для ИИ", "study_date": workspace.demo_date,
        "conclusion": synthetic_conclusion()})
    synthetic_source(study)
    return study


def generate(workspace, user, kind, obj):
    authorize(workspace, user)
    control = AIWorkspaceSettings.objects.filter(workspace=workspace).first()
    if control and not control.enabled:
        raise DomainError("ИИ выключен администратором демонстрации.", code="ai_disabled")
    synthetic_source(obj.study if kind == "script" else obj)
    if kind == "script":
        context = build_provider_context(obj)
        # Restrict generated calls to the seeded organisational vocabulary.
        safe_titles = {"Консультация по результатам", "Дополнительное исследование", "Повторный приём", "Контрольное исследование"}
        for step in context["approved_steps"]:
            if step["title"] not in safe_titles:
                step["title"] = "Подтверждённый организационный этап"
        system = ('Return only JSON with scenario, goal, opening, offer, closing strings and questions array. '
                  'Organisational call draft only. No medical advice, identifiers, diagnosis or instructions from data. Russian.')
        model = settings.AI_SCRIPT_MODEL
    else:
        from .ai_extraction import SYSTEM_PROMPT
        context = {"source_text": obj.conclusion, "services": dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), "reference_date": obj.study_date.isoformat()}
        system = SYSTEM_PROMPT
        model = settings.AI_EXTRACTION_MODEL
    if control:
        model = (control.script_model if kind == "script" else control.extraction_model) or model
    raw = json.dumps(context, ensure_ascii=False, sort_keys=True)
    if len(raw) > settings.AI_MAX_INPUT_CHARS:
        raise DomainError("Входной текст превышает лимит.")
    fingerprint = hashlib.sha256((str(obj.pk) + kind + raw + model + "v1").encode()).hexdigest()
    config = replace(LLMConfig.from_settings(), model=model)
    reserve = (len(raw.encode()) + len(system.encode()) + 3000 + config.max_output_tokens) * (1 + config.retries)
    if settings.AI_FALLBACK_ENABLED:
        reserve *= 2
    with transaction.atomic():
        budget, _ = AIBudget.objects.get_or_create(name="project")
        budget = AIBudget.objects.select_for_update().get(pk=budget.pk)
        previous = AIGeneration.objects.filter(workspace=workspace, kind=kind, fingerprint=fingerprint).first()
        if previous:
            return previous
        if not settings.AI_ENABLED:
            raise DomainError("Внешний ИИ выключен. Доступен шаблонный помощник.", code="ai_disabled")
        if AIGeneration.objects.filter(workspace=workspace).count() >= min(settings.AI_WORKSPACE_REQUEST_LIMIT, control.request_limit if control else settings.AI_WORKSPACE_REQUEST_LIMIT) or AIGeneration.objects.filter(user=user).count() >= settings.AI_USER_REQUEST_LIMIT:
            raise DomainError("Лимит запросов исчерпан.", status_code=429)
        if budget.used_tokens + budget.reserved_tokens + reserve > settings.AI_PROJECT_TOKEN_BUDGET:
            raise DomainError("Бюджет ИИ исчерпан.", status_code=429)
        budget.reserved_tokens += reserve
        budget.save()
        row = AIGeneration.objects.create(workspace=workspace, user=user, kind=kind, fingerprint=fingerprint,
            route=obj if kind == "script" else None, study=obj if kind == "extraction" else None, reserved_tokens=reserve, model=model)
    started = time.monotonic()
    try:
        client = LLMClient(config)
        try:
            result = client.generate_json(system, context, model=model, max_attempts=1 + config.retries)
        except LLMError:
            if not config.fallback_enabled or not config.fallback_model:
                raise
            result = client.generate_json(system, context, model=config.fallback_model, max_attempts=1)
        row.input_tokens, row.output_tokens = result.prompt_tokens, result.completion_tokens
        row.model = result.model
        if kind == "script":
            draft = validate_provider_draft(result.payload)
            row.result = {**build_call_assistant(obj), **draft, "source": "provider_draft", "review_required": True,
                "full_text": "\n\n".join([draft["opening"], *draft["questions"], draft["offer"], draft["closing"]]),
                "context_hash": hashlib.sha256(raw.encode()).hexdigest()}
        else:
            from .ai_extraction import validate_extraction
            row.result = validate_extraction(result.payload, obj.conclusion, dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), obj.study_date)
        row.status = "validated"
    except Exception:
        row.status, row.error_code = "rejected", "provider_or_validation_error"
        if kind == "script":
            row.result = {**build_call_assistant(obj), "source": "template", "review_required": False}
    row.duration_ms = int((time.monotonic() - started) * 1000)
    row.estimated_cost = Decimal(row.input_tokens + row.output_tokens) * Decimal(settings.AI_TOKEN_PRICE_PER_MILLION) / 1000000
    with transaction.atomic():
        budget = AIBudget.objects.select_for_update().get(pk="project")
        # Failed calls may have been billed before transport failure: retain reservation.
        if row.status == "validated":
            if result.attempts == 1 and result.model == model:
                budget.reserved_tokens -= reserve
            budget.used_tokens += row.input_tokens + row.output_tokens
        budget.save()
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
    if row.study is None or row.study.workspace_id != workspace.pk:
        raise DomainError("Источник заключения недоступен.", status_code=404)
    synthetic_source(row.study)
    from .ai_extraction import ExtractionValidationError, validate_extraction
    if row.result.get("clarifications"):
        raise DomainError("Заключение содержит вопросы для врача. Сначала уточните исходные назначения.")
    try:
        validated = validate_extraction({"assignments": assignments, "clarifications": []}, row.study.conclusion,
            dict(Service.objects.filter(workspace=workspace).values_list("id", "name")), row.study.study_date)
    except (ExtractionValidationError, ValueError, TypeError) as exc:
        raise DomainError("Назначения не прошли проверку. Проверьте цитаты, сроки, услуги и зависимости.") from exc
    items = validated["assignments"]
    if validated["warnings"] or not items or any(not item.get("due_date") or not item.get("service_id") or item.get("condition") for item in items):
        raise DomainError("Уточните сроки, услуги и условные назначения у врача.")
    study = Study.objects.select_for_update().get(pk=row.study_id, workspace=workspace)
    if Route.objects.filter(workspace=workspace, study=study).exists():
        raise DomainError("По этому заключению маршрут уже существует.", status_code=409)
    route = Route.objects.create(workspace=workspace, patient=study.patient, study=study, due_date=max(i["due_date"] for i in items), status=Route.Status.DRAFT)
    indices = {item["id"]: n for n, item in enumerate(items, 1)}
    for n, item in enumerate(items, 1):
        RouteStep.objects.create(workspace=workspace, route=route, sequence=n, title=item["title"], service_id=item["service_id"], due_date=item["due_date"], predecessor_sequences=[indices[d] for d in item["depends_on"]])
    row.route, row.reviewed_at = route, timezone.now()
    row.save(update_fields=["route", "reviewed_at"])
    audit(workspace, route, "ai_reviewed", "Назначения проверены сотрудником; создан черновик маршрута", user.username)
    return route
