from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import re
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .demo import create_demo_workspace
from .exceptions import DomainError
from .models import AIGeneration, Appointment, Comment, ContactResult, Document, Employee, Membership, Patient, Route, RouteStep, ScheduleSlot, Service, Study, Task, Workspace
from .serializers import EmployeeSerializer, PatientDetailSerializer, PatientListSerializer, RouteDetailSerializer, RouteListSerializer, SlotSerializer, TaskSerializer, coordinator_patient, coordinator_route, coordinator_slot, coordinator_service_label, coordinator_task
from .services import add_document, assign_route, author_name, audit, book_slot, clinical_slot_bounds, complete_step, confirm_route, create_approved_demo_route, executable_steps, patient_operational_info, priority_info, public_demo_route_plans, register_patient, request_slot_task, save_contact
from .workspace import cleanup_expired_demo_workspaces, get_workspace


def is_front_desk(request, workspace):
    return bool(request.user.is_authenticated and Membership.objects.filter(
        workspace=workspace, user=request.user, role=Membership.Role.FRONT_DESK,
    ).exists())


def require_front_desk(request):
    workspace = get_workspace(request)
    if not is_front_desk(request, workspace):
        raise DomainError("Доступно только администратору-координатору.", status_code=403)
    return workspace


def require_manager(request):
    workspace = get_workspace(request)
    if not request.user.is_authenticated or not Membership.objects.filter(
        workspace=workspace, user=request.user, role="manager",
    ).exists():
        raise DomainError("Доступно только руководителю рабочего пространства.", status_code=403)
    return workspace


def deny_front_desk(request, workspace):
    if is_front_desk(request, workspace):
        raise DomainError("Для этой роли используйте административный интерфейс.", status_code=403)


def can_view_clinical(request, workspace):
    if not request.user.is_authenticated:
        return workspace.kind == Workspace.Kind.DEMO
    membership = Membership.objects.filter(workspace=workspace, user=request.user).first()
    if membership is None:
        return False
    if membership.role == Membership.Role.FRONT_DESK:
        return False
    if membership.role == Membership.Role.ADMIN and request.user.is_staff and workspace.kind == Workspace.Kind.DEMO:
        return True  # Existing exhibition account; do not extend to technical admins.
    from .clinical_models import MedicalReviewer
    return MedicalReviewer.objects.filter(workspace=workspace, user=request.user, verified=True).exclude(verification_reference="").exists()


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok", "service": "routeguard"})


@ensure_csrf_cookie
def spa(request):
    index_file = Path(settings.BASE_DIR) / "backend_static" / "app" / "index.html"
    if not index_file.exists():
        raise Http404("Frontend is not built")
    return FileResponse(index_file.open("rb"), content_type="text/html; charset=utf-8")


def session_payload(request, workspace):
    membership = Membership.objects.filter(user=request.user, workspace=workspace).first() if request.user.is_authenticated else None
    from .clinical_models import MedicalReviewer
    medical = bool(membership and membership.role != Membership.Role.FRONT_DESK and
                   MedicalReviewer.objects.filter(workspace=workspace, user=request.user, verified=True)
                   .exclude(verification_reference="").exists())
    return {
        "authenticated": request.user.is_authenticated,
        "user": {"username": request.user.username, "name": request.user.get_full_name() or request.user.username} if request.user.is_authenticated else None,
        "workspace": {"id": str(workspace.id), "name": workspace.name, "kind": workspace.kind, "demo_date": workspace.demo_date, "working_date": workspace.working_date, "expires_at": workspace.expires_at} if workspace else None,
        "role": membership.role if membership else ("demo" if workspace else None),
        "capabilities": {"medical_review": medical, "knowledge": bool(medical or (workspace and workspace.kind == Workspace.Kind.DEMO and membership and request.user.is_staff and membership.role == Membership.Role.ADMIN))},
    }


@api_view(["GET"])
@permission_classes([AllowAny])
def session_view(request):
    return Response(session_payload(request, get_workspace(request, required=False)))


@api_view(["POST"])
@permission_classes([AllowAny])
def demo_open(request):
    old = get_workspace(request, required=False)
    if request.user.is_authenticated and (old is None or old.kind != Workspace.Kind.DEMO):
        raise DomainError("Выйдите из постоянного пространства перед открытием гостевого демо.", status_code=403)
    cleanup_expired_demo_workspaces()
    if old and old.kind == Workspace.Kind.DEMO:
        return Response(session_payload(request, old))
    workspace = create_demo_workspace()
    request.session["routeguard_workspace_id"] = str(workspace.id)
    request.session.cycle_key()
    return Response(session_payload(request, workspace), status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def login_view(request):
    user = authenticate(request, username=request.data.get("username", ""), password=request.data.get("password", ""))
    if user is None:
        raise DomainError("Неверный логин или пароль.", code="invalid_credentials", status_code=401)
    membership = Membership.objects.select_related("workspace").filter(user=user).first()
    if membership is None:
        raise DomainError("Пользователю не назначено рабочее пространство.", code="workspace_required", status_code=403)
    login(request, user)
    request.session.pop("routeguard_workspace_id", None)
    return Response(session_payload(request, membership.workspace))


@api_view(["POST"])
@permission_classes([AllowAny])
def logout_view(request):
    logout(request)
    return Response({"ok": True})


def route_queryset(workspace):
    return (
        Route.objects.filter(workspace=workspace)
        .select_related("workspace", "patient", "study", "assignee")
        .prefetch_related(
            "steps__service",
            "steps__appointments__slot__facility",
            "steps__appointments__slot__specialist",
            "steps__documents",
            Prefetch("tasks", queryset=Task.objects.select_related("route__patient", "assignee")),
            Prefetch("contacts", queryset=ContactResult.objects.select_related("employee").order_by("-created_at", "-id")),
            "events",
            "comments",
        )
    )


def patient_queryset(workspace):
    return Patient.objects.filter(workspace=workspace).prefetch_related(
        Prefetch("routes", queryset=route_queryset(workspace).order_by("created_at", "id"))
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_courses(request):
    from .courses import course_board
    workspace = get_workspace(request)
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Доступно только в демонстрационном пространстве.", status_code=403)
    if is_front_desk(request, workspace):
        return Response(course_board(workspace))
    return Response(course_board(require_manager(request), manager=True))


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_dashboard(request):
    workspace = require_front_desk(request)
    priority_filter = request.query_params.get("priority", "all")
    if priority_filter not in {"all", "high", "medium", "low"}:
        raise DomainError("Неизвестная группа приоритета.")
    today = workspace.working_date
    routes = list(route_queryset(workspace))
    active = [row for row in routes if row.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    priority_groups = {"critical": "high", "high": "high", "medium": "medium", "normal": "low"}
    ranked = [(row, priority_info(row)) for row in active]
    priority_counts = {group: 0 for group in ("high", "medium", "low")}
    for _, priority in ranked:
        group = priority_groups.get(priority["level"])
        if group:
            priority_counts[group] += 1
    queue = [row for row, priority in sorted(
        ranked, key=lambda item: (-item[1]["score"], item[0].due_date, item[0].id),
    ) if priority_filter == "all" or priority_groups.get(priority["level"]) == priority_filter][:8]
    tasks = Task.objects.filter(workspace=workspace)
    due = tasks.filter(status=Task.Status.OPEN, due_at__date__lte=today).count()
    calls = tasks.filter(status=Task.Status.OPEN, kind=Task.Kind.CALLBACK, due_at__date=today).count()
    completed = sum(row.status == Route.Status.COMPLETED for row in routes)
    missed = Appointment.objects.filter(workspace=workspace, status=Appointment.Status.MISSED).count()
    return Response({"summary": {"patients": Patient.objects.filter(workspace=workspace).count(),
                                 "total": len(routes), "active": len(active), "completed": completed,
                                 "attention": priority_counts["high"],
                                 "tasks_due": due, "calls_today": calls,
                                 "priority_counts": priority_counts},
                     "priority_filter": priority_filter,
                     "priority_routes": [coordinator_route(row) for row in queue],
                     "analytics": {"as_of": today.isoformat(), "active_routes": len(active),
                                   "completed_routes": completed, "missed_appointments": missed,
                                   "open_tasks": tasks.filter(status=Task.Status.OPEN).count()}})


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_patients(request):
    workspace = require_front_desk(request)
    search = request.query_params.get("search", "").strip()
    if len(search) > 180:
        raise DomainError("Поисковый запрос слишком длинный.")
    queryset = patient_queryset(workspace)
    if search:
        queryset = queryset.filter(Q(full_name__icontains=search) | Q(code__icontains=search))
    try:
        page_size = int(request.query_params.get("page_size", 10))
        page_number = int(request.query_params.get("page", 1))
    except (TypeError, ValueError):
        raise DomainError("Параметры страницы должны быть целыми числами.")
    if page_size < 1 or page_size > 50 or page_number < 1:
        raise DomainError("Номер страницы должен быть положительным, размер страницы — от 1 до 50.")
    status_filter = request.query_params.get("status", "all")
    priority_filter = request.query_params.get("priority", "all")
    booking_filter = request.query_params.get("booking", "all")
    assignee_filter = request.query_params.get("assignee", "all")
    sort = request.query_params.get("sort", "alpha")
    if status_filter not in {"all", "active", "attention", "completed"}:
        raise DomainError("Неизвестный фильтр статуса.")
    if priority_filter not in {"all", "high", "medium", "low", "none"}:
        raise DomainError("Неизвестный фильтр приоритета.")
    if booking_filter not in {"all", "scheduled", "missing", "missed", "cancelled"}:
        raise DomainError("Неизвестный фильтр записи.")
    if sort not in {"alpha", "deadline", "priority"}:
        raise DomainError("Неизвестный порядок сортировки.")
    if assignee_filter != "all":
        if not assignee_filter.isdecimal():
            raise DomainError("Неизвестный ответственный.")
        get_object_or_404(Employee, workspace=workspace, pk=assignee_filter)
    patients = list(queryset)
    for patient in patients:
        patient_operational_info(patient)
    status_facets = {
        "active": sum(row._operational_info["status"] in {Route.Status.DRAFT, Route.Status.ACTIVE} for row in patients),
        "attention": sum(row._operational_info["requires_attention"] for row in patients),
        "completed": sum(row._operational_info["status"] == Route.Status.COMPLETED for row in patients),
    }
    def has_booking(row, target):
        return any(appointment.status == target for route in row.routes.all()
                   for step in route.steps.all() for appointment in step.appointments.all())
    if status_filter == "active":
        patients = [row for row in patients if row._operational_info["status"] in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    elif status_filter == "attention":
        patients = [row for row in patients if row._operational_info["requires_attention"]]
    elif status_filter == "completed":
        patients = [row for row in patients if row._operational_info["status"] == Route.Status.COMPLETED]
    if booking_filter == "scheduled":
        patients = [row for row in patients if has_booking(row, Appointment.Status.SCHEDULED)]
    elif booking_filter == "missing":
        patients = [row for row in patients if not has_booking(row, Appointment.Status.SCHEDULED)]
    elif booking_filter == "cancelled":
        patients = [row for row in patients if has_booking(row, Appointment.Status.CANCELLED)]
    elif booking_filter == "missed":
        patients = [row for row in patients if has_booking(row, Appointment.Status.MISSED)]
    if assignee_filter != "all":
        patients = [row for row in patients if any(route.assignee_id == int(assignee_filter) for route in row.routes.all())]
    priority_facets = {value: sum(row._operational_info["priority"]["category"] == value for row in patients)
                       for value in ("high", "medium", "low", "none")}
    if priority_filter != "all":
        patients = [row for row in patients if row._operational_info["priority"]["category"] == priority_filter]
    name_key = lambda row: (row.full_name.casefold(), row.code, row.id)
    if sort == "deadline":
        patients.sort(key=lambda row: (row._operational_info["due_date"] is None,
                                       row._operational_info["due_date"] or date.max, *name_key(row)))
    elif sort == "priority":
        patients.sort(key=lambda row: (-row._operational_info["priority"]["score"], *name_key(row)))
    else:
        patients.sort(key=name_key)
    paginator = Paginator(patients, page_size)
    page = paginator.get_page(page_number)
    return Response({"results": [coordinator_patient(patient) for patient in page.object_list],
                     "count": paginator.count, "page": page.number, "page_size": page_size,
                     "total_pages": paginator.num_pages if paginator.count else 0,
                     "facets": {"statuses": status_facets, "priorities": priority_facets}})


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_patient_detail(request, patient_id):
    workspace = require_front_desk(request)
    patient = get_object_or_404(patient_queryset(workspace), pk=patient_id)
    return Response(coordinator_patient(patient, detail=True))


@api_view(["POST"])
@permission_classes([AllowAny])
def admin_patient_contact(request, patient_id):
    from .services import update_patient_contact

    workspace = require_front_desk(request)
    patient = update_patient_contact(
        workspace, patient_id, request.user,
        contact_phone=request.data.get("phone", ""),
        contact_allowed=request.data.get("allowed", False),
        preferred_contact_method=request.data.get("preferred_method", "none"),
        preferred_contact_time=request.data.get("preferred_time", "any"),
        communication_restriction=request.data.get("restriction", "none"),
    )
    row = get_object_or_404(patient_queryset(workspace), pk=patient.pk)
    return Response(coordinator_patient(row, detail=True))


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_routes(request):
    workspace = require_front_desk(request)
    queryset = route_queryset(workspace)
    status = request.query_params.get("status", "")
    if status:
        if status not in Route.Status.values:
            raise DomainError("Неизвестный статус маршрута.")
        queryset = queryset.filter(status=status)
    search = request.query_params.get("search", "").strip()
    if len(search) > 180:
        raise DomainError("Поисковый запрос слишком длинный.")
    if search:
        queryset = queryset.filter(Q(patient__full_name__icontains=search) | Q(patient__code__icontains=search))
    page_number = request.query_params.get("page")
    rows = list(queryset if page_number is not None else queryset[:500])
    rows.sort(key=lambda row: (-priority_info(row)["score"], row.due_date, row.id))
    if page_number is None:
        return Response([coordinator_route(row) for row in rows])
    try:
        page_size = int(request.query_params.get("page_size", 20))
        page_number = int(page_number)
    except (TypeError, ValueError):
        raise DomainError("Параметры страницы должны быть целыми числами.")
    if not 1 <= page_size <= 50 or page_number < 1:
        raise DomainError("Номер страницы должен быть положительным, размер страницы — от 1 до 50.")
    paginator = Paginator(rows, page_size)
    page = paginator.get_page(page_number)
    return Response({"results": [coordinator_route(row) for row in page.object_list],
                     "count": paginator.count, "page": page.number, "page_size": page_size,
                     "total_pages": paginator.num_pages if paginator.count else 0})


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_route_detail(request, route_id):
    workspace = require_front_desk(request)
    route = get_object_or_404(route_queryset(workspace), pk=route_id)
    return Response(coordinator_route(route, detail=True))


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def admin_communication_script(request, route_id):
    from .communication_ai import RESPONSE_CODES
    from .ai_services import communication_script_payload, generate_communication_script

    workspace = require_front_desk(request)
    route = get_object_or_404(route_queryset(workspace), pk=route_id)
    patient = route.patient
    if (not patient.contact_allowed or patient.preferred_contact_method != Patient.ContactMethod.PHONE or
            patient.communication_restriction in {Patient.CommunicationRestriction.NO_CALLS,
                                                  Patient.CommunicationRestriction.DO_NOT_CONTACT}):
        raise DomainError("Звонок не разрешён для этого контакта.", code="contact_not_allowed", status_code=403)
    if request.method == "POST":
        if set(request.data) - {"response_code", "request_key"}:
            raise DomainError("Допустим только структурированный организационный ответ.")
        row = generate_communication_script(
            workspace, request.user, route.pk,
            response_code=request.data.get("response_code", ""),
            request_key=request.data.get("request_key", ""),
        )
        return Response(communication_script_payload(row, route), status=201)
    scripts = AIGeneration.objects.filter(
        workspace=workspace, route=route, kind="communication_script",
    )
    if "response_code" in request.query_params:
        code = request.query_params["response_code"]
        if code not in RESPONSE_CODES:
            raise DomainError("Выберите организационный ответ из списка.")
        scripts = scripts.filter(result__response_code=code)
    row = scripts.order_by("-id").first()
    if row:
        return Response(communication_script_payload(row, route))
    detail = coordinator_route(route, detail=True)
    template = detail["call_assistant"]
    return Response({**template, "status": "template", "review_required": True,
                     "context_hash": detail["communication_context_hash"], "stale": False})


@api_view(["POST"])
@permission_classes([AllowAny])
def admin_approve_communication_script(request, generation_id):
    from .ai_services import approve_communication_script, communication_script_payload

    workspace = require_front_desk(request)
    if set(request.data) - {"context_hash", "confirmed"}:
        raise DomainError("Неверные поля подтверждения сценария.")
    row = approve_communication_script(
        workspace, request.user, generation_id,
        expected_hash=request.data.get("context_hash", ""),
        confirmed=request.data.get("confirmed") is True,
    )
    route = get_object_or_404(route_queryset(workspace), pk=row.route_id)
    return Response(communication_script_payload(row, route))


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_tasks(request):
    workspace = require_front_desk(request)
    queryset = Task.objects.filter(workspace=workspace).select_related("route__patient", "assignee")
    status = request.query_params.get("status", "")
    if status:
        if status not in Task.Status.values:
            raise DomainError("Неизвестный статус задачи.")
        queryset = queryset.filter(status=status)
    kind = request.query_params.get("kind", "")
    if kind:
        if kind not in Task.Kind.values:
            raise DomainError("Неизвестный тип задачи.")
        queryset = queryset.filter(kind=kind)
    assignee = request.query_params.get("assignee", "")
    if assignee:
        if not assignee.isdecimal():
            raise DomainError("Неизвестный ответственный.")
        get_object_or_404(Employee, workspace=workspace, pk=assignee)
        queryset = queryset.filter(assignee_id=assignee)
    priority_filter = request.query_params.get("priority", "all")
    sort = request.query_params.get("sort", "due")
    if priority_filter not in {"all", "high", "medium", "low"}:
        raise DomainError("Неизвестный фильтр приоритета.")
    if sort not in {"due", "priority"}:
        raise DomainError("Неизвестный порядок сортировки.")
    page_number = request.query_params.get("page")
    rows = list(queryset.order_by("due_at", "id"))
    if priority_filter != "all":
        def category(task):
            score = priority_info(task.route)["score"]
            return "high" if score >= 65 else "medium" if score >= 50 else "low"
        rows = [row for row in rows if category(row) == priority_filter]
    if sort == "priority":
        rows.sort(key=lambda row: (-priority_info(row.route)["score"], row.due_at, row.id))
    if page_number is None:
        return Response([coordinator_task(row) for row in rows[:500]])
    try:
        page_size = int(request.query_params.get("page_size", 20))
        page_number = int(page_number)
    except (TypeError, ValueError):
        raise DomainError("Параметры страницы должны быть целыми числами.")
    if not 1 <= page_size <= 50 or page_number < 1:
        raise DomainError("Номер страницы должен быть положительным, размер страницы — от 1 до 50.")
    paginator = Paginator(rows, page_size)
    page = paginator.get_page(page_number)
    return Response({"results": [coordinator_task(row) for row in page.object_list],
                     "count": paginator.count, "page": page.number, "page_size": page_size,
                     "total_pages": paginator.num_pages if paginator.count else 0})


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_schedule(request):
    workspace = require_front_desk(request)
    queryset = ScheduleSlot.objects.filter(workspace=workspace).select_related("service", "specialist", "facility")
    service_id = request.query_params.get("service_id")
    if service_id is not None:
        if not service_id.isdecimal():
            raise DomainError("Укажите корректную услугу.")
        service = get_object_or_404(Service, workspace=workspace, pk=service_id)
        queryset = queryset.filter(service=service)
    selected_date = request.query_params.get("date", "")
    if selected_date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", selected_date):
            raise DomainError("Укажите дату в формате ГГГГ-ММ-ДД.")
        try:
            day = date.fromisoformat(selected_date)
        except ValueError:
            raise DomainError("Укажите дату в формате ГГГГ-ММ-ДД.")
        queryset = queryset.filter(starts_at__date=day)
    step_id = request.query_params.get("step")
    if step_id is not None:
        if not step_id.isdecimal():
            raise DomainError("Укажите корректный шаг для подбора слотов.")
        step = get_object_or_404(RouteStep.objects.select_related("route"), workspace=workspace, pk=step_id)
        if step.route.status != Route.Status.ACTIVE or step not in executable_steps(step.route):
            return Response([])
        earliest, latest = clinical_slot_bounds(workspace, step)
        queryset = queryset.filter(service=step.service, starts_at__date__lte=latest)
        if earliest:
            queryset = queryset.filter(starts_at__date__gte=earliest)
    status = request.query_params.get("status", "")
    if status:
        if status not in ScheduleSlot.Status.values:
            raise DomainError("Неизвестный статус слота.")
        queryset = queryset.filter(status=status)
    if request.query_params.get("available") == "1":
        queryset = queryset.filter(status=ScheduleSlot.Status.FREE, starts_at__gt=workspace.reference_now())
    from .services import slot_revision

    return Response([{**coordinator_slot(row), "revision": slot_revision(row)}
                     for row in queryset.order_by("starts_at", "id")[:240]])


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_employees(request):
    workspace = require_front_desk(request)
    return Response([{"id": employee.id, "full_name": employee.full_name}
                     for employee in Employee.objects.filter(workspace=workspace, active=True).order_by("full_name", "id")])


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_services(request):
    workspace = require_front_desk(request)
    return Response([{"id": service.id, "name": coordinator_service_label(service)}
                     for service in Service.objects.filter(workspace=workspace).order_by("id")])


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_analytics(request):
    from .organisational_analytics import organisational_snapshot

    workspace = require_manager(request)
    period = request.query_params.get("period", "all")
    if period not in {"all", "7", "30", "90"}:
        raise DomainError("Выберите период 7, 30, 90 дней или всё время.")
    return Response(organisational_snapshot(workspace, days=None if period == "all" else int(period)))


@api_view(["POST"])
@permission_classes([AllowAny])
def admin_reschedule_appointment(request, appointment_id):
    from .services import reschedule_appointment

    workspace = require_front_desk(request)
    if set(request.data) != {"slot_id"} or type(request.data.get("slot_id")) is not int:
        raise DomainError("Выберите свободный слот для переноса.")
    result = reschedule_appointment(workspace, appointment_id, request.data["slot_id"], request.user,
                                    idempotency_key=request.headers.get("Idempotency-Key", ""))
    return Response(result, status=201)


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def patients_view(request):
    workspace = get_workspace(request)
    if request.method == "POST":
        patient = register_patient(
            workspace,
            request.data.get("full_name", ""),
            request.data.get("birth_date"),
            request.user,
        )
        row = patient_queryset(workspace).get(pk=patient.id)
        return Response(coordinator_patient(row, detail=True) if is_front_desk(request, workspace)
                        else PatientDetailSerializer(row).data, status=201)
    deny_front_desk(request, workspace)
    queryset = patient_queryset(workspace)
    search = request.query_params.get("search", "").strip()
    if len(search) > 180:
        raise DomainError("Поисковый запрос слишком длинный.")
    if search:
        queryset = queryset.filter(Q(full_name__icontains=search) | Q(code__icontains=search))
    elif request.query_params.get("featured") == "1":
        queryset = queryset.order_by("code", "id")
    elif request.query_params.get("registry") != "1":
        return Response({"results": [], "count": 0, "page": 1, "page_size": 10, "total_pages": 0})

    try:
        page_size = int(request.query_params.get("page_size", 10))
        page_number = int(request.query_params.get("page", 1))
    except (TypeError, ValueError):
        raise DomainError("Параметры страницы должны быть целыми числами.")
    if page_size < 1 or page_size > 50 or page_number < 1:
        raise DomainError("Номер страницы должен быть положительным, размер страницы — от 1 до 50.")
    if request.query_params.get("featured") == "1":
        page_size = min(page_size, 3)

    status_filter = request.query_params.get("status", "all")
    priority_filter = request.query_params.get("priority", "all")
    sort = request.query_params.get("sort", "alpha")
    if status_filter not in {"all", "active", "attention", "completed"}:
        raise DomainError("Неизвестный фильтр статуса.")
    if priority_filter not in {"all", "high", "medium", "low"}:
        raise DomainError("Неизвестный фильтр приоритета.")
    if sort not in {"alpha", "deadline", "priority"}:
        raise DomainError("Неизвестный порядок сортировки.")

    patients = list(queryset)
    for patient in patients:
        patient_operational_info(patient)
    status_facets = {
        "active": sum(patient._operational_info["status"] in {Route.Status.DRAFT, Route.Status.ACTIVE} for patient in patients),
        "attention": sum(patient._operational_info["requires_attention"] for patient in patients),
        "completed": sum(patient._operational_info["status"] == Route.Status.COMPLETED for patient in patients),
    }
    priority_facets = {
        category: sum(patient._operational_info["priority"]["category"] == category for patient in patients)
        for category in ("high", "medium", "low")
    }

    if status_filter == "active":
        patients = [patient for patient in patients if patient._operational_info["status"] in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    elif status_filter == "attention":
        patients = [patient for patient in patients if patient._operational_info["requires_attention"]]
    elif status_filter == "completed":
        patients = [patient for patient in patients if patient._operational_info["status"] == Route.Status.COMPLETED]
    if priority_filter != "all":
        patients = [patient for patient in patients if patient._operational_info["priority"]["category"] == priority_filter]

    name_key = lambda patient: (patient.full_name.casefold(), patient.code, patient.id)
    if request.query_params.get("featured") == "1":
        patients.sort(key=lambda patient: (patient.code, patient.id))
    elif sort == "deadline":
        patients.sort(
            key=lambda patient: (
                patient._operational_info["due_date"] is None,
                patient._operational_info["due_date"] or date.max,
                *name_key(patient),
            )
        )
    elif sort == "priority":
        patients.sort(key=lambda patient: (-patient._operational_info["priority"]["score"], *name_key(patient)))
    else:
        patients.sort(key=name_key)

    paginator = Paginator(patients, page_size)
    page = paginator.get_page(page_number)
    serializer = PatientListSerializer if can_view_clinical(request, workspace) else None
    return Response(
        {
            "results": serializer(page.object_list, many=True).data if serializer else [coordinator_patient(row) for row in page.object_list],
            "count": paginator.count,
            "page": page.number,
            "page_size": page_size,
            "total_pages": paginator.num_pages if paginator.count else 0,
            "facets": {"statuses": status_facets, "priorities": priority_facets},
        }
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def patient_detail(request, patient_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    patient = get_object_or_404(patient_queryset(workspace), pk=patient_id)
    return Response(PatientDetailSerializer(patient).data if can_view_clinical(request, workspace)
                    else coordinator_patient(patient, detail=True))


@api_view(["GET"])
@permission_classes([AllowAny])
def route_plans(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    return Response(public_demo_route_plans() if workspace.kind == Workspace.Kind.DEMO else [])


@api_view(["POST"])
@permission_classes([AllowAny])
def patient_create_route(request, patient_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    get_object_or_404(Patient, pk=patient_id, workspace=workspace)
    route = create_approved_demo_route(workspace, patient_id, request.data.get("plan_id", ""), request.user)
    row = route_queryset(workspace).get(pk=route.id)
    return Response(RouteDetailSerializer(row).data if can_view_clinical(request, workspace)
                    else coordinator_route(row, detail=True), status=201)


@api_view(["GET"])
@permission_classes([AllowAny])
def dashboard(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    today = workspace.working_date
    routes = list(route_queryset(workspace))
    active = [route for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    prioritized = sorted(active, key=lambda route: (-priority_info(route)["score"], route.due_date, route.id))[:8]
    status_counts = {item["status"]: item["total"] for item in Route.objects.filter(workspace=workspace).values("status").annotate(total=Count("id"))}
    attention_counts = {item["attention_reason"] or "none": item["total"] for item in Route.objects.filter(workspace=workspace).values("attention_reason").annotate(total=Count("id"))}
    route_metrics = Route.objects.filter(workspace=workspace).aggregate(
        eligible_routes=Count("id", filter=~Q(status=Route.Status.CANCELLED)),
        completed_routes=Count("id", filter=Q(status=Route.Status.COMPLETED)),
        incomplete_routes=Count("id", filter=Q(status__in=[Route.Status.DRAFT, Route.Status.ACTIVE])),
        overdue_routes=Count(
            "id",
            filter=Q(status__in=[Route.Status.DRAFT, Route.Status.ACTIVE])
            & (Q(due_date__lt=today) | Q(attention_reason=Route.Attention.OVERDUE)),
        ),
    )
    appointment_metrics = Appointment.objects.filter(workspace=workspace).aggregate(
        missed_appointments=Count("id", filter=Q(status=Appointment.Status.MISSED)),
        cancelled_appointments=Count("id", filter=Q(status=Appointment.Status.CANCELLED)),
    )
    task_metrics = Task.objects.filter(workspace=workspace).aggregate(
        open_tasks=Count("id", filter=Q(status=Task.Status.OPEN)),
        due_tasks=Count("id", filter=Q(status=Task.Status.OPEN, due_at__date__lte=today)),
        completed_tasks=Count("id", filter=Q(status=Task.Status.DONE)),
    )
    task_count = task_metrics["due_tasks"]
    calls_today = Task.objects.filter(
        workspace=workspace,
        status=Task.Status.OPEN,
        kind=Task.Kind.CALLBACK,
        due_at__date=today,
    ).count()
    overdue_steps = RouteStep.objects.filter(
        workspace=workspace,
        route__status__in=[Route.Status.DRAFT, Route.Status.ACTIVE],
        status__in=[RouteStep.Status.PENDING, RouteStep.Status.SCHEDULED],
        due_date__lt=today,
    ).count()
    eligible_routes = route_metrics["eligible_routes"]
    analytics = {
        "as_of": today.isoformat(),
        **route_metrics,
        "completion_rate_percent": round(route_metrics["completed_routes"] * 100 / eligible_routes, 1) if eligible_routes else 0,
        **appointment_metrics,
        **task_metrics,
    }
    patients = list(patient_queryset(workspace))
    patient_priorities = [patient_operational_info(patient)["priority"]["category"] for patient in patients]
    priority_counts = {category: patient_priorities.count(category) for category in ("high", "medium", "low")}
    return Response({"summary": {"total": len(routes), "patients": len(patients), "active": len(active), "completed": status_counts.get("completed", 0), "attention": sum(1 for route in active if route.attention_reason), "overdue_steps": overdue_steps, "tasks_due": task_count, "calls_today": calls_today, "priority_counts": priority_counts}, "status_counts": status_counts, "attention_counts": attention_counts, "priority_routes": RouteListSerializer(prioritized, many=True).data if can_view_clinical(request, workspace) else [coordinator_route(row) for row in prioritized], "analytics": analytics})


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def routes_view(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    if request.method == "POST":
        study = get_object_or_404(Study, pk=request.data.get("study_id"), workspace=workspace)
        if Route.objects.filter(workspace=workspace, study=study, status__in=[Route.Status.DRAFT, Route.Status.ACTIVE]).exists():
            raise DomainError("Для этого исследования уже существует активный маршрут.", code="duplicate_route", status_code=409)
        raise DomainError(
            "Создание маршрута без согласованного плана шагов отключено. Используйте импорт утверждённого плана.",
            code="route_plan_required",
        )
    queryset = route_queryset(workspace)
    for field in ("status", "attention_reason", "assignee"):
        value = request.query_params.get(field)
        if value:
            queryset = queryset.filter(**{field: value})
    search = request.query_params.get("search", "").strip()
    if search:
        queryset = queryset.filter(Q(patient__full_name__icontains=search) | Q(patient__code__icontains=search) | Q(study__uid__icontains=search))
    routes = list(queryset)
    routes.sort(key=lambda route: (-priority_info(route)["score"], route.due_date, route.id))
    return Response(RouteListSerializer(routes, many=True).data if can_view_clinical(request, workspace)
                    else [coordinator_route(row) for row in routes])


@api_view(["GET"])
@permission_classes([AllowAny])
def route_detail(request, route_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    route = get_object_or_404(route_queryset(workspace), pk=route_id)
    return Response(RouteDetailSerializer(route).data if can_view_clinical(request, workspace)
                    else coordinator_route(route, detail=True))


@api_view(["POST"])
@permission_classes([AllowAny])
def route_confirm(request, route_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    confirm_route(workspace, route_id, request.user)
    row = route_queryset(workspace).get(pk=route_id)
    return Response(RouteDetailSerializer(row).data if can_view_clinical(request, workspace)
                    else coordinator_route(row, detail=True))


@api_view(["POST"])
@permission_classes([AllowAny])
def route_assign(request, route_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    employee = get_object_or_404(Employee, pk=request.data.get("employee_id"), workspace=workspace)
    assign_route(workspace, route_id, employee, request.user)
    row = route_queryset(workspace).get(pk=route_id)
    return Response(RouteDetailSerializer(row).data if can_view_clinical(request, workspace)
                    else coordinator_route(row, detail=True))


@api_view(["POST"])
@permission_classes([AllowAny])
def step_book(request, step_id):
    workspace = get_workspace(request)
    get_object_or_404(RouteStep, pk=step_id, workspace=workspace)
    payload = book_slot(workspace, step_id, request.data.get("slot_id"), request.user, request.headers.get("Idempotency-Key", ""))
    return Response(payload, status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def step_no_slot(request, step_id):
    workspace = get_workspace(request)
    get_object_or_404(RouteStep, pk=step_id, workspace=workspace)
    task = request_slot_task(workspace, step_id, request.user)
    return Response({"task_id": task.pk, "status": task.status}, status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def step_complete(request, step_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    complete_step(workspace, step_id, request.user)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([AllowAny])
def step_document(request, step_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    document = add_document(
        workspace,
        step_id,
        request.data.get("label", ""),
        request.user,
        kind=request.data.get("kind", Document.Kind.CONFIRMATION),
        uploaded_file=request.FILES.get("file"),
    )
    return Response({"id": document.id, "label": document.label, "download_url": f"/api/documents/{document.id}/content/" if document.content else None}, status=201)


@api_view(["GET"])
@permission_classes([AllowAny])
def document_content(request, document_id):
    workspace = get_workspace(request)
    if not can_view_clinical(request, workspace):
        raise DomainError("Документ недоступен для этой роли.", status_code=403)
    document = get_object_or_404(Document, pk=document_id, workspace=workspace, synthetic=True)
    if not document.content:
        raise Http404("Document content is not available")
    response = HttpResponse(bytes(document.content), content_type=document.content_type or "application/octet-stream")
    response["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(document.file_name or 'document')}"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@api_view(["POST"])
@permission_classes([AllowAny])
def route_comment(request, route_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    route = get_object_or_404(Route, pk=route_id, workspace=workspace)
    body = request.data.get("body", "").strip()
    if not body:
        raise DomainError("Комментарий не может быть пустым.")
    comment = Comment.objects.create(workspace=workspace, route=route, author=author_name(workspace, request.user), body=body[:500])
    audit(workspace, route, "comment_added", "Добавлен комментарий", comment.author)
    return Response({"id": comment.id}, status=201)


@api_view(["POST"])
@permission_classes([AllowAny])
def route_contact(request, route_id):
    workspace = get_workspace(request)
    get_object_or_404(Route, pk=route_id, workspace=workspace)
    if "slot_id" in request.data or "step_id" in request.data:
        from .services import book_during_call

        if not is_front_desk(request, workspace):
            raise DomainError("Доступно только администратору-координатору.", status_code=403)
        if set(request.data) != {"outcome", "step_id", "slot_id", "confirmed", "context_hash", "slot_revision"}:
            raise DomainError("Некорректные параметры записи.")
        result = book_during_call(workspace, route_id, request.user, request.data,
                                  request.headers.get("Idempotency-Key", ""))
        return Response(result, status=201)
    if is_front_desk(request, workspace):
        if request.data.get("note", "") != "":
            raise DomainError("Свободный текст недоступен для этой роли.", status_code=403)
        callback_at = request.data.get("callback_at")
        if callback_at is not None and not isinstance(callback_at, str):
            raise DomainError("Укажите корректную дату повторного звонка.")
    result = save_contact(
        workspace,
        route_id,
        request.data.get("outcome", ""),
        request.data.get("note", "").strip()[:500],
        request.data.get("callback_at"),
        request.user,
        request.headers.get("Idempotency-Key", ""),
    )
    return Response({"id": result.id}, status=201)


@api_view(["GET"])
@permission_classes([AllowAny])
def schedule(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    queryset = ScheduleSlot.objects.filter(workspace=workspace).select_related("service", "specialist", "facility")
    step_id = request.query_params.get("step")
    if step_id is not None:
        if not step_id.isdecimal():
            raise DomainError("Укажите корректный шаг для подбора слотов.")
        step = get_object_or_404(RouteStep, workspace=workspace, pk=step_id)
        earliest, latest = clinical_slot_bounds(workspace, step)
        queryset = queryset.filter(service=step.service, starts_at__date__lte=latest)
        if earliest:
            queryset = queryset.filter(starts_at__date__gte=earliest)
    for field in ("service", "facility", "specialist", "status"):
        value = request.query_params.get(field)
        if value:
            queryset = queryset.filter(**{field: value})
    after = request.query_params.get("after")
    if after:
        queryset = queryset.filter(starts_at__gte=after)
    if request.query_params.get("available") == "1":
        queryset = queryset.filter(status=ScheduleSlot.Status.FREE, starts_at__gt=workspace.reference_now())
    return Response(SlotSerializer(queryset[:240], many=True).data if can_view_clinical(request, workspace)
                    else [coordinator_slot(row) for row in queryset[:240]])


@api_view(["GET"])
@permission_classes([AllowAny])
def employees(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    return Response(EmployeeSerializer(workspace.employees.filter(active=True), many=True).data)


@api_view(["GET"])
@permission_classes([AllowAny])
def tasks_view(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    queryset = Task.objects.filter(workspace=workspace).select_related("route__patient", "assignee")
    if request.user.is_authenticated:
        employee = workspace.employees.filter(user=request.user, active=True).first()
        if employee:
            queryset = queryset.filter(assignee=employee)
    status = request.query_params.get("status")
    if status:
        queryset = queryset.filter(status=status)
    return Response(TaskSerializer(queryset, many=True).data if can_view_clinical(request, workspace)
                    else [coordinator_task(row) for row in queryset])


@api_view(["POST"])
@permission_classes([AllowAny])
def task_complete(request, task_id):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    with transaction.atomic():
        task = get_object_or_404(Task.objects.select_for_update(), pk=task_id, workspace=workspace)
        if task.status != Task.Status.DONE:
            task.status = Task.Status.DONE
            task.completed_at = timezone.now()
            task.save(update_fields=["status", "completed_at"])
            audit(workspace, task.route, "task_completed", f"Задача выполнена: {task.title}", author_name(workspace, request.user))
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([AllowAny])
def appointment_status(request, appointment_id):
    workspace = get_workspace(request)
    reason = request.data.get("reason", "")
    if not isinstance(reason, str):
        raise DomainError("Укажите корректную организационную причину.")
    if is_front_desk(request, workspace) and reason != "":
        raise DomainError("Свободный текст недоступен для этой роли.", status_code=403)
    target = request.data.get("status")
    if target not in {Appointment.Status.CANCELLED, Appointment.Status.MISSED}:
        raise DomainError("Можно отметить только отмену или неявку.")
    if is_front_desk(request, workspace) and target == Appointment.Status.MISSED:
        raise DomainError("Неявка требует подтверждённого источника события.", status_code=403)
    with transaction.atomic():
        appointment = get_object_or_404(Appointment.objects.select_for_update().select_related("step__route", "slot"), pk=appointment_id, workspace=workspace)
        if appointment.status != Appointment.Status.SCHEDULED:
            raise DomainError("Запись уже не активна.", code="appointment_inactive", status_code=409)
        if appointment.step.route.status != Route.Status.ACTIVE or appointment.step.status == RouteStep.Status.COMPLETED:
            raise DomainError("Этот маршрут или этап больше нельзя изменять.", status_code=409)
        appointment.status = target
        appointment.reason = reason.strip()[:240]
        appointment.save(update_fields=["status", "reason", "updated_at"])
        appointment.slot.status = ScheduleSlot.Status.FREE
        appointment.slot.save(update_fields=["status"])
        appointment.step.status = RouteStep.Status.PENDING
        appointment.step.save(update_fields=["status"])
        route = appointment.step.route
        route.status = Route.Status.ACTIVE
        route.attention_reason = Route.Attention.CANCELLED if target == Appointment.Status.CANCELLED else Route.Attention.MISSED
        route.return_reason = appointment.reason or appointment.get_status_display()
        route.save(update_fields=["status", "attention_reason", "return_reason"])
        audit(workspace, route, f"appointment_{target}", f"Запись: {appointment.get_status_display()}", author_name(workspace, request.user))
        from .ai_monitor import monitor_route
        monitor_route(workspace, route.pk)
    return Response({"ok": True})


@api_view(["POST"])
@permission_classes([AllowAny])
def demo_advance(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Изменять условную дату можно только в деморежиме.", status_code=403)
    days = int(request.data.get("days", 1))
    if not 1 <= days <= 30:
        raise DomainError("Можно перейти вперёд на срок от 1 до 30 дней.")
    workspace.demo_date += timedelta(days=days)
    workspace.save(update_fields=["demo_date"])
    audit(workspace, None, "demo_advanced", f"Условная дата сдвинута на {days} дн.", "Гость деморежима")
    from .ai_monitor import monitor_route
    for route_id in workspace.routes.filter(status=Route.Status.ACTIVE).values_list("id", flat=True):
        monitor_route(workspace, route_id)
    return Response(session_payload(request, workspace))


@api_view(["POST"])
@permission_classes([AllowAny])
def demo_reset(request):
    workspace = get_workspace(request)
    deny_front_desk(request, workspace)
    if workspace.kind != Workspace.Kind.DEMO:
        raise DomainError("Сброс доступен только в деморежиме.", status_code=403)
    if workspace.expires_at is None:
        raise DomainError("Постоянное пространство команды нельзя сбросить.", status_code=403)
    from .workspace import delete_demo_workspace
    if not delete_demo_workspace(workspace):
        raise DomainError("Перед сбросом сохраните базу КР и завершите сверку расходов ИИ.", status_code=409)
    fresh = create_demo_workspace()
    request.session["routeguard_workspace_id"] = str(fresh.id)
    return Response(session_payload(request, fresh))
