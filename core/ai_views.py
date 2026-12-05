from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from .ai_services import authorize, generate, review
from .llm_client import LLMClient
from .models import AIBudget, AIGeneration, AIWorkspaceSettings, Route, Study, Service
from .exceptions import DomainError
from .workspace import get_workspace


def generation_payload(row):
    from .ai_extraction import clinical_clarification_questions
    return {"id": row.id, "kind": row.kind, "status": row.status, "model": row.model,
        "returned_model": row.returned_model,
        "model_identity_warning": ("Соответствие идентификаторов не подтверждено провайдером."
            if row.returned_model and row.returned_model != row.model else None),
        "validation_issue": row.usage_details.get("validation_issue") if row.error_code == "invalid_extraction" else None,
        "result": row.result, "clarification_questions": (
            clinical_clarification_questions(row.result) if row.kind == "clinical_context" else []),
        "error_code": row.error_code, "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens, "estimated_cost": str(row.estimated_cost),
        "duration_ms": row.duration_ms, "created_at": row.created_at, "reviewed_at": row.reviewed_at,
        "initiator": row.user.username, "reviewer": row.reviewed_by.username if row.reviewed_by_id else None,
        "additional_tokens": row.additional_tokens, "reservation_status": row.reservation_status}


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def overview(request):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    allowed_models = sorted(set(settings.AI_ALLOWED_MODELS) | {settings.AI_MODEL, settings.AI_SCRIPT_MODEL, settings.AI_EXTRACTION_MODEL} - {""})
    control = AIWorkspaceSettings.objects.filter(workspace=workspace).first()
    if request.method == "POST":
        data = request.data
        if set(data) - {"enabled", "script_model", "extraction_model", "request_limit"}:
            raise DomainError("Недопустимые настройки.")
        if type(data.get("enabled")) is not bool or type(data.get("request_limit")) is not int or not 1 <= data["request_limit"] <= settings.AI_WORKSPACE_REQUEST_LIMIT:
            raise DomainError("Проверьте выключатель и лимит.")
        if any(data.get(k, "") not in ["", *allowed_models] for k in ("script_model", "extraction_model")):
            raise DomainError("Модель должна быть разрешена сервером.")
        control, _ = AIWorkspaceSettings.objects.update_or_create(workspace=workspace, defaults={k: data.get(k, "") for k in ("enabled", "script_model", "extraction_model", "request_limit")})
    budget = AIBudget.objects.filter(pk="project").first()
    return Response({"enabled": settings.AI_ENABLED, "provider": settings.AI_PROVIDER,
        "allowed_models": allowed_models, "controls": {"enabled": control.enabled if control else True, "script_model": control.script_model if control else "", "extraction_model": control.extraction_model if control else "", "request_limit": control.request_limit if control else settings.AI_WORKSPACE_REQUEST_LIMIT},
        "model": settings.AI_MODEL, "fallback_model": settings.AI_FALLBACK_MODEL,
        "connection": LLMClient().configuration_status(), "budget": settings.AI_PROJECT_TOKEN_BUDGET,
        "last_probe": generation_payload(AIGeneration.objects.filter(workspace=workspace, kind="probe").order_by("-id").first()) if AIGeneration.objects.filter(workspace=workspace, kind="probe").exists() else None,
        "daily_token_budget": settings.AI_DAILY_TOKEN_BUDGET,
        "used_tokens": budget.used_tokens if budget else 0, "reserved_tokens": budget.reserved_tokens if budget else 0,
        "workspace_limit": settings.AI_WORKSPACE_REQUEST_LIMIT, "user_limit": settings.AI_USER_REQUEST_LIMIT,
        "services": list(Service.objects.filter(workspace=workspace).values("id", "name")),
        "history": [generation_payload(r) for r in AIGeneration.objects.filter(workspace=workspace).order_by("-id")[:50]],
        "studies": list(Study.objects.filter(workspace=workspace).values("id", "patient_id", "study_type", "conclusion"))})


@api_view(["POST"])
@permission_classes([AllowAny])
def synthetic_study(request, patient_id):
    from .ai_services import create_synthetic_study
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    if set(request.data) - {"case_id"}:
        raise DomainError("Разрешён только выбор встроенного заключения.")
    study = create_synthetic_study(workspace, patient_id, request.data.get("case_id"))
    return Response({"id": study.id, "conclusion": study.conclusion, "patient_id": study.patient_id})


@api_view(["GET"])
@permission_classes([AllowAny])
def synthetic_catalog(request):
    from .synthetic_conclusions import public_catalog
    authorize(get_workspace(request), request.user)
    return Response({"results": public_catalog()})


@api_view(["POST"])
@permission_classes([AllowAny])
def script(request, route_id):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    route = get_object_or_404(Route.objects.select_related("study", "workspace"), pk=route_id, workspace=workspace)
    return Response(generation_payload(generate(workspace, request.user, "script", route, retry=request.data.get("retry") is True, request_key=request.data.get("request_key", ""))))


@api_view(["POST"])
@permission_classes([AllowAny])
def extract(request, study_id):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    study = get_object_or_404(Study, pk=study_id, workspace=workspace)
    return Response(generation_payload(generate(workspace, request.user, "extraction", study, retry=request.data.get("retry") is True, request_key=request.data.get("request_key", ""))))


@api_view(["POST"])
@permission_classes([AllowAny])
def probe(request):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    return Response(generation_payload(generate(workspace, request.user, "probe", expenses_approved=request.data.get("expenses_approved") is True, request_key=request.data.get("request_key", ""))))


@api_view(["POST"])
@permission_classes([AllowAny])
def approve_script(request, generation_id):
    from .ai_services import approve_script as approve
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    if request.data.get("confirmed") is not True:
        raise DomainError("Подтвердите проверку текста сценария.")
    return Response(generation_payload(approve(workspace, request.user, generation_id)))


def deadline_payload(row):
    return {"id": row.id, "assignment_id": row.assignment_id, "result": row.result,
        "reviewed_at": row.reviewed_at, "reviewer": row.reviewed_by.username if row.reviewed_by_id else None,
        "step_id": row.step_id, "route_status": row.step.route.status if row.step_id else None}


@api_view(["POST"])
@permission_classes([AllowAny])
def propose_deadlines(request, generation_id):
    from .clinical_deadlines import propose_deadline
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    row = get_object_or_404(AIGeneration, pk=generation_id, workspace=workspace, kind="extraction", status="validated")
    if not row.study:
        raise DomainError("Нет исходного заключения.")
    import hashlib
    source_hash = hashlib.sha256(row.study.conclusion.encode()).hexdigest()
    context_generation = AIGeneration.objects.filter(workspace=workspace, study=row.study, kind="clinical_context", status="validated", source_hash=source_hash).order_by("-id").first()
    context = context_generation.result if context_generation else {}
    proposals = [propose_deadline(workspace, row.study, item, context) for item in row.result.get("assignments", [])]
    return Response({"results": [deadline_payload(p) for p in proposals]})


@api_view(["POST"])
@permission_classes([AllowAny])
def clinical_context(request, study_id):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    study = get_object_or_404(Study, pk=study_id, workspace=workspace)
    return Response(generation_payload(generate(workspace, request.user, "clinical_context", study,
        retry=request.data.get("retry") is True, request_key=request.data.get("request_key", ""))))


@api_view(["POST"])
@permission_classes([AllowAny])
def approve_deadline(request, proposal_id):
    from .clinical_deadlines import approve_deadline as approve
    workspace = get_workspace(request)
    # Verified medical role is checked by the engine; admin alone is insufficient.
    if workspace.kind != "demo":
        raise DomainError("Пилот доступен только на синтетических данных.", status_code=403)
    row = approve(workspace, request.user, proposal_id, selected_date=request.data.get("selected_date"), simulation=request.data.get("simulation") is True)
    return Response(deadline_payload(row))


@api_view(["POST"])
@permission_classes([AllowAny])
def revise_deadline(request, proposal_id):
    from .clinical_deadlines import revise_clinical_deadline
    workspace = get_workspace(request)
    if workspace.kind != "demo":
        raise DomainError("Пилот доступен только на синтетических данных.", status_code=403)
    if request.data.get("confirmed") is not True:
        raise DomainError("Подтвердите проверку нового срока и основания.")
    row = revise_clinical_deadline(workspace, request.user, proposal_id,
        request.data.get("selected_date"), request.data.get("reason"),
        simulation=request.data.get("simulation") is True)
    return Response(deadline_payload(row))


@api_view(["GET"])
@permission_classes([AllowAny])
def route_deadlines(request, route_id):
    from .models import ClinicalDeadlineProposal
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    route = get_object_or_404(Route, pk=route_id, workspace=workspace)
    rows = ClinicalDeadlineProposal.objects.filter(workspace=workspace, study=route.study).select_related("reviewed_by", "step__route").order_by("-id")
    return Response({"results": [deadline_payload(r) for r in rows]})


@api_view(["POST"])
@permission_classes([AllowAny])
def review_generation(request, generation_id):
    workspace = get_workspace(request)
    authorize(workspace, request.user)
    get_object_or_404(AIGeneration, pk=generation_id, workspace=workspace)
    if request.data.get("confirmed") is not True:
        return Response({"detail": "Требуется подтверждение проверки сотрудником."}, status=400)
    route = review(workspace, request.user, generation_id, request.data.get("assignments"))
    return Response({"route_id": route.pk, "status": route.status})
