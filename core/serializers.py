from rest_framework import serializers

from .ai_assistant import build_coordinator_assistant
from .models import Appointment, AuditEvent, Comment, ContactResult, Document, Employee, Patient, Route, RouteStep, ScheduleSlot, Task
from .services import patient_operational_info, priority_info


class EmployeeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Employee
        fields = ["id", "full_name", "role", "active"]


class SlotSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(source="service.name", read_only=True)
    specialist_name = serializers.CharField(source="specialist.full_name", read_only=True)
    facility_name = serializers.CharField(source="facility.name", read_only=True)
    facility_address = serializers.CharField(source="facility.address", read_only=True)

    class Meta:
        model = ScheduleSlot
        fields = ["id", "starts_at", "status", "service", "service_name", "specialist", "specialist_name", "facility", "facility_name", "facility_address"]


class AppointmentSerializer(serializers.ModelSerializer):
    slot = SlotSerializer(read_only=True)

    class Meta:
        model = Appointment
        fields = ["id", "status", "reason", "slot", "created_at", "updated_at"]


class DocumentSerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source="get_kind_display", read_only=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ["id", "label", "kind", "kind_label", "synthetic", "file_name", "content_type", "size", "download_url", "created_at"]

    def get_download_url(self, obj):
        return f"/api/documents/{obj.id}/content/" if obj.content else None


class StepSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(source="service.name", read_only=True)
    appointments = AppointmentSerializer(many=True, read_only=True)
    documents = DocumentSerializer(many=True, read_only=True)

    class Meta:
        model = RouteStep
        fields = ["id", "sequence", "title", "service", "service_name", "status", "required", "confirmation_required", "due_date", "completed_at", "appointments", "documents"]


class TaskSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="route.patient.id", read_only=True)
    patient_code = serializers.CharField(source="route.patient.code", read_only=True)
    patient_name = serializers.CharField(source="route.patient.full_name", read_only=True)
    route_id = serializers.IntegerField(source="route.id", read_only=True)
    assignee_name = serializers.CharField(source="assignee.full_name", read_only=True, allow_null=True)

    class Meta:
        model = Task
        fields = ["id", "route_id", "patient_id", "patient_code", "patient_name", "kind", "title", "due_at", "status", "assignee", "assignee_name", "completed_at"]


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = ["id", "event_type", "message", "author", "occurred_at", "demo_date"]


class CommentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Comment
        fields = ["id", "author", "body", "created_at"]


class ContactResultSerializer(serializers.ModelSerializer):
    outcome_label = serializers.CharField(source="get_outcome_display", read_only=True)
    employee_name = serializers.CharField(source="employee.full_name", read_only=True, allow_null=True)

    class Meta:
        model = ContactResult
        fields = ["id", "outcome", "outcome_label", "note", "callback_at", "employee", "employee_name", "created_at"]


class RouteListSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    patient_code = serializers.CharField(source="patient.code", read_only=True)
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    birth_date = serializers.DateField(source="patient.birth_date", read_only=True)
    study_type = serializers.CharField(source="study.study_type", read_only=True)
    study_uid = serializers.CharField(source="study.uid", read_only=True)
    study_id = serializers.IntegerField(source="study.id", read_only=True)
    assignee_name = serializers.CharField(source="assignee.full_name", read_only=True, allow_null=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    attention_label = serializers.CharField(source="get_attention_reason_display", read_only=True)
    priority = serializers.SerializerMethodField()
    next_step = serializers.SerializerMethodField()

    class Meta:
        model = Route
        fields = ["id", "patient_id", "patient_code", "patient_name", "birth_date", "study_type", "study_uid", "study_id", "assignee", "assignee_name", "status", "status_label", "attention_reason", "attention_label", "due_date", "return_reason", "created_at", "completed_at", "priority", "next_step"]

    def get_priority(self, obj):
        return priority_info(obj)

    def get_next_step(self, obj):
        step = next((item for item in obj.steps.all() if item.status != RouteStep.Status.COMPLETED), None)
        if step is None:
            return None
        return {"id": step.id, "title": step.title, "status": step.status, "due_date": step.due_date, "service_id": step.service_id}


class RouteDetailSerializer(RouteListSerializer):
    conclusion = serializers.CharField(source="study.conclusion", read_only=True)
    study_date = serializers.DateField(source="study.study_date", read_only=True)
    steps = StepSerializer(many=True, read_only=True)
    tasks = TaskSerializer(many=True, read_only=True)
    events = EventSerializer(many=True, read_only=True)
    comments = CommentSerializer(many=True, read_only=True)
    contacts = ContactResultSerializer(many=True, read_only=True)
    call_assistant = serializers.SerializerMethodField()

    class Meta(RouteListSerializer.Meta):
        fields = RouteListSerializer.Meta.fields + ["conclusion", "study_date", "steps", "tasks", "events", "comments", "contacts", "call_assistant"]

    def get_call_assistant(self, obj):
        return build_coordinator_assistant(obj)


class PatientListSerializer(serializers.ModelSerializer):
    routes_count = serializers.SerializerMethodField()
    current_route = serializers.SerializerMethodField()
    operational = serializers.SerializerMethodField()

    class Meta:
        model = Patient
        fields = ["id", "code", "full_name", "birth_date", "routes_count", "current_route", "operational"]

    def get_routes_count(self, obj):
        return len(obj.routes.all())

    def get_current_route(self, obj):
        routes = list(obj.routes.all())
        active = [route for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
        selected = sorted(active, key=lambda route: (-priority_info(route)["score"], route.due_date, route.id))[0] if active else (routes[-1] if routes else None)
        return RouteListSerializer(selected).data if selected else None

    def get_operational(self, obj):
        return patient_operational_info(obj)


class PatientDetailSerializer(PatientListSerializer):
    routes = RouteListSerializer(many=True, read_only=True)

    class Meta(PatientListSerializer.Meta):
        fields = PatientListSerializer.Meta.fields + ["routes"]


# The coordinator contract is deliberately assembled from known organisational
# fields. Do not reuse the clinical serializers above or pass arbitrary model text.
SAFE_STEP_TITLE = "Организационный этап"
SAFE_SERVICE_NAME = "Организационная услуга"
SAFE_DEMO_SERVICES = frozenset({
    "Консультация по результатам", "Дополнительное исследование",
    "Повторный приём", "Контрольное исследование",
})
SAFE_DEMO_SPECIALISTS = frozenset({
    "Смирнова Ирина Львовна", "Котова Мария Павловна",
    "Родионов Андрей Сергеевич", "Никитина Ольга Юрьевна",
})
SAFE_DEMO_FACILITIES = frozenset({"Центр на Лесной", "Клиника на Мира", "Диагностический центр"})
SAFE_TASK_TITLES = {
    Task.Kind.CALLBACK: "Повторный звонок",
    Task.Kind.FOLLOW_UP: "Следующее организационное действие",
    Task.Kind.REVIEW: "Требуется проверка специалистом",
}


def safe_demo_label(workspace, value, approved, fallback):
    """Only fixed synthetic catalogue labels may reach a front desk DTO."""
    return value if workspace.kind == "demo" and value in approved else fallback


def coordinator_service_label(service):
    return safe_demo_label(service.workspace, service.name, SAFE_DEMO_SERVICES, SAFE_SERVICE_NAME)


def coordinator_slot_labels(slot):
    return {
        "facility_name": safe_demo_label(slot.workspace, slot.facility.name, SAFE_DEMO_FACILITIES, "Площадка"),
        "specialist_name": safe_demo_label(slot.workspace, slot.specialist.full_name, SAFE_DEMO_SPECIALISTS, "Специалист"),
    }


def coordinator_contact(patient):
    return {
        "allowed": patient.contact_allowed,
        "phone": (patient.contact_phone if patient.contact_allowed and
                  patient.communication_restriction not in {"no_calls", "do_not_contact"} else None),
        "preferred_method": patient.preferred_contact_method,
        "preferred_time": patient.preferred_contact_time,
        "restriction": patient.communication_restriction,
    }


def coordinator_priority(route):
    value = priority_info(route)
    return {key: value[key] for key in ("score", "level", "label")}


def coordinator_step(step):
    appointments = []
    for appointment in step.appointments.all():
        slot = appointment.slot
        appointments.append({
            "id": appointment.id, "status": appointment.status,
            "slot": {"id": slot.id, "starts_at": slot.starts_at, "status": slot.status,
                     **coordinator_slot_labels(slot)},
        })
    confirmation_count = sum(item.kind == Document.Kind.CONFIRMATION for item in step.documents.all())
    return {"id": step.id, "sequence": step.sequence, "title": coordinator_service_label(step.service),
            "service": step.service_id, "service_name": coordinator_service_label(step.service), "status": step.status,
            "required": step.required, "confirmation_required": step.confirmation_required,
            "due_date": step.due_date, "completed_at": step.completed_at,
            "appointments": appointments,
            "confirmation": {"kind": Document.Kind.CONFIRMATION, "count": confirmation_count,
                             "received": confirmation_count > 0}}


def coordinator_task(task):
    return {"id": task.id, "route_id": task.route_id, "patient_id": task.route.patient_id,
            "patient_code": task.route.patient.code, "patient_name": task.route.patient.full_name,
            "kind": task.kind, "title": SAFE_TASK_TITLES.get(task.kind, "Организационная задача"),
            "due_at": task.due_at, "status": task.status, "assignee": task.assignee_id,
            "assignee_name": task.assignee.full_name if task.assignee else None,
            "completed_at": task.completed_at}


def coordinator_route(route, *, detail=False):
    steps = list(route.steps.all())
    next_step = next((item for item in steps if item.status != RouteStep.Status.COMPLETED), None)
    required = [item for item in steps if item.required]
    appointments = [appointment for step in steps for appointment in step.appointments.all()]
    appointment_status = next((status for status in (
        Appointment.Status.SCHEDULED, Appointment.Status.MISSED,
        Appointment.Status.CANCELLED, Appointment.Status.COMPLETED,
    ) if any(item.status == status for item in appointments)), "none")
    value = {"id": route.id, "patient_id": route.patient_id, "patient_code": route.patient.code,
             "patient_name": route.patient.full_name, "assignee": route.assignee_id,
             "assignee_name": route.assignee.full_name if route.assignee else None,
             "status": route.status, "status_label": route.get_status_display(),
             "attention_reason": route.attention_reason,
             "attention_label": route.get_attention_reason_display() if route.attention_reason else "",
             "due_date": route.due_date, "created_at": route.created_at, "completed_at": route.completed_at,
             "progress": {"completed_required": sum(item.status == RouteStep.Status.COMPLETED for item in required),
                          "total_required": len(required)},
             "appointment_status": appointment_status,
             "priority": coordinator_priority(route),
             "next_step": ({"id": next_step.id, "title": coordinator_service_label(next_step.service), "status": next_step.status,
                            "due_date": next_step.due_date, "service_id": next_step.service_id}
                           if next_step else None)}
    if detail:
        from .call_assistant import build_call_assistant
        from .communication_ai import (CONTACT_SUMMARIES, REVIEW_ACTIONS, build_communication_context,
                                       communication_context_hash, communication_template, next_action)
        from .appointment_sync import reconcile_route_appointments
        from .services import call_booking_step
        context = build_communication_context(route)
        booking_step = call_booking_step(route, context)
        course = getattr(route, "course", None)
        if course and course.workspace_id == route.workspace_id and route.workspace.kind == "demo":
            value["course_progress"] = {
                "done": sum(s.prerequisites_met() for s in required if s.status != "cancelled"),
                "total": sum(s.status != "cancelled" for s in required),
            }
        # This template is reconstructed below without raw step/task/contact text.
        assistant = build_call_assistant(route)
        assistant = {key: assistant[key] for key in ("scenario", "goal", "opening", "questions", "offer", "closing", "full_text", "disclaimer")}
        assistant["source"] = "template"
        assistant["guidance"] = {
            code: {"summary": summary, "action": next_action(context, "" if code == "reached" else code)}
            for code, summary in CONTACT_SUMMARIES.items()
        }
        if context["previous_contact_outcomes"] or context["next_step_booking_state"] in REVIEW_ACTIONS:
            template = communication_template(context=context)
            assistant.update(template)
            assistant["full_text"] = "\n\n".join((template["opening"], *template["questions"],
                                                  template["offer"], template["closing"]))
        value.update({
            "steps": [coordinator_step(step) for step in steps],
            "tasks": [coordinator_task(task) for task in route.tasks.all()],
            "contacts": [{"id": item.id, "outcome": item.outcome,
                          "outcome_label": item.get_outcome_display(), "callback_at": item.callback_at,
                          "summary": CONTACT_SUMMARIES.get(item.outcome, item.get_outcome_display()),
                          "created_at": item.created_at} for item in route.contacts.all()],
            "events": [{"id": item.id, "event_type": "organizational_event",
                        "message": "Организационное действие", "occurred_at": item.occurred_at,
                        "demo_date": item.demo_date} for item in route.events.all()],
            "comments": [], "call_assistant": assistant,
            "call_booking_step_id": booking_step.pk if booking_step else None,
            "contact": coordinator_contact(route.patient),
            "communication_context_hash": communication_context_hash(route, context=context),
            "appointment_reconciliation": reconcile_route_appointments(route.workspace, route.pk)["steps"],
        })
    return value


def coordinator_patient(patient, *, detail=False):
    operational = patient_operational_info(patient)
    next_step = operational["next_step"]
    safe_operational = {"status": operational["status"], "status_label": operational["status_label"],
                        "requires_attention": operational["requires_attention"],
                        "route_id": operational["route_id"], "due_date": operational["due_date"],
                        "next_step": ({"id": next_step["id"], "title": SAFE_STEP_TITLE,
                                       "due_date": next_step["due_date"], "route_id": next_step["route_id"]}
                                      if next_step else None),
                        "priority": {key: operational["priority"][key] for key in ("category", "label", "score")}}
    routes = list(patient.routes.all())
    active = [route for route in routes if route.status in {Route.Status.DRAFT, Route.Status.ACTIVE}]
    selected = sorted(active, key=lambda route: (-priority_info(route)["score"], route.due_date, route.id))[0] if active else (routes[-1] if routes else None)
    value = {"id": patient.id, "code": patient.code, "full_name": patient.full_name,
             "routes_count": len(routes), "current_route": coordinator_route(selected) if selected else None,
             "operational": safe_operational}
    safe_operational["appointment_status"] = value["current_route"]["appointment_status"] if selected else "none"
    if detail:
        value["routes"] = [coordinator_route(route) for route in routes]
        value["contact"] = coordinator_contact(patient)
    return value


def coordinator_slot(slot):
    return {"id": slot.id, "starts_at": slot.starts_at, "status": slot.status,
            "service": slot.service_id, "service_name": coordinator_service_label(slot.service),
            **coordinator_slot_labels(slot)}
